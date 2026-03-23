"""Tests for core/extractors.py — is_video_site, is_direct_download."""

import pytest
from core.extractors import is_video_site, is_direct_download


class TestIsVideoSite:
    def test_youtube(self):
        assert is_video_site("https://www.youtube.com/watch?v=dQw4w9WgXcQ")

    def test_youtu_be(self):
        assert is_video_site("https://youtu.be/dQw4w9WgXcQ")

    def test_vimeo(self):
        assert is_video_site("https://vimeo.com/123456")

    def test_tiktok(self):
        assert is_video_site("https://www.tiktok.com/@user/video/123")

    def test_instagram_reel(self):
        assert is_video_site("https://www.instagram.com/reel/ABC123/")

    def test_twitter_status(self):
        assert is_video_site("https://twitter.com/user/status/123456789")

    def test_x_status(self):
        assert is_video_site("https://x.com/user/status/123456789")

    def test_reddit_comments(self):
        assert is_video_site("https://www.reddit.com/r/sub/comments/abc/title/")

    def test_twitch(self):
        assert is_video_site("https://www.twitch.tv/channel")

    def test_soundcloud(self):
        assert is_video_site("https://soundcloud.com/artist/track")

    def test_dailymotion(self):
        assert is_video_site("https://www.dailymotion.com/video/x123abc")

    def test_bilibili(self):
        assert is_video_site("https://www.bilibili.com/video/BV123abc")

    def test_non_video_site_returns_false(self):
        assert not is_video_site("https://www.google.com")

    def test_generic_url_returns_false(self):
        assert not is_video_site("https://example.com/page.html")

    def test_file_download_url_returns_false(self):
        assert not is_video_site("https://files.example.com/archive.zip")


class TestIsDirectDownload:
    def test_zip_file(self):
        assert is_direct_download("https://example.com/file.zip")

    def test_exe_file(self):
        assert is_direct_download("https://example.com/setup.exe")

    def test_pdf_file(self):
        assert is_direct_download("https://example.com/doc.pdf")

    def test_mp4_file(self):
        assert is_direct_download("https://example.com/video.mp4")

    def test_html_page_not_direct(self):
        assert not is_direct_download("https://example.com/page.html")

    def test_no_extension_not_direct(self):
        assert not is_direct_download("https://example.com/download")
