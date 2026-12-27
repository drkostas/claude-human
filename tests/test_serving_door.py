"""serving_door: a restart in which every request is answered."""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
import urllib.request
from pathlib import Path

import pytest

from claude_human import serving_door

SRC = str(Path(serving_door.__file__).resolve().parents[1])
WORKER = textwrap.dedent("""
    import os, sys, time
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from pathlib import Path
    from claude_human import serving, serving_door
    said = Path(sys.argv[1]).read_text().split()          # <version> <what it does>
    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/child":                      # what a program sees that this worker starts
                import subprocess
                kid = ("import os; fds = [fd for fd in map(int, os.environ['FDS'].split()) if os.path.exists(f'/dev/fd/{fd}')]; "
                       "print(serving_door.ENV in os.environ, fds)")
                said[0] = subprocess.run([sys.executable, "-c", "from claude_human import serving_door; " + kid], close_fds=False,
                                         env={**os.environ, "FDS": FDS}, capture_output=True, text=True).stdout.strip().replace(" ", "_")
            if self.path == "/slow":
                time.sleep(1.0)
            body = f"{said[0]} {os.getpid()}".encode()
            self.send_response(200); self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
        def log_message(self, *a): pass
    class S(serving.DrainingMixin, ThreadingHTTPServer):
        daemon_threads = True
    FDS = " ".join(str(fd) for fd in serving_door._given().values())
    if said[1] == "breaks":
        sys.exit(3)
    if said[1] == "works-on":                              # work in the background that a stop does not end
        import threading
        def work():
            while not Path(sys.argv[1] + ".may-end").exists():
                time.sleep(0.05)
            Path(sys.argv[1] + ".done").write_text("x")
        threading.Thread(target=work).start()
    if said[1] == "slow-start":
        time.sleep(0.8)
    srv = serving_door.server(S, ("127.0.0.1", int(sys.argv[2])), H)
    if said[1] == "hangs-up":
        os.close(serving_door._given()["ready"])
    elif said[1] != "says-nothing":
        serving_door.ready()
    serving.serve_until_stopped(srv, drain_s=5)
""")


def _until(what, seconds=60.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := what():
            return got
        time.sleep(0.02)
    raise AssertionError("it did not happen in time")


class Door:
    def __init__(self, tmp: Path, *more: str, first: str = "well"):
        self.version, self.logfile = tmp / "version", tmp / "log"
        (tmp / "worker.py").write_text(WORKER)
        self.does("one", first)
        import socket
        with socket.create_server(("127.0.0.1", 0)) as s:
            self.port = s.getsockname()[1]
        self.process = subprocess.Popen(
            [sys.executable, "-m", "claude_human.serving_door", "--listen", f"127.0.0.1:{self.port}", "--name", "t", *more, "--",
             sys.executable, str(tmp / "worker.py"), str(self.version), str(self.port)],
            stdout=self.logfile.open("w"), stderr=subprocess.STDOUT, env={**os.environ, "PYTHONPATH": SRC})

    def does(self, version: str, how: str) -> None:
        self.version.write_text(f"{version} {how}")

    def log(self) -> str:
        return self.logfile.read_text()

    def get(self, path: str = "/", timeout: float = 20) -> tuple[str, int]:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}", timeout=timeout) as r:
            version, pid = r.read().decode().split()
        return version, int(pid)

    def reload(self) -> None:
        self.process.send_signal(signal.SIGHUP)


@pytest.fixture
def door(tmp_path):
    made = []

    def make(*more: str, first: str = "well") -> Door:
        made.append(Door(tmp_path, *more, first=first))
        _until(lambda: "[t] ready" in made[-1].log())
        return made[-1]
    yield make
    for d in made:
        if d.process.poll() is None:
            d.process.terminate()
            d.process.wait(20)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_every_request_is_answered_while_the_server_is_replaced(door):
    d, answers, over = door(), [], threading.Event()

    def ask():
        while not over.is_set():
            try:
                answers.append(d.get()[0])
            except Exception as e:  # noqa: BLE001 - any failure is the finding
                answers.append(repr(e))
    asking = [threading.Thread(target=ask) for _ in range(4)]
    for t in asking:
        t.start()
    first = d.get()[1]
    slow: list = []
    waits = threading.Thread(target=lambda: slow.append(d.get("/slow")[0]))
    for n, how in (("two", "slow-start"), ("three", "well")):
        before = d.log().count("reloaded")
        d.does(n, how)
        d.reload()
        if n == "three":
            waits.start()                                  # it is being answered when its worker is told to stop
        _until(lambda: d.log().count("[t] reloaded") > before)
    _until(lambda: d.get()[0] == "three")
    over.set()
    for t in [*asking, waits]:
        t.join(20)
    assert set(answers) <= {"one", "two", "three"} and "two" in answers and len(answers) > 20
    assert slow and slow[0] in ("two", "three")
    _until(lambda: not _alive(first))


@pytest.mark.parametrize("how, why", [("breaks", "ended with 3"), ("hangs-up", "hung up without"),
                                      ("says-nothing", "was not ready after 12 s")])
def test_a_new_version_that_does_not_start_leaves_the_old_one_in_place(door, how, why):
    d = door("--ready-within", "12") if how == "says-nothing" else door()
    pid = d.get()[1]
    d.does("two", how)
    d.reload()
    _until(lambda: "NOT reloaded" in d.log())
    assert why in d.log()
    if how == "breaks":
        assert d.get() == ("one", pid)
    d.does("three", "well")
    d.reload()
    _until(lambda: "[t] reloaded" in d.log())
    _until(lambda: d.get()[0] == "three")


@pytest.mark.parametrize("leave, done", [("60", True), ("1", False)])
def test_a_replaced_worker_may_finish_its_work_in_the_time_it_has(tmp_path, door, leave, done):
    d = door("--leave-within", leave, first="works-on")
    pid = d.get()[1]
    d.does("two", "well")
    d.reload()
    _until(lambda: "[t] reloaded" in d.log())
    if done:
        (tmp_path / "version.may-end").touch()
    _until(lambda: not _alive(pid))
    assert (tmp_path / "version.done").exists() is done
    assert ("so it was killed" in d.log()) is not done


def test_a_program_the_worker_starts_gets_neither_the_word_nor_the_sockets(door):
    said = urllib.request.urlopen(f"http://127.0.0.1:{door().port}/child", timeout=30).read().decode()
    assert said.split()[0] == "False_[]"


def test_a_second_signal_while_a_worker_starts_brings_the_newest_code(door):
    d = door()
    d.does("two", "slow-start")
    d.reload()
    time.sleep(0.3)
    d.does("three", "well")
    d.reload()
    _until(lambda: d.log().count("[t] reloaded") == 2)
    _until(lambda: d.get()[0] == "three")


def test_a_worker_that_ends_by_itself_is_replaced_and_callers_wait(door):
    d = door()
    pid = d.get()[1]
    os.kill(pid, signal.SIGKILL)
    version, other = d.get()                               # the door is open, so this waits and is not refused
    assert version == "one" and other != pid and "ended by itself with -9" in d.log()


def test_the_end_of_the_keeper_is_the_end_of_its_workers(door, tmp_path):
    d = door()
    pid = d.get()[1]
    d.process.terminate()
    assert d.process.wait(20) == 0 and not _alive(pid)
    d = door()
    pid = d.get()[1]
    d.process.kill()
    d.process.wait()
    _until(lambda: not _alive(pid))


def test_without_a_keeper_a_server_opens_its_own_address():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    srv = serving_door.server(HTTPServer, ("127.0.0.1", 0), BaseHTTPRequestHandler, env={})
    assert srv.server_address[1] > 0 and serving_door.ready(env={}) is False
    srv.server_close()


def test_an_address_needs_a_port(capsys):
    with pytest.raises(SystemExit):
        serving_door.main(["--listen", "8000", "--", "true"])
    assert "is not host:port" in capsys.readouterr().err
