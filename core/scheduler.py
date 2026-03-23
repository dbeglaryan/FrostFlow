"""Download scheduler for Omni-Downloader.

Supports one-time and recurring scheduled downloads with persistent JSON
storage and a background check thread. Uses the singleton pattern consistent
with StateManager and Config.
"""

import os
import json
import uuid
import time
import threading
import logging
from datetime import datetime, timedelta
from typing import Callable, Optional

logger = logging.getLogger(__name__)

SCHEDULE_DIR = os.path.join(os.path.expanduser("~"), ".omni-downloader")
SCHEDULE_PATH = os.path.join(SCHEDULE_DIR, "schedule.json")

# How often the background thread checks for due downloads (seconds)
CHECK_INTERVAL = 30


class DownloadScheduler:
    """Singleton scheduler for timed and recurring downloads.

    Usage::

        scheduler = DownloadScheduler()
        sid = scheduler.schedule_download(
            url="https://example.com/file.zip",
            scheduled_time="2026-03-22T03:00:00",
        )
        scheduler.start(download_callback=my_download_fn)
        # ...
        scheduler.stop()
    """

    _instance = None
    _lock = threading.Lock()

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._initialized = False
        return cls._instance

    def __init__(self):
        if self._initialized:
            return
        self._schedules: list[dict] = []
        self._thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._download_callback: Optional[Callable] = None
        self._file_lock = threading.Lock()
        self._load()
        self._initialized = True

    # ───────────────────── Persistence ─────────────────────

    def _load(self):
        """Load schedule from JSON file."""
        if not os.path.isfile(SCHEDULE_PATH):
            self._schedules = []
            return
        try:
            with open(SCHEDULE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._schedules = data if isinstance(data, list) else []
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning("Could not load schedule file: %s", exc)
            self._schedules = []

    def _save(self):
        """Persist schedule list to JSON."""
        with self._file_lock:
            os.makedirs(SCHEDULE_DIR, exist_ok=True)
            try:
                with open(SCHEDULE_PATH, "w", encoding="utf-8") as f:
                    json.dump(self._schedules, f, indent=2, default=str)
            except OSError as exc:
                logger.error("Could not save schedule file: %s", exc)

    # ───────────────────── Public API ──────────────────────

    def schedule_download(
        self,
        url: str,
        scheduled_time: str,
        dest_folder: str = None,
        naming_rule: str = "",
        priority: int = 0,
        recurrence: str = None,
        bandwidth_threshold: int = 0,
    ) -> str:
        """Add a download to the schedule.

        Args:
            url: The URL to download.
            scheduled_time: ISO-format datetime string (e.g. "2026-03-22T03:00:00").
                            Use "idle" to trigger when bandwidth is below threshold.
            dest_folder: Override destination folder. None = use default from config.
            naming_rule: Subfolder naming rule (passed through to download).
            priority: Higher number = higher priority (default 0).
            recurrence: Optional recurrence pattern. Supported values:
                        "daily", "weekly", "hourly", or None for one-time.
            bandwidth_threshold: Bytes/sec. When > 0 and scheduled_time is "idle",
                                 trigger download when current bandwidth < this value.

        Returns:
            A unique schedule_id string.
        """
        schedule_id = uuid.uuid4().hex[:12]

        entry = {
            "id": schedule_id,
            "url": url,
            "scheduled_time": scheduled_time,
            "dest_folder": dest_folder,
            "naming_rule": naming_rule,
            "priority": priority,
            "recurrence": recurrence,
            "bandwidth_threshold": bandwidth_threshold,
            "status": "pending",       # pending | running | completed | cancelled
            "created_at": datetime.now().isoformat(),
            "last_run_at": None,
            "run_count": 0,
        }

        self._schedules.append(entry)
        self._schedules.sort(key=lambda e: e.get("priority", 0), reverse=True)
        self._save()
        logger.info("Scheduled download %s for %s: %s", schedule_id, scheduled_time, url)
        return schedule_id

    def cancel_scheduled(self, schedule_id: str) -> bool:
        """Cancel a scheduled download by its ID.

        Returns True if found and cancelled, False otherwise.
        """
        for entry in self._schedules:
            if entry["id"] == schedule_id and entry["status"] == "pending":
                entry["status"] = "cancelled"
                self._save()
                logger.info("Cancelled scheduled download %s", schedule_id)
                return True
        return False

    def remove_scheduled(self, schedule_id: str) -> bool:
        """Permanently remove a schedule entry."""
        before = len(self._schedules)
        self._schedules = [e for e in self._schedules if e["id"] != schedule_id]
        if len(self._schedules) < before:
            self._save()
            return True
        return False

    def get_scheduled(self) -> list:
        """Return all scheduled downloads (all statuses)."""
        return list(self._schedules)

    def get_pending(self) -> list:
        """Return only pending (not yet run / not cancelled) schedules."""
        return [e for e in self._schedules if e["status"] == "pending"]

    def get_next_scheduled(self) -> Optional[dict]:
        """Return the next pending download that is due soonest.

        Idle-type schedules are excluded (they are handled separately).
        """
        now = datetime.now()
        candidates = []
        for entry in self._schedules:
            if entry["status"] != "pending":
                continue
            if entry["scheduled_time"] == "idle":
                continue
            try:
                dt = datetime.fromisoformat(entry["scheduled_time"])
                candidates.append((dt, entry))
            except (ValueError, TypeError):
                continue

        if not candidates:
            return None

        candidates.sort(key=lambda x: x[0])
        return candidates[0][1]

    def check_and_run(self, download_callback: Callable = None):
        """Check for due downloads and execute them via callback.

        Args:
            download_callback: Callable(url, dest_folder, naming_rule) that
                               initiates the download. If None, uses the
                               callback registered via start().
        """
        cb = download_callback or self._download_callback
        if cb is None:
            return

        now = datetime.now()
        due_entries = []

        for entry in self._schedules:
            if entry["status"] != "pending":
                continue
            if entry["scheduled_time"] == "idle":
                # Idle downloads handled separately via check_idle()
                continue
            try:
                dt = datetime.fromisoformat(entry["scheduled_time"])
            except (ValueError, TypeError):
                continue

            if dt <= now:
                due_entries.append(entry)

        # Sort by priority (highest first)
        due_entries.sort(key=lambda e: e.get("priority", 0), reverse=True)

        for entry in due_entries:
            self._execute_entry(entry, cb)

    def check_idle(self, current_bandwidth: float, download_callback: Callable = None):
        """Run idle-type downloads if current bandwidth is below threshold.

        Args:
            current_bandwidth: Current bandwidth usage in bytes/sec.
            download_callback: Download function.
        """
        cb = download_callback or self._download_callback
        if cb is None:
            return

        for entry in self._schedules:
            if entry["status"] != "pending":
                continue
            if entry["scheduled_time"] != "idle":
                continue
            threshold = entry.get("bandwidth_threshold", 0)
            if threshold > 0 and current_bandwidth < threshold:
                self._execute_entry(entry, cb)

    # ───────────────────── Background thread ───────────────

    def start(self, download_callback: Callable):
        """Start the background scheduler thread.

        Args:
            download_callback: Callable(url, dest_folder, naming_rule) invoked
                               when a scheduled download becomes due.
        """
        if self._thread and self._thread.is_alive():
            logger.warning("Scheduler is already running")
            return

        self._download_callback = download_callback
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="DownloadScheduler"
        )
        self._thread.start()
        logger.info("Download scheduler started (check every %ds)", CHECK_INTERVAL)

    def stop(self):
        """Stop the background scheduler thread."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=CHECK_INTERVAL + 5)
            self._thread = None
        logger.info("Download scheduler stopped")

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _run_loop(self):
        """Background loop: check for due downloads every CHECK_INTERVAL seconds."""
        while not self._stop_event.is_set():
            try:
                self.check_and_run()
            except Exception as exc:
                logger.error("Scheduler check error: %s", exc)
            self._stop_event.wait(CHECK_INTERVAL)

    # ───────────────────── Internal helpers ─────────────────

    def _execute_entry(self, entry: dict, callback: Callable):
        """Run a single scheduled download and update its status."""
        entry["status"] = "running"
        self._save()

        url = entry["url"]
        dest = entry.get("dest_folder")
        rule = entry.get("naming_rule", "")

        logger.info("Executing scheduled download %s: %s", entry["id"], url)

        try:
            callback(url, dest, rule)
            entry["status"] = "completed"
            entry["last_run_at"] = datetime.now().isoformat()
            entry["run_count"] = entry.get("run_count", 0) + 1
        except Exception as exc:
            logger.error("Scheduled download %s failed: %s", entry["id"], exc)
            entry["status"] = "pending"  # allow retry

        # Handle recurrence
        recurrence = entry.get("recurrence")
        if recurrence and entry["status"] == "completed":
            self._reschedule(entry, recurrence)

        self._save()

    def _reschedule(self, entry: dict, recurrence: str):
        """Set the next scheduled_time based on recurrence pattern."""
        try:
            current_dt = datetime.fromisoformat(entry["scheduled_time"])
        except (ValueError, TypeError):
            current_dt = datetime.now()

        deltas = {
            "hourly": timedelta(hours=1),
            "daily":  timedelta(days=1),
            "weekly": timedelta(weeks=1),
        }

        delta = deltas.get(recurrence)
        if delta is None:
            logger.warning("Unknown recurrence '%s' for %s", recurrence, entry["id"])
            return

        next_dt = current_dt + delta
        # Ensure next run is in the future
        now = datetime.now()
        while next_dt <= now:
            next_dt += delta

        entry["scheduled_time"] = next_dt.isoformat()
        entry["status"] = "pending"
        logger.info("Rescheduled %s for %s (%s)", entry["id"], next_dt.isoformat(), recurrence)
