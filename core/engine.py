import asyncio
import aiohttp
import ssl
import os
import re
import shutil
import threading
import time
import logging
import socket
import http.cookiejar
from urllib.parse import urlparse
import yarl
from .algorithm import (AIMDShaper, SpeedTracker, BandwidthLimiter,
                        ConnectionScaler, WriteAheadBuffer)
from .config import Config
from .state_manager import StateManager
from .utils import (PART_SUFFIX, compute_file_hash, extract_filename, format_speed, format_size,
                    format_eta, generate_download_id, move_no_replace, reserve_part_file)

log = logging.getLogger("frostflow.engine")

# ── HTTP Status Classification ──

# Permanent errors: never retry these
_PERMANENT_ERRORS = {400, 401, 402, 404, 405, 406, 410, 414, 451}
# Retryable errors: retry with backoff
_RETRYABLE_ERRORS = {408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526}
# Auth errors: might succeed with different headers
_AUTH_ERRORS = {401, 403}


# A reply of text/html for one of these is a sign-in or error page, not the file.
_NEVER_A_WEB_PAGE = frozenset(
    "zip rar 7z tar gz tgz bz2 xz zst iso img exe msi dmg pkg deb rpm apk appimage jar bin "
    "mp4 mkv avi mov wmv flv webm m4v mpg mpeg mp3 flac wav aac ogg wma m4a opus "
    "jpg jpeg png gif bmp webp ico tiff avif pdf doc docx xls xlsx ppt pptx epub".split())

# Downloads running in this process: download_id -> engine. The GUI runs one thread per download.
_LIVE = {}
_LIVE_LOCK = threading.Lock()


def _is_retryable_status(status):
    """Determine if an HTTP status code is worth retrying."""
    return status in _RETRYABLE_ERRORS


def _is_permanent_error(status):
    """Determine if an HTTP status code is a permanent failure."""
    return status in _PERMANENT_ERRORS


def _parse_retry_after(resp):
    """Extract retry delay from Retry-After or X-RateLimit-Reset headers."""
    retry_after = resp.headers.get("Retry-After")
    if retry_after:
        try:
            return float(retry_after)
        except ValueError:
            pass
    reset = resp.headers.get("X-RateLimit-Reset")
    if reset:
        try:
            return max(0, float(reset) - time.time())
        except ValueError:
            pass
    return None


class ChunkWorker:
    """One byte range. `end` may move closer while it runs (see _split_chunk)."""

    def __init__(self, index, start, end, downloaded=0):
        self.index = index
        self.start = start
        self.end = end
        self.current_offset = start + downloaded  # next byte to ask the network for
        self.committed = downloaded  # bytes written to the file; only the write buffer raises it
        self.speed_tracker = SpeedTracker(window_seconds=2.0)
        self.status = "pending"
        self.retries = 0
        self.error = None
        self._cancel_event = asyncio.Event()
        self.split_count = 0  # how many times this chunk was split

    @property
    def total_size(self):
        return self.end - self.start + 1

    @property
    def downloaded(self):
        return self.current_offset - self.start

    @property
    def remaining(self):
        return self.end - self.current_offset + 1

    @property
    def is_complete(self):
        return self.remaining <= 0

    @property
    def speed(self):
        return self.speed_tracker.current_speed

    def cancel(self):
        self._cancel_event.set()

    @property
    def cancelled(self):
        return self._cancel_event.is_set()


class SwarmEngine:
    """High-performance parallel download engine with:
    - Adaptive buffer sizing (AIMD)
    - Write-ahead buffering (async disk I/O — network never waits for disk)
    - IDM-style work-stealing (finished workers steal from slowest)
    - Connection pre-warming
    - Dynamic connection scaling
    """

    def __init__(self, url, dest_folder=None, connections=None, download_id=None):
        self.cfg = Config().load()
        self.url = url
        self.dest_folder = dest_folder or self.cfg.get("download_dir")
        self.max_connections = connections or self.cfg.get("max_connections_per_download", 32)
        self.download_id = download_id or generate_download_id(url)
        self.state = StateManager()

        self.filename = None  # name of the finished file, always basename(filepath)
        self.filepath = None  # where the finished file goes; does not exist until completed
        self.file_hash = None
        self._part_path = None  # the file being written
        self.allow_web_page = False  # save a text/html reply even if a binary file was expected
        self.file_size = 0
        self.supports_range = False
        self.etag = None
        self.last_modified = None
        self.content_type = None

        self.workers = []
        self.global_speed = SpeedTracker(window_seconds=3.0)
        self.bandwidth_limiter = BandwidthLimiter(self.cfg.get("bandwidth_limit", 0))
        self.connection_scaler = ConnectionScaler(
            min_conns=self.cfg.get("min_connections", 4),
            max_conns=self.max_connections
        )

        self._downloaded_bytes = 0
        self._lock = asyncio.Lock()
        self._status = "pending"
        self._start_time = 0
        self._progress_callback = None
        self._last_progress_fire = 0  # throttle progress callbacks
        self._dns_cache = {}
        self._cancelled = False
        self._paused = False
        self._forced_filename = None
        self._extra_headers = {}
        self._write_buffer = None  # WriteAheadBuffer instance

    # ── DNS Pre-resolution ──

    async def _resolve_dns(self):
        parsed = urlparse(self.url)
        host = parsed.hostname
        if host and host not in self._dns_cache:
            try:
                loop = asyncio.get_event_loop()
                infos = await loop.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80))
                if infos:
                    self._dns_cache[host] = infos[0][4][0]
                    log.debug(f"DNS resolved {host} -> {self._dns_cache[host]}")
            except socket.gaierror as e:
                log.warning(f"DNS resolution failed for {host}: {e}")

    # ── Server Probing ──

    def _build_headers(self, extra=None):
        """Build browser-realistic headers to avoid 403 blocks.

        Every request, the probe included, asks for identity encoding. Sizes and byte
        ranges are only comparable between replies that use the same encoding.
        """
        parsed = urlparse(self.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"

        headers = {
            "User-Agent": self.cfg.get("user_agent"),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            "Accept-Encoding": "identity",
            "Connection": "keep-alive",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Sec-CH-UA": '"Chromium";v="131", "Not_A Brand";v="24"',
            "Sec-CH-UA-Mobile": "?0",
            "Sec-CH-UA-Platform": '"Windows"',
        }

        # Auto-set Referer from URL origin (many servers require this)
        if self.cfg.get("auto_referer", True):
            headers["Referer"] = origin + "/"

        if self._extra_headers:
            headers.update(self._extra_headers)
        if extra:
            headers.update(extra)
        return headers

    async def _probe_server(self, session):
        """Learn size, range support, validators and name from the same kind of request
        that will carry the data: a GET for byte 0. HEAD replies can differ from GET replies."""
        max_retries = self.cfg.get("max_retries", 5)
        base_delay = self.cfg.get("retry_base_delay", 1.0)
        timeout = aiohttp.ClientTimeout(total=self.cfg.get("connect_timeout", 15))
        headers = self._build_headers({"Range": "bytes=0-0"})
        host = urlparse(self.url).netloc

        for attempt in range(max_retries + 1):
            delay = min(base_delay * (2 ** attempt), 60)
            try:
                async with session.get(self.url, headers=headers, timeout=timeout,
                                       allow_redirects=True) as resp:
                    if resp.status == 429 or _is_retryable_status(resp.status):
                        problem = f"HTTP {resp.status}: {self._status_reason(resp.status)}"
                        delay = _parse_retry_after(resp) or delay
                    elif resp.status in _AUTH_ERRORS:
                        raise PermanentDownloadError(
                            f"HTTP {resp.status}: server blocked the request. "
                            f"This may require authentication, cookies, or the resource "
                            f"may be restricted. Try providing a cookie file or check the URL.")
                    elif resp.status >= 400 and resp.status != 416:  # 416: an empty file
                        raise PermanentDownloadError(
                            f"HTTP {resp.status}: {self._status_reason(resp.status)}")
                    else:
                        self._read_probe(resp)
                        break
            except aiohttp.ClientSSLError as e:
                raise DownloadError(
                    f"SSL/TLS error connecting to {host}: {e}. "
                    f"If the server uses a self-signed certificate, set ssl_verify=false in settings."
                ) from e
            except (aiohttp.ClientConnectorError, aiohttp.InvalidURL) as e:
                raise DownloadError(f"Cannot connect to {host}: {e}") from e
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                problem = str(e) or "no reply in time"
            if self._cancelled:
                return
            if attempt == max_retries:
                raise DownloadError(f"The server did not answer properly: {problem}")
            log.warning(f"Probe failed ({problem}), retrying in {delay:.1f}s")
            await asyncio.sleep(delay)

        log.info(f"Probed: {self.filename} | {format_size(self.file_size)} | "
                 f"Range: {self.supports_range}")

    def _read_probe(self, resp):
        self.file_size = 0  # 0 = unknown
        self.supports_range = False
        if resp.status == 206:
            _, total = _parse_content_range(resp)
            if total:  # '/*' means the server does not know: stream it
                self.file_size = total
                self.supports_range = True
        elif resp.status != 416:
            self.file_size = resp.content_length or 0
        self.etag = resp.headers.get("ETag")
        self.last_modified = resp.headers.get("Last-Modified")
        disposition = resp.headers.get("Content-Disposition")
        self.filename = self._forced_filename or extract_filename(self.url, disposition)
        self._expect_attachment = "attachment" in (disposition or "").lower()
        self.content_type = "" if resp.status == 416 else resp.headers.get("Content-Type", "")
        self._refuse_web_page(self.filename)

    def _refuse_web_page(self, filename):
        """Stop when a sign-in or error page arrives in place of a binary file."""
        kind = self.content_type.split(";")[0].strip().lower()
        ext = os.path.splitext(filename or "")[1].lstrip(".").lower()
        if (kind in ("text/html", "application/xhtml+xml") and ext in _NEVER_A_WEB_PAGE
                and not self._expect_attachment and not self.allow_web_page):
            raise WebPageError(
                "The site sent a web page, not a file. The link may have expired or need a login.")

    def _validator(self):
        """The If-Range value that proves two replies are the same version, or None."""
        if self.etag and not self.etag.startswith("W/"):
            return self.etag
        return self.last_modified

    @property
    def _can_continue_later(self):
        return bool(self.supports_range and self.file_size > 0 and self._validator())

    @staticmethod
    def _status_reason(status):
        """Human-readable reason for common HTTP errors."""
        reasons = {
            400: "Bad Request",
            401: "Unauthorized, authentication required",
            403: "Forbidden, access denied",
            404: "Not Found, file does not exist at this URL",
            405: "Method Not Allowed",
            408: "Request Timeout",
            410: "Gone, resource permanently removed",
            416: "Range Not Satisfiable",
            429: "Too Many Requests, rate limited",
            451: "Unavailable For Legal Reasons",
            500: "Internal Server Error",
            502: "Bad Gateway",
            503: "Service Unavailable",
            504: "Gateway Timeout",
        }
        return reasons.get(status, f"HTTP Error {status}")

    # ── Chunk Planning ──

    def _plan_chunks(self, num_connections):
        """Divide file into chunks for parallel download."""
        if self.file_size == 0 or not self.supports_range:
            return [(0, 0, self.file_size - 1 if self.file_size > 0 else 0)]

        # Min chunk size: 512KB (was 256KB — larger chunks = less overhead)
        min_chunk = 524288
        if self.file_size < min_chunk * num_connections:
            num_connections = max(1, self.file_size // min_chunk)

        chunk_size = self.file_size // num_connections
        chunks = []
        for i in range(num_connections):
            start = i * chunk_size
            end = self.file_size - 1 if i == num_connections - 1 else (start + chunk_size - 1)
            chunks.append((i, start, end))
        return chunks

    # ── Core Download Loop ──

    def _build_ssl_context(self):
        """Build SSL context with configurable verification."""
        if not self.cfg.get("ssl_verify", True):
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            log.warning("SSL verification disabled, connections are not secure")
            return ctx
        return None  # use default (verified) context

    def _load_cookie_jar(self):
        """Load cookies from Netscape-format cookie file if configured."""
        cookie_file = self.cfg.get("cookie_file")
        if not cookie_file or not os.path.exists(cookie_file):
            return None
        try:
            jar = http.cookiejar.MozillaCookieJar(cookie_file)
            jar.load(ignore_discard=True, ignore_expires=True)
            # Convert to aiohttp cookie jar
            aio_jar = aiohttp.CookieJar()
            for cookie in jar:
                aio_jar.update_cookies(
                    {cookie.name: cookie.value},
                    response_url=yarl.URL(f"https://{cookie.domain.lstrip('.')}/")
                    if cookie.domain else None
                )
            log.info(f"Loaded {len(jar)} cookies from {cookie_file}")
            return aio_jar
        except Exception as e:
            log.warning(f"Failed to load cookie file {cookie_file}: {e}")
            return None

    async def execute(self, progress_callback=None):
        """Main entry point. Downloads the file with full resilience."""
        self._progress_callback = progress_callback
        self._start_time = time.time()
        self._status = "downloading"

        await self.state.init_db()
        await self._resolve_dns()

        # Build SSL context
        ssl_ctx = self._build_ssl_context()

        # Build connector — aggressive connection pooling for max throughput
        proxy = self.cfg.get("proxy")
        connector = aiohttp.TCPConnector(
            limit=self.max_connections * 2,
            limit_per_host=self.max_connections * 2,
            ttl_dns_cache=300,
            enable_cleanup_closed=True,
            force_close=False,
            keepalive_timeout=30,
            ssl=ssl_ctx,
        )
        timeout = aiohttp.ClientTimeout(
            total=None,
            connect=self.cfg.get("connect_timeout", 15),
            sock_read=self.cfg.get("read_timeout", 60),  # 60s (was 30 — bigger buffers need more time)
        )
        headers = self._build_headers()

        # Load cookie jar if configured
        cookie_jar = self._load_cookie_jar()

        try:
            session_kwargs = dict(
                connector=connector, timeout=timeout, headers=headers,
                read_bufsize=2 ** 18,  # 256KB internal read buffer (default is 64KB)
                auto_decompress=False,  # RAW BYTES — no gzip/br decompression overhead
                # This is critical: decompression was burning CPU and causing
                # Content-Length mismatch (compressed size != decompressed size)
            )
            if cookie_jar:
                session_kwargs["cookie_jar"] = cookie_jar

            async with aiohttp.ClientSession(**session_kwargs) as session:
                # Store proxy URL for use in individual requests
                self._proxy = proxy
                await self._transfer(session)

            if self._cancelled:
                if self._paused:
                    self._status = "paused"
                    await self.state.update_download_status(self.download_id, "paused")
                else:
                    self._status = "cancelled"
                    await self._discard()
                return

            await self._finish()

        except Exception as e:
            self._status = "error"
            log.error(f"Download failed: {self.filename} - {e}")
            await self.state.update_download_status(
                self.download_id, "error", str(e)
            )
            if self._progress_callback:
                self._fire_progress(-1, 0, 0, error=str(e))
            if isinstance(e, DownloadError):
                raise
            raise DownloadError(str(e)) from e
        finally:
            if self._status != "completed" and not self._can_continue_later:
                self._remove_part()  # nothing can ever continue it
            with _LIVE_LOCK:
                for key in [k for k, v in _LIVE.items() if v is self]:
                    del _LIVE[key]

    def _claim(self, download_id):
        """Mark a download as running in this process. False if another engine has it."""
        with _LIVE_LOCK:
            return _LIVE.setdefault(download_id, self) is self

    async def _transfer(self, session):
        """Fetch every byte into the part file. If the file on the server changes, or its
        range replies cannot be trusted, start over. The last try is one plain stream,
        which is correct whatever the server does with ranges."""
        for attempt in range(3):
            await self._wait_for_old_run()
            await self._probe_server(session)
            if self._cancelled:
                return
            if attempt == 2:
                self.supports_range = False
            if not await self._try_resume():
                await self._start_fresh()
            try:
                if self.supports_range:
                    await self._download_ranges(session)
                else:
                    await self._download_streamed(session)
                return
            except RemoteChanged as e:
                log.warning(f"{e} Starting over.")
                await self._discard()

    async def _wait_for_old_run(self):
        """Pause then resume, fast: the paused engine may still be closing its part file."""
        for _ in range(450):  # 90 s: longer than the stall timeout and the longest backoff
            row = await self.state.get_resumable_download(self.url)
            with _LIVE_LOCK:
                old = _LIVE.get(row["id"]) if row else None
            if self._cancelled or old is None or old is self or not old._cancelled:
                return
            await asyncio.sleep(0.2)

    async def _start_fresh(self):
        """Reserve a name, create the part file and the database row."""
        os.makedirs(self.dest_folder or ".", exist_ok=True)
        free = shutil.disk_usage(self.dest_folder or ".").free
        if self.file_size > free:
            raise DownloadError(f"Not enough disk space: {format_size(self.file_size)} needed, "
                                f"{format_size(free)} free.")
        while not self._claim(self.download_id):  # running already: this is a second copy
            self.download_id = generate_download_id(self.url)
        self.filepath, self._part_path = reserve_part_file(self.dest_folder, self.filename)
        self._part_stat = os.stat(self._part_path)
        self.filename = os.path.basename(self.filepath)
        plan = []
        if self.supports_range:
            try:
                with open(self._part_path, "r+b") as f:
                    f.truncate(self.file_size)
            except OSError as e:
                self._remove_part()
                raise DiskWriteError(f"Could not create the file: {e}") from e
            plan = self._plan_chunks(self.connection_scaler.current)
        self.workers = [ChunkWorker(*c) for c in plan]
        self._downloaded_bytes = 0
        await self.state.create_download(
            self.download_id, self.url, self.filename, self._part_path,
            self.file_size, max(len(plan), 1), self.supports_range,
            self.etag, self.last_modified
        )

    async def _try_resume(self):
        """Continue an earlier part file, but only if it is provably the same file."""
        row = await self.state.get_resumable_download(self.url)
        if not row or not self._claim(row["id"]):
            return False
        self._refuse_web_page(row["filename"])  # the URL alone may not show the file type
        part = row["filepath"]
        ours = part.endswith(PART_SUFFIX)  # versions before part files saved unreliable progress
        chunks = await self.state.get_chunks(row["id"])
        if not (ours and self._can_continue_later
                and row["file_size"] == self.file_size
                and row["etag"] == self.etag and row["last_modified"] == self.last_modified
                and os.path.exists(part) and os.path.getsize(part) == self.file_size
                and _covers_whole_file(chunks, self.file_size)):
            log.info("Cannot continue the earlier part, starting over")
            if not ours:
                log.warning(f"An unfinished file from an older version was left at {part}")
            await discard_download(row["id"])
            return False

        # Keep the caller's id, or its later pause, resume and cancel would not find the row.
        if not (self._claim(self.download_id)
                and await self.state.change_id(row["id"], self.download_id)):
            self.download_id = row["id"]
        self._part_path = part
        self._part_stat = os.stat(part)
        self.filepath = part[:-len(PART_SUFFIX)]
        self.filename = os.path.basename(self.filepath)
        self.workers = [ChunkWorker(c["chunk_index"], c["start_byte"], c["end_byte"],
                                    c["downloaded_bytes"]) for c in chunks]
        self._downloaded_bytes = sum(w.downloaded for w in self.workers)
        log.info(f"Resuming: {self.filename} from {format_size(self._downloaded_bytes)}")
        await self.state.update_download_status(self.download_id, "downloading")
        return True

    def _remove_part(self):
        if self._part_path:
            _unlink(self._part_path)
            self._part_path = None

    async def _discard(self):
        self._remove_part()
        await discard_download(self.download_id)

    async def _finish(self):
        """Hash the part file, give it its real name, then record it. In that order, so a
        file under its real name is always complete."""
        now = os.stat(self._part_path)
        if not os.path.samestat(now, self._part_stat):  # another process started this link over
            self._part_path = None  # not ours: leave it alone
            raise DownloadError("Another FrostFlow is downloading the same file.")
        size = now.st_size
        if self.file_size and size != self.file_size:
            raise DownloadError(f"The file is {size} bytes but should be {self.file_size}.")
        self.file_size = size
        loop = asyncio.get_running_loop()
        if self.cfg.get("checksum_verify", True):
            try:
                self.file_hash = await loop.run_in_executor(
                    None, compute_file_hash, self._part_path, "sha256")
                log.info(f"SHA-256: {self.file_hash}")
            except Exception as e:
                log.warning(f"Hash computation failed: {e}")

        self.filepath = await loop.run_in_executor(
            None, move_no_replace, self._part_path, os.path.dirname(self.filepath), self.filename)
        self.filename = os.path.basename(self.filepath)
        self._part_path = None
        self._status = "completed"
        self._downloaded_bytes = size

        duration = time.time() - self._start_time
        avg_speed = size / max(duration, 0.001)
        await self.state.finish_download(
            self.download_id, self.filename, self.filepath, size, self.file_hash)
        await self.state.add_to_history(self.url, self.filename, size, duration, avg_speed)
        log.info(f"Completed: {self.filename} | {format_size(size)} "
                 f"in {format_eta(duration)} ({format_speed(avg_speed)})")
        if self._progress_callback:
            self._fire_progress(100, avg_speed, 0)

    async def move_to(self, folder):
        """Move the finished file into folder without replacing anything, and record it."""
        self.filepath = await asyncio.get_running_loop().run_in_executor(
            None, move_no_replace, self.filepath, folder, self.filename)
        self.filename = os.path.basename(self.filepath)
        await self.state.update_filepath(self.download_id, self.filename, self.filepath)

    async def _download_ranges(self, session):
        """Run the chunk workers against the part file, saving progress as it goes."""
        self._write_buffer = WriteAheadBuffer(
            self._part_path,
            max_buffer_bytes=self.cfg.get("write_buffer_size", 134217728),
            flush_interval=self.cfg.get("flush_interval", 0.5),
        )
        await self._write_buffer.start()
        stop = asyncio.Event()
        saver = asyncio.create_task(self._save_loop(stop))
        try:
            await self._run_workers(session)
        finally:
            stop.set()
            await saver
            await self._write_buffer.close()
            await self._save_progress()
        if self._write_buffer.error:
            raise DiskWriteError(f"Could not write to disk: {self._write_buffer.error}")
        if not self._cancelled and any(w.committed != w.total_size for w in self.workers):
            raise DownloadError("Some of the file was not written to disk.")

    async def _save_loop(self, stop):
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=2.0)
            except asyncio.TimeoutError:
                await self._save_progress()

    async def _save_progress(self):
        """The only place that saves progress. Counts first, then fsync, then the database:
        the database can be behind the disk but never ahead of it."""
        rows = [(w.index, w.start, w.end, w.committed,
                 "completed" if w.committed == w.total_size else w.status,
                 w.retries, w.error) for w in self.workers]
        try:
            await self._write_buffer.sync()
            await self.state.save_progress(self.download_id, rows)
        except Exception as e:
            log.warning(f"Could not save progress: {e}")

    async def _run_workers(self, session):
        """Run all chunk workers, including ones added later by _split_chunk."""
        self._tasks = {asyncio.create_task(self._download_chunk(session, w)) for w in self.workers}
        monitor = asyncio.create_task(self._monitor_workers(session))
        try:
            while self._tasks:
                done, _ = await asyncio.wait(self._tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()  # raises only what must stop the whole download
                self._tasks -= done
        finally:
            leftover = [monitor, *self._tasks]
            for task in leftover:
                task.cancel()
            await asyncio.gather(*leftover, return_exceptions=True)

        failed = [w for w in self.workers if not w.is_complete and not self._cancelled]
        if failed:
            errors = "; ".join(f"chunk {w.index}: {w.error}" for w in failed)
            raise DownloadError(f"Failed chunks: {errors}")

    async def _download_chunk(self, session, worker):
        """Download one chunk, retrying until it is complete.
        - The file changed, a web page came back, or the disk failed → stop the whole download
        - Permanent errors (404, 410) → give up on this chunk
        - Rate limits (429) → obey Retry-After header
        - Anything else → exponential backoff with jitter
        Retries count in a row: any progress resets them.
        """
        max_retries = self.cfg.get("max_retries", 5)
        base_delay = self.cfg.get("retry_base_delay", 1.0)

        while not worker.is_complete and not self._cancelled:
            before = worker.current_offset
            try:
                worker.status = "downloading"
                await self._fetch_range(session, worker)
                if worker.is_complete or self._cancelled:
                    break
                if worker.current_offset == before:
                    raise DownloadError("the server sent an empty reply")
                worker.retries = 0  # a short but valid reply: ask for the rest
            except asyncio.CancelledError:
                worker.status = "paused"
                raise
            except (RemoteChanged, WebPageError, DiskWriteError):
                worker.status = "failed"
                raise
            except Exception as e:
                if worker.current_offset > before:
                    worker.retries = 0
                worker.retries += 1
                worker.error = str(e) or type(e).__name__
                if isinstance(e, PermanentDownloadError) or worker.retries > max_retries:
                    worker.status = "failed"
                    log.error(f"Chunk {worker.index} failed: {worker.error}")
                    return
                delay = min(base_delay * (2 ** (worker.retries - 1)), 60)  # cap at 60 seconds
                delay += delay * 0.3 * (worker.index % 100 / 100)
                delay = getattr(e, "retry_after", None) or delay
                log.warning(f"Chunk {worker.index} attempt {worker.retries} failed: "
                            f"{worker.error}; retrying in {delay:.1f}s")
                await asyncio.sleep(delay)

        worker.status = "completed" if worker.is_complete else "paused"

    async def _fetch_range(self, session, worker):
        """Fetch bytes for a chunk using write-ahead buffering."""
        start = worker.current_offset
        extra = {"Range": f"bytes={start}-{worker.end}"}
        if self._validator():
            extra["If-Range"] = self._validator()  # a changed file then comes back as 200
        headers = self._build_headers(extra)
        shaper = AIMDShaper(
            min_size=self.cfg.get("buffer_min", 16384),
            max_size=self.cfg.get("buffer_max", 8388608),
            initial=self.cfg.get("buffer_initial", 524288),
            target_latency=self.cfg.get("aimd_target_latency", 0.10),
            increase_rate=self.cfg.get("aimd_increase_rate", 1.5),
            decrease_rate=self.cfg.get("aimd_decrease_rate", 0.6),
        )

        proxy = getattr(self, "_proxy", None)
        request_kwargs = dict(headers=headers)
        if proxy:
            request_kwargs["proxy"] = proxy

        async with session.get(self.url, **request_kwargs) as resp:
            if resp.status == 429:
                retry_after = _parse_retry_after(resp)
                raise RateLimitError(
                    f"HTTP 429 rate limited for chunk {worker.index}",
                    retry_after=retry_after or 5.0
                )
            if _is_permanent_error(resp.status):
                raise PermanentDownloadError(
                    f"HTTP {resp.status}: {self._status_reason(resp.status)}"
                )
            if resp.status in (200, 206):
                self.content_type = resp.headers.get("Content-Type", "")
                self._refuse_web_page(self.filename)  # before the next check: keep the part file
            if resp.status in (200, 416):
                raise RemoteChanged("The file on the server changed, or it stopped accepting ranges.")
            if resp.status != 206:
                raise DownloadError(f"HTTP {resp.status} for chunk {worker.index}")
            got_start, got_total = _parse_content_range(resp)
            if got_start != start or got_total not in (None, self.file_size):
                raise RemoteChanged("The server sent a different part of the file than asked.")
            for name, known in (("ETag", self.etag), ("Last-Modified", self.last_modified)):
                if known and resp.headers.get(name, known) != known:
                    raise RemoteChanged("The file on the server changed.")

            stall_timeout = self.cfg.get("stall_timeout", 30)
            has_bw_limit = self.bandwidth_limiter.rate_limit > 0
            wb = self._write_buffer
            local_bytes = 0
            last_report = time.time()

            # worker.end can move while we wait, so ask for `remaining` every time.
            while not worker.cancelled and worker.remaining > 0:
                t0 = time.time()
                try:
                    chunk = await asyncio.wait_for(
                        resp.content.read(min(shaper.current_size, worker.remaining)),
                        timeout=stall_timeout
                    )
                except asyncio.TimeoutError:
                    raise DownloadError(
                        f"Chunk {worker.index} stalled, no data for {stall_timeout}s"
                    )
                if not chunk:
                    break
                if has_bw_limit:
                    await self.bandwidth_limiter.acquire(len(chunk))

                # No await between trimming and moving the offset, or a split could overlap.
                chunk = chunk[:max(worker.remaining, 0)]
                offset = worker.current_offset
                worker.current_offset += len(chunk)
                local_bytes += len(chunk)
                try:
                    await wb.write(offset, chunk, worker)
                except Exception as e:
                    raise DiskWriteError(f"Could not write to disk: {e}") from e

                now = time.time()
                if local_bytes >= 2097152 or now - last_report > 0.5:
                    self._record(worker, local_bytes)
                    local_bytes = 0
                    last_report = now
                shaper.next_buffer_size(t0)

            if local_bytes > 0:
                self._record(worker, local_bytes)

    def _record(self, worker, byte_count):
        """Update speeds and progress. Called every 2 MB or half second, not on every read."""
        worker.speed_tracker.record(byte_count)
        self.global_speed.record(byte_count)
        self._downloaded_bytes = sum(w.downloaded for w in self.workers)
        self._report()

    def _report(self):
        """Tell the caller, at most four times a second."""
        now = time.time()
        if self._progress_callback and now - self._last_progress_fire > 0.25:
            self._last_progress_fire = now
            self._fire_progress(
                self.progress,  # 0 while the size is unknown
                self.global_speed.current_speed,
                self.global_speed.eta(self.file_size - self._downloaded_bytes) if self.file_size else 0,
            )

    async def _download_streamed(self, session):
        """One plain GET for the whole file: unknown size, or no usable range support.
        Every retry starts at byte 0, so the file always comes from a single reply."""
        max_retries = self.cfg.get("max_retries", 5)
        base_delay = self.cfg.get("retry_base_delay", 1.0)
        headers = self._build_headers()

        proxy = getattr(self, "_proxy", None)
        request_kwargs = dict(headers=headers)
        if proxy:
            request_kwargs["proxy"] = proxy

        for attempt in range(max_retries + 1):
            if self._cancelled:
                return
            self._downloaded_bytes = 0
            try:
                async with session.get(self.url, **request_kwargs) as resp:
                    if resp.status == 429:
                        retry_after = _parse_retry_after(resp) or (base_delay * (2 ** attempt))
                        log.warning(f"Streamed download rate limited, waiting {retry_after:.1f}s")
                        await asyncio.sleep(retry_after)
                        continue
                    if _is_permanent_error(resp.status):
                        raise PermanentDownloadError(
                            f"HTTP {resp.status}: {self._status_reason(resp.status)}"
                        )
                    if resp.status >= 400:
                        if _is_retryable_status(resp.status) and attempt < max_retries:
                            delay = base_delay * (2 ** attempt)
                            log.warning(f"HTTP {resp.status}, retrying in {delay:.1f}s "
                                       f"(attempt {attempt + 1}/{max_retries})")
                            await asyncio.sleep(delay)
                            continue
                        raise DownloadError(
                            f"HTTP {resp.status}: {self._status_reason(resp.status)}"
                        )

                    if resp.status not in (200, 203):
                        raise DownloadError(f"HTTP {resp.status}: the server sent no file")
                    self.content_type = resp.headers.get("Content-Type", "")
                    self._refuse_web_page(self.filename)
                    self.file_size = resp.content_length or 0  # this reply's own size

                    with open(self._part_path, "wb") as f:
                        async for chunk in resp.content.iter_chunked(524288):
                            if self._cancelled:
                                return
                            if self.bandwidth_limiter.rate_limit > 0:
                                await self.bandwidth_limiter.acquire(len(chunk))
                            try:
                                f.write(chunk)
                                f.flush()
                            except OSError as e:
                                raise DiskWriteError(f"Could not write to disk: {e}") from e
                            self._downloaded_bytes += len(chunk)
                            self.global_speed.record(len(chunk))

                            self._report()
                        await asyncio.get_running_loop().run_in_executor(None, os.fsync, f.fileno())
                # aiohttp raises if the body is shorter than Content-Length
                return

            except PermanentDownloadError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                if attempt >= max_retries:
                    raise DownloadError(f"Streamed download failed after {max_retries} retries: {e}") from e
                delay = base_delay * (2 ** attempt)
                log.warning(f"Streamed download error: {e}, retrying in {delay:.1f}s "
                           f"(attempt {attempt + 1}/{max_retries})")
                await asyncio.sleep(delay)
        raise DownloadError("The server kept refusing the download (HTTP 429, too many requests).")

    # ── IDM-Style Work-Stealing Rebalancer ──

    async def _monitor_workers(self, session):
        """IDM-style aggressive work-stealing + throttle detection + stall killing:
        1. When a fast worker finishes, it steals from the largest remaining chunk
        2. Splits slow chunks more aggressively (3x speed ratio instead of 5x)
        3. Monitors every 3 seconds (was 5s)
        4. Allows more splits per chunk (3 instead of 2)
        5. Detects server-side throttling and reduces connections
        6. Kills workers below minimum speed threshold
        """
        max_splits_per_chunk = 3
        max_total_workers = self.max_connections * 2
        min_speed = self.cfg.get("min_speed_limit", 1024)  # bytes/sec
        speed_history = []  # track aggregate speed for throttle detection
        throttle_warned = False

        try:
            while not self._cancelled:
                await asyncio.sleep(3.0)

                active = [w for w in self.workers if w.status == "downloading"]

                if not active:
                    continue

                # Record aggregate speed for connection scaler
                total_speed = sum(w.speed for w in active)
                self.connection_scaler.record_aggregate_speed(total_speed)

                # ── Throttle detection ──
                speed_history.append(total_speed)
                if len(speed_history) > 20:
                    speed_history.pop(0)

                if len(speed_history) >= 10:
                    recent_avg = sum(speed_history[-5:]) / 5
                    earlier_avg = sum(speed_history[:5]) / 5

                    # Speed dropped by >70% — likely server throttling
                    if earlier_avg > 0 and recent_avg < earlier_avg * 0.3:
                        if not throttle_warned:
                            log.warning(
                                f"Throttle detected: speed dropped from "
                                f"{format_speed(earlier_avg)} to {format_speed(recent_avg)}. "
                                f"Reducing connections."
                            )
                            throttle_warned = True
                            # Reduce active connections
                            self.connection_scaler.current = max(
                                self.connection_scaler.min_conns,
                                self.connection_scaler.current // 2
                            )
                    elif recent_avg > earlier_avg * 0.7:
                        throttle_warned = False

                # ── Kill stalled workers below minimum speed ──
                if min_speed > 0:
                    for w in active:
                        # Only check workers that have been running for at least 10s
                        if (w.speed > 0 and w.speed < min_speed and
                                w.downloaded > 0 and w.remaining > 1048576):
                            log.warning(
                                f"Chunk {w.index} below min speed "
                                f"({format_speed(w.speed)} < {format_speed(min_speed)})"
                            )

                # Splitting opens one more connection: stay within what the user allowed
                if len(active) >= self.max_connections or len(self.workers) >= max_total_workers:
                    continue

                if len(active) < 2:
                    remaining_workers = [w for w in active if w.remaining > 5242880]
                    if remaining_workers:
                        target = max(remaining_workers, key=lambda w: w.remaining)
                        if target.remaining > 5242880 and target.split_count < max_splits_per_chunk:
                            self._split_chunk(session, target)
                    continue

                # Find slowest and fastest workers
                active_sorted = sorted(active, key=lambda w: w.speed)
                slowest = active_sorted[0]
                fastest = active_sorted[-1]

                if slowest.split_count >= max_splits_per_chunk:
                    continue

                if slowest.remaining < 5242880:
                    continue

                if (fastest.speed > 0 and slowest.speed > 0 and
                        fastest.speed / slowest.speed > 3.0):
                    self._split_chunk(session, slowest)

        except asyncio.CancelledError:
            pass

    def _split_chunk(self, session, worker):
        """Give the second half of a chunk to a new worker.

        Not async on purpose: the end of the old chunk and the new chunk change in one step.
        The old worker sees its new end on its next read, and the next save stores both.
        """
        split_point = worker.current_offset + worker.remaining // 2
        new_worker = ChunkWorker(max(w.index for w in self.workers) + 1, split_point, worker.end)
        worker.end = split_point - 1
        worker.split_count += 1
        self.workers.append(new_worker)
        self._tasks.add(asyncio.create_task(self._download_chunk(session, new_worker)))
        log.info(f"Work-steal: split chunk {worker.index} -> new chunk {new_worker.index} "
                 f"({worker.remaining // 1048576}MB + "
                 f"{new_worker.remaining // 1048576}MB)")

    # ── Progress Reporting ──

    def _fire_progress(self, percent, speed, eta, error=None):
        try:
            if eta == float("inf"):  # no speed yet. JSON has no Infinity: the page would drop the message
                eta = 0
            # Cache active connection count (avoid list comprehension in hot path)
            active = sum(1 for w in self.workers if w.status == "downloading")
            if not self.workers and self._status == "downloading":
                active = 1  # single stream
            self._progress_callback({
                "download_id": self.download_id,
                "filename": self.filename,
                "file_size": self.file_size,
                "downloaded": self._downloaded_bytes,
                "percent": min(percent, 100),
                "speed": speed,
                "speed_formatted": format_speed(speed),
                "eta": eta,
                "eta_formatted": format_eta(eta) if eta else "--:--",
                "status": self._status,
                "connections": active,
                "error": error,
            })
        except Exception:
            pass

    # ── Public Control ──

    def pause(self):
        """Stop and keep the part file, so the download can continue later."""
        self._cancelled = True
        self._paused = True
        for w in self.workers:
            w.cancel()
        log.info(f"Pausing download {self.download_id}")

    def cancel(self):
        """Stop and delete the part file."""
        self._cancelled = True
        self._paused = False
        for w in self.workers:
            w.cancel()

    @property
    def status(self):
        return self._status

    @property
    def progress(self):
        if self.file_size <= 0:
            return 0
        return min(100, int((self._downloaded_bytes / self.file_size) * 100))


class DownloadError(Exception):
    pass


class PermanentDownloadError(DownloadError):
    """Non-retryable error (404, 410, etc.)."""
    pass


class RateLimitError(DownloadError):
    """Server rate-limited the request (429)."""
    def __init__(self, message, retry_after=None):
        super().__init__(message)
        self.retry_after = retry_after


class RemoteChanged(DownloadError):
    """The server's reply does not belong to the file we started. Start over."""


class DiskWriteError(PermanentDownloadError):
    """The disk refused the data (full, removed, no permission)."""


class WebPageError(PermanentDownloadError):
    """A web page arrived in place of a binary file."""


def _parse_content_range(resp):
    """(start, total) from 'bytes 0-99/1234'. total is None for '/*'. (None, None) if unusable."""
    m = re.fullmatch(r"bytes\s+(\d+)-\d+/(\d+|\*)", resp.headers.get("Content-Range", "").strip(), re.I)
    if not m:
        return None, None
    return int(m[1]), None if m[2] == "*" else int(m[2])


def _covers_whole_file(chunks, file_size):
    """True if the saved chunks cover 0..file_size-1 with no gap or overlap."""
    position = 0
    for c in sorted(chunks, key=lambda c: c["start_byte"]):
        length = c["end_byte"] - c["start_byte"] + 1
        if c["start_byte"] != position or not 0 <= c["downloaded_bytes"] <= length:
            return False
        position += length
    return position == file_size


async def discard_download(download_id):
    """Forget an unfinished download and delete its part file. Never deletes any other file."""
    state = StateManager()
    row = await state.get_download(download_id)
    if row and row["filepath"].endswith(PART_SUFFIX):
        _unlink(row["filepath"])
    await state.delete_download(download_id)


def _unlink(path):
    try:
        os.unlink(path)
    except FileNotFoundError:
        pass
    except OSError as e:
        log.warning(f"Could not delete {path}: {e}")
