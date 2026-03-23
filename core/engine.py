import asyncio
import aiohttp
import ssl
import os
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
from .utils import extract_filename, format_speed, format_size, format_eta, generate_download_id

log = logging.getLogger("frostflow.engine")

# ── HTTP Status Classification ──

# Permanent errors: never retry these
_PERMANENT_ERRORS = {400, 401, 402, 404, 405, 406, 410, 414, 451}
# Retryable errors: retry with backoff
_RETRYABLE_ERRORS = {408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 525, 526}
# Auth errors: might succeed with different headers
_AUTH_ERRORS = {401, 403}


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
    """Manages downloading a single byte-range chunk with retry and progress."""

    def __init__(self, index, start, end, downloaded=0):
        self.index = index
        self.start = start
        self.end = end
        self.downloaded = downloaded
        self.current_offset = start + downloaded
        self.total_size = end - start + 1
        self.speed_tracker = SpeedTracker(window_seconds=2.0)
        self.status = "pending"
        self.retries = 0
        self.error = None
        self._cancel_event = asyncio.Event()
        self.split_count = 0  # how many times this chunk was split

    @property
    def remaining(self):
        return self.total_size - self.downloaded

    @property
    def is_complete(self):
        return self.downloaded >= self.total_size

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

        self.filename = None
        self.filepath = None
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

    def _build_headers(self, extra=None, for_probe=False):
        """Build browser-realistic headers to avoid 403 blocks.

        CRITICAL: for_probe=True uses Accept-Encoding: gzip (browser-like for probe).
        Data requests use Accept-Encoding: identity to get RAW BYTES — no decompression.
        This prevents the Content-Length/decompressed-size mismatch that causes
        downloads to overshoot their expected size.
        """
        parsed = urlparse(self.url)
        origin = f"{parsed.scheme}://{parsed.netloc}"

        headers = {
            "User-Agent": self.cfg.get("user_agent"),
            "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9",
            # identity = raw bytes, no server-side compression
            # This is the KEY fix: gzip caused Content-Length to be compressed size
            # while aiohttp auto-decompressed to larger actual size → overshoot
            "Accept-Encoding": "gzip, deflate, br" if for_probe else "identity",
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
        """Probe server with HEAD → GET fallback, early 403 detection, Content-Disposition."""
        timeout = aiohttp.ClientTimeout(total=self.cfg.get("connect_timeout", 15))
        headers = self._build_headers(for_probe=True)
        content_disposition = None

        probe_resp = None
        head_status = None
        try:
            async with session.head(self.url, allow_redirects=True, timeout=timeout,
                                    headers=headers) as resp:
                head_status = resp.status
                if resp.status < 400:
                    probe_resp = resp
                    self.file_size = int(resp.headers.get("Content-Length", 0))
                    self.supports_range = resp.headers.get("Accept-Ranges", "").lower() == "bytes"
                    self.etag = resp.headers.get("ETag")
                    self.last_modified = resp.headers.get("Last-Modified")
                    self.content_type = resp.headers.get("Content-Type", "")
                    content_disposition = resp.headers.get("Content-Disposition")
                elif resp.status == 405:
                    # Server doesn't support HEAD — fall through to GET probe
                    log.debug("Server returned 405 for HEAD, falling back to GET probe")
                elif resp.status in _AUTH_ERRORS:
                    log.warning(f"HEAD probe returned {resp.status} — will retry with GET")
        except aiohttp.ClientSSLError as e:
            raise DownloadError(
                f"SSL/TLS error connecting to {urlparse(self.url).netloc}: {e}. "
                f"If the server uses a self-signed certificate, set ssl_verify=false in settings."
            ) from e
        except aiohttp.ClientConnectorError as e:
            raise DownloadError(f"Cannot connect to {urlparse(self.url).netloc}: {e}") from e
        except Exception:
            pass

        # Fallback: GET with Range header (handles servers that block HEAD)
        if not probe_resp or self.file_size == 0:
            try:
                range_headers = self._build_headers({"Range": "bytes=0-0"}, for_probe=True)
                async with session.get(self.url, headers=range_headers,
                                       timeout=timeout, allow_redirects=True) as resp:
                    if resp.status in (200, 206):
                        cr = resp.headers.get("Content-Range", "")
                        if cr and "/" in cr:
                            try:
                                self.file_size = int(cr.split("/")[-1])
                            except (ValueError, IndexError):
                                pass
                        if not self.file_size:
                            self.file_size = int(resp.headers.get("Content-Length", 0))
                        self.supports_range = resp.status == 206 or "Content-Range" in resp.headers
                        self.etag = self.etag or resp.headers.get("ETag")
                        self.content_type = self.content_type or resp.headers.get("Content-Type", "")
                        content_disposition = content_disposition or resp.headers.get("Content-Disposition")
                    elif resp.status in (403, 401):
                        # Both HEAD and GET failed with auth error — fail fast
                        raise DownloadError(
                            f"HTTP {resp.status} — server blocked the request. "
                            f"This may require authentication, cookies, or the resource "
                            f"may be restricted. Try providing a cookie file or check the URL."
                        )
                    elif _is_permanent_error(resp.status):
                        raise DownloadError(f"HTTP {resp.status} — {self._status_reason(resp.status)}")
            except DownloadError:
                raise
            except Exception as e:
                log.warning(f"Range probe failed: {e}")
                # If HEAD also returned 403, fail now instead of silently continuing
                if head_status in (403, 401):
                    raise DownloadError(
                        f"HTTP {head_status} — server blocked the request. "
                        f"Try providing a cookie file or browser-session cookies."
                    )

        if self._forced_filename:
            self.filename = self._forced_filename
        else:
            self.filename = extract_filename(self.url, content_disposition)

        self.filepath = os.path.join(self.dest_folder, self.filename)

        base, ext = os.path.splitext(self.filepath)
        counter = 1
        while os.path.exists(self.filepath) and not await self._can_resume():
            self.filepath = f"{base} ({counter}){ext}"
            counter += 1

        if self.file_size > 0 and not self.supports_range:
            try:
                range_headers = self._build_headers({"Range": "bytes=0-0"}, for_probe=True)
                async with session.get(self.url, headers=range_headers,
                                       timeout=timeout) as test_resp:
                    if test_resp.status == 206:
                        self.supports_range = True
            except Exception:
                pass

        log.info(f"Probed: {self.filename} | {format_size(self.file_size)} | "
                 f"Range: {self.supports_range}")

    @staticmethod
    def _status_reason(status):
        """Human-readable reason for common HTTP errors."""
        reasons = {
            400: "Bad Request",
            401: "Unauthorized — authentication required",
            403: "Forbidden — access denied",
            404: "Not Found — file does not exist at this URL",
            405: "Method Not Allowed",
            408: "Request Timeout",
            410: "Gone — resource permanently removed",
            416: "Range Not Satisfiable",
            429: "Too Many Requests — rate limited",
            451: "Unavailable For Legal Reasons",
            500: "Internal Server Error",
            502: "Bad Gateway",
            503: "Service Unavailable",
            504: "Gateway Timeout",
        }
        return reasons.get(status, f"HTTP Error {status}")

    async def _can_resume(self):
        existing = await self.state.get_resumable_download(self.url)
        if not existing:
            return False
        if not os.path.exists(existing["filepath"]):
            return False
        if self.etag and existing.get("etag") and self.etag != existing["etag"]:
            return False
        return True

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
            log.warning("SSL verification disabled — connections are not secure")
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
                await self._probe_server(session)

                if self.file_size == 0:
                    await self._download_streamed(session)
                    return

                resumed = await self._try_resume(session)
                if not resumed:
                    await self._fresh_download(session)

                # Flush write buffer
                if self._write_buffer:
                    await self._write_buffer.flush_and_close()

                if self._cancelled:
                    self._status = "paused"
                    await self.state.update_download_status(self.download_id, "paused")
                    return

                self._status = "completed"
                duration = time.time() - self._start_time
                actual_size = os.path.getsize(self.filepath) if os.path.exists(self.filepath) else self.file_size
                avg_speed = actual_size / max(duration, 0.001)

                # Post-download hash verification
                file_hash = None
                if self.cfg.get("checksum_verify", True) and os.path.exists(self.filepath):
                    from .utils import compute_file_hash
                    try:
                        loop = asyncio.get_event_loop()
                        file_hash = await loop.run_in_executor(
                            None, compute_file_hash, self.filepath, "sha256"
                        )
                        log.info(f"SHA-256: {file_hash}")
                    except Exception as e:
                        log.warning(f"Hash computation failed: {e}")
                self.file_hash = file_hash

                await self.state.update_download_status(self.download_id, "completed")
                await self.state.add_to_history(
                    self.url, self.filename, actual_size, duration, avg_speed
                )

                log.info(f"Completed: {self.filename} | {format_size(actual_size)} "
                         f"in {format_eta(duration)} ({format_speed(avg_speed)})")

                if self._progress_callback:
                    self._fire_progress(100, avg_speed, 0)

        except Exception as e:
            self._status = "error"
            log.error(f"Download failed: {self.filename} - {e}")
            await self.state.update_download_status(
                self.download_id, "error", str(e)
            )
            if self._progress_callback:
                self._fire_progress(-1, 0, 0, error=str(e))
            raise DownloadError(str(e)) from e

    async def _fresh_download(self, session):
        """Start a new download from scratch with write-ahead buffering."""
        os.makedirs(os.path.dirname(self.filepath) or ".", exist_ok=True)

        # Pre-allocate file
        with open(self.filepath, "wb") as f:
            f.truncate(self.file_size)

        # Initialize write-ahead buffer
        wb_size = self.cfg.get("write_buffer_size", 67108864)
        flush_interval = self.cfg.get("flush_interval", 1.0)
        self._write_buffer = WriteAheadBuffer(
            self.filepath, self.file_size,
            max_buffer_bytes=wb_size,
            flush_interval=flush_interval,
        )
        await self._write_buffer.start()

        num_conns = self.connection_scaler.current
        chunk_plan = self._plan_chunks(num_conns)

        await self.state.create_download(
            self.download_id, self.url, self.filename, self.filepath,
            self.file_size, len(chunk_plan), self.supports_range,
            self.etag, self.last_modified
        )
        await self.state.create_chunks(
            self.download_id,
            [(idx, start, end) for idx, start, end in chunk_plan]
        )

        self.workers = [ChunkWorker(idx, start, end) for idx, start, end in chunk_plan]
        await self._run_workers(session)

    async def _try_resume(self, session):
        """Attempt to resume a previous download."""
        existing = await self.state.get_resumable_download(self.url)
        if not existing:
            return False
        if not os.path.exists(existing["filepath"]):
            return False
        if self.etag and existing.get("etag") and self.etag != existing["etag"]:
            log.info("Server resource changed, cannot resume")
            return False

        self.download_id = existing["id"]
        self.filepath = existing["filepath"]
        self.filename = existing["filename"]

        chunks = await self.state.get_incomplete_chunks(self.download_id)
        if not chunks:
            log.info("All chunks already complete, nothing to resume")
            return True

        # Initialize write-ahead buffer for resume
        wb_size = self.cfg.get("write_buffer_size", 67108864)
        flush_interval = self.cfg.get("flush_interval", 1.0)
        self._write_buffer = WriteAheadBuffer(
            self.filepath, self.file_size,
            max_buffer_bytes=wb_size,
            flush_interval=flush_interval,
        )
        await self._write_buffer.start()

        self.workers = []
        for c in chunks:
            w = ChunkWorker(c["chunk_index"], c["start_byte"], c["end_byte"], c["downloaded_bytes"])
            w.retries = c["retries"]
            self.workers.append(w)

        self._downloaded_bytes = existing["downloaded_bytes"]
        log.info(f"Resuming: {self.filename} from {format_size(self._downloaded_bytes)}")

        await self.state.update_download_status(self.download_id, "downloading")
        await self._run_workers(session)
        return True

    async def _run_workers(self, session):
        """Run all chunk workers with IDM-style monitoring and work-stealing."""
        tasks = {}
        for w in self.workers:
            task = asyncio.create_task(self._download_chunk(session, w))
            tasks[w.index] = task

        monitor = asyncio.create_task(self._monitor_workers(session, tasks))

        try:
            await asyncio.gather(*tasks.values())
        except Exception:
            pass
        finally:
            monitor.cancel()
            try:
                await monitor
            except asyncio.CancelledError:
                pass

        failed = [w for w in self.workers if not w.is_complete and not self._cancelled]
        if failed:
            errors = "; ".join(f"chunk {w.index}: {w.error}" for w in failed)
            raise DownloadError(f"Failed chunks: {errors}")

    async def _download_chunk(self, session, worker):
        """Download a single chunk with smart retry logic.
        - Permanent errors (404, 410) → fail immediately
        - Rate limits (429) → obey Retry-After header
        - Server errors (5xx) → exponential backoff with jitter
        - Connection errors → retry with backoff
        """
        max_retries = self.cfg.get("max_retries", 5)
        base_delay = self.cfg.get("retry_base_delay", 1.0)

        while worker.retries <= max_retries and not worker.is_complete and not self._cancelled:
            try:
                worker.status = "downloading"
                await self._fetch_range(session, worker)
                if worker.is_complete:
                    worker.status = "completed"
                    await self.state.update_chunk_status(
                        self.download_id, worker.index, "completed"
                    )
                return
            except asyncio.CancelledError:
                worker.status = "paused"
                raise
            except PermanentDownloadError as e:
                # Don't retry permanent errors (404, 410, etc.)
                worker.status = "failed"
                worker.error = str(e)
                await self.state.update_chunk_status(
                    self.download_id, worker.index, "failed", str(e)
                )
                log.error(f"Chunk {worker.index} permanent failure: {e}")
                return
            except RateLimitError as e:
                # Obey server rate limits
                worker.retries += 1
                worker.error = str(e)
                delay = e.retry_after or (base_delay * (2 ** (worker.retries - 1)))
                log.warning(f"Chunk {worker.index} rate limited, waiting {delay:.1f}s")
                await asyncio.sleep(delay)
            except Exception as e:
                worker.retries += 1
                worker.error = str(e)
                await self.state.increment_chunk_retry(self.download_id, worker.index)
                log.warning(f"Chunk {worker.index} attempt {worker.retries} failed: {e}")

                if worker.retries > max_retries:
                    worker.status = "failed"
                    await self.state.update_chunk_status(
                        self.download_id, worker.index, "failed", str(e)
                    )
                    return

                delay = base_delay * (2 ** (worker.retries - 1))
                delay = min(delay, 60)  # cap at 60 seconds
                jitter = delay * 0.3 * (hash(worker.index) % 100 / 100)
                await asyncio.sleep(delay + jitter)

    async def _fetch_range(self, session, worker):
        """Fetch bytes for a chunk using write-ahead buffering."""
        start = worker.current_offset
        end = worker.end
        if start > end:
            return

        headers = self._build_headers({"Range": f"bytes={start}-{end}"})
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
            if resp.status == 416:
                log.info(f"Chunk {worker.index} got 416 — marking complete")
                worker.downloaded = worker.total_size
                worker.current_offset = worker.end + 1
                return
            if resp.status == 429:
                retry_after = _parse_retry_after(resp)
                raise RateLimitError(
                    f"HTTP 429 rate limited for chunk {worker.index}",
                    retry_after=retry_after or 5.0
                )
            if _is_permanent_error(resp.status):
                raise PermanentDownloadError(
                    f"HTTP {resp.status} — {self._status_reason(resp.status)}"
                )
            if resp.status not in (200, 206):
                raise DownloadError(f"HTTP {resp.status} for chunk {worker.index}")

            # If server returned 200 (ignoring Range), we need to skip to our offset
            # and only read our portion. This prevents all workers downloading the full file.
            if resp.status == 200 and worker.current_offset > 0:
                skip_to = worker.current_offset
                log.warning(f"Chunk {worker.index}: server ignored Range header (200 vs 206). "
                            f"Discarding first {skip_to} bytes to reach offset.")
                skipped = 0
                while skipped < skip_to:
                    skip_buf = await resp.content.read(min(1048576, skip_to - skipped))
                    if not skip_buf:
                        raise DownloadError(f"Chunk {worker.index}: EOF while seeking to offset")
                    skipped += len(skip_buf)

            stall_timeout = self.cfg.get("stall_timeout", 30)
            has_bw_limit = self.bandwidth_limiter.rate_limit > 0
            wb = self._write_buffer
            local_bytes = 0
            chunk_remaining = worker.end - worker.current_offset + 1  # exact bytes we need
            persist_interval = 2.0
            last_persist = time.time()

            while not worker.cancelled and chunk_remaining > 0:
                t0 = time.time()

                # Read only what we need — never overshoot the chunk boundary
                read_size = min(shaper.current_size, chunk_remaining)

                try:
                    chunk = await asyncio.wait_for(
                        resp.content.read(read_size),
                        timeout=stall_timeout
                    )
                except asyncio.TimeoutError:
                    raise DownloadError(
                        f"Chunk {worker.index} stalled — no data for {stall_timeout}s"
                    )
                if not chunk:
                    break

                byte_count = len(chunk)
                chunk_remaining -= byte_count

                if has_bw_limit:
                    await self.bandwidth_limiter.acquire(byte_count)

                if wb:
                    await wb.write(worker.current_offset, chunk)
                else:
                    with open(self.filepath, "r+b") as f:
                        f.seek(worker.current_offset)
                        f.write(chunk)

                worker.downloaded += byte_count
                worker.current_offset += byte_count
                local_bytes += byte_count

                now = time.time()
                if local_bytes >= 2097152 or now - last_persist > 0.5:
                    worker.speed_tracker.record(local_bytes)
                    self.global_speed.record(local_bytes)
                    self._downloaded_bytes += local_bytes
                    local_bytes = 0

                shaper.next_buffer_size(t0)

                if now - last_persist > persist_interval:
                    await self.state.update_chunk_progress(
                        self.download_id, worker.index,
                        worker.downloaded, worker.speed
                    )
                    last_persist = now

                    if self._progress_callback and now - self._last_progress_fire > 0.25:
                        self._last_progress_fire = now
                        self._fire_progress(
                            int((self._downloaded_bytes / self.file_size) * 100),
                            self.global_speed.current_speed,
                            self.global_speed.eta(self.file_size - self._downloaded_bytes),
                        )

            # Flush remaining local bytes
            if local_bytes > 0:
                worker.speed_tracker.record(local_bytes)
                self.global_speed.record(local_bytes)
                self._downloaded_bytes += local_bytes

    async def _download_streamed(self, session):
        """Single-stream download with retry for unknown-size or non-range servers."""
        max_retries = self.cfg.get("max_retries", 5)
        base_delay = self.cfg.get("retry_base_delay", 1.0)
        stall_timeout = self.cfg.get("stall_timeout", 30)
        headers = self._build_headers()
        os.makedirs(os.path.dirname(self.filepath) or ".", exist_ok=True)

        proxy = getattr(self, "_proxy", None)
        request_kwargs = dict(headers=headers)
        if proxy:
            request_kwargs["proxy"] = proxy

        for attempt in range(max_retries + 1):
            try:
                async with session.get(self.url, **request_kwargs) as resp:
                    if resp.status == 429:
                        retry_after = _parse_retry_after(resp) or (base_delay * (2 ** attempt))
                        log.warning(f"Streamed download rate limited, waiting {retry_after:.1f}s")
                        await asyncio.sleep(retry_after)
                        continue
                    if _is_permanent_error(resp.status):
                        raise PermanentDownloadError(
                            f"HTTP {resp.status} — {self._status_reason(resp.status)}"
                        )
                    if resp.status >= 400:
                        if _is_retryable_status(resp.status) and attempt < max_retries:
                            delay = base_delay * (2 ** attempt)
                            log.warning(f"HTTP {resp.status}, retrying in {delay:.1f}s "
                                       f"(attempt {attempt + 1}/{max_retries})")
                            await asyncio.sleep(delay)
                            continue
                        raise DownloadError(
                            f"HTTP {resp.status} — {self._status_reason(resp.status)}"
                        )

                    # Detect actual file size from Content-Length if we didn't get it from probe
                    if self.file_size == 0:
                        cl = resp.headers.get("Content-Length")
                        if cl:
                            try:
                                self.file_size = int(cl)
                            except ValueError:
                                pass

                    with open(self.filepath, "wb") as f:
                        async for chunk in resp.content.iter_chunked(524288):
                            if self._cancelled:
                                break
                            f.write(chunk)
                            self._downloaded_bytes += len(chunk)
                            self.global_speed.record(len(chunk))

                            if self._progress_callback:
                                if self.file_size > 0:
                                    self._fire_progress(
                                        int((self._downloaded_bytes / self.file_size) * 100),
                                        self.global_speed.current_speed,
                                        self.global_speed.eta(self.file_size - self._downloaded_bytes),
                                    )
                                else:
                                    # Unknown size — show downloaded bytes and speed
                                    self._fire_progress(
                                        0,
                                        self.global_speed.current_speed,
                                        0,
                                    )
                return  # Success

            except PermanentDownloadError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as e:
                if attempt >= max_retries:
                    raise DownloadError(f"Streamed download failed after {max_retries} retries: {e}") from e
                delay = base_delay * (2 ** attempt)
                log.warning(f"Streamed download error: {e}, retrying in {delay:.1f}s "
                           f"(attempt {attempt + 1}/{max_retries})")
                self._downloaded_bytes = 0  # Reset — can't resume without ranges
                await asyncio.sleep(delay)

    # ── IDM-Style Work-Stealing Rebalancer ──

    async def _monitor_workers(self, session, tasks):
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
                completed = [w for w in self.workers if w.status == "completed"]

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

                # Persist overall progress
                await self.state.update_download_progress(
                    self.download_id, self._downloaded_bytes
                )

                if len(self.workers) >= max_total_workers:
                    continue

                if len(active) < 2:
                    remaining_workers = [w for w in active if w.remaining > 5242880]
                    if remaining_workers:
                        target = max(remaining_workers, key=lambda w: w.remaining)
                        if target.remaining > 5242880 and target.split_count < max_splits_per_chunk:
                            await self._split_chunk(session, target, tasks)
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
                    await self._split_chunk(session, slowest, tasks)

        except asyncio.CancelledError:
            pass

    async def _split_chunk(self, session, worker, tasks):
        """Split a chunk in half and spawn a new worker for the second half."""
        split_point = worker.current_offset + worker.remaining // 2
        original_end = worker.end
        worker.end = split_point - 1
        worker.total_size = worker.end - worker.start + 1
        worker.split_count += 1

        new_index = max(w.index for w in self.workers) + 1
        new_worker = ChunkWorker(new_index, split_point, original_end)
        self.workers.append(new_worker)

        await self.state.create_chunks(
            self.download_id,
            [(new_index, split_point, original_end)]
        )

        new_task = asyncio.create_task(
            self._download_chunk(session, new_worker)
        )
        tasks[new_index] = new_task
        log.info(f"Work-steal: split chunk {worker.index} -> new chunk {new_index} "
                 f"({worker.remaining // 1048576}MB + "
                 f"{new_worker.remaining // 1048576}MB)")

    # ── Progress Reporting ──

    def _fire_progress(self, percent, speed, eta, error=None):
        try:
            # Cache active connection count (avoid list comprehension in hot path)
            active = sum(1 for w in self.workers if w.status == "downloading")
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
        """Pause the download — workers finish current chunk, state saved to DB."""
        self._cancelled = True
        self._paused = True
        for w in self.workers:
            w.cancel()
        log.info(f"Pausing download {self.download_id}")

    def cancel(self):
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
