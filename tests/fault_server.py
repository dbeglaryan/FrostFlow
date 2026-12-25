"""A small local web server that misbehaves on purpose. Standard library only.

    with FaultServer() as srv:
        res = srv.add("/a.bin", random_bytes(4 << 20), faults=[Drop(after=1000)])
        ... download srv.url("/a.bin") ...
        srv.data_requests("/a.bin")   # what the client really asked for

    with one_file(random_bytes(4 << 20)) as res:   # the same file at every path
        ... download res.base + "/any/name.bin" ...

Everything on a Resource can be changed while the server runs. Faults in `faults`
are used up in order, one per data request. The one-byte range that FrostFlow sends
as a probe never uses up a fault.

Run `python tests/fault_server.py` to try the app against it by hand.
"""

import gzip
import hashlib
import random
import socket
import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable, Optional

PROBE = "bytes=0-0"


def random_bytes(size, seed=1):
    return random.Random(seed).randbytes(size)


def sha(data):
    return hashlib.sha256(data).hexdigest()


@dataclass
class Status:
    """Answer with an error status, optionally with Retry-After."""
    code: int
    retry_after: Optional[float] = None


@dataclass
class Drop:
    """Cut the connection after this many body bytes."""
    after: int


@dataclass
class Short:
    """A correct 206 that covers fewer bytes than were asked for."""
    size: int


@dataclass
class IgnoreRange:
    """Answer 200 with the whole file although a range was asked for."""


@dataclass
class Resource:
    body: bytes
    etag: Optional[str] = '"v1"'
    last_modified: Optional[str] = "Tue, 01 Dec 2026 00:00:00 GMT"
    content_type: str = "application/octet-stream"
    headers: dict = field(default_factory=dict)  # extra headers on every good reply
    ranges: bool = True             # False: no Accept-Ranges, always the whole file
    head_status: int = 200
    cookie: Optional[str] = None    # 403 unless the Cookie header holds this
    gzip_when_accepted: bool = False
    chunked: bool = False           # a 200 has no Content-Length
    unknown_total: bool = False     # Content-Range: bytes a-b/*
    claimed_size: Optional[int] = None  # Content-Length of a 200, whatever is really sent
    wrong_range: bool = False       # a 206 that holds other bytes than were asked for
    max_reply: int = 0              # at most this many bytes per 206, 0 = no limit
    rate: float = 0                 # body bytes per second per connection, 0 = no limit
    rate_for: Optional[Callable] = None    # rate_for(start) replaces rate
    status_for: Optional[Callable] = None  # status_for(start) -> error status or None
    on_get: Optional[Callable] = None      # on_get(resource) before each data reply
    delay: float = 0                # seconds before every reply
    hold_after: Optional[int] = None  # send this many body bytes, then wait for `release`
    faults: deque = field(default_factory=deque)
    release: threading.Event = field(default_factory=threading.Event)
    base: str = ""                  # http://127.0.0.1:port
    requests: list = field(default_factory=list)
    sent: int = 0                   # body bytes sent for data requests

    def __post_init__(self):
        self.faults = deque(self.faults)

    @property
    def data_gets(self):
        return [r for r in self.requests if r.method == "GET" and r.range != PROBE]


@dataclass
class Request:
    method: str
    path: str
    range: Optional[str]
    headers: dict
    time: float
    status: int = 0
    sent: int = 0
    body: bytes = b""


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def log_message(self, *args):
        pass

    def _begin(self, body=b""):
        srv = self.server.owner
        path = self.path.split("?")[0]
        rec = Request(self.command, path, self.headers.get("Range"), dict(self.headers), time.time(), body=body)
        with srv.lock:
            srv.requests.append(rec)
            res = srv.resources.get(path) or srv.resources.get("*")
            if res:
                res.requests.append(rec)
        if res and res.delay:
            time.sleep(res.delay)
        return srv, res, rec

    def _reply(self, rec, status, headers):
        rec.status = status
        self.send_response(status)
        for key, value in headers.items():
            if value is not None:
                self.send_header(key, str(value))
        self.end_headers()

    def _body_and_headers(self, res):
        body = res.body
        headers = {"Content-Type": res.content_type, "ETag": res.etag, "Last-Modified": res.last_modified,
                   "Accept-Ranges": "bytes" if res.ranges and not res.chunked else None, **res.headers}
        if res.gzip_when_accepted and "gzip" in self.headers.get("Accept-Encoding", ""):
            body = gzip.compress(body, 1)
            headers["Content-Encoding"] = "gzip"
        return body, headers

    def _no_cookie(self, res):
        return res.cookie and res.cookie not in self.headers.get("Cookie", "")

    def do_HEAD(self):
        _, res, rec = self._begin()
        if res is None:
            return self._reply(rec, 404, {"Content-Length": 0})
        if res.head_status != 200 or self._no_cookie(res):
            return self._reply(rec, 403 if res.head_status == 200 else res.head_status, {"Content-Length": 0})
        body, headers = self._body_and_headers(res)
        if not res.chunked and not res.unknown_total:
            headers["Content-Length"] = len(body)
        self._reply(rec, 200, headers)

    def do_POST(self):
        _, _, rec = self._begin(self.rfile.read(int(self.headers.get("Content-Length", 0))))
        self._reply(rec, 204, {})

    def do_GET(self):
        srv, res, rec = self._begin()
        if res is None:
            return self._reply(rec, 404, {"Content-Length": 0})
        if self._no_cookie(res):
            return self._reply(rec, 403, {"Content-Length": 0})
        first, last = 0, None
        if rec.range:
            first, _, last = rec.range.removeprefix("bytes=").partition("-")
            first, last = int(first), int(last) if last else None
        fault = None
        if rec.range != PROBE:
            with srv.lock:
                if res.on_get:
                    res.on_get(res)
                fault = res.faults.popleft() if res.faults else None
            status = res.status_for(first) if res.status_for else None
            if status:
                fault = Status(status)
        if isinstance(fault, Status):
            return self._reply(rec, fault.code, {"Content-Length": 0, "Retry-After": fault.retry_after})

        body, headers = self._body_and_headers(res)
        total = len(body)
        # If-Range: a client that sends an old validator must get the whole new file.
        stale = self.headers.get("If-Range") not in (None, res.etag, res.last_modified)
        if rec.range and res.ranges and not res.chunked and not stale and not isinstance(fault, IgnoreRange):
            start, end = first, min(total - 1 if last is None else last, total - 1)
            if start >= total:
                return self._reply(rec, 416, {"Content-Length": 0, "Content-Range": f"bytes */{total}"})
            if isinstance(fault, Short):
                end = min(end, start + fault.size - 1)
            if res.max_reply:
                end = min(end, start + res.max_reply - 1)
            if res.wrong_range and rec.range != PROBE:
                start, end = 0, end - start
            shown = "*" if res.unknown_total else total
            status, headers["Content-Range"] = 206, f"bytes {start}-{end}/{shown}"
            headers["Content-Length"] = end - start + 1
        else:
            status, start, end = 200, 0, total - 1
            if res.chunked:
                headers["Transfer-Encoding"] = "chunked"
            else:
                headers["Content-Length"] = total if res.claimed_size is None else res.claimed_size
        self._reply(rec, status, headers)
        self._send_body(srv, res, rec, body[start:end + 1], fault, start, status == 200 and res.chunked)

    def _send_body(self, srv, res, rec, data, fault, start, chunked):
        limit = fault.after if isinstance(fault, Drop) else len(data)
        probe = rec.range == PROBE
        rate = 0 if probe else res.rate_for(start) if res.rate_for else res.rate
        step = int(max(1024, min(65536, rate // 20))) if rate else 65536
        srv._enter(rec.path, probe)
        counted = True
        try:
            while rec.sent < min(limit, len(data)):
                if res.hold_after is not None and not probe and rec.sent >= res.hold_after:
                    res.release.wait(20)
                stop = rec.sent + step
                if res.hold_after is not None and rec.sent < res.hold_after:
                    stop = min(stop, res.hold_after)
                piece = data[rec.sent:min(stop, limit)]
                last = rec.sent + len(piece) >= len(data)
                if last:  # stop counting first: the client may move on as soon as it has this piece
                    srv._leave(rec.path, probe)
                    counted = False
                self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece) if chunked else piece)
                rec.sent += len(piece)
                if not probe:
                    with srv.lock:
                        res.sent += len(piece)
                if rate and not last:
                    time.sleep(len(piece) / rate)
            if chunked and not isinstance(fault, Drop):
                self.wfile.write(b"0\r\n\r\n")
        except OSError:
            self.close_connection = True  # the client went away
        finally:
            if counted:
                srv._leave(rec.path, probe)
        if isinstance(fault, Drop) or (rec.status == 200 and res.claimed_size is not None):
            self.close_connection = True
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


class _HTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    request_queue_size = 128

    def handle_error(self, request, client_address):
        pass  # clients that hang up are normal here


class FaultServer:
    def __init__(self):
        self.lock = threading.Lock()
        self.resources = {}
        self.requests = []
        self.peak_paths = 0   # most different files being sent at one moment
        self._active = {}
        self._http = _HTTPServer(("127.0.0.1", 0), _Handler)
        self._http.owner = self
        self.base = f"http://127.0.0.1:{self._http.server_address[1]}"

    def __enter__(self):
        threading.Thread(target=self._http.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def __exit__(self, *exc):
        for res in self.resources.values():
            res.release.set()
        self._http.shutdown()
        self._http.server_close()

    def add(self, path, body=b"", **options):
        self.resources[path] = Resource(body, base=self.base, **options)
        return self.resources[path]

    def url(self, path):
        return self.base + path

    def data_requests(self, path):
        with self.lock:
            return [r for r in self.requests if r.path == path and r.method == "GET" and r.range != PROBE]

    def posts(self, path):
        with self.lock:
            return [r for r in self.requests if r.path == path and r.method == "POST"]

    def bytes_sent(self, path):
        return sum(r.sent for r in self.data_requests(path))

    def _enter(self, path, probe):
        if probe:
            return
        with self.lock:
            self._active[path] = self._active.get(path, 0) + 1
            self.peak_paths = max(self.peak_paths, sum(1 for n in self._active.values() if n))

    def _leave(self, path, probe):
        if probe:
            return
        with self.lock:
            self._active[path] -= 1


@contextmanager
def one_file(body, **options):
    """A server with the same file at every path. Yields its Resource."""
    with FaultServer() as server:
        yield server.add("*", body, **options)


if __name__ == "__main__":
    with FaultServer() as server:
        rnd = random_bytes(32 << 20)
        server.add("/good.bin", rnd)
        server.add("/slow.bin", rnd, rate=256 << 10)
        server.add("/no-range.bin", rnd, ranges=False)
        server.add("/drops.bin", rnd, faults=[Drop(500_000)] * 6)
        server.add("/busy.bin", rnd, faults=[Status(503)] * 6)
        server.add("/no-size.bin", rnd, chunked=True)
        server.add("/too-short.bin", rnd, ranges=False, claimed_size=len(rnd) + 1000)
        server.add("/always-503.bin", rnd, faults=[Status(503)] * 10_000)
        for name in server.resources:
            print(server.url(name))
        print("Ctrl+C to stop")
        try:
            threading.Event().wait()
        except KeyboardInterrupt:
            pass
