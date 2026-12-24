"""Who opened a browser window, written down when the window opens.

A script that opens a window closes it at its end. A script that is killed in the middle (a time limit, a
restart, a closed terminal) closes nothing, and then nobody knows whose window it is. So `brave.new_window` writes one small
file for each window it makes, and the file outlives the script:

    {"window": the browser's id, "yabai": yabai's id or null, "app": the browser, "opener": who asked for it,
     "by": the program's file name, "pid" and "started": the process, "at": when, "lasts": how long, "desktop": where to,
     "placed": what the move there answered}

`opener` is what the caller says, else CLAUDE_HUMAN_OPENER, else the tmux session the script runs in. `lasts` says when the window
may be closed by somebody else:

- "process": it is of no use once the process that opened it has ended (a run that closes its own window),
- "kept": it was left open on purpose, for a later step or for the person,
- "over": the script tried to close it and could not,
- null: the caller did not say, so nobody may conclude anything from the end of the process.

`windows()` reads the files back for the windows the browser still lists, each with `left`: True when the script is done with
it and it is still open, False when it is not, None when that cannot be told. `close_left()` closes the ones that are True, except a
window the person has taken over: one with the focus, or with more than one tab (`in_use`). A file whose window is gone is
removed by the next reading. No address and no page title is ever written.

A record counts only for the run of the browser it was written in. The browser may give a number again after it was started
anew, and then the number may be a window of the person's.

A pid is used again by later processes, so a process counts as the one that opened the window only when it also started at the
same moment.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator, Mapping
from pathlib import Path

from .process import process_alive, started_at

LASTS = ("process", "kept", "over", None)
#: seconds during which a record whose window is not in the list may be of a window that opened after the list was read
YOUNG = 60.0


def folder() -> Path:
    """Where the files are. Read at each call, so a test or a second set of windows can have its own."""
    return Path(os.environ.get("CLAUDE_HUMAN_STATE", "~/.local/state/claude-human")).expanduser() / "browser-windows"


@contextlib.contextmanager
def one_at_a_time(wait: float = 30.0) -> Iterator[bool]:
    """While one process makes a window, no other one does, so that any other window that comes up in that moment is the
    person's. Yields whether the lock is held: after `wait` seconds, or without a disk to put the file on, the window is
    made all the same. The system lets go of the lock when the process ends, however it ends."""
    try:
        folder().mkdir(parents=True, exist_ok=True)
        fd = os.open(folder() / "making", os.O_CREAT | os.O_RDWR, 0o600)
    except OSError:
        yield False
        return
    try:
        end, held = time.monotonic() + wait, False
        while not held:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = True
            except OSError:
                if time.monotonic() >= end:
                    break
                time.sleep(0.05)
        yield held
    finally:
        os.close(fd)


def _path(window: str) -> Path:
    if not str(window).isdigit():
        raise ValueError(f"{window!r} is no window id")
    return folder() / f"{window}.json"


def _write(path: Path, record: dict) -> bool:
    """Whether the file was written. A full disk or a read-only home never stops the script that opens a window."""
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(record))
        os.replace(tmp, path)
    except OSError:
        return False
    return True


def _read(path: Path) -> dict | None:
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return got if isinstance(got, dict) and str(got.get("window", "")).isdigit() else None


def opener() -> str | None:
    """Who opens windows in this process, unless a call says otherwise."""
    from . import brave   # noqa: PLC0415
    return os.environ.get("CLAUDE_HUMAN_OPENER") or brave.default_key()


def born(window: str, app: str, *, opener: str | None = None, lasts: str | None = None,
         desktop: str | None = None) -> bool:
    """Write down a window that has just been made. True when it is on the disk."""
    if lasts not in LASTS:
        raise ValueError(f"lasts is one of {LASTS}, not {lasts!r}")
    pid = os.getpid()
    return _write(_path(window), {
        "window": str(window), "yabai": None, "app": app, "opener": opener, "by": os.path.basename(sys.argv[0] or "python"),
        "pid": pid, "started": started_at(pid), "at": time.time(), "lasts": lasts, "desktop": desktop})


def change(window: str, **facts) -> bool:
    """Change what is written about a window (`yabai`, `lasts`, `placed`). False when nothing is written about it."""
    if "lasts" in facts and facts["lasts"] not in LASTS:
        raise ValueError(f"lasts is one of {LASTS}, not {facts['lasts']!r}")
    path = _path(window)
    got = _read(path)
    return got is not None and _write(path, {**got, **facts})


def forget(window: str) -> None:
    """The window is closed."""
    _path(window).unlink(missing_ok=True)


def left(record: dict, *, alive=process_alive, started=started_at) -> bool | None:
    """Whether the script is done with this window. None when that cannot be told."""
    lasts = record.get("lasts")
    if lasts == "over":
        return True
    if lasts != "process":
        return False
    pid = record.get("pid")
    lives = alive(pid)
    if not lives:
        return None if lives is None else True
    now, then = started(pid), record.get("started")
    if now is None or then is None:
        return None                       # a process has this pid, and whether it is the same one cannot be told
    return abs(now - then) > 1.0


def browser_started(app: str, env: Mapping[str, str] | None = None) -> float | None:
    """When the running browser was started, None when it does not run or that could not be read."""
    try:
        r = subprocess.run(["/usr/bin/pgrep", "-x", app], capture_output=True, text=True, timeout=10, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = [t for t in (started_at(p) for p in r.stdout.split()) if t is not None]
    return min(found) if found else None


def windows(app: str | None = None, *, open_ids: set[str] | None = None, env: Mapping[str, str] | None = None,
            alive=process_alive, started=started_at) -> list[dict] | None:
    """What is written about each window the browser still has, oldest first, each with `left`. None when the browser's windows
    or its start could not be read, because then no window can be said to be gone, or to be the one written about. `open_ids` is that list when the caller has it."""
    from . import brave   # noqa: PLC0415 - brave writes through this module
    app = app or brave.APP
    ids = brave._read_window_ids(app, env=env) if open_ids is None else {str(i) for i in open_ids}
    if ids is None:
        return None
    out, since = [], None
    for path in sorted(folder().glob("*.json")):
        got = _read(path)
        if got is None or got.get("app") != app:
            continue
        if since is None:
            since = browser_started(app, env)
            if since is None:
                return None
        if float(got.get("at") or 0) < since:
            path.unlink(missing_ok=True)
            continue
        if str(got["window"]) not in ids:
            # one that opened after the list was taken is not gone, and on a busy machine the list takes seconds
            if time.time() - float(got.get("at") or 0) > YOUNG:
                path.unlink(missing_ok=True)
            continue
        out.append({**got, "left": left(got, alive=alive, started=started)})
    return sorted(out, key=lambda r: r.get("at") or 0)


def still_left(window: str, *, alive=process_alive, started=started_at) -> bool:
    """Whether the file says now that the script is done with this window. Ask it right before closing one: since the
    listing was read, another run may have gone on in the window."""
    got = _read(_path(window))
    return got is not None and left(got, alive=alive, started=started) is True


def in_use(window: str, app: str | None = None, *, env: Mapping[str, str] | None = None) -> str | None:
    """Why this window may be the person's by now, or None. A script opens one tab and never takes the focus, so a window
    with more tabs or with the focus is one the person works in. A window that cannot be asked counts as in use."""
    from . import brave   # noqa: PLC0415
    app = app or brave.APP
    rc, said = brave.osa(f'tell application "{app}" to return ((count of tabs of (first window whose id is {window})) as text) '
                         f'& "," & (id of front window) & "," & (frontmost as text)', 20, env=env)
    got = said.strip().split(",") if rc == 0 else []
    if len(got) != 3 or not got[0].strip().isdigit():
        return "the browser did not say what it holds"
    if int(got[0]) != 1:
        return f"it holds {int(got[0])} tabs"
    return "it has the focus" if got[1].strip() == str(window) and got[2].strip() == "true" else None


def close_left(app: str | None = None, *, close=None, used=None, env: Mapping[str, str] | None = None,
               **kw) -> list[dict] | None:
    """Close every window whose script is done with it: [{"window", "opener", "by", "closed"}], where `closed` is what
    `brave.close_window` answered. One that is in use stays, with `closed` None and the reason in `stays`. None when the
    browser's windows could not be read."""
    from . import brave   # noqa: PLC0415
    app = app or brave.APP
    found = windows(app, env=env, **kw)
    if found is None:
        return None
    close = close or (lambda w: brave.close_window(w, app, timeout=30, env=env))
    used = used or (lambda w: in_use(w, app, env=env))
    out, again = [], {k: v for k, v in kw.items() if k in ("alive", "started")}
    for r in found:
        if r["left"] is not True:
            continue
        said = {"window": r["window"], "opener": r.get("opener"), "by": r.get("by"), "closed": None}
        why = used(r["window"])
        if why is None and not still_left(r["window"], **again):
            why = "another run works in it now"
        out.append({**said, "stays": why} if why else {**said, "closed": close(r["window"])})
    return out


def main(a: list[str]) -> int:
    """`brave windows [--close-left] [--app NAME]`, see `brave.main`."""
    app = a[a.index("--app") + 1] if "--app" in a[:-1] else None
    said = close_left(app) if "--close-left" in a else windows(app)
    if said is None:
        print("the browser's windows could not be read", file=sys.stderr)
        return 2
    for r in said:
        print(json.dumps(r))
    # a window that stays because it is in use is no failure, and a close that nobody could confirm is one
    return 1 if any("closed" in r and r["closed"] is not True and not r.get("stays") for r in said) else 0
