"""One job model for the window, the command line and the REST server.

A job is one thing the user asked for: a file, a video, an audio track, a
transcript or a conversion. JobService owns its life: queue, limit, start,
pause, resume, cancel, retry and record. Front ends submit jobs and listen for
changes. They never build an engine or a yt-dlp object themselves.

Every running job has its own OS thread, so no front end event loop ever waits
for one. All methods are safe to call from any thread and return at once,
except shutdown().

    queued -> running -> completed | failed | paused | cancelled
    paused, failed, interrupted, cancelled -> queued   (resume)

"interrupted" means that FrostFlow was closed or crashed while the job was live.
"""

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from collections import deque

from . import state_manager
from .config import Config
from .engine import PermanentDownloadError, WebPageError, discard_saved_part
from .state_manager import StateManager
from .utils import strip_login, try_lock_file

log = logging.getLogger("frostflow.jobs")

STOPPED = ("paused", "failed", "interrupted", "cancelled")
LIVE = ("queued", "running")

# ffmpeg work is limited by the processor, not the network, so it gets its own lane of one
_LOCAL_KINDS = ("convert",)
_RETRY_DELAY = 5  # seconds between automatic retries

# Arguments that decide whether two requests mean the same file
_KEY_ARGS = ("dest", "filename", "format", "muted", "lang", "output", "target")


class JobStopped(Exception):
    """Raised inside a runner when the user paused or cancelled the job."""


class Job:
    def __init__(self, job_id, kind, url, args, title=""):
        self.id = job_id
        self.kind = kind
        self.url = url  # may hold a login: use shown_url for the page, the log and the disk
        self.args = args
        self.title = title or self.shown_url.split("?")[0].rstrip("/").split("/")[-1][:60] or self.shown_url[:60]
        self.status = "queued"
        self.error = None
        self.error_kind = None    # "web_page" when the site sent a page in place of the file
        self.result = {}          # filename, filepath, size, hash, duration, files
        self.progress = {}        # last progress report, replaced as a whole
        self.stop = None          # "pause" or "cancel" once asked for
        self.stop_event = threading.Event()
        self.on_stop = None       # set by a runner that can be interrupted
        self.salvage = None       # set by a runner: save files that did finish, return their paths
        self.work = None          # private folder of a yt-dlp job. Kept for automatic retries
        self.done = threading.Event()  # set whenever the job is not queued or running
        self.failure = None       # the exception behind the status "failed"
        self.created_at = time.time()
        self.ended_at = None
        self.owner = None
        self._listener = None

    @property
    def shown_url(self):
        return strip_login(self.url)

    @property
    def can_pause(self):
        """Stopping yt-dlp would throw its work away, so only plain files can pause."""
        return self.kind == "direct"

    @property
    def key(self):
        parts = {k: self.args.get(k) for k in _KEY_ARGS if self.args.get(k)}
        if parts.get("dest"):
            parts["dest"] = os.path.normcase(parts["dest"])
        return self.kind, self.url, json.dumps(parts, sort_keys=True)

    def check(self):
        """Runners call this between steps."""
        if self.stop:
            raise JobStopped()

    def report(self, data=None, **more):
        """Publish progress. Only the newest report matters."""
        merged = {**(data or {}), **more, "download_id": self.id, "status": "downloading"}
        self.progress = merged
        if self._listener:
            self._listener(merged)

    def snapshot(self):
        return {
            "download_id": self.id, "kind": self.kind, "url": self.shown_url,
            "title": self.result.get("filename") or self.title,
            "status": self.status, "error": self.error, "error_kind": self.error_kind,
            "can_pause": self.can_pause, "progress": self.progress, "ended_at": self.ended_at,
            **{k: self.result.get(k) for k in ("filename", "filepath", "size", "hash")},
        }


class JobService:
    """Queue and registry. One instance per process."""

    def __init__(self, runners=None, limit=None, on_change=None, on_completed=None):
        """
        limit: callable giving the number of downloads that may run at once
        on_change(job): after every status change, on whichever thread made it,
            in order. It must return quickly.
        on_completed(job): once per finished job, on its own thread (hooks, webhooks)
        """
        if runners is None:
            from .runners import RUNNERS as runners
        self.runners = runners
        self.state = StateManager()
        self.state.init_db_sync()
        self._limit = limit or (lambda: Config().get("max_concurrent_downloads", 5))
        self._on_change = on_change or (lambda job: None)
        self._on_completed = on_completed
        self._lock = threading.RLock()
        self._jobs = {}
        self._queue = deque()
        self._running = {"net": 0, "local": 0}
        self._closing = False
        self._owner = _ProcessMark()
        self._import_old_rows()
        self.adopt()

    # ── Requests ──

    def submit(self, kind, url, args=None, title="", on_progress=None):
        """Queue a job and return it.

        Asking again for the same file in the same place returns the job that is
        already live, or continues the one that was paused, interrupted or failed.
        A different folder, name or format is always a separate job.
        """
        args = dict(args or {})
        if args.get("dest"):  # a job may be resumed by a process started elsewhere
            args["dest"] = os.path.abspath(args["dest"])
        job = Job(uuid.uuid4().hex[:16], kind, url, args, title)
        with self._lock:
            same = [old for old in self._jobs.values() if self._same_request(old, job)]
            for old in same:
                if old.status in LIVE:
                    log.info(f"Already in the queue: {job.shown_url}")
                    return old
            for old in reversed(same):
                if old.status in ("paused", "interrupted", "failed"):
                    for secret in ("headers", "proxy"):
                        if not job.args.get(secret):
                            job.args.pop(secret, None)  # keep the ones it already has
                    old.args.update(job.args)
                    old.url = job.url
                    old._listener = on_progress
                    if self.resume(old.id):
                        return old
            job._listener = on_progress
            job.owner = self._owner.token
            self._jobs[job.id] = job
            self._enqueue(job)
        return job

    @staticmethod
    def _same_request(old, new):
        if old.key == new.key:
            return True
        # After a restart the saved link has no login. The engine still continues the
        # file only if the server proves that it is the same one.
        return bool(old.args.get("had_login") and old.url == new.shown_url != new.url
                    and old.key[2] == new.key[2] and old.kind == new.kind)

    def resume(self, job_id, **changes):
        """Continue or retry a stopped job with its original arguments."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in STOPPED or self._closing:
                return False
            if job.status != "cancelled" and not self._claim(job):
                return False
            missing = _missing_secrets(job)
            if missing:
                self._set(job, "failed", f"This download used {missing}, which FrostFlow never saves to disk. "
                          "Add the link again with it to continue.")
                return False
            job.args.update(changes)
            self._enqueue(job)
            return True

    def _claim(self, job):
        """Make this process the owner. False if another one has the job or ended it."""
        mine = job.owner == self._owner.token  # nobody takes a job from a live process
        if mine or self.state.claim_job(job.id, self._owner.token, job.owner):
            job.owner = self._owner.token
            return True
        self._set(job, job.status, "Another FrostFlow window took over this download.", save=False)
        return False

    def pause(self, job_id):
        """Stop a job but keep it. False if it cannot be paused now."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status not in LIVE or job.stop:
                return False
            if job.status == "queued":
                self._queue.remove(job)
                self._set(job, "paused")
            elif job.can_pause:
                self._ask_to_stop(job, "pause")
            else:
                return False
            return True

    def cancel(self, job_id):
        """Stop a job and delete its partial file. False if unknown or finished."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status in ("completed", "cancelled"):
                return False
            if job.status == "running":
                self._ask_to_stop(job, "cancel")
                return True
            if job.status == "queued":
                self._queue.remove(job)
            elif not self._claim(job):  # never delete a file another process writes to
                return False
            self._finish_cancel(job)
            return True

    def remove(self, job_id):
        """Take an ended job off the list. A finished file stays, an unfinished one is deleted."""
        with self._lock:
            job = self._jobs.get(job_id)
            if not job or job.status in LIVE:
                return False
            if job.status not in ("completed", "cancelled") and not self.cancel(job_id):
                return False
            del self._jobs[job_id]
            return True

    def get(self, job_id):
        return self._jobs.get(job_id)

    def jobs(self):
        with self._lock:
            return list(self._jobs.values())

    def kick(self):
        """Start waiting jobs. Call after the limit setting changes."""
        with self._lock:
            waiting = deque()
            while self._queue and not self._closing:
                job = self._queue.popleft()
                lane = self._lane(job)
                room = 1 if lane == "local" else max(1, int(self._limit() or 1))
                if self._running[lane] >= room:
                    waiting.append(job)
                    continue
                self._running[lane] += 1
                self._set(job, "running")
                threading.Thread(target=self._work, args=(job, lane), daemon=True,
                                 name=f"job-{job.id}").start()
            self._queue = waiting + self._queue

    def shutdown(self, timeout=15):
        """Stop everything, keep what can be kept, and wait until it is safely on disk."""
        with self._lock:
            self._closing = True
            live = [j for j in self._jobs.values() if j.status in LIVE]
            for job in live:
                if job.status == "queued":
                    self._set(job, "interrupted")
                elif not job.stop:
                    self._ask_to_stop(job, "pause")
            self._queue.clear()
        deadline = time.monotonic() + timeout
        clean = all([job.done.wait(max(0, deadline - time.monotonic())) for job in live])
        if clean:
            self._owner.release()
        else:  # keep the mark until this process really ends
            log.warning("Some jobs did not stop in time. They will show as interrupted.")
        return clean

    # ── Life of one job ──

    @staticmethod
    def _lane(job):
        return "local" if job.kind in _LOCAL_KINDS else "net"

    def _enqueue(self, job):
        job.stop = job.on_stop = job.error_kind = job.failure = None
        job.stop_event.clear()
        job.done.clear()
        job.progress = {}
        self._queue.append(job)
        self._set(job, "queued")
        self.kick()

    def _set(self, job, status, error=None, save=True):
        """Change status, store it, tell the front end. Holds the lock for order."""
        with self._lock:
            job.status, job.error = status, error
            try:
                if save and status in ("completed", "cancelled"):
                    self.state.delete_job(job.id)
                elif save:
                    self.state.save_job(job.id, job.kind, job.shown_url, _storable(job),
                                        job.title, status, error, job.owner)
            except sqlite3.Error as e:
                # Never stop here: the job would hold its slot and look alive for ever
                log.error(f"Could not save the state of job {job.id}: {e}")
            if status not in LIVE:
                job.ended_at = time.time()
                job.done.set()
            self._on_change(job)

    def _ask_to_stop(self, job, how):
        # Call with the lock held. The order matters: runners set on_stop first and
        # then look at stop. on_stop only passes the request on, it never waits.
        job.stop = how
        job.stop_event.set()
        if job.on_stop:
            job.on_stop(how)

    def _work(self, job, lane):
        status, error, started = "failed", None, time.time()
        try:
            result = self._run_with_retries(job, lane)
            result.setdefault("duration", time.time() - started)
            self._record(job, result)
            status = "completed"
        except JobStopped:
            status = "paused"
        except Exception as e:
            error, job.failure = strip_login(str(e)) or type(e).__name__, e
            job.error_kind = "web_page" if isinstance(e, WebPageError) else None
            log.error(f"Job {job.id} ({job.kind}) failed: {error}", exc_info=not isinstance(e, PermanentDownloadError))
        finally:
            self._clean_up(job)
            with self._lock:
                self._running[lane] -= 1
                if status == "paused" and job.stop == "cancel":
                    self._finish_cancel(job)
                else:
                    if status == "paused" and self._closing:
                        status = "interrupted"
                    self._set(job, status, error)
                self.kick()
        if status == "completed" and self._on_completed:
            threading.Thread(target=self._on_completed, args=(job,), daemon=True).start()

    def _run_with_retries(self, job, lane):
        cfg = Config()
        retries = int(cfg.get("max_retries", 3)) if cfg.get("auto_retry") else 0
        if lane == "local" or job.args.get("playlist"):
            retries = 0  # ffmpeg would fail again, a playlist would start from its first video
        for attempt in range(retries + 1):
            try:
                job.check()
                return self.runners[job.kind](job) or {}
            except JobStopped:
                raise
            except Exception as e:
                job.check()  # an error caused by a stop request is not a failure
                if attempt == retries or isinstance(e, PermanentDownloadError):
                    self._keep_finished_files(job, e)
                    raise
                log.warning(f"Job {job.id} attempt {attempt + 1} failed, retrying: {e}")
                job.report(percent=0, connections=0, eta_formatted="",
                           speed_formatted=f"Retrying ({attempt + 1}/{retries})...")
                job.stop_event.wait(_RETRY_DELAY)

    def _keep_finished_files(self, job, error):
        """A post with several videos failed half way: keep the ones that did finish."""
        paths = job.salvage() if job.salvage else []
        if paths:
            self._record(job, {"files": paths, "duration": 0})
            raise RuntimeError(f"{error} ({len(paths)} finished file(s) were saved)") from error

    def _record(self, job, result):
        """Fill in the result, and add a row and history for files the engine did not record."""
        files = [p for p in result.get("files") or [] if os.path.exists(p)]
        if files:
            sizes = [os.path.getsize(p) for p in files]
            more = f" (+{len(files) - 1} more)" if len(files) > 1 else ""
            result.update(files=files, filepath=files[0], size=sizes[0],
                          filename=os.path.basename(files[0]) + more)
            for i, (path, size) in enumerate(zip(files, sizes)):
                if result.get("recorded"):
                    break
                seconds = result["duration"]
                try:
                    self.state.record_completed(
                        job.id if i == 0 else f"{job.id}-{i + 1}", job.shown_url, path, size,
                        seconds, size / seconds if seconds else 0, history=job.kind != "convert")
                except sqlite3.Error as e:  # the file is saved: do not call it a failure
                    log.error(f"Saved {path} but could not record it: {e}")
        job.result = result

    @staticmethod
    def _clean_up(job):
        work, job.work, job.salvage = job.work, None, None
        try:
            if work:
                work.close()
        except OSError as e:
            log.warning(f"Could not clean up after job {job.id}: {e}")

    def _finish_cancel(self, job):
        """Delete what is left on disk, then call the job cancelled. Not before."""
        if job.kind != "direct" or self._discard(job):
            self._set(job, "cancelled")
            return
        # On Windows a preview or a virus scanner can hold the file. Try again off this thread.
        job.stop = "cancel"

        def keep_trying():
            for _ in range(10):
                time.sleep(0.5)
                if self._discard(job):
                    return self._set(job, "cancelled")
            self._set(job, "failed", "The partial file could not be deleted because another "
                      "program has it open. Close that program and cancel again.")
        threading.Thread(target=keep_trying, daemon=True).start()

    def _discard(self, job):
        try:
            return discard_saved_part(job.id)
        except sqlite3.Error as e:
            log.error(f"Could not remove the record of job {job.id}: {e}")
            return True

    # ── Start-up ──

    def _import_old_rows(self):
        for row in self.state.unfinished_downloads_without_job():
            self.state.save_job(
                row["id"], "direct", row["url"], {"dest": os.path.dirname(row["filepath"])},
                row["filename"], "interrupted", row["error_message"], None)

    def adopt(self):
        """Show unfinished jobs of processes that have ended.

        Runs at start, and every few seconds in the window: a second window opened
        while the first is still saving must pick its jobs up a moment later.
        """
        with self._lock:
            for row in self.state.load_jobs():
                if (row["id"] in self._jobs or row["kind"] not in self.runners
                        or self._owner.is_alive(row["owner"])):
                    continue
                job = Job(row["id"], row["kind"], row["url"], json.loads(row["args"]), row["title"])
                job.status = "interrupted" if row["status"] in LIVE else row["status"]
                job.error, job.owner = row["error"], row["owner"]
                job.done.set()
                saved = self.state.get_download_sync(job.id)
                if saved and saved["status"] == "completed":
                    self.state.delete_job(job.id)  # killed just after the file was finished
                    continue
                if saved and saved["file_size"]:
                    job.report(percent=int(saved["downloaded_bytes"] * 100 / saved["file_size"]),
                               downloaded=saved["downloaded_bytes"], connections=0,
                               file_size=saved["file_size"], speed_formatted="Interrupted")
                self._jobs[job.id] = job
                self._on_change(job)


def _storable(job):
    """Headers, proxies and logins can be secrets. Save only that they were there."""
    saved = {k: v for k, v in job.args.items() if k not in ("headers", "proxy")}
    if job.args.get("headers"):
        saved["header_names"] = sorted(job.args["headers"])
    if job.args.get("proxy"):
        saved["had_proxy"] = True
    if job.url != job.shown_url:
        saved["had_login"] = True
    return saved


def _missing_secrets(job):
    """What this job was started with and no longer has, in words."""
    args = job.args
    if args.get("header_names") and not args.get("headers"):
        return "its own headers (" + ", ".join(args["header_names"]) + ")"
    if args.get("had_login") and job.url == job.shown_url:
        return "a login inside the link"
    if args.get("had_proxy") and not args.get("proxy"):
        return "its own proxy"
    return None


class _ProcessMark:
    """A lock file held for the life of this process.

    The system drops the lock when the process ends for any reason, so another
    process can tell a crashed owner from a running one without guessing.
    """

    def __init__(self):
        self._dir = os.path.join(os.path.dirname(state_manager.DB_PATH), "running")
        os.makedirs(self._dir, exist_ok=True)
        self._remove_old_marks()
        self.token = uuid.uuid4().hex[:12]
        self._file = try_lock_file(self._path(self.token))

    def _path(self, token):
        return os.path.join(self._dir, token + ".lock")

    def _remove_old_marks(self):
        """Marks of killed processes. A young one may be a process that is just starting."""
        for name in os.listdir(self._dir):
            path = os.path.join(self._dir, name)
            try:
                if time.time() - os.path.getmtime(path) < 86400:
                    continue
                f = try_lock_file(path)
                if f:
                    f.close()
                    os.remove(path)
            except OSError:
                continue

    def is_alive(self, token):
        if not token:
            return False
        if token == self.token:
            return True
        path = self._path(token)
        if not os.path.exists(path):
            return False
        f = try_lock_file(path)
        if f is None:
            return True
        f.close()
        return False

    def release(self):
        if self._file:
            self._file.close()
            self._file = None
            try:
                os.remove(self._path(self.token))
            except OSError:
                pass
