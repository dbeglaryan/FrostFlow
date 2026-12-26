"""The job service, run for real against the local file server."""

import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from core import jobs as jobs_module, state_manager
from core.engine import PermanentDownloadError
from core.jobs import JobService
from core.state_manager import StateManager
from tests.conftest import wait_for
from tests.fault_server import Status, random_bytes

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PART = ".frostflow.part"
MB = 1 << 20
BODY = random_bytes(4 * MB)


@pytest.fixture
def home(settings, tmp_path):
    dest, made = tmp_path / "dl", []

    def service(**kw):
        made.append(JobService(**kw))
        return made[-1]

    def direct(**more):
        return {"dest": str(dest), "connections": 4, **more}
    yield SimpleNamespace(dest=dest, configure=settings, service=service, direct=direct)
    for s in made:
        s.shutdown(timeout=5)


def files(folder):
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


def got_data(job, size=1):
    wait_for(lambda: job.progress.get("downloaded", 0) >= size, what="data")


# ── cancel, pause, resume ──

def test_cancel_is_not_completion(home, faults):
    hooks, seen = [], []
    s = home.service(on_completed=hooks.append, on_change=lambda j: seen.append(j.status))
    faults.add("/x.zip", BODY, rate=200_000)
    job = s.submit("direct", faults.url("/x.zip"), home.direct())
    got_data(job)
    assert s.cancel(job.id)
    assert job.done.wait(10)
    assert seen == ["queued", "running", "cancelled"]
    assert files(home.dest) == [] and hooks == []
    assert s.state.get_download_sync(job.id) is None and s.state.load_jobs() == []


def test_the_engine_uses_no_wait_for():
    """In Python 3.11, asyncio.wait_for loses a cancel that comes together with the data it waits for.
    The download then went on after Cancel. asyncio.timeout does not have this fault."""
    core = Path(__file__).resolve().parent.parent / "core"
    assert [p.name for p in core.glob("*.py") if "asyncio.wait_for(" in p.read_text(encoding="utf-8")] == []


def test_pause_is_fast_and_resume_fetches_only_the_rest(home, faults):
    s = home.service()
    res = faults.add("/p.bin", BODY, rate=400_000)
    job = s.submit("direct", faults.url("/p.bin"), home.direct())
    got_data(job, MB)
    started = time.monotonic()
    s.pause(job.id)
    assert job.done.wait(10) and time.monotonic() - started < 4  # the disks of the build machines are slow
    assert job.status == "paused" and files(home.dest) == ["p.bin" + PART]
    saved = s.state.get_download_sync(job.id)["downloaded_bytes"]
    with sqlite3.connect(state_manager.DB_PATH) as db:
        chunks = db.execute("SELECT start_byte, downloaded_bytes FROM chunks").fetchall()
    on_disk = (home.dest / ("p.bin" + PART)).read_bytes()
    assert saved >= MB and saved == sum(n for _, n in chunks)
    assert all(on_disk[a:a + n] == BODY[a:a + n] for a, n in chunks)
    res.rate, before = 0, len(faults.data_requests("/p.bin"))
    assert s.resume(job.id) and not s.resume(job.id)  # the second click does nothing
    assert job.done.wait(20) and job.status == "completed"
    assert (home.dest / "p.bin").read_bytes() == BODY
    assert sum(r.sent for r in faults.data_requests("/p.bin")[before:]) == len(BODY) - saved


def test_pause_does_not_wait_for_retry_after(home, faults):
    faults.add("/w.zip", BODY, faults=[Status(429, retry_after=60)] * 20)
    s = home.service()
    job = s.submit("direct", faults.url("/w.zip"), home.direct())
    wait_for(lambda: faults.data_requests("/w.zip"))
    time.sleep(0.2)
    started = time.monotonic()
    s.pause(job.id)
    assert job.done.wait(5) and time.monotonic() - started < 1 and job.status == "paused"


def test_a_running_video_cannot_pause_but_a_waiting_one_can(home):
    go = threading.Event()
    s = home.service(runners={"video": lambda job: go.wait(5) and None}, limit=lambda: 1)
    running, waiting = s.submit("video", "http://v.test/1"), s.submit("video", "http://v.test/2")
    assert not s.pause(running.id) and running.status == "running"
    assert s.pause(waiting.id) and waiting.status == "paused"
    go.set()


def test_cancel_of_a_part_file_that_is_open_elsewhere(home, faults, monkeypatch):
    """Windows cannot delete a file that a preview or a virus scanner holds."""
    from core import engine
    monkeypatch.setattr(jobs_module.time, "sleep", lambda s: threading.Event().wait(0.01))
    faults.add("/x.zip", BODY, rate=400_000)
    s = home.service()
    job = s.submit("direct", faults.url("/x.zip"), home.direct())
    got_data(job, MB)
    s.pause(job.id)
    assert job.done.wait(3)
    real = engine._unlink
    monkeypatch.setattr(engine, "_unlink", lambda path: False)
    s.cancel(job.id)
    wait_for(lambda: job.status == "failed")
    assert "open" in job.error and s.state.get_download_sync(job.id)  # still known, so it can be tried again
    monkeypatch.setattr(engine, "_unlink", real)
    assert s.cancel(job.id) and job.status == "cancelled" and files(home.dest) == []


# ── the limit ──

def test_limit_and_waiting_jobs(home, faults):
    home.configure(max_concurrent_downloads=2)
    s = home.service()
    for i in range(6):
        faults.add(f"/f{i}.zip", BODY[:MB], rate=1_000_000)
    jobs = [s.submit("direct", faults.url(f"/f{i}.zip"), home.direct()) for i in range(6)]
    assert [j.status for j in jobs] == ["running"] * 2 + ["queued"] * 4
    assert s.cancel(jobs[4].id) and s.pause(jobs[5].id)
    assert all(j.done.wait(40) for j in jobs)
    assert [j.status for j in jobs] == ["completed"] * 4 + ["cancelled", "paused"]
    assert faults.peak_paths <= 2
    assert not faults.data_requests("/f4.zip") and not faults.data_requests("/f5.zip")


def test_raising_the_limit_starts_waiting_jobs(home):
    limit, go = [1], threading.Event()
    s = home.service(runners={"k": lambda job: go.wait(5) and None}, limit=lambda: limit[0])
    jobs = [s.submit("k", f"http://x.test/{i}") for i in range(3)]
    assert [j.status for j in jobs] == ["running", "queued", "queued"]
    limit[0] = 3
    s.kick()
    assert [j.status for j in jobs] == ["running"] * 3
    go.set()


# ── which requests are the same job ──

def test_same_link_in_another_folder_is_another_job(home, faults):
    res = faults.add("/s.bin", BODY, rate=400_000)
    url = faults.url("/s.bin")
    s = home.service()
    first = s.submit("direct", url, home.direct())
    got_data(first)
    assert s.submit("direct", url, home.direct()) is first  # same place: no second engine
    s.pause(first.id)
    assert first.done.wait(10)
    res.rate = 0
    other = s.submit("direct", url, {"dest": str(home.dest / "b"), "filename": "mine.bin"})
    assert other is not first and other.done.wait(20)
    assert files(home.dest) == ["b/mine.bin", "s.bin" + PART]
    assert s.submit("direct", url, home.direct()) is first  # asked again: continue it
    assert first.done.wait(20) and first.status == "completed"
    again = s.submit("direct", url, home.direct())  # after it is finished: a new copy
    assert again.done.wait(20) and files(home.dest) == ["b/mine.bin", "s (1).bin", "s.bin"]


def test_relative_folder_is_stored_as_a_full_path(home, faults, monkeypatch):
    monkeypatch.chdir(home.dest)
    faults.add("/rel.bin", b"x" * 1000)
    job = home.service().submit("direct", faults.url("/rel.bin"), {"dest": "sub"})
    assert job.done.wait(10)
    assert job.args["dest"] == str(home.dest / "sub") and files(home.dest) == ["sub/rel.bin"]


# ── restart ──

@pytest.mark.parametrize("secret", ["headers", "login"])
def test_secrets_are_kept_for_resume_but_never_saved(home, faults, secret):
    res = faults.add("/h.zip", BODY, rate=500_000)
    url, args = faults.url("/h.zip"), home.direct()
    if secret == "headers":
        args["headers"] = {"Cookie": "sid=TESTPW"}
        res.cookie = "sid=TESTPW"
    else:
        url = url.replace("http://", "http://alice:TESTPW@")
    s = home.service()
    job = s.submit("direct", url, args)
    got_data(job, MB)
    s.pause(job.id)
    assert job.done.wait(3)
    for path in home.dest.parent.parent.rglob("state.db*"):
        assert b"TESTPW" not in path.read_bytes()
    assert "TESTPW" not in json.dumps([job.snapshot(), s.state.load_jobs()])
    s.shutdown(timeout=5)

    later = home.service()  # as after a restart
    again = later.get(job.id)
    assert again.status == "paused" and not later.resume(job.id)
    assert again.status == "failed" and "never saves" in again.error
    # Adding the link again with its secret continues the same file
    res.rate, before = 0, faults.bytes_sent("/h.zip")
    assert later.submit("direct", url, args) is again
    assert again.done.wait(20) and again.status == "completed"
    assert (home.dest / "h.zip").read_bytes() == BODY
    assert faults.bytes_sent("/h.zip") - before < 3.2 * MB


def test_jobs_come_back_only_when_their_owner_is_gone(home, faults):
    res = faults.add("/a.bin", BODY, rate=400_000)
    faults.add("/b.bin", b"x")
    s = home.service(limit=lambda: 1)
    running = s.submit("direct", faults.url("/a.bin"), home.direct())
    waiting = s.submit("direct", faults.url("/b.bin"), home.direct())
    got_data(running, MB)
    window2 = home.service()
    assert window2.jobs() == []  # they belong to a live process
    s.shutdown(timeout=5)
    window2.adopt()
    assert {j.id: j.status for j in window2.jobs()} == {running.id: "interrupted", waiting.id: "interrupted"}
    shown = window2.get(running.id).snapshot()["progress"]
    assert 0 < shown["percent"] < 100 and shown["file_size"] == len(BODY)
    res.rate = 0
    assert window2.resume(running.id) and window2.get(running.id).done.wait(20)
    assert (home.dest / "a.bin").read_bytes() == BODY


def test_cancel_leaves_a_job_that_another_process_took_over(home, faults):
    res = faults.add("/t.zip", BODY, rate=400_000)
    first = home.service()
    job = first.submit("direct", faults.url("/t.zip"), home.direct())
    got_data(job, MB)
    first.shutdown(timeout=5)
    a, b = home.service(), home.service()
    res.rate = 0
    assert b.resume(job.id) and not a.cancel(job.id)
    assert b.get(job.id).done.wait(20) and b.get(job.id).status == "completed"
    assert not a.cancel(job.id) and files(home.dest) == ["t.zip"]


def test_a_job_killed_just_after_its_file_was_finished_is_not_shown_again(home, faults):
    faults.add("/a.bin", b"x" * 1000)
    s = home.service()
    job = s.submit("direct", faults.url("/a.bin"), home.direct())
    assert job.done.wait(10)
    s.state.save_job(job.id, "direct", job.url, {}, "a.bin", "running", None, "gone")
    assert home.service().jobs() == [] and s.state.load_jobs() == []


def test_rows_from_before_the_jobs_table_are_imported(home):
    """Old versions wrote straight to the real name. Cancel must never delete such a file."""
    state, path = StateManager(), home.dest / "old.zip"
    state.init_db_sync()
    path.write_bytes(b"finished later")
    with state_manager._open_db() as db:
        for i, status in (("old", "paused"), ("new", "completed"), ("err", "error")):
            db.execute("INSERT INTO downloads (id, url, filename, filepath, status, created_at, updated_at)"
                       " VALUES (?, 'http://x.test/old.zip', 'old.zip', ?, ?, 1, 1)", (i, str(path), status))
    s = home.service()
    job, = s.jobs()
    assert (job.id, job.status, job.args["dest"]) == ("old", "interrupted", str(home.dest))
    assert s.cancel("old") and path.read_bytes() == b"finished later"


# ── failure ──

def test_auto_retry_skips_permanent_errors(home, monkeypatch):
    monkeypatch.setattr(jobs_module, "_RETRY_DELAY", 0.01)
    home.configure(auto_retry=True, max_retries=2)
    tries = {"flaky": 0, "gone": 0}

    def flaky(job):
        tries["flaky"] += 1
        if tries["flaky"] < 3:
            raise RuntimeError("try again")

    def gone(job):
        tries["gone"] += 1
        raise PermanentDownloadError("HTTP 404")
    s = home.service(runners={"flaky": flaky, "gone": gone})
    a, b = s.submit("flaky", "http://x.test/1"), s.submit("gone", "http://x.test/2")
    assert a.done.wait(5) and b.done.wait(5)
    assert (a.status, b.status) == ("completed", "failed") and tries == {"flaky": 3, "gone": 1}


def test_cancel_during_a_retry_wait_does_not_start_again(home):
    home.configure(auto_retry=True, max_retries=5)
    runs = []

    def bad(job):
        runs.append(1)
        raise RuntimeError("no")
    s = home.service(runners={"bad": bad})
    job = s.submit("bad", "http://x.test/")
    wait_for(lambda: runs)
    time.sleep(0.1)
    s.cancel(job.id)
    assert job.done.wait(1) and job.status == "cancelled" and len(runs) == 1


def test_a_database_error_does_not_hold_the_slot(home, monkeypatch):
    s = home.service(runners={"k": lambda job: {}}, limit=lambda: 1)

    def locked(*a):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(StateManager, "save_job", locked)
    monkeypatch.setattr(StateManager, "delete_job", locked)
    a, b = s.submit("k", "http://x.test/1"), s.submit("k", "http://x.test/2")
    assert a.done.wait(3) and b.done.wait(3) and b.status == "completed"


def test_cancel_of_a_conversion_stops_ffmpeg(home):
    from core.compressor import _running, is_ffmpeg_available
    if not is_ffmpeg_available():
        pytest.skip("needs ffmpeg")
    source = home.dest / "a.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:d=60", "-c:v", "libx264",
                    "-preset", "ultrafast", str(source)], check=True)
    s = home.service()
    job = s.submit("convert", str(source), {"target": "webm"})  # minutes of work
    wait_for(lambda: _running)
    s.cancel(job.id)
    assert job.done.wait(3) and job.status == "cancelled"
    assert not _running and files(home.dest) == ["a.mkv"]


# ── many at once ──

def test_many_jobs_with_random_clicks(home, faults):
    import random
    home.configure(max_concurrent_downloads=4)
    peak = [0]
    s = home.service(on_change=lambda job: peak.append(sum(j.status == "running" for j in s.jobs())))
    bodies = {}
    for i in range(12):
        bodies[i] = random_bytes(MB, i)
        faults.add(f"/{i}/same.bin", bodies[i], rate=2_000_000)
    jobs = [s.submit("direct", faults.url(f"/{i}/same.bin"), home.direct()) for i in range(12)]
    slowest, end = [0.0], time.monotonic() + 4

    def click(seed):
        rnd = random.Random(seed)
        while time.monotonic() < end:
            t = time.monotonic()
            getattr(s, rnd.choice(["pause", "resume"]))(rnd.choice(jobs).id)
            slowest[0] = max(slowest[0], time.monotonic() - t)
            time.sleep(0.01)
    clickers = [threading.Thread(target=click, args=(n,)) for n in range(3)]
    [t.start() for t in clickers]
    [t.join() for t in clickers]
    for job in jobs:
        job.done.wait(20)
        s.resume(job.id)
    assert all(job.done.wait(30) for job in jobs)
    assert [j.status for j in jobs] == ["completed"] * 12
    for i, job in enumerate(jobs):
        with open(job.result["filepath"], "rb") as f:
            assert f.read() == bodies[i]
    assert len(files(home.dest)) == 12 and max(peak) == 4
    assert slowest[0] < 1


def test_one_connection_and_fast_writes(home, monkeypatch):
    opened, real = [], sqlite3.connect
    state_manager.close_db()
    monkeypatch.setattr(state_manager.sqlite3, "connect", lambda *a, **k: opened.append(1) or real(*a, **k))
    state = StateManager()

    def write():
        for i in range(100):
            state.save_job(f"{threading.get_ident()}-{i}", "k", "u", {}, "t", "paused", None, None)
    threads = [threading.Thread(target=write) for _ in range(4)]
    started = time.monotonic()
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert len(opened) == 1 and len(state.load_jobs()) == 400
    assert (time.monotonic() - started) / 400 < 0.02


def test_two_processes_can_open_a_new_profile_at_once(tmp_path):
    code = "import core.state_manager as s; s.StateManager().init_db_sync(); print('ok')"
    env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path)}
    running = [subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=subprocess.PIPE) for _ in range(4)]
    assert [p.communicate(timeout=60)[0].strip() for p in running] == [b"ok"] * 4
