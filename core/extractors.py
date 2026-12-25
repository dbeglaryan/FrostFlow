import asyncio
import json
import logging
import os
import re
import uuid
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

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
        import yt_dlp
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


def _extract_info_sync(url, format_selector="best"):
    """Synchronous yt-dlp info extraction (runs in thread pool)."""
    import yt_dlp

    is_playlist = "playlist" in url.lower() or "list=" in url.lower()
    ydl_opts = {
        "format": format_selector,
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist" if is_playlist else False,
        "noplaylist": not is_playlist,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=False)
        return info


async def extract_with_ytdlp(url, format_selector="best"):
    """Use yt-dlp to extract download info from video sites.
    Returns list of download entries with url, filename, format info."""
    if not _check_ytdlp():
        return None

    try:
        loop = asyncio.get_event_loop()
        info = await loop.run_in_executor(
            _executor, _extract_info_sync, url, format_selector
        )

        if not info:
            return None

        # Handle playlists
        entries_data = info.get("entries", [info])
        entries = []
        for item in entries_data:
            if item is None:
                continue
            entry = {
                "url": item.get("url") or item.get("webpage_url"),
                "title": item.get("title", "Unknown"),
                "filename": _build_ytdlp_filename(item),
                "filesize": item.get("filesize") or item.get("filesize_approx") or 0,
                "format": item.get("format", ""),
                "format_id": item.get("format_id", ""),
                "ext": item.get("ext", "mp4"),
                "resolution": item.get("resolution", ""),
                "fps": item.get("fps"),
                "vcodec": item.get("vcodec", ""),
                "acodec": item.get("acodec", ""),
                "thumbnail": item.get("thumbnail"),
                "duration": item.get("duration"),
                "is_extractable": True,
            }
            entries.append(entry)

        return entries if entries else None

    except Exception as e:
        log.error(f"yt-dlp extraction error: {e}")
        return None


def _get_formats_sync(url):
    """Synchronous format listing (runs in thread pool)."""
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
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


def _download_sync(url, dest_folder, format_selector="best", progress_hook=None):
    """Synchronous yt-dlp download (runs in thread pool)."""
    import yt_dlp

    from .media_files import MediaWorkdir

    def _progress_hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            downloaded = d.get("downloaded_bytes", 0)
            speed = d.get("speed") or 0
            eta = d.get("eta") or 0
            percent = (downloaded / total * 100) if total > 0 else 0

            if progress_hook:
                progress_hook({
                    "percent": round(percent, 1),
                    "speed": speed,
                    "speed_formatted": _format_speed(speed),
                    "eta_formatted": _format_eta(eta),
                    "status": "downloading",
                    "downloaded": downloaded,
                    "file_size": total,
                })

        elif d["status"] == "finished":
            if progress_hook:
                progress_hook({
                    "percent": 100,
                    "status": "processing",
                    "speed_formatted": "Merging...",
                    "eta_formatted": "",
                })

    work = MediaWorkdir(dest_folder, uuid.uuid4().hex[:16])
    saved = []
    ydl_opts = {
        "format": format_selector,
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [_progress_hook],
        "noplaylist": "playlist" not in url.lower(),
        **work.ydl_opts(),
        # A playlist URL can yield hundreds of files, so move each one as it finishes.
        "post_hooks": [lambda path: saved.append(work.publish_one(path, categorize=False))],
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
    finally:
        work.close()

    if not saved:
        raise RuntimeError("The download finished but no file was saved")
    return saved[-1]


async def download_with_ytdlp(url, dest_folder, format_selector="best",
                               progress_callback=None):
    """Download using yt-dlp Python API (for complex streams that need muxing)."""
    if not _check_ytdlp():
        return {"success": False, "error": "yt-dlp not installed"}

    try:
        loop = asyncio.get_event_loop()

        # Bridge: yt-dlp progress hook -> async callback
        def on_progress(data):
            if progress_callback:
                progress_callback(data)

        filename = await loop.run_in_executor(
            _executor, _download_sync, url, dest_folder, format_selector, on_progress
        )

        return {"success": True, "filename": filename}

    except Exception as e:
        log.error(f"yt-dlp download error: {e}")
        return {"success": False, "error": str(e)}


def _build_ytdlp_filename(info):
    title = info.get("title", "video")
    title = re.sub(r'[<>:"/\\|?*]', "_", title)
    ext = info.get("ext", "mp4")
    return f"{title}.{ext}"


def _format_speed(bps):
    if not bps or bps <= 0:
        return "0 B/s"
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if bps < 1024:
            return f"{bps:.1f} {unit}"
        bps /= 1024
    return f"{bps:.1f} TB/s"


def _format_eta(seconds):
    if not seconds or seconds <= 0:
        return "--:--"
    if seconds < 60:
        return f"{int(seconds)}s"
    m, s = divmod(int(seconds), 60)
    if m < 60:
        return f"{m}m {s}s"
    h, m = divmod(m, 60)
    return f"{h}h {m}m"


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
