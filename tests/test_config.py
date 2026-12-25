"""Tests for core/config.py — Config singleton, load/save, get/set."""

import os
import json
import pytest
from unittest.mock import patch

from core import config
from core.config import WINDOW_SETTINGS, Config, DEFAULT_CONFIG, expand_path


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


class TestPaths:
    def test_home_folder_is_expanded_and_nothing_else(self, tmp_path):
        home = os.path.expanduser("~")
        cfg = Config().load()
        cfg.set("download_dir", "~/Videos")
        assert cfg.get("download_dir") == os.path.join(home, "Videos")
        assert expand_path("~backup") == os.path.abspath("~backup")
        assert expand_path("") == "" and expand_path(None) is None

    def test_home_folder_in_the_file_is_expanded_but_a_relative_path_is_not_pinned(self):
        with open(config.CONFIG_PATH, "w") as f:
            f.write('{"download_dir": "dl", "cookie_file": "~/c.txt"}')
        cfg = Config().load()
        cfg.save()
        with open(config.CONFIG_PATH) as f:
            saved = json.load(f)
        assert saved["download_dir"] == "dl"
        assert saved["cookie_file"] == os.path.join(os.path.expanduser("~"), "c.txt")


def test_browser_cookies_stay_off_even_if_an_old_version_saved_them_as_on():
    with open(config.CONFIG_PATH, "w") as f:
        f.write('{"use_browser_cookies": true}')
    cfg = Config().load()
    assert cfg.get("read_browser_cookies") is False and cfg.get("use_browser_cookies") is None


# ── What the window may save ──

GOOD = {
    "download_dir": os.path.abspath("Files"), "max_connections_per_download": 16, "max_concurrent_downloads": 3,
    "bandwidth_limit": 0, "auto_categorize": False, "checksum_verify": True, "auto_retry": True,
    "auto_compress": False, "compress_quality": "high", "cookie_file": "", "read_browser_cookies": True,
    "webhook_url": "https://hooks.example/x", "subtitle_lang": "none", "ffmpeg_path": "",
}


def test_everything_the_form_sends_is_accepted():
    cfg = Config().load()
    assert set(GOOD) == set(WINDOW_SETTINGS)
    assert cfg.save_from_window(GOOD) == []
    assert Config().load().get("max_connections_per_download") == 16


@pytest.mark.parametrize("key,value", [
    ("post_download_hooks", []), ("made_up", 1), ("max_connections_per_download", "16"),
    ("max_connections_per_download", True), ("max_connections_per_download", 0),
    ("auto_retry", "yes"), ("webhook_url", "file:///x"), ("download_dir", " "), ("download_dir", "Files"),
    ("ffmpeg_path", "relative"), ("ffmpeg_path", r"\\server.invalid\share"),
])
def test_one_bad_value_saves_nothing(key, value):
    cfg = Config().load()
    cfg.set("post_download_hooks", [{"pattern": "*", "command": "mine"}])
    before = dict(cfg._data)
    assert cfg.save_from_window({**GOOD, key: value}) == [key]
    assert cfg._data == before and not os.path.exists(config.CONFIG_PATH)


def test_an_unchanged_old_value_does_not_block_saving():
    cfg = Config().load()
    cfg.set("max_connections_per_download", 128)
    assert cfg.save_from_window({**GOOD, "max_connections_per_download": 128}) == []
