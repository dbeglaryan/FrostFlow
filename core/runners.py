"""What each kind of job does.

A runner gets a Job, blocks until the work is done, and returns {"files": [paths]}.
It runs in the job's own thread. It reports progress with job.report() and never
calls a front end. To support stopping it sets job.on_stop, or calls job.check()
between steps.
"""

import asyncio
import json
import logging
import os
import re

from .compressor import discard, run_ffmpeg, temp_beside
from .config import Config
from .engine import SwarmEngine
from .jobs import JobStopped
from .media import base_opts, find_ffmpeg, format_opts, safe_filename, turbo_opts, ytdlp_run
from .media_files import MediaWorkdir
from .utils import get_category_folder, move_no_replace

log = logging.getLogger("frostflow.runners")


# ── Plain files ──

def run_direct(job):
    engine = asyncio.run(_download_file(job))
    result = {"files": [engine.filepath], "hash": engine.file_hash, "recorded": True}
    if engine.problem:
        result["warning"] = engine.problem
    return result


async def _download_file(job):
    args = job.args
    engine = SwarmEngine(job.url, args["dest"], args.get("connections"), job.id)
    engine._forced_filename = args.get("filename") or None
    engine._extra_headers = args.get("headers") or {}
    engine._proxy = args.get("proxy") or None
    engine.allow_web_page = bool(args.get("allow_web_page"))
    engine.problem = None
    job.on_stop = lambda how: engine.cancel() if how == "cancel" else engine.pause()
    job.check()  # a stop that came in before on_stop was set
    if await engine.execute(progress_callback=job.report) != "completed":
        raise JobStopped()
    category = get_category_folder(engine.filename) if args.get("categorise") else ""
    if category:
        try:
            await engine.move_to(os.path.join(args["dest"], category))
        except OSError as e:
            log.warning(f"Could not move {engine.filepath} into {category}: {e}")
            engine.problem = f"{engine.filename} was saved, but could not be moved into {category}"
    return engine


# ── yt-dlp ──

_VIDEO_ONLY = {
    "bestvideo+bestaudio/best": "bestvideo/best",
    "best": "bestvideo/best",
    "1080": "bestvideo[height<=1080]/best[height<=1080]",
    "720": "bestvideo[height<=720]/best[height<=720]",
    "480": "bestvideo[height<=480]/best[height<=480]",
}


def _eta(seconds):
    seconds = int(seconds or 0)
    if seconds <= 0:
        return "--:--"
    if seconds >= 3600:
        return f"{seconds // 3600}h {seconds % 3600 // 60}m"
    return f"{seconds // 60}m {seconds % 60}s" if seconds >= 60 else f"{seconds}s"


def _speed(bps):
    if bps > 1048576:
        return f"{bps / 1048576:.1f} MB/s"
    if bps > 1024:
        return f"{bps / 1024:.0f} KB/s"
    return f"{bps:.0f} B/s" if bps > 0 else "..."


def _hook(job, after):
    """yt-dlp progress hook: report, name the job, and honour a stop."""
    named = False

    def hook(d):
        nonlocal named
        if job.stop:
            from yt_dlp.utils import DownloadCancelled
            raise DownloadCancelled()  # the one error yt-dlp never retries
        info = d.get("info_dict") or {}
        if info.get("title") and (not named or job.args.get("playlist")):
            named, job.title = True, safe_filename(info["title"], info.get("ext"))
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            done, speed = d.get("downloaded_bytes") or 0, d.get("speed") or 0
            job.report(
                percent=round(min(done / total * 100, 100), 1) if total else 0,
                speed=speed, speed_formatted=_speed(speed), eta=d.get("eta"), eta_formatted=_eta(d.get("eta")),
                downloaded=done, file_size=int(total), filename=job.title,
                connections=Config().get("concurrent_fragments", 16) if d.get("fragment_count") else 1)
        elif d["status"] == "finished":
            job.report(percent=99, speed=0, speed_formatted=after, eta_formatted="", connections=0,
                       filename=job.title)
    return hook


def _workdir(job):
    """The job's private folder. It stays for an automatic retry and goes when the job ends."""
    job.work = job.work or MediaWorkdir(job.args["dest"], job.id)
    return job.work


def _run_ydl(job, opts, after="Merging streams...", suffix=""):
    """Run one yt-dlp download and move what it made to the user's folder."""
    work = _workdir(job)
    sort = bool(job.args.get("categorise"))
    opts = {**opts, **work.ydl_opts(suffix), "progress_hooks": [_hook(job, after)]}
    if job.args.get("headers"):
        opts["http_headers"] = dict(job.args["headers"])
    job.salvage = lambda: work.publish(sort) if work.finals and not work.keep else []
    saved = []
    if job.args.get("playlist"):
        # A playlist can hold hundreds of files, so move each one as soon as it is finished
        opts["noplaylist"] = False
        opts["post_hooks"] = [lambda path: saved.append(work.publish_one(path, sort))]
        job.salvage = lambda: saved
    job.check()
    ytdlp_run(opts, job.url)
    job.check()  # cancelled while ffmpeg was merging
    if job.args.get("playlist"):
        if not saved:
            raise RuntimeError("The download finished but no file was saved")
        return {"files": saved}
    return {"files": work.publish(sort)}


def run_video(job):
    args = job.args
    fmt, subs = args.get("format") or "best", args.get("subs") or {}
    job.report(percent=0, speed_formatted="Reading the page...", eta_formatted="", connections=0)
    opts = turbo_opts()
    if args.get("muted"):
        only = f"bestvideo[height<={fmt}]" if fmt.isdigit() else "bestvideo/best"
        opts["format"] = _VIDEO_ONLY.get(fmt, only)
        opts["postprocessor_args"] = {"ffmpeg": ["-an"]}  # strip audio
        return _run_ydl(job, opts, "Removing the sound...", "_muted")
    opts.update(format_opts(fmt))
    if subs.get("enabled"):
        opts.update(writesubtitles=True, writeautomaticsub=subs.get("auto", True),
                    subtitleslangs=[subs.get("lang", "en")], subtitlesformat="srt/vtt/best")
    return _run_ydl(job, opts)


def run_audio(job):
    codec = job.args.get("format") or "mp3"
    job.report(percent=0, speed_formatted="Reading the page...", eta_formatted="", connections=0)
    opts = {**turbo_opts(), "format": "bestaudio/best"}
    warning = None
    if find_ffmpeg() and find_ffmpeg("ffprobe"):
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": codec, "preferredquality": "192"}]
    else:
        warning = f"ffmpeg was not found, so the audio was not converted to {codec.upper()}"
        log.warning(warning)
    result = _run_ydl(job, opts, f"Converting to {codec.upper()}...")
    if warning:
        result["warning"] = warning
    return result


def run_transcript(job):
    """Download subtitles only, then convert to TXT or JSON if asked."""
    import yt_dlp

    lang, output = job.args.get("lang", "en"), job.args.get("output", "srt")
    work = _workdir(job)
    opts = {
        **base_opts(), "skip_download": True, "noplaylist": True,
        "writesubtitles": True, "writeautomaticsub": True,
        "subtitleslangs": [lang], "subtitlesformat": "srt/vtt/best", **work.ydl_opts(),
    }
    job.report(percent=0, speed_formatted="Reading the page...", eta_formatted="", connections=0)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(job.url, download=True)
    job.check()
    if not info:
        raise RuntimeError("Could not extract video info")

    subs = (info.get("requested_subtitles") or {}).values()
    path = next((s["filepath"] for s in subs if s.get("filepath") and os.path.exists(s["filepath"])), None)
    if not path:
        raise RuntimeError(f"No subtitle file found for language '{lang}'. "
                           "This video may not have subtitles available.")
    if output in _TRANSCRIPT_FORMATS:
        with open(path, encoding="utf-8") as f:
            text = _TRANSCRIPT_FORMATS[output](f.read())
        path = f"{os.path.splitext(path)[0]}.{output}"
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    return {"files": [work.publish_one(path, categorize=False)]}


def _transcript_text(srt):
    """Plain text: no numbers, times, tags or repeated lines."""
    lines = []
    for line in srt.splitlines():
        line = line.strip()
        if not line or re.match(r"^\d+$", line) or re.match(r"\d{2}:\d{2}:\d{2}", line):
            continue
        line = re.sub(r"<[^>]+>", "", line)
        if line and (not lines or lines[-1] != line):
            lines.append(line)
    return "\n".join(lines)


def _transcript_json(srt):
    entries = []
    for block in re.split(r"\n\n+", srt.strip()):
        # SRT blocks start with a number, VTT blocks with the times
        lines = block.strip().splitlines()
        for i, line in enumerate(lines[:2]):
            times = re.match(r"(\d{2}:\d{2}:\d{2}[.,]\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2}[.,]\d{3})", line)
            if times:
                text = re.sub(r"<[^>]+>", "", " ".join(lines[i + 1:])).strip()
                if text:
                    entries.append({"start": times[1].replace(",", "."), "end": times[2].replace(",", "."),
                                    "text": text})
                break
    return json.dumps(entries, indent=2, ensure_ascii=False)


_TRANSCRIPT_FORMATS = {"txt": _transcript_text, "json": _transcript_json}


# ── ffmpeg ──

# Target format -> ffmpeg arguments. Also the list of formats a front end may ask for.
CONVERT_ARGS = {
    "mp3": ["-vn", "-acodec", "libmp3lame", "-ab", "192k"],
    "m4a": ["-vn", "-acodec", "aac", "-ab", "192k"],
    "wav": ["-vn", "-acodec", "pcm_s16le"],
    "mp4": ["-c:v", "copy", "-c:a", "aac"],
    "mkv": ["-c:v", "copy", "-c:a", "copy"],
    "webm": ["-c:v", "libvpx-vp9", "-c:a", "libopus", "-crf", "30", "-b:v", "0"],
}


def run_convert(job):
    """job.url is the source file. It is kept, and nothing is replaced."""
    source, target = job.url, job.args["target"]
    wanted = f"{os.path.splitext(source)[0]}.{target}"
    tmp_path = temp_beside(wanted)
    job.report(percent=50, speed_formatted="Converting...", eta_formatted="", connections=0)

    def started(proc):
        job.on_stop = lambda how: proc.kill()
        if job.stop:
            proc.kill()
    try:
        run_ffmpeg(["-i", source, *CONVERT_ARGS[target], tmp_path], on_start=started)
        job.check()
        return {"files": [move_no_replace(tmp_path, os.path.dirname(wanted), os.path.basename(wanted))]}
    finally:
        discard(tmp_path)


RUNNERS = {
    "direct": run_direct,
    "video": run_video,
    "audio": run_audio,
    "transcript": run_transcript,
    "convert": run_convert,
}
