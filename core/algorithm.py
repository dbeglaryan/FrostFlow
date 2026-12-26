import os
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
    """Bounded queue between the network and the disk.

    Chunk workers queue (offset, data). One background task writes batches to the
    file in a thread. Two promises the engine relies on:
    - owner.committed grows only after the bytes were written to the file.
    - at most max_buffer_bytes are held in memory; write() waits when it is full.
    """

    BATCH_BYTES = 16777216  # write at most this much before counting it and making room

    def __init__(self, filepath, max_buffer_bytes=134217728, flush_interval=0.5):
        self._filepath = filepath
        self._max_buffer = max(max_buffer_bytes, 1)  # 0 would make write() wait for ever
        self._flush_interval = flush_interval
        self._pending = deque()  # (offset, data, owner)
        self._held = 0  # bytes queued plus bytes in the batch being written
        self._wake = asyncio.Event()  # tells the flusher to stop waiting
        self._room = asyncio.Event()  # tells writers a batch is done, or that writing failed
        self._done = False
        self._flusher_task = None
        self._file = None
        self._file_lock = threading.Lock()  # batches, fsync and close run in threads
        self.error = None  # first disk error; writing stops for good after it

    async def start(self):
        """Open the file and start the background flusher."""
        self._file = open(self._filepath, "r+b")
        self._flusher_task = asyncio.create_task(self._flusher_loop())

    async def write(self, offset: int, data: bytes, owner):
        """Queue a write. Waits while the buffer is full. Raises the disk error if writing failed."""
        while self._held >= self._max_buffer and self.error is None:
            self._room.clear()
            await self._room.wait()
        if self.error is not None:
            raise self.error
        self._pending.append((offset, data, owner))
        self._held += len(data)
        if self._held >= min(self.BATCH_BYTES, self._max_buffer):
            self._wake.set()

    async def _flusher_loop(self):
        loop = asyncio.get_running_loop()
        try:
            while not self._done or self._pending:
                if not self._done and self._held < self.BATCH_BYTES:
                    try:
                        async with asyncio.timeout(self._flush_interval):
                            await self._wake.wait()
                    except asyncio.TimeoutError:
                        pass
                self._wake.clear()

                batch, batch_bytes = [], 0
                while self._pending and batch_bytes < self.BATCH_BYTES:
                    item = self._pending.popleft()
                    batch.append(item)
                    batch_bytes += len(item[1])
                if not batch:
                    continue

                await loop.run_in_executor(None, self._write_batch, batch)
                for _, data, owner in batch:
                    owner.committed += len(data)
                self._held -= batch_bytes
                self._room.set()
        except Exception as e:
            self.error = e
            self._room.set()  # wake every waiting writer so it can raise

    def _write_batch(self, batch):
        batch = sorted(batch, key=lambda x: x[0])  # sequential order for spinning disks
        with self._file_lock:
            for offset, data, _ in batch:
                self._file.seek(offset)
                self._file.write(data)
            self._file.flush()  # out of Python, into the OS cache

    def _fsync(self):
        with self._file_lock:
            if self._file:
                os.fsync(self._file.fileno())

    async def sync(self):
        """Force everything written so far onto the disk, so it survives a power cut.

        A failed fsync is final: Linux reports lost pages once, and the next fsync succeeds.
        """
        if self.error is not None:
            raise self.error
        try:
            await asyncio.get_running_loop().run_in_executor(None, self._fsync)
        except OSError as e:
            self.error = e
            self._room.set()
            raise

    async def close(self):
        """Write what is queued, sync and close. Never raises: check .error afterwards."""
        self._done = True
        self._wake.set()
        if self._flusher_task:
            await self._flusher_task
        if self._file:
            try:
                if self.error is None:
                    await self.sync()
            except OSError as e:
                self.error = e
            with self._file_lock:
                f, self._file = self._file, None
                try:
                    f.close()
                except OSError as e:
                    self.error = self.error or e

    @property
    def buffered_bytes(self):
        return self._held
