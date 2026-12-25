"""yt-dlp options and recovery, shared by the window, the command line and the REST server."""

import logging
import os
import re
import threading

from .config import Config

log = logging.getLogger("frostflow.media")

# Only the window sets this to True, and it then still needs the user's own setting. It is
# never stored with a job, so the command line and the server cannot inherit it by
# continuing a job that the window started.
ALLOW_BROWSER_COOKIES = False


class YdlLog:
    """Send yt-dlp messages to our log instead of the terminal.

    Never swap sys.stderr around a call for this: jobs overlap, and two swaps that
    cross lose all later error output.
    """

    def debug(self, msg):
        pass

    info = debug

    def warning(self, msg):
        log.debug(msg)

    error = warning


def safe_filename(title, ext):
    safe = re.sub(r'[<>:"/\\|?*]', "_", title or "video")
    if len(safe) > 180:
        safe = safe[:180]
    return f"{safe}.{ext or 'mp4'}"


_cookie_cache = {"browser": None, "checked": False}
_cookie_lock = threading.Lock()


def forget_browser():
    """Look for a usable browser again on the next download."""
    _cookie_cache["checked"] = False


def _detect_browser_for_cookies():
    """Find a browser whose cookies are accessible (not locked), or None.

    Chrome cookies are locked while Chrome runs, which it does when it shows our window.
    """
    with _cookie_lock:  # jobs run in parallel, look once
        if not _cookie_cache["checked"]:
            _cookie_cache["browser"] = _probe_browsers()
            _cookie_cache["checked"] = True
        return _cookie_cache["browser"]


def _probe_browsers():
    import yt_dlp

    # Edge first (most likely available + not locked by eel), then others.
    # Chrome LAST because eel locks it.
    browsers = ["edge", "brave", "firefox", "vivaldi", "opera", "chromium", "chrome"]
    for browser in browsers:
        try:
            opts = {"quiet": True, "no_warnings": True, "logger": YdlLog(), "cookiesfrombrowser": (browser,)}
            with yt_dlp.YoutubeDL(opts) as ydl:
                _ = ydl.cookiejar
            log.info(f"Cookie access OK: {browser}")
            return browser
        except Exception:
            continue
    log.info("No browser cookies accessible, going on without cookies")
    return None


def base_opts():
    """Options for every yt-dlp call: quiet, cookies, proxy and ffmpeg."""
    cfg = Config()
    opts = {"quiet": True, "no_warnings": True, "noprogress": True, "logger": YdlLog()}
    # A cookies.txt the user picked always wins over a browser.
    cookie_file = cfg.get("cookie_file")
    if cookie_file and os.path.exists(cookie_file):
        opts["cookiefile"] = cookie_file
    else:
        if cookie_file:
            log.warning(f"Cookie file not found: {cookie_file}")
        if ALLOW_BROWSER_COOKIES and cfg.get("read_browser_cookies") is True:
            browser = _detect_browser_for_cookies()
            if browser:
                opts["cookiesfrombrowser"] = (browser,)
    if cfg.get("proxy"):
        opts["proxy"] = cfg.get("proxy")
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        opts["ffmpeg_location"] = os.path.dirname(ffmpeg)
    return opts


def find_ffmpeg(name="ffmpeg"):
    """Full path from the setting, else from PATH. None if it is not there."""
    from .compressor import _get_ffmpeg_exe
    exe = _get_ffmpeg_exe(name)
    return os.path.abspath(exe) if os.path.isfile(exe) else None


def format_opts(quality):
    """yt-dlp format options for a quality name, or for a raw yt-dlp selector."""
    if quality in (None, "", "best"):
        # yt-dlp's own default: the best video and audio merged, or the best single
        # file when ffmpeg is missing. Its "best" means the best single file, often 360p.
        return {}
    if quality in ("1080", "720", "480"):
        return {"format_sort": [f"res:{quality}"]}  # the nearest one if there is no exact match
    if quality == "audio":
        return {"format": "bestaudio/best"}
    return {"format": quality}


def turbo_opts():
    """Options that make video downloads fast.

    aria2c is not used as external downloader: it bypasses yt-dlp's progress hooks.
    """
    cfg = Config()
    opts = {
        **base_opts(),
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "skip_unavailable_fragments": False,  # or a video with a piece missing counts as finished
        # Keep False: a retry may pick another format under the same file name,
        # and continuing would join two different streams.
        "continuedl": False,
        "concurrent_fragment_downloads": cfg.get("concurrent_fragments", 16),
        "http_chunk_size": cfg.get("http_chunk_size", 10485760),  # YouTube slows bigger requests down
        "throttledratelimit": cfg.get("throttled_rate", 100000),  # look for a new link below this speed
        "buffersize": 131072,  # a cancel is noticed only between two blocks, so keep them small,
        "noresizebuffer": True,  # also after a fast start
        "socket_timeout": 30,
    }
    if cfg.get("bandwidth_limit", 0) > 0:
        opts["ratelimit"] = cfg.get("bandwidth_limit")
    return opts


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


def ytdlp_run(ydl_opts, url):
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
        # Cookie DB locked/unreadable, retry once without cookies.
        if "cookie" in str(e).lower() and "cookiesfrombrowser" in ydl_opts:
            log.warning(f"Cookie error during download, retrying without cookies: {e}")
            no_cookie = dict(ydl_opts)
            no_cookie.pop("cookiesfrombrowser", None)
            return ytdlp_run(no_cookie, url)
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
