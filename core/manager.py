import asyncio
import logging
import os
import time
from .config import Config
from .engine import SwarmEngine, DownloadError
from .extractors import analyze_url, download_with_ytdlp, is_video_site
from .state_manager import StateManager
from .utils import get_category_folder, format_size

log = logging.getLogger("frostflow.manager")


class DownloadItem:
    """Represents a download in the queue."""

    def __init__(self, url, dest_folder=None, priority=0, format_selector="best"):
        self.url = url
        self.dest_folder = dest_folder
        self.priority = priority
        self.format_selector = format_selector
        self.engine = None
        self.status = "queued"
        self.error = None
        self.added_at = time.time()

    @property
    def download_id(self):
        return self.engine.download_id if self.engine else None

    @property
    def filename(self):
        return self.engine.filename if self.engine else self.url.split("/")[-1]


class DownloadManager:
    """Manages download queue, concurrency, priorities, and scheduling."""

    def __init__(self, progress_callback=None):
        self.cfg = Config().load()
        self.state = StateManager()
        self._queue = asyncio.PriorityQueue()
        self._active = {}  # download_id -> DownloadItem
        self._all_items = {}  # download_id -> DownloadItem
        self._progress_callback = progress_callback
        self._max_concurrent = self.cfg.get("max_concurrent_downloads", 5)
        self._semaphore = asyncio.Semaphore(self._max_concurrent)
        self._running = False
        self._worker_task = None
        self._counter = 0  # tie-breaker for priority queue

    async def start(self):
        """Initialize and start the download manager."""
        await self.state.init_db()
        self._running = True
        self._worker_task = asyncio.create_task(self._process_queue())
        log.info("Download manager started")

    async def stop(self):
        """Stop the manager and pause all active downloads."""
        self._running = False
        for item in self._active.values():
            if item.engine:
                item.engine.cancel()
        if self._worker_task:
            self._worker_task.cancel()
            try:
                await self._worker_task
            except asyncio.CancelledError:
                pass
        log.info("Download manager stopped")

    async def add_download(self, url, dest_folder=None, priority=0,
                           format_selector="best"):
        """Add a URL to the download queue. Returns download info."""
        cfg = self.cfg
        if not dest_folder:
            dest_folder = cfg.get("download_dir")

        item = DownloadItem(url, dest_folder, priority, format_selector)

        # Analyze URL to determine strategy
        analysis = await analyze_url(url)

        if analysis["strategy"] == "ytdlp" and analysis.get("requires_ytdlp"):
            item._analysis = analysis
        else:
            item._analysis = analysis

        self._counter += 1
        # Negate priority so higher priority = processed first
        await self._queue.put((-priority, self._counter, item))

        if self._progress_callback:
            self._progress_callback({
                "event": "queued",
                "url": url,
                "status": "queued",
                "position": self._queue.qsize(),
            })

        return {"queued": True, "url": url, "position": self._queue.qsize()}

    async def _process_queue(self):
        """Main worker loop: pull items from queue and download them."""
        while self._running:
            try:
                priority, counter, item = await asyncio.wait_for(
                    self._queue.get(), timeout=1.0
                )
            except asyncio.TimeoutError:
                continue
            except asyncio.CancelledError:
                break

            asyncio.create_task(self._execute_download(item))

    async def _execute_download(self, item):
        """Execute a single download with concurrency control."""
        async with self._semaphore:
            try:
                item.status = "downloading"
                analysis = getattr(item, "_analysis", {})

                if analysis.get("requires_ytdlp"):
                    await self._execute_ytdlp_download(item)
                else:
                    await self._execute_direct_download(item)

            except Exception as e:
                item.status = "error"
                item.error = str(e)
                log.error(f"Download failed: {item.url} - {e}")

    async def _execute_direct_download(self, item):
        """Direct download using SwarmEngine."""
        dest = item.dest_folder
        cfg = self.cfg

        # Auto-categorize into subfolder
        if cfg.get("auto_categorize"):
            # We'll determine category after probe; use base dest for now
            pass

        engine = SwarmEngine(
            url=item.url,
            dest_folder=dest,
            connections=cfg.get("max_connections_per_download", 32),
        )
        item.engine = engine

        dl_id = engine.download_id
        self._active[dl_id] = item
        self._all_items[dl_id] = item

        def on_progress(data):
            data["event"] = "progress"
            if self._progress_callback:
                self._progress_callback(data)

        try:
            await engine.execute(progress_callback=on_progress)
            item.status = "completed"

            # Move to category folder if enabled
            if cfg.get("auto_categorize") and engine.filename:
                cat_folder = get_category_folder(engine.filename)
                if cat_folder:
                    cat_path = os.path.join(dest, cat_folder)
                    os.makedirs(cat_path, exist_ok=True)
                    new_path = os.path.join(cat_path, engine.filename)
                    if engine.filepath != new_path and os.path.exists(engine.filepath):
                        try:
                            os.rename(engine.filepath, new_path)
                            log.info(f"Categorized: {engine.filename} -> {cat_folder}/")
                        except OSError:
                            pass

            if self._progress_callback:
                self._progress_callback({
                    "event": "completed",
                    "download_id": dl_id,
                    "filename": engine.filename,
                    "file_size": engine.file_size,
                    "status": "completed",
                })

        except DownloadError as e:
            item.status = "error"
            item.error = str(e)
            if self._progress_callback:
                self._progress_callback({
                    "event": "error",
                    "download_id": dl_id,
                    "filename": engine.filename,
                    "error": str(e),
                    "status": "error",
                })
        finally:
            self._active.pop(dl_id, None)

    async def _execute_ytdlp_download(self, item):
        """Download using yt-dlp for video sites."""
        def on_progress(data):
            data["event"] = "progress"
            data["url"] = item.url
            if self._progress_callback:
                self._progress_callback(data)

        result = await download_with_ytdlp(
            item.url, item.dest_folder,
            format_selector=item.format_selector,
            progress_callback=on_progress,
        )

        if result.get("success"):
            item.status = "completed"
            if self._progress_callback:
                self._progress_callback({
                    "event": "completed",
                    "url": item.url,
                    "filename": result.get("filename", ""),
                    "status": "completed",
                })
        else:
            item.status = "error"
            item.error = result.get("error", "Unknown error")
            if self._progress_callback:
                self._progress_callback({
                    "event": "error",
                    "url": item.url,
                    "error": item.error,
                    "status": "error",
                })

    # ── Public Controls ──

    async def pause_download(self, download_id):
        item = self._active.get(download_id)
        if item and item.engine:
            item.engine.cancel()
            item.status = "paused"
            return True
        return False

    async def resume_download(self, download_id):
        """Resume a paused/failed download."""
        dl = await self.state.get_download(download_id)
        if not dl:
            return False
        return await self.add_download(dl["url"], os.path.dirname(dl["filepath"]))

    async def cancel_download(self, download_id):
        item = self._active.get(download_id)
        if item and item.engine:
            item.engine.cancel()
            item.status = "cancelled"
            await self.state.update_download_status(download_id, "cancelled")
            self._active.pop(download_id, None)
            return True
        return False

    async def remove_download(self, download_id, delete_file=False):
        await self.cancel_download(download_id)
        dl = await self.state.get_download(download_id)
        if dl and delete_file and os.path.exists(dl["filepath"]):
            try:
                os.remove(dl["filepath"])
            except OSError:
                pass
        await self.state.delete_download(download_id)
        self._all_items.pop(download_id, None)
        return True

    async def get_active_downloads(self):
        return [
            {
                "download_id": dl_id,
                "url": item.url,
                "filename": item.filename,
                "status": item.status,
                "progress": item.engine.progress if item.engine else 0,
            }
            for dl_id, item in self._active.items()
        ]

    async def get_queue_status(self):
        return {
            "active": len(self._active),
            "queued": self._queue.qsize(),
            "max_concurrent": self._max_concurrent,
        }

    def set_bandwidth_limit(self, bytes_per_sec):
        """Set global bandwidth limit."""
        for item in self._active.values():
            if item.engine:
                item.engine.bandwidth_limiter.rate_limit = bytes_per_sec
        self.cfg.set("bandwidth_limit", bytes_per_sec)

    def set_max_concurrent(self, count):
        self._max_concurrent = count
        self._semaphore = asyncio.Semaphore(count)
        self.cfg.set("max_concurrent_downloads", count)
