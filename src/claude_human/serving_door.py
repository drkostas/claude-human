"""serving_door.py — restart a local server without a moment in which nobody answers.

When a service manager restarts a server, the old process stops first and the new one starts after it. Until the new one has
loaded its modules and listens, every caller is refused. On an idle machine that is a second or two. On a busy one it is half a
minute, and a person who opens a page in that time gets an error.

Here a small program keeps the door. It opens the listening sockets once and never answers a request itself. It starts the server
as a worker that takes the sockets over, and on SIGHUP it starts a second worker beside the first. Only when the second one says
that it is ready does the first one get SIGTERM, finish what it is answering and end. If the new one ends or says nothing, the old
one simply goes on, so a broken new version does not take the server away.

    python3 -m claude_human.serving_door --listen 127.0.0.1:8000 --name myserver -- python3 -m myserver

The worker takes the socket for its address, serves, and says so. Started by hand without the keeper it opens the address itself:

    server = serving_door.server(MyServer, ("127.0.0.1", 8000), Handler)     # MyServer: DrainingMixin, ThreadingHTTPServer
    serving_door.ready()
    serving.serve_until_stopped(server)

    launchctl kill SIGHUP gui/$UID/<label>      # or systemctl reload: the restart nobody notices

What it writes: `[<name>] ready` for the first worker, `[<name>] reloaded` once a new worker answers and the old one was told to
stop, and `[<name>] NOT reloaded: <why>` when the old one stays. Two SIGHUPs while a new worker starts give one more worker after
it, because the second may stand for newer code. A worker that ends by itself is started again, later each time it does not last.
SIGTERM ends the workers and then the keeper. When the keeper itself is killed, its workers notice and stop, so they do not hold
the address against the next one. The keeper's own code changes only with a real restart.
"""
from __future__ import annotations

import argparse
import contextlib
import os
import select
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Callable, Mapping, Optional, Sequence

#: how a worker learns which open file is which: "127.0.0.1:8000=4 ready=5 keeper=6"
ENV = "CLAUDE_HUMAN_SERVING_DOOR"
#: a new worker that has not said that it is ready after this many seconds is given up
READY_S = 180.0
#: how long a worker may take to end after SIGTERM before it is killed. Longer than its own drain
STOP_S = 20.0
#: how long a worker may take once another one answers in its place. Nobody waits for it any more, so work it began in the
#: background may finish
LEAVE_S = 600.0
#: a worker that lasted this long had started well, so its next start does not wait
LASTED_S = 30.0
RETRY_S = (0.0, 1.0, 2.0, 5.0, 10.0, 30.0)


# ------------------------------------------------------------------ the worker's side

def _given(env: Optional[Mapping[str, str]] = None) -> dict[str, int]:
    words = (os.environ if env is None else env).get(ENV, "").split()
    return {k: int(fd) for k, _, fd in (w.rpartition("=") for w in words) if k and fd.isdigit()}


def server(cls, address: tuple[str, int], handler, *, env: Optional[Mapping[str, str]] = None):
    """`cls(address, handler)`, on the keeper's socket when there is one for this address, else on a socket of its own."""
    fd = _given(env).get(f"{address[0]}:{address[1]}")
    if fd is None:
        return cls(address, handler)

    class OnTheDoor(cls):  # type: ignore[misc, valid-type]
        def get_request(self):
            # two workers may wait on one socket, and the one that comes second must not wait inside accept(). So the socket
            # does not block, and on macOS a connection takes that over from it, where the handler expects one that does
            request, client = super().get_request()
            request.setblocking(True)
            return request, client

    os.set_inheritable(fd, False)                    # a program the worker starts must not hold the address
    made = OnTheDoor(address, handler, bind_and_activate=False)
    made.socket.close()
    made.socket = socket.socket(fileno=fd)
    made.socket.setblocking(False)
    made.server_address = made.socket.getsockname()
    made.server_name, made.server_port = made.server_address[:2]
    return made


def ready(*, env: Optional[Mapping[str, str]] = None) -> bool:
    """Tell the keeper that this worker answers now, and stop this process when the keeper is gone. False without a keeper.
    Call it when every `server` is made: what the keeper gave is this process's alone, so it leaves the environment here."""
    given = _given(env)
    if env is None:
        os.environ.pop(ENV, None)
    for fd in given.values():
        with contextlib.suppress(OSError):
            os.set_inheritable(fd, False)
    if "ready" not in given:
        return False

    def watch() -> None:
        with contextlib.suppress(OSError):
            os.read(given["keeper"], 1)              # nobody ever writes there: it ends when the keeper has ended
        os.kill(os.getpid(), signal.SIGTERM)

    if "keeper" in given:
        threading.Thread(target=watch, name="serving-door", daemon=True).start()
    with contextlib.suppress(OSError):
        os.write(given["ready"], b"1")
        os.close(given["ready"])
    return True


# ------------------------------------------------------------------ the keeper's side

class _Worker:
    def __init__(self, command: Sequence[str], doors: Mapping[str, socket.socket], env: Mapping[str, str]):
        self.said, says = os.pipe()
        life, self.life = os.pipe()                  # the keeper holds the writing end, so it closes when the keeper ends
        fds = {**{k: s.fileno() for k, s in doors.items()}, "ready": says, "keeper": life}
        try:
            self.process = subprocess.Popen(list(command), pass_fds=tuple(fds.values()),
                                            env={**env, ENV: " ".join(f"{k}={fd}" for k, fd in fds.items())})
        except OSError:
            os.close(self.said)
            os.close(self.life)
            raise
        finally:
            os.close(says)
            os.close(life)
        self.started, self.kill_at, self.within, self.mute = time.monotonic(), None, 0.0, False

    def is_ready(self) -> bool:
        if self.mute or not select.select([self.said], [], [], 0)[0]:
            return False
        said = os.read(self.said, 1)
        self.mute = not said                         # it closed its end without a word, so it will never say it
        return said == b"1"

    def stop(self, within: float) -> None:
        """Ask it to end, once. Asked again with less time, it only gets less."""
        end = time.monotonic() + within
        if self.kill_at is None:
            with contextlib.suppress(OSError):
                self.process.send_signal(signal.SIGTERM)
        self.within, self.kill_at = (within, end) if self.kill_at is None or end < self.kill_at else (self.within, self.kill_at)

    def forget(self) -> None:
        for fd in (self.said, self.life):
            with contextlib.suppress(OSError):
                os.close(fd)


class Keeper:
    """Holds the sockets and keeps one worker answering on them (this module's own words)."""

    def __init__(self, command: Sequence[str], addresses: Sequence[tuple[str, int]], *, name: str = "server",
                 ready_s: float = READY_S, stop_s: float = STOP_S, leave_s: float = LEAVE_S, retry_s: Sequence[float] = RETRY_S,
                 env: Optional[Mapping[str, str]] = None, log: Optional[Callable[[str], None]] = None):
        self.command, self.name, self.ready_s, self.stop_s, self.retry_s = list(command), name, ready_s, stop_s, tuple(retry_s)
        self.leave_s = leave_s
        self.env = dict(os.environ if env is None else env)
        self._say = log or (lambda m: print(m, flush=True))
        self.doors = {}
        for host, port in addresses:
            s = socket.create_server((host, port), backlog=128)
            s.setblocking(False)
            self.doors[f"{host}:{s.getsockname()[1]}"] = s
        self.current: Optional[_Worker] = None       # it answers
        self.coming: Optional[_Worker] = None        # it starts, and answers nothing the keeper counts on
        self.leaving: list[_Worker] = []             # told to stop
        self.failed, self.start_at = 0, 0.0
        self.wanted = self.stopping = False
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_w, False)
        os.set_blocking(self._wake_r, False)

    def log(self, text: str) -> None:
        self._say(f"[{self.name}] {text}")

    def _signal(self, number, _frame=None) -> None:
        if number == signal.SIGHUP:
            self.wanted = True
        elif number != signal.SIGCHLD:
            self.stopping = True
        with contextlib.suppress(OSError):
            os.write(self._wake_w, b"x")

    def run(self) -> int:
        """Until SIGTERM or SIGINT. Call it from the main thread, which owns the signals."""
        taken = {s: signal.signal(s, self._signal) for s in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT, signal.SIGCHLD)}
        try:
            while not self.stopping:
                self.look()
                self._wait()
            self.leaving += filter(None, (self.current, self.coming))
            for w in self.leaving:
                w.stop(self.stop_s)
            self.current = self.coming = None
            while self.leaving:
                self._leavers()
                if self.leaving:
                    self._wait()
            return 0
        finally:
            for s, h in taken.items():
                signal.signal(s, h)
            for s in self.doors.values():
                s.close()

    def _wait(self) -> None:
        """Sleep until a signal, a worker's word or the next time that matters."""
        times = [w.kill_at for w in self.leaving]
        if self.coming:
            times.append(self.coming.started + self.ready_s)
        elif not self.current and not self.stopping:
            times.append(self.start_at)
        left = max(0.0, min(times) - time.monotonic()) if times else None
        select.select([self._wake_r, *([self.coming.said] if self.coming else [])], [], [], left)
        with contextlib.suppress(BlockingIOError):
            os.read(self._wake_r, 4096)

    def _leavers(self) -> None:
        for w in list(self.leaving):
            if w.process.poll() is None and time.monotonic() >= w.kill_at:
                self.log(f"a worker was still there {w.within:g} s after it was told to stop, so it was killed")
                w.process.kill()
                w.process.wait()
            if w.process.poll() is not None:
                w.forget()
                self.leaving.remove(w)

    @staticmethod
    def _ended(w: _Worker) -> bool:
        """Whether the worker is over. One that hung up may be ending just now, so that one gets a second to do it."""
        if not w.mute:
            return w.process.poll() is not None
        with contextlib.suppress(subprocess.TimeoutExpired):
            w.process.wait(1)
        return w.process.poll() is not None

    def _gave_up(self, why: str) -> None:
        w, self.coming = self.coming, None
        self.failed += 1
        self.start_at = time.monotonic() + self.retry_s[min(self.failed, len(self.retry_s) - 1)]
        self.log(f"NOT reloaded: {why}, and the worker before it goes on" if self.current else f"NOT ready: {why}, and it is tried again")
        if w:
            w.stop(self.stop_s)
            self.leaving.append(w)

    def look(self) -> None:
        """One look at the workers, and what follows from it."""
        self._leavers()
        now = time.monotonic()
        if self.coming:
            if self.coming.is_ready():
                before, self.current, self.coming, self.failed = self.current, self.coming, None, 0
                if before:
                    before.stop(self.leave_s)
                    self.leaving.append(before)
                self.log("reloaded" if before else "ready")
            elif self._ended(self.coming):
                self._gave_up(f"the new worker ended with {self.coming.process.returncode} before it was ready")
            elif self.coming.mute:
                self._gave_up("the new worker hung up without saying that it is ready")
            elif now - self.coming.started >= self.ready_s:
                self._gave_up(f"the new worker was not ready after {self.ready_s:g} s")
        if self.current and self.current.process.poll() is not None:
            w, self.current = self.current, None
            self.failed = 0 if now - w.started >= LASTED_S else self.failed + 1
            self.start_at = now + self.retry_s[min(self.failed, len(self.retry_s) - 1)]
            self.log(f"the worker ended by itself with {w.process.returncode}, and a new one starts")
            w.forget()
        if self.coming or not (self.wanted or (not self.current and now >= self.start_at)):
            return
        self.wanted = False
        try:
            self.coming = _Worker(self.command, self.doors, self.env)
        except OSError as e:
            self._gave_up(f"the new worker could not start ({e})")


def _address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise argparse.ArgumentTypeError(f"{text!r} is not host:port")
    return host, int(port)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m claude_human.serving_door", description="Restart a local server without a gap.")
    ap.add_argument("--listen", action="append", type=_address, required=True, metavar="HOST:PORT", help="an address to keep open (repeat it)")
    ap.add_argument("--name", default="server", help="the word in brackets its log lines begin with")
    ap.add_argument("--ready-within", type=float, default=READY_S, metavar="S", help="give a new worker up after so many seconds")
    ap.add_argument("--stop-within", type=float, default=STOP_S, metavar="S", help="kill a worker that takes longer to stop")
    ap.add_argument("--leave-within", type=float, default=LEAVE_S, metavar="S", help="the same for one that was replaced")
    ap.add_argument("command", nargs="+", help="the server, after --")
    a = ap.parse_args(argv)
    return Keeper(a.command, a.listen, name=a.name, ready_s=a.ready_within, stop_s=a.stop_within, leave_s=a.leave_within).run()


if __name__ == "__main__":
    sys.exit(main())
