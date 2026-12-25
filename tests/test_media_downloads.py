"""End to end tests for yt-dlp jobs and final file paths.

Real yt-dlp and the real engine against the local server. Only the window is
replaced, by a recorder. Nothing here touches the internet.
"""

import asyncio
import errno
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import types

import pytest

from core import state_manager
from core.media_files import WORK_DIR, MediaWorkdir, clean_stale_workdirs
from core.utils import move_no_replace
from tests.conftest import wait_for

FFMPEG = shutil.which("ffmpeg")
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="ffmpeg not installed")


@pytest.fixture
def app(gui, tmp_path, monkeypatch):
    """The window code with sorting on, and short ways to look at files and rows."""
    gui.configure(auto_categorize=True, use_browser_cookies=False)
    dest = str(tmp_path / "dl")
    hooks = []
    monkeypatch.setattr(gui.main, "_run_post_hooks",
                        lambda path, *a: hooks.append((path, os.path.exists(path or ""))))

    def files():
        found = {}
        for root, _, names in os.walk(dest):
            for name in names:
                path = os.path.join(root, name)
                with open(path, "rb") as f:
                    found[os.path.relpath(path, dest).replace("\\", "/")] = f.read()
        return found

    def rows(table="downloads"):
        db = sqlite3.connect(state_manager.DB_PATH)
        db.row_factory = sqlite3.Row
        try:
            return [dict(r) for r in db.execute(f"SELECT * FROM {table}")]
        finally:
            db.close()

    return types.SimpleNamespace(main=gui.main, eel=gui.eel, cfg=gui.main.cfg, dest=dest,
                                 hooks=hooks, files=files, rows=rows)


def start(target, *args):
    job = threading.Thread(target=target, args=args, daemon=True)
    job.start()
    return job


@pytest.fixture(scope="session")
def hls(tmp_path_factory):
    """HLS master with separate video and audio, so yt-dlp has to merge."""
    d = tmp_path_factory.mktemp("hls")
    subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc=size=64x64:rate=10:duration=2",
                    "-f", "lavfi", "-i", "sine=duration=2", "-map", "0:v", "-map", "1:a",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-f", "hls", "-hls_time", "1",
                    "-hls_list_size", "0", "-master_pl_name", "master.m3u8",
                    "-var_stream_map", "a:0,agroup:aud,language:en v:0,agroup:aud",
                    "-hls_segment_filename", "s%v_%03d.ts", "s%v.m3u8"], cwd=d, check=True)
    return {f.name: f.read_bytes() for f in d.iterdir()}


def add_hls(faults, hls, folder):
    for name, data in hls.items():
        faults.add(f"/{folder}/{name}", data, content_type="application/vnd.apple.mpegurl" if name.endswith("m3u8") else "video/mp2t")
    return f"{faults.base}/{folder}/master.m3u8"


# ── same title never costs a file ──

@pytest.mark.parametrize("categorize", [True, False])
def test_same_title_videos_all_survive(app, faults, categorize):
    app.cfg["auto_categorize"] = categorize
    for k in "abc":
        faults.add(f"/{k}/Video%20by%20someone.mp4", f"POST-{k}".encode() * 1000)
        app.main._run_video_download(f"{faults.base}/{k}/Video%20by%20someone.mp4", k, "best")
    files = app.files()
    assert sorted(v[:6] for v in files.values()) == [b"POST-a", b"POST-b", b"POST-c"], list(files)
    if categorize:
        assert all(f.startswith("Video/") for f in files)
    # each card names its own file
    names = [a[1] for a in app.eel.named("download_completed")]
    assert len(set(names)) == 3
    for k, row in zip("abc", app.rows()):
        assert open(row["filepath"], "rb").read().startswith(f"POST-{k}".encode())


def test_same_title_at_the_same_time(app, faults):
    jobs = []
    for k in "abcd":
        faults.add(f"/{k}/clip.mp4", k.encode() * 300_000, rate=600_000)
        jobs.append(start(app.main._run_video_download, f"{faults.base}/{k}/clip.mp4", k, "best"))
    [t.join(30) for t in jobs]
    assert sorted(app.files().values()) == [k.encode() * 300_000 for k in "abcd"]


def test_users_own_file_is_never_replaced(app, faults):
    app.cfg["auto_categorize"] = False
    faults.add("/clip.mp4", b"NEW" * 1000)
    app.main._run_video_download(f"{faults.base}/clip.mp4", "one", "best")
    first = list(app.files())[0]
    with open(os.path.join(app.dest, first), "wb") as f:
        f.write(b"MINE")
    app.main._run_video_download(f"{faults.base}/clip.mp4", "two", "best")
    assert app.files()[first] == b"MINE" and len(app.files()) == 2


def test_cli_wrapper_keeps_both_files(tmp_path, faults):
    from core.extractors import download_with_ytdlp
    for k in "ab":
        faults.add(f"/{k}/episode.mp4", k.encode() * 5000)
    got = [asyncio.run(download_with_ytdlp(f"{faults.base}/{k}/episode.mp4", str(tmp_path / "out"))) for k in "ab"]
    assert [open(g["filename"], "rb").read()[:1] for g in got] == [b"a", b"b"]
    assert len(os.listdir(tmp_path / "out")) == 2


def test_long_title_downloads(app, faults):
    name = "A" * 300
    faults.add(f"/{name}.mp4", b"x" * 5000)
    app.main._run_video_download(f"{faults.base}/{name}.mp4", "L", "best")
    assert not app.eel.named("download_error")
    assert list(app.files().values()) == [b"x" * 5000]


# ── records and the real final path ──

@needs_ffmpeg
def test_merged_video_reports_and_records_the_real_file(app, faults, hls):
    app.main._run_video_download(add_hls(faults, hls, "h"), "VM", "bestvideo+bestaudio/best")
    files = app.files()
    assert len(files) == 1, list(files)
    (rel, data), = files.items()
    assert rel.startswith("Video/")
    path = os.path.join(app.dest, *rel.split("/"))
    assert app.eel.named("download_completed") == [("VM", os.path.basename(path))]
    row, = app.rows()
    assert row["id"] == "VM" and row["status"] == "completed"
    assert os.path.samefile(row["filepath"], path) and row["file_size"] == len(data)
    hist, = app.rows("history")
    assert hist["filename"] == os.path.basename(path) and hist["file_size"] == len(data)
    wait_for(lambda: app.hooks)
    assert app.hooks == [(row["filepath"], True)]


@needs_ffmpeg
def test_two_merged_videos_with_one_title_both_survive(app, faults, hls):
    for k in ("h1", "h2"):
        app.main._run_video_download(add_hls(faults, hls, k), k, "bestvideo+bestaudio/best")
    assert len(app.files()) == 2
    assert len({r["filepath"] for r in app.rows()}) == 2


@needs_ffmpeg
def test_audio_and_muted_jobs_are_recorded(app, faults, hls):
    url = add_hls(faults, hls, "h")
    app.main._run_audio_extraction(url, "AU", "mp3")
    app.main._run_video_download_muted(url, "MU", "best")
    rows = {r["id"]: r for r in app.rows()}
    assert set(rows) == {"AU", "MU"}
    assert rows["AU"]["filepath"].endswith(".mp3") and os.path.dirname(rows["AU"]["filepath"]).endswith("Audio")
    assert "_muted" in rows["MU"]["filename"]
    assert all(os.path.exists(r["filepath"]) for r in rows.values())


def test_transcripts_with_brackets_and_equal_titles(app, faults):
    vtt = "WEBVTT\n\n00:00:00.000 --> 00:00:01.000\nhello from {}\n"
    for k in "ab":
        faults.add(f"/{k}/v.mp4", b"v" * 1000)
        faults.add(f"/{k}/s.vtt", vtt.format(k).encode(), content_type="text/vtt")
        faults.add(f"/{k}/page", content_type="text/html", body=(
            '<html><head><title>Song [Official Video]</title></head><body><video><source src="v.mp4" type="video/mp4">'
            '<track kind="subtitles" srclang="en" src="s.vtt"></video></body></html>').encode())
        app.main._run_transcript_download(f"{faults.base}/{k}/page", k, "en", "txt")
    assert not app.eel.named("download_error"), app.eel.named("download_error")
    texts = [open(r["filepath"], encoding="utf-8").read() for r in app.rows()]
    assert ["hello from a" in texts[0], "hello from b" in texts[1]] == [True, True]


# ── cancel ends the job ──

@pytest.mark.parametrize("auto_retry", [True, False])
def test_cancel_stops_at_once_and_leaves_nothing(app, faults, auto_retry):
    app.cfg["auto_retry"], app.cfg["max_retries"] = auto_retry, 3
    faults.add("/slow.mp4", b"s" * 4_000_000, rate=400_000)
    job = start(app.main._run_video_download, f"{faults.base}/slow.mp4", "C", "best")
    wait_for(lambda: any(a[0].get("downloaded") for a in app.eel.named("update_progress")))
    app.main.cancel_download("C")
    t = time.time()
    job.join(4)
    assert not job.is_alive() and time.time() - t < 2
    assert not app.eel.named("download_error") and not app.eel.named("download_completed")
    assert not [a for a in app.eel.named("update_progress") if "Retry" in a[0]["speed_formatted"]]
    assert app.files() == {} and not os.path.exists(os.path.join(app.dest, ".frostflow-tmp"))


@needs_ffmpeg
def test_cancel_stops_a_fragmented_stream(app, faults, hls):
    url = add_hls(faults, {n: d if n.endswith("m3u8") else d * 20 for n, d in hls.items()}, "h")
    for path, res in faults.resources.items():
        if path.endswith(".ts"):
            res.rate = 150_000
    job = start(app.main._run_video_download, url, "F", "bestvideo+bestaudio/best")
    wait_for(lambda: any(a[0].get("downloaded") for a in app.eel.named("update_progress")))
    app.main.cancel_download("F")
    job.join(10)
    assert not job.is_alive() and not app.eel.named("download_error") and app.files() == {}


def test_cancel_during_the_retry_wait(app, faults):
    app.cfg["auto_retry"], app.cfg["max_retries"] = True, 3
    job = start(app.main._run_video_download, f"{faults.base}/missing.mp4", "W", "best")
    wait_for(lambda: any("Retry" in a[0]["speed_formatted"] for a in app.eel.named("update_progress")))
    app.main.cancel_download("W")
    job.join(2)
    assert not job.is_alive() and not app.eel.named("download_error")


def test_cancel_reaches_an_audio_job(app, faults):
    faults.add("/slow.mp4", b"s" * 4_000_000, rate=400_000)
    job = start(app.main._run_audio_extraction, f"{faults.base}/slow.mp4", "A", "mp3")
    wait_for(lambda: app.eel.named("update_progress"))
    app.main.cancel_download("A")
    job.join(3)
    assert not job.is_alive() and app.files() == {} and not app.eel.named("download_error")


def test_retry_after_a_real_failure_finishes_like_a_first_try(app, faults, monkeypatch):
    app.cfg["auto_retry"], app.cfg["max_retries"] = True, 2
    faults.add("/clip.mp4", b"ok" * 5000)
    real, calls = app.main._ytdlp_run, []

    def flaky(opts, url):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("connection reset")
        return real(opts, url)
    monkeypatch.setattr(app.main, "_ytdlp_run", flaky)
    app.main._run_video_download(f"{faults.base}/clip.mp4", "R", "best")
    assert len(calls) == 2 and [r["id"] for r in app.rows()] == ["R"]
    assert list(app.files())[0].startswith("Video/")
    wait_for(lambda: app.hooks)
    assert app.hooks[0][1]


def test_pause_does_not_kill_a_video(app, faults):
    faults.add("/clip.mp4", b"p" * 600_000, rate=600_000)
    job = start(app.main._run_video_download, f"{faults.base}/clip.mp4", "P", "best")
    wait_for(lambda: any(a[0].get("downloaded") for a in app.eel.named("update_progress")))
    app.main.pause_download("P")
    job.join(15)
    assert not app.eel.named("download_paused") and app.eel.named("show_error")
    assert len(app.eel.named("download_completed")) == 1


# ── cookies.txt ──

@pytest.fixture
def cookie_file(app, tmp_path):
    jar = tmp_path / "cookies.txt"
    jar.write_text("# Netscape HTTP Cookie File\n127.0.0.1\tFALSE\t/\tFALSE\t0\tsid\tsecret\n")
    app.cfg["cookie_file"] = str(jar)
    return str(jar)


def test_cookie_file_wins_over_browser(app, cookie_file, monkeypatch):
    app.cfg["use_browser_cookies"] = True
    monkeypatch.setattr(app.main, "_detect_browser_for_cookies", lambda: "edge")
    opts = app.main._get_ydl_cookie_opts()
    assert opts["cookiefile"] == cookie_file and "cookiesfrombrowser" not in opts
    app.cfg["cookie_file"] = ""
    assert app.main._get_ydl_cookie_opts()["cookiesfrombrowser"] == ("edge",)


def test_login_only_video_downloads_with_cookie_file(app, faults, cookie_file):
    faults.add("/private.mp4", b"z" * 5000, cookie="sid=secret")
    app.main._run_video_download(f"{faults.base}/private.mp4", "K", "best")
    assert not app.eel.named("download_error"), app.eel.named("download_error")
    assert list(app.files().values()) == [b"z" * 5000]


# ── direct downloads after auto-sort ──

@pytest.mark.parametrize("posix_rename", [False, True])
def test_direct_downloads_same_name_all_survive(app, faults, monkeypatch, posix_rename):
    if posix_rename:
        monkeypatch.setattr(os, "rename", os.replace)  # os.rename on Linux and macOS
    for k in "abc":
        faults.add(f"/{k}/report.pdf", f"DOC-{k}".encode() * 20000, content_type="application/pdf")
        app.main._run_swarm_download(f"{faults.base}/{k}/report.pdf", k, None, {})
    files = app.files()
    assert sorted(v[:5] for v in files.values()) == [b"DOC-a", b"DOC-b", b"DOC-c"]
    assert all(f.startswith("Document/") for f in files), list(files)
    for r in app.rows():
        assert open(r["filepath"], "rb").read().startswith(f"DOC-{r['id']}".encode())
        assert r["filename"] == os.path.basename(r["filepath"])
    wait_for(lambda: len(app.hooks) == 3) and all(ok for _, ok in app.hooks)


def test_open_convert_compress_use_the_sorted_file(app, faults, monkeypatch):
    faults.add("/photo.jpg", b"NEWPHOTO" * 20000, content_type="image/jpeg")
    app.main._run_swarm_download(f"{faults.base}/photo.jpg", "J", None, {})
    # Another file with the same name in the root must not be touched.
    with open(os.path.join(app.dest, "photo.jpg"), "wb") as f:
        f.write(b"USER PHOTO")
    sorted_path = os.path.join(app.dest, "Image", "photo.jpg")
    opened, compressed, converted = [], [], []
    monkeypatch.setattr(os, "startfile", opened.append, raising=False)
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **k: opened.append(cmd[-1]))
    monkeypatch.setattr(app.main, "_run_compress", lambda i, path, q: compressed.append(path))
    monkeypatch.setattr(app.main, "_run_file_conversion", lambda src, *a: converted.append(src))
    app.main.open_file("J")
    app.main.compress_file("J")
    app.main.convert_file("J", "mp3")
    wait_for(lambda: compressed and converted and opened)
    for p in opened + compressed + converted:
        assert os.path.samefile(p, sorted_path)
    app.main.compress_file("no-such-id")
    assert app.eel.named("compression_failed") and len(compressed) == 1


def test_cancelled_direct_download_is_not_sorted_or_announced(app, faults):
    faults.add("/big.zip", b"b" * 4_000_000, rate=200_000, content_type="application/zip")
    job = start(app.main._run_swarm_download, f"{faults.base}/big.zip", "Z", None, {})
    wait_for(lambda: any(a[0].get("downloaded") for a in app.eel.named("update_progress")))
    app.main.cancel_download("Z")
    job.join(40)
    assert not job.is_alive() and not app.eel.named("download_completed") and not app.hooks
    assert not os.path.exists(os.path.join(app.dest, "Archive"))


# ── A post that holds several videos ──

def add_post(faults, broken=False):
    tags = "".join(f'<video src="{faults.base}/m/{k}.mp4"></video>' for k in "xyz")
    faults.add("/post", content_type="text/html", body=f"<html><head><title>Post</title></head><body>{tags}</body></html>".encode())
    for k in "xyz":
        faults.add(f"/m/{k}.mp4", k.encode() * 5000)
    if broken:
        del faults.resources["/m/z.mp4"]
    return f"{faults.base}/post"


def test_post_with_several_videos_records_each_file(app, faults):
    app.main._run_video_download(add_post(faults), "S", "best")
    assert sorted(v[:1] for v in app.files().values()) == [b"x", b"y", b"z"]
    assert "(+2 more)" in app.eel.named("download_completed")[0][1]
    assert len(app.rows("history")) == 3 and "S" in [r["id"] for r in app.rows()]


def test_finished_videos_survive_when_a_later_one_fails(app, faults):
    app.main._run_video_download(add_post(faults, broken=True), "S", "best")
    assert sorted(v[:1] for v in app.files().values()) == [b"x", b"y"]
    assert "2 finished file(s) were saved" in app.eel.named("download_error")[0][1]
    assert len(app.rows("history")) == 2


# ── The private job folder ──

def test_free_name_is_unique_under_a_race(tmp_path):
    out, made = tmp_path / "out", []
    for i in range(24):
        (tmp_path / str(i)).mkdir()
        (tmp_path / str(i) / "a.txt").write_text(str(i))
    start = threading.Barrier(24)

    def go(i):
        start.wait()
        made.append(move_no_replace(str(tmp_path / str(i) / "a.txt"), str(out), "a.txt"))
    ts = [threading.Thread(target=go, args=(i,)) for i in range(24)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len(set(made)) == 24
    assert sorted(int((out / f).read_text()) for f in os.listdir(out)) == list(range(24))


def test_move_to_another_drive_copies_under_a_temporary_name(tmp_path, monkeypatch):
    from core import utils
    src, out = tmp_path / "a.mp4", tmp_path / "out"
    out.mkdir()
    (out / "a.mp4").write_bytes(b"mine")
    src.write_bytes(b"data")
    real, seen = utils._rename_new, []

    def other_drive(old, new):
        if old == str(src):
            raise OSError(errno.EXDEV, "cross-device link")
        seen.append(os.path.basename(old))
        real(old, new)
    monkeypatch.setattr(utils, "_rename_new", other_drive)
    new = move_no_replace(str(src), str(out), "a.mp4")
    assert os.path.basename(new) == "a (1).mp4" and open(new, "rb").read() == b"data"
    assert (out / "a.mp4").read_bytes() == b"mine"
    assert not src.exists() and len(os.listdir(out)) == 2
    assert all(name.endswith(".frostflow.part") for name in seen)


def test_finished_file_that_cannot_be_moved_is_kept(tmp_path, monkeypatch):
    from core import utils

    def refuse(*a):
        raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(utils, "_rename_new", refuse)
    work = MediaWorkdir(str(tmp_path / "dl"), "job")
    os.makedirs(work.path)
    done = os.path.join(work.path, "v.mp4")
    with open(done, "wb") as f:
        f.write(b"done")
    work.finals.append(done)
    with pytest.raises(RuntimeError, match="It is at"):
        work.publish(categorize=False)
    work.close()
    assert open(done, "rb").read() == b"done" and os.listdir(tmp_path / "dl") == [WORK_DIR]
    old = time.time() - 3 * 86400
    for p in (done, os.path.join(work.path, "KEEP"), work.path):
        os.utime(p, (old, old))
    clean_stale_workdirs(str(tmp_path / "dl"))
    assert os.path.exists(done)


def test_subtitles_follow_the_renamed_video(tmp_path):
    for job in ("one", "two"):
        w = MediaWorkdir(str(tmp_path), job)
        os.makedirs(w.path)
        for n in ("T [1].mp4", "T [1].en.vtt", "T [1].mp4.part", "T [1].f137.mp4"):
            with open(os.path.join(w.path, n), "w") as f:
                f.write(job)
        w.finals.append(os.path.join(w.path, "T [1].mp4"))
        w.publish(categorize=False)
        w.close()
    assert sorted(os.listdir(tmp_path)) == ["T [1] (1).en.vtt", "T [1] (1).mp4", "T [1].en.vtt", "T [1].mp4"]


def test_only_old_leftovers_are_cleaned(tmp_path):
    old = time.time() - 3 * 86400
    for name in ("old", "new"):
        d = tmp_path / WORK_DIR / name
        d.mkdir(parents=True)
        (d / "v.mp4.part").write_text("x")
    os.utime(tmp_path / WORK_DIR / "old" / "v.mp4.part", (old, old))
    os.utime(tmp_path / WORK_DIR / "old", (old, old))
    clean_stale_workdirs(str(tmp_path))
    assert os.listdir(tmp_path / WORK_DIR) == ["new"]


def test_finished_files_survive_a_crash(tmp_path):
    work = MediaWorkdir(str(tmp_path), "job")
    os.makedirs(work.path)
    done = os.path.join(work.path, "v.mp4")
    with open(done, "wb") as f:
        f.write(b"done")
    work.ydl_opts()["post_hooks"][0](done)  # yt-dlp finished it, then the app died
    old = time.time() - 3 * 86400
    for p in (done, os.path.join(work.path, "KEEP"), work.path):
        os.utime(p, (old, old))
    clean_stale_workdirs(str(tmp_path))
    assert os.path.exists(done)
    work.close()  # a normal end still leaves nothing
    assert os.listdir(tmp_path) == []


def test_names_leave_room_for_the_windows_path_limit(tmp_path):
    import yt_dlp
    work = MediaWorkdir(str(tmp_path), "0" * 16)
    with yt_dlp.YoutubeDL({"quiet": True, **work.ydl_opts("_muted")}) as ydl:
        path = ydl.prepare_filename({"id": "i" * 300, "title": "T" * 300, "ext": "mp4"})
    # 47 = a download folder of normal length, 24 = temporary stream and fragment suffixes
    assert 47 + len(path) - len(str(tmp_path)) + 24 < 260
