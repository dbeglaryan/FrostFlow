import time
import asyncio
import threading
from collections import deque


class AIMDShaper:
    """Additive Increase / Multiplicative Decrease buffer sizing.
    Adapts read buffer size based on network latency to maximize throughput.

    TURBO: More aggressive defaults — ramps up faster, larger max buffer."""

    def __init__(self, min_size=16384, max_size=8388608, initial=524288,
                 target_latency=0.10, increase_rate=1.5, decrease_rate=0.6):
        self.min_size = min_size
        self.max_size = max_size
        self.current_size = initial
        self.target_latency = target_latency
        self.increase_rate = increase_rate
        self.decrease_rate = decrease_rate

    def next_buffer_size(self, start_time: float) -> int:
        elapsed = max(time.time() - start_time, 0.001)
        if elapsed < self.target_latency:
            new_size = int(self.current_size * self.increase_rate)
        else:
            new_size = int(self.current_size * self.decrease_rate)
        self.current_size = max(self.min_size, min(new_size, self.max_size))
        return self.current_size


class SpeedTracker:
    """Rolling-window speed calculation with ETA estimation."""

    def __init__(self, window_seconds=3.0):
        self.window = window_seconds
        self._samples = deque()  # (timestamp, bytes_count)
        self._total_bytes = 0
        self._start_time = time.time()

    def record(self, byte_count: int):
        now = time.time()
        self._samples.append((now, byte_count))
        self._total_bytes += byte_count
        cutoff = now - self.window
        while self._samples and self._samples[0][0] < cutoff:
            self._samples.popleft()

    @property
    def current_speed(self) -> float:
        """Bytes per second over the rolling window."""
        if len(self._samples) < 2:
            return 0.0
        span = self._samples[-1][0] - self._samples[0][0]
        if span <= 0:
            return 0.0
        total = sum(b for _, b in self._samples)
        return total / span

    @property
    def average_speed(self) -> float:
        """Average bytes per second since tracking started."""
        elapsed = time.time() - self._start_time
        if elapsed <= 0:
            return 0.0
        return self._total_bytes / elapsed

    def eta(self, remaining_bytes: int) -> float:
        """Estimated seconds to completion based on current speed."""
        speed = self.current_speed
        if speed <= 0:
            return float("inf")
        return remaining_bytes / speed


class BandwidthLimiter:
    """Token-bucket rate limiter for bandwidth throttling."""

    def __init__(self, rate_limit: int = 0):
        """rate_limit: max bytes/sec. 0 = unlimited."""
        self._rate_limit = rate_limit
        self._tokens = 0.0
        self._last_refill = time.time()
        self._lock = asyncio.Lock()

    @property
    def rate_limit(self):
        return self._rate_limit

    @rate_limit.setter
    def rate_limit(self, value: int):
        self._rate_limit = max(0, value)

    async def acquire(self, byte_count: int):
        """Wait until enough tokens are available to send byte_count bytes."""
        if self._rate_limit <= 0:
            return

        async with self._lock:
            now = time.time()
            elapsed = now - self._last_refill
            self._tokens = min(
                self._rate_limit * 2,  # burst cap = 2 seconds
                self._tokens + elapsed * self._rate_limit
            )
            self._last_refill = now

            if self._tokens >= byte_count:
                self._tokens -= byte_count
                return

            deficit = byte_count - self._tokens
            wait_time = deficit / self._rate_limit
            self._tokens = 0

        if wait_time > 0:
            await asyncio.sleep(wait_time)


class ConnectionScaler:
    """Dynamically scales connection count based on server behavior."""

    def __init__(self, min_conns=4, max_conns=32, initial=None):
        self.min_conns = min_conns
        self.max_conns = max_conns
        self.current = initial if initial is not None else max_conns  # start at max, scale down
        self._speed_history = deque(maxlen=10)
        self._last_adjustment = time.time()
        self._cooldown = 5.0  # seconds between adjustments

    def record_aggregate_speed(self, total_speed: float):
        """Record total download speed for all connections combined."""
        self._speed_history.append((self.current, total_speed))

    def should_scale(self) -> int:
        """Returns recommended connection count. Call periodically."""
        now = time.time()
        if now - self._last_adjustment < self._cooldown:
            return self.current

        if len(self._speed_history) < 3:
            # Not enough data, try ramping up
            new = min(self.current + 4, self.max_conns)
            if new != self.current:
                self._last_adjustment = now
                self.current = new
            return self.current

        # Compare speed-per-connection at different connection counts
        recent = list(self._speed_history)[-5:]
        avg_efficiency = sum(s / max(c, 1) for c, s in recent) / len(recent)
        last_efficiency = recent[-1][1] / max(recent[-1][0], 1)

        if last_efficiency > avg_efficiency * 1.05:
            # Getting better, try more connections
            new = min(self.current + 2, self.max_conns)
        elif last_efficiency < avg_efficiency * 0.8:
            # Getting worse, reduce connections
            new = max(self.current - 2, self.min_conns)
        else:
            new = self.current

        if new != self.current:
            self._last_adjustment = now
            self.current = new
        return self.current


class WriteAheadBuffer:
    """Lock-free write-ahead buffer that decouples network reads from disk writes.

    Uses deque's GIL-atomic append (no async lock needed for writes).
    Network coroutines dump data instantly. A background flusher batches
    writes to disk asynchronously with sequential I/O optimization.

    This is the same technique used by IDM and aria2c for max throughput."""

    def __init__(self, filepath, file_size, max_buffer_bytes=134217728,
                 flush_interval=0.5):
        self._filepath = filepath
        self._file_size = file_size
        self._max_buffer = max_buffer_bytes
        self._flush_interval = flush_interval

        # Pending writes: deque of (offset, data) tuples
        # deque.append() is GIL-atomic — no lock needed for producers
        self._pending = deque()
        self._pending_bytes = 0
        self._flush_event = asyncio.Event()
        self._done = False
        self._total_written = 0
        self._flusher_task = None
        # Keep file handle open to avoid open/close overhead per flush
        self._file = None

    async def start(self):
        """Start the background flusher."""
        self._file = open(self._filepath, "r+b")
        self._flusher_task = asyncio.create_task(self._flusher_loop())

    async def write(self, offset: int, data: bytes):
        """Queue a write. Lock-free — returns immediately."""
        self._pending.append((offset, data))
        self._pending_bytes += len(data)  # atomic under GIL

        # If buffer is getting full, signal immediate flush
        if self._pending_bytes >= self._max_buffer * 0.8:
            self._flush_event.set()

    async def _flusher_loop(self):
        """Background loop that flushes pending writes to disk."""
        loop = asyncio.get_event_loop()
        while not self._done or self._pending_bytes > 0:
            try:
                await asyncio.wait_for(
                    self._flush_event.wait(),
                    timeout=self._flush_interval
                )
            except asyncio.TimeoutError:
                pass
            self._flush_event.clear()

            if not self._pending:
                continue

            # Drain the deque — atomic popleft, no lock needed
            batch = []
            batch_bytes = 0
            while self._pending:
                try:
                    item = self._pending.popleft()
                    batch.append(item)
                    batch_bytes += len(item[1])
                except IndexError:
                    break
            self._pending_bytes -= batch_bytes

            if not batch:
                continue

            # Sort by offset for sequential write pattern (disk elevator optimization)
            batch.sort(key=lambda x: x[0])

            # Write to disk in thread pool
            await loop.run_in_executor(None, self._write_batch, batch)
            self._total_written += batch_bytes

    def _write_batch(self, batch):
        """Write a batch of (offset, data) to the file. Runs in thread pool."""
        f = self._file
        for offset, data in batch:
            f.seek(offset)
            f.write(data)
        f.flush()  # ensure data hits OS buffer cache

    async def flush_and_close(self):
        """Flush remaining data and stop the flusher."""
        self._done = True
        self._flush_event.set()
        if self._flusher_task:
            await self._flusher_task
        if self._file:
            self._file.close()
            self._file = None

    @property
    def buffered_bytes(self):
        return self._pending_bytes
