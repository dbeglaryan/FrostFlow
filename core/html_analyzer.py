"""HTML Source Analyzer — extracts downloadable resources from raw HTML source code.

Parses user-pasted HTML (from View Source / DevTools) and extracts video, audio,
image, document, and streaming URLs. Identifies iframe embeds from known video
platforms and detects anti-download safeguards embedded in the page.

Unlike the scraper module (which fetches live pages), this module operates purely
on static HTML strings — no network requests are made.
"""

import json
import logging
import re
from typing import Any
from urllib.parse import urljoin, urlparse, parse_qs

from bs4 import BeautifulSoup, Comment

from .utils import json_ld_types

log = logging.getLogger("frostflow.html_analyzer")

# ── File extension sets ──────────────────────────────────────────────────────

_VIDEO_EXTS = frozenset({
    "mp4", "webm", "mkv", "avi", "mov", "wmv", "flv", "m4v",
    "mpg", "mpeg", "3gp", "ts", "m2ts", "vob", "ogv", "f4v",
    "asf", "divx", "rm", "rmvb",
})

_STREAM_EXTS = frozenset({"m3u8", "mpd"})

_AUDIO_EXTS = frozenset({
    "mp3", "flac", "wav", "aac", "ogg", "wma", "m4a", "opus",
    "aiff", "ape", "alac", "oga", "ac3", "dts", "amr",
})

_IMAGE_EXTS = frozenset({
    "jpg", "jpeg", "png", "gif", "bmp", "svg", "webp", "ico",
    "tiff", "tif", "avif", "heic", "heif", "apng", "jfif",
})

_DOCUMENT_EXTS = frozenset({
    "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt",
    "csv", "epub", "mobi", "rtf", "odt", "ods", "odp",
})

_ARCHIVE_EXTS = frozenset({
    "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
    "dmg", "cab", "tgz",
})

_ALL_DOWNLOADABLE_EXTS = _VIDEO_EXTS | _STREAM_EXTS | _AUDIO_EXTS | _IMAGE_EXTS | _DOCUMENT_EXTS | _ARCHIVE_EXTS

_SKIP_EXTENSIONS = frozenset({
    "html", "htm", "php", "asp", "aspx", "jsp", "cgi", "js", "css",
    "scss", "less", "ts", "jsx", "tsx", "vue", "svelte",
    "woff", "woff2", "ttf", "eot", "map",
})

# ── Lazy-load attribute names ────────────────────────────────────────────────

_LAZY_ATTRS = (
    "data-src", "data-lazy-src", "data-original", "data-lazy", "data-url",
    "data-img", "data-image", "data-hi-res-src", "data-full-src",
    "data-poster", "data-video-src", "data-fallback",
)

# ── Embed platform patterns ─────────────────────────────────────────────────

_EMBED_PLATFORMS: list[tuple[str, re.Pattern]] = [
    ("youtube",      re.compile(r"(?:youtube\.com|youtu\.be|youtube-nocookie\.com)", re.I)),
    ("vimeo",        re.compile(r"(?:vimeo\.com|player\.vimeo\.com)", re.I)),
    ("dailymotion",  re.compile(r"dailymotion\.com", re.I)),
    ("twitch",       re.compile(r"(?:twitch\.tv|player\.twitch\.tv)", re.I)),
    ("facebook",     re.compile(r"facebook\.com/plugins/video", re.I)),
    ("tiktok",       re.compile(r"tiktok\.com/embed", re.I)),
    ("wistia",       re.compile(r"fast\.wistia\.com", re.I)),
    ("vidyard",      re.compile(r"play\.vidyard\.com", re.I)),
    ("jwplayer",     re.compile(r"(?:cdn\.jwplayer\.com|jwplatform\.com)", re.I)),
    ("vidstr",       re.compile(r"vidstr", re.I)),
    ("videostr",     re.compile(r"videostr", re.I)),
    ("megacloud",    re.compile(r"megacloud", re.I)),
    ("upcloud",      re.compile(r"upcloud", re.I)),
    ("streamtape",   re.compile(r"streamtape", re.I)),
    ("mp4upload",    re.compile(r"mp4upload", re.I)),
    ("filemoon",     re.compile(r"filemoon", re.I)),
    ("vidplay",      re.compile(r"vidplay", re.I)),
]

# ── Safeguard detection patterns ─────────────────────────────────────────────

_SAFEGUARD_PATTERNS: list[tuple[str, str, str, re.Pattern]] = [
    # (type, description, severity, pattern)
    ("drm", "Encrypted Media Extensions / DRM detected",
     "high", re.compile(
         r"encrypted-media|Widevine|FairPlay|PlayReady|MediaKeys|"
         r"requestMediaKeySystemAccess|eme-encryption|clearkey",
         re.I)),
    ("captcha", "CAPTCHA verification detected",
     "medium", re.compile(
         r"recaptcha|hcaptcha|turnstile|captcha|challenge-platform",
         re.I)),
    ("obfuscation", "JavaScript obfuscation detected",
     "medium", re.compile(
         r"eval\s*\(|atob\s*\(|String\.fromCharCode|"
         r"\\x[0-9a-fA-F]{2}|\\u00[0-9a-fA-F]{2}|"
         r"p\s*,\s*a\s*,\s*c\s*,\s*k\s*,\s*e\s*,\s*d",
         re.I)),
    ("fingerprint", "Browser fingerprinting detected",
     "medium", re.compile(
         r"fingerprintjs|fingerprint2|canvas\.toDataURL|"
         r"navigator\.plugins|AudioContext|webgl.*getParameter|"
         r"getClientRects|getBoundingClientRect.*hash",
         re.I)),
    ("adblock_detect", "Ad-blocker detection script found",
     "low", re.compile(
         r"adblock|adBlockDetected|blockAdBlock|ad-block|"
         r"detectAdBlock|adBlockEnabled|showAdBlockMessage",
         re.I)),
    ("geo_block", "Geo-restriction indicators detected",
     "medium", re.compile(
         r"geo[_-]?restrict|geo[_-]?block|region[_-]?block|"
         r"country[_-]?code.*(?:block|restrict|deny)|"
         r"not[_-]?available[_-]?in[_-]?your[_-]?(?:country|region)",
         re.I)),
    ("login_wall", "Login / authentication wall detected",
     "high", re.compile(
         r"login\s+required|sign\s+in\s+to\s+(?:watch|view|access|download)|"
         r"must\s+be\s+logged\s+in|authentication\s+required|"
         r"paywall|subscribe\s+to\s+(?:watch|view|access)|"
         r"premium\s+content|members?\s+only",
         re.I)),
    ("rate_limit", "Rate limiting indicators detected",
     "medium", re.compile(
         r"rate[_\s-]?limit|too\s+many\s+requests|"
         r"status[\"'\s:=]+429|throttle|request[_\s-]?quota",
         re.I)),
    ("hotlink_protection", "Hotlink protection detected",
     "medium", re.compile(
         r"hotlink|referer\s*check|anti[_-]?leech|"
         r"referrer[_-]?policy.*no[_-]?referrer",
         re.I)),
]

# Token/signature pattern for media URLs
_TOKEN_SIG_RE = re.compile(
    r"(?:token|sig|signature|expires|hash|key|auth)\s*=", re.I
)

# ── Regex for JS/CSS media URL scanning ──────────────────────────────────────

_JS_MEDIA_URL_RE = re.compile(
    r"""(?:["'])"""
    r"""(https?://[^\s"'<>\]{}]+?"""
    r"""\.(?:mp4|webm|m3u8|mpd|m4v|flv|avi|mov"""
    r"""|mp3|m4a|ogg|wav|flac|aac|opus"""
    r"""|mkv|wmv|ts|3gp"""
    r""")(?:\?[^\s"'<>]*)?)"""
    r"""["']""",
    re.I | re.VERBOSE,
)

_CSS_BG_URL_RE = re.compile(
    r"""url\s*\(\s*["']?(https?://[^\s"')]+?)["']?\s*\)""",
    re.I,
)

# YouTube embed ID extraction
_YT_EMBED_RE = re.compile(
    r"(?:youtube\.com/embed/|youtu\.be/|youtube\.com/v/|"
    r"youtube-nocookie\.com/embed/)([a-zA-Z0-9_-]{11})",
    re.I,
)
_YT_WATCH_RE = re.compile(
    r"youtube\.com/watch\?.*?v=([a-zA-Z0-9_-]{11})", re.I
)

# Vimeo embed ID extraction
_VIMEO_EMBED_RE = re.compile(
    r"(?:player\.)?vimeo\.com/(?:video/)?(\d{5,12})", re.I
)

# Max bytes of script content to scan (per tag) to avoid performance issues
_MAX_SCRIPT_SCAN_BYTES = 500 * 1024  # 500 KB


# ── Utility helpers ──────────────────────────────────────────────────────────

def _get_ext(url: str) -> str:
    """Extract lowercase file extension from a URL path, ignoring query/fragment."""
    try:
        path = urlparse(url).path
        dot = path.rfind(".")
        if dot == -1:
            return ""
        ext = path[dot + 1:].lower()
        # Strip trailing slashes or junk
        ext = ext.split("/")[0].split("?")[0].split("#")[0]
        return ext if len(ext) <= 10 else ""
    except Exception:
        return ""


def _classify_url(url: str) -> str:
    """Classify a URL into a resource type based on its extension."""
    ext = _get_ext(url)
    if ext in _STREAM_EXTS:
        return "stream"
    if ext in _VIDEO_EXTS:
        return "video"
    if ext in _AUDIO_EXTS:
        return "audio"
    if ext in _IMAGE_EXTS:
        return "image"
    if ext in _DOCUMENT_EXTS or ext in _ARCHIVE_EXTS:
        return "document"
    return ""


def _is_downloadable(url: str) -> bool:
    """Check if a URL points to a downloadable file based on extension."""
    ext = _get_ext(url)
    return ext in _ALL_DOWNLOADABLE_EXTS and ext not in _SKIP_EXTENSIONS


def _resolve_url(url: str, base: str) -> str:
    """Resolve a potentially relative URL against a base URL."""
    if not url or not url.strip():
        return ""
    url = url.strip()
    # Already absolute
    if url.startswith(("http://", "https://", "//")):
        if url.startswith("//"):
            url = "https:" + url
        return url
    # data: URIs, javascript: URIs — skip
    if url.startswith(("data:", "javascript:", "blob:", "mailto:", "#")):
        return ""
    if base:
        return urljoin(base, url)
    return url


def _identify_platform(url: str) -> str:
    """Identify the video hosting platform from a URL."""
    for name, pattern in _EMBED_PLATFORMS:
        if pattern.search(url):
            return name
    return "unknown"


def _extract_youtube_id(url: str) -> str:
    """Extract a YouTube video ID from various URL formats."""
    m = _YT_EMBED_RE.search(url)
    if m:
        return m.group(1)
    m = _YT_WATCH_RE.search(url)
    if m:
        return m.group(1)
    # youtu.be/ID
    parsed = urlparse(url)
    if "youtu.be" in parsed.netloc:
        vid = parsed.path.strip("/").split("/")[0]
        if re.match(r"^[a-zA-Z0-9_-]{11}$", vid):
            return vid
    return ""


def _extract_vimeo_id(url: str) -> str:
    """Extract a Vimeo video ID from various URL formats."""
    m = _VIMEO_EMBED_RE.search(url)
    return m.group(1) if m else ""


def _truncate(text: str, max_len: int = 200) -> str:
    """Truncate text for evidence snippets."""
    if len(text) <= max_len:
        return text
    return text[:max_len] + "..."


# ── Main analyzer class ─────────────────────────────────────────────────────


class HTMLAnalyzer:
    """Analyzes raw HTML source code to extract downloadable resources,
    iframe embeds, and anti-download safeguards.

    Usage::

        analyzer = HTMLAnalyzer()
        result = analyzer.analyze(html_string, source_url="https://example.com/page")
    """

    def analyze(self, html: str, source_url: str = "") -> dict[str, Any]:
        """Parse HTML and return structured extraction results.

        Args:
            html: Raw HTML source code string.
            source_url: The original page URL (used to resolve relative URLs).

        Returns:
            Dict with keys: resources, embeds, safeguards, meta, stats.
        """
        if not html or not isinstance(html, str):
            log.warning("Empty or invalid HTML input")
            return self._empty_result()

        log.info("Analyzing HTML (%d bytes), source_url=%s", len(html), source_url or "(none)")

        try:
            soup = BeautifulSoup(html, "html.parser")
        except Exception as exc:
            log.error("Failed to parse HTML: %s", exc)
            return self._empty_result()

        resources: list[dict] = []
        embeds: list[dict] = []
        safeguards: list[dict] = []

        # Track seen URLs to deduplicate
        seen_urls: set[str] = set()

        def _add_resource(url: str, rtype: str, label: str, source: str):
            url = _resolve_url(url, source_url)
            if not url or url in seen_urls:
                return
            if not rtype:
                rtype = _classify_url(url)
            if not rtype:
                return
            seen_urls.add(url)
            resources.append({
                "url": url,
                "type": rtype,
                "label": label,
                "source": source,
            })

        # ── 1. <a href> links ────────────────────────────────────────────
        self._extract_anchor_links(soup, source_url, _add_resource)

        # ── 2. <video> and <audio> tags ──────────────────────────────────
        self._extract_media_tags(soup, source_url, _add_resource)

        # ── 3. <img> tags ────────────────────────────────────────────────
        self._extract_images(soup, source_url, _add_resource)

        # ── 4. <iframe>, <embed>, <object> tags ─────────────────────────
        self._extract_embeds(soup, source_url, _add_resource, embeds, seen_urls)

        # ── 5. Meta tags (og:, twitter:) ─────────────────────────────────
        meta = self._extract_meta(soup, source_url, _add_resource)

        # ── 6. JSON-LD structured data ───────────────────────────────────
        self._extract_json_ld(soup, source_url, _add_resource)

        # ── 7. <link> tags ───────────────────────────────────────────────
        self._extract_link_tags(soup, source_url, _add_resource)

        # ── 8. Inline script URL scanning ────────────────────────────────
        self._extract_from_scripts(soup, source_url, _add_resource)

        # ── 9. CSS background-image URLs ─────────────────────────────────
        self._extract_css_backgrounds(soup, source_url, _add_resource)

        # ── 10. Safeguard detection ──────────────────────────────────────
        self._detect_safeguards(soup, html, safeguards)

        # ── 11. Token/signature detection in media URLs ──────────────────
        self._detect_token_signatures(resources, safeguards)

        # ── Count total <a> links ────────────────────────────────────────
        total_links = len(soup.find_all("a", href=True))

        stats = {
            "total_links": total_links,
            "downloadable": len(resources),
            "embeds_found": len(embeds),
            "safeguards_detected": len(safeguards),
        }

        log.info(
            "Analysis complete: %d resources, %d embeds, %d safeguards",
            stats["downloadable"], stats["embeds_found"], stats["safeguards_detected"],
        )

        return {
            "resources": resources,
            "embeds": embeds,
            "safeguards": safeguards,
            "meta": meta,
            "stats": stats,
        }

    # ── Private extraction methods ───────────────────────────────────────

    def _empty_result(self) -> dict[str, Any]:
        return {
            "resources": [],
            "embeds": [],
            "safeguards": [],
            "meta": {
                "title": "",
                "description": "",
                "og_video": "",
                "og_image": "",
                "canonical_url": "",
            },
            "stats": {
                "total_links": 0,
                "downloadable": 0,
                "embeds_found": 0,
                "safeguards_detected": 0,
            },
        }

    def _extract_anchor_links(self, soup, base_url, add_fn):
        """Extract downloadable file links from <a> tags."""
        for a in soup.find_all("a", href=True):
            href = a["href"]
            resolved = _resolve_url(href, base_url)
            if resolved and _is_downloadable(resolved):
                label = (a.get_text(strip=True) or "")[:120]
                rtype = _classify_url(resolved)
                add_fn(resolved, rtype, label, "tag")

    def _extract_media_tags(self, soup, base_url, add_fn):
        """Extract URLs from <video>, <audio>, and their <source> children."""
        for tag_name, rtype in [("video", "video"), ("audio", "audio")]:
            for tag in soup.find_all(tag_name):
                # Direct src
                for attr in ("src", "data-src"):
                    val = tag.get(attr, "")
                    if val:
                        add_fn(val, rtype, tag_name, "tag")

                # Poster (for video)
                poster = tag.get("poster", "")
                if poster:
                    add_fn(poster, "image", f"{tag_name} poster", "tag")

                # <source> children
                for src_tag in tag.find_all("source"):
                    src_val = src_tag.get("src", "") or src_tag.get("data-src", "")
                    if src_val:
                        src_type = src_tag.get("type", "")
                        # Detect streams
                        ext = _get_ext(src_val)
                        if ext in _STREAM_EXTS or "mpegurl" in src_type.lower() or "dash" in src_type.lower():
                            add_fn(src_val, "stream", f"{tag_name} source ({src_type})", "tag")
                        else:
                            add_fn(src_val, rtype, f"{tag_name} source ({src_type})", "tag")

                # Lazy-load attributes
                for attr in _LAZY_ATTRS:
                    val = tag.get(attr, "")
                    if val:
                        add_fn(val, rtype, f"{tag_name} {attr}", "tag")

    def _extract_images(self, soup, base_url, add_fn):
        """Extract image URLs from <img> tags including lazy-loaded variants."""
        for img in soup.find_all("img"):
            # Standard src
            src = img.get("src", "")
            if src and not src.startswith("data:"):
                add_fn(src, "image", img.get("alt", "")[:120], "tag")

            # srcset
            srcset = img.get("srcset", "")
            if srcset:
                for entry in srcset.split(","):
                    parts = entry.strip().split()
                    if parts:
                        url = parts[0]
                        if url and not url.startswith("data:"):
                            add_fn(url, "image", img.get("alt", "")[:120], "tag")

            # Lazy-load attributes
            for attr in _LAZY_ATTRS:
                val = img.get(attr, "")
                if val and not val.startswith("data:"):
                    add_fn(val, "image", f"img {attr}", "tag")

    def _extract_embeds(self, soup, base_url, add_fn, embeds, seen_urls):
        """Extract URLs from <iframe>, <embed>, <object> tags."""
        for tag in soup.find_all(["iframe", "embed", "object"]):
            url = tag.get("src", "") or tag.get("data", "")
            if not url:
                # Check lazy attributes
                for attr in _LAZY_ATTRS:
                    url = tag.get(attr, "")
                    if url:
                        break
            if not url:
                continue

            resolved = _resolve_url(url, base_url)
            if not resolved or resolved in seen_urls:
                continue
            seen_urls.add(resolved)

            platform = _identify_platform(resolved)
            embed_id = ""
            direct_url = ""

            if platform == "youtube":
                embed_id = _extract_youtube_id(resolved)
                if embed_id:
                    direct_url = f"https://www.youtube.com/watch?v={embed_id}"
            elif platform == "vimeo":
                embed_id = _extract_vimeo_id(resolved)
                if embed_id:
                    direct_url = f"https://vimeo.com/{embed_id}"

            embeds.append({
                "url": resolved,
                "platform": platform,
                "embed_id": embed_id,
                "direct_url": direct_url,
            })

            # Also add as an embed resource
            add_fn(resolved, "embed", f"{tag.name} embed ({platform})", "tag")

    def _extract_meta(self, soup, base_url, add_fn) -> dict[str, str]:
        """Extract metadata from <title>, <meta> tags."""
        meta = {
            "title": "",
            "description": "",
            "og_video": "",
            "og_image": "",
            "canonical_url": "",
        }

        # Title
        title_tag = soup.find("title")
        if title_tag:
            meta["title"] = title_tag.get_text(strip=True)[:500]

        # Meta description
        desc_tag = soup.find("meta", attrs={"name": "description"})
        if desc_tag:
            meta["description"] = (desc_tag.get("content", "") or "")[:500]

        # Canonical URL
        canonical = soup.find("link", rel="canonical")
        if canonical:
            meta["canonical_url"] = canonical.get("href", "")

        # Open Graph / Twitter meta tags
        og_meta_map = {
            "og:video": ("og_video", "video"),
            "og:video:url": ("og_video", "video"),
            "og:video:secure_url": ("og_video", "video"),
            "og:image": ("og_image", "image"),
            "og:image:url": ("og_image", "image"),
            "og:image:secure_url": ("og_image", "image"),
            "og:audio": (None, "audio"),
            "og:audio:url": (None, "audio"),
            "og:audio:secure_url": (None, "audio"),
            "twitter:player": (None, "video"),
            "twitter:player:stream": (None, "video"),
            "twitter:image": (None, "image"),
            "twitter:image:src": (None, "image"),
        }

        for meta_tag in soup.find_all("meta"):
            prop = meta_tag.get("property", "") or meta_tag.get("name", "")
            content = meta_tag.get("content", "")
            if not prop or not content:
                continue

            prop_lower = prop.lower()
            if prop_lower in og_meta_map:
                meta_key, rtype = og_meta_map[prop_lower]
                resolved = _resolve_url(content, base_url)
                if resolved:
                    add_fn(resolved, rtype, f"meta {prop}", "meta")
                    if meta_key and not meta[meta_key]:
                        meta[meta_key] = resolved

        return meta

    def _extract_json_ld(self, soup, base_url, add_fn):
        """Extract media URLs from JSON-LD structured data."""
        for script in soup.find_all("script", type="application/ld+json"):
            text = script.string or script.get_text()
            if not text or len(text) > _MAX_SCRIPT_SCAN_BYTES:
                continue
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError):
                continue

            self._walk_json_ld(data, base_url, add_fn)

    def _walk_json_ld(self, data, base_url, add_fn, depth: int = 0):
        """Recursively walk JSON-LD data looking for media objects."""
        if depth > 10:
            return
        if isinstance(data, list):
            for item in data[:50]:  # cap list traversal
                self._walk_json_ld(item, base_url, add_fn, depth + 1)
            return
        if not isinstance(data, dict):
            return

        ld_types = json_ld_types(data.get("@type"))

        # Extract URL fields from VideoObject, AudioObject, ImageObject
        url_fields = ("contentUrl", "embedUrl", "thumbnailUrl", "url")
        type_map = {
            "videoobject": "video",
            "audioobject": "audio",
            "imageobject": "image",
            "mediaobject": "video",
        }
        ld_type = next((t for t in ld_types if t in type_map), ld_types[0] if ld_types else "")
        rtype = type_map.get(ld_type, "")

        for field in url_fields:
            val = data.get(field)
            if isinstance(val, str) and val:
                resolved = _resolve_url(val, base_url)
                if resolved:
                    inferred_type = rtype or _classify_url(resolved) or "video"
                    if field == "thumbnailUrl":
                        inferred_type = "image"
                    add_fn(resolved, inferred_type, f"JSON-LD {ld_type} {field}", "json-ld")

        # Recurse into nested objects
        for key, val in data.items():
            if isinstance(val, (dict, list)):
                self._walk_json_ld(val, base_url, add_fn, depth + 1)

    def _extract_link_tags(self, soup, base_url, add_fn):
        """Extract downloadable resources from <link> tags (excluding stylesheets)."""
        for link in soup.find_all("link", href=True):
            rel = " ".join(link.get("rel", []))
            # Skip stylesheets, preconnect, dns-prefetch, icon, etc.
            if any(skip in rel.lower() for skip in ("stylesheet", "preconnect", "dns-prefetch",
                                                      "preload", "prefetch", "icon", "shortcut")):
                # Exception: preload of video/audio
                as_attr = (link.get("as", "") or "").lower()
                if rel.lower() == "preload" and as_attr in ("video", "audio"):
                    href = link["href"]
                    resolved = _resolve_url(href, base_url)
                    if resolved:
                        add_fn(resolved, as_attr, f"link preload ({as_attr})", "tag")
                continue

            href = link["href"]
            resolved = _resolve_url(href, base_url)
            if resolved and _is_downloadable(resolved):
                rtype = _classify_url(resolved)
                add_fn(resolved, rtype, f"link rel={rel}", "tag")

    def _extract_from_scripts(self, soup, base_url, add_fn):
        """Scan inline <script> content for media URLs."""
        for script in soup.find_all("script"):
            # Skip external scripts and JSON-LD (already handled)
            if script.get("src") or script.get("type") == "application/ld+json":
                continue

            text = script.string or script.get_text()
            if not text:
                continue

            # Cap scanning size
            if len(text) > _MAX_SCRIPT_SCAN_BYTES:
                text = text[:_MAX_SCRIPT_SCAN_BYTES]
                log.debug("Truncated script content to %d bytes for scanning", _MAX_SCRIPT_SCAN_BYTES)

            for match in _JS_MEDIA_URL_RE.finditer(text):
                url = match.group(1)
                resolved = _resolve_url(url, base_url)
                if resolved:
                    rtype = _classify_url(resolved)
                    add_fn(resolved, rtype or "video", "inline script", "script")

    def _extract_css_backgrounds(self, soup, base_url, add_fn):
        """Extract image URLs from inline styles and <style> tags."""
        # <style> tags
        for style in soup.find_all("style"):
            text = style.string or style.get_text()
            if not text:
                continue
            if len(text) > _MAX_SCRIPT_SCAN_BYTES:
                text = text[:_MAX_SCRIPT_SCAN_BYTES]

            for match in _CSS_BG_URL_RE.finditer(text):
                url = match.group(1)
                resolved = _resolve_url(url, base_url)
                if resolved:
                    rtype = _classify_url(resolved) or "image"
                    add_fn(resolved, rtype, "CSS background", "css")

        # Inline style attributes
        for tag in soup.find_all(style=True):
            style_attr = tag.get("style", "")
            if "url(" not in style_attr:
                continue
            for match in _CSS_BG_URL_RE.finditer(style_attr):
                url = match.group(1)
                resolved = _resolve_url(url, base_url)
                if resolved:
                    rtype = _classify_url(resolved) or "image"
                    add_fn(resolved, rtype, "inline style background", "css")

    def _detect_safeguards(self, soup, raw_html: str, safeguards: list[dict]):
        """Scan HTML and inline scripts for anti-download protection patterns."""
        seen_types: set[str] = set()

        # Collect text to scan: raw HTML covers tags/attributes,
        # but we also want script bodies
        scan_targets: list[tuple[str, str]] = [("html", raw_html[:_MAX_SCRIPT_SCAN_BYTES * 2])]

        for script in soup.find_all("script"):
            if script.get("type") == "application/ld+json":
                continue
            text = script.string or script.get_text()
            if text:
                scan_targets.append(("script", text[:_MAX_SCRIPT_SCAN_BYTES]))

        for source_label, text in scan_targets:
            for sg_type, description, severity, pattern in _SAFEGUARD_PATTERNS:
                if sg_type in seen_types:
                    continue
                match = pattern.search(text)
                if match:
                    seen_types.add(sg_type)
                    # Extract surrounding context for evidence
                    start = max(0, match.start() - 40)
                    end = min(len(text), match.end() + 40)
                    evidence = text[start:end].strip()
                    safeguards.append({
                        "type": sg_type,
                        "description": description,
                        "severity": severity,
                        "evidence": _truncate(evidence, 200),
                    })

        # Also check HTML comments for safeguard hints
        for comment in soup.find_all(string=lambda t: isinstance(t, Comment)):
            comment_text = str(comment)
            if len(comment_text) > _MAX_SCRIPT_SCAN_BYTES:
                continue
            for sg_type, description, severity, pattern in _SAFEGUARD_PATTERNS:
                if sg_type in seen_types:
                    continue
                match = pattern.search(comment_text)
                if match:
                    seen_types.add(sg_type)
                    safeguards.append({
                        "type": sg_type,
                        "description": description,
                        "severity": severity,
                        "evidence": _truncate(comment_text[:200], 200),
                    })

    def _detect_token_signatures(self, resources: list[dict], safeguards: list[dict]):
        """Check if any media resource URLs contain token/signature parameters."""
        for res in resources:
            if res["type"] not in ("video", "audio", "stream"):
                continue
            url = res["url"]
            if _TOKEN_SIG_RE.search(url):
                safeguards.append({
                    "type": "token_signature",
                    "description": "Media URL contains token/signature parameters (may expire)",
                    "severity": "low",
                    "evidence": _truncate(url, 200),
                })
                return  # Only report once
