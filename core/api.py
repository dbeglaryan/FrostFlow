"""Frostflow Download Manager — Professional CLI & REST API.

CLI Commands:
    frostflow download URL          Download a single URL
    frostflow batch FILE            Download URLs from a text file
    frostflow scan URL              Scan webpage for resources
    frostflow crawl URL             Crawl website for pages
    frostflow playlist URL          Download YouTube playlist
    frostflow inspect URL           Probe URL and show headers/info
    frostflow curl "CURL_COMMAND"   Import and execute cURL command
    frostflow queue list            Show download queue
    frostflow history               Show/export download history
    frostflow server                Start REST API server
    frostflow config get KEY        Read config value
    frostflow config set KEY VALUE  Set config value
    frostflow version               Show version and system info
"""

import argparse
import asyncio
import csv
import hmac
import json
import logging
import math
import os
import platform
import secrets
import shlex
import ssl
import subprocess
import sys
import threading
import time
from collections import deque
from contextlib import nullcontext
from datetime import datetime
from urllib.parse import urljoin, urlparse, urlsplit

import aiohttp
from aiohttp import web
from rich import box
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
)
from rich.table import Table
from rich.tree import Tree

from .config import Config, CONFIG_PATH, WINDOW_SETTINGS, expand_path
from .curl_import import parse_curl, parse_headers
from .engine import ENGINE_HEADERS, DownloadError, PermanentDownloadError
from .extractors import extract_entries, is_video_site
from .jobs import JobService
from .scraper import ScanError, SiteCrawler, WebsiteScanner
from .state_manager import StateManager
from .utils import (auto_organize_path, build_subfolder_from_rule, compute_file_hash, format_size,
                    format_speed, redact_log_record, strip_login)

log = logging.getLogger("frostflow.api")

# ── Version ──
OMNI_VERSION = "3.0.0"

# ── Exit Codes ──
EXIT_SUCCESS = 0
EXIT_ERROR = 1
EXIT_PARSE_ERROR = 2
EXIT_FILE_ERROR = 3
EXIT_NETWORK_ERROR = 4
EXIT_AUTH_ERROR = 5

# ── Console ──
console = Console()
err_console = Console(stderr=True)


def _print_banner():
    """Print the Frostflow startup banner."""
    banner_text = (
        "[bold cyan] ███████╗██████╗  ██████╗ ███████╗████████╗███████╗██╗      ██████╗ ██╗    ██╗[/]\n"
        "[bold cyan] ██╔════╝██╔══██╗██╔═══██╗██╔════╝╚══██╔══╝██╔════╝██║     ██╔═══██╗██║    ██║[/]\n"
        "[bold cyan] █████╗  ██████╔╝██║   ██║███████╗   ██║   █████╗  ██║     ██║   ██║██║ █╗ ██║[/]\n"
        "[bold cyan] ██╔══╝  ██╔══██╗██║   ██║╚════██║   ██║   ██╔══╝  ██║     ██║   ██║██║███╗██║[/]\n"
        "[bold cyan] ██║     ██║  ██║╚██████╔╝███████║   ██║   ██║     ███████╗╚██████╔╝╚███╔███╔╝[/]\n"
        "[bold cyan] ╚═╝     ╚═╝  ╚═╝ ╚═════╝ ╚══════╝   ╚═╝   ╚═╝     ╚══════╝ ╚═════╝  ╚══╝╚══╝ [/]\n"
        "[dim]Universal Download Engine[/]"
    )
    console.print(Panel(banner_text, border_style="cyan", padding=(0, 2)))


# ── Output ──

_out_lock = threading.RLock()  # jobs report from their own threads


def _setup_output():
    """Make redirected and piped output work and arrive at once.

    Without this, Windows encodes a file or pipe with the ANSI code page, which
    cannot hold the banner or many file names, and Python holds text back until
    the buffer is full. A live console is left alone.
    """
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure") and not stream.isatty():
            stream.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)


def _emit(event: dict):
    """Write one JSON line. A number JSON cannot hold (inf, nan) becomes null."""
    line = json.dumps({
        k: None if isinstance(v, float) and not math.isfinite(v) else v
        for k, v in event.items()
    })
    with _out_lock:
        print(line)


def _json_progress():
    """Progress callback for --json. Unknown values are null, never a stand-in."""
    last = 0.0

    def on_progress(data):
        nonlocal last
        now = time.time()
        if data.get("error") or now - last < 0.3:
            return  # the caller writes one error event at the end
        last = now
        size = data.get("file_size") or None
        _emit({
            "event": "progress",
            "download_id": data["download_id"],
            "status": "downloading",
            "percent": round(data.get("percent") or 0, 1) if size else None,
            "speed": data.get("speed", 0),
            "eta": data.get("eta") or None,
            "downloaded": data.get("downloaded"),
            "file_size": size,
        })
    return on_progress


def _bars(width=40):
    return Progress(
        SpinnerColumn(),
        TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
        BarColumn(bar_width=width),
        TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
        TransferSpeedColumn(),
        DownloadColumn(),
        TimeRemainingColumn(),
        console=console,
        transient=False,
    )


def _bar_progress(progress, task):
    """Progress callback that moves one bar."""
    def on_progress(data):
        size = data.get("file_size") or None
        progress.update(task, total=size, completed=data.get("downloaded", 0))
        if data.get("filename"):
            progress.update(task, filename=escape(os.path.basename(data["filename"])[:50]))
    return on_progress


def _short_name(url, filename=None):
    return escape((filename or os.path.basename(urlparse(url).path) or "download")[:50])


# ── Jobs ──

_service = None


def _jobs(limit=None) -> JobService:
    """The one job service of this process. limit: jobs at once, if not from the settings."""
    global _service
    if _service is None:
        _service = JobService(limit=(lambda: limit) if limit else None)
    return _service


def _close_jobs():
    """Save unfinished jobs, so the same command can continue them."""
    global _service
    if _service is not None:
        _service.shutdown(timeout=15)
        _service = None


# yt-dlp sends extra headers to every server it contacts. It limits only Cookie to the site.
_VIDEO_HEADERS = {"cookie", "user-agent", "referer", "accept-language"}


def _submit(url, dest, on_progress=None, filename=None, headers=None, connections=None, quality=None,
            media=False, proxy=None, allow_web_page=False):
    """Queue one download. Video pages go to yt-dlp, everything else to the engine.

    The command line and the REST server never read a browser's cookies.
    """
    args = {"dest": dest, "headers": headers or {}, "proxy": proxy}
    if not (media or is_video_site(url)):
        return _jobs().submit("direct", url, {
            **args, "filename": filename, "connections": connections, "allow_web_page": allow_web_page,
        }, on_progress=on_progress)
    if quality == "audio":
        return _jobs().submit("audio", url, {**args, "format": "mp3"}, on_progress=on_progress)
    playlist = not media and "playlist" in url.lower()
    return _jobs().submit("video", url, {**args, "format": quality or "best", "playlist": playlist},
                          on_progress=on_progress)


def _wait(job):
    """Block until the job has ended. Returns it, or raises what went wrong."""
    while not job.done.wait(0.2):
        pass  # short waits, so that Ctrl+C is seen
    if job.status != "completed":
        raise job.failure or DownloadError(job.error or f"Download {job.status}")
    return job


def _check_headers(url, headers):
    """Refuse what cannot be sent safely, and name what will not be sent. Names only, never values."""
    if is_video_site(url):
        unsafe = [k for k in headers if k.lower() not in _VIDEO_HEADERS]
        if unsafe:
            raise ValueError("These headers cannot be used with a video site: " + ", ".join(unsafe))
    dropped = [k for k in headers if k.lower() in ENGINE_HEADERS]
    if dropped:
        err_console.print("FrostFlow sets these headers itself, so yours were ignored: " + ", ".join(dropped),
                          markup=False)


def _done_event(job, **more):
    r = job.result
    event = {"event": "complete", "download_id": job.id, **more, "filename": r["filename"], "file": r["filepath"],
             "size": r["size"], "hash": r.get("hash"), "duration": round(r["duration"], 2)}
    if len(r["files"]) > 1:
        event["files"] = r["files"]
    return event


# ── Reading what the user typed ──

def _parse_batch(filepath: str):
    """Read a batch file. Returns (items, bad) where bad is [(line number, reason)].

    A line is a URL, then an optional --filename NAME. Shell quoting applies to
    the name only, because ' and \\ are normal characters in a URL.
    """
    with open(filepath, "rb") as f:
        raw = f.read()
    # PowerShell 5.1 writes UTF-16 with ">", Notepad may add a UTF-8 BOM
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig")

    items, bad = [], []
    for number, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line[0] in ('"', "'") and line.find(line[0], 1) > 0:
            url, _, rest = line[1:].partition(line[0])
        else:
            url, *tail = line.split(None, 1)
            rest = tail[0] if tail else ""
        filename = None
        if rest.lstrip().startswith("-"):
            try:
                parts = shlex.split(rest)
                if parts[0] not in ("--filename", "-f") or len(parts) != 2:
                    raise ValueError("expected URL --filename NAME")
                filename = parts[1]
            except ValueError as e:
                bad.append((number, str(e)))
                continue
        items.append({"url": url, "filename": filename})
    return items, bad


def _parse_selection(text: str, count: int):
    """Turn "1,3-5" into a set of item numbers. Raises ValueError if nothing is left."""
    wanted = set()
    for part in text.split(","):
        first, dash, last = part.strip().partition("-")
        try:
            a = int(first)
            b = int(last) if dash else a
        except ValueError:
            raise ValueError(f"'{part.strip()}' is not a number or a range like 2-5") from None
        if b < a:
            raise ValueError(f"The range {a}-{b} is reversed")
        wanted.update(range(max(a, 1), min(b, count) + 1))
    if not wanted:
        raise ValueError(f"Nothing matches '{text}'. The playlist has {count} items")
    return wanted


def _run_hook(cmd_template: str, context: dict, to_stderr: bool = False):
    """Run a scripting hook command with placeholder substitution.

    With --json, stdout is for JSON lines only, so the hook writes to stderr.
    """
    if not cmd_template:
        return
    cmd = cmd_template
    # Sanitize all placeholder values to prevent command injection
    for key, val in context.items():
        cmd = cmd.replace(f"{{{key}}}", shlex.quote(str(val)))

    env = os.environ.copy()
    for key in ("file", "url", "hash", "size", "speed"):
        env[f"OMNI_{key.upper()}"] = str(context.get(key, ""))

    try:
        subprocess.run(shlex.split(cmd), env=env, timeout=60, stdout=2 if to_stderr else None)
    except Exception as e:
        err_console.print(f"Hook command failed: {e}", markup=False)


def _error_panel(title: str, message: str, exit_code: int = EXIT_ERROR) -> int:
    """Print a rich error panel and return exit code."""
    err_console.print(Panel(
        f"[red]{escape(message)}[/]",
        title=f"[bold red]{title}[/]",
        border_style="red",
        padding=(0, 1),
    ))
    return exit_code


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI COMMANDS
# ═══════════════════════════════════════════════════════════════════════════════


def _cli_download(args) -> int:
    """CLI: download a single URL."""
    cfg = Config().load()
    dest = args.output or cfg.get("download_dir")
    connections = args.connections or cfg.get("max_connections_per_download", 32)
    url = args.url
    is_json, is_quiet = args.json, args.quiet
    try:
        headers = parse_headers(args.headers)
        _check_headers(url, headers)
        if args.format and not is_video_site(url):
            raise ValueError("--format only works for video sites.")
        if args.filename and is_video_site(url):
            raise ValueError("--filename does not work for video sites. The file is named after the video.")
    except ValueError as e:
        return _error_panel("Invalid Option", str(e), EXIT_PARSE_ERROR)

    if not is_quiet and not is_json:
        _print_banner()
        console.print(f"\n[bold]Downloading:[/] {escape(strip_login(url))}")
        console.print(f"[dim]Destination:[/] {escape(dest)}")
        console.print(f"[dim]Connections:[/] {connections}\n")

    options = dict(filename=args.filename, headers=headers, connections=connections, quality=args.format,
                   allow_web_page=args.allow_web_page)
    started, job = time.time(), None
    hook = {"file": "", "filename": "", "url": strip_login(url), "hash": "", "size": 0, "speed": 0}
    try:
        if is_json:
            with _out_lock:  # the start event comes before the first progress event
                job = _submit(url, dest, _json_progress(), **options)
                _emit({"event": "start", "url": job.shown_url, "download_id": job.id})
            _wait(job)
            if job.kind == "direct" and not job.result.get("hash"):  # checksums are turned off
                job.result["hash"] = compute_file_hash(job.result["filepath"])
            _emit(_done_event(job))
        elif is_quiet:
            job = _wait(_submit(url, dest, **options))
        else:
            with _bars() as progress:
                task = progress.add_task("download", total=None, filename=_short_name(url, args.filename))
                job = _wait(_submit(url, dest, _bar_progress(progress, task), **options))
                size = job.result["size"]
                progress.update(task, total=size or 1, completed=size or 1, filename=escape(job.result["filename"][:50]))
            _print_summary(job.result)
    except KeyboardInterrupt:
        if not is_quiet and not is_json:
            console.print("\n[yellow]Stopped. Run the same command again to continue.[/]")
        return EXIT_ERROR
    except Exception as e:
        reason = strip_login(str(e))
        if is_json:
            _emit({"event": "error", "download_id": job.id if job else None, "error": reason})
        else:
            _error_panel("Download Failed", reason)
        _run_hook(args.on_error, {**hook, "duration": round(time.time() - started, 2)}, to_stderr=is_json)
        return EXIT_NETWORK_ERROR if isinstance(e, PermanentDownloadError) else EXIT_ERROR

    r = job.result
    _run_hook(args.on_complete, {
        **hook, "file": r["filepath"], "filename": r["filename"], "hash": r.get("hash") or "", "size": r["size"],
        "speed": int(r["size"] / max(r["duration"], 0.001)), "duration": round(r["duration"], 2),
    }, to_stderr=is_json)
    return EXIT_SUCCESS


def _print_summary(result):
    console.print()
    summary = Table(show_header=False, box=box.SIMPLE, padding=(0, 1))
    summary.add_column(style="bold")
    summary.add_column(overflow="fold")
    summary.add_row("File", escape(result["filename"]))
    summary.add_row("Path", escape(result["filepath"]))
    summary.add_row("Size", format_size(result["size"]))
    summary.add_row("Time", f"{result['duration']:.1f}s")
    summary.add_row("Avg Speed", format_speed(result["size"] / max(result["duration"], 0.001)))
    if result.get("hash"):
        summary.add_row("SHA-256", result["hash"])
    if result.get("warning"):
        summary.add_row("Note", escape(result["warning"]))
    console.print(Panel(summary, title="[bold green]Download Complete[/]", border_style="green", padding=(0, 1)))


def _cli_batch(args) -> int:
    """CLI: batch download URLs from a file."""
    filepath = args.file
    if not os.path.isfile(filepath):
        return _error_panel("File Not Found", f"Batch file not found: {filepath}", EXIT_FILE_ERROR)

    cfg = Config().load()
    dest = args.output or cfg.get("download_dir")
    connections = args.connections or cfg.get("max_connections_per_download", 32)
    parallel = max(1, args.parallel or 3)
    is_json, is_quiet = args.json, args.quiet

    try:
        urls, bad_lines = _parse_batch(filepath)
    except (OSError, UnicodeError) as e:
        return _error_panel("Unreadable Batch File", f"{filepath}: {e}", EXIT_FILE_ERROR)
    for number, reason in bad_lines:
        err_console.print(f"Line {number} of {filepath} skipped: {reason}", markup=False)
    total = len(urls) + len(bad_lines)
    if not total:
        return _error_panel("Empty Batch", "No valid URLs found in batch file.", EXIT_FILE_ERROR)

    show_bars = not is_quiet and not is_json
    if show_bars:
        _print_banner()
        console.print(f"\n[bold]Batch Download:[/] {len(urls)} URLs from {escape(filepath)}")
        console.print(f"[dim]Parallel:[/] {parallel}  [dim]Connections/file:[/] {connections}\n")
    if is_json:
        _emit({"event": "batch_start", "total": total})
        for number, reason in bad_lines:
            _emit({"event": "error", "line": number, "error": reason})

    results = {"completed": 0, "failed": len(bad_lines)}
    waiting = deque(enumerate(urls))
    live = []  # (index, item, job, bar)
    _jobs(limit=parallel)

    def start(progress):
        index, item = waiting.popleft()
        url = item["url"]
        folder = os.path.join(dest, auto_organize_path(url)) if args.organize else dest
        options = dict(filename=item["filename"], connections=connections)
        if is_json:
            with _out_lock:
                job = _submit(url, folder, **options)
                _emit({"event": "start", "url": job.shown_url, "download_id": job.id, "index": index})
            return index, item, job, None
        if not progress:
            return index, item, _submit(url, folder, **options), None
        task = progress.add_task(f"dl_{index}", total=None, filename=_short_name(url, item["filename"]))
        return index, item, _submit(url, folder, _bar_progress(progress, task), **options), task

    def finish(entry, progress):
        index, item, job, task = entry
        try:
            _wait(job)
            results["completed"] += 1
            if is_json:
                _emit(_done_event(job, index=index))
            elif progress:
                size = job.result["size"] or 1
                progress.update(task, total=size, completed=size)
        except Exception as e:
            results["failed"] += 1
            if is_json:
                _emit({"event": "error", "download_id": job.id, "index": index, "error": strip_login(str(e))})
            else:
                err_console.print(f"Failed: {job.shown_url}: {strip_login(str(e))}", markup=False)
                if progress:
                    progress.update(task, filename="[red]FAILED[/]")

    try:
        with _bars(30) if show_bars else nullcontext() as progress:
            overall = progress.add_task("overall", total=len(urls), filename="") if progress else None
            while waiting or live:
                while waiting and len(live) < parallel:
                    live.append(start(progress))
                ended = [entry for entry in live if entry[2].done.is_set()]
                for entry in ended:
                    live.remove(entry)
                    finish(entry, progress)
                if progress:
                    done = len(urls) - len(waiting) - len(live)
                    progress.update(overall, completed=done, filename=f"Batch: {done}/{len(urls)} complete")
                if not ended:
                    time.sleep(0.03)
    except KeyboardInterrupt:
        if show_bars:
            console.print("\n[yellow]Stopped. Run the same command again to continue.[/]")
        return EXIT_ERROR

    if is_json:
        _emit({"event": "batch_complete", **results})
    elif show_bars:
        console.print()
        summary = Table(show_header=False, box=box.SIMPLE)
        summary.add_column(style="bold")
        summary.add_column()
        summary.add_row("Total", str(total))
        summary.add_row("[green]Completed[/]", str(results["completed"]))
        summary.add_row("[red]Failed[/]", str(results["failed"]))
        console.print(Panel(summary, title="[bold]Batch Summary[/]", border_style="cyan"))
    return EXIT_SUCCESS if results["failed"] == 0 else EXIT_ERROR


def _cli_scan(args) -> int:
    """CLI: scan a website for downloadable resources."""
    url, is_json = args.url, args.json

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Scanning:[/] {escape(strip_login(url))}\n")
    try:
        with console.status("[bold cyan]Scanning page for resources...[/]") if not is_json else nullcontext():
            resources = asyncio.run(WebsiteScanner(url).scan())
        resources = _filter_resources(resources, args.filter, args.limit)
        if not is_json:
            _print_resources(resources)
        failed = 0
        if args.download and resources:
            dest = args.output or Config().load().get("download_dir")
            if not is_json:
                console.print(f"\n[bold]Downloading {len(resources)} resources to {escape(dest)}...[/]\n")
            jobs = [(r, _submit(r["url"], dest)) for r in resources]
            for r, job in jobs:
                try:
                    done = _wait(job).result
                    r["download"] = {"status": "complete", "file": done["filepath"], "size": done["size"]}
                except Exception as e:
                    failed += 1
                    r["download"] = {"status": "error", "error": strip_login(str(e))}
                if not is_json:
                    console.print(f"  OK {r['filename']}" if "file" in r["download"]
                                  else f"  FAIL {r['filename']}: {r['download']['error']}", markup=False)
    except KeyboardInterrupt:
        err_console.print("Scan cancelled.")
        return EXIT_ERROR
    except ScanError as e:
        return _error_panel("Scan Error", str(e), EXIT_NETWORK_ERROR)
    if is_json:
        print(json.dumps(resources, indent=2))
    return EXIT_ERROR if failed else EXIT_SUCCESS


# --filter name -> category names of the scanner
_FILTERS = {"images": "image", "videos": "video", "audio": "audio", "documents": "document", "archives": "archive"}


def _filter_resources(resources, wanted, limit):
    if wanted in _FILTERS:
        resources = [r for r in resources if r.get("category") == _FILTERS[wanted]]
    return resources[:limit] if limit and limit > 0 else resources


def _print_resources(resources):
    if not resources:
        console.print("[yellow]No resources found.[/]")
        return
    table = Table(title=f"Found {len(resources)} Resources", box=box.ROUNDED)
    table.add_column("#", style="dim", width=4)
    table.add_column("Type", style="cyan", width=10)
    table.add_column("Filename", style="bold")
    table.add_column("Size", justify="right")
    table.add_column("URL", style="dim", max_width=60, overflow="ellipsis")
    for i, r in enumerate(resources, 1):
        table.add_row(str(i), r.get("category", "other"), escape(r.get("filename", "?")[:50]),
                      r.get("size_formatted", "?"), escape(r.get("url", "")[:60]))
    console.print(table)


def _cli_crawl(args) -> int:
    """CLI: crawl a website for pages."""
    url, is_json = args.url, args.json

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Crawling:[/] {escape(strip_login(url))}")
        console.print(f"[dim]Max depth:[/] {args.depth}  [dim]Max pages:[/] {args.max_pages}\n")

    async def _run():
        crawler = SiteCrawler(url, max_depth=args.depth, max_pages=args.max_pages)
        if is_json:
            pages = await crawler.crawl()
        else:
            with console.status("[bold cyan]Crawling...[/]") as status:
                def on_progress(data):
                    status.update(f"[bold cyan]Crawling... {data.get('pages_found', 0)} pages found, "
                                  f"{data.get('queue_size', 0)} in queue[/]")
                pages = await crawler.crawl(progress_callback=on_progress)
            if crawler.robots_skipped:
                console.print(f"[yellow]Skipped {crawler.robots_skipped} links that robots.txt does not allow.[/]")
            _print_site_map(url, pages)

        failed = 0
        if args.scan:
            if not is_json:
                console.print(f"\n[bold]Scanning {len(pages)} discovered pages...[/]")
            for p in pages:
                try:
                    p["resources"] = await WebsiteScanner(p["url"]).scan()
                    text = f"{len(p['resources'])} resources"
                except Exception as e:  # one bad page must not lose the crawl
                    p["resources"], p["scan_error"] = [], str(e) or type(e).__name__
                    text, failed = f"failed, {p['scan_error']}", failed + 1
                if not is_json:
                    console.print(f"  {p['url']}: {text}", markup=False)
        if is_json:
            print(json.dumps(pages, indent=2))
        return EXIT_ERROR if failed else EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        err_console.print("Crawl cancelled.")
        return EXIT_ERROR
    except ScanError as e:
        return _error_panel("Crawl Error", str(e), EXIT_NETWORK_ERROR)


def _print_site_map(url, pages):
    tree = Tree(f"[bold cyan]{escape(strip_login(url))}[/]")
    for p in sorted(pages, key=lambda p: p.get("depth", 0)):
        title = escape((p.get("title") or p.get("url", "?"))[:60])
        style = "bold" if p.get("depth", 0) == 0 else "blue"
        tree.add(f"{'  ' * p.get('depth', 0)}[{style}]{title}[/] [dim]({p.get('resource_hints', 0)} resources)[/]")
    console.print(Panel(tree, title=f"[bold]Site Map: {len(pages)} pages[/]", border_style="cyan"))


def _cli_playlist(args) -> int:
    """CLI: download YouTube playlist."""
    url, is_json = args.url, args.json
    quality = "audio" if args.audio_only else args.quality
    dest = args.output or Config().load().get("download_dir")

    def fail(title, reason, code):
        if is_json:
            _emit({"event": "error", "error": reason})
        return _error_panel(title, reason, code)

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Playlist:[/] {escape(url)}")
        console.print(f"[dim]Quality:[/] {quality}  [dim]Destination:[/] {escape(dest)}\n")
    try:
        with console.status("[bold cyan]Extracting playlist info...[/]") if not is_json else nullcontext():
            entries = extract_entries(url, quality)
    except KeyboardInterrupt:
        return EXIT_ERROR
    except Exception as e:
        return fail("Playlist Error", str(e), EXIT_ERROR)
    if not entries:
        return fail("Playlist Error", "This playlist has no videos.", EXIT_ERROR)
    if args.select:
        try:
            wanted = _parse_selection(args.select, len(entries))
        except ValueError as e:
            return fail("Invalid Selection", str(e), EXIT_PARSE_ERROR)
        entries = [e for i, e in enumerate(entries, 1) if i in wanted]

    if is_json:
        _emit({"event": "playlist_info", "count": len(entries), "entries": entries})
    else:
        table = Table(title=f"Playlist: {len(entries)} videos", box=box.ROUNDED)
        table.add_column("#", style="dim", width=4)
        table.add_column("Title", style="bold")
        table.add_column("Duration", justify="right", style="cyan")
        for i, e in enumerate(entries, 1):
            dur = e.get("duration")
            table.add_row(str(i), escape(e["title"][:50]), f"{int(dur // 60)}:{int(dur % 60):02d}" if dur else "?")
        console.print(table)
        console.print()

    completed = failed = 0
    try:
        with _bars(30) if not is_json else nullcontext() as progress:
            for i, entry in enumerate(entries, 1):
                title, job = entry["title"][:40], None
                try:
                    if not entry.get("url"):
                        raise DownloadError("This entry has no URL")
                    if is_json:
                        _emit({"event": "start", "index": i, "title": title})
                        job = _wait(_submit(entry["url"], dest, quality=quality, media=True))
                        _emit(_done_event(job, index=i))
                    else:
                        task = progress.add_task(f"v_{i}", total=None, filename=escape(f"[{i}/{len(entries)}] {title}"))
                        job = _submit(entry["url"], dest, _bar_progress(progress, task), quality=quality, media=True)
                        size = _wait(job).result["size"] or 1
                        progress.update(task, total=size, completed=size)
                    completed += 1
                except Exception as e:
                    failed += 1
                    if is_json:
                        _emit({"event": "error", "index": i, "error": str(e)})
                    else:
                        err_console.print(f"Failed: {title}: {e}", markup=False)
    except KeyboardInterrupt:
        err_console.print("Playlist download cancelled.")
        return EXIT_ERROR

    if not is_json:
        console.print(Panel(
            f"[green]Completed: {completed}[/]  [red]Failed: {failed}[/]",
            title="[bold]Playlist Summary[/]",
            border_style="cyan",
        ))
    return EXIT_SUCCESS if failed == 0 else EXIT_ERROR


def _cli_inspect(args) -> int:
    """CLI: inspect a URL with HEAD request."""
    url = args.url

    _print_banner()
    console.print(f"\n[bold]Inspecting:[/] {escape(strip_login(url))}\n")

    async def _run():
        redirect_chain = []
        final_url = url

        async with aiohttp.ClientSession() as session:
            # Follow redirects manually to capture chain
            current_url = url
            for _ in range(20):
                try:
                    async with session.head(current_url, allow_redirects=False, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                        status = resp.status
                        headers = dict(resp.headers)

                        if 300 <= status < 400 and "Location" in headers:
                            redirect_chain.append({
                                "url": current_url,
                                "status": status,
                                "location": headers["Location"],
                            })
                            current_url = headers["Location"]
                            if not current_url.startswith("http"):
                                current_url = urljoin(redirect_chain[-1]["url"], current_url)
                            continue

                        final_url = current_url
                        break
                except Exception as e:
                    return _error_panel("Connection Error", str(e), EXIT_NETWORK_ERROR)

            # Final HEAD request with full info
            try:
                async with session.head(final_url, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                    status = resp.status
                    reason = resp.reason
                    headers = dict(resp.headers)
            except Exception as e:
                return _error_panel("Connection Error", str(e), EXIT_NETWORK_ERROR)

        # Status panel
        status_color = "green" if 200 <= status < 300 else "yellow" if 300 <= status < 400 else "red"
        console.print(Panel(
            f"[bold {status_color}]{status} {reason}[/]  [dim]{escape(strip_login(final_url))}[/]",
            title="[bold]Response Status[/]",
            border_style=status_color,
        ))

        # Redirect chain
        if redirect_chain:
            console.print()
            chain_table = Table(title="Redirect Chain", box=box.ROUNDED)
            chain_table.add_column("#", style="dim", width=3)
            chain_table.add_column("Status", width=6)
            chain_table.add_column("URL", overflow="fold")
            for i, r in enumerate(redirect_chain, 1):
                chain_table.add_row(str(i), str(r["status"]), r["url"])
            chain_table.add_row(str(len(redirect_chain) + 1), f"[green]{status}[/]", final_url)
            console.print(chain_table)

        # Headers table
        console.print()
        header_table = Table(title="Response Headers", box=box.ROUNDED)
        header_table.add_column("Header", style="cyan", width=30)
        header_table.add_column("Value", overflow="fold")

        for key, val in sorted(headers.items()):
            header_table.add_row(escape(key), escape(val))
        console.print(header_table)

        # Key info summary
        console.print()
        info_table = Table(show_header=False, box=box.SIMPLE, title="Summary")
        info_table.add_column(style="bold", width=20)
        info_table.add_column()

        content_type = headers.get("Content-Type", "unknown")
        content_length = headers.get("Content-Length")
        accept_ranges = headers.get("Accept-Ranges", "none")
        server = headers.get("Server", "unknown")

        info_table.add_row("Content-Type", content_type)
        if content_length:
            info_table.add_row("Content-Length", f"{format_size(int(content_length))} ({content_length} bytes)")
        info_table.add_row("Resume Support", "[green]Yes[/]" if accept_ranges.lower() == "bytes" else "[red]No[/]")
        info_table.add_row("Server", server)

        # SSL info
        parsed = urlparse(final_url)
        if parsed.scheme == "https":
            try:
                ctx = ssl.create_default_context()
                with ctx.wrap_socket(
                    __import__("socket").socket(), server_hostname=parsed.hostname
                ) as s:
                    s.settimeout(5)
                    s.connect((parsed.hostname, parsed.port or 443))
                    cert = s.getpeercert()
                    subject = dict(x[0] for x in cert.get("subject", ()))
                    issuer = dict(x[0] for x in cert.get("issuer", ()))
                    info_table.add_row("SSL Subject", subject.get("commonName", "?"))
                    info_table.add_row("SSL Issuer", issuer.get("organizationName", "?"))
                    info_table.add_row("SSL Expires", cert.get("notAfter", "?"))
            except Exception:
                info_table.add_row("SSL", "[yellow]Could not retrieve certificate info[/]")

        console.print(info_table)
        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Inspect Error", str(e))


def _cli_curl(args) -> int:
    """CLI: parse and execute a cURL command."""
    try:
        request = parse_curl(args.curl_command)
        _check_headers(request.url, request.headers)
    except ValueError as e:
        return _error_panel("Parse Error", str(e), EXIT_PARSE_ERROR)
    if request.ignored:
        err_console.print("These cURL options are not supported and were ignored: " + " ".join(request.ignored),
                          markup=False)

    _print_banner()
    console.print(f"\n[bold]cURL Import:[/] {escape(strip_login(request.url))}")
    if request.headers:
        console.print(f"[dim]Headers:[/] {len(request.headers)} custom headers")
    if request.proxy:
        console.print("[dim]Proxy:[/] yes")
    console.print()

    cfg = Config().load()
    folder, name = os.path.split(request.output or "")
    dest = expand_path(folder) if folder else cfg.get("download_dir")
    try:
        with _bars() as progress:
            task = progress.add_task("curl", total=None, filename=_short_name(request.url, name))
            job = _wait(_submit(request.url, dest, _bar_progress(progress, task), filename=name or None,
                                headers=request.headers, proxy=request.proxy,
                                connections=cfg.get("max_connections_per_download", 32)))
    except KeyboardInterrupt:
        console.print("\n[yellow]Stopped.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Download Error", strip_login(str(e)),
                            EXIT_NETWORK_ERROR if isinstance(e, PermanentDownloadError) else EXIT_ERROR)
    _print_summary(job.result)
    return EXIT_SUCCESS


def _cli_queue(args) -> int:
    """CLI: show everything that is waiting, running or finished."""
    state = StateManager()
    downloads = asyncio.run(state.get_all_downloads())
    known = {d["id"] for d in downloads}
    waiting = [{**j, "filename": j["title"]} for j in state.load_jobs() if j["id"] not in known]
    downloads = waiting + downloads
    if not downloads:
        console.print("[dim]No downloads in queue.[/]")
        return EXIT_SUCCESS

    table = Table(title="Download Queue", box=box.ROUNDED)
    table.add_column("ID", style="dim", width=16)
    table.add_column("Status", width=12)
    table.add_column("Filename", style="bold")
    table.add_column("Size", justify="right")
    table.add_column("Progress", justify="right")
    table.add_column("URL", style="dim", max_width=40, overflow="ellipsis")
    colors = {"completed": "green", "downloading": "cyan", "running": "cyan", "paused": "yellow",
              "interrupted": "yellow", "error": "red", "failed": "red"}
    for dl in downloads:
        size, done = dl.get("file_size") or 0, dl.get("downloaded_bytes") or 0
        table.add_row(dl["id"][:16], f"[{colors.get(dl['status'], 'white')}]{dl['status']}[/]",
                      escape(dl["filename"][:30]), format_size(size) if size else "?",
                      f"{done / size * 100:.1f}%" if size else "?", escape(dl["url"][:40]))
    console.print(table)
    return EXIT_SUCCESS


def _cli_history(args) -> int:
    """CLI: show download history."""
    last_n = args.last
    export_format = getattr(args, "export", None)
    export_output = getattr(args, "export_output", None)

    if last_n is None:
        last_n = -1 if export_format else 20  # SQLite reads LIMIT -1 as "all"

    async def _run():
        history = StateManager().get_history_sync(last_n)

        if not history and not export_format:
            console.print("[dim]No download history.[/]")
            return EXIT_SUCCESS

        # Export
        if export_format:
            output_path = export_output or f"frostflow_history.{export_format}"
            if export_format == "json":
                with open(output_path, "w", encoding="utf-8") as f:
                    json.dump(history, f, indent=2)
            elif export_format == "csv":
                with open(output_path, "w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=["url", "filename", "file_size", "duration", "avg_speed", "completed_at"],
                                            extrasaction="ignore")  # rows also hold the id
                    writer.writeheader()
                    writer.writerows(history)
            console.print(f"[green]Exported {len(history)} records to {escape(output_path)}[/]")
            return EXIT_SUCCESS

        # Display table
        table = Table(title=f"Download History (last {len(history)})", box=box.ROUNDED)
        table.add_column("#", style="dim", width=4)
        table.add_column("Filename", style="bold")
        table.add_column("Size", justify="right")
        table.add_column("Speed", justify="right", style="cyan")
        table.add_column("Duration", justify="right")
        table.add_column("Date", style="dim")

        for i, h in enumerate(history, 1):
            size = format_size(h.get("file_size", 0))
            speed = format_speed(h.get("avg_speed", 0))
            dur = h.get("duration", 0)
            dur_str = f"{dur:.1f}s" if dur else "?"
            completed = h.get("completed_at")
            date_str = datetime.fromtimestamp(completed).strftime("%Y-%m-%d %H:%M") if completed else "?"
            table.add_row(str(i), escape(h.get("filename", "?")[:40]), size, speed, dur_str, date_str)

        console.print(table)
        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except Exception as e:
        return _error_panel("History Error", str(e))


def _cli_config(args) -> int:
    """CLI: get/set config values."""
    action = args.config_action
    key = args.key

    cfg = Config().load()

    if action == "get":
        val = cfg.get(key)
        if val is None:
            console.print(f"[yellow]Key not found:[/] {key}")
            return EXIT_ERROR
        console.print(f"[bold]{key}[/] = {escape(json.dumps(val))}")
        return EXIT_SUCCESS

    elif action == "set":
        value = args.value
        if value is None:
            return _error_panel("Missing Value", "Provide a value to set.", EXIT_PARSE_ERROR)

        # Try to parse as JSON for typed values (numbers, bools, etc.)
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            parsed = value

        check = WINDOW_SETTINGS.get(key)
        if check and not check(expand_path(parsed) if key == "download_dir" else parsed):
            return _error_panel("Invalid Value", f"{value} is not a valid value for {key}.", EXIT_PARSE_ERROR)
        cfg.set(key, parsed)
        cfg.save()
        console.print(f"[green]Set[/] [bold]{key}[/] = {escape(json.dumps(cfg.get(key)))}")
        console.print(f"[dim]Config saved to {CONFIG_PATH}[/]")
        return EXIT_SUCCESS

    return EXIT_PARSE_ERROR


def _cli_version(args) -> int:
    """CLI: show version and system info."""
    table = Table(show_header=False, box=box.SIMPLE, title="Frostflow — Universal Download Engine")
    table.add_column(style="bold", width=18)
    table.add_column()

    table.add_row("Frostflow Version", OMNI_VERSION)
    table.add_row("Python", platform.python_version())

    # yt-dlp version
    try:
        import yt_dlp
        table.add_row("yt-dlp", yt_dlp.version.__version__)
    except ImportError:
        table.add_row("yt-dlp", "[dim]not installed[/]")

    # ffmpeg
    try:
        result = subprocess.run(
            ["ffmpeg", "-version"], capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            ver_line = result.stdout.split("\n")[0]
            table.add_row("ffmpeg", ver_line.split("version ")[-1].split(" ")[0] if "version" in ver_line else "installed")
        else:
            table.add_row("ffmpeg", "[dim]not found[/]")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        table.add_row("ffmpeg", "[dim]not found[/]")

    # aria2c
    try:
        result = subprocess.run(
            ["aria2c", "--version"], capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            ver_line = result.stdout.split("\n")[0]
            table.add_row("aria2c", ver_line.replace("aria2 version ", ""))
        else:
            table.add_row("aria2c", "[dim]not found[/]")
    except (FileNotFoundError, subprocess.TimeoutExpired):
        table.add_row("aria2c", "[dim]not found[/]")

    table.add_row("OS", f"{platform.system()} {platform.release()} ({platform.machine()})")
    table.add_row("Config", CONFIG_PATH)

    console.print(Panel(table, border_style="cyan"))
    return EXIT_SUCCESS


def _cli_server(args) -> int:
    """CLI: start REST API server."""
    host = args.host
    port = args.port

    _print_banner()
    console.print(f"\n[bold]Starting REST API server[/]")
    console.print(f"[dim]Host:[/] {host}  [dim]Port:[/] {port}")
    console.print(f"[dim]Health:[/] http://{host}:{port}/api/health")
    source = "FROSTFLOW_API_TOKEN" if os.environ.get("FROSTFLOW_API_TOKEN") else API_TOKEN_PATH
    console.print(f"[dim]Token:[/] send 'Authorization: Bearer <token>'. It is in {source}", soft_wrap=True)
    if host not in _LOOPBACK:
        console.print("[yellow]Other devices can reach this server. The token and all traffic "
                      "are sent without encryption, so use it only on a network you trust.[/]")
    console.print()

    start_api_server(host=host, port=port)
    return EXIT_SUCCESS


# ═══════════════════════════════════════════════════════════════════════════════
#  REST API
# ═══════════════════════════════════════════════════════════════════════════════

_LOOPBACK = {"localhost", "127.0.0.1", "::1"}
API_TOKEN_PATH = os.path.join(os.path.dirname(CONFIG_PATH), "api_token")


def load_api_token() -> str:
    """Token from FROSTFLOW_API_TOKEN, else from the token file, made on first use."""
    token = os.environ.get("FROSTFLOW_API_TOKEN", "").strip()
    if not token and os.path.exists(API_TOKEN_PATH):
        with open(API_TOKEN_PATH, encoding="ascii") as f:
            token = f.read().strip()
    if token:
        if len(token) < 20:
            raise ValueError("The API token must have at least 20 characters")
        return token
    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(API_TOKEN_PATH), exist_ok=True)
    fd = os.open(API_TOKEN_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(token)
    return token


def _guard(token, host):
    """Middleware that every request must pass before any handler runs."""
    expected = f"Bearer {token}".encode()

    @web.middleware
    async def guard(request, handler):
        try:
            asked = urlsplit(f"//{request.host}").hostname
        except ValueError:
            asked = None
        # Stops a web page that points its own name at this PC. On a network
        # address the caller may use any name for us, and the token decides.
        if host in _LOOPBACK and asked not in _LOOPBACK:
            return web.json_response({"error": "Unknown Host"}, status=403)
        origin = request.headers.get("Origin")
        if origin is not None and origin != f"http://{request.host}":
            return web.json_response({"error": "Requests from web pages are refused"}, status=403)
        sent = request.headers.get("Authorization", "").encode("utf-8", "surrogateescape")
        if not hmac.compare_digest(sent, expected):
            return web.json_response({"error": "Missing or wrong token"}, status=401,
                                     headers={"WWW-Authenticate": "Bearer"})
        if request.can_read_body and request.content_type != "application/json":
            return web.json_response({"error": "Content-Type must be application/json"}, status=415)
        return await handler(request)

    return guard


def _resolve_dest(root, dest=None, subfolder=None):
    """Folder for one job. ValueError unless it is inside the download folder."""
    for part in (dest, subfolder):
        if part is not None and not isinstance(part, str):
            raise ValueError("'dest' and 'subfolder' must be text")
    root = os.path.abspath(root)
    if (dest or "")[:2] in ("~/", "~\\"):
        dest = expand_path(dest)
    path = os.path.abspath(os.path.join(root, dest or "", subfolder or ""))
    # As written first, so a network path is refused without being contacted.
    # Then with links followed.
    for resolve in (os.path.abspath, os.path.realpath):
        # Compare with one final separator, so "dl2" is not inside "dl"
        inside, wanted = (os.path.normcase(resolve(p)).rstrip(os.sep) + os.sep for p in (root, path))
        if not wanted.startswith(inside):
            raise ValueError("The folder must be inside the configured download_dir")
    return path


async def _read_body(request):
    """The JSON object of a request. Raises a 400 reply if there is none."""
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise _refusal("The body must be a JSON object")
    return body


def _refusal(reason, kind=web.HTTPBadRequest):
    return kind(text=json.dumps({"error": reason}), content_type="application/json")


def _page_url(body):
    url = body.get("url")
    if not isinstance(url, str) or not url:
        raise _refusal("Missing 'url' field")
    return url


def _number(body, name, default, low, high):
    value = body.get(name, default)
    if type(value) is not int or not low <= value <= high:
        raise _refusal(f"'{name}' must be a whole number from {low} to {high}")
    return value


def _check_item(item, body, organize):
    """One wanted download as arguments for _submit(). Raises a 400 reply if it is not allowed."""
    item = {"url": item} if isinstance(item, str) else item
    if not isinstance(item, dict):
        raise _refusal("Each item of 'urls' must be a link or an object")
    url, filename, subfolder = item.get("url"), item.get("filename"), item.get("subfolder")
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise _refusal("'url' must start with http:// or https://")
    if filename is not None and (not isinstance(filename, str) or is_video_site(url)):
        raise _refusal("'filename' must be text, and does not work for video sites")
    if organize and not subfolder:
        rule = body.get("naming_rule")
        subfolder = build_subfolder_from_rule(url, str(rule)) if rule else auto_organize_path(url)
    cfg = Config()
    try:
        dest = _resolve_dest(cfg.get("download_dir"), body.get("dest"), subfolder)
    except (ValueError, OSError) as e:
        raise _refusal(str(e))
    return {"url": url, "dest": dest, "filename": filename, "connections": _number(
        body, "connections", cfg.get("max_connections_per_download", 32), 1, 128)}


_API_STATUS = {"running": "downloading"}  # the name the API has always used


def _describe(job):
    p, r = job.progress, job.result
    running, finished = job.status == "running", job.status == "completed"
    size = r.get("size") or p.get("file_size", 0)
    return {
        "id": job.id, "url": job.shown_url, "kind": job.kind, "dest": job.args.get("dest"),
        "filename": r.get("filename") or job.args.get("filename") or p.get("filename"),
        "filepath": r.get("filepath"), "file_hash": r.get("hash"),
        "status": _API_STATUS.get(job.status, job.status),
        "percent": 100 if finished else p.get("percent", 0),
        "speed": p.get("speed", 0) if running else 0,
        "speed_formatted": p.get("speed_formatted", "") if running else "",
        "downloaded": size if finished else p.get("downloaded", 0), "file_size": size,
        "started_at": job.created_at, "completed_at": job.ended_at if finished else None, "error": job.error,
    }


def _find_job(request):
    job = _jobs().get(request.match_info["download_id"])
    if job is None:
        raise _refusal("Download not found", web.HTTPNotFound)
    return job


async def handle_health(request):
    return web.json_response({
        "status": "ok",
        "version": OMNI_VERSION,
        "active_downloads": len([j for j in _jobs().jobs() if j.status == "running"]),
    })


async def handle_download(request):
    """Queue a new download."""
    body = await _read_body(request)
    wanted = _check_item({**body, "url": _page_url(body)}, body, organize=False)
    job = _submit(**wanted)
    return web.json_response({
        "download_id": job.id, "url": job.shown_url, "dest": wanted["dest"], "status": "started",
    }, status=201)


async def handle_batch_download(request):
    body = await _read_body(request)
    urls = body.get("urls")
    if not isinstance(urls, list) or not urls:
        raise _refusal("Missing 'urls' array")
    # Check every item before starting any
    wanted = [_check_item(item, body, body.get("organize", True)) for item in urls]
    jobs = [(_submit(**w), w) for w in wanted]
    return web.json_response({"started": len(jobs), "downloads": [
        {"download_id": job.id, "url": job.shown_url, "dest": w["dest"]} for job, w in jobs]}, status=201)


async def handle_status_all(request):
    return web.json_response({"downloads": [_describe(j) for j in _jobs().jobs()]})


async def handle_status_one(request):
    return web.json_response(_describe(_find_job(request)))


async def _control(request, action, wanted):
    """Ask for a change, and answer once the job has really stopped, or after 5 seconds."""
    job = _find_job(request)
    ok = getattr(_jobs(), action)(job.id)
    if ok and action != "resume":
        await asyncio.to_thread(job.done.wait, 5)
    # 200: it is so. 202: asked for, still busy. 409: not possible in this state.
    status = 200 if job.status == wanted or (ok and action == "resume") else 202 if ok else 409
    reply = {"download_id": job.id, "status": _describe(job)["status"]}
    if status == 409:
        reply["error"] = job.error or f"Not possible while the download is {reply['status']}"
    return web.json_response(reply, status=status)


async def handle_cancel(request):
    return await _control(request, "cancel", "cancelled")


async def handle_pause(request):
    return await _control(request, "pause", "paused")


async def handle_resume(request):
    return await _control(request, "resume", "queued")


async def handle_scan(request):
    url = _page_url(await _read_body(request))
    try:
        resources = await WebsiteScanner(url).scan()
    except ScanError as e:
        return web.json_response({"error": str(e), "url": strip_login(url)}, status=502)
    return web.json_response({
        "url": strip_login(url), "resource_count": len(resources), "resources": resources,
    })


async def handle_crawl(request):
    body = await _read_body(request)
    url = _page_url(body)
    depth = _number(body, "max_depth", body.get("depth", 3), 0, 100)
    try:
        pages = await SiteCrawler(url, max_depth=depth, max_pages=_number(body, "max_pages", 500, 1, 100000)).crawl()
    except ScanError as e:
        return web.json_response({"error": str(e), "url": strip_login(url)}, status=502)
    return web.json_response({"url": strip_login(url), "page_count": len(pages), "pages": pages})


# ── API Server ──

async def _api_startup(app):
    _jobs()


async def _api_cleanup(app):
    await asyncio.to_thread(_close_jobs)


def create_api_app(token, host="127.0.0.1"):
    """Create the aiohttp web application with all API routes."""
    app = web.Application(middlewares=[_guard(token, host)])
    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/download", handle_download)
    app.router.add_post("/api/batch", handle_batch_download)
    app.router.add_post("/api/scan", handle_scan)
    app.router.add_post("/api/crawl", handle_crawl)
    app.router.add_get("/api/status", handle_status_all)
    app.router.add_get("/api/status/{download_id}", handle_status_one)
    app.router.add_delete("/api/download/{download_id}", handle_cancel)
    app.router.add_post("/api/download/{download_id}/pause", handle_pause)
    app.router.add_post("/api/download/{download_id}/resume", handle_resume)
    app.on_startup.append(_api_startup)
    app.on_cleanup.append(_api_cleanup)
    return app


def start_api_server(host="127.0.0.1", port=8420):
    """Start the REST API server."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    for log_handler in logging.getLogger().handlers:
        log_handler.addFilter(redact_log_record)
    log.info(f"Starting Frostflow REST API on {host}:{port}")
    app = create_api_app(load_api_token(), host)
    web.run_app(app, host=host, port=port, print=lambda msg: log.info(msg))


# ═══════════════════════════════════════════════════════════════════════════════
#  CLI PARSER
# ═══════════════════════════════════════════════════════════════════════════════

def build_cli_parser() -> argparse.ArgumentParser:
    """Build the comprehensive argparse CLI parser."""
    parser = argparse.ArgumentParser(
        prog="frostflow",
        description="Frostflow — Universal Download Engine — high-performance multi-connection downloader",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Examples:\n"
            "  frostflow download https://example.com/file.zip\n"
            "  frostflow download https://example.com/file.zip -c 64 -o ~/Downloads\n"
            "  frostflow batch urls.txt --parallel 5\n"
            "  frostflow scan https://example.com --filter images\n"
            "  frostflow inspect https://example.com/file.zip\n"
            "  frostflow server --port 8420\n"
        ),
    )
    sub = parser.add_subparsers(dest="command", help="Available commands")

    # ── download ──
    dl = sub.add_parser("download", help="Download a single URL")
    dl.add_argument("url", help="URL to download")
    dl.add_argument("--connections", "-c", type=int, help="Max connections (default: 32)")
    dl.add_argument("--output", "-o", type=expand_path, help="Output directory")
    dl.add_argument("--filename", "-f", help="Custom output filename (not for video sites)")
    dl.add_argument("--format", metavar="SELECTOR",
                    help="Video sites only: best (default), 1080, 720, 480, audio, or a yt-dlp format selector")
    dl.add_argument("--allow-web-page", action="store_true", help="Save the reply even if the site sends a web page in place of the file")
    dl.add_argument("--headers", "--header", "-H", action="append", metavar="KEY:VALUE", help="Custom headers (repeatable)")
    dl.add_argument("--json", action="store_true", help="Output progress as JSON lines")
    dl.add_argument("--quiet", "-q", action="store_true", help="Suppress all output except errors")
    dl.add_argument("--on-complete", metavar="CMD", help="Command to run after successful download")
    dl.add_argument("--on-error", metavar="CMD", help="Command to run on error")

    # ── batch ──
    bt = sub.add_parser("batch", help="Download URLs from a text file")
    bt.add_argument("file", type=expand_path, help="Text file with URLs (one per line)")
    bt.add_argument("--parallel", "-p", type=int, default=3, help="Concurrent downloads (default: 3)")
    bt.add_argument("--connections", "-c", type=int, help="Connections per download (default: 32)")
    bt.add_argument("--output", "-o", type=expand_path, help="Output directory")
    bt.add_argument("--organize", action="store_true", help="Auto-organize into subfolders")
    bt.add_argument("--json", action="store_true", help="Output as JSON lines")
    bt.add_argument("--quiet", "-q", action="store_true", help="Suppress output except errors")

    # ── scan ──
    sc = sub.add_parser("scan", help="Scan webpage for downloadable resources")
    sc.add_argument("url", help="URL to scan")
    sc.add_argument("--filter", choices=["images", "videos", "audio", "documents", "archives", "all"], default="all", help="Filter by resource type")
    sc.add_argument("--json", action="store_true", help="Output as JSON array")
    sc.add_argument("--download", action="store_true", help="Download all found resources")
    sc.add_argument("--limit", type=int, help="Max resources to show")
    sc.add_argument("--output", "-o", type=expand_path, help="Output directory (for --download)")

    # ── crawl ──
    cr = sub.add_parser("crawl", help="Crawl website for pages")
    cr.add_argument("url", help="URL to crawl")
    cr.add_argument("--depth", "-d", type=int, default=3, help="Max crawl depth (default: 3)")
    cr.add_argument("--max-pages", type=int, default=100, help="Max pages to crawl (default: 100)")
    cr.add_argument("--json", action="store_true", help="Output as JSON")
    cr.add_argument("--scan", action="store_true", help="Auto-scan discovered pages")

    # ── playlist ──
    pl = sub.add_parser("playlist", help="Download YouTube playlist")
    pl.add_argument("url", help="Playlist URL")
    pl.add_argument("--quality", choices=["best", "1080", "720", "480", "audio"], default="best", help="Video quality (default: best)")
    pl.add_argument("--audio-only", action="store_true", help="Audio only, as MP3 if ffmpeg is found, else in the original format")
    pl.add_argument("--json", action="store_true", help="Output as JSON")
    pl.add_argument("--select", metavar="N,N,N", help="Download specific video indices (e.g., 1,3,5 or 1-5)")
    pl.add_argument("--output", "-o", type=expand_path, help="Output directory")

    # ── inspect ──
    ins = sub.add_parser("inspect", help="Probe URL and show headers/info")
    ins.add_argument("url", help="URL to inspect")

    # ── curl ──
    cu = sub.add_parser("curl", help="Import and execute cURL command")
    cu.add_argument("curl_command", help="cURL command string (in quotes)")

    # ── queue ──
    qu = sub.add_parser("queue", help="Show download queue")
    qu.add_argument("action", nargs="?", default="list", choices=["list"], help="Queue action")

    # ── history ──
    hi = sub.add_parser("history", help="Show/export download history")
    hi.add_argument("--last", type=int, help="Only the last N downloads (default: 20 on screen, all when exporting)")
    hi.add_argument("--export", choices=["csv", "json"], help="Export format")
    hi.add_argument("--output", dest="export_output", type=expand_path, help="Export file path")

    # ── server ──
    sv = sub.add_parser("server", help="Start REST API server")
    sv.add_argument("--host", default="127.0.0.1",
                    help="Address to listen on (default: 127.0.0.1, this computer only)")
    sv.add_argument("--port", "-p", type=int, default=8420, help="Bind port (default: 8420)")

    # ── config ──
    cf = sub.add_parser("config", help="Get/set config values")
    cf.add_argument("config_action", choices=["get", "set"], help="Action: get or set")
    cf.add_argument("key", help="Config key name")
    cf.add_argument("value", nargs="?", help="Value to set (for 'set' action)")

    # ── version ──
    sub.add_parser("version", help="Show version and system info")

    return parser


# ── Command dispatch table ──
_COMMAND_HANDLERS = {
    "download": _cli_download,
    "batch": _cli_batch,
    "scan": _cli_scan,
    "crawl": _cli_crawl,
    "playlist": _cli_playlist,
    "inspect": _cli_inspect,
    "curl": _cli_curl,
    "queue": _cli_queue,
    "history": _cli_history,
    "config": _cli_config,
    "version": _cli_version,
    "server": _cli_server,
}


def cli_main() -> int:
    """CLI entry point. Returns exit code."""
    _setup_output()
    parser = build_cli_parser()
    args = parser.parse_args()

    if not args.command:
        _print_banner()
        console.print()
        parser.print_help()
        return EXIT_SUCCESS

    handler = _COMMAND_HANDLERS.get(args.command)
    if not handler:
        parser.print_help()
        return EXIT_PARSE_ERROR

    try:
        return handler(args) or EXIT_SUCCESS
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Unexpected Error", strip_login(str(e)))
    finally:
        _close_jobs()
