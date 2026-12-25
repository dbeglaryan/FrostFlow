"""Website Resource Scanner — extracts all downloadable resources from a webpage.

Industry-grade scanner that detects videos, images, audio, documents, archives,
and social media embeds. Parses HTML tags, meta tags, JSON-LD, inline JS, srcset,
lazy-loaded attributes, CSS backgrounds, iframe embeds, and more.

Returns structured metadata with thumbnails for visual selection.
"""

import asyncio
import base64
import aiohttp
import yarl
import json
import logging
import os
import re
from collections import deque
from urllib.parse import urljoin, urlparse, unquote, parse_qs
from bs4 import BeautifulSoup
from .config import Config
from .robots import MAX_ROBOTS_BYTES, RobotsRules
from .utils import format_size, host_port, json_ld_types, sanitize_filename

log = logging.getLogger("frostflow.scraper")

# ── File Category Detection ──

CATEGORY_MAP = {
    "image": {
        "extensions": {"jpg", "jpeg", "png", "gif", "bmp", "svg", "webp", "ico",
                       "tiff", "tif", "avif", "heic", "heif", "raw", "cr2", "nef",
                       "jfif", "pjpeg", "pjp", "apng"},
        "mimes": {"image/"},
    },
    "video": {
        "extensions": {"mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v",
                       "mpg", "mpeg", "3gp", "ts", "m2ts", "vob", "ogv",
                       "m3u8", "mpd", "f4v", "asf", "divx", "rm", "rmvb"},
        "mimes": {"video/", "application/x-mpegURL", "application/dash+xml",
                  "application/vnd.apple.mpegurl"},
    },
    "audio": {
        "extensions": {"mp3", "flac", "wav", "aac", "ogg", "wma", "m4a", "opus",
                       "aiff", "ape", "alac", "mid", "midi", "oga", "spx", "ac3",
                       "dts", "ra", "amr"},
        "mimes": {"audio/"},
    },
    "document": {
        "extensions": {"pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt",
                       "csv", "epub", "mobi", "rtf", "odt", "ods", "odp", "tex",
                       "md", "json", "xml", "yaml", "yml", "pages", "numbers",
                       "key", "djvu", "fb2", "azw", "azw3", "cbr", "cbz"},
        "mimes": {"application/pdf", "application/msword",
                  "application/vnd.openxmlformats-officedocument",
                  "application/vnd.ms-excel", "application/vnd.ms-powerpoint",
                  "application/epub+zip", "text/plain", "text/csv"},
    },
    "archive": {
        "extensions": {"zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
                       "dmg", "cab", "lz", "zst", "lzma", "tgz", "tbz2",
                       "tar.gz", "tar.bz2", "tar.xz", "war", "jar", "ear"},
        "mimes": {"application/zip", "application/x-rar", "application/x-7z",
                  "application/gzip", "application/x-tar",
                  "application/x-bzip2", "application/x-xz"},
    },
    "software": {
        "extensions": {"exe", "msi", "deb", "rpm", "apk", "appimage", "snap",
                       "flatpak", "pkg", "dmg", "run", "bin", "sh", "bat",
                       "cmd", "ps1", "ipa", "xapk", "aab"},
        "mimes": {"application/x-executable", "application/x-msdos-program",
                  "application/vnd.android.package-archive",
                  "application/x-apple-diskimage"},
    },
}

# Extensions that are NOT downloadable resources (web pages, scripts, styles)
SKIP_EXTENSIONS = {"html", "htm", "php", "asp", "aspx", "jsp", "cgi", "js", "css",
                   "scss", "less", "ts", "jsx", "tsx", "vue", "svelte", "woff",
                   "woff2", "ttf", "eot", "map"}

# ── Lazy-load attribute names (data-* patterns) ──

_LAZY_ATTRS = (
    "data-src", "data-lazy-src", "data-original", "data-lazy", "data-url",
    "data-img", "data-image", "data-hi-res-src", "data-full-src",
    "data-srcset", "data-lazy-srcset", "data-bg", "data-background",
    "data-poster", "data-video-src", "data-fallback",
)

# ── Regex patterns for media URLs in inline JavaScript ──

_JS_MEDIA_URL_RE = re.compile(
    r"""(?:["'])"""                              # opening quote
    r"""(https?://[^\s"'<>]+?"""                 # URL start
    r"""\.(?:mp4|webm|m3u8|mpd|m4v|flv|avi|mov"""  # video extensions
    r"""|mp3|m4a|ogg|wav|flac|aac|opus"""        # audio extensions
    r"""|jpg|jpeg|png|gif|webp|avif|svg"""       # image extensions (for JS-only images)
    r"""|pdf|doc|docx|xls|xlsx|ppt|pptx"""       # document extensions
    r"""|zip|rar|7z|tar\.gz|gz)"""               # archive extensions
    r"""(?:\?[^\s"'<>]*)?)"""                    # optional query string
    r"""(?:["'])""",                             # closing quote
    re.IGNORECASE,
)

# ── Social media / embed patterns ──

_YOUTUBE_RE = re.compile(
    r"(?:youtube\.com/(?:embed|v|watch\?v=)|youtu\.be/)([\w\-]{11})", re.IGNORECASE
)
_VIMEO_RE = re.compile(
    r"(?:player\.)?vimeo\.com/(?:video/)?(\d+)", re.IGNORECASE
)
_DAILYMOTION_RE = re.compile(
    r"dailymotion\.com/(?:embed/)?video/([\w]+)", re.IGNORECASE
)
_TIKTOK_RE = re.compile(
    r"tiktok\.com/(?:embed|@[\w.-]+/video)/(\d+)", re.IGNORECASE
)
_INSTAGRAM_RE = re.compile(
    r"instagram\.com/(?:p|reel|tv)/([\w\-]+)", re.IGNORECASE
)
_TWITTER_RE = re.compile(
    r"(?:twitter|x)\.com/[\w]+/status/(\d+)", re.IGNORECASE
)
_FACEBOOK_VIDEO_RE = re.compile(
    r"facebook\.com/(?:[\w.]+/videos/|watch/?\?v=)(\d+)", re.IGNORECASE
)

# Map embed platform to a canonical URL builder
_EMBED_PLATFORMS = {
    "youtube": (_YOUTUBE_RE, "https://www.youtube.com/watch?v={}",
                "https://img.youtube.com/vi/{}/maxresdefault.jpg"),
    "vimeo": (_VIMEO_RE, "https://vimeo.com/{}", None),
    "dailymotion": (_DAILYMOTION_RE, "https://www.dailymotion.com/video/{}", None),
    "tiktok": (_TIKTOK_RE, "https://www.tiktok.com/embed/v2/{}", None),
    "instagram": (_INSTAGRAM_RE, "https://www.instagram.com/p/{}/", None),
    "twitter": (_TWITTER_RE, "https://twitter.com/i/status/{}", None),
    "facebook": (_FACEBOOK_VIDEO_RE, "https://www.facebook.com/watch/?v={}", None),
}

# ── Content-Disposition filename parsing ──

_CD_FILENAME_RE = re.compile(
    r"""filename\*?=\s*(?:UTF-8''|utf-8'')?["']?([^"';\r\n]+)["']?""",
    re.IGNORECASE,
)


class ScanError(Exception):
    """The page could not be read. The message is meant for the user."""


def _check_address(url):
    try:
        parsed = urlparse(url)
        parsed.port  # raises for a port that is not a number
    except ValueError:
        parsed = None
    if not parsed or parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ScanError("This is not a web address. It should start with http:// or https://")


def _fetch_problem(error):
    return "The site did not answer in time" if isinstance(error, asyncio.TimeoutError) \
        else f"The site could not be reached: {error}"


_META_CHARSET_RE = re.compile(rb'''<meta[^>]{0,200}?charset\s*=\s*["']?\s*([\w.:-]+)''', re.IGNORECASE)

# Browsers read these labels as their larger superset. Python does not.
_CHARSET_SUPERSET = {
    "iso-8859-1": "cp1252", "latin1": "cp1252", "us-ascii": "cp1252", "ascii": "cp1252",
    "gb2312": "gb18030", "gbk": "gb18030",
    "shift_jis": "cp932", "shift-jis": "cp932", "sjis": "cp932", "x-sjis": "cp932",
    "euc-kr": "cp949", "ks_c_5601-1987": "cp949",
}


def _decode_html(body, header_charset=None):
    """Decode a page: BOM, then HTTP header, then meta tag, then UTF-8. Never raises."""
    if body[:3] == b"\xef\xbb\xbf":
        return body[3:].decode("utf-8", errors="replace")
    if body[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return body.decode("utf-16", errors="replace")
    meta = _META_CHARSET_RE.search(body[:4096])
    declared = meta.group(1).decode("ascii", "ignore").lower() if meta else None
    if declared and declared.startswith(("utf-16", "utf-32")):
        declared = "utf-8"  # we could read the tag as ASCII, so the page is not UTF-16
    names = [header_charset, declared, "utf-8"]
    names = [_CHARSET_SUPERSET.get(n.lower(), n) for n in names if n]
    for name in names:
        try:
            return body.decode(name)
        except (LookupError, UnicodeError):
            continue
    # No name fits every byte. Use the first known one and keep the rest of the page.
    for name in names:
        try:
            return body.decode(name, errors="replace")
        except (LookupError, UnicodeError):
            continue
    return ""


def _strip_login(url):
    """Split http://user:pass@host/ into the plain URL and its login header."""
    try:
        parsed = yarl.URL(url)
        if parsed.user is None and parsed.password is None:
            return url, {}
        login = f"{parsed.user or ''}:{parsed.password or ''}".encode()
        return str(parsed.with_user(None)), {"Authorization": "Basic " + base64.b64encode(login).decode()}
    except ValueError:
        return url, {}


def _get_extension(url):
    """Extract file extension from URL, ignoring query params."""
    try:
        path = urlparse(url).path.rstrip("/")
    except ValueError:  # for example http://[your-server]/setup
        return ""
    if "." in os.path.basename(path):
        return os.path.splitext(path)[1].lstrip(".").lower()
    return ""


def _categorize(url, content_type=""):
    """Determine file category from URL extension or MIME type."""
    ext = _get_extension(url)
    ct_lower = content_type.lower() if content_type else ""

    for category, rules in CATEGORY_MAP.items():
        if ext in rules["extensions"]:
            return category
        for mime_prefix in rules["mimes"]:
            if ct_lower.startswith(mime_prefix):
                return category
    if ext and ext not in SKIP_EXTENSIONS:
        return "other"
    return None


def _categorize_mime(content_type):
    """Determine category purely from MIME type string."""
    if not content_type:
        return None
    ct_lower = content_type.lower().split(";")[0].strip()
    for category, rules in CATEGORY_MAP.items():
        for mime_prefix in rules["mimes"]:
            if ct_lower.startswith(mime_prefix):
                return category
    return None


def _extract_filename(url, content_disposition=""):
    """Extract readable filename from URL or Content-Disposition header."""
    # Try Content-Disposition first
    if content_disposition:
        match = _CD_FILENAME_RE.search(content_disposition)
        if match:
            name = match.group(1).strip()
            if name:
                return sanitize_filename(unquote(name))

    path = urlparse(url).path.rstrip("/")
    name = os.path.basename(path)
    if name:
        return sanitize_filename(unquote(name))
    return urlparse(url).netloc


def _is_data_uri(url):
    return url.startswith("data:")


def _is_downloadable_url(url):
    """Check if URL points to a likely downloadable resource."""
    if not url or _is_data_uri(url):
        return False
    ext = _get_extension(url)
    if ext in SKIP_EXTENSIONS:
        return False
    parsed = urlparse(url)
    if not parsed.scheme.startswith("http"):
        return False
    return True


def _normalize_url_for_dedup(url):
    """Normalize URL for deduplication — strip tracking params, fragments, trailing slashes."""
    parsed = urlparse(url)
    path = parsed.path.rstrip("/") or "/"
    # Strip common tracking query params
    if parsed.query:
        params = parse_qs(parsed.query, keep_blank_values=True)
        # Remove known tracking parameters
        tracking_keys = {"utm_source", "utm_medium", "utm_campaign", "utm_term",
                         "utm_content", "fbclid", "gclid", "ref", "source",
                         "mc_cid", "mc_eid"}
        filtered = {k: v for k, v in params.items() if k.lower() not in tracking_keys}
        if filtered:
            query_parts = []
            for k in sorted(filtered):
                for v in filtered[k]:
                    query_parts.append(f"{k}={v}")
            query = "&".join(query_parts)
        else:
            query = ""
    else:
        query = ""
    return f"{parsed.scheme}://{parsed.netloc}{path}{'?' + query if query else ''}"


class WebsiteScanner:
    """Scans a webpage and extracts all downloadable resources with metadata.

    Deep-scans HTML for:
      - <a> links to downloadable files
      - <img>, <picture>, srcset, lazy-loaded images, CSS backgrounds
      - <video>, <source>, poster images
      - <audio>, <source>, podcast RSS links
      - <iframe> embeds (YouTube, Vimeo, Dailymotion, TikTok, Instagram, Twitter)
      - <embed>, <object> (PDFs, Flash, etc.)
      - OpenGraph / Twitter Card meta tags (og:video, og:image, twitter:player, etc.)
      - JSON-LD VideoObject / AudioObject / ImageObject schema
      - Inline JavaScript media URLs (.mp4, .webm, .m3u8, .mpd, etc.)
      - Content-Disposition headers for downloadable links
      - Social media embed detection
    """

    def __init__(self, url, max_head_requests=100):
        _check_address(url)
        self.url = url
        self.base_url = f"{urlparse(url).scheme}://{host_port(url)}"
        self.cfg = Config().load()
        self.max_head_requests = max_head_requests
        self.resources = []  # list of resource dicts
        self._seen_urls = set()  # normalized URLs for dedup

    async def scan(self, progress_callback=None):
        """Scan the website and return all found resources. Raises ScanError if the page cannot be read."""
        log.info(f"Scanning: {self.url}")

        ua = self.cfg.get("user_agent")
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
            "Referer": self.base_url + "/",
        }

        connector = aiohttp.TCPConnector(limit=20, ttl_dns_cache=300)
        timeout = aiohttp.ClientTimeout(total=30, connect=10)

        async with aiohttp.ClientSession(
            connector=connector, timeout=timeout, headers=headers
        ) as session:
            # Fetch the page
            try:
                async with session.get(self.url, allow_redirects=True) as resp:
                    if resp.status >= 400:
                        raise ScanError(f"The site answered HTTP {resp.status}")
                    html = _decode_html(await resp.read(), resp.charset)
                    # Update base URL in case of redirects
                    final_url = str(resp.url)
                    self.base_url = f"{urlparse(final_url).scheme}://{host_port(final_url)}"
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError) as e:
                raise ScanError(_fetch_problem(e)) from e

            if progress_callback:
                progress_callback({"stage": "parsing", "found": 0})

            # Parse HTML and extract resources — all extraction in one pass
            self._parse_html(html, final_url)

            if progress_callback:
                progress_callback({"stage": "probing", "found": len(self.resources)})

            # Probe resources for file sizes (parallel HEAD requests)
            await self._probe_sizes(session, progress_callback)

        log.info(f"Scanner found {len(self.resources)} resources on {self.url}")
        return self.resources

    def _parse_html(self, html, page_url):
        """Extract all resource URLs from HTML — comprehensive deep scan."""
        soup = BeautifulSoup(html, "lxml")

        # ── <a> links — the primary source of downloadable files ──
        for tag in soup.find_all("a", href=True):
            url = self._resolve(tag["href"], page_url)
            if not url:
                continue
            category = _categorize(url)
            if category:
                label = tag.get_text(strip=True)
                # Check download attribute for explicit downloads
                dl_attr = tag.get("download")
                if dl_attr and not category:
                    category = "other"
                self._add_resource(url, category, label, source_page=page_url)

        # ── <img> tags — images with lazy-load support ──
        for tag in soup.find_all("img"):
            thumbnail = None
            # Check all lazy-load attributes + standard src
            for attr in ("src",) + _LAZY_ATTRS:
                img_url = tag.get(attr)
                if img_url and not _is_data_uri(img_url):
                    url = self._resolve(img_url, page_url)
                    if url:
                        if not thumbnail:
                            thumbnail = url
                        self._add_resource(url, "image", tag.get("alt", ""),
                                           thumbnail=url, source_page=page_url)

            # srcset — responsive images (pick highest resolution)
            for srcset_attr in ("srcset", "data-srcset", "data-lazy-srcset"):
                srcset = tag.get(srcset_attr, "")
                if srcset:
                    best_url = self._parse_srcset(srcset, page_url)
                    if best_url:
                        self._add_resource(best_url, "image", tag.get("alt", ""),
                                           thumbnail=best_url, source_page=page_url)

        # ── <picture> with <source> elements ──
        for picture in soup.find_all("picture"):
            # Gather all sources, pick best
            best_url = None
            best_weight = -1
            for source in picture.find_all("source"):
                # Try srcset first (preferred for resolution picking)
                srcset = source.get("srcset") or source.get("data-srcset")
                if srcset:
                    candidate = self._parse_srcset(srcset, page_url)
                    if candidate:
                        # Use media query width hint for weight
                        media = source.get("media", "")
                        width = self._extract_media_width(media)
                        if width > best_weight:
                            best_weight = width
                            best_url = candidate
                else:
                    src = source.get("src") or source.get("data-src")
                    if src:
                        url = self._resolve(src, page_url)
                        if url:
                            best_url = url
            # Also get the fallback <img> inside <picture>
            fallback_img = picture.find("img")
            if fallback_img:
                fb_src = fallback_img.get("src") or fallback_img.get("data-src")
                if fb_src and not _is_data_uri(fb_src):
                    fb_url = self._resolve(fb_src, page_url)
                    if fb_url and not best_url:
                        best_url = fb_url
            if best_url:
                self._add_resource(best_url, "image",
                                   fallback_img.get("alt", "") if fallback_img else "",
                                   thumbnail=best_url, source_page=page_url)

        # ── <video> tags — with lazy-load and poster ──
        for tag in soup.find_all("video"):
            poster = tag.get("poster") or tag.get("data-poster")
            poster_url = self._resolve(poster, page_url) if poster else None
            if poster_url:
                self._add_resource(poster_url, "image", "Video poster",
                                   thumbnail=poster_url, source_page=page_url)

            for attr in ("src",) + _LAZY_ATTRS:
                vid_url = tag.get(attr)
                if vid_url:
                    url = self._resolve(vid_url, page_url)
                    if url:
                        self._add_resource(url, "video", "", thumbnail=poster_url,
                                           source_page=page_url)
            for source in tag.find_all("source"):
                src = source.get("src") or source.get("data-src")
                if src:
                    url = self._resolve(src, page_url)
                    if url:
                        mime = source.get("type", "")
                        self._add_resource(url, "video", "", thumbnail=poster_url,
                                           mime_type=mime, source_page=page_url)

        # ── <audio> tags — with all sources ──
        for tag in soup.find_all("audio"):
            for attr in ("src",) + _LAZY_ATTRS:
                aud_url = tag.get(attr)
                if aud_url:
                    url = self._resolve(aud_url, page_url)
                    if url:
                        self._add_resource(url, "audio", source_page=page_url)
            for source in tag.find_all("source"):
                src = source.get("src") or source.get("data-src")
                if src:
                    url = self._resolve(src, page_url)
                    if url:
                        mime = source.get("type", "")
                        self._add_resource(url, "audio", mime_type=mime,
                                           source_page=page_url)

        # ── <source> tags outside video/audio (orphan sources) ──
        for tag in soup.find_all("source"):
            # Skip if parent is video or audio (already handled)
            parent = tag.parent
            if parent and parent.name in ("video", "audio", "picture"):
                continue
            src = tag.get("src") or tag.get("data-src")
            if src:
                url = self._resolve(src, page_url)
                if url:
                    category = _categorize(url, tag.get("type", ""))
                    if category:
                        self._add_resource(url, category, source_page=page_url)

        # ── <iframe> embeds — YouTube, Vimeo, Dailymotion, social media ──
        for tag in soup.find_all("iframe"):
            iframe_src = tag.get("src") or tag.get("data-src") or tag.get("data-lazy-src")
            if not iframe_src:
                continue
            iframe_url = self._resolve(iframe_src, page_url)
            if not iframe_url:
                continue
            self._detect_embed(iframe_url, page_url)

        # ── <embed> / <object> — PDFs, flash, etc. ──
        for tag in soup.find_all(["embed", "object"]):
            for attr in ("src", "data", "data-src"):
                embed_url = tag.get(attr)
                if embed_url:
                    url = self._resolve(embed_url, page_url)
                    if url:
                        category = _categorize(url, tag.get("type", ""))
                        if category:
                            self._add_resource(url, category, source_page=page_url)

        # ── <meta> tags — OpenGraph, Twitter Cards ──
        self._parse_meta_tags(soup, page_url)

        # ── JSON-LD structured data (VideoObject, AudioObject, ImageObject) ──
        self._parse_json_ld(soup, page_url)

        # ── Background images in inline styles ──
        for tag in soup.find_all(style=True):
            style = tag["style"]
            self._extract_css_urls(style, page_url)

        # ── CSS background images in <style> blocks ──
        for style_tag in soup.find_all("style"):
            if style_tag.string:
                self._extract_css_urls(style_tag.string, page_url)

        # ── Inline JavaScript — scan for media URLs ──
        self._parse_inline_scripts(soup, page_url)

        # ── Podcast / RSS feed links ──
        self._parse_feed_links(soup, page_url)

        # ── Detect lazy-loaded elements with data-bg style backgrounds ──
        for tag in soup.find_all(True):
            for attr in ("data-bg", "data-background", "data-background-image"):
                bg = tag.get(attr)
                if bg and not _is_data_uri(bg):
                    url = self._resolve(bg, page_url)
                    if url:
                        category = _categorize(url)
                        if category == "image" or not category:
                            self._add_resource(url, "image", thumbnail=url,
                                               source_page=page_url)

        # ── <a> links with download attribute (explicit download hints) ──
        for tag in soup.find_all("a", attrs={"download": True}):
            href = tag.get("href")
            if href:
                url = self._resolve(href, page_url)
                if url:
                    category = _categorize(url) or "other"
                    label = tag.get("download") or tag.get_text(strip=True)
                    self._add_resource(url, category, label, source_page=page_url)

    def _parse_meta_tags(self, soup, page_url):
        """Extract resources from OpenGraph, Twitter Card, and other meta tags."""
        meta_map = {
            # OpenGraph
            "og:image": "image",
            "og:image:url": "image",
            "og:image:secure_url": "image",
            "og:video": "video",
            "og:video:url": "video",
            "og:video:secure_url": "video",
            "og:audio": "audio",
            "og:audio:url": "audio",
            "og:audio:secure_url": "audio",
        }

        # property-based meta tags (OpenGraph)
        for tag in soup.find_all("meta", property=True):
            prop = tag.get("property", "")
            content = tag.get("content", "")
            if not content:
                continue
            if prop in meta_map:
                url = self._resolve(content, page_url)
                if url:
                    cat = meta_map[prop]
                    label = f"OpenGraph {cat}"
                    thumb = url if cat == "image" else None
                    self._add_resource(url, cat, label, thumbnail=thumb,
                                       source_page=page_url)
            # og:video can also point to an embed page
            if prop in ("og:video", "og:video:url", "og:video:secure_url"):
                self._detect_embed(content, page_url)

        # name-based meta tags (Twitter Cards)
        twitter_map = {
            "twitter:image": "image",
            "twitter:image:src": "image",
            "twitter:player": "video",
            "twitter:player:stream": "video",
        }
        for tag in soup.find_all("meta", attrs={"name": True}):
            name = tag.get("name", "")
            content = tag.get("content", "")
            if not content:
                continue
            if name in twitter_map:
                url = self._resolve(content, page_url)
                if url:
                    cat = twitter_map[name]
                    label = f"Twitter Card {cat}"
                    thumb = url if cat == "image" else None
                    self._add_resource(url, cat, label, thumbnail=thumb,
                                       source_page=page_url)
            if name in ("twitter:player", "twitter:player:stream"):
                self._detect_embed(content, page_url)

        # Extract og:image dimensions if available
        og_width = None
        og_height = None
        for tag in soup.find_all("meta", property=True):
            prop = tag.get("property", "")
            content = tag.get("content", "")
            if prop == "og:image:width":
                try:
                    og_width = int(content)
                except (ValueError, TypeError):
                    pass
            elif prop == "og:image:height":
                try:
                    og_height = int(content)
                except (ValueError, TypeError):
                    pass
        # Store dimensions on the OG image resource if found
        if og_width and og_height:
            for r in self.resources:
                if r.get("label") == "OpenGraph image" and not r.get("width"):
                    r["width"] = og_width
                    r["height"] = og_height
                    break

    def _parse_json_ld(self, soup, page_url):
        """Extract media resources from JSON-LD structured data."""
        for script in soup.find_all("script", type="application/ld+json"):
            if not script.string:
                continue
            try:
                data = json.loads(script.string)
            except (ValueError, TypeError, RecursionError):
                continue

            # Handle both single objects and arrays
            items = data if isinstance(data, list) else [data]
            for item in items:
                # Check @graph for nested items
                graph = item.get("@graph") if isinstance(item, dict) else None
                for entry in [item] + (graph if isinstance(graph, list) else []):
                    try:
                        self._extract_json_ld_item(entry, page_url)
                    except Exception as e:  # one odd block must not lose the page
                        log.warning(f"Skipped a JSON-LD item on {page_url}: {type(e).__name__}: {e}")

    def _extract_json_ld_item(self, item, page_url):
        """Extract media from a single JSON-LD item."""
        if not isinstance(item, dict):
            return

        item_types = " ".join(json_ld_types(item.get("@type")))

        if "video" in item_types:
            # VideoObject
            for key in ("contentUrl", "embedUrl", "url"):
                val = item.get(key)
                if val and isinstance(val, str):
                    url = self._resolve(val, page_url)
                    if url:
                        thumb_url = None
                        thumb = item.get("thumbnailUrl")
                        if thumb:
                            if isinstance(thumb, list):
                                thumb = thumb[0]
                            if isinstance(thumb, str):
                                thumb_url = self._resolve(thumb, page_url)
                        name = item.get("name", "JSON-LD Video")
                        self._add_resource(url, "video", name, thumbnail=thumb_url,
                                           source_page=page_url)
                        # Also detect embeds
                        self._detect_embed(url, page_url)

        elif "audio" in item_types:
            # AudioObject
            for key in ("contentUrl", "url"):
                val = item.get(key)
                if val and isinstance(val, str):
                    url = self._resolve(val, page_url)
                    if url:
                        name = item.get("name", "JSON-LD Audio")
                        self._add_resource(url, "audio", name, source_page=page_url)

        elif "image" in item_types:
            # ImageObject
            for key in ("contentUrl", "url"):
                val = item.get(key)
                if val and isinstance(val, str):
                    url = self._resolve(val, page_url)
                    if url:
                        name = item.get("name", "JSON-LD Image")
                        self._add_resource(url, "image", name, thumbnail=url,
                                           source_page=page_url)

        # Recursively check nested objects (e.g., video inside Article)
        for key in ("video", "audio", "image", "associatedMedia", "encoding"):
            nested = item.get(key)
            if isinstance(nested, dict):
                self._extract_json_ld_item(nested, page_url)
            elif isinstance(nested, list):
                for sub in nested:
                    if isinstance(sub, dict):
                        self._extract_json_ld_item(sub, page_url)

    def _parse_inline_scripts(self, soup, page_url):
        """Scan inline <script> tags for media URLs."""
        for script in soup.find_all("script"):
            # Skip JSON-LD (already parsed) and external scripts
            if script.get("type") == "application/ld+json":
                continue
            if script.get("src"):
                continue
            text = script.string
            if not text:
                continue
            # Only scan scripts that are reasonably sized (avoid huge bundles)
            if len(text) > 500_000:
                continue

            for match in _JS_MEDIA_URL_RE.finditer(text):
                raw_url = match.group(1)
                # Unescape common JS escapes
                raw_url = raw_url.replace("\\/", "/")
                url = self._resolve(raw_url, page_url)
                if url and _is_downloadable_url(url):
                    category = _categorize(url)
                    if category:
                        self._add_resource(url, category, "Inline script media",
                                           source_page=page_url)

    def _parse_feed_links(self, soup, page_url):
        """Detect RSS/Atom feed links (podcast feeds)."""
        for link in soup.find_all("link", rel=True):
            rel = " ".join(link.get("rel", []))
            link_type = link.get("type", "").lower()
            href = link.get("href")
            if not href:
                continue
            if "alternate" in rel and ("rss" in link_type or "atom" in link_type
                                        or "xml" in link_type):
                url = self._resolve(href, page_url)
                if url:
                    self._add_resource(url, "document",
                                       link.get("title", "RSS/Atom Feed"),
                                       source_page=page_url)

    def _detect_embed(self, url, page_url):
        """Detect social media / video platform embeds and add canonical resource."""
        if not url:
            return
        for platform, (regex, canonical_fmt, thumb_fmt) in _EMBED_PLATFORMS.items():
            match = regex.search(url)
            if match:
                embed_id = match.group(1)
                canonical_url = canonical_fmt.format(embed_id)
                thumb_url = thumb_fmt.format(embed_id) if thumb_fmt else None
                label = f"{platform.capitalize()} embed"
                self._add_resource(canonical_url, "video", label,
                                   thumbnail=thumb_url, source_page=page_url)
                if thumb_url:
                    self._add_resource(thumb_url, "image",
                                       f"{platform.capitalize()} thumbnail",
                                       thumbnail=thumb_url, source_page=page_url)
                return  # First match wins

    def _extract_css_urls(self, css_text, page_url):
        """Extract URLs from CSS text (background-image, etc.)."""
        bg_urls = re.findall(r'url\(["\']?([^)"\']+)["\']?\)', css_text)
        for bg_url in bg_urls:
            if _is_data_uri(bg_url):
                continue
            url = self._resolve(bg_url, page_url)
            if url:
                category = _categorize(url)
                if category == "image":
                    self._add_resource(url, "image", "CSS background",
                                       thumbnail=url, source_page=page_url)
                elif category:
                    self._add_resource(url, category, source_page=page_url)

    @staticmethod
    def _extract_media_width(media_query):
        """Extract width value from a CSS media query for weighting."""
        match = re.search(r'min-width:\s*(\d+)', media_query)
        if match:
            return int(match.group(1))
        match = re.search(r'max-width:\s*(\d+)', media_query)
        if match:
            return int(match.group(1))
        return 0

    def _resolve(self, url, base):
        """Resolve a potentially relative URL to absolute."""
        if not url or _is_data_uri(url):
            return None
        url = url.strip()
        try:
            if url.startswith("//"):
                url = "https:" + url
            elif url.startswith("/"):
                url = self.base_url + url
            elif not url.startswith("http"):
                url = urljoin(base, url)
            # Strip fragments
            url = url.split("#")[0]
            urlparse(url)  # raises for http://[your-server]/ and similar
        except ValueError:
            log.debug(f"Skipped a malformed link: {url!r}")
            return None
        return url if url else None

    def _parse_srcset(self, srcset, base):
        """Parse srcset attribute and return highest-resolution URL."""
        candidates = []
        for part in srcset.split(","):
            part = part.strip()
            if not part:
                continue
            pieces = part.split()
            if pieces:
                url = self._resolve(pieces[0], base)
                # Parse width descriptor (e.g., "800w") or pixel density (e.g., "2x")
                weight = 1.0
                if len(pieces) > 1:
                    desc = pieces[1].lower()
                    if desc.endswith("w"):
                        try:
                            weight = float(desc[:-1])
                        except ValueError:
                            pass
                    elif desc.endswith("x"):
                        try:
                            weight = float(desc[:-1]) * 1000
                        except ValueError:
                            pass
                if url:
                    candidates.append((weight, url))
        if candidates:
            candidates.sort(reverse=True)
            return candidates[0][1]
        return None

    def _add_resource(self, url, category, label="", thumbnail=None,
                      mime_type="", source_page=""):
        """Add a resource if not already seen (deduplication by normalized URL)."""
        if not url:
            return

        norm = _normalize_url_for_dedup(url)
        if norm in self._seen_urls:
            return

        # For non-image categories, check downloadability
        if not _is_downloadable_url(url) and category not in ("image", "video"):
            # Still allow video platform URLs (YouTube, etc.) even without extensions
            if category != "video":
                return

        self._seen_urls.add(norm)
        filename = _extract_filename(url)
        ext = _get_extension(url)

        self.resources.append({
            "url": url,
            "filename": filename,
            "extension": ext.upper() if ext else "?",
            "category": category,
            "label": label[:100] if isinstance(label, str) else "",
            "size": 0,
            "size_formatted": "?",
            "thumbnail": thumbnail,
            "mime_type": mime_type,
            "source_page": source_page,
            "selected": False,
        })

    async def _probe_sizes(self, session, progress_callback=None):
        """Parallel HEAD requests to get file sizes. Caps at max_head_requests.

        Uses rate-limited concurrency to be polite to servers. Extracts:
          - Content-Length for file size
          - Content-Type for better categorization
          - Content-Disposition for better filename extraction
        """
        # Prioritize non-image resources and limit total probes
        resources_to_probe = sorted(
            self.resources,
            key=lambda r: 0 if r["category"] != "image" else 1
        )[:self.max_head_requests]

        sem = asyncio.Semaphore(10)  # max 10 concurrent HEAD requests
        rate_limiter = asyncio.Semaphore(20)  # rate limit: 20 requests at a time
        probed = 0

        async def probe_one(resource):
            nonlocal probed
            async with rate_limiter:
                async with sem:
                    try:
                        async with session.head(
                            resource["url"],
                            allow_redirects=True,
                            timeout=aiohttp.ClientTimeout(total=5)
                        ) as resp:
                            if resp.status < 400:
                                # --- File size ---
                                cl = resp.headers.get("Content-Length")
                                if cl:
                                    try:
                                        size = int(cl)
                                        resource["size"] = size
                                        resource["size_formatted"] = format_size(size)
                                    except ValueError:
                                        pass

                                # --- Content-Type refinement ---
                                ct = resp.headers.get("Content-Type", "")
                                if ct:
                                    if not resource.get("mime_type"):
                                        resource["mime_type"] = ct.split(";")[0].strip()
                                    # Upgrade category if current is vague
                                    if resource["category"] in ("other", None):
                                        better_cat = _categorize(resource["url"], ct)
                                        if better_cat and better_cat != "other":
                                            resource["category"] = better_cat
                                    # If category is still missing, try pure MIME
                                    if resource["category"] in ("other", None):
                                        mime_cat = _categorize_mime(ct)
                                        if mime_cat:
                                            resource["category"] = mime_cat

                                # --- Content-Disposition filename ---
                                cd = resp.headers.get("Content-Disposition", "")
                                if cd:
                                    better_name = _extract_filename(resource["url"], cd)
                                    if better_name and better_name != resource["filename"]:
                                        resource["filename"] = better_name
                                        # Also update extension
                                        new_ext = _get_extension(better_name)
                                        if new_ext:
                                            resource["extension"] = new_ext.upper()
                    except Exception:
                        pass
                    probed += 1
                    if progress_callback and probed % 10 == 0:
                        progress_callback({
                            "stage": "probing",
                            "found": len(self.resources),
                            "probed": probed,
                            "total_probes": len(resources_to_probe),
                        })

        await asyncio.gather(*[probe_one(r) for r in resources_to_probe])

        # Sort: largest files first, then by category
        category_order = {"video": 0, "audio": 1, "archive": 2, "software": 3,
                          "document": 4, "image": 5, "other": 6}
        self.resources.sort(
            key=lambda r: (category_order.get(r["category"], 9), -r["size"])
        )


class SiteCrawler:
    """Crawls a website to discover all pages (internal links).

    Returns a list of page metadata dicts for the user to select
    which pages to deep-scan for downloadable resources.
    """

    def __init__(self, url, max_depth=3, max_pages=500, delay=0.2):
        _check_address(url)
        self.start_url, self._login = _strip_login(url)
        self._set_site(self.start_url)
        self.max_depth = max_depth
        self.max_pages = max_pages
        self.delay = delay
        self.cfg = Config().load()
        self.pages = []
        self._seen = set()      # every URL put in the queue
        self._stored = set()    # final URLs, after redirects, that were kept
        self._robots = RobotsRules()
        self.robots_skipped = 0

    def _set_site(self, url):
        """Take the site from a URL. Never holds a login, see _login_for."""
        parsed = urlparse(_strip_login(url)[0])
        self.domain = parsed.netloc
        self.scheme = parsed.scheme or "https"
        self.base_url = f"{self.scheme}://{self.domain}"

    def _login_for(self, url):
        """The login typed in the start URL. Only for that site, or its https version."""
        a, b = urlparse(self.start_url), urlparse(url)
        same = a[:2] == b[:2] or (
            (a.scheme, b.scheme) == ("http", "https") and a.hostname == b.hostname
            and a.port in (None, 80) and b.port in (None, 443))
        return self._login if same else {}

    def _blocked_error(self):
        return ScanError(f"robots.txt on {self.domain} does not allow crawling this page")

    async def crawl(self, progress_callback=None):
        """Crawl the site and return list of discovered pages.

        Raises ScanError when the start page cannot be read or robots.txt blocks it.
        """
        log.info(f"Crawling site: {self.base_url} (depth={self.max_depth}, max={self.max_pages})")

        ua = self.cfg.get("user_agent")
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "gzip, deflate, br",
        }

        connector = aiohttp.TCPConnector(limit=10, ttl_dns_cache=300)
        timeout = aiohttp.ClientTimeout(total=60, connect=10)

        async with aiohttp.ClientSession(
            connector=connector, timeout=timeout, headers=headers
        ) as session:
            # Fetch robots.txt first
            await self._fetch_robots(session)

            # BFS crawl
            queue = deque()
            queue.append((self.start_url, 0))
            self._seen.add(self._normalize_url(self.start_url))

            while queue and len(self.pages) < self.max_pages:
                url, depth = queue.popleft()

                if self._normalize_url(url) in self._stored:
                    continue  # an earlier link already redirected here
                if self._is_disallowed(url):
                    if depth == 0:
                        raise self._blocked_error()
                    self.robots_skipped += 1
                    continue

                # Wait before every request after the first, also after a page we drop
                delay = max(self.delay, self._robots.crawl_delay)
                if delay > 0 and depth > 0:
                    await asyncio.sleep(delay)

                domain = self.domain
                try:
                    page_info = await self._fetch_page(session, url, depth)
                except Exception as e:  # one bad page must not lose the others
                    if depth == 0:
                        raise
                    log.warning(f"Skipped {url}: {type(e).__name__}: {e}")
                    continue
                if not page_info:
                    continue

                # Check again where the redirects ended
                final_url = page_info["url"]
                if self.domain != domain:  # only the start page can move the site
                    await self._fetch_robots(session)
                if not self._is_same_domain(final_url):
                    continue
                if self._is_disallowed(final_url):
                    if depth == 0:
                        raise self._blocked_error()
                    self.robots_skipped += 1
                    continue
                final_norm = self._normalize_url(final_url)
                if final_norm in self._stored:
                    continue
                self._stored.add(final_norm)

                self.pages.append(page_info)

                if progress_callback:
                    progress_callback({
                        "stage": "crawling",
                        "pages_found": len(self.pages),
                        "queue_size": len(queue),
                        "current_url": url,
                        "depth": depth,
                    })

                # Extract and enqueue child links
                if depth < self.max_depth:
                    for link in page_info.get("_links", []):
                        norm = self._normalize_url(link)
                        if norm not in self._seen and len(self._seen) < self.max_pages * 2:
                            self._seen.add(norm)
                            queue.append((link, depth + 1))

            # Clean up internal _links field
            for page in self.pages:
                page.pop("_links", None)

        log.info(f"Crawl complete: {len(self.pages)} pages found on {self.base_url}")
        return self.pages

    async def _fetch_robots(self, session):
        """Fetch and parse robots.txt. No file, or no answer, means no rules."""
        self._robots = RobotsRules()
        robots_url = f"{self.base_url}/robots.txt"
        try:
            async with session.get(robots_url, headers=self._login_for(robots_url),
                                   timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status == 200:
                    body = (await resp.read())[:MAX_ROBOTS_BYTES]
                    self._robots = RobotsRules(body.decode("utf-8-sig", errors="replace"))
                    log.debug(f"robots.txt: {len(self._robots.rules)} rules")
        except Exception as e:
            log.debug(f"robots.txt not read: {e}")

    def _is_disallowed(self, url):
        """Check if the URL is blocked by robots.txt."""
        return not self._robots.allowed(url)

    async def _fetch_page(self, session, url, depth):
        """Fetch a page and extract metadata + internal links."""
        try:
            async with session.get(
                url, allow_redirects=True, headers=self._login_for(url),
                timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                problem = None
                if resp.status >= 400:
                    problem = f"The site answered HTTP {resp.status}"
                elif "html" not in resp.headers.get("Content-Type", ""):
                    problem = "This address is not a web page"
                if problem:
                    if depth == 0:
                        raise ScanError(problem)
                    return None

                html = _decode_html(await resp.read(), resp.charset)
                final_url = str(resp.url)

        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, OSError) as e:
            if depth == 0:
                raise ScanError(_fetch_problem(e)) from e
            log.debug(f"Crawl fetch failed: {url}: {e}")
            return None

        if depth == 0:
            self._set_site(final_url)  # example.com may have sent us to www.example.com

        soup = BeautifulSoup(html, "lxml")

        # Extract page metadata
        title = ""
        title_tag = soup.find("title")
        if title_tag and title_tag.string:
            title = title_tag.string.strip()[:200]

        description = ""
        meta_desc = soup.find("meta", attrs={"name": "description"})
        if meta_desc:
            description = (meta_desc.get("content") or "")[:300]
        if not description:
            og_desc = soup.find("meta", property="og:description")
            if og_desc:
                description = (og_desc.get("content") or "")[:300]

        # Count downloadable resource hints (quick scan — no HEAD requests)
        resource_hints = 0
        for tag in soup.find_all("a", href=True):
            href = tag["href"]
            ext = _get_extension(href) if not _is_data_uri(href) else ""
            if ext and ext not in SKIP_EXTENSIONS:
                resource_hints += 1
        for tag_name in ["img", "video", "audio"]:
            resource_hints += len(soup.find_all(tag_name))

        # Extract internal links for further crawling
        internal_links = []
        for tag in soup.find_all("a", href=True):
            href = tag["href"].strip()
            if href.startswith("#") or href.startswith("javascript:") or href.startswith("mailto:"):
                continue
            resolved = self._resolve_link(href, final_url)
            if resolved and self._is_same_domain(resolved):
                # Only follow HTML-looking links
                ext = _get_extension(resolved)
                if not ext or ext in {"html", "htm", "php", "asp", "aspx", "jsp", ""}:
                    internal_links.append(resolved)

        path = urlparse(final_url).path or "/"

        return {
            "url": final_url,
            "title": title or path,
            "description": description,
            "path": path,
            "depth": depth,
            "resource_hints": resource_hints,
            "_links": internal_links,
        }

    def _resolve_link(self, href, base):
        """Resolve a link to absolute URL."""
        if not href or _is_data_uri(href):
            return None
        try:
            href = urljoin(base, href.strip()).split("#")[0]  # strip fragments
            urlparse(href)  # raises for http://[your-server]/ and similar
        except ValueError:
            log.debug(f"Skipped a malformed link: {href!r}")
            return None
        return href if href else None

    @staticmethod
    def _host_key(netloc):
        """example.com and www.example.com count as one site."""
        netloc = netloc.lower()
        return netloc[4:] if netloc.startswith("www.") else netloc

    def _is_same_domain(self, url):
        """Check if URL belongs to the same domain."""
        parsed = urlparse(url)
        return self._host_key(parsed.netloc) == self._host_key(self.domain)

    def _normalize_url(self, url):
        """Normalize URL for deduplication."""
        parsed = urlparse(url)
        # Strip fragment, normalize trailing slash
        path = parsed.path.rstrip("/") or "/"
        # Keep query params for differentiation but sort them
        query = parsed.query
        if query:
            params = sorted(query.split("&"))
            query = "&".join(params)
        return f"{parsed.scheme}://{self._host_key(parsed.netloc)}{path}{'?' + query if query else ''}"
