"""Facts about processes on a Mac, each read one way, and "cannot tell" kept apart from "no".

- `process_alive(pid)`: True, False, or None when it cannot be told. A process owned by another user
  answers True (the signal is refused, so the process exists). One that has ended and that its parent has
  not collected answers False: it runs no more, though a signal still finds it.
- `peer_pid(host, port)`: the process at the other end of a local TCP connection whose far end is
  host:port, such as the client of a request a server is answering. The kernel is asked, in about two
  milliseconds. One `lsof`, which can take many seconds on an overloaded Mac, is the second way.
- `listening(sudo=False)`: every TCP port a process listens on, with the process and the address it
  listens on (`*` is every interface). None when lsof cannot run. Without `sudo` only the user's own
  processes are listed, because lsof cannot see another user's sockets, so an empty list is not
  proof that nothing listens.
- `ancestors(pid, procs)`: `pid` and every parent above it, from a process table.
- `parents()`: every process and its parent, from libproc in about two milliseconds. It starts no `ps`,
  which can take longer than a caller waits on an overloaded Mac, and it raises when the kernel gives no list,
  so "could not look" is never an empty table.
- `footprint_gb(pid)`: a process's memory footprint, the figure Activity Monitor and `top` show as
  memory (phys_footprint, which counts compressed pages), from proc_pid_rusage in about a
  microsecond instead of a `top` run of about 0.65 s. Only the user's own processes; another user's
  answers None.
- `arguments(pid)`: what a process was started with, from the kernel. It starts no `ps`, for the same reason as
  `parents()`. Only the user's own processes; None when it cannot be told.
- `started_at(pid)`: when a process started, to the microsecond, from proc_pidinfo. Keep it beside a
  pid to tell the process from a later one that was given the same pid. Only the user's own processes.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import ipaddress
import os
import plistlib
import re
import struct
import subprocess
import sys
from typing import NamedTuple


def process_alive(pid: int | None) -> bool | None:
    """True when `pid` is a live process, False when there is none, None when it cannot be told."""
    if pid is None:
        return None
    try:
        if int(pid) <= 0:            # 0 and below name groups of processes, and the caller is in one of them
            return None
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:          # another user's process: it exists
        pass
    except (OSError, ValueError, TypeError, OverflowError):
        return None
    return not _ended(int(pid))


def _ended(pid: int) -> bool:
    """Whether `pid` has ended and waits for its parent to collect it. A parent that never does keeps it so for days,
    and a signal of 0 answers for it all that time. False when that cannot be read, off a Mac for one."""
    try:
        info = (ctypes.c_uint32 * 16)()                         # struct proc_bsdshortinfo: pid, parent, group, status, ...
        n = _proc().proc_pidinfo(pid, 13, ctypes.c_uint64(1), info, 64)     # PROC_PIDT_SHORTBSDINFO, ended ones included
    except Exception:  # noqa: BLE001 - not a Mac, or no libproc
        return False
    return n == 64 and info[0] == pid and info[3] == 5          # SZOMB


class _Socket(NamedTuple):
    """One TCP socket of this machine. An end is (address, port), the address as `_address` gives it."""
    local: tuple[bytes, int]
    far: tuple[bytes, int]
    pid: int            # the last process that used it
    state: int          # sys/netinet/tcp_fsm.h: 4 is ESTABLISHED


_ESTABLISHED = 4
#: The parts of net.inet.tcp.pcblist_n that are read here. Each has its length and its kind first, and a socket's
#: parts follow one another, beginning with its addresses. No public header gives their places, so `_peer_from_kernel`
#: believes them only when they show the caller's own end of the connection as the caller's.
_ADDRESSES, _OWNER, _TCP = 0x10, 0x01, 0x20


def _address(text: str) -> bytes:
    """An address as 4 or 16 bytes. An IPv4 one that a two-family socket writes as ::ffff:a.b.c.d is its 4 bytes."""
    a = ipaddress.ip_address(text.partition("%")[0])
    return (getattr(a, "ipv4_mapped", None) or a).packed


def _parse_sockets(raw: bytes) -> list[_Socket]:
    """The sockets in what the kernel answers for net.inet.tcp.pcblist_n."""
    out: list[_Socket] = []
    ends = pid = None
    at = int.from_bytes(raw[:4], sys.byteorder)
    while 24 <= at and at + 8 <= len(raw):
        length, kind = struct.unpack_from("=II", raw, at)
        if length <= 24 or at + length > len(raw):          # the last part is as short as the first
            break
        if kind == _ADDRESSES and length >= 80:
            far, local = struct.unpack_from(">HH", raw, at + 16)
            skip = 12 if raw[at + 44] & 1 else 0            # IPv4 stands in the last 4 of the 16 bytes
            ends, pid = ((raw[at + 64 + skip:at + 80], local), (raw[at + 48 + skip:at + 64], far)), None
        elif kind == _OWNER and length >= 72:
            pid, = struct.unpack_from("=i", raw, at + 68)
        elif kind == _TCP and length >= 40 and ends and pid is not None:
            out.append(_Socket(*ends, pid, struct.unpack_from("=i", raw, at + 36)[0]))
            ends = None
        at += (length + 7) & ~7
    return out


def _tcp_sockets() -> list[_Socket] | None:
    """Every TCP socket of this machine, whoever owns it, or None when the kernel gives no list."""
    if sys.platform != "darwin":
        return None
    libc, name = ctypes.CDLL(None, use_errno=True), b"net.inet.tcp.pcblist_n"
    much = ctypes.c_size_t(0)
    if libc.sysctlbyname(name, None, ctypes.byref(much), None, ctypes.c_size_t(0)) != 0:
        return None
    much = ctypes.c_size_t(much.value + 65536)              # room for ones that open meanwhile
    room = ctypes.create_string_buffer(much.value)
    if libc.sysctlbyname(name, room, ctypes.byref(much), None, ctypes.c_size_t(0)) != 0:
        return None
    return _parse_sockets(ctypes.string_at(room, much.value))


def _peer_from_kernel(host: str, port: int, sockets=_tcp_sockets) -> tuple[bool, int | None]:
    """(whether the kernel's list can be believed, the process at the other end or None). It is believed when it
    shows this process on this end of the connection, so a macOS that moves the parts sends the caller to lsof."""
    try:
        rows, client = sockets(), (_address(host), int(port))
    except (OSError, AttributeError, ValueError, struct.error):
        return False, None
    mine = [r for r in rows or [] if r.far == client and r.pid == os.getpid()]
    if not mine:
        return False, None
    others = {r.pid for r in rows for m in mine
              if (r.local, r.far) == (m.far, m.local) and r.state == _ESTABLISHED and r.pid != os.getpid()}
    return True, others.pop() if len(others) == 1 else None


def peer_pid(host: str, port: int, *, run=None) -> int | None:
    """The process at the other end of a local TCP connection whose far end is host:port. None when it cannot be told
    (no such connection, or more than one other process). The kernel is asked first, and one `lsof` when its answer
    cannot be used. A caller that gives its own `run` has `lsof` asked with it."""
    if run is None:
        known, pid = _peer_from_kernel(host, port)
        if known:
            return pid
    try:
        r = (run or subprocess.run)(["/usr/sbin/lsof", "-nP", f"-iTCP@{host}:{int(port)}", "-sTCP:ESTABLISHED", "-Fp"],
                capture_output=True, text=True, timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    pids = {int(line[1:]) for line in (getattr(r, "stdout", "") or "").splitlines()
            if line.startswith("p") and line[1:].isdigit()}
    pids.discard(os.getpid())
    return pids.pop() if len(pids) == 1 else None


def _sysctl(name: list[int], size: int) -> bytes | None:
    """What the kernel answers for `name`, at most `size` bytes, or None when it refuses."""
    libc = ctypes.CDLL(None, use_errno=True)
    mib, room, much = (ctypes.c_int * len(name))(*name), ctypes.create_string_buffer(size), ctypes.c_size_t(size)
    if libc.sysctl(mib, len(name), room, ctypes.byref(much), None, ctypes.c_size_t(0)) != 0:
        return None
    return ctypes.string_at(room, much.value)


#: sysctl's names for how long a process's arguments can be, and for one process's arguments (sys/sysctl.h)
_ARGMAX, _PROCARGS2 = [1, 8], [1, 49]


def parse_arguments(raw: bytes) -> list[str] | None:
    """The arguments in what KERN_PROCARGS2 answers: how many there are, the program's path, padding, then each
    one ended by a zero byte. What follows them is the environment, which is never returned."""
    if len(raw) < 4:
        return None
    count = int.from_bytes(raw[:4], sys.byteorder)
    path_ends = raw.find(b"\0", 4)
    if path_ends < 0:
        return None
    rest = raw[path_ends:].lstrip(b"\0")
    got = rest.split(b"\0")[:count]
    return [x.decode("utf-8", "replace") for x in got] if len(got) == count else None


def arguments(pid: int, *, sysctl=_sysctl) -> list[str] | None:
    """What process `pid` was started with, or None when it cannot be told (it ended, it is another user's, or
    this is not a Mac)."""
    if sys.platform != "darwin" and sysctl is _sysctl:
        return None
    try:
        most = sysctl(_ARGMAX, 4)
        raw = sysctl([*_PROCARGS2, int(pid)], int.from_bytes(most, sys.byteorder)) if most else None
    except (OSError, AttributeError, ValueError):
        return None
    return parse_arguments(raw) if raw else None


def parse_listening(text: str) -> list[dict]:
    """lsof's field output (-F pcLn) as {pid, command, user, address, port}, one per socket."""
    out: list[dict] = []
    pid = command = user = None
    for line in text.splitlines():
        tag, value = line[:1], line[1:]
        if tag == "p":
            pid, command, user = (int(value) if value.isdigit() else None), None, None
        elif tag == "c":
            command = value
        elif tag == "L":
            user = value
        elif tag == "n" and ":" in value:
            address, _, port = value.rpartition(":")
            if port.isdigit():
                out.append({"pid": pid, "command": command, "user": user,
                            "address": address.strip("[]"), "port": int(port)})
    return out


def listening(*, sudo: bool = False, run=subprocess.run) -> list[dict] | None:
    """Every listening TCP socket: {pid, command, user, address, port}, address "*" for every
    interface. None when lsof (or `sudo -n`) cannot run. Without `sudo`, only this user's processes:
    lsof does not see another user's sockets, so a port missing from the list may still be open."""
    argv = ["/usr/sbin/lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-FpcLn"]
    if sudo:
        argv = ["/usr/bin/sudo", "-n", *argv]
    try:
        r = run(argv, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = getattr(r, "stdout", "") or ""
    # lsof exits 1 when it lists nothing; sudo -n exits 1 when it would ask for a password
    if getattr(r, "returncode", 0) not in (0, 1) or (sudo and r.returncode == 1 and not text):
        return None
    return parse_listening(text)


def ancestors(pid: int, procs: dict[int, dict]) -> list[int]:
    """Pure. `pid` and each parent above it, from a process table ({pid: {"ppid": ...}})."""
    out, seen = [], set()
    while pid and pid not in seen and pid in procs:
        out.append(pid)
        seen.add(pid)
        pid = procs[pid].get("ppid")
    return out


def parents() -> dict[int, dict]:
    """Every process and its parent, as the table `ancestors` takes: {pid: {"ppid": parent}}.

    Read from libproc (proc_listallpids, then PROC_PIDT_SHORTBSDINFO for each, which answers for other users'
    processes too), with no process started. One that ends while the list is read is left out. Raises OSError when
    the kernel gives no list, because an empty table would say that nothing runs."""
    lib = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib", use_errno=True)
    buf = (ctypes.c_int * (max(lib.proc_listallpids(None, 0), 0) + 512))()          # room for ones that start meanwhile
    n = lib.proc_listallpids(buf, ctypes.sizeof(buf))
    if n <= 0:
        raise OSError(ctypes.get_errno(), "the list of processes could not be read")
    info = (ctypes.c_uint32 * 16)()                                                  # proc_bsdshortinfo: pid, ppid, ...
    size, out = ctypes.sizeof(info), {}
    for pid in buf[:n]:
        if lib.proc_pidinfo(pid, 13, ctypes.c_uint64(0), info, size) == size:        # PROC_PIDT_SHORTBSDINFO
            out[pid] = {"ppid": info[1]}
    if not out:
        raise OSError(ctypes.get_errno(), "no process could be read")
    return out


class _RusageInfoV2(ctypes.Structure):
    """libproc's rusage_info_v2 (sys/resource.h): a uuid, then 64-bit counters in this order."""
    _fields_ = [("ri_uuid", ctypes.c_uint8 * 16)] + [(n, ctypes.c_uint64) for n in (
        "ri_user_time", "ri_system_time", "ri_pkg_idle_wkups", "ri_interrupt_wkups", "ri_pageins",
        "ri_wired_size", "ri_resident_size", "ri_phys_footprint", "ri_proc_start_abstime",
        "ri_proc_exit_abstime", "ri_child_user_time", "ri_child_system_time",
        "ri_child_pkg_idle_wkups", "ri_child_interrupt_wkups", "ri_child_pageins",
        "ri_child_elapsed_abstime", "ri_diskio_bytesread", "ri_diskio_byteswritten")]


_libproc = None


def _proc():
    """libproc, loaded once."""
    global _libproc
    if _libproc is None:
        _libproc = ctypes.CDLL(ctypes.util.find_library("proc") or "/usr/lib/libproc.dylib")
    return _libproc


def environment_of(pid: int, names, *, run=subprocess.run) -> dict[str, str]:
    """The values of the environment variables `names` in process `pid`'s own environment, as
    one `ps -E` lists them, for the ones it has; {} when the process cannot be read.

    macOS has no /proc, so a process's environment is read from `ps -Eww`, which prints it after
    the command line. The variables are picked out by name, so a command argument that happens to
    hold an equals sign is not mistaken for one, and the last value wins when a name repeats.
    What it is for: a process started in a new session (detached) keeps the environment of the
    terminal that started it, so the pane or window it came from can still be told."""
    wanted = [str(n) for n in names if str(n)]
    if not wanted or pid is None:
        return {}
    try:
        r = run(["/bin/ps", "-Eww", "-o", "command=", "-p", str(int(pid))], capture_output=True,
                text=True, timeout=5)
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    text = getattr(r, "stdout", "") or ""
    out: dict[str, str] = {}
    for name in wanted:
        hits = re.findall(r"(?:^|\s)" + re.escape(name) + r"=(\S*)", text)
        if hits:
            out[name] = hits[-1]
    return out


def footprint_gb(pid: int) -> float | None:
    """A process's memory footprint in GB, or None for a process that is gone or another user's."""
    info = _RusageInfoV2()
    if _proc().proc_pid_rusage(int(pid), 2, ctypes.byref(info)) != 0:     # RUSAGE_INFO_V2
        return None
    return info.ri_phys_footprint / 1024 ** 3


class _BsdInfo(ctypes.Structure):
    """libproc's proc_bsdinfo (sys/proc_info.h), which PROC_PIDTBSDINFO fills."""
    _fields_ = [(n, ctypes.c_uint32) for n in (
        "pbi_flags", "pbi_status", "pbi_xstatus", "pbi_pid", "pbi_ppid", "pbi_uid", "pbi_gid", "pbi_ruid",
        "pbi_rgid", "pbi_svuid", "pbi_svgid", "rfu_1")] + [
        ("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32)] + [(n, ctypes.c_uint32) for n in (
        "pbi_nfiles", "pbi_pgid", "pbi_pjobc", "e_tdev", "e_tpgid")] + [
        ("pbi_nice", ctypes.c_int32), ("pbi_start_tvsec", ctypes.c_uint64), ("pbi_start_tvusec", ctypes.c_uint64)]


def started_at(pid) -> float | None:
    """When a process started, in seconds since the epoch, or None when it is gone, is another user's or
    cannot be read.

    A pid is used again once its process ends, so a pid alone cannot say that a process is still the
    one it was. Keep this beside the pid and compare: a different value is another process. It is read
    from proc_pidinfo, with no process started, and to the microsecond, so two processes started in the
    same second still differ, and the hour the clocks go back changes nothing (`ps -o lstart` prints
    local time to the second).
    """
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        info = _BsdInfo()
        n = _proc().proc_pidinfo(pid, 3, ctypes.c_uint64(0), ctypes.byref(info), ctypes.sizeof(info))  # PROC_PIDTBSDINFO
    except Exception:  # noqa: BLE001 - not a Mac, or no libproc
        return None
    if n != ctypes.sizeof(info) or info.pbi_pid != pid:
        return None
    return info.pbi_start_tvsec + info.pbi_start_tvusec / 1e6


def executable_of(pid: int) -> str | None:
    """The path of a process's executable, or None for a process that is gone or cannot be read."""
    buf = ctypes.create_string_buffer(4096)                     # PROC_PIDPATHINFO_MAXSIZE
    try:
        n = _proc().proc_pidpath(int(pid), buf, ctypes.sizeof(buf))
    except Exception:  # noqa: BLE001
        return None
    return buf.value.decode("utf-8", "replace") if n > 0 else None


def bundle_info(executable: str | None, suffix: str) -> dict | None:
    """The Info.plist of the innermost bundle ending in ``suffix`` (".app", ".appex") that holds
    ``executable``, or None when there is no such bundle or its Info.plist cannot be read."""
    if not executable:
        return None
    parts = executable.split("/")
    for i in range(len(parts) - 1, 0, -1):
        if parts[i].endswith(suffix):
            plist = "/".join(parts[:i + 1]) + "/Contents/Info.plist"
            try:
                with open(plist, "rb") as fh:
                    return plistlib.load(fh)
            except (OSError, plistlib.InvalidFileException, ValueError):
                return None
    return None


def total_gb(pids) -> float:
    """The footprints of these processes added up, in GB; a process that is gone counts nothing."""
    return sum(gb for pid in pids if (gb := footprint_gb(pid)) is not None)
