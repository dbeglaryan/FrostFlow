import eel
import asyncio
import collections
import os
import re
import logging
import traceback
import time
import threading
from core import media, window_guard
from core.config import Config
from core.curl_import import parse_curl
from core.extractors import is_video_site
from core.jobs import JobService
from core.media import base_opts, safe_filename
from core.media_files import clean_stale_workdirs
from core.runners import CONVERT_ARGS
from core.scheduler import DownloadScheduler
from core.utils import (format_size, auto_organize_path, build_subfolder_from_rule,
                        host_port, redact_log_record, strip_login)

# ── Logging ──
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
    datefmt="%H:%M:%S",
)
for _handler in logging.getLogger().handlers:
    _handler.addFilter(redact_log_record)
log = logging.getLogger("frostflow.main")

# ── Globals ──
eel.init("web")
window_guard.install()
cfg = Config().load()

media.ALLOW_BROWSER_COOKIES = True  # the window may, if the user turned it on in Settings

_service = None  # JobService, made on first use


def service():
    """The one job service of this process."""
    global _service
    if _service is None:
        _service = JobService(on_change=_job_changed, on_completed=_job_hooks)
    return _service


# ── Page bridge ──

class _PageBridge:
    """Call page functions from any thread.

    Eel may only be used on the thread that runs its event loop. Calls made here
    are queued, and _pump_page() sends them from that loop in the same order.
    Written like a direct call, ui.show_error("text")(), but it never waits.
    """

    def __init__(self):
        self._calls = collections.deque()

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def call(*args):
            self._calls.append((name, args))
            return lambda *callbacks: None
        return call


ui = _PageBridge()


def _in_thread(fn, *args):
    """Run blocking work that is not a job (lookups, scans) off the event loop."""
    threading.Thread(target=fn, args=args, daemon=True).start()


def _send_to_page(name, args):
    if not eel._websockets:
        return  # no page is open. The next one asks for everything it shows
    try:
        # Passing callbacks keeps Eel from waiting up to 10 s for the page to answer
        getattr(eel, name)(*args)(lambda *_: None, lambda *_: None)
    except Exception as e:
        log.debug(f"Page call {name} failed: {e}")


def _pump_page():
    """Greenlet: drain the bridge, and send the newest progress of running jobs."""
    sent, next_progress, next_adopt = {}, 0, time.monotonic() + 5
    while True:
        while ui._calls:
            _send_to_page(*ui._calls.popleft())
        if time.monotonic() >= next_progress:
            next_progress = time.monotonic() + 0.3
            for job in service().jobs():
                progress = job.progress
                if job.status != "running" or not progress or sent.get(job.id) is progress:
                    continue
                sent[job.id] = progress
                card = (progress.get("filename") or job.title, progress.get("file_size", 0))
                if sent.get((job.id, "card")) != card:
                    sent[job.id, "card"] = card
                    _send_to_page("add_download_card", _card(job, *card))
                _send_to_page("update_progress", (progress,))
        if time.monotonic() >= next_adopt:
            next_adopt = time.monotonic() + 5
            try:
                service().adopt()
                if not _scheduler().is_running and _scheduler().start(_run_scheduled):
                    get_scheduled_downloads()  # an earlier window has closed, take over
            except Exception as e:  # an error here would stop every update of the page
                log.warning(f"Could not look for jobs of closed windows: {e}")
        eel.sleep(0.05)


def _card(job, title=None, size=0):
    return job.id, title or job.title, job.shown_url, size, job.can_pause


def _job_changed(job):
    """Turn a job status into the page call that shows it. Any thread."""
    if job.status == "queued":
        ui.add_download_card(*_card(job))()
        ui.download_queued(job.id)()
    elif job.status == "running":
        ui.download_running(job.id)()
        ui.update_progress({
            "download_id": job.id, "percent": 0, "speed_formatted": "Starting...",
            "eta_formatted": "--:--", "status": "downloading", "connections": 0})()
    elif job.status == "completed":
        done = job.result
        ui.download_completed(job.id, done.get("filename", job.title), done.get("hash"), done.get("size", 0))()
        if done.get("warning"):
            ui.show_error(done["warning"])()
    elif job.status == "failed":
        ui.download_error(job.id, job.error or "Unknown error", job.error_kind)()
    elif job.status == "cancelled":
        ui.download_cancelled(job.id)()
    else:  # paused, interrupted
        ui.add_download_card(*_card(job))()
        if job.progress:
            ui.update_progress({**job.progress, "status": job.status})()
        ui.download_paused(job.id)()
        if job.error:
            ui.show_error(job.error)()


def _job_hooks(job):
    """The user's commands and webhook, once for each finished file."""
    if job.kind == "convert":
        return
    seconds = job.result["duration"]
    for path in job.result.get("files", []):
        size = os.path.getsize(path) if os.path.exists(path) else 0
        _run_post_hooks(path, job.shown_url, job.result.get("hash"), size, size / max(seconds, 0.001), seconds)


# ── Helpers ──

def _find_download(download_id):
    """Path of a finished download, or None if the file is not there."""
    row = service().state.get_download_sync(download_id)
    if row and row["status"] == "completed" and os.path.isfile(row["filepath"]):
        return row["filepath"]
    return None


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

    url = strip_login(url or "")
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
    ui.hash_verification_result(download_id, match, expected, actual)()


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


_subtitle_prefs = {"enabled": False, "lang": "en", "auto": True}


@eel.expose
def set_subtitle_prefs(enabled, lang="en", auto_generated=True):
    """Set subtitle preferences for next video download."""
    global _subtitle_prefs
    _subtitle_prefs = {"enabled": enabled, "lang": lang, "auto": auto_generated}
    log.info(f"Subtitle prefs: enabled={enabled}, lang={lang}, auto={auto_generated}")


def _start_direct(url, headers=None, filename=None, dest=None, categorise=True, proxy=None):
    return service().submit("direct", url, {
        "dest": dest or cfg.get("download_dir"),
        "filename": filename or None,
        "headers": headers or {},
        "proxy": proxy,
        "connections": cfg.get("max_connections_per_download", 32),
        "categorise": categorise and bool(cfg.get("auto_categorize")),
    }, title=filename or "")


def _start_video(url, format_id, muted=False, title="", dest=None):
    return service().submit("video", url, {
        "dest": dest or cfg.get("download_dir"),
        "format": format_id,
        "muted": muted,
        "subs": dict(_subtitle_prefs),  # as chosen now, not when the job gets its turn
        "categorise": bool(cfg.get("auto_categorize")),
    }, title=title)


def _start_audio(url, codec, title=""):
    return service().submit("audio", url, {
        "dest": cfg.get("download_dir"), "format": codec, "categorise": bool(cfg.get("auto_categorize")),
    }, title=title or "Extracting audio...")


def _start_transcript(url, lang, output, title=""):
    return service().submit("transcript", url, {
        "dest": cfg.get("download_dir"), "lang": lang, "output": output,
    }, title=title or "Downloading transcript...")


def _start_unattended(url, dest=None, naming_rule=""):
    """Start without asking anything: scheduled and clipboard downloads.

    There may be nobody to answer a quality picker, so video links use the best
    quality. Safe from any thread.
    """
    if _is_youtube_playlist(url):
        raise ValueError("Playlists need a selection and cannot start on their own")
    if naming_rule:
        dest = os.path.join(dest or cfg.get("download_dir"),
                            build_subfolder_from_rule(url, naming_rule))
    if _is_social_media(url) or is_video_site(url):
        return _start_video(url, "best", dest=dest)
    return _start_direct(url, dest=dest)


@eel.expose
def trigger_download(url, headers=None):
    """User pasted URL(s) and clicked download — routes to the right handler."""
    url = _normalize_url(url)
    if not url:
        return

    custom_headers = headers or {}

    # Several links: one per line, or separated by commas. A link may hold a comma itself.
    urls = re.split(r'[\n\r]+|,\s+|,(?=[a-zA-Z][\w+.-]*://)', url)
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
            _in_thread(_extract_playlist, single_url)
        elif _is_social_media(single_url):
            # Social media — show quick-action picker (video or audio)
            ui.show_social_action_picker(single_url)()
        elif is_video_site(single_url):
            # YouTube / Vimeo / etc — show quality picker
            _in_thread(_lookup_formats, single_url)
        else:
            # Direct file download. With several links, the headers are for the first site only.
            same_site = host_port(single_url) == host_port(urls[0])
            _start_direct(single_url, custom_headers if same_site else {})


@eel.expose
def start_video_download(url, format_id):
    """User selected a quality from the picker, start the download."""
    log.info(f"Video download: {url} format={format_id}")
    if format_id.endswith("_muted"):
        _start_video(url, format_id.replace("_muted", ""), muted=True)
    else:
        _start_video(url, format_id)


@eel.expose
def social_download_video(url):
    """User chose 'Download Video' from the social media action picker."""
    url = _normalize_url(url)
    if url:
        _start_video(url, "best", title="Downloading...")


@eel.expose
def social_extract_audio(url, format_type="mp3"):
    """User chose 'Extract Audio' from the social media action picker."""
    extract_audio(url, format_type)


def _extract_playlist(url):
    """Extract all videos from a YouTube playlist and send to UI for selection.

    Runs on its own thread (_in_thread). A second thread only counts seconds, so
    a long playlist shows that it is still loading.
    """
    ui.playlist_loading("Fetching video list…")()

    result = {"videos": None, "title": "Playlist", "error": None, "expected": 0}
    done = threading.Event()

    def show_elapsed():
        secs = 0
        while not done.wait(1):
            secs += 1
            if secs >= 3:
                ui.playlist_loading(f"Loading large playlist… {secs}s elapsed")()

    _in_thread(show_elapsed)
    import yt_dlp

    try:
        ydl_opts = {
            "extract_flat": "in_playlist",  # Fast flat extraction within playlist
            "noplaylist": False,             # Allow playlist extraction
            "ignoreerrors": True,            # skip unavailable entries, keep the rest
            "socket_timeout": 30,            # don't hang forever on a stuck request
            "retries": 5,
            "extractor_retries": 3,
            **base_opts(),
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            result["error"] = "Failed to load playlist"
            return ui.playlist_error(result["error"])()

        playlist_title = info.get("title", "Playlist")

        # entries can be a generator/LazyList — always materialize to a real
        # list (this is what actually drives the paginated network fetches).
        raw_entries = info.get("entries")
        entries = list(raw_entries) if raw_entries is not None else []

        # If still empty, try nested playlist structure (playlist of playlists)
        if not entries and info.get("_type") == "playlist" and info.get("url"):
            log.info("Retrying playlist extraction with full mode...")
            ydl_opts["extract_flat"] = False
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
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

    if result["error"]:
        ui.playlist_error(f"Playlist load failed: {result['error']}")()
        return

    videos = result["videos"] or []
    if not videos:
        ui.playlist_error("No videos found in this playlist")()
        return

    log.info(f"Playlist loaded: {result['title']} — {len(videos)} videos")
    ui.show_playlist(result["title"], videos)()

    # Detect silent truncation (e.g. an outdated yt-dlp that stops at 100 items).
    # A handful missing is normal (unavailable/deleted videos with ignoreerrors),
    # so only warn when a large fraction is missing.
    expected = result.get("expected") or 0
    if expected and len(videos) < expected * 0.9:
        log.warning(f"Playlist truncated: got {len(videos)} of {expected}")
        ui.show_error(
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

        if quality == "audio":
            # "Audio Only" → produce a real audio file (MP3), the same as the
            # standalone Extract Audio feature. Downloading the raw "bestaudio"
            # stream instead would leave a .webm/.m4a that opens in a video
            # player rather than the audio track the user asked for.
            short_name = safe_filename(title, "mp3") if title else url[:60]
            _start_audio(url, "mp3", title=short_name)
            continue

        # Download with audio
        short_name = safe_filename(title, "mp4") if title else url[:60]
        _start_video(url, format_id, title=short_name)

        # Also download muted version if requested
        if muted:
            _start_video(url, quality, muted=True, title=f"{short_name} (muted)")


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
        title = v.get("title", "video")
        _start_transcript(url, lang, output_format, title=f"{title[:50]} (transcript)")


# ── Format Extraction (runs on its own thread) ──

_lookup_slots = threading.Semaphore(4)


def _lookup_formats(url):
    """A pasted list of 100 links must not start 100 lookups at once."""
    with _lookup_slots:
        _extract_formats(url)


def _extract_formats(url):
    """Extract available formats for YouTube/Vimeo and show simplified quality picker."""
    import yt_dlp

    try:
        ydl_opts = {
            "noplaylist": True,
            **base_opts(),
        }

        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)

        if not info:
            site_name = _get_auth_site_name(url)
            if site_name:
                ui.show_error(
                    f"{site_name} requires login. Set a cookies.txt file in Settings."
                )()
            else:
                ui.show_error("Failed to extract video info")()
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

        ui.show_format_picker(url, title, thumbnail, duration, formats)()

    except Exception as e:
        log.error(f"Format extraction failed: {e}\n{traceback.format_exc()}")
        error_str = str(e).lower()

        site_name = _get_auth_site_name(url)
        if site_name and any(kw in error_str for kw in ["login", "sign in", "cookie", "private", "403", "401", "not available"]):
            ui.show_error(
                f"{site_name} requires login. Set a cookies.txt in Settings."
            )()
            return

        # Fall back to direct download
        _start_video(url, "best")


# ── Job controls ──

@eel.expose
def pause_download(download_id):
    """Pause a waiting or running job. The page is told once it has stopped."""
    if not service().pause(download_id):
        job = service().get(download_id)
        if job and not job.can_pause:
            ui.show_error("Video and audio downloads cannot be paused. Use Cancel to stop.")()
        if job:
            _job_changed(job)  # the card already says "Pausing...", so show how it really is


@eel.expose
def resume_download(download_id, allow_web_page=False):
    """Continue or retry a job by id, with its original link, headers, format and folder."""
    changes = {"allow_web_page": True} if allow_web_page else {}
    ok = service().resume(download_id, **changes)
    log.info(f"Resume requested: {download_id} -> {ok}")
    if service().get(download_id) is None:
        ui.show_error("This download is no longer known. Add the link again.")()


@eel.expose
def cancel_download(download_id):
    """Cancel a job and delete its partial file. The page is told once that is done."""
    log.info(f"Cancel requested: {download_id}")
    service().cancel(download_id)


@eel.expose
def get_jobs():
    """Every job of this session plus unfinished ones from before, oldest first."""
    ui.load_jobs([job.snapshot() for job in service().jobs()])()


# ── Settings / History ──

@eel.expose
def get_settings():
    ui.load_settings({
        "download_dir": cfg.get("download_dir"),
        "max_connections_per_download": cfg.get("max_connections_per_download"),
        "max_concurrent_downloads": cfg.get("max_concurrent_downloads"),
        "bandwidth_limit": cfg.get("bandwidth_limit"),
        "auto_categorize": cfg.get("auto_categorize"),
        "checksum_verify": cfg.get("checksum_verify"),
        "cookie_file": cfg.get("cookie_file") or "",
        "read_browser_cookies": cfg.get("read_browser_cookies"),
        "webhook_url": cfg.get("webhook_url", ""),
        "auto_retry": cfg.get("auto_retry", False),
        "max_retries": cfg.get("max_retries", 5),
        "ffmpeg_path": cfg.get("ffmpeg_path", ""),
        "auto_compress": cfg.get("auto_compress", False),
        "compress_quality": cfg.get("compress_quality", "medium"),
        "subtitle_lang": cfg.get("subtitle_lang", "none"),
    })()


@eel.expose
def save_settings(settings):
    """Save what the window may change. Returns the refused keys, empty when saved."""
    refused = cfg.save_from_window(settings)
    if not refused:
        service().kick()  # a higher limit starts waiting jobs now
    log.info(f"Settings refused: {refused}" if refused else "Settings saved")
    return refused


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
                    ui.set_ffmpeg_path(folder)()
                else:
                    ui.set_ffmpeg_path(folder)()
                    ui.show_error("Warning: ffmpeg executable not found in the selected folder")()
        except Exception as e:
            log.error(f"Folder picker error: {e}")
    threading.Thread(target=_pick, daemon=True).start()


@eel.expose
def get_history():
    try:
        ui.load_history(service().state.get_history_sync(50))()
    except Exception as e:
        log.error(f"History load error: {e}")
        ui.show_error(f"The history could not be read: {e}")()


@eel.expose
def export_history(format_type="csv"):
    """Export download history as CSV or JSON."""
    import csv, json

    history = service().state.get_history_sync(1000)

    if not history:
        ui.show_error("No history to export")()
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
        ui.show_error(f"Export failed: {e}")()
        return

    log.info(f"History exported: {filepath}")
    ui.history_exported(filepath, format_type, len(history))()


# ── Website Resource Scanner ──

@eel.expose
def scan_website(url):
    """Scan a website for downloadable resources."""
    url = _normalize_url(url)
    if not url:
        return
    log.info(f"Website scan requested: {url}")
    _in_thread(_run_scan, url)


def _run_scan(url):
    """Run the website scanner in a background thread."""
    from core.scraper import WebsiteScanner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        scanner = WebsiteScanner(url)

        def on_progress(data):
            try:
                ui.scan_progress(data)()
            except Exception:
                pass

        resources = loop.run_until_complete(scanner.scan(progress_callback=on_progress))

        # Send results to UI
        ui.scan_results(url, resources)()
        log.info(f"Scan complete: {len(resources)} resources found on {url}")

    except Exception as e:
        log.error(f"Website scan failed: {e}\n{traceback.format_exc()}")
        ui.scan_error(str(e))()
    finally:
        loop.close()


@eel.expose
def crawl_website(url, max_depth=3, max_pages=500):
    """Crawl a website to discover all pages."""
    url = _normalize_url(url)
    if not url:
        return
    log.info(f"Site crawl requested: {url} (depth={max_depth}, max={max_pages})")
    _in_thread(_run_crawl, url, int(max_depth), int(max_pages))


def _run_crawl(url, max_depth, max_pages):
    """Run the site crawler in a background thread."""
    from core.scraper import SiteCrawler

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    try:
        crawler = SiteCrawler(url, max_depth=max_depth, max_pages=max_pages)

        def on_progress(data):
            try:
                ui.crawl_progress(data)()
            except Exception:
                pass

        pages = loop.run_until_complete(crawler.crawl(progress_callback=on_progress))

        # Send results to UI
        ui.crawl_results(url, pages)()
        log.info(f"Crawl complete: {len(pages)} pages found on {url}")

    except Exception as e:
        log.error(f"Site crawl failed: {e}\n{traceback.format_exc()}")
        ui.crawl_error(str(e))()
    finally:
        loop.close()


@eel.expose
def scan_selected_pages(page_urls):
    """Scan multiple pages for downloadable resources."""
    if not page_urls:
        return
    log.info(f"Multi-page scan requested: {len(page_urls)} pages")
    _in_thread(_run_multi_scan, page_urls)


def _run_multi_scan(page_urls):
    """Scan multiple pages and aggregate results."""
    from core.scraper import WebsiteScanner

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    all_resources = []
    seen_urls = set()
    failed = []

    try:
        for i, url in enumerate(page_urls):
            try:
                ui.scan_progress({
                    "stage": "scanning_pages",
                    "current_page": i + 1,
                    "total_pages": len(page_urls),
                    "current_url": url,
                })()
            except Exception:
                pass

            try:
                resources = loop.run_until_complete(WebsiteScanner(url).scan())
            except Exception as e:  # one bad page must not lose the others
                log.warning(f"Skipped {url}: {type(e).__name__}: {e}")
                failed.append(url)
                continue

            for r in resources:
                if r["url"] not in seen_urls:
                    seen_urls.add(r["url"])
                    # Tag resource with source page for folder organization
                    r["source_page"] = url
                    all_resources.append(r)

        ui.scan_results(page_urls[0] if page_urls else "", all_resources)()
        if failed:
            ui.show_error(f"{len(failed)} of {len(page_urls)} pages could not be read")()
        log.info(f"Multi-page scan complete: {len(all_resources)} resources from {len(page_urls)} pages")

    except Exception as e:
        log.error(f"Multi-page scan failed: {e}\n{traceback.format_exc()}")
        ui.scan_error(str(e))()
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
        subfolder = ""
        if organize:
            subfolder = build_subfolder_from_rule(url, naming_rule) if naming_rule else auto_organize_path(url)
        _start_direct(url, filename=r.get("filename"), dest=os.path.join(dest_base, subfolder), categorise=False)


# ── Compression ──

@eel.expose
def compress_file(download_id):
    """Make a smaller copy of a finished download beside the original."""
    try:
        filepath = _find_download(download_id)
    except Exception as e:
        log.error(f"Compress: lookup failed for {download_id}: {e}")
        ui.compression_failed(download_id, f"The file could not be looked up: {e}", False)()
        return
    if not filepath:
        log.warning(f"Compress: file not found for {download_id}")
        ui.compression_failed(download_id, "The downloaded file could not be found", False)()
        return

    quality = cfg.get("compress_quality", "medium")
    log.info(f"Compression requested: {filepath} (quality={quality})")
    _in_thread(_run_compress, download_id, filepath, quality)


_compress_slot = threading.Lock()  # one at a time: ffmpeg uses every core


def _run_compress(download_id, filepath, quality):
    """Compress and report to the page. Never touches filepath. Runs on its own thread."""
    from core.compressor import (
        compress_video, compress_image, CompressionSkipped,
        VIDEO_EXTENSIONS, IMAGE_EXTENSIONS,
    )

    try:
        ext = os.path.splitext(filepath)[1].lower()
        if ext in VIDEO_EXTENSIONS:
            with _compress_slot:
                result = compress_video(filepath, quality=quality)
        elif ext in IMAGE_EXTENSIONS:
            img_quality = {"low": 60, "medium": 80, "high": 92}[quality]
            with _compress_slot:
                result = compress_image(filepath, quality=img_quality)
        else:
            raise CompressionSkipped(f"Only images and videos can be compressed, not {ext or 'this file'}")

        log.info(f"Compressed: {filepath} -> {result}")
        ui.compression_complete(download_id, os.path.getsize(filepath),
                                 os.path.getsize(result), os.path.basename(result))()
    except CompressionSkipped as e:
        log.info(f"Compression skipped: {filepath}: {e}")
        ui.compression_failed(download_id, str(e), True)()
    except Exception as e:
        log.error(f"Compression error: {e}")
        ui.compression_failed(download_id, f"Compression failed: {e}", False)()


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
    _in_thread(_run_cookie_extract, browser)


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
                ui.cookies_extracted(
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
                ui.cookies_extracted(False, f"Failed to read cookie file: {e}", "", 0)()
                return

            if count > 0:
                cfg.set("cookie_file", cookie_path)
                cfg.save()
                media.forget_browser()
                ui.cookies_extracted(True, "Cookies extracted successfully", cookie_path, count)()
                log.info(f"Extracted {count} cookies to {cookie_path}")
            else:
                ui.cookies_extracted(
                    False,
                    f"Cookies file created but 0 cookies decrypted. "
                    f"Chrome v127+ uses App-Bound Encryption that blocks external access. "
                    f"Install the 'Get cookies.txt LOCALLY' extension in Chrome, "
                    f"visit the site you need (Instagram, YouTube), and export cookies manually.",
                    "", 0,
                )()
        else:
            ui.cookies_extracted(
                False,
                f"Could not access {browser} cookies (browser has file locked). "
                f"Try closing {browser} first, or use the 'Get cookies.txt LOCALLY' "
                f"Chrome extension to export cookies manually.",
                "", 0,
            )()

    except Exception as e:
        log.error(f"Cookie extraction error: {e}")
        ui.cookies_extracted(False, f"Extraction failed: {e}", "", 0)()


# ── Scheduler ──

def _scheduler():
    return DownloadScheduler()


def _run_scheduled(url, dest_folder, naming_rule):
    """Called by the scheduler thread when an entry is due."""
    _start_unattended(url, dest_folder or None, naming_rule)
    ui.load_scheduled_downloads(_scheduler().get_open())()


@eel.expose
def schedule_download(url, scheduled_time, dest_folder="", naming_rule=""):
    """Schedule a download for later. Returns an error text, or None."""
    url = _normalize_url(url)
    if not url:
        return "Enter a URL to schedule"
    if not _scheduler().is_running:
        return "Another FrostFlow window runs the schedule. Add it there."
    if _is_youtube_playlist(url):
        return "Playlists cannot be scheduled. Schedule single videos instead."
    schedule_id = _scheduler().schedule_download(
        url=url,
        scheduled_time=scheduled_time,
        dest_folder=dest_folder or None,
        naming_rule=naming_rule,
    )
    log.info(f"Scheduled download: {url} at {scheduled_time} (id={schedule_id})")
    get_scheduled_downloads()


@eel.expose
def get_scheduled_downloads():
    """Send waiting and missed entries to the page."""
    ui.load_scheduled_downloads(_scheduler().get_open())()


@eel.expose
def cancel_scheduled_download(schedule_id):
    """Cancel a scheduled download."""
    if _scheduler().is_running:
        _scheduler().cancel_scheduled(schedule_id)
    log.info(f"Cancelled scheduled download: {schedule_id}")
    get_scheduled_downloads()


@eel.expose
def run_scheduled_now(schedule_id):
    """Start a waiting or missed entry at once."""
    _scheduler().run_now(schedule_id)
    get_scheduled_downloads()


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
    dl = service().state.get_download_sync(download_id)

    if not dl or not dl.get("filepath"):
        ui.show_error("The location of this file is not known")()
        return

    filepath = dl["filepath"]
    if not os.path.exists(filepath):
        ui.show_error(f"File not found: {os.path.basename(filepath)}")()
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
    _in_thread(_run_analyze, html, source_url)


def _run_analyze(html, source_url):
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
        ui.analysis_results(mapped)()
    except Exception as e:
        log.error(f"HTML analysis failed: {e}\n{traceback.format_exc()}")
        ui.analysis_results({"resources": [], "players": [], "security": [], "meta": {}, "error": str(e)})()


# ── cURL Import ──

@eel.expose
def import_curl(curl_command):
    """Parse a cURL command and start the download."""
    try:
        request = parse_curl(curl_command)
    except ValueError as e:
        ui.show_error(str(e))()
        return
    if is_video_site(request.url):
        ui.show_error("A cURL command works for files only. Paste a video link by itself.")()
        return
    log.info(f"cURL import: {request.url} with {len(request.headers)} custom headers")
    filename = os.path.basename((request.output or "").replace("\\", "/"))
    _start_direct(request.url, request.headers, filename, proxy=request.proxy)
    ui.curl_import_success(strip_login(request.url), len(request.headers))()
    if request.ignored:
        ui.show_error("These cURL options are not supported and were ignored: " + " ".join(request.ignored))()


# ── Request Inspector ──

@eel.expose
def inspect_url(url):
    """Probe a URL and return detailed info about the server response."""
    url = _normalize_url(url)
    if not url:
        return

    log.info(f"Inspecting URL: {url}")
    _in_thread(_run_inspect, url)


def _run_inspect(url):
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        result = loop.run_until_complete(_async_inspect(url))
        ui.inspection_results(result)()
    except Exception as e:
        ui.inspection_results({"error": str(e)})()
    finally:
        loop.close()


async def _async_inspect(url):
    import aiohttp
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


# ── Audio And Transcripts ──

@eel.expose
def extract_audio(url, format_type="mp3"):
    """Extract audio from a video URL as MP3/M4A."""
    url = _normalize_url(url)
    if url:
        _start_audio(url, format_type)


@eel.expose
def download_transcript(url, lang="en", output_format="srt"):
    """Download transcript/subtitles only, optionally converting to TXT or JSON."""
    url = _normalize_url(url)
    if url:
        _start_transcript(url, lang, output_format)


# ── File Conversion ──

@eel.expose
def convert_file(download_id, target_format):
    """Convert a finished download to another format. The source is kept."""
    if target_format not in CONVERT_ARGS:
        ui.show_error(f"Cannot convert to {target_format}")()
        return
    try:
        src_path = _find_download(download_id)
    except Exception as e:
        log.error(f"Convert: lookup failed for {download_id}: {e}")
        ui.show_error(f"The file could not be looked up: {e}")()
        return
    if not src_path:
        ui.show_error("The downloaded file could not be found")()
        return
    if src_path.lower().endswith(f".{target_format}"):
        ui.show_error(f"This file is already {target_format.upper()}")()
        return
    log.info(f"Converting {os.path.basename(src_path)} -> {target_format}")
    service().submit("convert", src_path, {"target": target_format},
                     title=f"{os.path.splitext(os.path.basename(src_path))[0]}.{target_format}")


# ── About Dialog ──

@eel.expose
def get_about_info():
    """Send version and system info to the About dialog."""
    _in_thread(_run_about)


def _run_about():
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
        import glob
        # Check winget install location
        winget_pattern = os.path.expanduser("~/AppData/Local/Microsoft/WinGet/Packages/aria2*/*/aria2c.exe")
        matches = glob.glob(winget_pattern)
        info["aria2c"] = "Installed (WinGet)" if matches else "Not found"

    ui.show_about(info)()


# ── Duplicate Detection ──

@eel.expose
def check_duplicate(url, filename=""):
    """Check if a URL or filename has been downloaded before."""
    history = service().state.get_history_sync(200)

    for h in history:
        if h.get("url") == strip_login(url) or (filename and h.get("filename") == filename):
            ui.duplicate_detected(url, h.get("filename", ""), h.get("completed_at", 0))()
            return True
    return False


# ── Speed Test ──

@eel.expose
def run_speed_test():
    """Run a quick bandwidth test by downloading a test file."""
    log.info("Starting speed test...")
    _in_thread(_run_speed_test)


def _run_speed_test():
    """Download a test file and measure speed."""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    test_urls = [
        "https://speed.hetzner.de/10MB.bin",
        "https://proof.ovh.net/files/10Mb.dat",
        "http://speedtest.tele2.net/10MB.zip",
    ]

    try:
        result = loop.run_until_complete(_async_speed_test(test_urls))
        ui.speed_test_result(result)()
    except Exception as e:
        ui.speed_test_result({"error": str(e), "speed": 0, "speed_formatted": "Failed"})()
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
    history = service().state.get_history_sync(10000)

    if not history:
        ui.show_download_stats({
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
    from collections import Counter
    domains = Counter()
    for h in history:
        try:
            domain = host_port(h.get("url", "")).replace("www.", "")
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

    ui.show_download_stats(stats)()


# ── Entry Point ──

# A reload closes the page's socket for as long as the page needs to load again.
# Eel's default of 1 second turned a slow reload into an app exit.
_SHUTDOWN_DELAY = 10


def _start_background():
    service()
    eel.spawn(_pump_page)
    _scheduler().start(_run_scheduled)


def _stop_background():
    """Runs once the last window is gone: save everything, then let Python exit."""
    _scheduler().stop()
    service().shutdown(timeout=15)


def start_gui():
    log.info("=" * 50)
    log.info("  Frostflow — Universal Download Engine v3.0")
    log.info("=" * 50)
    clean_stale_workdirs(cfg.get("download_dir"))
    _start_background()
    options = {"size": (1200, 800), "host": "127.0.0.1", "port": 0,
               "shutdown_delay": _SHUTDOWN_DELAY}
    try:
        for mode in ("chrome", "edge"):
            try:
                return eel.start("index.html", mode=mode, **options)
            except EnvironmentError:
                continue
        eel.start("index.html", mode="default", **options)
    finally:
        # Eel ends the app with SystemExit from its event loop, so this always runs
        _stop_background()


if __name__ == "__main__":
    start_gui()
