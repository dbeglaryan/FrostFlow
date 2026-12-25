"""Exact rules that loose assertions elsewhere let slip."""

from datetime import datetime, timedelta

from core import compressor
from core.scheduler import DownloadScheduler, parse_time
from core.state_manager import StateManager
from core.utils import format_size


def test_a_kilobyte_is_1024_bytes():
    assert format_size(1024) == "1.0 KB"
    assert format_size(1000) != format_size(1024)


def test_higher_quality_means_lower_crf():
    low, medium, high = (compressor.VIDEO_QUALITY_PRESETS[q] for q in ("low", "medium", "high"))
    assert low[0] > medium[0] > high[0] and low[1] > medium[1] > high[1]


def test_daily_download_moves_one_day():
    due = datetime.now().replace(microsecond=0) - timedelta(hours=1)
    scheduler = DownloadScheduler()
    scheduler.schedule_download("http://127.0.0.1/a", due.isoformat(), recurrence="daily")
    scheduler.check_and_run(lambda *a: None)
    entry, = scheduler.get_scheduled()
    assert entry["status"] == "pending"
    assert parse_time(entry["scheduled_time"]) == parse_time((due + timedelta(days=1)).isoformat())


def test_a_scheduled_start_that_fails_is_missed_not_done():
    def fail(*args):
        raise RuntimeError("no network")
    scheduler = DownloadScheduler()
    scheduler.schedule_download("http://127.0.0.1/a", "2020-01-01T00:00:00")
    scheduler.check_and_run(fail)
    entry, = scheduler.get_scheduled()
    assert (entry["status"], entry["run_count"]) == ("missed", 0)


async def test_state_rows():
    state = StateManager()
    await state.init_db()
    await state.create_download("d", "http://127.0.0.1/a", "a", "/a", 10)
    await state.save_progress("d", [(0, 0, 4, 5, "completed", 0, None), (1, 5, 9, 2, "paused", 0, None)])
    assert [c["downloaded_bytes"] for c in await state.get_chunks("d")] == [5, 2]
    await state.delete_download("d")
    assert await state.get_chunks("d") == []


async def test_history_is_newest_first(monkeypatch):
    from core import state_manager
    state = StateManager()
    await state.init_db()
    for when, name in ((100, "old"), (200, "new")):
        monkeypatch.setattr(state_manager.time, "time", lambda when=when: when)
        await state.add_to_history("http://127.0.0.1/a", name, 1, 1, 1)
    assert [h["filename"] for h in await state.get_history()] == ["new", "old"]
