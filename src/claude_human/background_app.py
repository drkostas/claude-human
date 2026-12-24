"""Open a macOS app without bringing it to the front, ask it to quit, and tell whether it is in use for a call.

For a job that runs an app only at certain hours, on a Mac that somebody may be using.

- `pids(bundle_id)`: the processes of the running app, an empty list when it does not run, None when it cannot be told.
- `open_app(bundle_id)`: start it behind the other windows (`open -g`). The app in front keeps the keyboard.
- `ask_to_quit(bundle_id)`: the request the app's own Quit menu makes, so it saves what it holds and may still ask
  or refuse. It is never forced, and it needs no Automation permission, because no Apple Event is scripted.
  True means the request was sent. Read `pids` later to learn whether the app is gone.
- `holds_awake(bundle_id)`: whether the app, a process it started, or the sound system on behalf of one of them keeps
  the Mac or its screen awake. Chat and meeting apps do that during a call and while sound plays. Somebody who listens
  to a call touches neither keyboard nor mouse, so idle time alone would call the Mac free. None when it cannot be told.

The process list and the quit request need `pyobjc-framework-Quartz` (the `macos` extra), which brings AppKit.

    from claude_human import background_app
    if background_app.holds_awake("com.example.chat") is False:
        background_app.ask_to_quit("com.example.chat")
"""
from __future__ import annotations

import re
import subprocess
from typing import Callable, Iterable, Mapping, Optional

from . import process

OPEN = "/usr/bin/open"
PMSET = "/usr/bin/pmset"

_OWNER = re.compile(r"^\s*pid (\d+)\(")
_FOR = re.compile(r"Created for PID: (\d+)")
#: what keeps a screen or a Mac awake, in the names pmset prints
_AWAKE = re.compile(r"\b(PreventUserIdleDisplaySleep|PreventUserIdleSystemSleep|NoDisplaySleepAssertion|NoIdleSleepAssertion"
                    r"|PreventSystemSleep)\b")


def _running(bundle_id: str) -> list:
    import AppKit   # noqa: PLC0415 - only a Mac with the macos extra has it
    return list(AppKit.NSRunningApplication.runningApplicationsWithBundleIdentifier_(bundle_id) or [])


def pids(bundle_id: str, *, running: Callable[[str], Iterable] | None = None) -> Optional[list[int]]:
    """The pids of the running app. Empty when it does not run, None when the list could not be read."""
    try:
        return [int(a.processIdentifier()) for a in (running or _running)(bundle_id)]
    except Exception:   # noqa: BLE001 - any failure to look means "cannot be told", never "not running"
        return None


def open_app(bundle_id: str, *, run: Callable = subprocess.run, env: Mapping[str, str] | None = None,
             timeout: float = 30.0) -> tuple[bool, str]:
    """Start the app behind the other windows. Returns (ok, detail)."""
    try:
        r = run([OPEN, "-g", "-b", bundle_id], capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as e:
        return False, f"open could not run: {str(e)[:80]}"
    return (True, "opened") if r.returncode == 0 else (False, (r.stderr or "open failed").strip()[:120])


def ask_to_quit(bundle_id: str, *, running: Callable[[str], Iterable] | None = None) -> Optional[bool]:
    """Ask the app to quit. True when every running copy took the request, False when it does not run or refused the
    request, None when the running apps could not be read."""
    try:
        apps = list((running or _running)(bundle_id))
        return bool(apps) and all([bool(a.terminate()) for a in apps])
    except Exception:   # noqa: BLE001 - as in pids
        return None


def _family(roots: Iterable[int], table: Mapping[int, Mapping]) -> set[int]:
    """`roots` and every process below them."""
    family, grew = set(roots), True
    while grew:
        more = {p for p, row in table.items() if row["ppid"] in family} - family
        family, grew = family | more, bool(more)
    return family


def holds_awake(bundle_id: str, *, running: Callable[[str], Iterable] | None = None, run: Callable = subprocess.run,
                parents: Callable[[], Mapping[int, Mapping]] | None = None, env: Mapping[str, str] | None = None,
                timeout: float = 10.0) -> Optional[bool]:
    """Whether the app or a process below it keeps the Mac awake, directly or through the sound system."""
    roots = pids(bundle_id, running=running)
    if roots is None:
        return None
    if not roots:
        return False
    try:
        r = run([PMSET, "-g", "assertions"], capture_output=True, text=True, timeout=timeout, env=env)
        family = _family(roots, (parents or process.parents)())
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0 or "Listed by owning process" not in (r.stdout or ""):
        return None
    awake = False                      # whether the entry being read is one that keeps something awake
    for line in r.stdout.splitlines():
        owner = _OWNER.match(line)
        if owner:
            awake = bool(_AWAKE.search(line))
            if awake and int(owner.group(1)) in family:
                return True
        elif awake and (made_for := _FOR.search(line)) and int(made_for.group(1)) in family:
            return True
    return False
