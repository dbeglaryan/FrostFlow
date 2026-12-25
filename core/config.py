import json
import os
import threading


def expand_path(value):
    """Turn ~/x or a relative path into a full path. Empty values stay as they are.

    cmd and Windows PowerShell 5.1 do not expand ~ for programs.
    Only the current user's ~ is expanded: on Windows, os.path.expanduser would
    turn a folder that is really called "~backup" into C:\\Users\\backup.
    """
    if not isinstance(value, str) or not value:
        return value
    if value == "~" or value[:2] in ("~/", "~\\"):
        value = os.path.expanduser(value)
    return os.path.abspath(value)


# Settings that hold a file or folder path
PATH_KEYS = ("download_dir", "cookie_file", "ffmpeg_path")

DEFAULT_CONFIG = {
    "download_dir": os.path.join(os.path.expanduser("~"), "Downloads"),
    "max_connections_per_download": 32,
    "min_connections": 4,
    "max_concurrent_downloads": 5,
    "max_retries": 5,
    "retry_base_delay": 1.0,
    "connect_timeout": 15,
    "read_timeout": 30,
    "buffer_min": 65536,         # 64KB (was 16KB — fewer tiny reads)
    "buffer_max": 16777216,     # 16MB (was 8MB — fills gigabit BDP)
    "buffer_initial": 2097152,  # 2MB (was 512KB — start aggressive)
    "aimd_target_latency": 0.05,  # 50ms target (was 100ms — tighter for fast links)
    "aimd_increase_rate": 2.0,    # 2x ramp (was 1.5 — reach max buffer in 3 iterations)
    "aimd_decrease_rate": 0.7,    # gentler decrease (was 0.6)
    "bandwidth_limit": 0,  # 0 = unlimited, otherwise bytes/sec
    "auto_retry": False,   # auto-retry failed downloads
    "auto_categorize": True,
    "category_map": {
        "video": ["mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v"],
        "audio": ["mp3", "flac", "wav", "aac", "ogg", "wma", "m4a", "opus"],
        "image": ["jpg", "jpeg", "png", "gif", "bmp", "svg", "webp", "ico", "tiff"],
        "document": ["pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "epub"],
        "archive": ["zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso"],
        "software": ["exe", "msi", "dmg", "deb", "rpm", "apk", "appimage"],
    },
    "checksum_verify": True,
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "proxy": None,  # "http://host:port" or "socks5://host:port"
    "cookie_file": None,  # path to Netscape-format cookies.txt
    "auto_referer": True,  # auto-set Referer header from URL origin
    "ssl_verify": True,  # verify SSL certificates (disable for self-signed)
    "min_speed_limit": 1024,  # bytes/sec — kill connections slower than this (0=disabled)
    "stall_timeout": 30,  # seconds of no data before considering connection stalled

    # ── YouTube / yt-dlp Turbo Settings ──
    "concurrent_fragments": 16,      # parallel DASH fragment threads
    "http_chunk_size": 10485760,     # 10MB — YouTube's sweet spot (throttles above this)
    "throttled_rate": 100000,        # 100KB/s — auto re-extract if speed drops below
    # Off until the user turns it on. The old name, use_browser_cookies, was on by default
    # and was saved into every config file, so its value does not show what the user wants.
    "read_browser_cookies": False,   # let the window use the logins of an installed browser

    # ── Write-Ahead Buffer (SwarmEngine) ──
    "write_buffer_size": 134217728,  # 128MB write-ahead buffer pool (was 64MB)
    "flush_interval": 0.5,          # flush every 500ms (was 1s — smoother I/O)

    # ── FFmpeg ──
    "ffmpeg_path": "",               # custom ffmpeg folder (empty = use system PATH)

    # ── Compression ──
    "compress_quality": "medium",    # low, medium, high

    # ── The window ──
    "ui_theme": "system",            # system, dark, light
    "ui_sound": "chime",             # chime, bell, success, none

    # ── Post-Download Hooks ──
    "post_download_hooks": [],  # list of {"pattern": "*.mp4", "command": "ffmpeg -i {file} ..."}
    "webhook_url": "",  # POST JSON on download complete
}

# What the window may save without the settings page, each with its allowed values, default first
UI_PREFS = {
    "ui_theme": ("system", "dark", "light"),
    "ui_sound": ("chime", "bell", "success", "none"),
}

# Settings of 3.0.0 that never did anything. They are dropped when an old file is read.
RETIRED_KEYS = (
    "clipboard_monitor", "schedule", "max_redirects", "use_aria2c", "aria2c_connections", "auto_compress",
    "compress_images", "compress_videos", "compress_max_resolution", "compress_format", "scheduler_enabled",
    "scheduler_check_interval", "sound_on_complete", "notification_on_complete", "subtitle_lang",
    "use_browser_cookies",
)

# Names saved by the 3.0.0 settings page, mapped to what their labels promised
_OLD_QUALITY = {"fast": "high", "balanced": "medium", "max": "low"}


def clean_quality(value):
    """Return "low", "medium" or "high" for any stored compress_quality."""
    value = _OLD_QUALITY.get(str(value), value)
    return value if value in ("low", "medium", "high") else "medium"


def _whole_number(low, high):
    return lambda v: type(v) is int and low <= v <= high


def _is_bool(v):
    return type(v) is bool


def _is_text(v):
    return isinstance(v, str)


def _is_folder_path(v):
    """A full path. A relative one would depend on where the app was started."""
    return isinstance(v, str) and (os.path.isabs(v) or v[:2] in ("~/", "~\\"))


def _is_web_address(v):
    return v == "" or (isinstance(v, str) and v.lower().startswith(("http://", "https://")))


def _is_ffmpeg_folder(v):
    """Empty, or a local folder that really holds ffmpeg. This picks which program runs."""
    if v == "":
        return True
    if not _is_folder_path(v) or v.startswith(("\\\\", "//")):
        return False
    return os.path.isfile(os.path.join(expand_path(v), "ffmpeg.exe" if os.name == "nt" else "ffmpeg"))


# The only settings the window may change, each with its check. Everything else,
# above all post_download_hooks (commands that get run), is set in config.json
# or with `frostflow config set`.
WINDOW_SETTINGS = {
    "download_dir": _is_folder_path,
    "max_connections_per_download": _whole_number(1, 64),
    "max_concurrent_downloads": _whole_number(1, 20),
    "bandwidth_limit": _whole_number(0, 2 ** 53),
    "auto_categorize": _is_bool,
    "checksum_verify": _is_bool,
    "auto_retry": _is_bool,
    "compress_quality": lambda v: v in ("low", "medium", "high"),
    "cookie_file": _is_text,
    "read_browser_cookies": _is_bool,
    "webhook_url": _is_web_address,
    "ffmpeg_path": _is_ffmpeg_folder,
}

CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".frostflow", "config.json")


class Config:
    _instance = None
    _lock = threading.RLock()  # every engine reloads the settings, in its own thread

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._data = {}
            cls._instance._loaded = False
        return cls._instance

    def load(self):
        # Build it first and swap it in at once: other threads read settings meanwhile
        data = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                    data.update(json.load(f))
            except (ValueError, TypeError, OSError):
                pass
        for key in RETIRED_KEYS:
            data.pop(key, None)
        for key in PATH_KEYS:
            # Only ~ here. A relative path must not be fixed to the folder this
            # process happens to start in, because save() would write that back.
            if str(data.get(key) or "").startswith("~"):
                data[key] = expand_path(data[key])
        data["compress_quality"] = clean_quality(data["compress_quality"])
        with self._lock:
            self._data = data
            self._loaded = True
        return self

    def save(self):
        self._write(self._data)

    def save_only(self, values):
        """Store these values and leave the rest of the file as it is, also what was
        edited by hand meanwhile. False when they could not be stored."""
        with self._lock:
            for key, value in values.items():
                self.set(key, value)
            try:
                with open(CONFIG_PATH, encoding="utf-8-sig") as f:
                    stored = json.load(f)
            except FileNotFoundError:
                stored = {}
            except (ValueError, OSError):
                return False  # never replace a file that could not be read
            if not isinstance(stored, dict):
                return False
            stored.update({key: self._data[key] for key in values})
            try:
                self._write(stored)
            except OSError:
                return False
            return True

    @staticmethod
    def _write(data):
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        tmp = f"{CONFIG_PATH}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(tmp, CONFIG_PATH)

    def get(self, key, default=None):
        if not self._loaded:
            self.load()
        return self._data.get(key, default)

    def set(self, key, value):
        if not self._loaded:
            self.load()
        if key == "compress_quality":
            value = clean_quality(value)
        self._data[key] = expand_path(value) if key in PATH_KEYS else value

    def save_from_window(self, values):
        """Save settings sent by the window. All or nothing.

        Returns the refused keys, or ["config.json"] when the file could not be written.
        """
        if not isinstance(values, dict):
            return ["settings"]
        refused = [
            key for key, value in values.items()
            if key not in WINDOW_SETTINGS
            # A value that did not change is fine, even if an older version allowed it.
            or not (value == (self.get(key) or "") or value == self.get(key) or WINDOW_SETTINGS[key](value))
        ]
        if refused:
            return refused
        changed = {key: value for key, value in values.items() if value != self.get(key)}
        return [] if not changed or self.save_only(changed) else ["config.json"]

    def __getitem__(self, key):
        if not self._loaded:
            self.load()
        return self._data[key]

    def __setitem__(self, key, value):
        self.set(key, value)
