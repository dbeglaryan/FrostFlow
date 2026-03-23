"""Shared fixtures for the Frostflow test suite."""

import os
import json
import pytest
from unittest.mock import patch, MagicMock


@pytest.fixture
def tmp_dir(tmp_path):
    """Provide a temporary directory for test artifacts."""
    return tmp_path


@pytest.fixture
def tmp_config_path(tmp_path):
    """Provide a temporary path for config file."""
    return str(tmp_path / "config.json")


@pytest.fixture
def mock_config(tmp_path):
    """Provide a fresh Config instance that reads/writes to a temp directory."""
    from core.config import Config, DEFAULT_CONFIG

    # Reset singleton for isolation
    Config._instance = None
    cfg = Config()

    config_path = str(tmp_path / "config.json")
    with patch("core.config.CONFIG_PATH", config_path):
        cfg.load()
        yield cfg

    # Reset singleton after test
    Config._instance = None


@pytest.fixture
def mock_state_db(tmp_path):
    """Provide a temp DB path for StateManager tests."""
    db_path = str(tmp_path / "test_state.db")
    return db_path


@pytest.fixture(autouse=True)
def reset_config_singleton():
    """Reset Config singleton between tests to avoid state leakage."""
    from core.config import Config
    Config._instance = None
    yield
    Config._instance = None


@pytest.fixture(autouse=True)
def reset_scheduler_singleton():
    """Reset DownloadScheduler singleton between tests."""
    from core.scheduler import DownloadScheduler
    DownloadScheduler._instance = None
    yield
    DownloadScheduler._instance = None
