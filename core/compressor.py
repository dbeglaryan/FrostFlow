"""Media compression module for FrostFlow.

Provides video compression (via ffmpeg) and image compression (via Pillow)
with batch operations and stats tracking. Both dependencies are optional.

The source file is never changed. Work goes to a temporary file in the same
folder and is then published under a free name, so nothing is overwritten.
"""

import atexit
import os
import re
import secrets
import subprocess
import shutil
import logging
import json
import threading
from collections import Counter

from core.config import Config
from core.utils import move_no_replace

logger = logging.getLogger(__name__)


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # or Windows opens a black window for each ffmpeg


def _get_ffmpeg_exe(name: str = "ffmpeg") -> str:
    """Return the full path to an ffmpeg binary (ffmpeg or ffprobe).

    Checks the user-configured ``ffmpeg_path`` folder first, then falls
    back to the system PATH.
    """
    cfg = Config()
    custom_dir = cfg.get("ffmpeg_path", "")
    if custom_dir:
        candidate = os.path.join(custom_dir, name)
        # On Windows try with .exe
        if os.name == "nt" and not os.path.isfile(candidate):
            candidate_exe = candidate + ".exe"
            if os.path.isfile(candidate_exe):
                return candidate_exe
        if os.path.isfile(candidate):
            return candidate
    # Fall back to system PATH
    found = shutil.which(name)
    if found:
        return found
    # Last resort: ask the OS where the binary lives (handles cases where
    # shutil.which misses PATH entries added after process start)
    try:
        if os.name == "nt":
            result = subprocess.run(
                ["where", name], capture_output=True, text=True, timeout=5, creationflags=NO_WINDOW
            )
        else:
            result = subprocess.run(
                ["which", name], capture_output=True, text=True, timeout=5
            )
        first_line = result.stdout.strip().splitlines()[0] if result.returncode == 0 else ""
        if first_line and os.path.isfile(first_line):
            return first_line
    except Exception:
        pass
    return name


# ── Quality presets for video compression ──
# Maps quality name -> (CRF for H.265, CRF for H.264)
VIDEO_QUALITY_PRESETS = {
    "low":    (32, 30),
    "medium": (26, 23),
    "high":   (22, 18),
}

# Max resolution shortcuts: name -> (width, height)
RESOLUTION_CAPS = {
    "480p":  (854,  480),
    "720p":  (1280, 720),
    "1080p": (1920, 1080),
    "1440p": (2560, 1440),
    "4k":    (3840, 2160),
}

# Image extensions we can handle
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
VIDEO_EXTENSIONS = {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"}

# These keep their own container. Every other video becomes .mkv, which can
# hold any audio and subtitle track as it is.
_MP4_FAMILY = {".mp4", ".m4v", ".mov"}

# Names given to our own output. Older versions also left an empty sidecar file.
_COPY_NAME = re.compile(r"_compressed( \(\d+\))?$")
_COMPRESSED_MARKER = ".frostflow_compressed"

FFMPEG_TIMEOUT = 6 * 3600  # seconds


class CompressionSkipped(Exception):
    """The file was left alone on purpose. The message is shown to the user."""


# ───────────────────────── Safe output files ───────────────────────────

# Unfinished work, so that closing the app leaves no ffmpeg and no partial file
_running = set()  # Popen objects
_temp_files = set()
_start_lock = threading.Lock()
_closing = False


def temp_beside(path: str) -> str:
    """A unique temporary name in the same folder, with the same extension.

    The caller must call discard() on it in a finally block.
    """
    folder, name = os.path.split(path)
    tmp_path = os.path.join(folder, f".frostflow-{secrets.token_hex(8)}{os.path.splitext(name)[1]}")
    _temp_files.add(tmp_path)
    return tmp_path


def discard(tmp_path: str):
    """Remove a temporary file if it is still there."""
    _temp_files.discard(tmp_path)
    try:
        os.remove(tmp_path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Could not remove temporary file %s: %s", tmp_path, exc)


@atexit.register
def _stop_unfinished_work():
    global _closing
    with _start_lock:
        _closing = True  # a queued job must not start a new ffmpeg now
    for proc in list(_running):
        proc.kill()
        proc.wait()
    for tmp_path in list(_temp_files):
        discard(tmp_path)


def _publish_if_smaller(input_path: str, tmp_path: str, output_path: str) -> str:
    if os.path.getsize(tmp_path) >= os.path.getsize(input_path):
        raise CompressionSkipped("This file is already small. A compressed copy would not save space.")
    return move_no_replace(tmp_path, *os.path.split(output_path))


# ───────────────────────── Availability checks ─────────────────────────

def is_ffmpeg_available() -> bool:
    """Return True if ffmpeg is reachable (custom path or system PATH)."""
    exe = _get_ffmpeg_exe("ffmpeg")
    if os.path.isfile(exe):
        return True
    return shutil.which(exe) is not None


def is_pillow_available() -> bool:
    """Return True if the Pillow library can be imported."""
    try:
        import PIL  # noqa: F401
        return True
    except ImportError:
        return False


def _require_ffmpeg():
    if not is_ffmpeg_available():
        raise RuntimeError(
            "ffmpeg is not installed or not found on PATH.\n"
            "Install it from https://ffmpeg.org/download.html and ensure "
            "the binary is in your system PATH."
        )


def _require_pillow():
    if not is_pillow_available():
        raise ImportError(
            "Pillow is not installed.\n"
            "Install it with:  pip install Pillow"
        )


# ───────────────────────── ffmpeg helpers ──────────────────────────────

def run_ffmpeg(args: list, timeout: float = FFMPEG_TIMEOUT, on_start=None):
    """Run ffmpeg to the end. Raises RuntimeError with ffmpeg's own reason.

    communicate() keeps reading stderr, so ffmpeg can never block on a full pipe.
    on_start gets the process, so that a caller can end it early with kill().
    """
    cmd = [_get_ffmpeg_exe("ffmpeg"), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "error", *args]
    with _start_lock:
        if _closing:
            raise RuntimeError("FrostFlow is closing")
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            encoding="utf-8", errors="replace", creationflags=NO_WINDOW,
        )
        _running.add(proc)
    try:
        if on_start:
            on_start(proc)
        _, errors = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()  # wait for the exit, or Windows keeps the partial file locked
        raise RuntimeError(f"ffmpeg was stopped after {timeout / 3600:.1f} hours") from None
    finally:
        _running.discard(proc)
    if proc.returncode != 0:
        raise RuntimeError("ffmpeg failed: " + (errors.strip()[-300:] or f"exit code {proc.returncode}"))


def _probe_video(input_path: str) -> dict:
    """Use ffprobe to get video metadata (duration, resolution, codecs)."""
    cmd = [
        _get_ffmpeg_exe("ffprobe"), "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(input_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=30,
                                creationflags=NO_WINDOW)
        if result.returncode == 0:
            return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError):
        pass
    return {}


def _supports_hevc() -> bool:
    """Check if ffmpeg was built with libx265."""
    try:
        result = subprocess.run(
            [_get_ffmpeg_exe("ffmpeg"), "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=10, creationflags=NO_WINDOW,
        )
        output = result.stdout + result.stderr
        return "libx265" in output
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return False


def _get_video_resolution(probe_data: dict) -> tuple:
    """Extract (width, height) from probe data."""
    for stream in probe_data.get("streams", []):
        if stream.get("codec_type") == "video":
            w = stream.get("width", 0)
            h = stream.get("height", 0)
            if w and h:
                return (w, h)
    return (0, 0)


def _get_video_duration(probe_data: dict) -> float:
    """Extract duration in seconds from probe data."""
    fmt = probe_data.get("format", {})
    try:
        return float(fmt.get("duration", 0))
    except (ValueError, TypeError):
        return 0.0


def _check_video_copy(source: dict, copy: dict):
    """Raise RuntimeError unless the copy has every track and the full length.

    Both arguments are ffprobe results. A track with no codec name is one that
    no player can decode, so it does not count in the copy.
    """
    def tracks(probe, need_codec):
        return Counter(
            s.get("codec_type") for s in probe.get("streams", [])
            if s.get("codec_type") in ("video", "audio", "subtitle")
            and (s.get("codec_name", "unknown") != "unknown" or not need_codec)
        )

    want, got = tracks(source, False), tracks(copy, True)
    if not want["video"] or want != got:
        raise RuntimeError(f"the compressed copy lost a track (source {dict(want)}, copy {dict(got)})")
    want_s, got_s = _get_video_duration(source), _get_video_duration(copy)
    if want_s and abs(want_s - got_s) > max(0.5, want_s * 0.01):
        raise RuntimeError(f"the compressed copy is {got_s:.1f}s long but the source is {want_s:.1f}s")


# ───────────────────────── Video compression ───────────────────────────

def compress_video(
    input_path: str,
    output_path: str = None,
    quality: str = "medium",
    max_resolution: str = None,
) -> str:
    """Make a smaller copy of a video with ffmpeg. The source is never changed.

    Only the picture is encoded again. All audio and subtitle tracks are
    copied as they are.

    Args:
        input_path: Path to the source video.
        output_path: Wanted path (.mp4, .m4v, .mov or .mkv). If None, appends
                     '_compressed' to the filename stem in the same directory.
        quality: One of "low", "medium", "high".
        max_resolution: Cap resolution to e.g. "1080p", "720p", "480p".

    Returns:
        The path actually written. It differs from output_path when that name
        was taken.

    Raises:
        CompressionSkipped: the copy would not be smaller.
        RuntimeError: ffmpeg is missing, failed, or lost part of the video.
    """
    _require_ffmpeg()

    if quality not in VIDEO_QUALITY_PRESETS:
        raise ValueError(f"Unknown quality preset '{quality}'. Use: low, medium, high")

    input_path = os.path.abspath(input_path)
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    # Determine output path
    if output_path is None:
        stem, ext = os.path.splitext(input_path)
        output_path = f"{stem}_compressed{ext if ext.lower() in _MP4_FAMILY else '.mkv'}"
    output_path = os.path.abspath(output_path)
    out_ext = os.path.splitext(output_path)[1].lower()
    if out_ext not in _MP4_FAMILY | {".mkv"}:
        raise ValueError(f"Unsupported output container: {out_ext}")
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    probe_data = _probe_video(input_path)
    src_w, src_h = _get_video_resolution(probe_data)

    crf_h265, crf_h264 = VIDEO_QUALITY_PRESETS[quality]
    if _supports_hevc():
        codec, crf = "libx265", crf_h265
    else:
        codec, crf = "libx264", crf_h264
    encode = {"c": codec, "crf": str(crf)}  # options for each real video track

    args = ["-i", input_path, "-map", "0:v", "-map", "0:a?", "-map", "0:s?", "-c", "copy"]
    if codec == "libx265":
        encode["x265-params"] = "log-level=error"
    if out_ext in _MP4_FAMILY:
        args += ["-movflags", "+faststart"]
        if codec == "libx265":
            encode["tag"] = "hvc1"  # Apple players need this tag
        if out_ext == ".m4v":
            args += ["-f", "mp4"]  # ffmpeg's own .m4v writer refuses H.265
    else:
        args += ["-map", "0:t?"]  # attached subtitle fonts

    # Resolution cap
    if max_resolution:
        res_key = max_resolution.lower()
        if res_key in RESOLUTION_CAPS:
            cap_w, cap_h = RESOLUTION_CAPS[res_key]
            if src_w > cap_w or src_h > cap_h:
                # Scale down keeping aspect ratio; -2 ensures divisible by 2
                encode["filter"] = f"scale='min({cap_w},iw)':min'({cap_h},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
        else:
            logger.warning("Unknown resolution cap '%s', skipping", max_resolution)

    # Cover art is a video track too. It is copied, not encoded.
    videos = [s for s in probe_data.get("streams", []) if s.get("codec_type") == "video"]
    if not videos:
        raise RuntimeError("the video could not be read. Check that ffprobe is installed next to ffmpeg")
    for i, stream in enumerate(videos):
        if not stream.get("disposition", {}).get("attached_pic"):
            for option, value in encode.items():
                args += [f"-{option}:v:{i}", value]

    logger.info("Compressing video: %s (codec=%s, crf=%d)", input_path, codec, crf)
    tmp_path = temp_beside(output_path)
    try:
        run_ffmpeg([*args, tmp_path])
        _check_video_copy(probe_data, _probe_video(tmp_path))
        return _publish_if_smaller(input_path, tmp_path, output_path)
    finally:
        discard(tmp_path)


# ───────────────────────── Image compression ───────────────────────────

def _refuse_lossy_image(img):
    """Raise CompressionSkipped for images whose content would be lost."""
    frames = getattr(img, "n_frames", 1)
    if frames > 1:
        raise CompressionSkipped(
            f"This image has {frames} pages or frames and only the first would be kept, so it was not compressed.")
    # Pillow opens 16-bit colour as plain "RGB". Only the raw mode in the tile
    # list, for example "RGB;16B", still shows the real depth.
    # BMP never holds more than 8 bits per colour. Its "BGR;16" means 5-6-5.
    if img.format == "BMP":
        return
    if img.mode.startswith(("I", "F")) or ";16" in str(img.tile) or ";32" in str(img.tile):
        raise CompressionSkipped("This image has more than 8 bits per colour, which would be lost, so it was not compressed.")


def compress_image(
    input_path: str,
    output_path: str = None,
    quality: int = 85,
    max_dimension: int = None,
    output_format: str = None,
    strip_exif: bool = True,
) -> str:
    """Make a smaller copy of an image with Pillow. The source is never changed.

    Args:
        input_path: Path to the source image.
        output_path: Wanted path. If None, appends '_compressed' and uses the
                     extension of the chosen format.
        quality: JPEG/WebP quality 1-100 (ignored for lossless PNG).
        max_dimension: If set, resize so the longest side does not exceed this.
        output_format: Force output format: "jpeg", "png", "webp", or None
                       (JPEG stays JPEG, PNG and WebP become WebP, others
                       become JPEG, or WebP when they have transparency).
        strip_exif: Remove EXIF data but preserve orientation. Default True.

    Returns:
        The path actually written. It differs from output_path when that name
        was taken.

    Raises:
        CompressionSkipped: pages, frames, transparency or bit depth would be
            lost, or the copy would not be smaller.
    """
    _require_pillow()
    from PIL import Image, ImageOps

    input_path = os.path.abspath(input_path)
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    extensions = {"JPEG": ".jpg", "WEBP": ".webp", "PNG": ".png"}
    src_stem, src_ext = os.path.splitext(input_path)

    with Image.open(input_path) as img:
        _refuse_lossy_image(img)
        icc_profile = img.info.get("icc_profile")
        exif_data = img.info.get("exif")
        has_alpha = "transparency" in img.info or img.mode in ("RGBA", "LA", "PA")

        if output_format:
            fmt = output_format.upper()
            if fmt not in extensions:
                raise ValueError(f"Unsupported output format: {output_format}")
        elif src_ext.lower() in (".png", ".webp") or has_alpha:
            fmt = "WEBP"
        else:
            fmt = "JPEG"
        if fmt == "JPEG" and has_alpha:
            raise CompressionSkipped("This image has transparency, which JPEG cannot store, so it was not compressed.")

        if output_path is None:
            ext = src_ext if fmt == "JPEG" and src_ext.lower() in (".jpg", ".jpeg") else extensions[fmt]
            output_path = f"{src_stem}_compressed{ext}"
        output_path = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(output_path), exist_ok=True)

        # Apply the EXIF orientation before the tag is stripped
        if strip_exif:
            img = ImageOps.exif_transpose(img)

        # A PNG can mark one colour as transparent. Pillow drops that mark for RGB.
        if fmt != "PNG" and "transparency" in img.info:
            img = img.convert("RGBA")

        if max_dimension and max(img.size) > max_dimension:
            ratio = max_dimension / max(img.size)
            img = img.resize((max(1, int(img.width * ratio)), max(1, int(img.height * ratio))), Image.LANCZOS)

        if fmt == "JPEG" and img.mode == "P":
            img = img.convert("RGB")

        save_kwargs = {
            "JPEG": {"quality": quality, "optimize": True},
            "WEBP": {"quality": quality, "method": 4},
            "PNG": {"optimize": True},
        }[fmt]
        # WebP stores RGB only, so a grey or CMYK profile would not fit it
        if icc_profile and (fmt != "WEBP" or icc_profile[16:20] == b"RGB "):
            save_kwargs["icc_profile"] = icc_profile
        if exif_data and not strip_exif:
            save_kwargs["exif"] = exif_data

        tmp_path = temp_beside(output_path)
        try:
            img.save(tmp_path, format=fmt, **save_kwargs)
            return _publish_if_smaller(input_path, tmp_path, output_path)
        finally:
            discard(tmp_path)


# ───────────────────────── Batch operations ────────────────────────────

def compress_folder(
    folder_path: str,
    file_types: list = None,
    quality: str = "medium",
    image_quality: int = 85,
    max_resolution: str = None,
    max_dimension: int = None,
    callback=None,
) -> dict:
    """Make smaller copies of all eligible media files in a folder.

    Copies made earlier, and files that already have one, are skipped.

    Args:
        folder_path: Directory to scan.
        file_types: List of types to process: ["video", "image"]. Default both.
        quality: Video quality preset.
        image_quality: JPEG/WebP quality for images.
        max_resolution: Video resolution cap (e.g. "1080p").
        max_dimension: Image max dimension.
        callback: Optional callable(filename: str, status: str, stats: dict)
                  called after each file.

    Returns:
        Dict with keys: files_processed, files_skipped, space_saved,
        original_size, compressed_size, errors.
    """
    if file_types is None:
        file_types = ["video", "image"]

    folder_path = os.path.abspath(folder_path)
    if not os.path.isdir(folder_path):
        raise FileNotFoundError(f"Folder not found: {folder_path}")

    stats = {
        "files_processed": 0,
        "files_skipped": 0,
        "space_saved": 0,
        "original_size": 0,
        "compressed_size": 0,
        "errors": 0,
    }

    has_ffmpeg = is_ffmpeg_available()
    has_pillow = is_pillow_available()

    for root, _dirs, files in os.walk(folder_path):
        stems = {os.path.splitext(f)[0] for f in files}
        for fname in files:
            fpath = os.path.join(root, fname)
            stem, ext = os.path.splitext(fname)
            ext = ext.lower()

            # Skip already-compressed files
            if (_COPY_NAME.search(stem) or f"{stem}_compressed" in stems
                    or os.path.exists(fpath + _COMPRESSED_MARKER)):
                stats["files_skipped"] += 1
                continue

            try:
                if "video" in file_types and ext in VIDEO_EXTENSIONS and has_ffmpeg:
                    result = compress_video(
                        fpath, quality=quality, max_resolution=max_resolution
                    )
                elif "image" in file_types and ext in IMAGE_EXTENSIONS and has_pillow:
                    result = compress_image(
                        fpath, quality=image_quality, max_dimension=max_dimension
                    )
                else:
                    stats["files_skipped"] += 1
                    continue
            except CompressionSkipped as exc:
                stats["files_skipped"] += 1
                if callback:
                    callback(fname, "skipped", {"reason": str(exc)})
                continue
            except Exception as exc:
                logger.error("Error compressing %s: %s", fpath, exc)
                stats["errors"] += 1
                if callback:
                    callback(fname, "error", {"error": str(exc)})
                continue

            file_stats = get_compression_stats(fpath, result)
            stats["files_processed"] += 1
            stats["original_size"] += file_stats["original_size"]
            stats["compressed_size"] += file_stats["compressed_size"]
            stats["space_saved"] += file_stats["original_size"] - file_stats["compressed_size"]
            if callback:
                callback(fname, "compressed", file_stats)

    return stats


# ───────────────────────── Utilities ───────────────────────────────────

def get_compression_stats(original_path: str, compressed_path: str) -> dict:
    """Compare original and compressed file sizes.

    Returns:
        Dict with original_size, compressed_size, savings_percent,
        savings_formatted.
    """
    orig_size = os.path.getsize(original_path) if os.path.isfile(original_path) else 0
    comp_size = os.path.getsize(compressed_path) if os.path.isfile(compressed_path) else 0

    if orig_size > 0:
        savings_pct = (1 - comp_size / orig_size) * 100
    else:
        savings_pct = 0.0

    saved_bytes = max(0, orig_size - comp_size)
    savings_formatted = _format_bytes(saved_bytes)

    return {
        "original_size": orig_size,
        "compressed_size": comp_size,
        "savings_percent": round(savings_pct, 1),
        "savings_formatted": savings_formatted,
    }


def estimate_compressed_size(input_path: str, quality: str = "medium") -> int:
    """Rough estimate of compressed file size based on file type and quality.

    This is a heuristic — actual results depend on content complexity.

    Returns:
        Estimated size in bytes.
    """
    if not os.path.isfile(input_path):
        return 0

    size = os.path.getsize(input_path)
    ext = os.path.splitext(input_path)[1].lower()

    # Compression ratio estimates by quality
    ratios = {
        "low":    {"video": 0.25, "image": 0.30},
        "medium": {"video": 0.45, "image": 0.55},
        "high":   {"video": 0.70, "image": 0.75},
    }
    r = ratios.get(quality, ratios["medium"])

    if ext in VIDEO_EXTENSIONS:
        return int(size * r["video"])
    elif ext in IMAGE_EXTENSIONS:
        return int(size * r["image"])
    return size


# ───────────────────────── Internal helpers ────────────────────────────

def _format_bytes(nbytes: int) -> str:
    """Human-readable byte size string."""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if nbytes < 1024:
            return f"{nbytes:.1f} {unit}" if unit != "B" else f"{int(nbytes)} B"
        nbytes /= 1024
    return f"{nbytes:.1f} PB"
