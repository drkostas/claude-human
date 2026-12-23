"""Process facts: alive, the peer of a connection, parents, and memory footprint."""
import os
import subprocess
import sys

import pytest

from claude_human import process


def test_alive_dead_and_unknown():
    assert process.process_alive(os.getpid()) is True
    assert process.process_alive(None) is None
    assert process.process_alive("not a pid") is None
    assert process.process_alive(2 ** 22 + 12345) is False
    assert process.process_alive(1) is True, "another user's process"
    for nothing in ("", 0, -1, -os.getpgrp(), 2 ** 80):         # 0 and below are groups of processes
        assert process.process_alive(nothing) is None, nothing


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS")
def test_one_that_ended_and_was_not_collected_is_not_alive(monkeypatch):
    """A signal of 0 answers for it as long as its parent lives, so whatever it held stayed held by nobody."""
    import subprocess

    from claude_human import brave
    ended = subprocess.Popen([sys.executable, "-c", ""])
    try:
        os.waitid(os.P_PID, ended.pid, os.WEXITED | os.WNOWAIT)         # waits for the end and leaves it there
        os.kill(ended.pid, 0)
        assert process.process_alive(ended.pid) is False
        assert brave.Processes.alive(None, ended.pid) is False and brave.Processes.alive(None, os.getpid()) is True
        monkeypatch.setattr(process, "_proc", lambda: None)             # nothing to ask, so it counts as running
        assert process.process_alive(ended.pid) is True
    finally:
        ended.wait()
    assert process.process_alive(ended.pid) is False


def test_no_module_asks_by_the_signal_alone():
    """One place asks whether a process runs. A second copy of the question would forget the ended one again."""
    import re
    from pathlib import Path
    src = Path(process.__file__).parent
    asks = {str(f.relative_to(src)): n for f in sorted(src.rglob("*.py"))
            if (n := len(re.findall(r"os\.kill\([^\n]*,\s*0\)", f.read_text(encoding="utf-8"))))}
    assert asks == {"process.py": 1}, asks


def test_peer_is_the_one_other_process_on_the_connection():
    class R:
        stdout = f"p{os.getpid()}\np4242\n"
    assert process.peer_pid("127.0.0.1", 8787, run=lambda *a, **k: R()) == 4242
    class Two:
        stdout = "p11\np12\n"
    assert process.peer_pid("127.0.0.1", 8787, run=lambda *a, **k: Two()) is None


CLIENT = "import socket, sys; s = socket.create_connection((sys.argv[1], int(sys.argv[2]))); s.sendall(b'x'); sys.stdin.read()"


@pytest.mark.skipif(sys.platform != "darwin", reason="the kernel's list is macOS")
@pytest.mark.parametrize("bound,to", [("127.0.0.1", "127.0.0.1"), ("::1", "::1"), ("::", "127.0.0.1")])
def test_the_caller_is_read_from_the_kernel_with_nothing_started(bound, to, monkeypatch):
    """A server asks who its client is. On an overloaded Mac lsof took up to 20 seconds for it, and after 5 the answer
    was that it cannot be told."""
    import socket
    family = socket.AF_INET6 if ":" in bound else socket.AF_INET
    with socket.create_server((bound, 0), family=family, dualstack_ipv6=bound == "::") as server:
        port = server.getsockname()[1]
        clients = [subprocess.Popen([sys.executable, "-c", CLIENT, to, str(port)], stdin=subprocess.PIPE) for _ in "ab"]
        try:
            ends = [server.accept() for _ in clients]
            for conn, _ in ends:
                assert conn.recv(1) == b"x"
            monkeypatch.setattr(subprocess, "run", None)     # a reader that starts anything fails here
            assert {process.peer_pid(*peer[:2]) for _, peer in ends} == {c.pid for c in clients}
            assert process._peer_from_kernel(to, port) == (False, None), "nobody's far end but a listener's port"
            gone, (conn, peer) = clients[0], ends[0]
            if process.peer_pid(*peer[:2]) != gone.pid:
                gone, (conn, peer) = clients[0], ends[1]
            gone.communicate()                               # the client ends, and the server's own end stays
            assert process._peer_from_kernel(*peer[:2]) == (True, None)
        finally:
            for c in clients:
                c.kill()
                c.wait()
            for conn, _ in ends:
                conn.close()


def test_the_kernels_list_is_believed_only_when_it_shows_the_caller_itself():
    a, b, me = (b"\x7f\0\0\1", 50000), (b"\x7f\0\0\1", 8787), os.getpid()
    ours, theirs = process._Socket(b, a, me, 4), process._Socket(a, b, 4242, 4)
    def ask(*rows):
        return process._peer_from_kernel("127.0.0.1", 50000, lambda: list(rows))
    assert ask(ours, theirs) == (True, 4242)
    assert ask(theirs, ours._replace(pid=7)) == (False, None), "the places moved, so lsof is asked"
    assert ask(ours, theirs._replace(state=8)) == (True, None), "it is closing, as lsof's ESTABLISHED leaves it out"
    assert ask(ours, theirs._replace(far=(b[0], 9999))) == (True, None), "the same port, on another connection"
    assert ask(ours) == (True, None), "the other end is another machine"
    assert process._peer_from_kernel("127.0.0.1", 50000, lambda: None) == (False, None)
    assert process._peer_from_kernel("no address", 50000, lambda: [ours]) == (False, None)


def test_lsof_is_asked_when_the_kernel_cannot_be_believed(monkeypatch):
    asked = []
    monkeypatch.setattr(process, "_peer_from_kernel", lambda host, port: (False, None))
    monkeypatch.setattr(subprocess, "run", lambda argv, **k: asked.append(argv) or type("R", (), {"stdout": "p4242\n"}))
    assert process.peer_pid("127.0.0.1", 8787) == 4242 and asked[0][0].endswith("lsof")


@pytest.mark.parametrize("raw", [b"", b"\x18\0\0\0", b"\x18\0\0\0" + bytes(60), b"\xff" * 200])
def test_a_list_cut_short_gives_no_socket(raw):
    assert process._parse_sockets(raw) == []


def test_ancestors_walk_up_and_stop_at_a_loop():
    procs = {5: {"ppid": 4}, 4: {"ppid": 1}, 1: {"ppid": 0}, 7: {"ppid": 8}, 8: {"ppid": 7}}
    assert process.ancestors(5, procs) == [5, 4, 1]
    assert process.ancestors(7, procs) == [7, 8]


@pytest.mark.skipif(sys.platform != "darwin", reason="libproc is macOS")
def test_parents_is_the_whole_table_with_no_process_started(monkeypatch):
    child = subprocess.Popen(["/bin/sleep", "30"])
    try:
        from_ps = {int(a): int(b) for a, b in (ln.split() for ln in subprocess.run(
            ["/bin/ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout.splitlines())}
        monkeypatch.setattr(subprocess, "Popen", None)           # a reader that starts anything fails here
        table = process.parents()
    finally:
        monkeypatch.undo()
        child.kill()
        child.wait()
    assert table[child.pid]["ppid"] == os.getpid() and table[os.getpid()]["ppid"] == os.getppid()
    assert table[1]["ppid"] == 0                                  # another user's process is in it
    both = set(table) & set(from_ps)
    assert len(both) > 0.8 * len(from_ps) and sum(table[p]["ppid"] != from_ps[p] for p in both) <= 3
    assert process.ancestors(child.pid, table)[:2] == [child.pid, os.getpid()]


def test_parents_raises_when_there_is_no_list(monkeypatch):
    class NoList:
        def proc_listallpids(self, buf, size):
            return 0
    monkeypatch.setattr(process.ctypes, "CDLL", lambda *a, **k: NoList())
    with pytest.raises(OSError):
        process.parents()


@pytest.mark.skipif(sys.platform != "darwin", reason="proc_pid_rusage is macOS")
def test_footprint_of_this_process():
    gb = process.footprint_gb(os.getpid())
    assert gb is not None and 0 < gb < 64
    assert process.total_gb([os.getpid(), 2 ** 22 + 12345]) == pytest.approx(gb, rel=0.5)


@pytest.mark.skipif(sys.platform != "darwin", reason="proc_pidinfo is macOS")
def test_started_at_tells_a_process_from_a_later_one():
    import time
    me = process.started_at(os.getpid())
    assert me is not None and me <= time.time()
    assert process.started_at(os.getpid()) == me            # the same process reads the same each time
    before = time.time()
    child = subprocess.Popen(["/bin/sleep", "30"])
    try:
        seen = process.started_at(child.pid)
        assert seen is not None and before - 1 <= seen <= time.time() + 1
        assert seen > me
    finally:
        child.kill()
        child.wait()
    assert process.started_at(child.pid) is None            # gone, and not yet given to another process


def test_started_at_cannot_tell_without_a_pid():
    assert process.started_at(None) is None
    assert process.started_at("not a pid") is None
    assert process.started_at(0) is None
    assert process.started_at(-4) is None
    assert process.started_at(2 ** 22 + 12345) is None


LSOF = """p4120
cControlCe
Lalice
n*:7000
n*:5000
p500
cpython3
Lalice
n127.0.0.1:8080
n[::1]:8080
"""


def test_listening_reads_each_socket_with_its_process():
    class R:
        returncode, stdout = 0, LSOF
    got = process.listening(run=lambda *a, **k: R())
    assert [(g["command"], g["address"], g["port"]) for g in got] == [
        ("ControlCe", "*", 7000), ("ControlCe", "*", 5000), ("python3", "127.0.0.1", 8080), ("python3", "::1", 8080)]
    assert got[0]["pid"] == 4120 and got[0]["user"] == "alice"


def test_listening_none_when_it_cannot_tell_and_empty_when_nothing():
    class Nothing:
        returncode, stdout = 1, ""
    assert process.listening(run=lambda *a, **k: Nothing()) == []
    assert process.listening(sudo=True, run=lambda *a, **k: Nothing()) is None   # sudo -n refused
    def boom(*a, **k):
        raise OSError("no lsof")
    assert process.listening(run=boom) is None
    seen = []
    class R:
        returncode, stdout = 0, ""
    process.listening(sudo=True, run=lambda argv, **k: seen.append(argv) or R())
    assert seen[0][:2] == ["/usr/bin/sudo", "-n"]


def test_environment_of_reads_named_variables_from_ps():
    class R:
        stdout = "/bin/bash /tmp/job.sh --flag=yes TERM=xterm TMUX_PANE=%7 TMUX=/tmp/tmux-1/default,1,7 HOME=/Users/u\n"
    got = process.environment_of(4242, ["TMUX_PANE", "TMUX", "MISSING"], run=lambda *a, **k: R())
    assert got == {"TMUX_PANE": "%7", "TMUX": "/tmp/tmux-1/default,1,7"}


def test_environment_of_ignores_arguments_and_takes_the_last_value():
    class R:
        stdout = "python3 -m thing --x=TMUX_PANE=%1 TMUX_PANE=%2 TMUX_PANE=%3\n"
    assert process.environment_of(1, ["TMUX_PANE"], run=lambda *a, **k: R()) == {"TMUX_PANE": "%3"}


def test_environment_of_is_empty_when_ps_cannot_read_it():
    def boom(*a, **k):
        raise OSError("no ps")
    assert process.environment_of(1, ["TMUX_PANE"], run=boom) == {}
    assert process.environment_of(1, [], run=lambda *a, **k: None) == {}


def _procargs(count, *parts):
    return count.to_bytes(4, sys.byteorder) + b"/usr/bin/thing\0\0\0\0" + b"\0".join(parts) + b"\0"


def test_arguments_are_read_from_the_kernels_answer_and_the_environment_is_not():
    raw = _procargs(3, b"thing", b"--name=caf\xc3\xa9", b"two words", b"TOKEN=abc")
    assert process.parse_arguments(raw) == ["thing", "--name=caf\u00e9", "two words"]
    # an empty argument between two others keeps its place
    assert process.parse_arguments(_procargs(3, b"thing", b"", b"x", b"A=1")) == ["thing", "", "x"]
    assert process.parse_arguments(b"") is None
    assert process.parse_arguments((3).to_bytes(4, sys.byteorder) + b"no end") is None


def test_arguments_of_a_process_that_cannot_be_read_are_none():
    assert process.arguments(1, sysctl=lambda name, size: None) is None
    asked = []

    def answer(name, size):
        asked.append((name, size))
        return (4096).to_bytes(4, sys.byteorder) if len(name) == 2 else None
    assert process.arguments(77, sysctl=answer) is None
    assert asked == [([1, 8], 4), ([1, 49, 77], 4096)]


@pytest.mark.skipif(sys.platform != "darwin", reason="the arguments are read from the macOS kernel")
def test_arguments_of_a_real_process_and_of_one_that_ended():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", "--mark=a b"])
    try:
        assert process.arguments(p.pid)[-2:] == ["import time; time.sleep(60)", "--mark=a b"]
    finally:
        p.kill()
        p.wait()
    assert process.arguments(p.pid) is None
