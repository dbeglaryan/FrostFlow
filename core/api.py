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
import hashlib
import io
import json
import logging
import os
import platform
import shlex
import shutil
import ssl
import subprocess
import sys
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse

import aiohttp
from aiohttp import web
from rich.console import Console
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    DownloadColumn,
    Progress,
    SpinnerColumn,
    TextColumn,
    TimeRemainingColumn,
    TransferSpeedColumn,
    TaskID,
)
from rich.table import Table
from rich.tree import Tree
from rich import box

from .config import Config, CONFIG_PATH
from .engine import SwarmEngine, PermanentDownloadError
from .extractors import (
    is_video_site,
    extract_with_ytdlp,
    download_with_ytdlp,
)
from .scraper import WebsiteScanner, SiteCrawler
from .state_manager import StateManager
from .utils import format_size, format_speed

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

# ── Active Downloads Registry (for REST API) ──
_active_downloads: Dict[str, Dict[str, Any]] = {}


def _make_id(url: str) -> str:
    return hashlib.sha256(f"{url}:{time.time()}".encode()).hexdigest()[:16]


def _sha256_file(filepath: str) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        for chunk in iter(lambda: f.read(1048576), b""):
            h.update(chunk)
    return h.hexdigest()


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


def _run_hook(cmd_template: str, context: dict):
    """Run a scripting hook command with placeholder substitution."""
    if not cmd_template:
        return
    cmd = cmd_template
    # Sanitize all placeholder values to prevent command injection
    for key, val in context.items():
        cmd = cmd.replace(f"{{{key}}}", shlex.quote(str(val)))

    env = os.environ.copy()
    env["OMNI_FILE"] = str(context.get("file", ""))
    env["OMNI_URL"] = str(context.get("url", ""))
    env["OMNI_HASH"] = str(context.get("hash", ""))
    env["OMNI_SIZE"] = str(context.get("size", ""))
    env["OMNI_SPEED"] = str(context.get("speed", ""))

    try:
        subprocess.run(shlex.split(cmd), env=env, timeout=60)
    except Exception as e:
        err_console.print(f"[yellow]Hook command failed:[/] {e}")


def _error_panel(title: str, message: str, exit_code: int = EXIT_ERROR) -> int:
    """Print a rich error panel and return exit code."""
    err_console.print(Panel(
        f"[red]{message}[/]",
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
    is_json = getattr(args, "json", False)
    is_quiet = getattr(args, "quiet", False)

    # Parse custom headers
    custom_headers = {}
    if args.headers:
        for h in args.headers:
            if ":" in h:
                key, val = h.split(":", 1)
                custom_headers[key.strip()] = val.strip()

    if not is_quiet and not is_json:
        _print_banner()
        console.print(f"\n[bold]Downloading:[/] {url}")
        console.print(f"[dim]Destination:[/] {dest}")
        console.print(f"[dim]Connections:[/] {connections}\n")

    dl_id = _make_id(url)
    start_time = time.time()

    async def _run():
        # Check if this is a video site
        if is_video_site(url):
            return await _download_with_ytdlp_cli(
                url, dest, is_json, is_quiet, dl_id, start_time, args
            )

        engine = SwarmEngine(
            url=url,
            dest_folder=dest,
            connections=connections,
            download_id=dl_id,
        )
        if args.filename:
            engine._forced_filename = args.filename
        engine.allow_web_page = getattr(args, "allow_web_page", False)

        if is_json:
            print(json.dumps({
                "event": "start", "url": url, "download_id": dl_id,
            }))

            last_emit = [0]

            def on_progress(data):
                now = time.time()
                if now - last_emit[0] < 0.3:
                    return
                last_emit[0] = now
                print(json.dumps({
                    "event": "progress",
                    "download_id": dl_id,
                    "percent": round(data.get("percent", 0), 1),
                    "speed": data.get("speed", 0),
                    "eta": data.get("eta", 0),
                    "downloaded": data.get("downloaded", 0),
                    "file_size": data.get("file_size", 0),
                }))

            await engine.execute(progress_callback=on_progress)

            duration = time.time() - start_time
            file_hash = ""
            if hasattr(engine, "file_hash") and engine.file_hash:
                file_hash = engine.file_hash
            elif engine.filepath and os.path.exists(engine.filepath):
                file_hash = _sha256_file(engine.filepath)

            print(json.dumps({
                "event": "complete",
                "download_id": dl_id,
                "filename": engine.filename,
                "file": engine.filepath,
                "size": engine.file_size,
                "hash": file_hash,
                "duration": round(duration, 2),
            }))

        elif is_quiet:
            await engine.execute()

        else:
            # Rich progress bar
            with Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
                BarColumn(bar_width=40),
                TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
                TransferSpeedColumn(),
                DownloadColumn(),
                TimeRemainingColumn(),
                console=console,
                transient=False,
            ) as progress:
                fname_display = args.filename or os.path.basename(urlparse(url).path) or "downloading..."
                task = progress.add_task("download", total=None, filename=fname_display[:50])

                def on_progress(data):
                    file_size = data.get("file_size", 0)
                    downloaded = data.get("downloaded", 0)
                    if file_size > 0 and progress.tasks[task].total != file_size:
                        progress.update(task, total=file_size)
                    fn = data.get("filename") or engine.filename
                    if fn:
                        progress.update(task, filename=os.path.basename(fn)[:50])
                    progress.update(task, completed=downloaded)

                await engine.execute(progress_callback=on_progress)

            # Completion summary
            duration = time.time() - start_time
            file_size = engine.file_size or 0
            avg_speed = file_size / duration if duration > 0 else 0

            console.print()
            summary = Table(show_header=False, box=box.SIMPLE, padding=(0, 1))
            summary.add_column(style="bold")
            summary.add_column()
            summary.add_row("File", engine.filename or "")
            summary.add_row("Path", engine.filepath or "")
            summary.add_row("Size", format_size(file_size))
            summary.add_row("Time", f"{duration:.1f}s")
            summary.add_row("Avg Speed", format_speed(avg_speed))
            if hasattr(engine, "file_hash") and engine.file_hash:
                summary.add_row("SHA-256", engine.file_hash)
            console.print(Panel(summary, title="[bold green]Download Complete[/]",
                                border_style="green", padding=(0, 1)))

        # Run hooks
        hook_context = {
            "file": engine.filepath or "",
            "filename": engine.filename or "",
            "url": url,
            "hash": getattr(engine, "file_hash", "") or "",
            "size": engine.file_size or 0,
            "speed": int((engine.file_size or 0) / max(time.time() - start_time, 0.001)),
            "duration": round(time.time() - start_time, 2),
        }
        if getattr(args, "on_complete", None):
            _run_hook(args.on_complete, hook_context)

        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except PermanentDownloadError as e:
        if is_json:
            print(json.dumps({"event": "error", "download_id": dl_id, "error": str(e)}))
            return EXIT_NETWORK_ERROR
        if getattr(args, "on_error", None):
            _run_hook(args.on_error, {"url": url, "file": "", "filename": "", "hash": "", "size": 0, "speed": 0, "duration": round(time.time() - start_time, 2)})
        return _error_panel("Download Failed", str(e), EXIT_NETWORK_ERROR)
    except KeyboardInterrupt:
        if not is_quiet and not is_json:
            console.print("\n[yellow]Download cancelled by user.[/]")
        return EXIT_ERROR
    except Exception as e:
        if is_json:
            print(json.dumps({"event": "error", "download_id": dl_id, "error": str(e)}))
            return EXIT_ERROR
        if getattr(args, "on_error", None):
            _run_hook(args.on_error, {"url": url, "file": "", "filename": "", "hash": "", "size": 0, "speed": 0, "duration": round(time.time() - start_time, 2)})
        return _error_panel("Download Failed", str(e))


async def _download_with_ytdlp_cli(url, dest, is_json, is_quiet, dl_id, start_time, args):
    """Handle yt-dlp downloads in CLI mode."""
    if is_json:
        print(json.dumps({"event": "start", "url": url, "download_id": dl_id, "engine": "yt-dlp"}))

        def on_progress(data):
            print(json.dumps({
                "event": "progress",
                "download_id": dl_id,
                "percent": data.get("percent", 0),
                "speed": data.get("speed", 0),
                "status": data.get("status", "downloading"),
            }))

        result = await download_with_ytdlp(url, dest, progress_callback=on_progress)
        duration = time.time() - start_time
        if result.get("success"):
            print(json.dumps({
                "event": "complete", "download_id": dl_id,
                "filename": result.get("filename", ""), "duration": round(duration, 2),
            }))
            return EXIT_SUCCESS
        else:
            print(json.dumps({"event": "error", "download_id": dl_id, "error": result.get("error", "Unknown")}))
            return EXIT_ERROR

    elif is_quiet:
        result = await download_with_ytdlp(url, dest)
        return EXIT_SUCCESS if result.get("success") else EXIT_ERROR

    else:
        with Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
            BarColumn(bar_width=40),
            TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
            TransferSpeedColumn(),
            DownloadColumn(),
            TimeRemainingColumn(),
            console=console,
            transient=False,
        ) as progress:
            task = progress.add_task("yt-dlp", total=100, filename="Extracting info...")

            def on_progress(data):
                pct = data.get("percent", 0)
                status = data.get("status", "downloading")
                label = data.get("speed_formatted", "") or status
                progress.update(task, completed=pct, filename=label[:50])

            result = await download_with_ytdlp(url, dest, progress_callback=on_progress)

        duration = time.time() - start_time
        if result.get("success"):
            console.print(Panel(
                f"[green]Saved to:[/] {result.get('filename', dest)}",
                title="[bold green]Download Complete[/]",
                border_style="green",
            ))
            return EXIT_SUCCESS
        else:
            return _error_panel("yt-dlp Error", result.get("error", "Unknown error"))


def _cli_batch(args) -> int:
    """CLI: batch download URLs from a file."""
    filepath = args.file
    if not os.path.isfile(filepath):
        return _error_panel("File Not Found", f"Batch file not found: {filepath}", EXIT_FILE_ERROR)

    cfg = Config().load()
    dest = args.output or cfg.get("download_dir")
    connections = args.connections or cfg.get("max_connections_per_download", 32)
    parallel = args.parallel or 3
    is_json = getattr(args, "json", False)
    is_quiet = getattr(args, "quiet", False)

    # Parse batch file
    urls = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            # Support per-line options: URL --filename custom.zip
            parts = shlex.split(line)
            url = parts[0]
            line_filename = None
            for i, p in enumerate(parts[1:], 1):
                if p in ("--filename", "-f") and i + 1 < len(parts):
                    line_filename = parts[i + 1]
                    break
            urls.append({"url": url, "filename": line_filename})

    if not urls:
        return _error_panel("Empty Batch", "No valid URLs found in batch file.", EXIT_FILE_ERROR)

    if not is_quiet and not is_json:
        _print_banner()
        console.print(f"\n[bold]Batch Download:[/] {len(urls)} URLs from {filepath}")
        console.print(f"[dim]Parallel:[/] {parallel}  [dim]Connections/file:[/] {connections}\n")

    async def _run():
        semaphore = asyncio.Semaphore(parallel)
        results = {"completed": 0, "failed": 0}

        if is_json:
            print(json.dumps({"event": "batch_start", "total": len(urls)}))

            async def dl_one(item, index):
                async with semaphore:
                    dl_id = _make_id(item["url"])
                    print(json.dumps({"event": "start", "url": item["url"], "download_id": dl_id, "index": index}))
                    try:
                        if is_video_site(item["url"]):
                            r = await download_with_ytdlp(item["url"], dest)
                            if r.get("success"):
                                results["completed"] += 1
                                print(json.dumps({"event": "complete", "download_id": dl_id, "index": index}))
                            else:
                                results["failed"] += 1
                                print(json.dumps({"event": "error", "download_id": dl_id, "error": r.get("error", "")}))
                        else:
                            engine = SwarmEngine(url=item["url"], dest_folder=dest, connections=connections, download_id=dl_id)
                            if item.get("filename"):
                                engine._forced_filename = item["filename"]
                            await engine.execute()
                            results["completed"] += 1
                            print(json.dumps({"event": "complete", "download_id": dl_id, "filename": engine.filename}))
                    except Exception as e:
                        results["failed"] += 1
                        print(json.dumps({"event": "error", "download_id": dl_id, "error": str(e)}))

            await asyncio.gather(*[dl_one(item, i) for i, item in enumerate(urls)])
            print(json.dumps({"event": "batch_complete", "completed": results["completed"], "failed": results["failed"]}))
            return EXIT_SUCCESS if results["failed"] == 0 else EXIT_ERROR

        else:
            # Rich multi-task progress
            with Progress(
                SpinnerColumn(),
                TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
                BarColumn(bar_width=30),
                TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
                TransferSpeedColumn(),
                DownloadColumn(),
                TimeRemainingColumn(),
                console=console,
                transient=False,
            ) as progress:
                overall_task = progress.add_task(
                    "overall", total=len(urls),
                    filename=f"Batch: 0/{len(urls)} complete",
                )

                async def dl_one(item, index):
                    async with semaphore:
                        dl_id = _make_id(item["url"])
                        fname = item.get("filename") or os.path.basename(urlparse(item["url"]).path) or f"file_{index}"
                        task = progress.add_task(f"dl_{index}", total=None, filename=fname[:40])

                        try:
                            if is_video_site(item["url"]):
                                def on_prog(data):
                                    pct = data.get("percent", 0)
                                    progress.update(task, total=100, completed=pct)

                                r = await download_with_ytdlp(item["url"], dest, progress_callback=on_prog)
                                if r.get("success"):
                                    results["completed"] += 1
                                    progress.update(task, completed=100, total=100)
                                else:
                                    results["failed"] += 1
                                    progress.update(task, description=f"[red]FAILED[/]")
                            else:
                                engine = SwarmEngine(url=item["url"], dest_folder=dest, connections=connections, download_id=dl_id)
                                if item.get("filename"):
                                    engine._forced_filename = item["filename"]

                                def on_progress(data):
                                    fs = data.get("file_size", 0)
                                    dl = data.get("downloaded", 0)
                                    if fs > 0 and progress.tasks[task].total != fs:
                                        progress.update(task, total=fs)
                                    fn = data.get("filename") or engine.filename
                                    if fn:
                                        progress.update(task, filename=os.path.basename(fn)[:40])
                                    progress.update(task, completed=dl)

                                await engine.execute(progress_callback=on_progress)
                                results["completed"] += 1

                        except Exception as e:
                            results["failed"] += 1
                            progress.update(task, description=f"[red]FAILED[/]")
                            if not is_quiet:
                                err_console.print(f"[red]Error downloading {item['url']}: {e}[/]")

                        done = results["completed"] + results["failed"]
                        progress.update(overall_task, completed=done,
                                        filename=f"Batch: {done}/{len(urls)} complete")

                await asyncio.gather(*[dl_one(item, i) for i, item in enumerate(urls)])

            # Summary
            console.print()
            summary = Table(show_header=False, box=box.SIMPLE)
            summary.add_column(style="bold")
            summary.add_column()
            summary.add_row("Total", str(len(urls)))
            summary.add_row("[green]Completed[/]", str(results["completed"]))
            summary.add_row("[red]Failed[/]", str(results["failed"]))
            console.print(Panel(summary, title="[bold]Batch Summary[/]", border_style="cyan"))

            return EXIT_SUCCESS if results["failed"] == 0 else EXIT_ERROR

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Batch download cancelled.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Batch Error", str(e))


def _cli_scan(args) -> int:
    """CLI: scan a website for downloadable resources."""
    url = args.url
    is_json = getattr(args, "json", False)
    filter_type = getattr(args, "filter", "all")
    limit = getattr(args, "limit", None)

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Scanning:[/] {url}\n")

    async def _run():
        scanner = WebsiteScanner(url)
        with console.status("[bold cyan]Scanning page for resources...[/]", spinner="dots") if not is_json else _nullcontext():
            resources = await scanner.scan()

        # Filter by type
        if filter_type and filter_type != "all":
            type_map = {
                "images": "image", "videos": "video", "audio": "audio",
                "documents": "document", "archives": "archive",
            }
            cat = type_map.get(filter_type, filter_type)
            resources = [r for r in resources if r.get("category", "").lower() == cat]

        # Limit
        if limit and limit > 0:
            resources = resources[:limit]

        if is_json:
            print(json.dumps(resources, indent=2))
        else:
            if not resources:
                console.print("[yellow]No resources found.[/]")
                return EXIT_SUCCESS

            table = Table(title=f"Found {len(resources)} Resources", box=box.ROUNDED)
            table.add_column("#", style="dim", width=4)
            table.add_column("Type", style="cyan", width=10)
            table.add_column("Filename", style="bold")
            table.add_column("Size", justify="right")
            table.add_column("URL", style="dim", max_width=60, overflow="ellipsis")

            for i, r in enumerate(resources, 1):
                table.add_row(
                    str(i),
                    r.get("category", "other"),
                    r.get("filename", "?")[:50],
                    r.get("size_formatted", "?"),
                    r.get("url", "")[:60],
                )
            console.print(table)

        # Auto-download if requested
        if getattr(args, "download", False) and resources:
            cfg = Config().load()
            dest = getattr(args, "output", None) or cfg.get("download_dir")
            console.print(f"\n[bold]Downloading {len(resources)} resources to {dest}...[/]\n")
            for r in resources:
                r_url = r.get("url", "")
                if r_url:
                    try:
                        engine = SwarmEngine(url=r_url, dest_folder=dest)
                        await engine.execute()
                        console.print(f"  [green]OK[/] {r.get('filename', r_url)}")
                    except Exception as e:
                        console.print(f"  [red]FAIL[/] {r.get('filename', r_url)}: {e}")

        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Scan cancelled.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Scan Error", str(e))


def _cli_crawl(args) -> int:
    """CLI: crawl a website for pages."""
    url = args.url
    is_json = getattr(args, "json", False)
    max_depth = args.depth
    max_pages = args.max_pages

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Crawling:[/] {url}")
        console.print(f"[dim]Max depth:[/] {max_depth}  [dim]Max pages:[/] {max_pages}\n")

    async def _run():
        crawler = SiteCrawler(url, max_depth=max_depth, max_pages=max_pages)

        if is_json:
            pages = await crawler.crawl()
            print(json.dumps(pages, indent=2))
        else:
            with console.status("[bold cyan]Crawling...[/]", spinner="dots") as status:
                def on_progress(data):
                    found = data.get("pages_found", 0)
                    queue = data.get("queue_size", 0)
                    status.update(f"[bold cyan]Crawling... {found} pages found, {queue} in queue[/]")

                pages = await crawler.crawl(progress_callback=on_progress)

            if not pages:
                console.print("[yellow]No pages found.[/]")
                return EXIT_SUCCESS

            # Build tree view
            tree = Tree(f"[bold cyan]{url}[/]")
            pages_by_depth: Dict[int, list] = {}
            for p in pages:
                d = p.get("depth", 0)
                pages_by_depth.setdefault(d, []).append(p)

            for depth in sorted(pages_by_depth.keys()):
                if depth == 0:
                    for p in pages_by_depth[depth]:
                        branch = tree.add(f"[bold]{p.get('title', p.get('url', '?'))}[/] [dim]({p.get('resource_hints', 0)} resources)[/]")
                else:
                    for p in pages_by_depth[depth]:
                        title = p.get("title", p.get("url", "?"))[:60]
                        hints = p.get("resource_hints", 0)
                        tree.add(f"{'  ' * depth}[blue]{title}[/] [dim]({hints} resources)[/]")

            console.print(Panel(tree, title=f"[bold]Site Map: {len(pages)} pages[/]",
                                border_style="cyan"))

        # Auto-scan if requested
        if getattr(args, "scan", False):
            console.print(f"\n[bold]Scanning {len(pages)} discovered pages...[/]")
            for p in pages:
                p_url = p.get("url", "")
                if p_url:
                    scanner = WebsiteScanner(p_url)
                    resources = await scanner.scan()
                    console.print(f"  {p_url}: {len(resources)} resources")

        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Crawl cancelled.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Crawl Error", str(e))


def _cli_playlist(args) -> int:
    """CLI: download YouTube playlist."""
    url = args.url
    is_json = getattr(args, "json", False)
    quality = getattr(args, "quality", "best")
    audio_only = getattr(args, "audio_only", False)
    select_indices = getattr(args, "select", None)

    if audio_only:
        quality = "bestaudio"

    cfg = Config().load()
    dest = getattr(args, "output", None) or cfg.get("download_dir")

    if not is_json:
        _print_banner()
        console.print(f"\n[bold]Playlist:[/] {url}")
        console.print(f"[dim]Quality:[/] {quality}  [dim]Destination:[/] {dest}\n")

    async def _run():
        # Extract playlist info
        with console.status("[bold cyan]Extracting playlist info...[/]", spinner="dots") if not is_json else _nullcontext():
            entries = await extract_with_ytdlp(url, format_selector=quality)

        if not entries:
            if is_json:
                print(json.dumps({"error": "Could not extract playlist info. Is yt-dlp installed?"}))
            else:
                return _error_panel("Playlist Error", "Could not extract playlist info. Is yt-dlp installed?")
            return EXIT_ERROR

        # Filter by indices
        if select_indices:
            indices = set()
            for part in select_indices.split(","):
                part = part.strip()
                if "-" in part:
                    a, b = part.split("-", 1)
                    indices.update(range(int(a), int(b) + 1))
                else:
                    indices.add(int(part))
            entries = [e for i, e in enumerate(entries, 1) if i in indices]

        if is_json:
            print(json.dumps({"event": "playlist_info", "count": len(entries), "entries": entries}))
        else:
            # Show playlist table
            table = Table(title=f"Playlist: {len(entries)} videos", box=box.ROUNDED)
            table.add_column("#", style="dim", width=4)
            table.add_column("Title", style="bold")
            table.add_column("Duration", justify="right", style="cyan")
            table.add_column("Size", justify="right")
            table.add_column("Format")

            for i, e in enumerate(entries, 1):
                dur = e.get("duration")
                dur_str = f"{int(dur // 60)}:{int(dur % 60):02d}" if dur else "?"
                size = format_size(e.get("filesize", 0)) if e.get("filesize") else "?"
                table.add_row(str(i), e.get("title", "?")[:50], dur_str, size, e.get("resolution", ""))

            console.print(table)
            console.print()

        # Download
        with Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
            BarColumn(bar_width=30),
            TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
            TransferSpeedColumn(),
            TimeRemainingColumn(),
            console=console,
            transient=False,
        ) if not is_json else _nullcontext() as progress:
            completed = 0
            failed = 0

            for i, entry in enumerate(entries, 1):
                e_url = entry.get("url")
                if not e_url:
                    continue

                title = entry.get("title", f"video_{i}")[:40]

                if not is_json and progress:
                    task = progress.add_task(f"v_{i}", total=100, filename=f"[{i}/{len(entries)}] {title}")

                    def on_prog(data, _task=task):
                        pct = data.get("percent", 0)
                        progress.update(_task, completed=pct)

                    result = await download_with_ytdlp(e_url, dest, format_selector=quality, progress_callback=on_prog)
                    if result.get("success"):
                        completed += 1
                        progress.update(task, completed=100)
                    else:
                        failed += 1
                else:
                    if is_json:
                        print(json.dumps({"event": "start", "index": i, "title": title}))
                    result = await download_with_ytdlp(e_url, dest, format_selector=quality)
                    if result.get("success"):
                        completed += 1
                        if is_json:
                            print(json.dumps({"event": "complete", "index": i}))
                    else:
                        failed += 1
                        if is_json:
                            print(json.dumps({"event": "error", "index": i, "error": result.get("error", "")}))

        if not is_json:
            console.print(Panel(
                f"[green]Completed: {completed}[/]  [red]Failed: {failed}[/]",
                title="[bold]Playlist Summary[/]",
                border_style="cyan",
            ))

        return EXIT_SUCCESS if failed == 0 else EXIT_ERROR

    try:
        return asyncio.run(_run())
    except KeyboardInterrupt:
        console.print("\n[yellow]Playlist download cancelled.[/]")
        return EXIT_ERROR
    except Exception as e:
        return _error_panel("Playlist Error", str(e))


def _cli_inspect(args) -> int:
    """CLI: inspect a URL with HEAD request."""
    url = args.url

    _print_banner()
    console.print(f"\n[bold]Inspecting:[/] {url}\n")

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
                                from urllib.parse import urljoin
                                current_url = urljoin(url, current_url)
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
            f"[bold {status_color}]{status} {reason}[/]  [dim]{final_url}[/]",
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
            header_table.add_row(key, val)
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
    curl_cmd = args.curl_command
    if not curl_cmd:
        return _error_panel("Parse Error", "No cURL command provided.", EXIT_PARSE_ERROR)

    try:
        parts = shlex.split(curl_cmd)
    except ValueError as e:
        return _error_panel("Parse Error", f"Could not parse cURL command: {e}", EXIT_PARSE_ERROR)

    # Remove "curl" if present at start
    if parts and parts[0].lower() == "curl":
        parts = parts[1:]

    url = None
    headers = {}
    output_file = None
    follow_redirects = False
    proxy = None

    i = 0
    while i < len(parts):
        p = parts[i]
        if p.startswith("http://") or p.startswith("https://"):
            url = p
        elif p in ("-H", "--header") and i + 1 < len(parts):
            i += 1
            hval = parts[i]
            if ":" in hval:
                hk, hv = hval.split(":", 1)
                headers[hk.strip()] = hv.strip()
        elif p in ("-b", "--cookie") and i + 1 < len(parts):
            i += 1
            headers["Cookie"] = parts[i]
        elif p in ("-A", "--user-agent") and i + 1 < len(parts):
            i += 1
            headers["User-Agent"] = parts[i]
        elif p in ("-e", "--referer") and i + 1 < len(parts):
            i += 1
            headers["Referer"] = parts[i]
        elif p in ("-x", "--proxy") and i + 1 < len(parts):
            i += 1
            proxy = parts[i]
        elif p in ("-o", "--output") and i + 1 < len(parts):
            i += 1
            output_file = parts[i]
        elif p in ("-L", "--location"):
            follow_redirects = True
        elif not p.startswith("-"):
            url = p
        i += 1

    if not url:
        return _error_panel("Parse Error", "No URL found in cURL command.", EXIT_PARSE_ERROR)

    _print_banner()
    console.print(f"\n[bold]cURL Import:[/] {url}")
    if headers:
        console.print(f"[dim]Headers:[/] {len(headers)} custom headers")
    if proxy:
        console.print(f"[dim]Proxy:[/] {proxy}")
    console.print()

    cfg = Config().load()
    dest = cfg.get("download_dir")
    connections = cfg.get("max_connections_per_download", 32)

    async def _run():
        engine = SwarmEngine(
            url=url,
            dest_folder=dest,
            connections=connections,
        )
        if output_file:
            engine._forced_filename = output_file

        with Progress(
            SpinnerColumn(),
            TextColumn("[bold blue]{task.fields[filename]}[/]", justify="left"),
            BarColumn(bar_width=40),
            TextColumn("[progress.percentage]{task.percentage:>5.1f}%"),
            TransferSpeedColumn(),
            DownloadColumn(),
            TimeRemainingColumn(),
            console=console,
        ) as progress:
            fname = output_file or os.path.basename(urlparse(url).path) or "download"
            task = progress.add_task("curl", total=None, filename=fname[:50])

            def on_progress(data):
                fs = data.get("file_size", 0)
                dl = data.get("downloaded", 0)
                if fs > 0 and progress.tasks[task].total != fs:
                    progress.update(task, total=fs)
                progress.update(task, completed=dl)

            await engine.execute(progress_callback=on_progress)

        console.print(Panel(
            f"[green]Saved:[/] {engine.filepath}",
            title="[bold green]Download Complete[/]",
            border_style="green",
        ))
        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except Exception as e:
        return _error_panel("Download Error", str(e))


def _cli_queue(args) -> int:
    """CLI: show download queue."""
    action = getattr(args, "action", "list")

    async def _run():
        state = StateManager()
        await state.init_db()
        downloads = await state.get_all_downloads()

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

        status_colors = {
            "completed": "green", "downloading": "cyan",
            "paused": "yellow", "error": "red", "pending": "dim",
        }

        for dl in downloads:
            status = dl.get("status", "?")
            color = status_colors.get(status, "white")
            size = format_size(dl.get("file_size", 0))
            fs = dl.get("file_size", 0)
            db = dl.get("downloaded_bytes", 0)
            pct = f"{db / fs * 100:.1f}%" if fs > 0 else "?"

            table.add_row(
                dl.get("id", "?")[:16],
                f"[{color}]{status}[/]",
                dl.get("filename", "?")[:30],
                size,
                pct,
                dl.get("url", "")[:40],
            )

        console.print(table)
        return EXIT_SUCCESS

    try:
        return asyncio.run(_run())
    except Exception as e:
        return _error_panel("Queue Error", str(e))


def _cli_history(args) -> int:
    """CLI: show download history."""
    last_n = getattr(args, "last", 20)
    export_format = getattr(args, "export", None)
    export_output = getattr(args, "export_output", None)

    async def _run():
        state = StateManager()
        await state.init_db()
        history = await state.get_history(limit=last_n)

        if not history:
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
                    writer = csv.DictWriter(f, fieldnames=["url", "filename", "file_size", "duration", "avg_speed", "completed_at"])
                    writer.writeheader()
                    writer.writerows(history)
            console.print(f"[green]Exported {len(history)} records to {output_path}[/]")
            return EXIT_SUCCESS

        # Display table
        table = Table(title=f"Download History (last {last_n})", box=box.ROUNDED)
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
            table.add_row(str(i), h.get("filename", "?")[:40], size, speed, dur_str, date_str)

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
        console.print(f"[bold]{key}[/] = {json.dumps(val)}")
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

        cfg.set(key, parsed)
        cfg.save()
        console.print(f"[green]Set[/] [bold]{key}[/] = {json.dumps(parsed)}")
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
    console.print(f"[dim]Health:[/] http://{host}:{port}/api/health\n")

    start_api_server(host=host, port=port)
    return EXIT_SUCCESS


# ── Null context manager for conditional with blocks ──

class _nullcontext:
    """Minimal no-op context manager for Python 3.6 compat."""
    def __enter__(self):
        return None
    def __exit__(self, *args):
        pass


# ═══════════════════════════════════════════════════════════════════════════════
#  REST API HANDLERS (preserved from original)
# ═══════════════════════════════════════════════════════════════════════════════

async def handle_health(request):
    return web.json_response({
        "status": "ok",
        "version": OMNI_VERSION,
        "active_downloads": len([d for d in _active_downloads.values() if d["status"] == "downloading"]),
    })


async def handle_download(request):
    """Start a new download."""
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)

    url = body.get("url")
    if not url:
        return web.json_response({"error": "Missing 'url' field"}, status=400)

    cfg = Config().load()
    dest = body.get("dest", cfg.get("download_dir"))
    connections = body.get("connections", cfg.get("max_connections_per_download", 32))
    filename = body.get("filename")
    subfolder = body.get("subfolder")

    dl_id = _make_id(url)

    final_dest = dest
    if subfolder:
        final_dest = os.path.join(dest, subfolder)
    os.makedirs(final_dest, exist_ok=True)

    _active_downloads[dl_id] = {
        "id": dl_id, "url": url, "dest": final_dest,
        "filename": filename, "status": "starting",
        "percent": 0, "speed": 0, "speed_formatted": "Starting...",
        "downloaded": 0, "file_size": 0,
        "started_at": time.time(), "error": None,
    }

    asyncio.create_task(_run_api_download(dl_id, url, final_dest, connections, filename))

    return web.json_response({
        "download_id": dl_id, "url": url, "dest": final_dest, "status": "started",
    }, status=201)


async def _run_api_download(dl_id, url, dest, connections, filename):
    """Background task to run a download."""
    entry = _active_downloads[dl_id]

    try:
        engine = SwarmEngine(
            url=url, dest_folder=dest,
            connections=connections, download_id=dl_id,
        )
        if filename:
            engine._forced_filename = filename

        def on_progress(data):
            entry.update({
                "status": data.get("status", "downloading"),
                "percent": data.get("percent", 0),
                "speed": data.get("speed", 0),
                "speed_formatted": data.get("speed_formatted", ""),
                "downloaded": data.get("downloaded", 0),
                "file_size": data.get("file_size", 0),
            })

        await engine.execute(progress_callback=on_progress)

        entry.update({
            "status": "completed", "percent": 100, "speed": 0,
            "filename": engine.filename, "filepath": engine.filepath,
            "file_hash": getattr(engine, "file_hash", None),
            "completed_at": time.time(),
        })
        log.info(f"API download completed: {dl_id} -> {engine.filepath}")

    except PermanentDownloadError as e:
        entry.update({"status": "failed", "error": str(e)})
        log.error(f"API download failed (permanent): {dl_id}: {e}")
    except Exception as e:
        entry.update({"status": "failed", "error": str(e)})
        log.error(f"API download failed: {dl_id}: {e}")


async def handle_status_all(request):
    downloads = []
    for dl in _active_downloads.values():
        downloads.append({k: v for k, v in dl.items() if not k.startswith("_")})
    return web.json_response({"downloads": downloads})


async def handle_status_one(request):
    dl_id = request.match_info["download_id"]
    dl = _active_downloads.get(dl_id)
    if not dl:
        return web.json_response({"error": "Download not found"}, status=404)
    return web.json_response({k: v for k, v in dl.items() if not k.startswith("_")})


async def handle_cancel(request):
    dl_id = request.match_info["download_id"]
    dl = _active_downloads.get(dl_id)
    if not dl:
        return web.json_response({"error": "Download not found"}, status=404)
    dl["status"] = "cancelled"
    return web.json_response({"download_id": dl_id, "status": "cancelled"})


async def handle_scan(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)

    url = body.get("url")
    if not url:
        return web.json_response({"error": "Missing 'url' field"}, status=400)

    scanner = WebsiteScanner(url)
    resources = await scanner.scan()

    return web.json_response({
        "url": url, "resource_count": len(resources), "resources": resources,
    })


async def handle_crawl(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)

    url = body.get("url")
    if not url:
        return web.json_response({"error": "Missing 'url' field"}, status=400)

    max_depth = body.get("max_depth", 3)
    max_pages = body.get("max_pages", 500)

    crawler = SiteCrawler(url, max_depth=max_depth, max_pages=max_pages)
    pages = await crawler.crawl()

    return web.json_response({
        "url": url, "page_count": len(pages), "pages": pages,
    })


async def handle_batch_download(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body"}, status=400)

    urls = body.get("urls", [])
    if not urls:
        return web.json_response({"error": "Missing 'urls' array"}, status=400)

    cfg = Config().load()
    dest = body.get("dest", cfg.get("download_dir"))
    connections = body.get("connections", cfg.get("max_connections_per_download", 32))
    organize = body.get("organize", True)
    naming_rule = body.get("naming_rule")

    results = []
    for item in urls:
        if isinstance(item, str):
            url = item
            subfolder = None
            fname = None
        else:
            url = item.get("url")
            subfolder = item.get("subfolder")
            fname = item.get("filename")

        if not url:
            continue

        dl_id = _make_id(url)

        final_dest = dest
        if subfolder:
            final_dest = os.path.join(dest, subfolder)
        elif organize and naming_rule:
            from .utils import build_subfolder_from_rule
            final_dest = os.path.join(dest, build_subfolder_from_rule(url, naming_rule))
        elif organize:
            from .utils import auto_organize_path
            final_dest = os.path.join(dest, auto_organize_path(url))

        os.makedirs(final_dest, exist_ok=True)

        _active_downloads[dl_id] = {
            "id": dl_id, "url": url, "dest": final_dest,
            "filename": fname, "status": "queued",
            "percent": 0, "speed": 0, "speed_formatted": "",
            "downloaded": 0, "file_size": 0,
            "started_at": time.time(), "error": None,
        }

        asyncio.create_task(_run_api_download(dl_id, url, final_dest, connections, fname))
        results.append({"download_id": dl_id, "url": url, "dest": final_dest})

    return web.json_response({"started": len(results), "downloads": results}, status=201)


# ── API Server ──

def create_api_app():
    """Create the aiohttp web application with all API routes."""
    app = web.Application()
    app.router.add_get("/api/health", handle_health)
    app.router.add_post("/api/download", handle_download)
    app.router.add_post("/api/batch", handle_batch_download)
    app.router.add_post("/api/scan", handle_scan)
    app.router.add_post("/api/crawl", handle_crawl)
    app.router.add_get("/api/status", handle_status_all)
    app.router.add_get("/api/status/{download_id}", handle_status_one)
    app.router.add_delete("/api/download/{download_id}", handle_cancel)
    return app


def start_api_server(host="0.0.0.0", port=8420):
    """Start the REST API server."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s: %(message)s",
        datefmt="%H:%M:%S",
    )
    log.info(f"Starting Frostflow REST API on {host}:{port}")
    app = create_api_app()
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
    dl.add_argument("--output", "-o", help="Output directory")
    dl.add_argument("--filename", "-f", help="Custom output filename")
    dl.add_argument("--allow-web-page", action="store_true", help="Save the reply even if the site sends a web page in place of the file")
    dl.add_argument("--headers", "-H", action="append", metavar="KEY:VALUE", help="Custom headers (repeatable)")
    dl.add_argument("--json", action="store_true", help="Output progress as JSON lines")
    dl.add_argument("--quiet", "-q", action="store_true", help="Suppress all output except errors")
    dl.add_argument("--on-complete", metavar="CMD", help="Command to run after successful download")
    dl.add_argument("--on-error", metavar="CMD", help="Command to run on error")

    # ── batch ──
    bt = sub.add_parser("batch", help="Download URLs from a text file")
    bt.add_argument("file", help="Text file with URLs (one per line)")
    bt.add_argument("--parallel", "-p", type=int, default=3, help="Concurrent downloads (default: 3)")
    bt.add_argument("--connections", "-c", type=int, help="Connections per download (default: 32)")
    bt.add_argument("--output", "-o", help="Output directory")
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
    sc.add_argument("--output", "-o", help="Output directory (for --download)")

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
    pl.add_argument("--audio-only", action="store_true", help="Extract audio only as MP3")
    pl.add_argument("--json", action="store_true", help="Output as JSON")
    pl.add_argument("--select", metavar="N,N,N", help="Download specific video indices (e.g., 1,3,5 or 1-5)")
    pl.add_argument("--output", "-o", help="Output directory")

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
    hi.add_argument("--last", type=int, default=20, help="Show last N downloads (default: 20)")
    hi.add_argument("--export", choices=["csv", "json"], help="Export format")
    hi.add_argument("--output", dest="export_output", help="Export file path")

    # ── server ──
    sv = sub.add_parser("server", help="Start REST API server")
    sv.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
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
        return _error_panel("Unexpected Error", str(e))
