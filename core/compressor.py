"""Media compression module for Frostflow.

Provides video compression (via ffmpeg) and image compression (via Pillow)
with batch operations and stats tracking. Both dependencies are optional —
functions degrade gracefully when they are unavailable.
"""

import os
import subprocess
import shutil
import logging
import json
from pathlib import Path

from core.config import Config

logger = logging.getLogger(__name__)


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
                ["where", name], capture_output=True, text=True, timeout=5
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
# Maps quality name -> (CRF for H.265, CRF for H.264, audio bitrate)
VIDEO_QUALITY_PRESETS = {
    "low":    (32, 30, "96k"),
    "medium": (26, 23, "128k"),
    "high":   (22, 18, "192k"),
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

# Marker to detect already-compressed files
_COMPRESSED_MARKER = ".frostflow_compressed"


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

def _probe_video(input_path: str) -> dict:
    """Use ffprobe to get video metadata (duration, resolution, codecs)."""
    cmd = [
        _get_ffmpeg_exe("ffprobe"), "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(input_path),
    ]
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode == 0:
            return json.loads(result.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError, FileNotFoundError):
        pass
    return {}


def _supports_hevc() -> bool:
    """Check if ffmpeg was built with libx265 / hevc_nvenc support."""
    try:
        result = subprocess.run(
            [_get_ffmpeg_exe("ffmpeg"), "-hide_banner", "-encoders"],
            capture_output=True, text=True, timeout=10,
        )
        output = result.stdout + result.stderr
        return "libx265" in output or "hevc" in output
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


# ───────────────────────── Video compression ───────────────────────────

def compress_video(
    input_path: str,
    output_path: str = None,
    quality: str = "medium",
    max_resolution: str = None,
    progress_callback=None,
) -> str:
    """Compress a video file using ffmpeg.

    Args:
        input_path: Path to the source video.
        output_path: Destination path. If None, appends '_compressed' to the
                     filename stem in the same directory.
        quality: One of "low", "medium", "high".
        max_resolution: Cap resolution to e.g. "1080p", "720p", "480p".
        progress_callback: Optional callable(percent: float) called with
                           progress 0-100 during encoding.

    Returns:
        The output file path on success, or None if ffmpeg is unavailable.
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
        output_path = f"{stem}_compressed{ext}"
    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Probe input
    probe_data = _probe_video(input_path)
    duration = _get_video_duration(probe_data)
    src_w, src_h = _get_video_resolution(probe_data)

    # Pick codec
    use_hevc = _supports_hevc()
    crf_h265, crf_h264, audio_br = VIDEO_QUALITY_PRESETS[quality]
    if use_hevc:
        codec = "libx265"
        crf = crf_h265
        extra = ["-tag:v", "hvc1", "-x265-params", "log-level=error"]
    else:
        codec = "libx264"
        crf = crf_h264
        extra = ["-preset", "medium"]

    # Build ffmpeg command
    cmd = [
        _get_ffmpeg_exe("ffmpeg"), "-y", "-i", str(input_path),
        "-c:v", codec, "-crf", str(crf),
        *extra,
        "-c:a", "aac", "-b:a", audio_br,
        "-movflags", "+faststart",
    ]

    # Resolution cap
    if max_resolution:
        res_key = max_resolution.lower()
        if res_key in RESOLUTION_CAPS:
            cap_w, cap_h = RESOLUTION_CAPS[res_key]
            if src_w > cap_w or src_h > cap_h:
                # Scale down keeping aspect ratio; -2 ensures divisible by 2
                cmd += ["-vf", f"scale='min({cap_w},iw)':min'({cap_h},ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"]
        else:
            logger.warning("Unknown resolution cap '%s', skipping", max_resolution)

    # Progress tracking via -progress pipe
    if progress_callback and duration > 0:
        cmd += ["-progress", "pipe:1", "-nostats"]

    cmd.append(str(output_path))

    logger.info("Compressing video: %s -> %s (codec=%s, crf=%d)", input_path, output_path, codec, crf)

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

        if progress_callback and duration > 0:
            for line in proc.stdout:
                line = line.strip()
                if line.startswith("out_time_us="):
                    try:
                        us = int(line.split("=", 1)[1])
                        pct = min(100.0, (us / 1_000_000) / duration * 100)
                        progress_callback(pct)
                    except (ValueError, ZeroDivisionError):
                        pass

        proc.wait(timeout=7200)  # 2-hour timeout

        if proc.returncode != 0:
            stderr = proc.stderr.read() if proc.stderr else ""
            logger.error("ffmpeg failed (rc=%d): %s", proc.returncode, stderr[:500])
            # Clean up partial output
            if os.path.exists(output_path):
                os.remove(output_path)
            return None

        # Write compression marker
        _write_compression_marker(output_path)

        if progress_callback:
            progress_callback(100.0)

        return output_path

    except subprocess.TimeoutExpired:
        proc.kill()
        logger.error("ffmpeg timed out compressing %s", input_path)
        if os.path.exists(output_path):
            os.remove(output_path)
        return None
    except Exception as exc:
        logger.error("Video compression error: %s", exc)
        return None


# ───────────────────────── Image compression ───────────────────────────

def compress_image(
    input_path: str,
    output_path: str = None,
    quality: int = 85,
    max_dimension: int = None,
    output_format: str = None,
    strip_exif: bool = True,
) -> str:
    """Compress an image file using Pillow.

    Args:
        input_path: Path to the source image.
        output_path: Destination path. If None, appends '_compressed' and
                     uses the chosen format extension.
        quality: JPEG/WebP quality 1-100 (ignored for lossless PNG).
        max_dimension: If set, resize so the longest side does not exceed this.
        output_format: Force output format: "jpeg", "png", "webp", or None
                       (auto-select: PNG->WebP, else keep original format).
        strip_exif: Remove EXIF data but preserve orientation. Default True.

    Returns:
        The output file path on success, or None on failure.
    """
    _require_pillow()
    from PIL import Image, ExifTags

    input_path = os.path.abspath(input_path)
    if not os.path.isfile(input_path):
        raise FileNotFoundError(f"Input file not found: {input_path}")

    try:
        img = Image.open(input_path)
    except Exception as exc:
        logger.error("Cannot open image %s: %s", input_path, exc)
        return None

    # Handle orientation from EXIF before potentially stripping it
    if strip_exif:
        try:
            from PIL import ImageOps
            img = ImageOps.exif_transpose(img)
        except Exception:
            pass

    # Determine output format
    src_ext = os.path.splitext(input_path)[1].lower()
    if output_format:
        fmt = output_format.upper()
        if fmt == "JPEG":
            fmt = "JPEG"
            ext = ".jpg"
        elif fmt == "WEBP":
            fmt = "WEBP"
            ext = ".webp"
        elif fmt == "PNG":
            fmt = "PNG"
            ext = ".png"
        else:
            raise ValueError(f"Unsupported output format: {output_format}")
    else:
        # Auto-select: convert PNG to WebP for better compression
        if src_ext == ".png":
            fmt = "WEBP"
            ext = ".webp"
        elif src_ext in (".jpg", ".jpeg"):
            fmt = "JPEG"
            ext = src_ext
        elif src_ext == ".webp":
            fmt = "WEBP"
            ext = ".webp"
        else:
            fmt = "JPEG"
            ext = ".jpg"

    # Build output path
    if output_path is None:
        stem = os.path.splitext(input_path)[0]
        output_path = f"{stem}_compressed{ext}"
    output_path = os.path.abspath(output_path)
    os.makedirs(os.path.dirname(output_path), exist_ok=True)

    # Resize if needed
    if max_dimension:
        w, h = img.size
        longest = max(w, h)
        if longest > max_dimension:
            ratio = max_dimension / longest
            new_w = int(w * ratio)
            new_h = int(h * ratio)
            img = img.resize((new_w, new_h), Image.LANCZOS)

    # Convert RGBA to RGB for JPEG
    if fmt == "JPEG" and img.mode in ("RGBA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        bg.paste(img, mask=img.split()[3])
        img = bg

    # Save with appropriate settings
    save_kwargs = {}
    if fmt == "JPEG":
        save_kwargs = {"quality": quality, "optimize": True}
    elif fmt == "WEBP":
        save_kwargs = {"quality": quality, "method": 4}
    elif fmt == "PNG":
        save_kwargs = {"optimize": True}

    # Strip EXIF by not passing exif data to save
    if not strip_exif:
        exif_data = img.info.get("exif")
        if exif_data:
            save_kwargs["exif"] = exif_data

    try:
        img.save(output_path, format=fmt, **save_kwargs)
    except Exception as exc:
        logger.error("Failed to save compressed image: %s", exc)
        return None

    _write_compression_marker(output_path)
    return output_path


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
    """Compress all eligible media files in a folder.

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
        for fname in files:
            fpath = os.path.join(root, fname)
            ext = os.path.splitext(fname)[1].lower()

            # Skip already-compressed files
            if _is_already_compressed(fpath):
                stats["files_skipped"] += 1
                continue

            result = None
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
            except Exception as exc:
                logger.error("Error compressing %s: %s", fpath, exc)
                stats["errors"] += 1
                if callback:
                    callback(fname, "error", {"error": str(exc)})
                continue

            if result and os.path.isfile(result):
                file_stats = get_compression_stats(fpath, result)
                stats["files_processed"] += 1
                stats["original_size"] += file_stats["original_size"]
                stats["compressed_size"] += file_stats["compressed_size"]
                stats["space_saved"] += file_stats["original_size"] - file_stats["compressed_size"]
                if callback:
                    callback(fname, "compressed", file_stats)
            else:
                stats["errors"] += 1
                if callback:
                    callback(fname, "failed", {})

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


def _write_compression_marker(filepath: str):
    """Write a tiny sidecar file so we can skip already-compressed files."""
    marker = filepath + _COMPRESSED_MARKER
    try:
        with open(marker, "w") as f:
            f.write("")
    except OSError:
        pass


def _is_already_compressed(filepath: str) -> bool:
    """Check if a file has a compression marker sidecar."""
    return os.path.exists(filepath + _COMPRESSED_MARKER)
