"""The engine must never report a wrong file as completed. Real engine, local fault server."""

import asyncio
import errno
import gzip
import os
import socket
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time

import pytest

import core.config
import core.state_manager
from core.algorithm import WriteAheadBuffer
from core.engine import DownloadError, SwarmEngine, discard_download
from core.state_manager import StateManager
from tests.fault_server import Drop, Status, one_file, random_bytes, sha

MB = 1024 * 1024
PART = ".frostflow.part"


@pytest.fixture
def box(tmp_path, monkeypatch):
    """A download folder. conftest gives every test its own config and database."""
    monkeypatch.setitem(core.config.DEFAULT_CONFIG, "retry_base_delay", 0.05)
    dest = tmp_path / "dl"
    dest.mkdir()
    return dest


def files(folder):
    return sorted(p.name for p in folder.iterdir())


def card(url):
    """A download continues only under its own id, so give each link one."""
    return "id of " + url


async def run(url, dest, connections=4, download_id=None, **attrs):
    engine = SwarmEngine(url, str(dest), connections, download_id or card(url))
    for k, v in attrs.items():
        setattr(engine, k, v)
    await engine.execute()
    return engine


async def run_until(url, dest, fraction, connections=4, stop="pause"):
    """Start, then pause or cancel once this fraction has arrived."""
    engine = SwarmEngine(url, str(dest), connections, card(url))
    task = asyncio.create_task(engine.execute())
    while not task.done() and engine._downloaded_bytes < fraction * max(engine.file_size, 1):
        await asyncio.sleep(0.02)
    getattr(engine, stop)()
    await task
    return engine


def assert_intact(engine, server):
    with open(engine.filepath, "rb") as f:
        assert sha(f.read()) == sha(server.body)
    assert engine.status == "completed"
    assert os.path.basename(engine.filepath) == engine.filename


# ── progress is saved only for bytes on disk ──

CHILD = textwrap.dedent("""
    import asyncio, os, sys, threading, time
    sys.path.insert(0, sys.argv[1])
    import core.config, core.state_manager
    core.state_manager.DB_PATH = sys.argv[2]
    core.config.CONFIG_PATH = sys.argv[2] + ".none"
    from core.algorithm import WriteAheadBuffer
    from core.engine import SwarmEngine
    url, dest, die_after, disk_rate = sys.argv[3], sys.argv[4], float(sys.argv[5]), float(sys.argv[6])
    if disk_rate:
        real = WriteAheadBuffer._write_batch
        def slow(self, batch):
            for item in batch:
                time.sleep(len(item[1]) / disk_rate)
                real(self, [item])
        WriteAheadBuffer._write_batch = slow
    if die_after:
        threading.Timer(die_after, lambda: os._exit(9)).start()
    asyncio.run(SwarmEngine(url, dest, 8, "card").execute())
    os._exit(0)
""")


async def child(url, dest, db, die_after=0, disk_rate=0):
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-c", CHILD, repo, str(db), url, str(dest), str(die_after), str(disk_rate),
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return await proc.wait()


async def test_kill_with_slow_disk_then_resume_is_intact(tmp_path):
    dest = tmp_path / "dl"
    dest.mkdir()
    db = tmp_path / "state.db"
    with one_file(random_bytes(40 * MB)) as server:
        server.rate = 1.2 * MB
        url = server.base + "/big.bin"
        # network about 10 MB/s, disk 5 MB/s: the queue is well ahead of the disk
        assert await child(url, dest, db, die_after=4.5, disk_rate=5 * MB) == 9
        after_kill = files(dest)
        with sqlite3.connect(db) as con:
            saved = con.execute("SELECT sum(downloaded_bytes) FROM chunks").fetchone()[0]
        con.close()
        assert saved > 0  # it really did save progress
        sent_before = server.sent
        server.rate = 0
        assert await child(url, dest, db) == 0
        assert sha((dest / "big.bin").read_bytes()) == sha(server.body)
        assert (after_kill, files(dest)) == (["big.bin" + PART], ["big.bin"])
        assert server.sent - sent_before <= 40 * MB - saved + MB  # it resumed, not restarted


async def test_disk_error_then_retry_is_intact(box, monkeypatch):
    real = WriteAheadBuffer._write_batch

    def full_disk(self, batch):
        raise OSError(errno.ENOSPC, "No space left on device")

    with one_file(random_bytes(4 * MB)) as server:
        monkeypatch.setattr(WriteAheadBuffer, "_write_batch", full_disk)
        with pytest.raises(DownloadError, match="No space left"):
            await run(server.base + "/a.bin", box)
        after_error = files(box)
        monkeypatch.setattr(WriteAheadBuffer, "_write_batch", real)
        assert_intact(await run(server.base + "/a.bin", box), server)
        assert (after_error, files(box)) == (["a.bin" + PART], ["a.bin"])


# ── splitting ──

async def test_no_range_server_longer_than_three_seconds(box):
    with one_file(random_bytes(24 * MB)) as server:
        server.ranges = False
        server.rate = 4 * MB
        engine = await run(server.base + "/plain.bin", box, 32)
        assert_intact(engine, server)
        assert server.sent <= 1.02 * len(server.body)


async def test_split_sends_no_byte_twice_and_waits_for_the_new_worker(box):
    size = 48 * MB
    with one_file(random_bytes(size)) as server:
        # The last quarter crawls, so the monitor splits it. The new half is slower still,
        # so it is still running when every first worker is done.
        server.rate_for = lambda start: (0 if start < size * 3 // 4 else  # 0 = no limit
                                         1.5 * MB if start == size * 3 // 4 else 1 * MB)
        engine = await run(server.base + "/split.bin", box, 4)
        assert len(engine.workers) > 4  # a split happened
        assert_intact(engine, server)
        assert server.sent <= 1.05 * size
        assert engine._downloaded_bytes == size


async def test_one_connection_means_one_connection(box):
    with one_file(random_bytes(20 * MB)) as server:
        server.rate = 5 * MB
        engine = await run(server.base + "/one.bin", box, 1)
        assert_intact(engine, server)
        assert len(server.data_gets) == 1


# ── honest size ──

async def test_precompressed_copy_does_not_shorten_the_file(box):
    with one_file(b"date,value\n2024-01-01,12345\n" * 60000) as server:
        server.gzip_when_accepted = True
        assert_intact(await run(server.base + "/table.csv", box), server)


TEXT = b"One line of a file that packs well.\n" * 60_000


@pytest.mark.parametrize("ranges, chunked", [(True, False), (False, False), (False, True)])
async def test_reply_that_was_packed_anyway_is_unpacked(box, ranges, chunked):
    """Some servers pack every reply, although we ask them not to. The user wants the file itself."""
    packed = gzip.compress(TEXT[:1_000_000]) + gzip.compress(TEXT[1_000_000:])  # two parts, as gzip allows
    with one_file(packed, ranges=ranges, chunked=chunked, headers={"Content-Encoding": "gzip"}) as server:
        engine = await run(server.base + "/notes.txt", box)
        assert (box / "notes.txt").read_bytes() == TEXT
        assert engine.file_size == len(TEXT) and files(box) == ["notes.txt"]


async def test_packed_reply_that_ends_early_is_an_error(box):
    with one_file(gzip.compress(TEXT)[:-500], ranges=False, headers={"Content-Encoding": "gzip"}) as server:
        with pytest.raises(DownloadError):
            await run(server.base + "/notes.txt", box)
    assert files(box) == []


async def test_packed_file_keeps_its_bytes(box):
    """x.tar.gz is often labelled as packed. It is what the user asked for."""
    with one_file(gzip.compress(TEXT), headers={"Content-Encoding": "gzip"}) as server:
        assert_intact(await run(server.base + "/x.tar.gz", box), server)


@pytest.mark.parametrize("encoding, works", [("identity", True), ("utf-8", True), ("br", False), ("gzip, br", False)])
async def test_packing_we_cannot_undo_is_an_error(box, encoding, works):
    with one_file(random_bytes(MB), headers={"Content-Encoding": encoding}) as server:
        if works:
            return assert_intact(await run(server.base + "/a.bin", box), server)
        with pytest.raises(DownloadError, match="packed"):
            await run(server.base + "/a.bin", box)
    assert files(box) == []


async def test_reply_without_a_length_must_have_the_size_the_server_named_before(box):
    """An HTTP/1.0 reply just ends. A cut connection looks the same as the end of the file."""
    body = random_bytes(100_000)
    head = b"HTTP/1.1 200 OK\r\nContent-Type: application/octet-stream\r\nConnection: close\r\n"
    data_replies = 0

    def serve(listener):
        nonlocal data_replies
        while True:
            try:
                client, _ = listener.accept()
            except OSError:
                return
            with client:
                asked = client.recv(65536)
                if b"bytes=0-0" in asked:
                    client.sendall(head + b"Content-Length: 100000\r\n\r\n" + body)
                elif asked:
                    data_replies += 1
                    client.sendall(head + b"\r\n" + (body[:40_000] if data_replies == 1 else body))

    with socket.create_server(("127.0.0.1", 0)) as listener:
        threading.Thread(target=serve, args=(listener,), daemon=True).start()
        engine = await run(f"http://127.0.0.1:{listener.getsockname()[1]}/old.bin", box)
    assert (box / "old.bin").read_bytes() == body
    assert engine.status == "completed" and data_replies == 2


async def test_unknown_total_is_streamed(box):
    with one_file(random_bytes(300000)) as server:
        server.unknown_total = True
        assert_intact(await run(server.base + "/unk.bin", box), server)


async def test_body_shorter_than_its_stated_length_is_never_accepted(box):
    body = random_bytes(300000)
    with one_file(body, ranges=False, claimed_size=len(body) + 1000) as server:
        with pytest.raises(DownloadError):
            await run(server.base + "/short.bin", box)
        assert files(box) == []
        server.claimed_size = None
        assert_intact(await run(server.base + "/short.bin", box), server)


async def test_empty_file(box):
    with one_file(b"") as server:
        assert_intact(await run(server.base + "/empty.txt", box), server)


# ── the file changes ──

@pytest.mark.parametrize("etag, modified, new_size", [
    (None, None, 8 * MB),                                  # nothing to compare: start over
    (None, "Wed, 02 Dec 2026 00:00:00 GMT", 8 * MB),
    (None, "Wed, 02 Dec 2026 00:00:00 GMT", 10 * MB),
    (None, "Wed, 02 Dec 2026 00:00:00 GMT", 1 * MB),       # shrunk: the old code got 416
    ('"v2"', "Tue, 01 Dec 2026 00:00:00 GMT", 8 * MB),
])
async def test_changed_between_pause_and_resume(box, etag, modified, new_size):
    with one_file(random_bytes(8 * MB, 1)) as server:
        server.rate = 0.7 * MB  # long enough for progress to be saved at least once
        if not etag:
            server.etag = None
        if not modified:
            server.last_modified = None
        url = server.base + "/latest.zip"
        assert (await run_until(url, box, 0.6)).status == "paused"
        server.body = random_bytes(new_size, 2)
        server.etag, server.last_modified, server.rate = etag, modified, 0
        assert_intact(await run(url, box), server)
        assert files(box) == ["latest.zip"]


async def test_unchanged_file_resumes_and_sends_if_range(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 2 * MB
        url = server.base + "/same.zip"
        await run_until(url, box, 0.5)
        server.rate, server.sent = 0, 0
        assert_intact(await run(url, box), server)
        assert server.sent < 5 * MB
        assert all(r.headers.get("If-Range") == '"v1"' for r in server.data_gets)


async def test_changed_during_download(box):
    with one_file(random_bytes(8 * MB, 1)) as server:
        def swap(s):
            if len(s.data_gets) >= 3 and s.etag == '"v1"':
                s.body, s.etag = random_bytes(8 * MB, 2), '"v2"'
        server.on_get = swap
        server.rate = 8 * MB
        assert_intact(await run(server.base + "/live.bin", box), server)


async def test_changed_during_download_when_the_server_cannot_tell(box):
    """No ETag and no date: parts of two versions could not be told apart, so use one reply."""
    old, new = random_bytes(8 * MB, 1), random_bytes(8 * MB, 2)
    with one_file(old, etag=None, last_modified=None, rate=8 * MB) as server:
        def swap(s):
            if len(s.data_gets) >= 3:
                s.body = new
        server.on_get = swap
        engine = await run(server.base + "/live.bin", box)
        with open(engine.filepath, "rb") as f:
            assert f.read() in (old, new)


async def test_wrong_content_range(box):
    with one_file(random_bytes(4 * MB)) as server:
        server.wrong_range = True
        assert_intact(await run(server.base + "/w.bin", box), server)


async def test_416_is_not_success(box):
    with one_file(random_bytes(4 * MB)) as server:
        server.status_for = lambda start: 416 if start >= 2 * MB else None
        assert_intact(await run(server.base + "/x416.bin", box), server)


async def test_validators_that_change_on_every_request(box):
    """Mirrors behind one address, or dates made up per request: fall back to one stream."""
    with one_file(random_bytes(4 * MB)) as server:
        count = iter(range(10**6))
        server.on_get = lambda s: setattr(s, "etag", f'"{next(count)}"')
        assert_intact(await run(server.base + "/m.bin", box), server)


async def test_short_range_replies_are_continued(box):
    with one_file(random_bytes(4 * MB)) as server:
        server.max_reply = 300000
        assert_intact(await run(server.base + "/short.bin", box), server)


# ── names ──

async def test_twenty_downloads_with_one_name(box):
    await StateManager().init_db()
    with one_file(random_bytes(700000)) as server:
        server.delay = 0.05
        engines = await asyncio.gather(*[
            run(f"{server.base}/{i}/pic.jpg", box, 2) for i in range(20)])
        assert len({e.filepath for e in engines}) == 20
        assert len(files(box)) == 20
        for e in engines:
            assert_intact(e, server)
        history = await StateManager().get_history()
        assert {h["filename"] for h in history} == set(files(box))


async def test_real_name_appears_only_when_done_and_cancel_leaves_nothing(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 2 * MB
        url = server.base + "/film.mp4"
        seen = set()
        engine = SwarmEngine(url, str(box), 4)
        task = asyncio.create_task(engine.execute())
        while engine._downloaded_bytes < 4 * MB:
            seen.update(files(box))
            await asyncio.sleep(0.05)
        assert seen == {"film.mp4" + PART}
        engine.cancel()
        await task
        assert engine.status == "cancelled"
        assert files(box) == []
        assert await StateManager().get_all_downloads() == []


async def test_file_saved_under_the_name_meanwhile_is_kept(box):
    with one_file(random_bytes(4 * MB)) as server:
        server.on_get = lambda s: (box / "r.bin").write_bytes(b"mine")
        engine = await run(server.base + "/r.bin", box)
        assert_intact(engine, server)
        assert engine.filename == "r (1).bin"
        assert (box / "r.bin").read_bytes() == b"mine"


@pytest.mark.parametrize("os_name", ["nt", "posix"])
async def test_move_to_category_never_replaces(box, monkeypatch, os_name):
    if os_name == "nt" and os.name != "nt":
        pytest.skip("Windows rename")
    from types import SimpleNamespace
    import core.utils
    (box / "Archive").mkdir()
    (box / "Archive" / "f.zip").write_bytes(b"mine")
    with one_file(random_bytes(100000)) as server:
        engine = await run(server.base + "/f.zip", box)
        real = core.utils._rename_new
        fake_os = SimpleNamespace(**{k: getattr(os, k) for k in dir(os)})
        fake_os.name = os_name

        def with_branch(src, dst):
            monkeypatch.setattr(core.utils, "os", fake_os)
            try:
                real(src, dst)
            finally:
                monkeypatch.setattr(core.utils, "os", os)
        monkeypatch.setattr(core.utils, "_rename_new", with_branch)
        await engine.move_to(str(box / "Archive"))
        assert_intact(engine, server)
        assert (box / "Archive" / "f.zip").read_bytes() == b"mine"
        assert files(box) == ["Archive"]
        row = await StateManager().get_download(engine.download_id)
        assert row["filepath"] == engine.filepath
        assert row["filename"] == "f (1).zip"


async def test_partial_from_an_older_version_is_not_resumed_or_deleted(box):
    with one_file(random_bytes(2 * MB)) as server:
        url = server.base + "/old.zip"
        (box / "old.zip").write_bytes(b"\0" * 2 * MB)
        state = StateManager()
        await state.init_db()
        await state.create_download(card(url), url, "old.zip", str(box / "old.zip"), 2 * MB, 1, True,
                                    server.etag, server.last_modified)
        engine = await run(url, box)
        assert_intact(engine, server)
        assert engine.filename == "old (1).zip"
        assert (box / "old.zip").read_bytes() == b"\0" * 2 * MB


async def test_same_url_twice_at_once_gives_two_good_files(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 1 * MB
        url = server.base + "/twice.bin"
        first = asyncio.create_task(run(url, box, download_id="one"))
        await asyncio.sleep(1)
        second = asyncio.create_task(run(url, box, download_id="two"))
        for engine in await asyncio.gather(first, second):
            assert_intact(engine, server)
        assert files(box) == ["twice (1).bin", "twice.bin"]


async def test_login_page_during_resume_keeps_the_part_file(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 0.7 * MB
        url = server.base + "/wifi.zip"
        await run_until(url, box, 0.9)
        server.content_type, server.ranges = "text/html", False
        with pytest.raises(DownloadError, match="web page"):
            await run(url, box)
        assert files(box) == ["wifi.zip" + PART]
        server.content_type, server.ranges, server.rate, server.sent = "application/zip", True, 0, 0
        assert_intact(await run(url, box), server)
        assert server.sent < 3 * MB


# ── retries ──

async def test_url_works_again_after_retries_ran_out(box):
    with one_file(random_bytes(3 * MB)) as server:
        server.status_for = lambda start: 503
        with pytest.raises(DownloadError, match="503"):
            await run(server.base + "/r.zip", box)
        server.status_for = None
        assert_intact(await run(server.base + "/r.zip", box), server)


async def test_progress_resets_the_retry_count(box):
    with one_file(random_bytes(3 * MB)) as server:
        # Each reply breaks after 256 KB: more breaks than max_retries, but always progress.
        server.faults.extend([Drop(256 * 1024)] * 11)
        assert_intact(await run(server.base + "/drops.bin", box, 1), server)


async def test_endless_429_is_an_error(box):
    with one_file(random_bytes(MB)) as server:
        server.ranges = False
        server.status_for = lambda start: 429
        with pytest.raises(DownloadError):
            await run(server.base + "/busy.bin", box)
        assert files(box) == []


# ── memory ──

async def test_write_buffer_is_bounded_on_a_slow_disk(box, monkeypatch):
    import time
    monkeypatch.setitem(core.config.DEFAULT_CONFIG, "write_buffer_size", 8 * MB)
    real = WriteAheadBuffer._write_batch
    peak = 0

    def slow(self, batch):
        nonlocal peak
        in_flight = sum(len(b[1]) for b in batch)
        queued = sum(len(b[1]) for b in list(self._pending))
        peak = max(peak, in_flight + queued)
        time.sleep(in_flight / (40 * MB))
        peak = max(peak, in_flight + sum(len(b[1]) for b in list(self._pending)))
        real(self, batch)
    monkeypatch.setattr(WriteAheadBuffer, "_write_batch", slow)
    with one_file(random_bytes(64 * MB)) as server:
        assert_intact(await run(server.base + "/mem.bin", box, 8), server)
    assert peak <= 8 * MB + 8 * MB  # the limit, plus one read per connection


# ── web pages ──

@pytest.mark.parametrize("length", [True, False])
async def test_login_page_is_not_saved_as_a_zip(box, length):
    with one_file(b"<html>Please sign in</html>") as server:
        server.ranges = False
        server.chunked = not length
        server.content_type = "text/html; charset=utf-8"
        with pytest.raises(DownloadError, match="web page"):
            await run(server.base + "/expired.zip", box)
        assert files(box) == []
        assert_intact(await run(server.base + "/expired.zip", box, allow_web_page=True), server)
        assert_intact(await run(server.base + "/page.html", box), server)
        server.headers = {"Content-Disposition": 'attachment; filename="real.zip"'}
        assert_intact(await run(server.base + "/x", box), server)


# ── Pause, resume and other processes ──

async def test_a_resumed_download_can_be_paused_and_cancelled(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 0.7 * MB
        url = server.base + "/a.zip"
        await run_until(url, box, 0.3)
        engine = SwarmEngine(url, str(box), 4, card(url))
        task = asyncio.create_task(engine.execute())
        await asyncio.sleep(1)
        engine.pause()
        await task
        assert (await StateManager().get_download(card(url)))["status"] == "paused"
        await discard_download(card(url))  # what cancel_download does for a paused download
        assert files(box) == []
        assert await StateManager().get_all_downloads() == []


async def test_resume_right_after_pause_continues_the_same_part(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 0.05 * MB
        url = server.base + "/j.zip"
        first = SwarmEngine(url, str(box), 4, download_id="card")
        task = asyncio.create_task(first.execute())
        await asyncio.sleep(1)
        first.pause()
        server.rate = 0
        assert_intact(await run(url, box, download_id="card"), server)
        await task
        assert files(box) == ["j.zip"]


async def test_login_page_during_resume_when_the_url_has_no_extension(box):
    with one_file(random_bytes(8 * MB)) as server:
        server.rate = 0.7 * MB
        server.headers = {"Content-Disposition": 'attachment; filename="setup.exe"'}
        url = server.base + "/get?id=5"
        await run_until(url, box, 0.5)
        server.content_type, server.ranges, server.headers = "text/html", False, {}
        with pytest.raises(DownloadError, match="web page"):
            await run(url, box)
        assert files(box) == ["setup.exe" + PART]


async def test_one_failed_fsync_fails_the_download(box, monkeypatch):
    """Linux reports lost pages on one fsync only. The next one succeeds."""
    import core.algorithm
    real, calls = os.fsync, []

    def first_fails(fd):
        calls.append(fd)
        if len(calls) == 1:
            raise OSError(errno.EIO, "Input/output error")
        real(fd)
    monkeypatch.setattr(core.algorithm.os, "fsync", first_fails)
    with one_file(random_bytes(12 * MB)) as server:
        server.rate = 1 * MB  # about 3 s, so the first save happens during the transfer
        with pytest.raises(DownloadError, match="Input/output"):
            await run(server.base + "/c.bin", box)
        row, = await StateManager().get_all_downloads()
        assert row["downloaded_bytes"] == 0  # nothing was proved to be on disk


async def test_zero_write_buffer_does_not_hang(box, monkeypatch):
    monkeypatch.setitem(core.config.DEFAULT_CONFIG, "write_buffer_size", 0)
    with one_file(random_bytes(MB)) as server:
        assert_intact(await asyncio.wait_for(run(server.base + "/b.bin", box), 20), server)


async def test_part_file_replaced_by_another_process_is_not_published(box, monkeypatch):
    real = SwarmEngine._download_ranges

    async def then_replaced(self, session):
        await real(self, session)
        (box / "other").write_bytes(b"\0" * self.file_size)
        os.replace(box / "other", self._part_path)
    monkeypatch.setattr(SwarmEngine, "_download_ranges", then_replaced)
    with one_file(random_bytes(MB)) as server:
        with pytest.raises(DownloadError, match="Another FrostFlow"):
            await run(server.base + "/x.bin", box)
        assert files(box) == ["x.bin" + PART]  # not ours, so not published and not deleted


# ── A stop works at once, whatever the engine is waiting for ──

@pytest.mark.parametrize("stop,status,left", [("pause", "paused", ["w.zip" + PART]), ("cancel", "cancelled", [])])
async def test_a_stop_does_not_wait_for_retry_after(box, stop, status, left):
    with one_file(random_bytes(4 * MB)) as server:
        server.faults.extend([Status(429, retry_after=60)] * 50)
        engine = SwarmEngine(server.base + "/w.zip", str(box), 4)
        task = asyncio.create_task(engine.execute())
        while not server.data_gets:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
        started = time.monotonic()
        getattr(engine, stop)()
        assert await task == status
        assert time.monotonic() - started < 1
        assert files(box) == left


async def test_pause_of_a_silent_server_keeps_every_byte_received(box):
    with one_file(random_bytes(4 * MB)) as server:
        server.hold_after = 300_000
        url = server.base + "/s.zip"
        engine = SwarmEngine(url, str(box), 4, card(url))
        task = asyncio.create_task(engine.execute())
        while sum(w.downloaded for w in engine.workers) < 4 * 300_000:
            await asyncio.sleep(0.02)
        started = time.monotonic()
        engine.pause()
        assert await task == "paused" and time.monotonic() - started < 1
        row = await StateManager().get_download(engine.download_id)
        assert row["downloaded_bytes"] == 4 * 300_000
        server.hold_after = None
        server.release.set()
        old = len(server.data_gets)
        assert_intact(await run(url, box), server)
        assert sum(r.sent for r in server.data_gets[old:]) == 4 * MB - 4 * 300_000


@pytest.mark.parametrize("stop,status", [("pause", "paused"), ("cancel", "cancelled")])
async def test_stop_while_hashing(box, monkeypatch, stop, status):
    import core.engine
    real, started = core.engine.compute_file_hash, []

    def slow(path, algorithm, size, should_stop):
        started.append(path)

        def wait():
            time.sleep(0.05)
            return should_stop()
        return real(path, algorithm, 4096, wait)
    monkeypatch.setattr(core.engine, "compute_file_hash", slow)
    with one_file(random_bytes(4 * MB)) as server:
        url = server.base + "/h.zip"
        engine = SwarmEngine(url, str(box), 4, card(url))
        task = asyncio.create_task(engine.execute())
        while not started:
            await asyncio.sleep(0.02)
        getattr(engine, stop)()
        assert await asyncio.wait_for(task, 2) == status
        monkeypatch.setattr(core.engine, "compute_file_hash", real)
        if stop == "cancel":
            assert files(box) == []
        else:
            before = server.sent
            assert_intact(await run(url, box), server)
            assert server.sent == before  # every byte was already here


async def test_stop_before_the_start(box):
    with one_file(random_bytes(MB)) as server:
        engine = SwarmEngine(server.base + "/n.zip", str(box), 4)
        engine.cancel()
        assert await engine.execute() == "cancelled" and files(box) == []


async def test_stopping_the_program_keeps_the_part_file(box):
    """Ctrl+C cancels the task that awaits execute()."""
    with one_file(random_bytes(4 * MB)) as server:
        server.rate = 0.3 * MB
        url = server.base + "/c.zip"
        engine = SwarmEngine(url, str(box), 4, card(url))
        task = asyncio.create_task(engine.execute())
        while engine._downloaded_bytes < MB:
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        row = await StateManager().get_download(engine.download_id)
        assert row["status"] == "paused" and row["downloaded_bytes"] >= MB * 0.9
        server.rate = 0
        assert_intact(await run(url, box), server)


def test_a_server_cannot_ask_for_an_endless_wait():
    from types import SimpleNamespace
    from core.engine import _parse_retry_after

    def wait(**headers):
        return _parse_retry_after(SimpleNamespace(headers={k.replace("_", "-"): v for k, v in headers.items()}))
    assert wait(Retry_After="86400") == 120 and wait(Retry_After="3") == 3 and wait(Retry_After="-5") == 0
    assert wait(X_RateLimit_Reset=str(time.time() + 9e9)) == 120
    assert wait() is None and wait(Retry_After="nan") is None and wait(Retry_After="soon") is None
