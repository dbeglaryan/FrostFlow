import errno
import logging
import os
import re
import hashlib
import itertools
import secrets
import shutil
import time
from urllib.parse import urlparse, unquote
from .config import Config

log = logging.getLogger("frostflow.utils")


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


def strip_login(text):
    """Remove 'user:password@' from a link, or from every link inside a message."""
    return re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/?#\s]*@", r"\1", text)


def host_port(url):
    """Host and port of a URL, never the login."""
    return urlparse(strip_login(url)).netloc


def redact_log_record(record):
    """logging filter: keep logins out of the log."""
    record.msg, record.args = strip_login(record.getMessage()), ()
    return True


def json_ld_types(value):
    """Return a JSON-LD @type as a list of lower-case names. It may be a string,
    a list, null or anything else a page author typed."""
    values = value if isinstance(value, list) else [value]
    return [v.rsplit("/", 1)[-1].lower() for v in values if isinstance(v, str)]


# Bytes. A name may have 255, and " (12)" and the ending for unfinished files must still fit
_LONGEST_NAME = 200
# Up to Windows 10, "nul.txt" is the device NUL in every folder
_WINDOWS_DEVICE = re.compile(r"(con|prn|aux|nul|com\d|lpt\d) *(\.|$)", re.I)


def sanitize_filename(name):
    name = unquote(name)
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
    name = name.strip(". ")
    if not name:
        name = f"frostflow_{int(time.time())}"
    if _WINDOWS_DEVICE.match(name):
        name = "_" + name
    if len(name.encode("utf-8", "replace")) > _LONGEST_NAME:
        base, ext = os.path.splitext(name)
        if len(ext.encode("utf-8", "replace")) > 20:  # a dot in a long title, not a file type
            base, ext = name, ""
        room = _LONGEST_NAME - len(ext.encode("utf-8", "replace"))
        name = base.encode("utf-8", "replace")[:room].decode("utf-8", "ignore").rstrip(". ") + ext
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


def try_lock_file(path):
    """Open and lock a file without waiting. None if another process holds it.
    The system drops the lock when this process ends, for whatever reason."""
    f = open(path, "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return f
    except OSError:
        f.close()
        return None


PART_SUFFIX = ".frostflow.part"


def numbered_names(filename):
    """Yield 'a.zip', 'a (1).zip', 'a (2).zip', ..."""
    base, ext = os.path.splitext(filename)
    yield filename
    for n in itertools.count(1):
        yield f"{base} ({n}){ext}"


def reserve_part_file(folder, filename):
    """Create an empty part file for the first free name. Returns (final_path, part_path).

    The part file is created with O_EXCL, so two downloads (threads or processes)
    can never be given the same name.
    """
    os.makedirs(folder or ".", exist_ok=True)
    for name in numbered_names(filename):
        final = os.path.join(folder, name)
        if os.path.lexists(final):
            continue
        try:
            fd = os.open(final + PART_SUFFIX, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666)
        except FileExistsError:
            continue
        os.close(fd)
        return final, final + PART_SUFFIX


def _rename_new(src, dst):
    """Rename src to dst. Raises FileExistsError and changes nothing if dst exists."""
    if os.name == "nt":
        os.rename(src, dst)  # on Windows this never replaces a file
    else:
        os.close(os.open(dst, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o666))  # claim the name
        try:
            os.replace(src, dst)
        except OSError:
            os.unlink(dst)
            raise


def move_no_replace(src, folder, filename):
    """Move src into folder under filename, or 'name (1)' and so on. Returns the new path.

    Never replaces an existing file, and never shows half a file under its real name.
    Blocking: call it in a thread.
    """
    os.makedirs(folder or ".", exist_ok=True)
    busy_until = time.time() + 5
    for name in numbered_names(filename):
        dst = os.path.join(folder, name)
        while not os.path.lexists(dst):
            try:
                _rename_new(src, dst)
                return dst
            except FileExistsError:
                break
            except PermissionError:  # Windows: a virus scanner may hold a new file briefly
                if os.name != "nt" or time.time() > busy_until:
                    raise
                time.sleep(0.2)
            except OSError as e:
                if e.errno != errno.EXDEV:
                    raise
                return _move_to_other_drive(src, folder, filename)


def _move_to_other_drive(src, folder, filename):
    """Copy under a temporary name first, then rename, then delete the source."""
    tmp = os.path.join(folder, f".frostflow-{secrets.token_hex(8)}{PART_SUFFIX}")
    try:
        with open(src, "rb") as fin, open(tmp, "xb") as fout:
            shutil.copyfileobj(fin, fout, 1 << 20)
            fout.flush()
            os.fsync(fout.fileno())
        dst = move_no_replace(tmp, folder, filename)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    try:
        os.unlink(src)
    except OSError as e:
        log.warning(f"Copied to {dst} but could not remove {src}: {e}")
    return dst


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


def compute_file_hash(filepath, algorithm="sha256", chunk_size=1048576, should_stop=None):
    """Hex digest of a file, or None if should_stop() became true on the way."""
    h = hashlib.new(algorithm)
    with open(filepath, "rb") as f:
        while data := f.read(chunk_size):
            if should_stop and should_stop():
                return None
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
    domain = host_port(url)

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

    domain = host_port(url)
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
