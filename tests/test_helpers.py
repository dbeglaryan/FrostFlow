"""Tests for main.py helper functions — _normalize_url, _make_dl_id, _safe_filename, etc."""

import re
import hashlib
import time
import pytest
from unittest.mock import patch

# Import the helpers directly from main module
import sys
import os

# Add project root to path so we can import main
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _import_main_helpers():
    """Import helper functions from main.py, mocking out eel and GUI dependencies."""
    # We need to mock eel since it requires Chrome/browser
    mock_eel = type(sys)("eel")
    mock_eel.init = lambda *a, **k: None
    mock_eel.start = lambda *a, **k: None
    mock_eel.expose = lambda f: f
    sys.modules["eel"] = mock_eel

    # Mock pyperclip to avoid clipboard access
    mock_pyperclip = type(sys)("pyperclip")
    mock_pyperclip.paste = lambda: ""
    sys.modules["pyperclip"] = mock_pyperclip

    import importlib
    if "main" in sys.modules:
        importlib.reload(sys.modules["main"])

    import main
    return main


# Import once at module level
_main = _import_main_helpers()


class TestNormalizeUrl:
    def test_adds_https_prefix(self):
        result = _main._normalize_url("example.com")
        assert result == "https://example.com"

    def test_preserves_https(self):
        result = _main._normalize_url("https://example.com")
        assert result == "https://example.com"

    def test_preserves_http(self):
        result = _main._normalize_url("http://example.com")
        assert result == "http://example.com"

    def test_preserves_ftp(self):
        result = _main._normalize_url("ftp://files.example.com/pub/")
        assert result == "ftp://files.example.com/pub/"

    def test_strips_whitespace(self):
        result = _main._normalize_url("  example.com  ")
        assert result == "https://example.com"

    def test_empty_string(self):
        result = _main._normalize_url("")
        assert result == ""


class TestMakeDlId:
    def test_returns_16_char_hex(self):
        result = _main._make_dl_id("https://example.com/file.zip")
        assert len(result) == 16
        assert all(c in "0123456789abcdef" for c in result)

    def test_returns_string(self):
        result = _main._make_dl_id("https://example.com")
        assert isinstance(result, str)


class TestSafeFilename:
    def test_sanitizes_special_chars(self):
        result = _main._safe_filename('video: "test" <file>', "mp4")
        assert "<" not in result
        assert ">" not in result
        assert '"' not in result
        assert ":" not in result
        assert result.endswith(".mp4")

    def test_truncates_long_title(self):
        long_title = "a" * 300
        result = _main._safe_filename(long_title, "mp4")
        assert len(result) <= 185  # 180 + ".mp4"

    def test_default_ext(self):
        result = _main._safe_filename("video", None)
        assert result.endswith(".mp4")

    def test_empty_title_uses_fallback(self):
        result = _main._safe_filename(None, "mp4")
        assert result == "video.mp4"

    def test_empty_string_title_uses_fallback(self):
        result = _main._safe_filename("", "mp4")
        # Empty string is falsy, so it should use "video"
        assert result == "video.mp4"


class TestIsYoutubePlaylist:
    def test_playlist_url(self):
        assert _main._is_youtube_playlist(
            "https://www.youtube.com/playlist?list=PLrAXtmErZgOeiKm4sgNOknGvNjby9efdf"
        )

    def test_watch_with_list_param(self):
        assert _main._is_youtube_playlist(
            "https://www.youtube.com/watch?v=abc&list=PLrAXtmErZg"
        )

    def test_regular_watch_not_playlist(self):
        assert not _main._is_youtube_playlist(
            "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
        )

    def test_non_youtube_url(self):
        assert not _main._is_youtube_playlist("https://vimeo.com/123456")


class TestIsSocialMedia:
    def test_instagram_reel(self):
        assert _main._is_social_media("https://www.instagram.com/reel/ABC123/")

    def test_tiktok(self):
        assert _main._is_social_media("https://www.tiktok.com/@user/video/123")

    def test_twitter(self):
        assert _main._is_social_media("https://twitter.com/user/status/123")

    def test_x_dot_com(self):
        assert _main._is_social_media("https://x.com/user/status/123")

    def test_reddit(self):
        assert _main._is_social_media("https://www.reddit.com/r/sub/comments/abc/title/")

    def test_non_social_returns_false(self):
        assert not _main._is_social_media("https://example.com/page.html")

    def test_youtube_not_social(self):
        # YouTube is not in the social media patterns list
        assert not _main._is_social_media("https://www.youtube.com/watch?v=abc")
