"""serving.py — a local HTTP server that finishes the requests it is answering before it stops, and
a request body read with a limit.

A service manager stops a server with SIGTERM, and Python's default answer to SIGTERM ends the
process at once. A `ThreadingHTTPServer` answers each request on a daemon thread, so every request
in progress dies with it and its caller reads a closed connection, even when the stop was a planned
restart. `DrainingMixin` counts the requests in progress, and `serve_until_stopped` turns SIGTERM
into a drain: the server stops accepting, the open requests get up to `drain_s` seconds to finish,
then the server closes. A service manager waits for the process to exit before it kills it (launchd
waits 20 seconds by default), so a drain shorter than that loses nothing.

A caller still meets the short gap between the old process and the new one. `retry_refused` repeats
a call whose connection was refused, which means the request never reached any server, so it is
safe for any method. A request that reached the server and then lost its connection is never
repeated here, because its effect is unknown.

    class MyServer(DrainingMixin, ThreadingHTTPServer): ...
    serve_until_stopped(MyServer(("127.0.0.1", 8000), Handler), drain_s=10)

    answer = retry_refused(lambda: urllib.request.urlopen(url, timeout=5).read())

A handler that reads a request body takes the size from the caller's Content-Length, so a caller
decides how much the handler reads, and a value that is not a number raises inside the handler
where nothing answers it. `read_body` checks the header first and refuses with a status to send
back (`BodyRefused`: 400 for a header that is not a whole number or a body that ends early, 413
for a body over the cap), and `json_object` turns the bytes into one JSON object or refuses with
a 400.

    def do_POST(self):
        try:
            body = serving.json_object(serving.read_body(self, cap=4096))
        except serving.BodyRefused as e:
            self.close_connection = True      # what the caller sent beyond the cap stays unread
            return self.send_error(e.status, e.reason)

A request that never ends leaves no trace of its own. Its thread waits, its caller times out, and a
log line written when a request finishes is never written. `DrainingMixin.running` lists the
requests in progress, each with its request line, how long it has run and the stack of the thread
answering it, and `watch_running` logs each request still running after a number of seconds, once,
while it still waits, and again when it ends. The stack names the line it waits on. The watch only
logs. It never ends a request, stops its thread or closes its connection or anything the request
holds, so a request it names goes on exactly as it would without the watch.

    watch = serving.watch_running(server, after_s=60, log=print)
    ...
    watch.set()                               # stops the watch

A line from the watch is joined to what other tools see of the same request (a database's list of
sessions, a sample of them, a client's own timeout report) by time and by name. Each line carries
the wall-clock time the request started and the time of the look, never only an elapsed figure, and
the labels the request gave itself. `label(key, value)`, called on the thread that answers a
request, attaches one: a handler that opens a database connection can label the request with that
connection's server process id, which is the id the database lists the session under.

    serving.label("db pid", conn.info.backend_pid)

A log of the slow requests alone cannot say how often the server is slow, because nothing counts the
others. `RequestCount` counts every finished request by the first part of its path and gives one line
for each window of time, with how many there were and how many of them were slow.

    count = serving.RequestCount(every_s=300, slow_s=2)
    ...
    line = count.add(path, seconds)           # after each request, None until the window has passed
"""
from __future__ import annotations

import errno
import json
import signal
import sys
import threading
import time
import traceback
from datetime import datetime
from typing import Callable, Optional, TypeVar

T = TypeVar("T")

#: the bytes `read_body` reads when no cap is given: one mebibyte, which holds any JSON a small API takes
DEFAULT_CAP = 1 << 20

#: seconds a stopping server waits for the requests it is answering
DRAIN_S = 10.0

# the labels each request in progress gave itself with `label`, by the id of the thread answering it. A thread
# answers one request at a time, so its id names the request while it runs; the entry is made when the request's
# thread starts and dropped when it ends
_labels: dict[int, dict[str, object]] = {}
_labels_lock = threading.Lock()


def label(key: str, value: object) -> bool:
    """Attach `key` = `value` to the request the calling thread is answering, for `running` and
    `watch_running` to show beside it (a second call with the same key replaces the value). Called
    on a thread that answers no request of a DrainingMixin server, it does nothing. Returns whether
    the label was attached."""
    with _labels_lock:
        mine = _labels.get(threading.get_ident())
        if mine is None:
            return False
        mine[str(key)] = value
        return True


def wall(t: float) -> str:
    """A time.time() value as local time with milliseconds and its UTC offset
    (2026-01-02T03:04:05.678+02:00), the form a database prints a session's start in."""
    return datetime.fromtimestamp(t).astimezone().isoformat(timespec="milliseconds")


class DrainingMixin:
    """Mix in before ThreadingHTTPServer: counts the requests in progress, so `drain` can wait for
    them. A request is counted from the moment it is accepted, before its thread starts, so one
    accepted just before the stop is waited for too."""

    def __init__(self, *args, **kwargs):
        self._open = 0
        self._idle = threading.Condition()
        # the thread answering each request in progress: its id -> (monotonic start, client address, wall-clock
        # start). Not `_threads`, which socketserver.ThreadingMixIn keeps for its own list of threads
        self._answering: dict[int, tuple[float, object, float]] = {}
        super().__init__(*args, **kwargs)

    @property
    def open_requests(self) -> int:
        with self._idle:
            return self._open

    def process_request(self, request, client_address):
        with self._idle:
            self._open += 1
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._done()
            raise

    def process_request_thread(self, request, client_address):
        me = threading.get_ident()
        with _labels_lock:
            _labels[me] = {}
        with self._idle:
            self._answering[me] = (time.monotonic(), client_address, time.time())
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self._idle:
                self._answering.pop(me, None)
            with _labels_lock:
                _labels.pop(me, None)
            self._done()

    def running(self, older_than: float = 0.0) -> list[dict]:
        """The requests in progress that have run at least `older_than` seconds, longest first. Each
        is a dict with `thread` (the thread's id), `started` (its time.monotonic() start, which with
        `thread` names one request, since a thread's id is reused after it ends), `started_at` (the
        same start as a time.time() value, the wall clock other tools read), `client` (the caller's
        address), `seconds`, `request` (the request line, None until the handler has read it),
        `labels` (what the request attached with `label`, a new dict) and `stack` (the thread's
        stack as text, innermost call last, empty when the thread has just ended). A request counts
        from the moment its thread starts."""
        now = time.monotonic()
        with self._idle:
            threads = dict(self._answering)
        with _labels_lock:
            labels = {ident: dict(_labels.get(ident) or {}) for ident in threads}
        frames = sys._current_frames()
        out = []
        for ident, (started, client, started_at) in threads.items():
            seconds = now - started
            if seconds < older_than:
                continue
            frame = frames.get(ident)
            out.append({"thread": ident, "started": started, "started_at": started_at, "client": client,
                        "seconds": round(seconds, 3), "request": _request_line(frame), "labels": labels[ident],
                        "stack": "".join(traceback.format_stack(frame)) if frame is not None else ""})
        return sorted(out, key=lambda r: -r["seconds"])

    def _done(self) -> None:
        with self._idle:
            self._open -= 1
            self._idle.notify_all()

    def wait_idle(self, limit: float) -> int:
        """Wait up to `limit` seconds for every request in progress to finish. Returns how many
        were still open when it stopped waiting (0 when all finished)."""
        deadline = time.monotonic() + limit
        with self._idle:
            while self._open > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._idle.wait(left)
            return self._open


def _request_line(frame) -> Optional[str]:
    """The request line of the handler running in `frame` or any frame that called it: the first
    frame whose `self` has a `requestline`, as http.server's handlers do once they read it."""
    while frame is not None:
        line = getattr(frame.f_locals.get("self"), "requestline", None)
        if isinstance(line, str) and line:
            return line
        frame = frame.f_back
    return None


def _labels_text(labels: dict) -> str:
    return "".join(f", {k} {v}" for k, v in labels.items())


def watch_running(server, after_s: float, log: Callable[[str], None], *,
                  every_s: Optional[float] = None) -> threading.Event:
    """Log each request of `server` (a DrainingMixin server) that is still running `after_s` seconds
    after it started, once, with its request line, the wall-clock time it started and the time of the
    look, its labels (`label`) and its stack, and log again when it ends, with its start and its
    labels as last seen. Looks every `every_s` seconds (a quarter of `after_s` by default, at least
    0.05). Runs on a daemon thread and returns an Event, which stops it when set. A failure inside
    one look is logged and the watch goes on. It only logs: it never ends a request, stops its
    thread or closes anything the request holds, so a request it names answers as it would have
    without the watch."""
    every = every_s if every_s is not None else max(after_s / 4, 0.05)
    stop = threading.Event()
    # (thread id, start) -> (request line, wall-clock start, labels as last seen), for each request logged as running
    # and not yet seen to end
    seen: dict[tuple[int, float], tuple[Optional[str], float, dict]] = {}

    def look() -> None:
        for r in server.running(after_s):
            key = (r["thread"], r["started"])
            if key not in seen:
                log(f"request still running after {r['seconds']:.1f}s (started {wall(r['started_at'])}, "
                    f"seen {wall(time.time())}): {r['request'] or 'request line not read yet'} "
                    f"from {r['client']}, thread {r['thread']}{_labels_text(r['labels'])}, waiting in\n"
                    f"{r['stack'].rstrip()}")
            # The request line is read from the handler's frame, so between the handler's return and the
            # thread's cleanup a look finds none. Keep what an earlier look read, or the end is logged as
            # "request line not read" for a request whose line was known.
            before = seen.get(key)
            seen[key] = (r["request"] or (before[0] if before else None), r["started_at"],
                         r["labels"] or (before[2] if before else r["labels"]))
        with server._idle:
            alive = {(ident, started) for ident, (started, _client, _at) in server._answering.items()}
        for key in [k for k in seen if k not in alive]:
            request, started_at, labels = seen.pop(key)
            log(f"request that ran past {after_s:g}s has ended after about {time.monotonic() - key[1]:.1f}s "
                f"(started {wall(started_at)}): {request or 'request line not read'}, thread {key[0]}"
                f"{_labels_text(labels)}")

    def run() -> None:
        while not stop.wait(every):
            try:
                look()
            except Exception as e:   # noqa: BLE001 - the watch is a witness and never stops the server
                log(f"watch_running: one look failed: {type(e).__name__}: {e}")

    threading.Thread(target=run, name="watch_running", daemon=True).start()
    return stop


class RequestCount:
    """Counts finished requests, all and slow, in windows of `every_s` seconds. A request is slow when it
    took more than `slow_s` seconds. Requests are grouped by the first part of the path, because the
    parts after it are often ids, and a group for each id would count nothing. A path that is empty or
    does not start with "/" is counted under "(no path)". At most `most` groups are named in a line, the
    largest first but every group with a slow request before those with none, and the others are one sum,
    so the numbers of a line always add up to its total. Safe to call from many threads."""

    NO_PATH = "(no path)"

    def __init__(self, every_s: float, slow_s: float, *, most: int = 12,
                 clock: Callable[[], float] = time.monotonic):
        self.every_s, self.slow_s, self.most, self._clock = every_s, slow_s, most, clock
        self._lock = threading.Lock()
        self._groups: dict[str, list[int]] = {}      # first part of the path -> [all, slow]
        self._since = clock()

    def group(self, path: Optional[str]) -> str:
        if not isinstance(path, str) or not path.startswith("/"):
            return self.NO_PATH
        return "/" + path.split("?", 1)[0].lstrip("/").split("/", 1)[0]

    def add(self, path: Optional[str], seconds: float) -> Optional[str]:
        """Count one finished request. Returns the line of the window when this request is the first one
        to finish after the window's end (it is counted in it), and None otherwise."""
        with self._lock:
            row = self._groups.setdefault(self.group(path), [0, 0])
            row[0] += 1
            row[1] += seconds > self.slow_s
            return self._line() if self._clock() - self._since >= self.every_s else None

    def close(self) -> Optional[str]:
        """The line of the window so far, for a server that stops. None when nothing was counted."""
        with self._lock:
            return self._line() if self._groups else None

    def _line(self) -> str:
        now = self._clock()
        took, rows = now - self._since, sorted(self._groups.items(), key=lambda r: (-(r[1][1] > 0), -r[1][0], r[0]))
        self._groups, self._since = {}, now
        every, slow = sum(r[0] for _, r in rows), sum(r[1] for _, r in rows)
        said = [f"{name} {n}/{s}" for name, (n, s) in rows[: self.most]]
        rest = [r for _, r in rows[self.most:]]
        if rest:
            said.append(f"{len(rest)} others {sum(r[0] for r in rest)}/{sum(r[1] for r in rest)}")
        return (f"counted {every} request(s) in {took:.0f} s, {slow} slower than {self.slow_s:g} s "
                f"({100 * slow / every:.1f}%), all/slow by path: {', '.join(said)}")


def serve_until_stopped(server, *, drain_s: float = DRAIN_S, signals=(signal.SIGTERM,),
                        log: Optional[Callable[[str], None]] = None) -> int:
    """Run `server` (a DrainingMixin server) until one of `signals` or Ctrl-C arrives, then stop
    accepting, wait up to `drain_s` seconds for the open requests and close it. Returns how many
    requests were still open at the end. Call it from the main thread, which owns the signals."""
    say = log or (lambda _m: None)
    stopping = threading.Event()

    def stop(_signum=None, _frame=None):
        if stopping.is_set():
            return
        stopping.set()
        # shutdown() waits for serve_forever's loop, which this thread is running, so it is
        # called from another thread
        threading.Thread(target=server.shutdown, daemon=True).start()

    previous = {s: signal.signal(s, stop) for s in signals}
    try:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            stop()
        open_now = server.open_requests
        if open_now:
            say(f"stopping: waiting up to {drain_s:g}s for {open_now} open request(s)")
        left = server.wait_idle(drain_s)
        if left:
            say(f"stopped with {left} request(s) still open after {drain_s:g}s")
        server.server_close()
        return left
    finally:
        for s, h in previous.items():
            signal.signal(s, h)


def _refused(e: BaseException) -> bool:
    if isinstance(e, ConnectionRefusedError):
        return True
    reason = getattr(e, "reason", None)   # urllib.error.URLError wraps the socket error
    if isinstance(reason, ConnectionRefusedError):
        return True
    return isinstance(reason, OSError) and reason.errno == errno.ECONNREFUSED


def retry_refused(call: Callable[[], T], *, tries: int = 4, wait_s: float = 2.0,
                  sleep: Callable[[float], None] = time.sleep) -> T:
    """`call()`, repeated while its connection is refused, up to `tries` times with `wait_s`
    between. Any other error, and the last refusal, is raised as it came."""
    for attempt in range(1, tries + 1):
        try:
            return call()
        except Exception as e:  # noqa: BLE001 - only a refusal is retried
            if attempt == tries or not _refused(e):
                raise
            sleep(wait_s)
    raise AssertionError("unreachable")


class BodyRefused(ValueError):
    """A request body a handler will not read. `status` is the HTTP status to answer with (400 or
    413), and `reason` says why in words that are safe to send back to the caller."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def content_length(value: Optional[str], cap: Optional[int] = DEFAULT_CAP) -> int:
    """The number of body bytes a Content-Length header value announces. A missing or empty value
    is 0. Anything but ASCII digits (a sign, a decimal point, a hexadecimal number, digits of
    another script) raises `BodyRefused(400)`, and a number above `cap` raises `BodyRefused(413)`
    before any byte is read. `cap=None` sets no limit."""
    text = (value or "").strip()
    if not text:
        return 0
    if not (text.isascii() and text.isdigit()):
        raise BodyRefused(400, "Content-Length must be a whole number of bytes")
    # a number of more than 15 digits is over any cap, and int() of a very long one raises
    if len(text) > 15 or (cap is not None and int(text) > cap):
        raise BodyRefused(413, f"the body is over {cap} bytes" if cap is not None else "the body is too large")
    return int(text)


def read_body(handler, cap: Optional[int] = DEFAULT_CAP) -> bytes:
    """The request body of a `BaseHTTPRequestHandler`, at most `cap` bytes (`cap=None` sets no
    limit). Raises `BodyRefused` for a Content-Length that is not a whole number (400), above
    `cap` (413), or announced and not delivered (400). A refusal leaves the body unread on the
    connection, so answer and close it (`handler.close_connection = True`)."""
    n = content_length(handler.headers.get("Content-Length"), cap)
    raw = handler.rfile.read(n) if n else b""
    if len(raw) < n:
        raise BodyRefused(400, "the body ended before its Content-Length")
    return raw


def json_object(raw: bytes) -> dict:
    """`raw` as one JSON object. An empty body is `{}`. A body that is not JSON, or is JSON of
    another shape (a list, a number, null), raises `BodyRefused(400)`."""
    if not raw.strip():
        return {}
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        # a JSONDecodeError, the UnicodeDecodeError of bytes that are not text, and the RecursionError that a body
        # of nested brackets raises (150 KB of "[" is enough, far under the default cap)
        raise BodyRefused(400, "the body is not JSON") from None
    if not isinstance(body, dict):
        raise BodyRefused(400, "the body must be one JSON object")
    return body
