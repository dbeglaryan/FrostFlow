"""Tests for core/state_manager.py — async DB operations with temp SQLite files."""

import os
import pytest
import asyncio
from unittest.mock import patch, AsyncMock, MagicMock

from core.state_manager import StateManager


@pytest.fixture
def state_mgr(tmp_path):
    """Create a fresh StateManager using a temp DB path."""
    db_path = str(tmp_path / "test_state.db")
    StateManager._instance = None
    mgr = StateManager()
    mgr._initialized = False
    with patch("core.state_manager.DB_PATH", db_path):
        yield mgr, db_path
    StateManager._instance = None


@pytest.mark.asyncio
async def test_init_db_creates_tables(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        assert mgr._initialized is True
        assert os.path.exists(db_path)


@pytest.mark.asyncio
async def test_create_and_get_download(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download(
            download_id="test123",
            url="https://example.com/file.zip",
            filename="file.zip",
            filepath="/tmp/file.zip",
            file_size=1024,
        )
        row = await mgr.get_download("test123")
        assert row is not None
        assert row["id"] == "test123"
        assert row["url"] == "https://example.com/file.zip"
        assert row["filename"] == "file.zip"
        assert row["file_size"] == 1024
        assert row["status"] == "downloading"


@pytest.mark.asyncio
async def test_get_download_returns_none_for_missing(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        row = await mgr.get_download("nonexistent")
        assert row is None


@pytest.mark.asyncio
async def test_update_download_progress(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download(
            download_id="dl1",
            url="https://example.com/f.zip",
            filename="f.zip",
            filepath="/tmp/f.zip",
            file_size=10000,
        )
        await mgr.update_download_progress("dl1", 5000)
        row = await mgr.get_download("dl1")
        assert row["downloaded_bytes"] == 5000


@pytest.mark.asyncio
async def test_update_download_status_completed(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download(
            download_id="dl2",
            url="https://example.com/f.zip",
            filename="f.zip",
            filepath="/tmp/f.zip",
        )
        await mgr.update_download_status("dl2", "completed")
        row = await mgr.get_download("dl2")
        assert row["status"] == "completed"
        assert row["completed_at"] is not None


@pytest.mark.asyncio
async def test_update_download_status_error(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download(
            download_id="dl3",
            url="https://example.com/f.zip",
            filename="f.zip",
            filepath="/tmp/f.zip",
        )
        await mgr.update_download_status("dl3", "error", error_message="Connection refused")
        row = await mgr.get_download("dl3")
        assert row["status"] == "error"
        assert row["error_message"] == "Connection refused"


@pytest.mark.asyncio
async def test_get_all_downloads_no_filter(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download("a1", "https://a.com/1", "1.zip", "/tmp/1.zip")
        await mgr.create_download("a2", "https://a.com/2", "2.zip", "/tmp/2.zip")
        results = await mgr.get_all_downloads()
        assert len(results) == 2


@pytest.mark.asyncio
async def test_get_all_downloads_with_status_filter(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download("b1", "https://b.com/1", "1.zip", "/tmp/1.zip")
        await mgr.create_download("b2", "https://b.com/2", "2.zip", "/tmp/2.zip")
        await mgr.update_download_status("b2", "completed")
        results = await mgr.get_all_downloads(status="completed")
        assert len(results) == 1
        assert results[0]["id"] == "b2"


@pytest.mark.asyncio
async def test_delete_download(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.create_download("del1", "https://d.com/f", "f.zip", "/tmp/f.zip")
        await mgr.delete_download("del1")
        row = await mgr.get_download("del1")
        assert row is None


@pytest.mark.asyncio
async def test_add_to_history_and_get_history(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.add_to_history(
            url="https://example.com/file.zip",
            filename="file.zip",
            file_size=2048,
            duration=10.5,
            avg_speed=195.0,
        )
        history = await mgr.get_history()
        assert len(history) == 1
        assert history[0]["filename"] == "file.zip"
        assert history[0]["file_size"] == 2048


@pytest.mark.asyncio
async def test_clear_history(state_mgr):
    mgr, db_path = state_mgr
    with patch("core.state_manager.DB_PATH", db_path):
        await mgr.init_db()
        await mgr.add_to_history("https://a.com", "a.zip", 100, 1.0, 100.0)
        await mgr.add_to_history("https://b.com", "b.zip", 200, 2.0, 100.0)
        await mgr.clear_history()
        history = await mgr.get_history()
        assert len(history) == 0
