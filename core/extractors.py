import asyncio
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from .media import base_opts, format_opts

log = logging.getLogger("frostflow.extractors")

# Thread pool for running yt-dlp (it's synchronous internally)
_executor = ThreadPoolExecutor(max_workers=3)

# Patterns that indicate a video/media URL requiring yt-dlp
VIDEO_SITE_PATTERNS = [
    r"(youtube\.com|youtu\.be)",
    r"(vimeo\.com)",
    r"(dailymotion\.com)",
    r"(twitch\.tv)",
    r"(twitter\.com|x\.com)/.+/status",
    r"(instagram\.com)/(p|reel|tv|stories)/",
    r"(facebook\.com|fb\.watch)/.+/videos?",
    r"(tiktok\.com)",
    r"(reddit\.com)/.+/comments",
    r"(soundcloud\.com)",
    r"(bandcamp\.com)",
    r"(bilibili\.com)",
    r"(nicovideo\.jp)",
    r"(rumble\.com)",
    r"(odysee\.com)",
    r"(streamable\.com)",
    r"(v\.redd\.it)",
    r"(clips\.twitch\.tv)",
]

DIRECT_DOWNLOAD_EXTENSIONS = {
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
    ".exe", ".msi", ".dmg", ".deb", ".rpm", ".appimage",
    ".pdf", ".doc", ".docx", ".xls", ".xlsx",
    ".iso", ".img", ".bin",
    ".mp4", ".mkv", ".avi", ".mov",  # direct file links, not pages
    ".mp3", ".flac", ".wav", ".aac", ".ogg",
    ".jpg", ".jpeg", ".png", ".gif", ".svg", ".webp",
}


def _check_ytdlp():
    """Check if yt-dlp is available as a Python module."""
    try:
        import yt_dlp  # noqa: F401
        return True
    except ImportError:
        log.error("yt-dlp not installed. Install with: pip install yt-dlp")
        return False


def is_video_site(url):
    for pattern in VIDEO_SITE_PATTERNS:
        if re.search(pattern, url, re.IGNORECASE):
            return True
    return False


def is_direct_download(url):
    parsed = urlparse(url)
    path = parsed.path.lower().rstrip("/")
    ext = "." + path.rsplit(".", 1)[-1] if "." in path else ""
    return ext in DIRECT_DOWNLOAD_EXTENSIONS


def extract_entries(url, quality="best"):
    """The videos behind a link: every one of a playlist, else the one. Blocking.

    Raises RuntimeError with yt-dlp's own reason. Nothing is downloaded.
    """
    if not _check_ytdlp():
        raise RuntimeError("yt-dlp is not installed. Install it with: pip install yt-dlp")
    import yt_dlp

    is_playlist = "playlist" in url.lower() or "list=" in url.lower()
    opts = {**base_opts(), **format_opts(quality), "extract_flat": "in_playlist" if is_playlist else False,
            "noplaylist": not is_playlist}
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            found = list(info["entries"]) if info and info.get("entries") is not None else [info]
    except Exception as e:
        raise RuntimeError(str(e)) from e

    entries = []
    for item in found:
        if not item:
            continue
        # A flat entry's url is its page. A full entry's url is one raw stream.
        flat = item.get("_type") in ("url", "url_transparent")
        entries.append({
            "url": item.get("url") if flat else item.get("webpage_url") or item.get("url"),
            "title": item.get("title") or "Unknown",
            "duration": item.get("duration"),
            "thumbnail": item.get("thumbnail"),
            "resolution": item.get("resolution") or "",
        })
    return entries


def _get_formats_sync(url):
    """Synchronous format listing (runs in thread pool)."""
    import yt_dlp

    with yt_dlp.YoutubeDL(base_opts()) as ydl:
        info = ydl.extract_info(url, download=False)
        return info


async def get_available_formats(url):
    """List all available formats for a video URL."""
    if not _check_ytdlp():
        return None

    try:
        loop = asyncio.get_event_loop()
        info = await loop.run_in_executor(_executor, _get_formats_sync, url)

        if not info:
            return None

        formats = []
        for f in info.get("formats", []):
            formats.append({
                "format_id": f.get("format_id"),
                "ext": f.get("ext"),
                "resolution": f.get("resolution", "audio" if f.get("vcodec") == "none" else ""),
                "fps": f.get("fps"),
                "filesize": f.get("filesize") or f.get("filesize_approx"),
                "vcodec": f.get("vcodec", ""),
                "acodec": f.get("acodec", ""),
                "tbr": f.get("tbr"),
                "note": f.get("format_note", ""),
            })
        return {
            "title": info.get("title", "Unknown"),
            "thumbnail": info.get("thumbnail"),
            "duration": info.get("duration"),
            "formats": formats,
        }
    except Exception as e:
        log.error(f"Format listing error: {e}")
        return None


async def analyze_url(url):
    """Analyze a URL and determine the best download strategy.
    Returns: dict with strategy, metadata, and download info."""
    url = url.strip()

    if is_direct_download(url):
        return {
            "strategy": "direct",
            "url": url,
            "requires_ytdlp": False,
        }

    if is_video_site(url):
        formats = await get_available_formats(url)
        return {
            "strategy": "ytdlp",
            "url": url,
            "requires_ytdlp": True,
            "formats": formats,
        }

    # Default: try direct download
    return {
        "strategy": "direct",
        "url": url,
        "requires_ytdlp": False,
    }
