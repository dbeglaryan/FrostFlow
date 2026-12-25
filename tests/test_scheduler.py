"""Tests for core/scheduler.py — DownloadScheduler singleton, scheduling, cancellation."""

import os
import json
import time
import pytest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch, MagicMock

from core import scheduler as scheduler_module
from core.scheduler import DownloadScheduler, SCHEDULE_PATH
from tests.conftest import wait_for


@pytest.fixture
def scheduler(tmp_path):
    """Create a fresh DownloadScheduler using a temp schedule file."""
    schedule_path = str(tmp_path / "schedule.json")
    schedule_dir = str(tmp_path)

    DownloadScheduler._instance = None

    with patch("core.scheduler.SCHEDULE_PATH", schedule_path), \
         patch("core.scheduler.SCHEDULE_DIR", schedule_dir):
        sched = DownloadScheduler()
        yield sched, schedule_path

    DownloadScheduler._instance = None


class TestSingleton:
    def test_singleton_returns_same_instance(self, tmp_path):
        schedule_path = str(tmp_path / "schedule.json")
        with patch("core.scheduler.SCHEDULE_PATH", schedule_path), \
             patch("core.scheduler.SCHEDULE_DIR", str(tmp_path)):
            DownloadScheduler._instance = None
            a = DownloadScheduler()
            b = DownloadScheduler()
            assert a is b
            DownloadScheduler._instance = None


class TestScheduleDownload:
    def test_schedule_returns_id(self, scheduler):
        sched, _ = scheduler
        sid = sched.schedule_download(
            url="https://example.com/file.zip",
            scheduled_time="2026-12-01T03:00:00",
        )
        assert isinstance(sid, str)
        assert len(sid) == 12

    def test_scheduled_appears_in_list(self, scheduler):
        sched, _ = scheduler
        sid = sched.schedule_download(
            url="https://example.com/file.zip",
            scheduled_time="2026-12-01T03:00:00",
        )
        all_scheduled = sched.get_scheduled()
        assert any(e["id"] == sid for e in all_scheduled)

    def test_schedule_persists_to_file(self, scheduler):
        sched, schedule_path = scheduler
        with patch("core.scheduler.SCHEDULE_PATH", schedule_path):
            sched.schedule_download(
                url="https://example.com/file.zip",
                scheduled_time="2026-12-01T03:00:00",
            )
        assert os.path.exists(schedule_path)
        with open(schedule_path) as f:
            data = json.load(f)
        assert len(data) >= 1


class TestCancelScheduled:
    def test_cancel_existing(self, scheduler):
        sched, _ = scheduler
        sid = sched.schedule_download(
            url="https://example.com/file.zip",
            scheduled_time="2026-12-01T03:00:00",
        )
        result = sched.cancel_scheduled(sid)
        assert result is True
        entry = [e for e in sched.get_scheduled() if e["id"] == sid][0]
        assert entry["status"] == "cancelled"

    def test_cancel_nonexistent_returns_false(self, scheduler):
        sched, _ = scheduler
        result = sched.cancel_scheduled("nonexistent_id")
        assert result is False


class TestGetPending:
    def test_pending_excludes_cancelled(self, scheduler):
        sched, _ = scheduler
        sid1 = sched.schedule_download("https://a.com/1", "2026-12-01T01:00:00")
        sid2 = sched.schedule_download("https://a.com/2", "2026-12-01T02:00:00")
        sched.cancel_scheduled(sid1)
        pending = sched.get_pending()
        ids = [e["id"] for e in pending]
        assert sid1 not in ids
        assert sid2 in ids

    def test_pending_with_mocked_time(self, scheduler):
        sched, _ = scheduler
        # Schedule in the past
        past_time = (datetime.now() - timedelta(hours=1)).isoformat()
        sid = sched.schedule_download("https://a.com/past", past_time)
        pending = sched.get_pending()
        # Should still be pending (check_and_run hasn't been called)
        assert any(e["id"] == sid for e in pending)


class TestRemoveScheduled:
    def test_remove_existing(self, scheduler):
        sched, _ = scheduler
        sid = sched.schedule_download("https://a.com/1", "2026-12-01T01:00:00")
        result = sched.remove_scheduled(sid)
        assert result is True
        assert not any(e["id"] == sid for e in sched.get_scheduled())

    def test_remove_nonexistent_returns_false(self, scheduler):
        sched, _ = scheduler
        result = sched.remove_scheduled("nonexistent")
        assert result is False


class TestCheckAndRun:
    def test_due_download_triggers_callback(self, scheduler):
        sched, _ = scheduler
        past_time = (datetime.now() - timedelta(hours=1)).isoformat()
        sid = sched.schedule_download("https://a.com/due", past_time)

        callback = MagicMock()
        sched.check_and_run(download_callback=callback)

        callback.assert_called_once()
        args = callback.call_args[0]
        assert args[0] == "https://a.com/due"

    def test_future_download_not_triggered(self, scheduler):
        sched, _ = scheduler
        future_time = (datetime.now() + timedelta(hours=24)).isoformat()
        sched.schedule_download("https://a.com/future", future_time)

        callback = MagicMock()
        sched.check_and_run(download_callback=callback)

        callback.assert_not_called()


# ── The window's schedule ──

def stamp(**delta):
    """The format the page sends."""
    t = datetime.now(timezone.utc) + timedelta(**delta)
    return t.isoformat(timespec="milliseconds").replace("+00:00", "Z")


@pytest.fixture
def restart(monkeypatch):
    monkeypatch.setattr(scheduler_module, "CHECK_INTERVAL", 0.05)
    made = []

    def make():
        DownloadScheduler._instance = None
        made.append(DownloadScheduler())
        return made[-1]
    yield make
    for s in made:
        s.stop()


def test_a_time_from_the_page_fires_after_a_restart(restart):
    restart().schedule_download("u", stamp(seconds=1))
    later, ran = restart(), []
    later.start(lambda url, dest, rule: ran.append(url))
    assert ran == []
    wait_for(lambda: ran == ["u"], 5)
    wait_for(lambda: later.get_open() == [], 5)


def test_old_entries_are_missed_not_started(restart):
    s = restart()
    s.schedule_download("old", stamp(days=-3))
    s.schedule_download("naive", (datetime.now() - timedelta(days=1)).isoformat())
    s.schedule_download("daily", stamp(days=-3), recurrence="daily")
    s.schedule_download("crashed", stamp(seconds=30))
    s._schedules[-1]["status"] = "running"
    s._save()
    later, ran = restart(), []
    later.start(lambda url, dest, rule: ran.append(url))
    time.sleep(0.3)
    assert ran == []
    state = {e["url"]: e["status"] for e in later.get_scheduled()}
    assert state == {"old": "missed", "naive": "missed", "daily": "pending", "crashed": "missed"}
    old = next(e for e in later.get_open() if e["url"] == "old")
    assert later.run_now(old["id"]) and ran == ["old"]


def test_a_start_that_fails_is_shown_and_not_repeated(restart):
    s, tries = restart(), []

    def bad(*args):
        tries.append(1)
        raise ValueError("no")
    s.schedule_download("u", stamp(seconds=-1))
    s.start(bad)
    time.sleep(0.3)
    assert len(tries) == 1 and [e["status"] for e in s.get_open()] == ["missed"]


def test_one_bad_entry_does_not_stop_the_others(restart):
    s, ran = restart(), []
    s.schedule_download("bad", "not a time")
    s.schedule_download("good", stamp(seconds=-1))
    s.check_and_run(lambda url, dest, rule: ran.append(url))
    assert ran == ["good"]


def test_only_one_window_runs_the_schedule(restart):
    first = restart()
    assert first.start(print)
    second = restart()
    assert not second.start(print) and not second.is_running
    first.stop()
    assert second.start(print)


def test_a_broken_file_is_kept_aside(restart):
    with open(scheduler_module.SCHEDULE_PATH, "wb") as f:
        f.write(b"[\xff\xfe")
    assert restart().get_scheduled() == []
    assert os.path.exists(scheduler_module.SCHEDULE_PATH + ".bad")


def test_window_schedules_run_as_jobs(gui, faults, restart, tmp_path):
    restart()
    gui.main._scheduler().start(gui.main._run_scheduled)
    faults.add("/a.bin", b"x" * 1000)
    assert gui.main.schedule_download(faults.url("/a.bin"), stamp(seconds=0.5)) is None
    assert "Playlists" in gui.main.schedule_download("https://www.youtube.com/playlist?list=x", stamp(seconds=1))
    wait_for(lambda: gui.eel.named("download_completed"), 10)
    assert (tmp_path / "dl" / "a.bin").read_bytes() == b"x" * 1000
    wait_for(lambda: gui.eel.named("load_scheduled_downloads")[-1] == ([],), 5)
