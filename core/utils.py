import os
import re
import hashlib
import time
from urllib.parse import urlparse, unquote
from .config import Config


def format_size(bytes_val):
    if bytes_val < 0:
        return "0 B"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if bytes_val < 1024:
            return f"{bytes_val:.1f} {unit}" if unit != "B" else f"{int(bytes_val)} B"
        bytes_val /= 1024
    return f"{bytes_val:.1f} PB"


def format_speed(bytes_per_sec):
    if bytes_per_sec <= 0:
        return "0 B/s"
    for unit in ("B/s", "KB/s", "MB/s", "GB/s"):
        if bytes_per_sec < 1024:
            return f"{bytes_per_sec:.1f} {unit}"
        bytes_per_sec /= 1024
    return f"{bytes_per_sec:.1f} TB/s"


def format_eta(seconds):
    if seconds <= 0 or seconds > 86400 * 365:
        return "--:--"
    if seconds < 60:
        return f"{int(seconds)}s"
    if seconds < 3600:
        m, s = divmod(int(seconds), 60)
        return f"{m}m {s}s"
    h, remainder = divmod(int(seconds), 3600)
    m, s = divmod(remainder, 60)
    return f"{h}h {m}m"


def sanitize_filename(name):
    name = unquote(name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    if not name:
        name = f"frostflow_{int(time.time())}"
    if len(name) > 200:
        base, ext = os.path.splitext(name)
        name = base[:200 - len(ext)] + ext
    return name


def extract_filename(url, content_disposition=None):
    """Extract filename from Content-Disposition header (RFC 6266 / RFC 5987) or URL."""
    if content_disposition:
        # Prefer RFC 5987 encoded filename* (handles UTF-8 filenames)
        match_star = re.search(
            r"filename\*\s*=\s*(?:UTF-8|utf-8)''(.+?)(?:;|$)",
            content_disposition
        )
        if match_star:
            return sanitize_filename(unquote(match_star.group(1).strip()))

        # Fall back to regular filename
        match_quoted = re.search(r'filename\s*=\s*"([^"]+)"', content_disposition)
        if match_quoted:
            return sanitize_filename(match_quoted.group(1))

        match_bare = re.search(r'filename\s*=\s*([^\s;]+)', content_disposition)
        if match_bare:
            return sanitize_filename(match_bare.group(1))

    parsed = urlparse(url)
    path = parsed.path.rstrip("/")
    if path:
        name = os.path.basename(path)
        if name and "." in name:
            return sanitize_filename(unquote(name))
    return sanitize_filename(f"frostflow_{hashlib.md5(url.encode()).hexdigest()[:10]}")


def get_category_folder(filename):
    cfg = Config()
    if not cfg.get("auto_categorize"):
        return ""
    ext = os.path.splitext(filename)[1].lstrip(".").lower()
    category_map = cfg.get("category_map", {})
    for category, extensions in category_map.items():
        if ext in extensions:
            return category.capitalize()
    return "Other"


def generate_download_id(url):
    return hashlib.sha256(f"{url}:{time.time()}".encode()).hexdigest()[:16]


def compute_file_hash(filepath, algorithm="sha256", chunk_size=1048576):
    h = hashlib.new(algorithm)
    with open(filepath, "rb") as f:
        while True:
            data = f.read(chunk_size)
            if not data:
                break
            h.update(data)
    return h.hexdigest()


def auto_organize_path(url):
    """Auto-generate a subfolder path from URL structure.

    Examples:
        https://example.com/gallery/photos/pic.jpg -> example.com/gallery/photos
        https://cdn.site.com/assets/video.mp4 -> site.com/assets
        https://archive.org/details/item123/file.zip -> archive.org/details/item123
    """
    parsed = urlparse(url)
    domain = parsed.netloc

    # Strip common prefixes from domain
    for prefix in ("www.", "cdn.", "dl.", "download.", "files.", "static.", "media."):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
            break

    # Get path segments (exclude the filename itself)
    path = parsed.path.rstrip("/")
    segments = [s for s in path.split("/") if s]

    # If last segment looks like a file, remove it
    if segments:
        last = segments[-1]
        if "." in last and last.rsplit(".", 1)[1].lower() in {
            "jpg", "jpeg", "png", "gif", "bmp", "svg", "webp", "ico", "tiff", "avif",
            "mp4", "mkv", "avi", "mov", "wmv", "flv", "webm", "m4v", "mpg", "mpeg",
            "mp3", "flac", "wav", "aac", "ogg", "wma", "m4a", "opus",
            "pdf", "doc", "docx", "xls", "xlsx", "ppt", "pptx", "txt", "csv", "epub",
            "zip", "rar", "7z", "tar", "gz", "bz2", "xz", "iso",
            "exe", "msi", "deb", "rpm", "apk", "dmg",
        }:
            segments = segments[:-1]

    # Build path: domain/path_segments (max 3 levels deep)
    parts = [sanitize_filename(domain)]
    for seg in segments[:3]:
        clean = sanitize_filename(unquote(seg))
        if clean and clean != "_":
            parts.append(clean)

    return os.path.join(*parts) if parts else sanitize_filename(domain)


def build_subfolder_from_rule(url, rule):
    """Build a subfolder path from a user-defined naming rule.

    Supported placeholders:
        {domain}     — website domain (e.g., example.com)
        {path}       — full URL path as folder structure
        {path_slug}  — URL path segments joined with /
        {category}   — file category (image, video, audio, etc.)
        {ext}        — file extension
        {date}       — current date (YYYY-MM-DD)
        {year}       — current year
        {month}      — current month

    Examples:
        "{domain}/{path_slug}" -> "example.com/gallery/photos"
        "{domain}/{category}"  -> "example.com/Images"
        "{date}/{domain}"      -> "2026-03-20/example.com"
    """
    import time as _time
    parsed = urlparse(url)

    domain = parsed.netloc
    for prefix in ("www.", "cdn.", "dl.", "download.", "files.", "static.", "media."):
        if domain.startswith(prefix):
            domain = domain[len(prefix):]
            break

    path = parsed.path.rstrip("/")
    segments = [s for s in path.split("/") if s]

    # Remove filename from segments
    if segments:
        last = segments[-1]
        if "." in last:
            segments = segments[:-1]

    path_slug = "/".join(sanitize_filename(unquote(s)) for s in segments[:4]) if segments else ""

    # Determine category from extension
    ext = ""
    basename = os.path.basename(parsed.path)
    if "." in basename:
        ext = basename.rsplit(".", 1)[1].lower()

    category = get_category_folder(basename) if basename else "Other"

    now = _time.localtime()

    replacements = {
        "domain": sanitize_filename(domain),
        "path": path_slug,
        "path_slug": path_slug,
        "category": category,
        "ext": ext.upper() if ext else "Other",
        "date": _time.strftime("%Y-%m-%d", now),
        "year": _time.strftime("%Y", now),
        "month": _time.strftime("%m", now),
    }

    result = rule
    for key, value in replacements.items():
        result = result.replace("{" + key + "}", value)

    # Clean up: replace multiple slashes, sanitize each segment
    parts = [sanitize_filename(p) for p in result.split("/") if p.strip()]
    return os.path.join(*parts) if parts else sanitize_filename(domain)
