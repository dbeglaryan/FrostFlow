import eel
import asyncio
import hashlib
import os
import re
import shutil
import logging
import traceback
import time
import threading
from core.engine import (SwarmEngine, DownloadError, PermanentDownloadError, WebPageError,
                         discard_download)
from core.config import Config
from core.state_manager import StateManager
from core.extractors import is_video_site
from core.utils import get_category_folder, format_size, auto_organize_path, build_subfolder_from_rule

# ── Logging ──
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("frostflow.main")

# ── Globals ──
eel.init("web")
cfg = Config().load()

# Registry of active download engines for pause/resume/cancel
_active_engines = {}  # download_id -> {"engine": SwarmEngine, "type": "swarm"|"ytdlp", ...}


# ── Helpers ──

# Semaphore to limit concurrent batch downloads (prevents DB lock storms)
_batch_semaphore = threading.Semaphore(5)


def _make_dl_id(url):
    return hashlib.sha256(f"{url}:{time.time()}".encode()).hexdigest()[:16]


def _safe_filename(title, ext):
    safe = re.sub(r'[<>:"/\\|?*]', "_", title or "video")
    if len(safe) > 180:
        safe = safe[:180]
    return f"{safe}.{ext or 'mp4'}"


def _normalize_url(url):
    """Auto-prefix https:// if user enters a bare domain like 'example.com'."""
    url = url.strip()
    if not url:
        return url
    if not re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*://', url):
        url = "https://" + url
    return url


# ── Post-Download Hooks ──

def _run_post_hooks(filepath, url, file_hash=None, file_size=0, speed=0, duration=0):
    """Run post-download hooks and webhook notifications."""
    import fnmatch, subprocess, shlex
    from urllib.parse import urlparse

    filename = os.path.basename(filepath) if filepath else ""

    # Post-download shell hooks
    hooks = cfg.get("post_download_hooks", [])
    for hook in hooks:
        pattern = hook.get("pattern", "*")
        command = hook.get("command", "")
        if not command:
            continue
        if fnmatch.fnmatch(filename, pattern):
            try:
                # Sanitize all placeholder values to prevent command injection
                safe_filepath = shlex.quote(filepath or "")
                safe_filename = shlex.quote(filename)
                safe_url = shlex.quote(url or "")
                safe_hash = shlex.quote(file_hash or "")

                cmd = command.replace("{file}", safe_filepath)
                cmd = cmd.replace("{filename}", safe_filename)
                cmd = cmd.replace("{url}", safe_url)
                cmd = cmd.replace("{hash}", safe_hash)
                cmd = cmd.replace("{size}", str(file_size))
                cmd = cmd.replace("{speed}", str(int(speed)))
                cmd = cmd.replace("{duration}", str(int(duration)))

                env = os.environ.copy()
                env["OMNI_FILE"] = filepath or ""
                env["OMNI_URL"] = url or ""
                env["OMNI_HASH"] = file_hash or ""
                env["OMNI_SIZE"] = str(file_size)
                env["OMNI_SPEED"] = str(int(speed))

                log.info(f"Running post-hook: {cmd[:100]}")
                # Fire-and-forget: hooks run async. Use shlex.split instead of shell=True.
                subprocess.Popen(shlex.split(cmd), env=env)
            except Exception as e:
                log.warning(f"Post-hook failed: {e}")

    # Webhook notification
    webhook_url = cfg.get("webhook_url", "")
    if webhook_url:
        parsed = urlparse(webhook_url)
        if parsed.scheme not in ('http', 'https'):
            log.warning(f"Webhook URL has invalid scheme: {parsed.scheme}")
            return
        try:
            import urllib.request, json
            payload = json.dumps({
                "event": "download_complete",
                "filename": filename,
                "filepath": filepath,
                "url": url,
                "hash": file_hash,
                "size": file_size,
                "speed": speed,
                "duration": duration,
            }).encode()
            req = urllib.request.Request(webhook_url, data=payload, headers={"Content-Type": "application/json"})
            urllib.request.urlopen(req, timeout=10)
            log.info(f"Webhook sent to {webhook_url}")
        except Exception as e:
            log.warning(f"Webhook failed: {e}")


# ── Hash Verification ──

_expected_hashes = {}  # download_id -> expected_hash_string


@eel.expose
def set_expected_hash(download_id, expected_hash):
    """Set expected hash for verification after download."""
    _expected_hashes[download_id] = expected_hash.strip().lower()
    log.info(f"Hash verification set for {download_id}: {expected_hash[:16]}...")


@eel.expose
def verify_hash(download_id, actual_hash):
    """Verify a download's hash against expected."""
    expected = _expected_hashes.pop(download_id, None)
    if not expected or not actual_hash:
        return
    actual = actual_hash.strip().lower()
    match = actual == expected or actual.startswith(expected) or expected.startswith(actual)
    eel.hash_verification_result(download_id, match, expected, actual)()


# ── Eel Exposed Functions ──

_AUTH_REQUIRED_SITES = {
    "instagram.com": "Instagram",
    "facebook.com": "Facebook",
    "fb.watch": "Facebook",
    "twitter.com": "Twitter/X",
    "x.com": "Twitter/X",
}

# Social media sites — skip quality picker, just download best quality
_SOCIAL_MEDIA_PATTERNS = [
    r"(instagram\.com)/(p|reel|tv|stories)/",
    r"(tiktok\.com)",
    r"(twitter\.com|x\.com)/.+/status",
    r"(facebook\.com|fb\.watch)",
    r"(reddit\.com)/.+/comments",
    r"(v\.redd\.it)",
    r"(snapchat\.com)",
    r"(threads\.net)",
    r"(streamable\.com)",
]


def _is_social_media(url):
    """Check if URL is a social media post (skip quality picker, download immediately)."""
    for pattern in _SOCIAL_MEDIA_PATTERNS:
        if re.search(pattern, url, re.IGNORECASE):
            return True
    return False


def _is_youtube_playlist(url):
    """Check if URL is a YouTube playlist."""
    return bool(re.search(r'youtube\.com/playlist\?list=|youtube\.com/watch\?.*list=', url, re.IGNORECASE))


def _get_auth_site_name(url):
    """Check if URL is for a site that requires authentication."""
    from urllib.parse import urlparse
    domain = urlparse(url).netloc.lower().replace("www.", "")
    for pattern, name in _AUTH_REQUIRED_SITES.items():
        if pattern in domain:
            return name
    return None


def _get_ydl_cookie_opts():
    """Build yt-dlp cookie/ffmpeg options (shared across all extraction functions)."""
    opts = {}
    if cfg.get("use_browser_cookies", True):
        browser = _detect_browser_for_cookies()
        if browser:
            opts["cookiesfrombrowser"] = (browser,)
    cookie_file = cfg.get("cookie_file")
    if cookie_file and os.path.exists(cookie_file) and "cookiesfrombrowser" not in opts:
        opts["cookiefile"] = cookie_file
    # Tell yt-dlp where to find ffmpeg (respects user-configured path)
    from core.compressor import _get_ffmpeg_exe
    ffmpeg_exe = _get_ffmpeg_exe("ffmpeg")
    ffmpeg_dir = os.path.dirname(os.path.abspath(ffmpeg_exe)) if os.path.isfile(ffmpeg_exe) else None
    if ffmpeg_dir:
        opts["ffmpeg_location"] = ffmpeg_dir
    return opts


_subtitle_prefs = {"enabled": False, "lang": "en", "auto": True}


@eel.expose
def set_subtitle_prefs(enabled, lang="en", auto_generated=True):
    """Set subtitle preferences for next video download."""
    global _subtitle_prefs
    _subtitle_prefs = {"enabled": enabled, "lang": lang, "auto": auto_generated}
    log.info(f"Subtitle prefs: enabled={enabled}, lang={lang}, auto={auto_generated}")


@eel.expose
def trigger_download(url, headers=None, allow_web_page=False):
    """User pasted URL(s) and clicked download — routes to the right handler."""
    url = _normalize_url(url)
    if not url:
        return

    custom_headers = headers or {}

    # Split on commas, newlines
    urls = re.split(r'[,\n\r]+', url)
    urls = [_normalize_url(u) for u in urls if u.strip()]
    urls = [u for u in urls if u.startswith(("http://", "https://", "ftp://"))]

    if not urls:
        urls = [url]

    log.info(f"Download requested: {len(urls)} URL(s)" + (f" with {len(custom_headers)} custom headers" if custom_headers else ""))

    for single_url in urls:
        single_url = single_url.strip()
        if not single_url:
            continue

        if _is_youtube_playlist(single_url):
            # YouTube playlist — load all videos for selection
            eel.spawn(_extract_playlist, single_url)
        elif _is_social_media(single_url):
            # Social media — show quick-action picker (video or audio)
            eel.show_social_action_picker(single_url)()
        elif is_video_site(single_url):
            # YouTube / Vimeo / etc — show quality picker
            eel.spawn(_extract_formats, single_url)
        else:
            # Direct file download
            dl_id = _make_dl_id(single_url)
            short_name = single_url.split("/")[-1].split("?")[0][:60] or single_url[:60]
            eel.add_download_card(dl_id, short_name, single_url, 0)()
            eel.spawn(_run_swarm_download, single_url, dl_id, None, custom_headers, allow_web_page)


@eel.expose
def start_video_download(url, format_id):
    """User selected a quality from the picker — start the download."""
    log.info(f"Video download: {url} format={format_id}")
    dl_id = _make_dl_id(url)

    # Check if this is a muted download request
    if format_id.endswith("_muted"):
        actual_format = format_id.replace("_muted", "")
        eel.spawn(_run_video_download_muted, url, dl_id, actual_format)
    else:
        eel.spawn(_run_video_download, url, dl_id, format_id)


@eel.expose
def social_download_video(url):
    """User chose 'Download Video' from the social media action picker."""
    url = _normalize_url(url)
    if not url:
        return
    dl_id = _make_dl_id(url)
    eel.add_download_card(dl_id, "Downloading...", url, 0)()
    eel.spawn(_run_video_download, url, dl_id, "best")


@eel.expose
def social_extract_audio(url, format_type="mp3"):
    """User chose 'Extract Audio' from the social media action picker."""
    extract_audio(url, format_type)


def _run_video_download_muted(url, dl_id, format_id):
    """Download video without audio (muted version)."""
    import yt_dlp

    try:
        # Map quality presets to video-only format strings
        video_only_map = {
            "bestvideo+bestaudio/best": "bestvideo/best",
            "best": "bestvideo/best",
            "1080": "bestvideo[height<=1080]/best[height<=1080]",
            "720": "bestvideo[height<=720]/best[height<=720]",
            "480": "bestvideo[height<=480]/best[height<=480]",
        }
        video_format = video_only_map.get(format_id, f"bestvideo[height<={format_id}]" if format_id.isdigit() else "bestvideo/best")

        dest_folder = cfg.get("download_dir")
        eel.update_progress({
            "download_id": dl_id, "percent": 0,
            "speed_formatted": "Downloading muted...", "eta_formatted": "",
            "status": "downloading", "connections": 0,
        })()

        def progress_hook(d):
            try:
                if d["status"] == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded = d.get("downloaded_bytes", 0)
                    speed = d.get("speed") or 0
                    eta = d.get("eta") or 0
                    percent = (downloaded / total * 100) if total > 0 else 0
                    speed_str = f"{speed / 1048576:.1f} MB/s" if speed > 1048576 else f"{speed / 1024:.0f} KB/s" if speed > 0 else "..."
                    eel.update_progress({
                        "download_id": dl_id, "percent": round(percent, 1),
                        "speed_formatted": speed_str, "eta_formatted": f"{int(eta)}s" if eta else "--:--",
                        "status": "downloading", "connections": 0,
                    })()
                elif d["status"] == "finished":
                    eel.update_progress({
                        "download_id": dl_id, "percent": 99,
                        "speed_formatted": "Processing...", "eta_formatted": "",
                        "status": "downloading", "connections": 0,
                    })()
            except Exception:
                pass

        ydl_opts = {
            "format": video_format,
            "outtmpl": os.path.join(dest_folder, "%(title)s_muted.%(ext)s"),
            "quiet": True, "no_warnings": True,
            "progress_hooks": [progress_hook],
            "noplaylist": True,
            "postprocessor_args": {"ffmpeg": ["-an"]},  # strip audio
            **_get_ydl_cookie_opts(),
        }

        import io, sys
        old_stderr = sys.stderr
        sys.stderr = io.StringIO()
        try:
            info, prepared = _ytdlp_extract_download(ydl_opts, url)
            filename = prepared if prepared else "video_muted"
        finally:
            sys.stderr = old_stderr

        display = os.path.basename(filename) if filename else "video_muted"
        eel.download_completed(dl_id, display)()
        log.info(f"Muted download completed: {display}")

        # Post-download hooks (non-blocking)
        _filepath = filename if filename and os.path.isabs(filename) else os.path.join(dest_folder, display)
        threading.Thread(target=_run_post_hooks, args=(_filepath, url), daemon=True).start()

    except Exception as e:
        log.error(f"Muted download failed: {e}")
        eel.download_error(dl_id, str(e))()


# ── Playlist Extraction ──

def _extract_playlist(url):
    """Extract all videos from a YouTube playlist and send to UI for selection.

    IMPORTANT: eel runs this as a gevent greenlet, and the app does NOT
    monkey-patch gevent, so yt-dlp's blocking network I/O would otherwise stall
    the entire gevent hub — including the websocket that talks to the UI. For a
    big playlist (900+ videos) that stall lasts long enough that the browser
    drops the connection and the playlist never loads.

    So the blocking extraction is done in a REAL OS thread while this greenlet
    just polls and pumps loading messages, keeping the hub (and websocket)
    responsive. This mirrors how _run_swarm_download offloads its heavy work.
    """
    eel.playlist_loading("Fetching video list…")()

    result = {"videos": None, "title": "Playlist", "error": None, "expected": 0}
    done = threading.Event()

    def worker():
        import yt_dlp
        import io, sys

        try:
            ydl_opts = {
                "quiet": True,
                "no_warnings": True,
                "extract_flat": "in_playlist",  # Fast flat extraction within playlist
                "noplaylist": False,             # Allow playlist extraction
                "ignoreerrors": True,            # skip unavailable entries, keep the rest
                "socket_timeout": 30,            # don't hang forever on a stuck request
                "retries": 5,
                "extractor_retries": 3,
                **_get_ydl_cookie_opts(),
            }

            old_stderr = sys.stderr
            sys.stderr = io.StringIO()
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            finally:
                sys.stderr = old_stderr

            if not info:
                result["error"] = "Failed to load playlist"
                return

            playlist_title = info.get("title", "Playlist")

            # entries can be a generator/LazyList — always materialize to a real
            # list (this is what actually drives the paginated network fetches).
            raw_entries = info.get("entries")
            entries = list(raw_entries) if raw_entries is not None else []

            # If still empty, try nested playlist structure (playlist of playlists)
            if not entries and info.get("_type") == "playlist" and info.get("url"):
                log.info("Retrying playlist extraction with full mode...")
                ydl_opts["extract_flat"] = False
                old_stderr = sys.stderr
                sys.stderr = io.StringIO()
                try:
                    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                        info = ydl.extract_info(url, download=False)
                finally:
                    sys.stderr = old_stderr
                if info:
                    playlist_title = info.get("title", playlist_title)
                    raw_entries = info.get("entries")
                    entries = list(raw_entries) if raw_entries else []

            videos = []
            for i, entry in enumerate(entries):
                if entry is None:
                    continue

                # Extract thumbnail safely
                thumb = entry.get("thumbnail", "")
                if not thumb:
                    thumbs = entry.get("thumbnails")
                    if thumbs and isinstance(thumbs, list) and len(thumbs) > 0:
                        thumb = thumbs[0].get("url", "")

                videos.append({
                    "url": entry.get("url") or entry.get("webpage_url") or f"https://www.youtube.com/watch?v={entry.get('id', '')}",
                    "title": entry.get("title") or f"Video {i + 1}",
                    "thumbnail": thumb,
                    "duration": entry.get("duration") or 0,
                    "index": i + 1,
                })

            result["title"] = playlist_title
            result["videos"] = videos
            # yt-dlp's own idea of the total, used to detect silent truncation
            # (e.g. an outdated yt-dlp that stops paginating at 100).
            result["expected"] = info.get("playlist_count") or 0

        except Exception as e:
            result["error"] = str(e)
            log.error(f"Playlist extraction failed: {e}\n{traceback.format_exc()}")
        finally:
            done.set()

    threading.Thread(target=worker, daemon=True).start()

    # Poll from the greenlet so the gevent hub / websocket stays alive while the
    # (blocking) extraction runs on the real thread above.
    ticks = 0
    while not done.is_set():
        eel.sleep(0.25)  # gevent-cooperative — yields to the websocket server
        ticks += 1
        if ticks % 4 == 0:  # ~once per second
            secs = ticks // 4
            msg = "Fetching video list…" if secs < 3 else f"Loading large playlist… {secs}s elapsed"
            try:
                eel.playlist_loading(msg)()
            except Exception:
                pass

    if result["error"]:
        eel.playlist_error(f"Playlist load failed: {result['error']}")()
        return

    videos = result["videos"] or []
    if not videos:
        eel.playlist_error("No videos found in this playlist")()
        return

    log.info(f"Playlist loaded: {result['title']} — {len(videos)} videos")
    eel.show_playlist(result["title"], videos)()

    # Detect silent truncation (e.g. an outdated yt-dlp that stops at 100 items).
    # A handful missing is normal (unavailable/deleted videos with ignoreerrors),
    # so only warn when a large fraction is missing.
    expected = result.get("expected") or 0
    if expected and len(videos) < expected * 0.9:
        log.warning(f"Playlist truncated: got {len(videos)} of {expected}")
        eel.show_error(
            f"Loaded {len(videos)} of {expected} tracks. If many are missing, "
            f"update yt-dlp (pip install -U yt-dlp) and reload the playlist."
        )()


@eel.expose
def download_playlist(videos, quality="720", muted=False):
    """Download selected playlist videos at chosen quality.

    Args:
        videos: list of {url, title, thumbnail}
        quality: "best", "1080", "720", "480", "audio"
        muted: also download a muted version of each
    """
    if not videos:
        return

    # Map quality to yt-dlp format string (always video+audio merged)
    quality_formats = {
        "best": "bestvideo+bestaudio/best",
        "1080": "bestvideo[height<=1080]+bestaudio/best[height<=1080]",
        "720": "bestvideo[height<=720]+bestaudio/best[height<=720]",
        "480": "bestvideo[height<=480]+bestaudio/best[height<=480]",
        "audio": "bestaudio/best",
    }
    format_id = quality_formats.get(quality, "bestvideo[height<=720]+bestaudio/best")

    log.info(f"Playlist download: {len(videos)} videos, quality={quality}, muted={muted}")

    for v in videos:
        url = v.get("url")
        title = v.get("title", "video")
        if not url:
            continue

        dl_id = _make_dl_id(url)

        if quality == "audio":
            # "Audio Only" → produce a real audio file (MP3), the same as the
            # standalone Extract Audio feature. Downloading the raw "bestaudio"
            # stream instead would leave a .webm/.m4a that opens in a video
            # player rather than the audio track the user asked for.
            short_name = _safe_filename(title, "mp3") if title else url[:60]
            eel.add_download_card(dl_id, short_name, url, 0)()
            eel.spawn(_run_audio_extraction, url, dl_id, "mp3")
            continue

        # Download with audio
        short_name = _safe_filename(title, "mp4") if title else url[:60]
        eel.add_download_card(dl_id, short_name, url, 0)()
        eel.spawn(_run_video_download, url, dl_id, format_id)

        # Also download muted version if requested
        if muted:
            dl_id_muted = _make_dl_id(url + "_muted")
            eel.add_download_card(dl_id_muted, f"{short_name} (muted)", url, 0)()
            eel.spawn(_run_video_download_muted, url, dl_id_muted, quality)


@eel.expose
def download_playlist_transcripts(videos, lang="en", output_format="srt"):
    """Download transcripts for selected playlist videos."""
    if not videos:
        return
    log.info(f"Playlist transcript download: {len(videos)} videos, lang={lang}, format={output_format}")
    for v in videos:
        url = v.get("url")
        if not url:
            continue
        dl_id = _make_dl_id(url + "_transcript")
        title = v.get("title", "video")
        eel.add_download_card(dl_id, f"{title[:50]} (transcript)", url, 0)()
        eel.spawn(_run_transcript_download, url, dl_id, lang, output_format)


# ── Format Extraction (runs in eel.spawn thread) ──

def _extract_formats(url):
    """Extract available formats for YouTube/Vimeo and show simplified quality picker."""
    import yt_dlp
    import io, sys

    try:
        ydl_opts = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            **_get_ydl_cookie_opts(),
        }

        old_stderr = sys.stderr
        sys.stderr = io.StringIO()
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        finally:
            sys.stderr = old_stderr

        if not info:
            site_name = _get_auth_site_name(url)
            if site_name:
                eel.show_error(
                    f"{site_name} requires login. Set a cookies.txt file in Settings."
                )()
            else:
                eel.show_error("Failed to extract video info")()
            return

        title = info.get("title", "Unknown")
        thumbnail = info.get("thumbnail", "")
        duration = info.get("duration", 0)

        # Build simplified format list — always video+audio merged
        # Find what resolutions are available
        available_heights = set()
        for f in info.get("formats", []):
            h = f.get("height")
            if h and f.get("vcodec", "none") != "none":
                available_heights.add(h)

        formats = []

        # Best quality (always first)
        formats.append({
            "format_id": "bestvideo+bestaudio/best",
            "label": "Best Quality (video + audio)",
            "resolution": "best",
            "ext": "mp4",
            "filesize": 0,
            "filesize_formatted": "auto",
            "has_video": True,
            "has_audio": True,
            "height": 99999,
            "fps": None,
            "note": "Highest available resolution, merged",
        })

        # Preset quality levels (only show if available)
        presets = [
            (2160, "4K", "bestvideo[height<=2160]+bestaudio/best[height<=2160]"),
            (1440, "1440p", "bestvideo[height<=1440]+bestaudio/best[height<=1440]"),
            (1080, "1080p", "bestvideo[height<=1080]+bestaudio/best[height<=1080]"),
            (720, "720p", "bestvideo[height<=720]+bestaudio/best[height<=720]"),
            (480, "480p", "bestvideo[height<=480]+bestaudio/best[height<=480]"),
            (360, "360p", "bestvideo[height<=360]+bestaudio/best[height<=360]"),
        ]

        for height, label, fmt_id in presets:
            # Only show if this resolution or higher exists
            if any(h >= height for h in available_heights):
                formats.append({
                    "format_id": fmt_id,
                    "label": f"{label} (video + audio)",
                    "resolution": label,
                    "ext": "mp4",
                    "filesize": 0,
                    "filesize_formatted": "auto",
                    "has_video": True,
                    "has_audio": True,
                    "height": height,
                    "fps": None,
                    "note": f"Up to {label}, video+audio merged",
                })

        # Muted versions
        formats.append({
            "format_id": "bestvideo+bestaudio/best_muted",
            "label": "Best Quality (muted — no audio)",
            "resolution": "best",
            "ext": "mp4",
            "filesize": 0,
            "filesize_formatted": "auto",
            "has_video": True,
            "has_audio": False,
            "height": 50000,
            "fps": None,
            "note": "Video only, no audio track",
        })

        for height, label, _ in presets:
            if any(h >= height for h in available_heights) and height >= 480:
                formats.append({
                    "format_id": f"{height}_muted",
                    "label": f"{label} (muted — no audio)",
                    "resolution": label,
                    "ext": "mp4",
                    "filesize": 0,
                    "filesize_formatted": "auto",
                    "has_video": True,
                    "has_audio": False,
                    "height": height - 1,  # Sort below the audio version
                    "fps": None,
                    "note": f"Up to {label}, no audio",
                })

        # Audio only
        formats.append({
            "format_id": "bestaudio",
            "label": "Audio Only (best quality)",
            "resolution": "audio",
            "ext": "m4a",
            "filesize": 0,
            "filesize_formatted": "auto",
            "has_video": False,
            "has_audio": True,
            "height": 0,
            "fps": None,
            "note": "Audio only, no video",
        })

        eel.show_format_picker(url, title, thumbnail, duration, formats)()

    except Exception as e:
        log.error(f"Format extraction failed: {e}\n{traceback.format_exc()}")
        error_str = str(e).lower()

        site_name = _get_auth_site_name(url)
        if site_name and any(kw in error_str for kw in ["login", "sign in", "cookie", "private", "403", "401", "not available"]):
            eel.show_error(
                f"{site_name} requires login. Set a cookies.txt in Settings."
            )()
            return

        # Fall back to direct download
        dl_id = _make_dl_id(url)
        eel.add_download_card(dl_id, url[:60], url, 0)()
        eel.spawn(_run_video_download, url, dl_id, "best")


# ── Turbo Downloader Detection ──

def _detect_aria2c():
    """Check if aria2c is available on the system."""
    if shutil.which("aria2c"):
        return True
    # Check common install locations on Windows
    import sys, glob
    if sys.platform == "win32":
        winget_pattern = os.path.expanduser(
            "~/AppData/Local/Microsoft/WinGet/Packages/aria2*/*/aria2c.exe"
        )
        for pattern in [winget_pattern]:
            matches = glob.glob(pattern)
            if matches:
                # Add to PATH for this process so yt-dlp can find it
                aria2c_dir = os.path.dirname(matches[0])
                if aria2c_dir not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = aria2c_dir + os.pathsep + os.environ.get("PATH", "")
                    log.info(f"Added aria2c to PATH: {aria2c_dir}")
                return True
        choco_path = os.path.join(os.environ.get("ProgramData", "C:\\ProgramData"), "chocolatey", "bin", "aria2c.exe")
        if os.path.exists(choco_path):
            return True
    return False


_cookie_cache = {"browser": None, "checked": False}


def _detect_browser_for_cookies():
    """Find a browser whose cookies are actually accessible (not locked).
    Returns browser name or None if no browser cookies are available.

    IMPORTANT: Chrome cookies are locked when Chrome is running (which it always is
    since eel uses Chrome for the GUI). We try Edge first, then other browsers,
    and skip Chrome entirely to avoid error spam.
    """
    # Cache result — no need to probe on every download
    if _cookie_cache["checked"]:
        return _cookie_cache["browser"]

    import yt_dlp
    import io
    import sys

    # Edge first (most likely available + not locked by eel), then others.
    # Chrome LAST because eel locks it.
    browsers = ["edge", "brave", "firefox", "vivaldi", "opera", "chromium", "chrome"]

    # Suppress stderr during cookie probing — yt-dlp prints ERROR lines
    # even with quiet=True when cookie DBs are missing/locked
    old_stderr = sys.stderr
    sys.stderr = io.StringIO()

    try:
        for browser in browsers:
            try:
                test_opts = {
                    "quiet": True,
                    "no_warnings": True,
                    "cookiesfrombrowser": (browser,),
                }
                with yt_dlp.YoutubeDL(test_opts) as ydl:
                    _ = ydl.cookiejar
                log.info(f"Cookie access OK: {browser}")
                _cookie_cache["browser"] = browser
                _cookie_cache["checked"] = True
                return browser
            except Exception:
                continue

        log.info("No browser cookies accessible — proceeding without cookies")
        _cookie_cache["browser"] = None
        _cookie_cache["checked"] = True
        return None
    finally:
        sys.stderr = old_stderr


def _build_turbo_opts(format_id, dest_folder, progress_hook):
    """Build yt-dlp options with every speed optimization available.

    NOTE: aria2c is NOT used as external downloader because it bypasses
    yt-dlp's progress hooks, making the UI show 0% the entire download.
    Instead we use yt-dlp's native concurrent fragment downloader with
    16 threads — fast AND shows progress in the UI.
    """
    n_frags = cfg.get("concurrent_fragments", 16)
    chunk_size = cfg.get("http_chunk_size", 10485760)
    throttled = cfg.get("throttled_rate", 100000)

    ydl_opts = {
        "format": format_id,
        "outtmpl": os.path.join(dest_folder, "%(title)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "progress_hooks": [progress_hook],
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "noprogress": False,
        "continuedl": False,

        # ── TURBO: 16 parallel fragment threads (doubled from 8) ──
        # (correct yt-dlp key — the old "concurrent_fragment_count" was silently ignored)
        "concurrent_fragment_downloads": n_frags,

        # ── TURBO: 10MB chunks — YouTube's anti-throttle sweet spot ──
        "http_chunk_size": chunk_size,

        # ── TURBO: Auto re-extract if throttled below 100KB/s ──
        # (correct yt-dlp key — the old "throttled_rate" was silently ignored)
        "throttledratelimit": throttled,

        # ── TURBO: Buffer more data before writing ──
        "buffersize": 1048576,  # 1MB read buffer

        # ── Network optimization ──
        "socket_timeout": 30,
    }

    # ── Bandwidth limiter ──
    bw_limit = cfg.get("bandwidth_limit", 0)
    if bw_limit > 0:
        ydl_opts["ratelimit"] = bw_limit
        log.info(f"TURBO: bandwidth limited to {bw_limit / 1024:.0f} KB/s")

    log.info(f"TURBO: yt-dlp native ({n_frags} concurrent fragments, 10MB chunks)")

    # ── TURBO: Use browser cookies for auth + higher rate limits ──
    if cfg.get("use_browser_cookies", True):
        browser = _detect_browser_for_cookies()
        if browser:
            ydl_opts["cookiesfrombrowser"] = (browser,)
            log.info(f"TURBO: using cookies from {browser}")

    # ── Cookie file fallback (for Instagram, Twitter, etc.) ──
    cookie_file = cfg.get("cookie_file")
    if cookie_file and os.path.exists(cookie_file) and "cookiesfrombrowser" not in ydl_opts:
        ydl_opts["cookiefile"] = cookie_file
        log.info(f"TURBO: using cookie file {cookie_file}")

    # ── ffmpeg location (custom path or resolved from PATH) ──
    from core.compressor import _get_ffmpeg_exe
    ffmpeg_exe = _get_ffmpeg_exe("ffmpeg")
    if os.path.isfile(ffmpeg_exe):
        ydl_opts["ffmpeg_location"] = os.path.dirname(os.path.abspath(ffmpeg_exe))

    return ydl_opts


# ── YouTube 403 Recovery ──
#
# YouTube's default `web` / `web_safari` player clients increasingly require a
# GVS PO token to fetch the actual video bytes. Without one, the *download*
# (not the metadata extraction) fails with:
#     ERROR: unable to download video data: HTTP Error 403: Forbidden
# The clients below fetch stream URLs that generally don't need a PO token, so
# when we hit a 403 we re-extract and retry through them before giving up.
_YT_CLIENT_FALLBACKS = [
    ["tv", "ios", "android_vr"],
    ["android", "ios", "mweb"],
]


def _is_forbidden_error(err):
    """True if `err` looks like the YouTube 403 / GVS-token download failure."""
    s = str(err).lower()
    return (
        "http error 403" in s
        or ("403" in s and "forbidden" in s)
        or "unable to download video data" in s
    )


def _with_player_clients(ydl_opts, clients):
    """Copy ydl_opts, pinning YouTube to specific player clients for a retry."""
    opts = dict(ydl_opts)
    extractor_args = dict(opts.get("extractor_args") or {})
    youtube_args = dict(extractor_args.get("youtube") or {})
    youtube_args["player_client"] = list(clients)
    extractor_args["youtube"] = youtube_args
    opts["extractor_args"] = extractor_args
    # Chunked range requests can themselves be what YouTube 403s, so drop the
    # explicit chunk size on fallback attempts and let yt-dlp stream normally.
    opts.pop("http_chunk_size", None)
    return opts


def _ytdlp_run(ydl_opts, url):
    """Run a yt-dlp download, recovering from cookie failures and 403s.

    On a 403 ("unable to download video data / Forbidden") it re-extracts with
    alternate YouTube player clients that don't require a PO token. Raises the
    last error if every strategy fails.
    """
    import yt_dlp

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            ydl.download([url])
        return
    except Exception as e:
        # Cookie DB locked/unreadable — retry once without cookies.
        if "cookie" in str(e).lower() and "cookiesfrombrowser" in ydl_opts:
            log.warning(f"Cookie error during download, retrying without cookies: {e}")
            no_cookie = dict(ydl_opts)
            no_cookie.pop("cookiesfrombrowser", None)
            return _ytdlp_run(no_cookie, url)
        if not _is_forbidden_error(e):
            raise
        last_err = e

    # 403 recovery ladder — try progressively different player clients.
    for clients in _YT_CLIENT_FALLBACKS:
        log.warning(f"403 recovery: retrying with player_client={clients}")
        try:
            with yt_dlp.YoutubeDL(_with_player_clients(ydl_opts, clients)) as ydl:
                ydl.download([url])
            log.info(f"403 recovery succeeded with player_client={clients}")
            return
        except Exception as e:
            last_err = e
            if not _is_forbidden_error(e):
                raise  # a different failure — stop cycling clients

    raise last_err


def _ytdlp_extract_download(ydl_opts, url):
    """extract_info(download=True) with the same cookie + 403 recovery as _ytdlp_run.

    Used by the audio-extraction and muted-download paths, which need the info
    dict for the output filename. Returns (info, prepared_filename).
    """
    import yt_dlp

    strategies = [ydl_opts] + [_with_player_clients(ydl_opts, c) for c in _YT_CLIENT_FALLBACKS]

    last_err = None
    for i, opts in enumerate(strategies):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=True)
                filename = ydl.prepare_filename(info) if info else None
            return info, filename
        except Exception as e:
            last_err = e
            # Cookie DB locked/unreadable — retry this strategy without cookies.
            if "cookie" in str(e).lower() and "cookiesfrombrowser" in opts:
                log.warning(f"Cookie error, retrying without cookies: {e}")
                no_cookie = dict(opts)
                no_cookie.pop("cookiesfrombrowser", None)
                try:
                    with yt_dlp.YoutubeDL(no_cookie) as ydl:
                        info = ydl.extract_info(url, download=True)
                        filename = ydl.prepare_filename(info) if info else None
                    return info, filename
                except Exception as e2:
                    last_err = e2
                    e = e2
            if not _is_forbidden_error(e):
                raise
            if i + 1 < len(strategies):
                next_clients = strategies[i + 1]["extractor_args"]["youtube"]["player_client"]
                log.warning(f"403 recovery: retrying with player_client={next_clients}")

    raise last_err


# ── Video Download (TURBO MODE) ──

def _run_video_download(url, dl_id, format_id):
    """Download video using yt-dlp TURBO MODE:
    - Parallel fragment downloading (N=8 threads)
    - 10MB chunk sizing (YouTube anti-throttle sweet spot)
    - Auto speed re-extraction if throttled
    - aria2c multi-connection per fragment (if installed)
    - Browser cookie auth for higher rate limits
    """
    import yt_dlp

    try:
        # Show card immediately
        eel.update_progress({
            "download_id": dl_id,
            "percent": 0,
            "speed_formatted": "TURBO: Initializing...",
            "eta_formatted": "",
            "status": "downloading",
            "connections": 0,
        })()

        final_filename = None
        final_filesize = 0
        start_time = time.time()
        peak_speed = 0
        cancel_event = threading.Event()
        _active_engines[dl_id] = {"cancel_event": cancel_event, "type": "ytdlp"}

        def progress_hook(d):
            nonlocal final_filename, final_filesize, peak_speed
            if cancel_event.is_set():
                raise Exception("Cancelled")
            try:
                if d["status"] == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded = d.get("downloaded_bytes", 0)
                    speed = d.get("speed") or 0
                    eta = d.get("eta") or 0
                    percent = (downloaded / total * 100) if total > 0 else 0
                    final_filesize = total

                    # Track peak speed
                    if speed > peak_speed:
                        peak_speed = speed

                    if speed > 1048576:
                        speed_str = f"{speed / 1048576:.1f} MB/s"
                    elif speed > 1024:
                        speed_str = f"{speed / 1024:.0f} KB/s"
                    elif speed > 0:
                        speed_str = f"{speed:.0f} B/s"
                    else:
                        speed_str = "..."

                    if eta and eta > 0:
                        if eta >= 3600:
                            h, rem = divmod(int(eta), 3600)
                            m, s = divmod(rem, 60)
                            eta_str = f"{h}h {m}m"
                        elif eta >= 60:
                            m, s = divmod(int(eta), 60)
                            eta_str = f"{m}m {s}s"
                        else:
                            eta_str = f"{int(eta)}s"
                    else:
                        eta_str = "--:--"

                    # Fragment info
                    frag_idx = d.get("fragment_index", 0)
                    frag_count = d.get("fragment_count", 0)
                    n_frags = cfg.get("concurrent_fragments", 8)

                    eel.update_progress({
                        "download_id": dl_id,
                        "percent": round(percent, 1),
                        "speed": speed,
                        "speed_formatted": speed_str,
                        "eta_formatted": eta_str,
                        "status": "downloading",
                        "downloaded": downloaded,
                        "file_size": total,
                        "connections": n_frags if frag_count else 1,
                    })()

                elif d["status"] == "finished":
                    final_filename = d.get("filename")
                    elapsed = time.time() - start_time
                    eel.update_progress({
                        "download_id": dl_id,
                        "percent": 99,
                        "speed": 0,
                        "speed_formatted": "Merging streams...",
                        "eta_formatted": "",
                        "status": "downloading",
                        "connections": 0,
                    })()

            except Exception as e:
                log.warning(f"Progress hook error: {e}")

        dest_folder = cfg.get("download_dir")

        # First extract info to get filename for the card
        extract_opts = {
            "format": format_id,
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
        }

        # Use cookies during extraction too (for age-restricted / members content)
        if cfg.get("use_browser_cookies", True):
            browser = _detect_browser_for_cookies()
            if browser:
                extract_opts["cookiesfrombrowser"] = (browser,)

        info = None
        try:
            with yt_dlp.YoutubeDL(extract_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as e:
            if "cookie" in str(e).lower():
                # Cookie loading failed — retry without cookies
                log.warning(f"Cookie error during extraction, retrying without cookies: {e}")
                extract_opts.pop("cookiesfrombrowser", None)
                with yt_dlp.YoutubeDL(extract_opts) as ydl:
                    info = ydl.extract_info(url, download=False)
            else:
                raise

        if info:
            title = info.get("title", "video")
            ext = info.get("ext", "mp4")
            filename = _safe_filename(title, ext)
            filesize = info.get("filesize") or info.get("filesize_approx") or 0
            eel.add_download_card(dl_id, filename, url, filesize)()
        else:
            eel.add_download_card(dl_id, "Video", url, 0)()

        # Clean up stale partial files from previous attempts
        if info:
            expected_path = os.path.join(dest_folder, _safe_filename(title, ext))
            for suffix in [".part", ".ytdl", ".temp"]:
                stale = expected_path + suffix
                if os.path.exists(stale):
                    try:
                        os.remove(stale)
                        log.info(f"Cleaned up stale file: {stale}")
                    except OSError:
                        pass

        # Build turbo download options
        ydl_opts = _build_turbo_opts(format_id, dest_folder, progress_hook)

        # Apply subtitle preferences if enabled
        if _subtitle_prefs.get("enabled"):
            ydl_opts["writesubtitles"] = True
            ydl_opts["writeautomaticsub"] = _subtitle_prefs.get("auto", True)
            ydl_opts["subtitleslangs"] = [_subtitle_prefs.get("lang", "en")]
            ydl_opts["subtitlesformat"] = "srt/vtt/best"

        n_frags = cfg.get("concurrent_fragments", 16)
        log.info(f"TURBO downloading: format={format_id} | "
                 f"frags={n_frags} | chunk=10MB")

        # Resilient download: recovers from cookie failures and YouTube 403s
        # (retries with alternate player clients that don't need a PO token).
        _ytdlp_run(ydl_opts, url)

        elapsed = time.time() - start_time
        avg_speed = final_filesize / max(elapsed, 0.001) if final_filesize else 0

        display_name = os.path.basename(final_filename) if final_filename else (filename if info else "Video")
        eel.download_completed(dl_id, display_name)()

        # Post-download hooks (non-blocking)
        _hook_path = final_filename or os.path.join(dest_folder, display_name)
        threading.Thread(target=_run_post_hooks, args=(_hook_path, url, None, final_filesize, avg_speed, elapsed), daemon=True).start()

        if avg_speed > 1048576:
            speed_summary = f"{avg_speed / 1048576:.1f} MB/s avg"
        else:
            speed_summary = f"{avg_speed / 1024:.0f} KB/s avg"
        peak_summary = f"{peak_speed / 1048576:.1f} MB/s peak" if peak_speed > 1048576 else ""
        log.info(f"TURBO completed: {display_name} | {speed_summary} | {peak_summary} | {elapsed:.1f}s")

        # Auto-categorize
        if cfg.get("auto_categorize") and final_filename and os.path.exists(final_filename):
            cat = get_category_folder(os.path.basename(final_filename))
            if cat:
                cat_path = os.path.join(dest_folder, cat)
                os.makedirs(cat_path, exist_ok=True)
                new_path = os.path.join(cat_path, os.path.basename(final_filename))
                try:
                    os.rename(final_filename, new_path)
                except OSError:
                    pass

    except Exception as e:
        # Auto-retry logic
        if cfg.get("auto_retry"):
            max_retries = cfg.get("max_retries", 3)
            for attempt in range(1, max_retries + 1):
                log.warning(f"Video download failed (attempt {attempt}/{max_retries}), retrying: {e}")
                eel.update_progress({
                    "download_id": dl_id, "percent": 0,
                    "speed_formatted": f"Retrying ({attempt}/{max_retries})...",
                    "eta_formatted": "", "status": "downloading", "connections": 0,
                })()
                time.sleep(5)
                try:
                    ydl_opts = _build_turbo_opts(format_id, dest_folder, progress_hook)
                    if _subtitle_prefs.get("enabled"):
                        ydl_opts["writesubtitles"] = True
                        ydl_opts["writeautomaticsub"] = _subtitle_prefs.get("auto", True)
                        ydl_opts["subtitleslangs"] = [_subtitle_prefs.get("lang", "en")]
                        ydl_opts["subtitlesformat"] = "srt/vtt/best"
                    _ytdlp_run(ydl_opts, url)
                    log.info(f"Retry {attempt} succeeded for {url}")
                    display_name = os.path.basename(final_filename) if final_filename else "Video"
                    eel.download_completed(dl_id, display_name)()
                    break
                except Exception as retry_err:
                    e = retry_err
                    if attempt == max_retries:
                        log.error(f"Video download failed after {max_retries} retries: {e}\n{traceback.format_exc()}")
                        eel.download_error(dl_id, str(e))()
        else:
            log.error(f"Video download failed: {e}\n{traceback.format_exc()}")
            eel.download_error(dl_id, str(e))()
    finally:
        _active_engines.pop(dl_id, None)


# ── SwarmEngine Download ──

def _run_swarm_download(direct_url, dl_id, filename, http_headers, allow_web_page=False):
    """Run SwarmEngine in a real thread, poll progress from eel-safe thread."""
    # Shared state between engine thread and eel thread
    progress_state = {
        "download_id": dl_id,
        "percent": 0,
        "speed": 0,
        "speed_formatted": "Starting...",
        "eta_formatted": "--:--",
        "status": "downloading",
        "connections": 0,
        "downloaded": 0,
        "file_size": 0,
    }
    done_event = threading.Event()
    result = {"error": None, "filename": filename}

    def engine_thread():
        """Runs asyncio SwarmEngine in its own thread."""
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(
                _async_engine(direct_url, dl_id, filename, http_headers,
                              progress_state, result, allow_web_page)
            )
        except Exception as e:
            result["error"] = str(e)
            result["web_page"] = isinstance(e, WebPageError)
            log.error(f"SwarmEngine thread error: {e}\n{traceback.format_exc()}")
        finally:
            done_event.set()
            loop.close()

    # Start engine in background thread
    t = threading.Thread(target=engine_thread, daemon=True)
    t.start()

    # Poll progress from eel.spawn thread (gevent-safe) and send to UI
    while not done_event.is_set():
        try:
            eel.update_progress(dict(progress_state))()
        except Exception:
            pass
        eel.sleep(0.3)  # gevent-compatible sleep

    # Final update
    if result.get("paused"):
        # Engine was paused — UI already notified via download_paused callback
        log.info(f"Download paused: {dl_id}")
    elif result.get("cancelled"):
        log.info(f"Download cancelled: {dl_id}")
    elif result.get("web_page"):  # retrying cannot help; the user may save it anyway
        eel.download_error(dl_id, result["error"], "web_page")()
    elif result["error"]:
        # Auto-retry logic for swarm downloads
        if cfg.get("auto_retry"):
            max_retries = cfg.get("max_retries", 3)
            for attempt in range(1, max_retries + 1):
                log.warning(f"Download failed (attempt {attempt}/{max_retries}), retrying: {result['error']}")
                eel.update_progress({
                    "download_id": dl_id, "percent": 0,
                    "speed_formatted": f"Retrying ({attempt}/{max_retries})...",
                    "eta_formatted": "", "status": "downloading", "connections": 0,
                })()
                time.sleep(5)
                retry_result = {"error": None, "filename": None, "hash": None}
                retry_done = threading.Event()
                retry_progress = dict(progress_state)
                loop = asyncio.new_event_loop()
                try:
                    loop.run_until_complete(
                        _async_engine(direct_url, dl_id, filename, http_headers,
                                      retry_progress, retry_result, allow_web_page)
                    )
                except Exception as retry_err:
                    retry_result["error"] = str(retry_err)
                finally:
                    loop.close()
                if retry_result.get("paused") or retry_result.get("cancelled"):
                    break
                if not retry_result["error"]:
                    display_name = retry_result.get("filename", filename)
                    file_hash = retry_result.get("hash")
                    eel.download_completed(dl_id, display_name, file_hash)()
                    log.info(f"Retry {attempt} succeeded: {display_name}")
                    break
                elif attempt == max_retries:
                    log.error(f"Download failed after {max_retries} retries: {retry_result['error']}")
                    eel.download_error(dl_id, retry_result["error"])()
        else:
            log.error(f"Download failed: {result['error']}")
            eel.download_error(dl_id, result["error"])()
    else:
        display_name = result.get("filename", filename)
        file_hash = result.get("hash")
        eel.download_completed(dl_id, display_name, file_hash)()
        log.info(f"Completed: {display_name}")

        # Post-download hooks (non-blocking)
        threading.Thread(target=_run_post_hooks,
                         args=(result["filepath"], direct_url, file_hash), daemon=True).start()


async def _async_engine(url, dl_id, forced_filename, http_headers,
                        progress_state, result, allow_web_page=False):
    """Core async SwarmEngine download — writes progress to shared dict."""
    state = StateManager()
    await state.init_db()

    engine = SwarmEngine(
        url=url,
        dest_folder=cfg.get("download_dir"),
        connections=cfg.get("max_connections_per_download", 32),
        download_id=dl_id,
    )
    if forced_filename:
        engine._forced_filename = forced_filename
    engine._extra_headers = http_headers or {}
    engine.allow_web_page = allow_web_page

    def on_progress(data):
        # Write to shared dict — eel thread reads it
        progress_state.update(data)

    _active_engines[dl_id] = {"engine": engine, "type": "swarm"}
    try:
        await engine.execute(progress_callback=on_progress)
    finally:
        if _active_engines.get(dl_id, {}).get("engine") is engine:  # not a newer run of this card
            _active_engines.pop(dl_id, None)

    # If paused, signal so _run_swarm_download doesn't fire download_completed
    if engine.status != "completed":
        result[engine.status] = True  # "paused" or "cancelled"
        return

    # Auto-categorize
    cat = get_category_folder(engine.filename)
    if cat:
        try:
            await engine.move_to(os.path.join(cfg.get("download_dir"), cat))
        except OSError as e:
            log.warning(f"Could not move {engine.filepath} into {cat}: {e}")

    result["filename"] = engine.filename
    result["filepath"] = engine.filepath
    result["hash"] = engine.file_hash


# ── Direct File Download (non-video URLs) ──

def _run_engine_download(url, dl_id):
    """Direct file download using SwarmEngine."""
    _run_swarm_download(url, dl_id, None, {})


# ── Settings / History ──

@eel.expose
def pause_download(download_id):
    """Pause an active download."""
    entry = _active_engines.get(download_id)
    if entry:
        if entry.get("type") == "swarm" and entry.get("engine"):
            entry["engine"].pause()
        elif entry.get("type") == "ytdlp" and entry.get("cancel_event"):
            entry["cancel_event"].set()
        log.info(f"Paused download: {download_id}")
    eel.download_paused(download_id)()


@eel.expose
def resume_download(download_id):
    """Resume a paused download."""
    log.info(f"Resume requested: {download_id}")
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        dl = loop.run_until_complete(state.get_download(download_id))
    finally:
        loop.close()

    if not dl:
        eel.download_error(download_id, "Download not found in database")()
        return

    url = dl["url"]
    # Re-start the download — SwarmEngine's _try_resume handles chunk continuation
    eel.spawn(_run_swarm_download, url, download_id, dl.get("filename"), {})


@eel.expose
def cancel_download(download_id):
    """Cancel an active download and clean up."""
    entry = _active_engines.pop(download_id, None)
    if entry and entry.get("type") == "swarm" and entry.get("engine"):
        entry["engine"].cancel()  # it deletes its part file and row after closing the file
    else:
        if entry and entry.get("type") == "ytdlp" and entry.get("cancel_event"):
            entry["cancel_event"].set()
        # Not running (paused, failed or interrupted): clean up here
        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(StateManager().init_db())
            loop.run_until_complete(discard_download(download_id))
        except Exception as e:
            log.warning(f"Failed to clean up download state: {e}")
        finally:
            loop.close()

    log.info(f"Cancelled download: {download_id}")


@eel.expose
def get_settings():
    eel.load_settings({
        "download_dir": cfg.get("download_dir"),
        "max_connections_per_download": cfg.get("max_connections_per_download"),
        "max_concurrent_downloads": cfg.get("max_concurrent_downloads"),
        "bandwidth_limit": cfg.get("bandwidth_limit"),
        "auto_categorize": cfg.get("auto_categorize"),
        "checksum_verify": cfg.get("checksum_verify"),
        "cookie_file": cfg.get("cookie_file") or "",
        "webhook_url": cfg.get("webhook_url", ""),
        "post_download_hooks": cfg.get("post_download_hooks", []),
        "auto_retry": cfg.get("auto_retry", False),
        "max_retries": cfg.get("max_retries", 5),
        "ffmpeg_path": cfg.get("ffmpeg_path", ""),
    })()


@eel.expose
def save_settings(settings):
    for key, value in settings.items():
        cfg.set(key, value)
    cfg.save()
    log.info("Settings saved")


@eel.expose
def browse_ffmpeg_folder():
    """Open a native folder picker so the user can locate ffmpeg."""
    def _pick():
        try:
            import tkinter as tk
            from tkinter import filedialog
            root = tk.Tk()
            root.withdraw()
            root.attributes("-topmost", True)
            folder = filedialog.askdirectory(title="Select folder containing ffmpeg")
            root.destroy()
            if folder:
                # Validate that the folder actually contains ffmpeg
                ffmpeg_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
                if os.path.isfile(os.path.join(folder, ffmpeg_name)):
                    eel.set_ffmpeg_path(folder)()
                else:
                    eel.set_ffmpeg_path(folder)()
                    eel.show_error("Warning: ffmpeg executable not found in the selected folder")()
        except Exception as e:
            log.error(f"Folder picker error: {e}")
    threading.Thread(target=_pick, daemon=True).start()


@eel.expose
def get_history():
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        history = loop.run_until_complete(state.get_history(50))
        eel.load_history(history)()
    except Exception as e:
        log.error(f"History load error: {e}")
        eel.load_history([])()
    finally:
        loop.close()


@eel.expose
def export_history(format_type="csv"):
    """Export download history as CSV or JSON."""
    import csv, json, io

    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        history = loop.run_until_complete(state.get_history(1000))
    finally:
        loop.close()

    if not history:
        eel.show_error("No history to export")()
        return

    dest_dir = cfg.get("download_dir")

    try:
        if format_type == "json":
            filepath = os.path.join(dest_dir, "frostflow_history.json")
            with open(filepath, "w", encoding="utf-8") as f:
                json.dump(history, f, indent=2, default=str)
        else:
            filepath = os.path.join(dest_dir, "frostflow_history.csv")
            with open(filepath, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(["URL", "Filename", "Size (bytes)", "Duration (s)", "Avg Speed (B/s)", "Completed At"])
                for h in history:
                    writer.writerow([
                        h.get("url", ""),
                        h.get("filename", ""),
                        h.get("file_size", 0),
                        round(h.get("duration", 0), 1),
                        round(h.get("avg_speed", 0), 0),
                        h.get("completed_at", ""),
                    ])
    except (IOError, OSError) as e:
        log.error(f"Failed to write file: {e}")
        eel.show_error(f"Export failed: {e}")()
        return

    log.info(f"History exported: {filepath}")
    eel.history_exported(filepath, format_type, len(history))()


# ── Website Resource Scanner ──

@eel.expose
def scan_website(url):
    """Scan a website for downloadable resources."""
    url = _normalize_url(url)
    if not url:
        return
    log.info(f"Website scan requested: {url}")
    eel.spawn(_run_scan, url)


def _run_scan(url):
    """Run the website scanner in a background thread."""
    from core.scraper import WebsiteScanner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        scanner = WebsiteScanner(url)

        def on_progress(data):
            try:
                eel.scan_progress(data)()
            except Exception:
                pass

        resources = loop.run_until_complete(scanner.scan(progress_callback=on_progress))

        # Send results to UI
        eel.scan_results(url, resources)()
        log.info(f"Scan complete: {len(resources)} resources found on {url}")

    except Exception as e:
        log.error(f"Website scan failed: {e}\n{traceback.format_exc()}")
        eel.scan_error(str(e))()
    finally:
        loop.close()


@eel.expose
def crawl_website(url, max_depth=3, max_pages=500):
    """Crawl a website to discover all pages."""
    url = _normalize_url(url)
    if not url:
        return
    log.info(f"Site crawl requested: {url} (depth={max_depth}, max={max_pages})")
    eel.spawn(_run_crawl, url, int(max_depth), int(max_pages))


def _run_crawl(url, max_depth, max_pages):
    """Run the site crawler in a background thread."""
    from core.scraper import SiteCrawler

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        crawler = SiteCrawler(url, max_depth=max_depth, max_pages=max_pages)

        def on_progress(data):
            try:
                eel.crawl_progress(data)()
            except Exception:
                pass

        pages = loop.run_until_complete(crawler.crawl(progress_callback=on_progress))

        # Send results to UI
        eel.crawl_results(url, pages)()
        log.info(f"Crawl complete: {len(pages)} pages found on {url}")

    except Exception as e:
        log.error(f"Site crawl failed: {e}\n{traceback.format_exc()}")
        eel.crawl_error(str(e))()
    finally:
        loop.close()


@eel.expose
def scan_selected_pages(page_urls):
    """Scan multiple pages for downloadable resources."""
    if not page_urls:
        return
    log.info(f"Multi-page scan requested: {len(page_urls)} pages")
    eel.spawn(_run_multi_scan, page_urls)


def _run_multi_scan(page_urls):
    """Scan multiple pages and aggregate results."""
    from core.scraper import WebsiteScanner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    all_resources = []
    seen_urls = set()

    try:
        for i, url in enumerate(page_urls):
            try:
                eel.scan_progress({
                    "stage": "scanning_pages",
                    "current_page": i + 1,
                    "total_pages": len(page_urls),
                    "current_url": url,
                })()
            except Exception:
                pass

            scanner = WebsiteScanner(url)
            resources = loop.run_until_complete(scanner.scan())

            for r in resources:
                if r["url"] not in seen_urls:
                    seen_urls.add(r["url"])
                    # Tag resource with source page for folder organization
                    r["source_page"] = url
                    all_resources.append(r)

        eel.scan_results(page_urls[0] if page_urls else "", all_resources)()
        log.info(f"Multi-page scan complete: {len(all_resources)} resources from {len(page_urls)} pages")

    except Exception as e:
        log.error(f"Multi-page scan failed: {e}\n{traceback.format_exc()}")
        eel.scan_error(str(e))()
    finally:
        loop.close()


@eel.expose
def download_selected_resources(resources, naming_rule="", organize=True):
    """Download selected resources with smart folder organization.

    Args:
        resources: list of {url, filename, category, source_page} dicts
        naming_rule: user-defined rule like "{domain}/{path_slug}" or "" for auto
        organize: whether to auto-organize into subfolders
    """
    if not resources:
        return

    log.info(f"Batch download: {len(resources)} resources (organize={organize}, rule='{naming_rule}')")

    dest_base = cfg.get("download_dir")

    for r in resources:
        url = r.get("url")
        if not url:
            continue

        dl_id = _make_dl_id(url)
        filename = r.get("filename", "")
        category = r.get("category", "")

        # Determine subfolder
        subfolder = ""
        if organize:
            if naming_rule:
                subfolder = build_subfolder_from_rule(url, naming_rule)
            else:
                subfolder = auto_organize_path(url)

        dest = os.path.join(dest_base, subfolder) if subfolder else dest_base
        os.makedirs(dest, exist_ok=True)

        short_name = filename or url.split("/")[-1].split("?")[0][:60] or url[:60]
        eel.add_download_card(dl_id, short_name, url, r.get("size", 0))()

        # Start download with custom dest
        eel.spawn(_run_organized_download, url, dl_id, filename, dest)


def _run_organized_download(url, dl_id, filename, dest_folder):
    """Download a file to a specific organized folder (throttled by semaphore)."""
    progress_state = {
        "download_id": dl_id,
        "percent": 0, "speed": 0, "speed_formatted": "Queued...",
        "eta_formatted": "--:--", "status": "downloading",
        "connections": 0, "downloaded": 0, "file_size": 0,
    }
    done_event = threading.Event()
    result = {"error": None, "filename": filename}

    def engine_thread():
        # Wait for semaphore slot — limits concurrent batch downloads
        with _batch_semaphore:
            progress_state["speed_formatted"] = "Starting..."
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                loop.run_until_complete(
                    _async_organized_engine(url, dl_id, filename, dest_folder,
                                            progress_state, result)
                )
            except Exception as e:
                result["error"] = str(e)
                log.error(f"Organized download error: {e}\n{traceback.format_exc()}")
            finally:
                done_event.set()
                loop.close()

    t = threading.Thread(target=engine_thread, daemon=True)
    t.start()

    while not done_event.is_set():
        try:
            eel.update_progress(dict(progress_state))()
        except Exception:
            pass
        eel.sleep(0.3)

    if result.get("paused"):
        log.info(f"Download paused: {dl_id}")
    elif result.get("cancelled"):
        log.info(f"Download cancelled: {dl_id}")
    elif result["error"]:
        eel.download_error(dl_id, result["error"])()
    else:
        display_name = result.get("filename", filename)
        file_hash = result.get("hash")
        eel.download_completed(dl_id, display_name, file_hash)()

        # Post-download hooks (non-blocking)
        threading.Thread(target=_run_post_hooks,
                         args=(result["filepath"], url, file_hash), daemon=True).start()


async def _async_organized_engine(url, dl_id, forced_filename, dest_folder,
                                   progress_state, result):
    """SwarmEngine download to a specific organized folder."""
    engine = SwarmEngine(
        url=url,
        dest_folder=dest_folder,
        connections=cfg.get("max_connections_per_download", 32),
        download_id=dl_id,
    )
    if forced_filename:
        engine._forced_filename = forced_filename

    def on_progress(data):
        progress_state.update(data)

    _active_engines[dl_id] = {"engine": engine, "type": "swarm"}
    try:
        await engine.execute(progress_callback=on_progress)
    finally:
        if _active_engines.get(dl_id, {}).get("engine") is engine:  # not a newer run of this card
            _active_engines.pop(dl_id, None)

    if engine.status != "completed":
        result[engine.status] = True  # "paused" or "cancelled"
        return

    result["filename"] = engine.filename
    result["filepath"] = engine.filepath
    result["hash"] = engine.file_hash


# ── Compression ──

@eel.expose
def compress_file(download_id, filename):
    """Compress a downloaded file (image or video). Called from JS with downloadId and filename."""
    dest = cfg.get("download_dir")
    filepath = os.path.join(dest, filename) if filename and not os.path.isabs(filename) else filename

    # Search for the file in common locations
    if not filepath or not os.path.exists(filepath):
        # Try finding it in category subfolders
        for cat in ["Videos", "Images", "Audio", "Documents", ""]:
            candidate = os.path.join(dest, cat, filename) if cat else os.path.join(dest, filename)
            if os.path.exists(candidate):
                filepath = candidate
                break

    if not filepath or not os.path.exists(filepath):
        log.warning(f"Compress: file not found — {filename}")
        return

    quality = cfg.get("compress_quality", "medium")
    log.info(f"Compression requested: {filepath} (quality={quality})")
    eel.spawn(_run_compress, download_id, filepath, quality)


def _run_compress(download_id, filepath, quality):
    """Run compression in background thread."""
    from core.compressor import (
        compress_video, compress_image, get_compression_stats,
        is_ffmpeg_available, is_pillow_available,
        VIDEO_EXTENSIONS, IMAGE_EXTENSIONS,
    )

    try:
        ext = os.path.splitext(filepath)[1].lower()
        original_size = os.path.getsize(filepath)

        if ext in VIDEO_EXTENSIONS:
            if not is_ffmpeg_available():
                eel.show_error("ffmpeg not installed — install from ffmpeg.org for video compression")()
                return
            result = compress_video(filepath, quality=quality)

        elif ext in IMAGE_EXTENSIONS:
            if not is_pillow_available():
                eel.show_error("Pillow not installed — pip install Pillow for image compression")()
                return
            img_quality = {"low": 60, "medium": 80, "high": 92}.get(quality, 80)
            result = compress_image(filepath, quality=img_quality)
        else:
            eel.show_error(f"Cannot compress: unsupported file type {ext}")()
            return

        if result and os.path.exists(result):
            compressed_size = os.path.getsize(result)
            # Replace original with compressed version
            if compressed_size < original_size:
                os.replace(result, filepath)
                eel.compression_complete(download_id, original_size, compressed_size)()
                savings = original_size - compressed_size
                log.info(f"Compressed: {filepath} — saved {savings} bytes ({(savings/original_size)*100:.1f}%)")
            else:
                # Compressed is larger — remove it and keep original
                os.remove(result)
                eel.compression_complete(download_id, original_size, original_size)()
                log.info(f"Compression skipped: {filepath} — compressed version was larger")
        else:
            eel.show_error("Compression failed")()

    except Exception as e:
        log.error(f"Compression error: {e}")
        eel.show_error(f"Compression error: {e}")()


@eel.expose
def get_compression_capabilities():
    """Check what compression tools are available."""
    from core.compressor import is_ffmpeg_available, is_pillow_available
    return {
        "ffmpeg": is_ffmpeg_available(),
        "pillow": is_pillow_available(),
    }


# ── Cookie Extraction ──

@eel.expose
def extract_browser_cookies(browser=""):
    """Extract cookies from a browser and save to cookies.txt."""
    log.info(f"Cookie extraction requested (browser={browser or 'auto'})")
    eel.spawn(_run_cookie_extract, browser)


def _run_cookie_extract(browser):
    """Run cookie extraction in background thread.

    Chrome v127+ uses App-Bound Encryption (v20) which can't be decrypted
    externally. We retry the copy multiple times (the lock is intermittent)
    and fall back to helpful guidance if decryption fails.
    """
    try:
        from core.cookie_extractor import extract_cookies, get_available_browsers
        import time as _time

        if not browser:
            browsers = get_available_browsers()
            accessible = [b for b in browsers if b.get("accessible")]
            if not accessible:
                eel.cookies_extracted(
                    False,
                    "No browser cookie DB found. Make sure Chrome, Edge, or Firefox is installed.",
                    "", 0,
                )()
                return
            browser = accessible[0]["name"]

        # Retry a few times — Chrome's lock on the Cookies file is intermittent
        cookie_path = None
        last_error = ""
        for attempt in range(5):
            try:
                cookie_path = extract_cookies(browser=browser)
                if cookie_path and os.path.exists(cookie_path):
                    break
            except RuntimeError as e:
                last_error = str(e)
                _time.sleep(0.5)
            except Exception as e:
                last_error = str(e)
                break

        if cookie_path and os.path.exists(cookie_path):
            try:
                with open(cookie_path, "r", encoding="utf-8", errors="ignore") as f:
                    count = sum(1 for line in f if line.strip() and not line.startswith("#"))
            except (IOError, OSError) as e:
                log.error(f"Failed to read cookie file: {e}")
                eel.cookies_extracted(False, f"Failed to read cookie file: {e}", "", 0)()
                return

            if count > 0:
                cfg.set("cookie_file", cookie_path)
                cfg.save()
                _cookie_cache["checked"] = False
                eel.cookies_extracted(True, "Cookies extracted successfully", cookie_path, count)()
                log.info(f"Extracted {count} cookies to {cookie_path}")
            else:
                eel.cookies_extracted(
                    False,
                    f"Cookies file created but 0 cookies decrypted. "
                    f"Chrome v127+ uses App-Bound Encryption that blocks external access. "
                    f"Install the 'Get cookies.txt LOCALLY' extension in Chrome, "
                    f"visit the site you need (Instagram, YouTube), and export cookies manually.",
                    "", 0,
                )()
        else:
            eel.cookies_extracted(
                False,
                f"Could not access {browser} cookies (browser has file locked). "
                f"Try closing {browser} first, or use the 'Get cookies.txt LOCALLY' "
                f"Chrome extension to export cookies manually.",
                "", 0,
            )()

    except Exception as e:
        log.error(f"Cookie extraction error: {e}")
        eel.cookies_extracted(False, f"Extraction failed: {e}", "", 0)()


# ── Scheduler ──

@eel.expose
def schedule_download(url, scheduled_time, dest_folder="", naming_rule=""):
    """Schedule a download for later."""
    from core.scheduler import DownloadScheduler

    url = _normalize_url(url)
    if not url:
        return

    scheduler = DownloadScheduler()
    schedule_id = scheduler.schedule_download(
        url=url,
        scheduled_time=scheduled_time,
        dest_folder=dest_folder or cfg.get("download_dir"),
        naming_rule=naming_rule,
    )
    log.info(f"Scheduled download: {url} at {scheduled_time} (id={schedule_id})")
    eel.schedule_added(schedule_id, url, scheduled_time)()


@eel.expose
def get_scheduled_downloads():
    """Get list of scheduled downloads."""
    from core.scheduler import DownloadScheduler
    scheduler = DownloadScheduler()
    items = scheduler.get_scheduled()
    eel.load_scheduled_downloads(items)()


@eel.expose
def cancel_scheduled_download(schedule_id):
    """Cancel a scheduled download."""
    from core.scheduler import DownloadScheduler
    scheduler = DownloadScheduler()
    scheduler.cancel_scheduled(schedule_id)
    log.info(f"Cancelled scheduled download: {schedule_id}")


@eel.expose
def retry_download(url):
    """Retry a failed download."""
    url = _normalize_url(url)
    if url:
        trigger_download(url)


@eel.expose
def open_folder(download_id=None):
    """Open the download folder in the system file explorer."""
    import subprocess
    import sys
    folder = cfg.get("download_dir")
    try:
        if sys.platform == "win32":
            os.startfile(folder)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", folder])
        else:
            subprocess.Popen(["xdg-open", folder])
    except Exception as e:
        log.warning(f"Could not open folder: {e}")


@eel.expose
def open_file(download_id):
    """Open a downloaded file with the system's default application."""
    import sys, subprocess
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        dl = loop.run_until_complete(state.get_download(download_id))
    finally:
        loop.close()

    if not dl or not dl.get("filepath"):
        return

    filepath = dl["filepath"]
    if not os.path.exists(filepath):
        eel.show_error(f"File not found: {os.path.basename(filepath)}")()
        return

    try:
        if sys.platform == "win32":
            os.startfile(filepath)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", filepath])
        else:
            subprocess.Popen(["xdg-open", filepath])
    except Exception as e:
        log.warning(f"Failed to open file: {e}")


# ── HTML Analyzer ──

@eel.expose
def analyze_html(html, source_url=""):
    """Analyze raw HTML for downloadable resources, embedded players, and security info."""
    try:
        from core.html_analyzer import HTMLAnalyzer
        analyzer = HTMLAnalyzer()
        results = analyzer.analyze(html, source_url)
        # Map backend keys to what the frontend expects
        mapped = {
            "resources": results.get("resources", []),
            "players": results.get("embeds", []),
            "security": results.get("safeguards", []),
            "meta": results.get("meta", {}),
            "stats": results.get("stats", {}),
        }
        # Remap embed fields for JS compatibility
        for p in mapped["players"]:
            p["embed_url"] = p.pop("url", p.get("embed_url", ""))
        eel.analysis_results(mapped)()
    except Exception as e:
        log.error(f"HTML analysis failed: {e}\n{traceback.format_exc()}")
        eel.analysis_results({"resources": [], "players": [], "security": [], "meta": {}, "error": str(e)})()


# ── cURL Import ──

@eel.expose
def import_curl(curl_command):
    """Parse a cURL command and start the download."""
    import shlex
    try:
        parts = shlex.split(curl_command.replace('\\', ''))
        url = ""
        headers = {}
        cookies = ""
        output_name = ""

        i = 0
        while i < len(parts):
            p = parts[i]
            if p == 'curl':
                i += 1; continue
            elif p in ('-H', '--header') and i + 1 < len(parts):
                i += 1
                h = parts[i]
                if ':' in h:
                    key, val = h.split(':', 1)
                    headers[key.strip()] = val.strip()
            elif p in ('-b', '--cookie') and i + 1 < len(parts):
                i += 1; cookies = parts[i]
            elif p in ('-A', '--user-agent') and i + 1 < len(parts):
                i += 1; headers['User-Agent'] = parts[i]
            elif p in ('-e', '--referer') and i + 1 < len(parts):
                i += 1; headers['Referer'] = parts[i]
            elif p in ('-o', '--output') and i + 1 < len(parts):
                i += 1; output_name = parts[i]
            elif p in ('-L', '--location', '--compressed', '-s', '--silent', '-k', '--insecure'):
                pass  # flags we accept but don't need to handle
            elif not p.startswith('-') and not url:
                url = p
            i += 1

        if cookies and 'Cookie' not in headers:
            headers['Cookie'] = cookies

        if not url:
            eel.show_error("No URL found in cURL command")()
            return

        url = _normalize_url(url)
        dl_id = _make_dl_id(url)
        short_name = output_name or url.split("/")[-1].split("?")[0][:60] or url[:60]

        log.info(f"cURL import: {url} with {len(headers)} custom headers")
        eel.add_download_card(dl_id, short_name, url, 0)()
        eel.spawn(_run_swarm_download, url, dl_id, output_name or None, headers)
        eel.curl_import_success(url, len(headers))()

    except Exception as e:
        log.error(f"cURL parse failed: {e}")
        eel.show_error(f"Failed to parse cURL: {e}")()


# ── Request Inspector ──

@eel.expose
def inspect_url(url):
    """Probe a URL and return detailed info about the server response."""
    url = _normalize_url(url)
    if not url:
        return

    log.info(f"Inspecting URL: {url}")
    eel.spawn(_run_inspect, url)


def _run_inspect(url):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        result = loop.run_until_complete(_async_inspect(url))
        eel.inspection_results(result)()
    except Exception as e:
        eel.inspection_results({"error": str(e)})()
    finally:
        loop.close()


async def _async_inspect(url):
    import aiohttp, ssl
    redirects = []
    result = {
        "url": url,
        "status": 0,
        "status_text": "",
        "headers": {},
        "redirects": [],
        "content_type": "",
        "content_length": 0,
        "content_length_formatted": "",
        "accepts_ranges": False,
        "server": "",
        "ssl_issuer": "",
        "error": None,
    }

    try:
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.head(url, allow_redirects=True, ssl=False) as resp:
                result["status"] = resp.status
                result["status_text"] = resp.reason or ""
                result["headers"] = {k: v for k, v in resp.headers.items()}
                result["content_type"] = resp.headers.get("Content-Type", "")

                cl = resp.headers.get("Content-Length", "0")
                try:
                    cl_int = int(cl)
                    result["content_length"] = cl_int
                    result["content_length_formatted"] = format_size(cl_int) if cl_int > 0 else "Unknown"
                except ValueError:
                    result["content_length_formatted"] = "Unknown"

                result["accepts_ranges"] = resp.headers.get("Accept-Ranges", "").lower() == "bytes"
                result["server"] = resp.headers.get("Server", "Unknown")

                # Collect redirect history
                for r in resp.history:
                    redirects.append({
                        "url": str(r.url),
                        "status": r.status,
                    })
                result["redirects"] = redirects

                # SSL info
                if hasattr(resp, 'connection') and resp.connection:
                    transport = resp.connection.transport
                    if transport and hasattr(transport, 'get_extra_info'):
                        ssl_obj = transport.get_extra_info('ssl_object')
                        if ssl_obj:
                            cert = ssl_obj.getpeercert()
                            if cert and 'issuer' in cert:
                                issuer_parts = [v for pair in cert['issuer'] for k, v in pair]
                                result["ssl_issuer"] = ", ".join(issuer_parts)
    except Exception as e:
        result["error"] = str(e)

    return result


# ── Clipboard Monitor ──

_clipboard_seen = set()
_clipboard_active = False


@eel.expose
def toggle_clipboard_monitor():
    """Toggle clipboard URL monitoring on/off."""
    global _clipboard_active
    _clipboard_active = not _clipboard_active
    log.info(f"Clipboard monitor: {'ON' if _clipboard_active else 'OFF'}")

    if _clipboard_active:
        eel.spawn(_clipboard_loop)


def _clipboard_loop():
    """Poll clipboard for URLs and auto-download them."""
    import pyperclip
    global _clipboard_active

    while _clipboard_active:
        try:
            text = pyperclip.paste()
            if text and text not in _clipboard_seen:
                _clipboard_seen.add(text)
                # Check for URLs in clipboard
                urls = re.findall(r'https?://[^\s<>"\']+', text)
                for url in urls:
                    if url not in _clipboard_seen:
                        _clipboard_seen.add(url)
                        log.info(f"Clipboard detected: {url}")
                        trigger_download(url)
        except Exception:
            pass
        eel.sleep(2.0)


# ── Audio Extraction ──

@eel.expose
def extract_audio(url, format_type="mp3"):
    """Extract audio from a video URL as MP3/M4A."""
    url = _normalize_url(url)
    if not url:
        return
    dl_id = _make_dl_id(url)
    log.info(f"Audio extraction: {url} -> {format_type}")
    eel.add_download_card(dl_id, f"Extracting audio...", url, 0)()
    eel.spawn(_run_audio_extraction, url, dl_id, format_type)


def _run_audio_extraction(url, dl_id, format_type="mp3"):
    """Download and extract audio using yt-dlp."""
    import yt_dlp, io, sys

    try:
        dest_folder = cfg.get("download_dir")
        start_time = time.time()
        final_filename = None

        def progress_hook(d):
            nonlocal final_filename
            try:
                if d["status"] == "downloading":
                    total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                    downloaded = d.get("downloaded_bytes", 0)
                    speed = d.get("speed") or 0
                    percent = (downloaded / total * 100) if total > 0 else 0
                    speed_str = f"{speed / 1048576:.1f} MB/s" if speed > 1048576 else f"{speed / 1024:.0f} KB/s" if speed > 0 else "..."
                    eel.update_progress({
                        "download_id": dl_id, "percent": round(percent, 1),
                        "speed_formatted": speed_str, "eta_formatted": "",
                        "status": "downloading", "connections": 0,
                    })()
                elif d["status"] == "finished":
                    final_filename = d.get("filename")
                    eel.update_progress({
                        "download_id": dl_id, "percent": 95,
                        "speed_formatted": f"Converting to {format_type.upper()}...",
                        "eta_formatted": "", "status": "downloading", "connections": 0,
                    })()
            except Exception:
                pass

        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": os.path.join(dest_folder, "%(title)s.%(ext)s"),
            "quiet": True, "no_warnings": True,
            "progress_hooks": [progress_hook],
            "noplaylist": True,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": format_type,
                "preferredquality": "192",
            }],
            **_get_ydl_cookie_opts(),
        }
        bw_limit = cfg.get("bandwidth_limit", 0)
        if bw_limit > 0:
            ydl_opts["ratelimit"] = bw_limit

        old_stderr = sys.stderr
        sys.stderr = io.StringIO()
        try:
            info, prepared = _ytdlp_extract_download(ydl_opts, url)
            if info and prepared:
                final_filename = os.path.splitext(prepared)[0] + f".{format_type}"
        finally:
            sys.stderr = old_stderr

        display = os.path.basename(final_filename) if final_filename else f"audio.{format_type}"
        eel.download_completed(dl_id, display)()
        elapsed = time.time() - start_time
        log.info(f"Audio extraction complete: {display} ({elapsed:.1f}s)")

    except Exception as e:
        log.error(f"Audio extraction failed: {e}")
        eel.download_error(dl_id, str(e))()


@eel.expose
def download_transcript(url, lang="en", output_format="srt"):
    """Download transcript/subtitles only, optionally converting to TXT or JSON."""
    url = _normalize_url(url)
    if not url:
        return
    dl_id = _make_dl_id(url)
    log.info(f"Transcript download: {url} -> {output_format} (lang={lang})")
    eel.add_download_card(dl_id, "Downloading transcript...", url, 0)()
    eel.spawn(_run_transcript_download, url, dl_id, lang, output_format)


def _run_transcript_download(url, dl_id, lang="en", output_format="srt"):
    """Download subtitles via yt-dlp, then convert SRT to TXT or JSON if requested."""
    import yt_dlp, io, sys, json as json_mod, re as re_mod, glob as glob_mod

    try:
        dest_folder = cfg.get("download_dir")

        ydl_opts = {
            "skip_download": True,
            "writesubtitles": True,
            "writeautomaticsub": True,
            "subtitleslangs": [lang],
            "subtitlesformat": "srt/vtt/best",
            "outtmpl": os.path.join(dest_folder, "%(title)s.%(ext)s"),
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            **_get_ydl_cookie_opts(),
        }

        old_stderr = sys.stderr
        sys.stderr = io.StringIO()
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
        finally:
            sys.stderr = old_stderr

        if not info:
            raise RuntimeError("Could not extract video info")

        # Find the downloaded subtitle file
        base = os.path.splitext(ydl.prepare_filename(info))[0]
        srt_path = None
        for pattern in [f"{base}.{lang}*.srt", f"{base}.{lang}*.vtt", f"{base}*.srt", f"{base}*.vtt"]:
            matches = glob_mod.glob(pattern)
            if matches:
                srt_path = matches[0]
                break

        if not srt_path or not os.path.exists(srt_path):
            raise RuntimeError(f"No subtitle file found for language '{lang}'. This video may not have subtitles available.")

        with open(srt_path, "r", encoding="utf-8") as f:
            srt_content = f.read()

        final_path = srt_path

        if output_format == "txt":
            # Convert SRT to plain text (strip timestamps and sequence numbers)
            lines = []
            for line in srt_content.splitlines():
                line = line.strip()
                # Skip empty lines, sequence numbers, and timestamp lines
                if not line:
                    continue
                if re_mod.match(r"^\d+$", line):
                    continue
                if re_mod.match(r"\d{2}:\d{2}:\d{2}", line):
                    continue
                # Strip HTML-style tags often found in subtitles
                line = re_mod.sub(r"<[^>]+>", "", line)
                if line and (not lines or lines[-1] != line):
                    lines.append(line)
            txt_path = os.path.splitext(srt_path)[0] + ".txt"
            with open(txt_path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines))
            os.remove(srt_path)
            final_path = txt_path

        elif output_format == "json":
            # Convert SRT to JSON with timestamps
            entries = []
            blocks = re_mod.split(r"\n\n+", srt_content.strip())
            for block in blocks:
                block_lines = block.strip().splitlines()
                if len(block_lines) < 3:
                    continue
                # Line 0: sequence number, Line 1: timestamps, Line 2+: text
                ts_match = re_mod.match(
                    r"(\d{2}:\d{2}:\d{2}[.,]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[.,]\d{3})",
                    block_lines[1]
                )
                if not ts_match:
                    continue
                text = " ".join(block_lines[2:])
                text = re_mod.sub(r"<[^>]+>", "", text).strip()
                if text:
                    entries.append({
                        "start": ts_match.group(1).replace(",", "."),
                        "end": ts_match.group(2).replace(",", "."),
                        "text": text,
                    })
            json_path = os.path.splitext(srt_path)[0] + ".json"
            with open(json_path, "w", encoding="utf-8") as f:
                json_mod.dump(entries, f, indent=2, ensure_ascii=False)
            os.remove(srt_path)
            final_path = json_path

        display = os.path.basename(final_path)
        eel.download_completed(dl_id, display)()
        log.info(f"Transcript download complete: {display}")

    except Exception as e:
        log.error(f"Transcript download failed: {e}")
        eel.download_error(dl_id, str(e))()


# ── File Conversion ──

@eel.expose
def convert_file(download_id, target_format):
    """Convert a completed download to a different format using ffmpeg."""
    import subprocess as sp

    try:
        # Look up file path from state DB
        loop = asyncio.new_event_loop()
        try:
            state = StateManager()
            loop.run_until_complete(state.init_db())
            dl = loop.run_until_complete(state.get_download(download_id))
        finally:
            loop.close()

        if not dl or not dl.get("filepath"):
            eel.show_error("File not found in download history")()
            return

        src_path = dl["filepath"]
        if not os.path.exists(src_path):
            eel.show_error(f"File not found: {os.path.basename(src_path)}")()
            return

        dest_path = os.path.splitext(src_path)[0] + f".{target_format}"
        conv_dl_id = _make_dl_id(src_path + target_format)
        display_name = os.path.basename(dest_path)

        log.info(f"Converting {os.path.basename(src_path)} -> {target_format}")
        eel.add_download_card(conv_dl_id, f"Converting to {target_format.upper()}...", src_path, 0)()

        eel.spawn(_run_file_conversion, src_path, dest_path, conv_dl_id, display_name)

    except Exception as e:
        log.error(f"Convert file error: {e}")


def _run_file_conversion(src_path, dest_path, dl_id, display_name):
    """Run ffmpeg conversion in a background thread."""
    import subprocess as sp

    try:
        eel.update_progress({
            "download_id": dl_id, "percent": 50,
            "speed_formatted": "Converting...",
            "eta_formatted": "", "status": "downloading", "connections": 0,
        })()

        # Build ffmpeg command
        from core.compressor import _get_ffmpeg_exe
        cmd = [_get_ffmpeg_exe("ffmpeg"), "-i", src_path, "-y"]

        ext = os.path.splitext(dest_path)[1].lower()
        if ext in (".mp3", ".m4a", ".wav", ".aac", ".ogg", ".opus"):
            # Audio conversion
            if ext == ".mp3":
                cmd += ["-vn", "-acodec", "libmp3lame", "-ab", "192k"]
            elif ext == ".m4a":
                cmd += ["-vn", "-acodec", "aac", "-ab", "192k"]
            elif ext == ".wav":
                cmd += ["-vn", "-acodec", "pcm_s16le"]
            else:
                cmd += ["-vn"]
        else:
            # Video conversion — copy streams where possible
            if ext == ".mp4":
                cmd += ["-c:v", "copy", "-c:a", "aac"]
            elif ext == ".mkv":
                cmd += ["-c:v", "copy", "-c:a", "copy"]
            elif ext == ".webm":
                cmd += ["-c:v", "libvpx-vp9", "-c:a", "libopus", "-crf", "30", "-b:v", "0"]

        cmd.append(dest_path)

        result = sp.run(cmd, capture_output=True, timeout=600)

        if result.returncode != 0:
            error_msg = result.stderr.decode("utf-8", errors="replace")[-200:]
            raise RuntimeError(f"ffmpeg failed: {error_msg}")

        eel.download_completed(dl_id, display_name)()
        log.info(f"Conversion complete: {display_name}")

    except Exception as e:
        log.error(f"File conversion failed: {e}")
        eel.download_error(dl_id, str(e))()


# ── About Dialog ──

@eel.expose
def get_about_info():
    """Return version and system info for the About dialog."""
    import platform, sys
    info = {
        "version": "3.0.0",
        "python": sys.version.split()[0],
        "platform": f"{platform.system()} {platform.release()}",
        "arch": platform.machine(),
    }
    # yt-dlp version
    try:
        import yt_dlp
        info["ytdlp"] = yt_dlp.version.__version__
    except Exception:
        info["ytdlp"] = "Not installed"
    # ffmpeg
    try:
        import subprocess
        from core.compressor import _get_ffmpeg_exe
        r = subprocess.run([_get_ffmpeg_exe("ffmpeg"), "-version"], capture_output=True, text=True, timeout=5)
        info["ffmpeg"] = r.stdout.split('\n')[0].split(' ')[2] if r.returncode == 0 else "Not found"
    except Exception:
        info["ffmpeg"] = "Not found"
    # aria2c
    try:
        import subprocess
        r = subprocess.run(["aria2c", "--version"], capture_output=True, text=True, timeout=5)
        info["aria2c"] = r.stdout.split('\n')[0].split(' ')[-1] if r.returncode == 0 else "Not found"
    except Exception:
        import shutil, glob, os
        # Check winget install location
        winget_pattern = os.path.expanduser("~/AppData/Local/Microsoft/WinGet/Packages/aria2*/*/aria2c.exe")
        matches = glob.glob(winget_pattern)
        info["aria2c"] = "Installed (WinGet)" if matches else "Not found"

    eel.show_about(info)()


# ── Duplicate Detection ──

@eel.expose
def check_duplicate(url, filename=""):
    """Check if a URL or filename has been downloaded before."""
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        history = loop.run_until_complete(state.get_history(200))
    finally:
        loop.close()

    for h in history:
        if h.get("url") == url or (filename and h.get("filename") == filename):
            eel.duplicate_detected(url, h.get("filename", ""), h.get("completed_at", 0))()
            return True
    return False


# ── Resume Incomplete Downloads on Startup ──

@eel.expose
def get_incomplete_downloads():
    """Get downloads that were interrupted (app was closed mid-download)."""
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        downloads = loop.run_until_complete(state.get_all_downloads())
    finally:
        loop.close()

    incomplete = []
    for dl in downloads:
        if dl.get("status") in ("downloading", "paused"):
            incomplete.append({
                "download_id": dl["id"],
                "url": dl["url"],
                "filename": dl["filename"],
                "file_size": dl.get("file_size", 0),
                "downloaded_bytes": dl.get("downloaded_bytes", 0),
                "status": dl["status"],
            })

    if incomplete:
        eel.show_incomplete_downloads(incomplete)()


# ── Speed Test ──

@eel.expose
def run_speed_test():
    """Run a quick bandwidth test by downloading a test file."""
    log.info("Starting speed test...")
    eel.spawn(_run_speed_test)


def _run_speed_test():
    """Download a test file and measure speed."""
    import aiohttp

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    test_urls = [
        "https://speed.hetzner.de/10MB.bin",
        "https://proof.ovh.net/files/10Mb.dat",
        "http://speedtest.tele2.net/10MB.zip",
    ]

    try:
        result = loop.run_until_complete(_async_speed_test(test_urls))
        eel.speed_test_result(result)()
    except Exception as e:
        eel.speed_test_result({"error": str(e), "speed": 0, "speed_formatted": "Failed"})()
    finally:
        loop.close()


async def _async_speed_test(test_urls):
    import aiohttp

    for url in test_urls:
        try:
            start = time.time()
            total_bytes = 0
            timeout = aiohttp.ClientTimeout(total=15)

            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url) as resp:
                    if resp.status != 200:
                        continue
                    async for chunk in resp.content.iter_chunked(65536):
                        total_bytes += len(chunk)
                        elapsed = time.time() - start
                        if elapsed > 5:  # Test for 5 seconds max
                            break

            elapsed = time.time() - start
            if elapsed > 0 and total_bytes > 0:
                speed = total_bytes / elapsed
                if speed > 1048576:
                    speed_str = f"{speed / 1048576:.1f} MB/s"
                else:
                    speed_str = f"{speed / 1024:.0f} KB/s"

                return {
                    "speed": speed,
                    "speed_formatted": speed_str,
                    "bytes_downloaded": total_bytes,
                    "duration": round(elapsed, 1),
                    "server": url.split("/")[2],
                    "error": None,
                }
        except Exception:
            continue

    return {"error": "All test servers failed", "speed": 0, "speed_formatted": "Failed"}


@eel.expose
def get_download_stats():
    """Get lifetime download statistics."""
    loop = asyncio.new_event_loop()
    try:
        state = StateManager()
        loop.run_until_complete(state.init_db())
        history = loop.run_until_complete(state.get_history(10000))
    finally:
        loop.close()

    if not history:
        eel.show_download_stats({
            "total_downloads": 0,
            "total_bytes": 0,
            "total_bytes_formatted": "0 B",
            "avg_speed": 0,
            "avg_speed_formatted": "0 B/s",
            "peak_speed": 0,
            "peak_speed_formatted": "0 B/s",
            "total_duration": 0,
            "top_domains": [],
            "by_date": [],
        })()
        return

    total_bytes = sum(h.get("file_size", 0) or 0 for h in history)
    total_duration = sum(h.get("duration", 0) or 0 for h in history)
    speeds = [h.get("avg_speed", 0) or 0 for h in history if h.get("avg_speed")]
    avg_speed = sum(speeds) / len(speeds) if speeds else 0
    peak_speed = max(speeds) if speeds else 0

    # Top domains
    from urllib.parse import urlparse
    from collections import Counter
    domains = Counter()
    for h in history:
        try:
            domain = urlparse(h.get("url", "")).netloc.replace("www.", "")
            if domain:
                domains[domain] += 1
        except Exception:
            pass
    top_domains = [{"domain": d, "count": c} for d, c in domains.most_common(5)]

    # Downloads by date (last 30 days)
    from collections import defaultdict
    import time as _time
    by_date = defaultdict(int)
    now = _time.time()
    for h in history:
        completed = h.get("completed_at", 0) or 0
        if completed > now - 30 * 86400:  # Last 30 days
            date_str = _time.strftime("%m/%d", _time.localtime(completed))
            by_date[date_str] += 1
    by_date_list = [{"date": d, "count": c} for d, c in sorted(by_date.items())]

    stats = {
        "total_downloads": len(history),
        "total_bytes": total_bytes,
        "total_bytes_formatted": format_size(total_bytes),
        "avg_speed": avg_speed,
        "avg_speed_formatted": format_size(int(avg_speed)) + "/s" if avg_speed > 0 else "0 B/s",
        "peak_speed": peak_speed,
        "peak_speed_formatted": format_size(int(peak_speed)) + "/s" if peak_speed > 0 else "0 B/s",
        "total_duration": round(total_duration),
        "top_domains": top_domains,
        "by_date": by_date_list,
    }

    eel.show_download_stats(stats)()


# ── Entry Point ──

def start_gui():
    log.info("=" * 50)
    log.info("  Frostflow — Universal Download Engine v3.0")
    log.info("=" * 50)
    try:
        eel.start("index.html", size=(1200, 800), mode="chrome", port=0)
    except EnvironmentError:
        try:
            eel.start("index.html", size=(1200, 800), mode="edge", port=0)
        except EnvironmentError:
            eel.start("index.html", size=(1200, 800), mode="default", port=0)


if __name__ == "__main__":
    start_gui()
