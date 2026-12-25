"""Download scheduler for Frostflow.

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
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from .utils import try_lock_file

logger = logging.getLogger(__name__)

SCHEDULE_DIR = os.path.join(os.path.expanduser("~"), ".frostflow")
SCHEDULE_PATH = os.path.join(SCHEDULE_DIR, "schedule.json")

# How often the background thread checks for due downloads (seconds)
CHECK_INTERVAL = 5

# An entry this late when the app starts is reported as missed, not run
MISSED_AFTER = timedelta(minutes=5)


def parse_time(text: str) -> datetime:
    """Read an ISO time as aware UTC.

    The page sends UTC ending in Z, which Python 3.10 cannot parse. Entries saved
    by older versions have no offset and mean local time.
    """
    dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc)  # a naive value is taken as local time


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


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
        self._lease = None  # held by the one process that runs the timer
        self._data_lock = threading.RLock()  # page calls and the timer thread share the list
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
        except (ValueError, OSError) as exc:  # bad JSON or bad UTF-8
            logger.warning("Could not load schedule file: %s", exc)
            self._schedules = []
            try:  # keep the bad file, the next save would erase it
                os.replace(SCHEDULE_PATH, SCHEDULE_PATH + ".bad")
            except OSError:
                pass

    def _save(self):
        """Persist schedule list to JSON."""
        with self._data_lock:
            os.makedirs(SCHEDULE_DIR, exist_ok=True)
            try:
                with open(SCHEDULE_PATH + ".tmp", "w", encoding="utf-8") as f:
                    json.dump(self._schedules, f, indent=2, default=str)
                os.replace(SCHEDULE_PATH + ".tmp", SCHEDULE_PATH)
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
            "status": "pending",       # pending | missed | running | completed | cancelled
            "created_at": datetime.now().isoformat(),
            "last_run_at": None,
            "run_count": 0,
        }

        with self._data_lock:
            self._schedules.append(entry)
            self._schedules.sort(key=lambda e: e.get("priority", 0), reverse=True)
            self._save()
        logger.info("Scheduled download %s for %s: %s", schedule_id, scheduled_time, url)
        return schedule_id

    def cancel_scheduled(self, schedule_id: str) -> bool:
        """Cancel a scheduled download by its ID.

        Returns True if found and cancelled, False otherwise.
        """
        for entry in self.get_scheduled():
            if entry["id"] == schedule_id and entry["status"] in ("pending", "missed"):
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
        with self._data_lock:
            return list(self._schedules)

    def get_open(self) -> list:
        """Entries the user still has to know about: waiting or missed."""
        return [e for e in self.get_scheduled() if e["status"] in ("pending", "missed")]

    def run_now(self, schedule_id: str) -> bool:
        """Start a waiting or missed entry at once."""
        for entry in self.get_open():
            if entry["id"] == schedule_id and self._download_callback:
                self._execute_entry(entry, self._download_callback)
                return True
        return False

    def get_pending(self) -> list:
        """Return only pending (not yet run / not cancelled) schedules."""
        return [e for e in self._schedules if e["status"] == "pending"]

    def get_next_scheduled(self) -> Optional[dict]:
        """Return the next pending download that is due soonest.

        Idle-type schedules are excluded (they are handled separately).
        """
        candidates = []
        for entry in self._schedules:
            if entry["status"] != "pending":
                continue
            if entry["scheduled_time"] == "idle":
                continue
            try:
                candidates.append((parse_time(entry["scheduled_time"]), entry))
            except (ValueError, TypeError, OverflowError, OSError):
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

        now = utc_now()
        due_entries = []

        for entry in self.get_scheduled():
            if entry["status"] != "pending":
                continue
            if entry["scheduled_time"] == "idle":
                # Idle downloads handled separately via check_idle()
                continue
            try:
                dt = parse_time(entry["scheduled_time"])
            except (ValueError, TypeError, OverflowError, OSError):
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
            return True
        os.makedirs(SCHEDULE_DIR, exist_ok=True)
        self._lease = try_lock_file(SCHEDULE_PATH + ".lock")
        if self._lease is None:
            logger.debug("Another FrostFlow window runs the schedule")
            return False
        self._load()  # the last holder may have changed the file

        self._download_callback = download_callback
        self._mark_missed()
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop, daemon=True, name="DownloadScheduler"
        )
        self._thread.start()
        logger.info("Download scheduler started (check every %ds)", CHECK_INTERVAL)
        return True

    def stop(self):
        """Stop the background scheduler thread."""
        self._stop_event.set()
        if self._thread:
            self._thread.join(timeout=CHECK_INTERVAL + 5)
            self._thread = None
        if self._lease:
            self._lease.close()
            self._lease = None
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

    def _mark_missed(self):
        """Settle entries whose time passed while the app was closed.

        Without this, the first start after an update would download every old
        entry at once. One-time entries wait for the user, recurring ones move on.
        """
        now = utc_now()
        with self._data_lock:
            for entry in self._schedules:
                if entry["status"] not in ("pending", "running") or entry["scheduled_time"] == "idle":
                    continue
                try:
                    late = now - parse_time(entry["scheduled_time"]) > MISSED_AFTER
                except (ValueError, TypeError, OverflowError, OSError):
                    late = True
                if entry["status"] == "running" or late:
                    entry["status"] = "missed"
                    if entry.get("recurrence"):
                        self._reschedule(entry, entry["recurrence"])
            self._save()

    def _execute_entry(self, entry: dict, callback: Callable):
        """Run a single scheduled download and update its status."""
        with self._data_lock:
            if entry["status"] not in ("pending", "missed"):
                return  # already started by the other caller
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
            entry["status"] = "missed"  # shown to the user, not retried in a loop

        # Handle recurrence
        recurrence = entry.get("recurrence")
        if recurrence and entry["status"] == "completed":
            self._reschedule(entry, recurrence)

        self._save()

    def _reschedule(self, entry: dict, recurrence: str):
        """Set the next scheduled_time based on recurrence pattern."""
        try:
            # Step in local time, so "daily at 03:00" stays 03:00 when clocks change
            current_dt = parse_time(entry["scheduled_time"]).astimezone().replace(tzinfo=None)
        except (ValueError, TypeError, OverflowError, OSError):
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

        entry["scheduled_time"] = next_dt.astimezone(timezone.utc).isoformat()
        entry["status"] = "pending"
        logger.info("Rescheduled %s for %s (%s)", entry["id"], next_dt.isoformat(), recurrence)
