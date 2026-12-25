import os
import json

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
    "clipboard_monitor": False,
    "schedule": {
        "enabled": False,
        "full_speed_start": "00:00",
        "full_speed_end": "06:00",
        "limited_speed": 0,
    },
    "checksum_verify": True,
    "user_agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "proxy": None,  # "http://host:port" or "socks5://host:port"
    "cookie_file": None,  # path to Netscape-format cookies.txt
    "auto_referer": True,  # auto-set Referer header from URL origin
    "ssl_verify": True,  # verify SSL certificates (disable for self-signed)
    "min_speed_limit": 1024,  # bytes/sec — kill connections slower than this (0=disabled)
    "stall_timeout": 30,  # seconds of no data before considering connection stalled
    "max_redirects": 20,  # max HTTP redirects to follow

    # ── YouTube / yt-dlp Turbo Settings ──
    "concurrent_fragments": 16,      # parallel DASH fragment threads
    "http_chunk_size": 10485760,     # 10MB — YouTube's sweet spot (throttles above this)
    "throttled_rate": 100000,        # 100KB/s — auto re-extract if speed drops below
    "use_aria2c": True,              # use aria2c as external downloader if available
    "aria2c_connections": 16,        # connections per fragment via aria2c
    "use_browser_cookies": True,     # grab cookies from browser for auth sessions

    # ── Write-Ahead Buffer (SwarmEngine) ──
    "write_buffer_size": 134217728,  # 128MB write-ahead buffer pool (was 64MB)
    "flush_interval": 0.5,          # flush every 500ms (was 1s — smoother I/O)

    # ── FFmpeg ──
    "ffmpeg_path": "",               # custom ffmpeg folder (empty = use system PATH)

    # ── Compression ──
    "auto_compress": False,          # auto-compress after download
    "compress_quality": "medium",    # low, medium, high
    "compress_images": True,         # compress images
    "compress_videos": True,         # compress videos
    "compress_max_resolution": 0,    # 0 = keep original, 1080 = cap at 1080p, etc.
    "compress_format": "webp",       # preferred image format (webp, jpeg, png)

    # ── Scheduler ──
    "scheduler_enabled": False,
    "scheduler_check_interval": 30,  # seconds between schedule checks

    # ── Notifications ──
    "sound_on_complete": True,       # play chime when download finishes
    "notification_on_complete": True, # show desktop notification

    # ── Post-Download Hooks ──
    "post_download_hooks": [],  # list of {"pattern": "*.mp4", "command": "ffmpeg -i {file} ..."}
    "webhook_url": "",  # POST JSON on download complete
}

# Names saved by the 3.0.0 settings page, mapped to what their labels promised
_OLD_QUALITY = {"fast": "high", "balanced": "medium", "max": "low"}


def clean_quality(value):
    """Return "low", "medium" or "high" for any stored compress_quality."""
    value = _OLD_QUALITY.get(str(value), value)
    return value if value in ("low", "medium", "high") else "medium"


CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".frostflow", "config.json")


class Config:
    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._data = {}
            cls._instance._loaded = False
        return cls._instance

    def load(self):
        self._data = dict(DEFAULT_CONFIG)
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r") as f:
                    user_cfg = json.load(f)
                self._data.update(user_cfg)
            except (json.JSONDecodeError, OSError):
                pass
        self._data["compress_quality"] = clean_quality(self._data["compress_quality"])
        self._loaded = True
        return self

    def save(self):
        os.makedirs(os.path.dirname(CONFIG_PATH), exist_ok=True)
        with open(CONFIG_PATH, "w") as f:
            json.dump(self._data, f, indent=2)

    def get(self, key, default=None):
        if not self._loaded:
            self.load()
        return self._data.get(key, default)

    def set(self, key, value):
        if not self._loaded:
            self.load()
        if key == "compress_quality":
            value = clean_quality(value)
        self._data[key] = value

    def __getitem__(self, key):
        if not self._loaded:
            self.load()
        return self._data[key]

    def __setitem__(self, key, value):
        if not self._loaded:
            self.load()
        self._data[key] = value
