"""Real downloads through SwarmEngine against a faulty local server.

Every success case compares the saved file with the source byte for byte.
"""

import asyncio
import json
import os
import sqlite3
import time

import pytest

from core import state_manager
from core.engine import DownloadError, SwarmEngine
from tests.fault_server import Drop, IgnoreRange, Status, random_bytes

MB = 1 << 20


async def fetch(url):
    engine = SwarmEngine(url, download_id="card")
    await asyncio.wait_for(engine.execute(), 30)
    return engine


def saved(engine):
    with open(engine.filepath, "rb") as f:
        return f.read()


async def until(check, timeout=10):
    end = time.time() + timeout
    while not check():
        assert time.time() < end, "timed out"
        await asyncio.sleep(0.01)


def rows(sql):
    with sqlite3.connect(state_manager.DB_PATH) as db:
        return db.execute(sql).fetchall()


# ── Fresh downloads ──

@pytest.mark.parametrize("size", [2, 512 * 1024 - 1, 512 * 1024, 2 * MB + 3, 4 * MB])
async def test_fresh_download_is_byte_equal(faults, settings, size):
    faults.add("/a.bin", random_bytes(size))
    engine = await fetch(faults.url("/a.bin"))
    assert saved(engine) == random_bytes(size)
    assert faults.bytes_sent("/a.bin") == size          # nothing fetched twice
    assert len(faults.data_requests("/a.bin")) == min(4, max(1, size // (512 * 1024)))
    assert rows("SELECT status FROM downloads") == [("completed",)]
    assert rows("SELECT filename, file_size FROM history") == [("a.bin", size)]


@pytest.mark.parametrize("options", [
    {"ranges": False},
    {"head_status": 405},
    {"head_status": 403},
    {"chunked": True, "head_status": 405},
    {"faults": [IgnoreRange()] * 4},
], ids=["no-range", "head-405", "head-403", "no-size", "range-ignored"])
async def test_awkward_but_correct_servers(faults, settings, options):
    faults.add("/a.bin", random_bytes(3 * MB), **options)
    assert saved(await fetch(faults.url("/a.bin"))) == random_bytes(3 * MB)


async def test_bandwidth_limit_slows_one_connection(faults, settings):
    settings(bandwidth_limit=MB, max_connections_per_download=1)
    faults.add("/a.bin", random_bytes(2 * MB))
    started = time.time()
    await fetch(faults.url("/a.bin"))
    assert time.time() - started > 1  # less than 2 s, because the first bytes are not held back


# ── Retries ──

async def test_dropped_connection_continues_where_it_stopped(faults, settings):
    settings(max_connections_per_download=1)
    faults.add("/a.bin", random_bytes(3 * MB), faults=[Drop(after=MB)])
    engine = await fetch(faults.url("/a.bin"))
    assert saved(engine) == random_bytes(3 * MB)
    first, second = faults.data_requests("/a.bin")
    start = int(second.range.removeprefix("bytes=").split("-")[0])
    assert 0 < start <= first.sent


async def test_503_is_retried(faults, settings):
    faults.add("/a.bin", random_bytes(3 * MB), faults=[Status(503), Status(503)])
    assert saved(await fetch(faults.url("/a.bin"))) == random_bytes(3 * MB)


async def test_429_waits_for_retry_after(faults, settings):
    settings(max_connections_per_download=1)
    faults.add("/a.bin", random_bytes(MB), faults=[Status(429, retry_after=0.6)])
    assert saved(await fetch(faults.url("/a.bin"))) == random_bytes(MB)
    first, second = faults.data_requests("/a.bin")
    assert second.time - first.time >= 0.55  # the clock of Windows moves in steps of 0.016 s


async def test_404_on_the_data_request_is_not_retried(faults, settings):
    settings(max_connections_per_download=1)
    faults.add("/a.bin", random_bytes(MB), faults=[Status(404)] * 10)
    with pytest.raises(DownloadError, match="404"):
        await fetch(faults.url("/a.bin"))
    assert len(faults.data_requests("/a.bin")) == 1


async def test_missing_file_fails_and_writes_nothing(faults, settings, tmp_path):
    with pytest.raises(DownloadError, match="404"):
        await fetch(faults.url("/missing.bin"))
    assert os.listdir(tmp_path / "dl") == []


async def test_gives_up_after_max_retries(faults, settings):
    settings(max_connections_per_download=1)
    faults.add("/a.bin", random_bytes(MB), faults=[Status(503)] * 50)
    with pytest.raises(DownloadError):
        await fetch(faults.url("/a.bin"))
    assert len(faults.data_requests("/a.bin")) == 3     # first try + max_retries
    assert rows("SELECT status FROM downloads") == [("error",)]


# ── Resume ──

def half_done(url, path, body, etag='"v1"', last_modified="Tue, 01 Dec 2026 00:00:00 GMT"):
    """The state a stopped download leaves: two chunks, half of each on disk."""
    state_manager.StateManager().init_db_sync()
    size, half, quarter = len(body), len(body) // 2, len(body) // 4
    part = f"{path}.frostflow.part"
    with open(part, "wb") as f:
        f.truncate(size)
        for start in (0, half):
            f.seek(start)
            f.write(body[start:start + quarter])
    now = time.time()
    with sqlite3.connect(state_manager.DB_PATH) as db:
        db.execute("INSERT INTO downloads (id, url, filename, filepath, file_size, downloaded_bytes, status,"
                   " supports_range, etag, last_modified, created_at, updated_at)"
                   " VALUES ('card', ?, ?, ?, ?, ?, 'paused', 1, ?, ?, ?, ?)",
                   (url, os.path.basename(path), part, size, half, etag, last_modified, now, now))
        db.executemany("INSERT INTO chunks (download_id, chunk_index, start_byte, end_byte, downloaded_bytes,"
                       " status, updated_at) VALUES ('card', ?, ?, ?, ?, 'downloading', ?)",
                       [(0, 0, half - 1, quarter, now), (1, half, size - 1, quarter, now)])


async def test_resume_fetches_only_the_missing_bytes(faults, settings, tmp_path):
    body = random_bytes(4 * MB)
    faults.add("/a.bin", body)
    half_done(faults.url("/a.bin"), tmp_path / "dl" / "a.bin", body)
    engine = await fetch(faults.url("/a.bin"))
    assert engine.filepath == str(tmp_path / "dl" / "a.bin")
    assert saved(engine) == body
    assert faults.bytes_sent("/a.bin") == 2 * MB


async def test_changed_etag_starts_again(faults, settings, tmp_path):
    new = random_bytes(4 * MB, seed=2)
    faults.add("/a.bin", new, etag='"v2"')
    half_done(faults.url("/a.bin"), tmp_path / "dl" / "a.bin", random_bytes(4 * MB))
    assert saved(await fetch(faults.url("/a.bin"))) == new


async def test_pause_then_resume(faults, settings):
    body = random_bytes(4 * MB)
    res = faults.add("/a.bin", body, hold_after=300_000)
    engine = SwarmEngine(faults.url("/a.bin"), download_id="card")
    job = asyncio.create_task(engine.execute())
    await until(lambda: faults.bytes_sent("/a.bin") >= 4 * 300_000)
    engine.pause()
    res.release.set()
    await asyncio.wait_for(job, 10)
    assert rows("SELECT status FROM downloads") == [("paused",)]
    assert saved(await fetch(faults.url("/a.bin"))) == body


async def test_progress_is_always_valid_json(faults, settings):
    """The window waits for an answer to each message, so one it cannot read freezes the card."""
    faults.add("/a.bin", random_bytes(2 * MB), rate=MB)
    events = []
    await SwarmEngine(faults.url("/a.bin")).execute(events.append)
    assert events
    for event in events:
        json.dumps(event, allow_nan=False)


# ── What a crash would leave ──

async def test_saved_progress_never_exceeds_what_is_on_disk(faults, settings):
    """Reads the database and the file mid-download: exactly what a crash would leave."""
    settings(max_connections_per_download=1, flush_interval=0.7)
    body = random_bytes(4 * MB)
    faults.add("/a.bin", body, rate=MB)
    engine = SwarmEngine(faults.url("/a.bin"))
    job = asyncio.create_task(engine.execute())
    chunks = []
    while not job.done() and not any(count for _, count in chunks):
        await asyncio.sleep(0.05)
        chunks = rows("SELECT start_byte, downloaded_bytes FROM chunks")
    with open(engine._part_path, "rb") as f:
        on_disk = f.read()
    engine.cancel()
    await asyncio.wait_for(job, 10)
    for start, count in chunks:
        assert on_disk[start:start + count] == body[start:start + count]


async def test_unknown_size_is_recorded(faults, settings):
    faults.add("/a.bin", random_bytes(MB), chunked=True, head_status=405)
    await fetch(faults.url("/a.bin"))
    assert rows("SELECT filename, file_size FROM history") == [("a.bin", MB)]
