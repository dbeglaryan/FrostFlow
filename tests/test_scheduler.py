"""Tests for core/scheduler.py — DownloadScheduler singleton, scheduling, cancellation."""

import os
import json
import pytest
from datetime import datetime, timedelta
from unittest.mock import patch, MagicMock

from core.scheduler import DownloadScheduler, SCHEDULE_PATH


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
