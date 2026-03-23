"""Tests for core/config.py — Config singleton, load/save, get/set."""

import os
import json
import pytest
from unittest.mock import patch

from core.config import Config, DEFAULT_CONFIG, CONFIG_PATH


class TestConfigDefaults:
    """Test that Config loads with correct default values."""

    def test_loads_defaults(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            assert cfg.get("max_connections_per_download") == 32
            assert cfg.get("max_concurrent_downloads") == 5
            assert cfg.get("max_retries") == 5

    def test_default_download_dir_is_string(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            assert isinstance(cfg.get("download_dir"), str)

    def test_default_values_correct_types(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            assert isinstance(cfg.get("max_connections_per_download"), int)
            assert isinstance(cfg.get("auto_categorize"), bool)
            assert isinstance(cfg.get("category_map"), dict)
            assert isinstance(cfg.get("retry_base_delay"), float)
            assert isinstance(cfg.get("bandwidth_limit"), int)
            assert isinstance(cfg.get("user_agent"), str)

    def test_default_proxy_is_none(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            assert cfg.get("proxy") is None


class TestConfigSaveLoad:
    """Test Config save/load cycle."""

    def test_save_and_reload(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            cfg.set("bandwidth_limit", 999999)
            cfg.save()

            # Reset singleton and reload
            Config._instance = None
            cfg2 = Config()
            cfg2.load()
            assert cfg2.get("bandwidth_limit") == 999999

    def test_load_ignores_corrupt_file(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        os.makedirs(os.path.dirname(config_path), exist_ok=True)
        with open(config_path, "w") as f:
            f.write("{invalid json!!!")

        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            # Should fall back to defaults
            assert cfg.get("max_retries") == 5


class TestConfigGetSet:
    """Test Config get/set operations."""

    def test_get_returns_default_for_missing_key(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            assert cfg.get("nonexistent_key", "fallback") == "fallback"

    def test_set_and_get(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            cfg.set("custom_key", 42)
            assert cfg.get("custom_key") == 42

    def test_bracket_access(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            cfg.load()
            cfg["test_key"] = "hello"
            assert cfg["test_key"] == "hello"

    def test_auto_load_on_get(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            cfg = Config()
            # Don't call load() explicitly — get() should auto-load
            result = cfg.get("max_retries")
            assert result == 5
