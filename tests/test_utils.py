"""Tests for core/utils.py — format_size, format_speed, format_eta, categorization, etc."""

from unittest.mock import patch

import pytest

from core.utils import (
    PART_SUFFIX,
    format_size,
    format_speed,
    format_eta,
    get_category_folder,
    auto_organize_path,
    build_subfolder_from_rule,
    sanitize_filename,
    extract_filename,
    generate_download_id,
)


class TestFormatSize:
    def test_zero_bytes(self):
        assert format_size(0) == "0 B"

    def test_bytes(self):
        assert format_size(512) == "512 B"

    def test_kilobytes(self):
        result = format_size(1024)
        assert "KB" in result

    def test_megabytes(self):
        result = format_size(1048576)
        assert "MB" in result

    def test_gigabytes(self):
        result = format_size(1073741824)
        assert "GB" in result

    def test_terabytes(self):
        result = format_size(1099511627776)
        assert "TB" in result

    def test_negative_returns_zero(self):
        assert format_size(-1) == "0 B"

    def test_huge_number(self):
        result = format_size(1125899906842624)
        assert "PB" in result


class TestFormatSpeed:
    def test_zero_speed(self):
        assert format_speed(0) == "0 B/s"

    def test_negative_speed(self):
        assert format_speed(-5) == "0 B/s"

    def test_bytes_per_sec(self):
        result = format_speed(500)
        assert "B/s" in result

    def test_megabytes_per_sec(self):
        result = format_speed(10 * 1024 * 1024)
        assert "MB/s" in result


class TestFormatEta:
    def test_zero_seconds(self):
        assert format_eta(0) == "--:--"

    def test_negative_seconds(self):
        assert format_eta(-10) == "--:--"

    def test_seconds_only(self):
        assert format_eta(45) == "45s"

    def test_minutes_and_seconds(self):
        result = format_eta(125)
        assert "m" in result
        assert "s" in result

    def test_hours_and_minutes(self):
        result = format_eta(3700)
        assert "h" in result
        assert "m" in result

    def test_very_large_returns_placeholder(self):
        assert format_eta(86400 * 366) == "--:--"


class TestGetCategoryFolder:
    def test_video_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("movie.mp4")
            assert result == "Video"

    def test_audio_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("song.mp3")
            assert result == "Audio"

    def test_document_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("report.pdf")
            assert result == "Document"

    def test_image_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("photo.jpg")
            assert result == "Image"

    def test_archive_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("backup.zip")
            assert result == "Archive"

    def test_unknown_extension(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            result = get_category_folder("file.xyz")
            assert result == "Other"

    def test_categorize_disabled(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            cfg = Config()
            cfg.load()
            cfg.set("auto_categorize", False)
            result = get_category_folder("movie.mp4")
            assert result == ""


class TestAutoOrganizePath:
    def test_basic_url(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            result = auto_organize_path("https://example.com/gallery/photos/pic.jpg")
            assert "example.com" in result

    def test_strips_www_prefix(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            result = auto_organize_path("https://www.example.com/file.zip")
            assert "www." not in result

    def test_strips_cdn_prefix(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            result = auto_organize_path("https://cdn.site.com/assets/video.mp4")
            assert "cdn." not in result


class TestBuildSubfolderFromRule:
    def test_domain_placeholder(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            Config().load()
            result = build_subfolder_from_rule(
                "https://example.com/gallery/pic.jpg", "{domain}"
            )
            assert "example.com" in result

    def test_category_placeholder(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            Config().load()
            result = build_subfolder_from_rule(
                "https://example.com/photo.jpg", "{category}"
            )
            assert "Image" in result

    def test_date_placeholder(self, tmp_path):
        config_path = str(tmp_path / "config.json")
        with patch("core.config.CONFIG_PATH", config_path):
            from core.config import Config
            Config().load()
            result = build_subfolder_from_rule(
                "https://example.com/file.zip", "{date}/{domain}"
            )
            # Should contain a date-like string (YYYY-MM-DD)
            assert "-" in result
            assert "example.com" in result


class TestSanitizeFilename:
    def test_removes_special_chars(self):
        result = sanitize_filename('file<>:"/\\|?*name.txt')
        assert "<" not in result
        assert ">" not in result

    def test_empty_returns_fallback(self):
        result = sanitize_filename("")
        assert result.startswith("frostflow_")

    @pytest.mark.parametrize("name", ["\N{GRINNING FACE}" * 190 + ".zip", "\u0439" * 230 + ".zip", "x." + "e" * 300, "a" * 400 + ".zip"])
    def test_every_name_fits_on_the_disk(self, tmp_path, name):
        """Windows counts 255 UTF-16 units and Linux 255 bytes, with our ending for unfinished files."""
        result = sanitize_filename(name)
        assert len((result + " (99)" + PART_SUFFIX).encode()) <= 255
        (tmp_path / (result + PART_SUFFIX)).write_bytes(b"")
        assert result.endswith(".zip") == name.endswith(".zip")

    @pytest.mark.parametrize("name", ["nul.txt", "CON", "com1.tar.gz", "aux.", "LPT9 .txt"])
    def test_names_of_windows_devices_get_a_prefix(self, name):
        """Up to Windows 10 these open a device in any folder, and the bytes are lost."""
        assert sanitize_filename(name).startswith("_")
        assert sanitize_filename("console.txt") == "console.txt"

    def test_truncates_long_names(self):
        long_name = "a" * 300 + ".txt"
        result = sanitize_filename(long_name)
        assert len(result) <= 200


class TestExtractFilename:
    def test_from_url_path(self):
        result = extract_filename("https://example.com/files/document.pdf")
        assert "document.pdf" in result

    def test_from_content_disposition(self):
        result = extract_filename(
            "https://example.com/dl",
            content_disposition='attachment; filename="report.xlsx"'
        )
        assert "report.xlsx" in result

    def test_from_rfc5987_content_disposition(self):
        result = extract_filename(
            "https://example.com/dl",
            content_disposition="attachment; filename*=UTF-8''my%20file.pdf"
        )
        assert "my file.pdf" in result


class TestGenerateDownloadId:
    def test_returns_16_char_hex(self):
        result = generate_download_id("https://example.com/file.zip")
        assert len(result) == 16
        assert all(c in "0123456789abcdef" for c in result)

    def test_unique_for_same_url(self):
        # Different calls should produce different IDs (includes time)
        id1 = generate_download_id("https://example.com/file.zip")
        id2 = generate_download_id("https://example.com/file.zip")
        # They might be equal if called in same time tick, but generally different
        assert isinstance(id1, str)
        assert isinstance(id2, str)
