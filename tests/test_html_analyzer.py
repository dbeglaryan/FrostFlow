"""Tests for core/html_analyzer.py — HTML parsing, resource extraction, safeguard detection."""

import pytest
from core.html_analyzer import HTMLAnalyzer


@pytest.fixture
def analyzer():
    return HTMLAnalyzer()


class TestEmptyInput:
    def test_empty_string(self, analyzer):
        result = analyzer.analyze("")
        assert result["resources"] == []
        assert result["embeds"] == []
        assert result["safeguards"] == []
        assert result["stats"]["downloadable"] == 0

    def test_none_input(self, analyzer):
        result = analyzer.analyze(None)
        assert result["resources"] == []

    def test_non_string_input(self, analyzer):
        result = analyzer.analyze(12345)
        assert result["resources"] == []


class TestVideoTags:
    def test_video_src(self, analyzer):
        html = '<video src="https://cdn.example.com/video.mp4"></video>'
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://cdn.example.com/video.mp4" in urls

    def test_video_source_tag(self, analyzer):
        html = """
        <video>
            <source src="https://cdn.example.com/clip.webm" type="video/webm">
        </video>
        """
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://cdn.example.com/clip.webm" in urls

    def test_video_poster_extracted_as_image(self, analyzer):
        html = '<video poster="https://cdn.example.com/thumb.jpg" src="https://cdn.example.com/v.mp4"></video>'
        result = analyzer.analyze(html)
        types = {r["url"]: r["type"] for r in result["resources"]}
        assert types.get("https://cdn.example.com/thumb.jpg") == "image"


class TestIframeEmbeds:
    def test_youtube_iframe(self, analyzer):
        html = '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>'
        result = analyzer.analyze(html)
        assert len(result["embeds"]) >= 1
        embed = result["embeds"][0]
        assert embed["platform"] == "youtube"
        assert embed["embed_id"] == "dQw4w9WgXcQ"
        assert "youtube.com/watch?v=dQw4w9WgXcQ" in embed["direct_url"]

    def test_vimeo_iframe(self, analyzer):
        html = '<iframe src="https://player.vimeo.com/video/123456789"></iframe>'
        result = analyzer.analyze(html)
        assert len(result["embeds"]) >= 1
        embed = result["embeds"][0]
        assert embed["platform"] == "vimeo"
        assert embed["embed_id"] == "123456789"


class TestOgVideoMeta:
    def test_og_video_tag(self, analyzer):
        html = """
        <html><head>
            <meta property="og:video" content="https://cdn.example.com/stream.mp4">
        </head><body></body></html>
        """
        result = analyzer.analyze(html)
        assert result["meta"]["og_video"] == "https://cdn.example.com/stream.mp4"
        urls = [r["url"] for r in result["resources"]]
        assert "https://cdn.example.com/stream.mp4" in urls

    def test_og_image_tag(self, analyzer):
        html = """
        <html><head>
            <meta property="og:image" content="https://cdn.example.com/preview.jpg">
        </head><body></body></html>
        """
        result = analyzer.analyze(html)
        assert result["meta"]["og_image"] == "https://cdn.example.com/preview.jpg"


class TestJsonLD:
    def test_video_object(self, analyzer):
        html = """
        <script type="application/ld+json">
        {
            "@type": "VideoObject",
            "contentUrl": "https://cdn.example.com/video.mp4",
            "thumbnailUrl": "https://cdn.example.com/thumb.jpg"
        }
        </script>
        """
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://cdn.example.com/video.mp4" in urls
        assert "https://cdn.example.com/thumb.jpg" in urls

    def test_invalid_json_ld_skipped(self, analyzer):
        html = """
        <script type="application/ld+json">
        {invalid json content}
        </script>
        """
        result = analyzer.analyze(html)
        # Should not crash
        assert result["stats"]["downloadable"] == 0


class TestSafeguardDetection:
    def test_drm_detection(self, analyzer):
        html = """
        <script>
        navigator.requestMediaKeySystemAccess('com.widevine.alpha', config);
        </script>
        """
        result = analyzer.analyze(html)
        types = [s["type"] for s in result["safeguards"]]
        assert "drm" in types

    def test_captcha_detection(self, analyzer):
        html = '<div class="g-recaptcha" data-sitekey="xyz"></div>'
        result = analyzer.analyze(html)
        types = [s["type"] for s in result["safeguards"]]
        assert "captcha" in types

    def test_obfuscation_detection(self, analyzer):
        html = """
        <script>
        eval(atob("base64encodedscript"));
        </script>
        """
        result = analyzer.analyze(html)
        types = [s["type"] for s in result["safeguards"]]
        assert "obfuscation" in types

    def test_no_safeguards_on_clean_html(self, analyzer):
        html = "<html><body><p>Hello world</p></body></html>"
        result = analyzer.analyze(html)
        assert len(result["safeguards"]) == 0


class TestLinkExtraction:
    def test_anchor_with_downloadable_file(self, analyzer):
        html = '<a href="https://example.com/files/report.pdf">Download Report</a>'
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://example.com/files/report.pdf" in urls

    def test_anchor_with_non_downloadable_skipped(self, analyzer):
        html = '<a href="https://example.com/page.html">Visit</a>'
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://example.com/page.html" not in urls


class TestImageExtraction:
    def test_img_src(self, analyzer):
        html = '<img src="https://example.com/photo.jpg" alt="Photo">'
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://example.com/photo.jpg" in urls

    def test_img_data_src_skipped(self, analyzer):
        html = '<img src="data:image/png;base64,iVBOR...">'
        result = analyzer.analyze(html)
        # data: URIs should not be extracted
        assert len([r for r in result["resources"] if r["url"].startswith("data:")]) == 0

    def test_img_lazy_load(self, analyzer):
        html = '<img data-src="https://example.com/lazy.png">'
        result = analyzer.analyze(html)
        urls = [r["url"] for r in result["resources"]]
        assert "https://example.com/lazy.png" in urls
