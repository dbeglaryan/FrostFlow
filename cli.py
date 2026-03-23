import asyncio
import argparse
import logging
import os
import sys
import time
from core.engine import SwarmEngine, DownloadError
from core.config import Config
from core.state_manager import StateManager
from core.extractors import analyze_url, download_with_ytdlp
from core.utils import format_size, format_speed, format_eta

# ── Terminal Colors ──

class C:
    RESET = "\033[0m"
    BOLD = "\033[1m"
    DIM = "\033[2m"
    CYAN = "\033[36m"
    GREEN = "\033[32m"
    RED = "\033[31m"
    YELLOW = "\033[33m"
    WHITE = "\033[97m"
    BG_BAR = "\033[48;5;236m"
    BG_FILL = "\033[48;5;44m"


def print_banner():
    print(f"""
{C.CYAN}{C.BOLD}   ____                  _
  / __ \\____ ___  ____  (_)
 / / / / __ `__ \\/ __ \\/ /
/ /_/ / / / / / / / / / /
\\____/_/ /_/ /_/_/ /_/_/  {C.WHITE}Downloader Pro v2.0{C.RESET}
{C.DIM}  Swarm Engine | Parallel Chunks | Auto Resume{C.RESET}
""")


def render_progress_bar(percent, width=40):
    filled = int(width * percent / 100)
    bar = f"{C.BG_FILL}{' ' * filled}{C.RESET}{C.BG_BAR}{' ' * (width - filled)}{C.RESET}"
    return bar


class CLIProgressTracker:
    def __init__(self):
        self.last_line_count = 0

    def update(self, data):
        percent = data.get("percent", 0)
        speed = data.get("speed_formatted", "--")
        eta = data.get("eta_formatted", "--:--")
        filename = data.get("filename", "")
        downloaded = data.get("downloaded", 0)
        file_size = data.get("file_size", 0)
        conns = data.get("connections", 0)
        status = data.get("status", "")

        if status == "error":
            print(f"\r{C.RED}Error: {data.get('error', 'Unknown')}{C.RESET}")
            return

        bar = render_progress_bar(percent)
        size_text = f"{format_size(downloaded)}/{format_size(file_size)}" if file_size > 0 else format_size(downloaded)

        line = (
            f"\r  {bar} {C.BOLD}{percent:3d}%{C.RESET} "
            f"{C.CYAN}{speed:>10s}{C.RESET} "
            f"{C.DIM}ETA {eta}{C.RESET} "
            f"{C.DIM}[{conns} conns]{C.RESET} "
            f"{C.DIM}{size_text}{C.RESET}   "
        )
        sys.stdout.write(line)
        sys.stdout.flush()


async def download_url(url, dest, connections, format_sel="best"):
    cfg = Config().load()
    state = StateManager()
    await state.init_db()

    analysis = await analyze_url(url)

    if analysis.get("requires_ytdlp"):
        print(f"  {C.YELLOW}Video detected{C.RESET} — using yt-dlp extractor")
        tracker = CLIProgressTracker()
        result = await download_with_ytdlp(
            url, dest, format_selector=format_sel,
            progress_callback=tracker.update
        )
        print()
        if result.get("success"):
            print(f"  {C.GREEN}{C.BOLD}Done!{C.RESET} {result.get('filename', '')}")
        else:
            print(f"  {C.RED}Failed: {result.get('error', 'Unknown')}{C.RESET}")
        return

    engine = SwarmEngine(url=url, dest_folder=dest, connections=connections)
    tracker = CLIProgressTracker()

    print(f"  {C.DIM}URL:{C.RESET}  {url}")

    def on_progress(data):
        tracker.update(data)

    start = time.time()
    try:
        await engine.execute(progress_callback=on_progress)
        duration = time.time() - start
        avg_speed = engine.file_size / max(duration, 0.001) if engine.file_size > 0 else 0
        print()
        print(f"  {C.GREEN}{C.BOLD}Done!{C.RESET} {engine.filename}")
        print(f"  {C.DIM}{format_size(engine.file_size)} in {format_eta(duration)} "
              f"({format_speed(avg_speed)} avg){C.RESET}")
    except DownloadError as e:
        print()
        print(f"  {C.RED}{C.BOLD}Failed:{C.RESET} {e}")
        sys.exit(1)


def main():
    parser = argparse.ArgumentParser(
        prog="omni",
        description="Omni-Downloader Pro — Blazing-fast parallel download engine",
    )
    subparsers = parser.add_subparsers(dest="command")

    # Download command
    dl_parser = subparsers.add_parser("download", aliases=["dl", "get"],
                                       help="Download a file")
    dl_parser.add_argument("url", help="URL to download")
    dl_parser.add_argument("-o", "--output", help="Output directory",
                           default=None)
    dl_parser.add_argument("-c", "--connections", type=int, default=None,
                           help="Number of parallel connections (default: auto)")
    dl_parser.add_argument("-f", "--format", default="best",
                           help="Video format selector (yt-dlp syntax)")

    # History command
    hist_parser = subparsers.add_parser("history", help="Show download history")
    hist_parser.add_argument("--clear", action="store_true",
                             help="Clear download history")
    hist_parser.add_argument("-n", "--limit", type=int, default=20,
                             help="Number of entries to show")

    # Config command
    cfg_parser = subparsers.add_parser("config", help="Show/edit configuration")
    cfg_parser.add_argument("--set", nargs=2, metavar=("KEY", "VALUE"),
                            help="Set a config value")
    cfg_parser.add_argument("--show", action="store_true",
                            help="Show current configuration")

    # GUI command
    subparsers.add_parser("gui", help="Launch the GUI")

    args = parser.parse_args()

    if args.command in ("download", "dl", "get"):
        cfg = Config().load()
        print_banner()
        dest = args.output or cfg.get("download_dir")
        conns = args.connections or cfg.get("max_connections_per_download", 32)
        asyncio.run(download_url(args.url, dest, conns, args.format))

    elif args.command == "history":
        asyncio.run(_show_history(args))

    elif args.command == "config":
        _handle_config(args)

    elif args.command == "gui":
        from main import start_gui
        start_gui()

    else:
        # No command — if URL-like argument, download it; otherwise show help
        if len(sys.argv) > 1 and (sys.argv[1].startswith("http") or sys.argv[1].startswith("magnet:")):
            cfg = Config().load()
            print_banner()
            dest = cfg.get("download_dir")
            conns = cfg.get("max_connections_per_download", 32)
            asyncio.run(download_url(sys.argv[1], dest, conns))
        else:
            print_banner()
            parser.print_help()


async def _show_history(args):
    state = StateManager()
    await state.init_db()

    if args.clear:
        await state.clear_history()
        print(f"  {C.GREEN}History cleared.{C.RESET}")
        return

    history = await state.get_history(args.limit)
    if not history:
        print(f"  {C.DIM}No download history.{C.RESET}")
        return

    print(f"\n  {C.BOLD}Download History{C.RESET}\n")
    for entry in history:
        ts = time.strftime("%Y-%m-%d %H:%M", time.localtime(entry["completed_at"]))
        print(f"  {C.DIM}{ts}{C.RESET}  {entry['filename']}")
        print(f"           {C.DIM}{format_size(entry.get('file_size', 0))} | "
              f"{format_speed(entry.get('avg_speed', 0))} avg{C.RESET}")
    print()


def _handle_config(args):
    cfg = Config().load()
    if args.set:
        key, value = args.set
        # Try to parse as int/float/bool
        if value.lower() in ("true", "false"):
            value = value.lower() == "true"
        else:
            try:
                value = int(value)
            except ValueError:
                try:
                    value = float(value)
                except ValueError:
                    pass
        cfg.set(key, value)
        cfg.save()
        print(f"  {C.GREEN}Set {key} = {value}{C.RESET}")
    elif args.show:
        print(f"\n  {C.BOLD}Configuration{C.RESET}\n")
        for key in sorted(cfg._data.keys()):
            val = cfg._data[key]
            if isinstance(val, dict):
                continue
            print(f"  {C.CYAN}{key:.<40}{C.RESET} {val}")
        print()
    else:
        print(f"  Use --show to display config or --set KEY VALUE to change")


if __name__ == "__main__":
    main()
