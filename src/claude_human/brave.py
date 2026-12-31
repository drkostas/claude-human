"""Work in the person's own signed-in browser: run JavaScript on a page in a window of its own, and
list the browser's tabs quickly.

An assistant often needs a page the person is signed in to. Their own browser has the cookies and the
saved passwords, a throwaway automation profile has none. `run` opens a new window (never one of
theirs), loads a page, waits until it is ready, runs a script and returns what it set, then closes the
window. Chromium browsers that AppleScript can drive work (Brave is the default; pass `app`).

- `keep_open` leaves the window for a step the person finishes (a code, a captcha). With a `key` (by
  default the tmux session this runs in, which names the caller), the same caller's next `keep_open`
  run reuses that window while the browser still has it, so a flow of several steps keeps one window.
- The window's yabai id is taken when it is made (the one yabai lists afterwards and not before), so
  a window manager can move it at once. Matching windows by their position cannot tell apart windows
  the browser opens at one size and place.
- `profile` opens the window in one of the browser's profiles (`profiles` lists them), so two accounts
  of one site can each stay signed in, one per profile. The window is made by starting the browser
  with `--profile-directory`, which a Chromium browser that is already running hands to itself, and it
  is found the same way as any new window. A kept window is reused only by a run in the same profile.
- Every window `new_window` makes is written down with who opened it (`claude_human.births`), so one whose
  script was killed before it could close it is found and closed (`brave windows --close-left`).
- `list_tabs` asks each window for its tab ids, addresses and titles in three calls. Asking tab by tab
  takes about a minute for a thousand tabs; this takes under a second. A window that is still open and
  cannot be read whole (a tab closed between two of the calls) makes the listing no answer, because a
  list with a window missing reads like the window's tabs having been closed.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path

from . import births
from .process import process_alive

APP = "Brave Browser"
STATE = Path(os.environ.get("CLAUDE_HUMAN_STATE", "~/.local/state/claude-human")).expanduser() / "brave"
YABAI = "/opt/homebrew/bin/yabai"
SEP = "\t"
READY = '!/^(chrome|about|brave):/.test(location.href) && document.readyState==="complete"'
#: where a script leaves its answer
RESULT = "__claude_r"


#: a script longer than this goes to osascript on its standard input rather than as an argument:
#: macOS holds all of a program's arguments to about 1 MB, and standard input has no such limit
ARG_MAX_SCRIPT = 100_000


#: the end of the run in progress (time.monotonic()), set by `run`: every AppleScript call made
#: during it is cut to the time left, so its timeout holds for the whole run even when the browser
#: answers nothing (each call alone would wait out its own 30 s)
_deadline: float | None = None


def _left(timeout: float) -> float:
    """`timeout`, cut to what is left of the run in progress (at least a tenth of a second)."""
    if _deadline is None:
        return timeout
    return max(0.1, min(timeout, _deadline - time.monotonic()))


def osa(script: str, timeout: float = 30, *, env: Mapping[str, str] | None = None) -> tuple[int, str]:
    """(exit code, output or error text) of an AppleScript. A timeout is (-1, "")."""
    long = len(script) > ARG_MAX_SCRIPT
    try:
        r = subprocess.run(["/usr/bin/osascript", "-"] if long else ["/usr/bin/osascript", "-e", script],
                           input=script if long else None, capture_output=True, text=True,
                           timeout=_left(timeout), env=env)
    except subprocess.TimeoutExpired:
        return -1, ""
    return r.returncode, (r.stdout if r.returncode == 0 else r.stderr).strip()


#: the line a listing ends with when a window that is still open could not be read whole
CUT = "listing cut"


def _list_script(app: str, window: str | None = None) -> str:
    target = f"{{window id {window}}}" if window else "(get windows)"
    return f'''set sep to character id 9
set out to ""
set cut to false
tell application "{app}"
  repeat with w in {target}
    set wid to "{window or ""}"
    try
      set wid to id of w as text
      set ids to id of tabs of w
      set urls to URL of tabs of w
      set titles to title of tabs of w
      repeat with i from 1 to count of ids
        set out to out & wid & sep & ((item i of ids) as text) & sep & (item i of urls) & sep & (item i of titles) & linefeed
      end repeat
    on error
      -- a window closed while it was read is gone; any other failure leaves the listing short
      if wid is "" then
        set cut to true
      else if exists window id (wid as integer) then
        set cut to true
      end if
    end try
  end repeat
end tell
if cut then set out to out & "{CUT}" & linefeed
return out'''


def parse_tabs(raw: str | None) -> list[dict] | None:
    """Pure. The listing's lines as {"window", "tab", "url", "title"}; None for no answer and for a listing
    that could not read an open window whole."""
    if raw is None or CUT in raw.splitlines():
        return None
    out = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = (line.split(SEP) + ["", "", "", ""])[:4]
        out.append({"window": parts[0], "tab": parts[1], "url": parts[2], "title": parts[3]})
    return out


def list_tabs(app: str = APP, window: str | None = None, *, timeout: float = 30,
              env: Mapping[str, str] | None = None) -> list[dict] | None:
    """Every tab of the browser (or of one window). None when the browser did not answer, or a window
    that is still open could not be read whole."""
    rc, out = osa(_list_script(app, window), timeout, env=env)
    return parse_tabs(out) if rc == 0 else None


def window_ids(app: str = APP, *, env: Mapping[str, str] | None = None) -> set[str]:
    return _read_window_ids(app, env=env) or set()


def _read_window_ids(app: str = APP, *, env: Mapping[str, str] | None = None) -> set[str] | None:
    """The app's window ids, or None when the app did not answer (which is not "no windows")."""
    rc, out = osa(f'tell application "{app}" to get id of every window', 10, env=env)
    return {w.strip() for w in out.split(",") if w.strip().isdigit()} if rc == 0 else None


def yabai_ids(app: str = APP, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> set[int] | None:
    """The yabai ids of the app's windows, or None when yabai does not answer (or is not installed)."""
    try:
        r = subprocess.run([yabai, "-m", "query", "--windows"], capture_output=True, text=True, timeout=_left(5),
                           env=env)
        return {w["id"] for w in json.loads(r.stdout) if w.get("app") == app}
    except Exception:  # noqa: BLE001 - no yabai: the id is not known, never guessed
        return None


#: the owners of the prompts that can hold Apple Events until a person answers (claude_human.consent).
#: An automation consent prompt holds every AppleScript to the browser while it is up. A prompt of
#: the same owner that asks for something else, such as access to another app's files, holds none,
#: so a prompt of one of these owners is a block only when the browser does not answer (`answers`).
APPLE_EVENT_BLOCKERS = {"UserNotificationCenter"}

#: how long the browser has to answer one cheap Apple Event while such a prompt is on screen. It
#: answers in well under a second when nothing holds it.
ANSWER_WAIT_S = 3.0


class Blocked(RuntimeError):
    """A prompt on screen holds every Apple Event to the browser, so nothing here can answer."""


#: what a Chromium browser answers every script with while scripting is off for the window's profile
SCRIPTING_OFF_TEXT = "Executing JavaScript through AppleScript is turned off"


class ScriptingOff(RuntimeError):
    """The browser runs no script in this window, because "Allow JavaScript from Apple Events" (View,
    Developer) is off for the window's profile. It is a setting of each profile, and a new profile
    starts with it off. Nothing changes by waiting, so it is never retried."""


class NoAnswer(RuntimeError):
    """The browser did not answer one call in the time that call had. A page that is loading, a busy
    machine and a browser that hangs all look like this, so it says nothing about the page."""


class PageLeft(RuntimeError):
    """The page a script ran on was replaced before the script had set its answer."""


def answers(app: str = APP, wait: float = ANSWER_WAIT_S) -> bool:
    """True when the app answers one cheap Apple Event within `wait` seconds. An app that is not
    running counts as answering, and is not started by the question."""
    rc, _ = osa(f'if application "{app}" is running then tell application "{app}" to count windows', wait)
    return rc == 0


def blocked_by(app: str = APP, *, answering=None) -> str | None:
    """The owner of a prompt on screen that holds Apple Events to the browser, or None (also when
    the window list cannot be read). A prompt of an owner in APPLE_EVENT_BLOCKERS is a block only
    when the browser then does not answer within ANSWER_WAIT_S, because only some of those prompts
    hold Apple Events. `answering` stands in for `answers` in a test."""
    from . import consent   # noqa: PLC0415
    for p in consent.prompts() or []:
        if p.get("owner") in APPLE_EVENT_BLOCKERS:
            return None if (answering or answers)(app) else p["owner"]
    return None


def _refuse_if_blocked(blocker=None) -> None:
    """Raise Blocked, naming the prompt's owner, when one is on screen and holds the browser."""
    owner = (blocker or blocked_by)()
    if owner:
        raise Blocked(f"blocked_by {owner}: a macOS prompt is blocking Brave (the browser did not answer "
                      f"an Apple Event while it is up, and will not until someone answers the prompt; "
                      f"claude-human consent list)")


def profiles(root: Path | str | None = None) -> dict[str, str] | None:
    """The browser's profiles as {folder: the name it shows}, read from its `Local State` file, or None
    when that file cannot be read. The folder ("Default", "Profile 1") is what `profile` takes."""
    try:
        state = json.loads((Path(PROFILES_ROOT if root is None else root).expanduser() / "Local State").read_text())
        cache = state["profile"]["info_cache"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return {str(k): str((v or {}).get("name") or k) for k, v in cache.items()} if isinstance(cache, dict) else None


def check_profile(profile: str, *, create: bool = False, known: Mapping[str, str] | None = None,
                  root: Path | str | None = None) -> None:
    """Refuse a profile folder name that is not a plain name, and one the browser does not have unless
    `create`. A Chromium browser started with a folder it lacks makes a new, empty profile there, so a
    misspelt name would open a window signed in to nothing rather than fail. When the profiles cannot be
    read, only the name is checked."""
    if not profile or profile != profile.strip() or "/" in profile or "\\" in profile or profile in (".", "..") \
            or any(ord(ch) < 32 for ch in profile):
        raise ValueError(f"{profile!r} is not a profile folder name (such as Default or Profile 1)")
    have = profiles(root) if known is None else known
    if have is not None and profile not in have and not create:
        listed = ", ".join(f"{k} ({v})" for k, v in sorted(have.items())) or "none"
        raise ValueError(f"the browser has no profile {profile!r}. Its profiles are {listed}. Pass create "
                         f"(--new-profile) to make a new, empty one")


def _open_in_profile(app: str, profile: str, env: Mapping[str, str] | None = None) -> None:
    """Ask the browser for a new window in `profile`. Started again with --profile-directory, a running
    Chromium browser opens the window itself and the second start exits, so no second browser runs."""
    subprocess.run(["open", "-na", app, "--args", f"--profile-directory={profile}", "--new-window", "about:blank"],
                   capture_output=True, text=True, timeout=max(1.0, _left(15)),
                   env=dict(env) if env is not None else None, check=True)


#: the pages a window the browser has just made shows before anything is loaded in it
BLANK_PAGES = ("about:blank", "chrome://newtab", "chrome://new-tab-page", "brave://newtab", "chrome-search://")


def _quoted(text: str) -> str:
    """`text` as the inside of an AppleScript string."""
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _make_script(app: str, name: str | None) -> str:
    """One AppleScript that makes a window, names it when `name` is given, and returns its id, so the window
    is never left between being made and being named by a second call that might not come."""
    named = f'\n  set given name of w to "{_quoted(name)}"' if name else ""
    return f'tell application "{app}"\n  set w to make new window{named}\n  return id of w\nend tell'


def given_name(window: str, app: str = APP, *, env: Mapping[str, str] | None = None) -> str | None:
    """The name the window was given ("" when it has none), None when the browser could not be asked."""
    if not str(window).isdigit():
        return None
    rc, out = osa(f'tell application "{app}" to get given name of window id {window}', 10, env=env)
    return out if rc == 0 else None


def _name(window: str, name: str, app: str = APP, *, env: Mapping[str, str] | None = None) -> None:
    osa(f'tell application "{app}" to set given name of window id {window} to "{_quoted(name)}"', 10, env=env)


def only_blank(window: str, app: str = APP, *, env: Mapping[str, str] | None = None) -> bool:
    """True when every tab of the window shows a blank or new-tab page. False when it shows anything else,
    has no tab, or could not be read, so a window that is not provably empty is never taken for one."""
    got = list_tabs(app, window, timeout=10, env=env)
    return bool(got) and all((t.get("url") or "").startswith(BLANK_PAGES) for t in got)


def new_window(app: str = APP, *, ids=None, yids=None, make=None, wait: float = 10.0,
               step: float = 0.2, env: Mapping[str, str] | None = None,
               profile: str | None = None, name: str | None = None,
               named=None, set_name=None, blank=None, close=None, opener: str | None = None,
               lasts: str | None = None, desktop: str | None = None, place=None,
               leave=None) -> tuple[str | None, int | None]:
    """Make a new browser window: (its id, its yabai id or None), or (None, None) with nothing left open.

    A window that was made and then lost is the leak this guards against: it stays open, nothing names it
    and nothing closes it. So the window is either given back to the caller, or closed here:

      * it is made, and named when `name` is given, in one AppleScript call that returns its id;
      * with `name`, the name is read back, set once more if it did not hold, and the window is closed when
        it still does not hold;
      * when the id did not come back (the call ran out of time, or `profile` opened the window through
        another start of the browser), the new window is the one listed after and not before. When that is
        not exactly one window, every window that appeared meanwhile showing only a blank or new-tab page
        is closed (BLANK_PAGES), because one of them is this call's. A window showing anything else is
        never closed, and nothing is closed when the windows before could not be listed.

    The window is written down the moment its id is known (`births.born`), with `opener`, `lasts` and `desktop`.
    Say `lasts="process"` for a window that is of no use once this process has ended, so that it is closed also when
    the process is killed. `desktop` is the uuid of the desktop the window belongs on. yabai is told before
    the window is made (`desktops.expect`), so it does not show on the desktop in front, and the window is moved if it
    came up elsewhere. The desktop in front stays in front (`desktops.view_kept`, which is
    given `leave`). Left out, CLAUDE_HUMAN_OPENER and CLAUDE_HUMAN_DESKTOP say it.

    Two new yabai windows at once are not told apart, so no yabai id is guessed. With `profile` the window
    is that profile's (see `_open_in_profile`); without it the browser picks, which is the profile used
    last. `ids`, `yids`, `make`, `named`, `set_name`, `blank`, `close` and `place` stand in for the browser and yabai
    in a test; `make` may return the new window's id, or nothing."""
    ids = ids or (lambda: _read_window_ids(app, env=env))
    yids = yids or (lambda: yabai_ids(app, env=env))
    named = named or (lambda w: given_name(w, app, env=env))
    set_name = set_name or (lambda w, n: _name(w, n, app, env=env))
    blank = blank or (lambda w: only_blank(w, app, env=env))
    close = close or (lambda w: close_window(w, app, env=env))
    opener = opener or births.opener()
    desktop = desktop or os.environ.get("CLAUDE_HUMAN_DESKTOP") or None
    if lasts not in births.LASTS:                    # said before a window is made, or it would be left open
        raise ValueError(f"lasts is one of {births.LASTS}, not {lasts!r}")
    from . import desktops   # noqa: PLC0415
    wait_s = 30.0 if _deadline is None else max(0.0, min(30.0, _deadline - time.monotonic()))
    # the jump is taken back right after the window is made (`_make_window`), and a late one here, once all is done
    # in these seconds the person may have gone to a window of the browser, so any input of theirs decides
    kept = (desktops.view_kept(app, wait=desktops.JUMP_S if profile else 0, only_untouched=True, env=env, leave=leave)
            if desktop else contextlib.nullcontext())
    with births.one_at_a_time(wait_s) as alone, kept:
        return _make_window(app, ids, yids, make, wait, step, env, profile, name, named, set_name, blank, close,
                            opener, lasts, desktop, place, alone, leave)


def _make_window(app, ids, yids, make, wait, step, env, profile, name, named, set_name, blank, close,
                 opener, lasts, desktop, place, alone, leave) -> tuple[str | None, int | None]:
    """`new_window`'s body. `alone` says that no other script makes a window now. When that is not known, yabai gets no
    rule and no other window is moved, because the other one may be another script's."""
    if make is None:
        def make():
            if profile:
                _open_in_profile(app, profile, env)
                return None
            rc, out = osa(_make_script(app, name), env=env)
            return out if rc == 0 else None
    before, ybefore = ids(), yids()
    # the listings above take seconds on a busy machine, so yabai is told after them: any new window of the browser
    # counts for the rule, and one the person opens meanwhile would go to that desktop instead
    from . import desktops   # noqa: PLC0415
    expected = desktops.expect(app, desktop, env=env) if desktop and alone else None
    try:
        with desktops.view_kept(app, env=env, leave=leave) if desktop else contextlib.nullcontext():
            made = make()
    finally:
        if not profile:                              # a window of a profile comes up a while after the call
            desktops.unexpect(expected, env=env)
            expected = None
    try:
        return _name_and_place(app, ids, yids, before, ybefore, made, wait, step, env, name, named, set_name, blank, close,
                               opener, lasts, desktop, place, alone)
    finally:
        desktops.unexpect(expected, env=env)


def _name_and_place(app, ids, yids, before, ybefore, made, wait, step, env, name, named, set_name, blank, close,
                    opener, lasts, desktop, place, alone) -> tuple[str | None, int | None]:
    """The rest of `new_window`, once the browser was asked for the window."""
    wid = str(made).strip() if made is not None and str(made).strip().isdigit() else None
    if wid is None and before is not None:
        # by the clock: each listing is an AppleScript call that can itself take its whole 30 s timeout,
        # so a count of polls once waited 50 times as long as `wait`
        end = time.monotonic() + (wait if _deadline is None else min(wait, max(0.0, _deadline - time.monotonic())))
        new: set[str] = set()
        while True:
            new = (ids() or set()) - before
            if len(new) == 1:
                wid = new.pop()
                break
            if time.monotonic() >= end:
                break
            time.sleep(step)
        if wid is None:
            for w in sorted(new):
                if blank(w):
                    births.born(w, app, opener=opener, lasts="over")
                    if close(w):
                        births.forget(w)
            return None, None
    if wid is None:
        return None, None
    births.born(wid, app, opener=opener, lasts=lasts, desktop=desktop)
    if name is not None and named(wid) != name:
        set_name(wid, name)
        if named(wid) != name:
            births.change(wid, lasts="over")
            if close(wid):
                births.forget(wid)
            return None, None
    yid = None
    if ybefore is not None:
        for _ in range(int(3 / step)):
            fresh = (yids() or set()) - ybefore
            if len(fresh) == 1:
                yid = fresh.pop()
                break
            if len(fresh) > 1:
                if desktop:
                    yid = _give_back(app, wid, fresh, desktop, env, move=alone)
                break
            time.sleep(step)
    if yid is not None:
        births.change(wid, yabai=yid)
        if desktop:
            births.change(wid, placed=_place(yid, desktop, env) if place is None else place(yid, desktop))
    return wid, yid


def _give_back(app: str, window: str, fresh: set[int], desktop: str, env: Mapping[str, str] | None = None,
               move: bool = True) -> int | None:
    """Another window of the browser opened in the same moment, and yabai's rule took whichever came first. No other script
    was making one (`births.one_at_a_time`), so it is the person's, or `move` is False and it stays where it is. Which of the `fresh` ones is `window` is read from its corner, and the others that landed on
    `desktop` go to the desktop in front, where they were opened. When it cannot be told, all of them go there, because a
    window of the person's must never be hidden. Returns yabai's id of `window`, None when it could not be told."""
    from . import desktops   # noqa: PLC0415
    try:
        listed = [w for w in desktops.all_windows(env=env) or [] if w.get("id") in fresh]
        at = window_origin(window, app, env=env)
        mine = match_by_origin(at, listed, app) if at else None
        places = desktops.query("--spaces", env=env)
        front = next((s.get("uuid") for s in places if s.get("has-focus")), None)
        there = next((s["index"] for s in places if s.get("uuid") == desktop), None)
        if move and front and there is not None and front != desktop:
            for w in listed:
                if w["id"] != mine and w.get("space") == there:
                    desktops.move_window(w["id"], front, env=env)
        return mine
    except Exception:  # noqa: BLE001 - no yabai, or no answer
        return None


def _place(yabai: int, desktop: str, env: Mapping[str, str] | None = None) -> str:
    """Move a new window to its desktop: "success" | "failure" | "unknown". A window that could not be moved is still
    a window the caller can use, so this never raises."""
    from . import desktops   # noqa: PLC0415
    try:
        return desktops.move_window(yabai, desktop, env=env)[0]
    except Exception:  # noqa: BLE001 - yabai is not installed, or did not answer
        return "unknown"


def running(app: str = APP, *, env: Mapping[str, str] | None = None) -> bool | None:
    """Whether the browser runs; None when that could not be asked."""
    try:
        r = subprocess.run(["/usr/bin/pgrep", "-x", app], capture_output=True, text=True, timeout=10,
                           env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # pgrep answers 0 for found and 1 for not found, any other code means it could not look
    return r.returncode == 0 if r.returncode in (0, 1) else None


#: where the browser keeps its profiles, for continue_where_left_off
PROFILES_ROOT = Path("~/Library/Application Support/BraveSoftware/Brave-Browser")


def continue_where_left_off(root: Path | str = PROFILES_ROOT) -> list[str]:
    """Make the next start reopen the last session without asking, in every profile under `root`:
    "continue where you left off" on, and the last exit marked normal. After an unclean exit a
    Chromium browser asks "Restore pages?" whatever its startup setting, because the profile still
    says it crashed. Only while the browser is not running: it rewrites these preferences when it
    quits. Returns the profiles changed."""
    base = Path(root).expanduser()
    changed = []
    try:
        names = sorted(n.name for n in base.iterdir() if n.name == "Default" or n.name.startswith("Profile "))
    except OSError:
        return changed
    for n in names:
        path = base / n / "Preferences"
        try:
            prefs = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        prefs.setdefault("session", {})["restore_on_startup"] = 1
        prof = prefs.setdefault("profile", {})
        prof["exit_type"] = "Normal"
        prof["exited_cleanly"] = True
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(prefs))
        os.replace(tmp, path)
        changed.append(n)
    return changed


def startup_profile(root: Path | str | None = None) -> str | None:
    """The profile a start has to name so that the browser opens a window rather than its profile picker,
    or None when it needs none. A Chromium browser with more than one profile that last quit with no
    window open records no active profile, and then opens its picker ("Who's using ...?"), which restores
    no session and waits for a person. The profile named then is Default, the browser's first, when it
    has one, else the one used last. None too when the browser's `Local State` cannot be read."""
    try:
        state = json.loads((Path(PROFILES_ROOT if root is None else root).expanduser() / "Local State").read_text())
        prof = state["profile"]
        cache = prof.get("info_cache") or {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    if not isinstance(cache, dict) or len(cache) < 2 or prof.get("last_active_profiles"):
        return None
    if "Default" in cache:
        return "Default"
    last = prof.get("last_used")
    return last if last in cache else None


class Processes:
    """What restart touches, replaced by a fake in tests."""

    def __init__(self, app: str = APP, env: Mapping[str, str] | None = None, root: Path | str | None = None):
        self.app, self.env, self.root = app, env, root

    def pids(self) -> list[int]:
        try:
            r = subprocess.run(["/usr/bin/pgrep", "-x", self.app], capture_output=True, text=True,
                               timeout=10, env=self.env)
        except (OSError, subprocess.TimeoutExpired):
            return []
        return [int(x) for x in r.stdout.split() if x.isdigit()]

    def signal(self, pid: int, sig: int) -> None:
        os.kill(pid, sig)

    def alive(self, pid: int) -> bool:
        return process_alive(pid) is not False

    def open(self) -> bool:
        named = startup_profile(self.root)
        try:
            return subprocess.run(["/usr/bin/open", "-a", self.app, "--args", "--restore-last-session",
                                   *([f"--profile-directory={named}"] if named else [])],
                                  capture_output=True, timeout=30, env=self.env).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    def answers(self) -> bool:
        """The browser lists at least one tab. A browser that answers with no window at all is showing
        something that waits for a person (its profile picker, a first-run page), and has restored nothing."""
        return bool(list_tabs(self.app, timeout=20, env=self.env))

    def prepare(self) -> list[str]:
        return continue_where_left_off()

    def sleep(self, s: float) -> None:
        time.sleep(s)


def restart(app: str = APP, *, quit_wait: float = 60.0, answer_wait: float = 90.0,
            procs: Processes | None = None, env: Mapping[str, str] | None = None) -> tuple[str, dict]:
    """Restart a browser that stopped answering, with its windows and tabs.

    It is asked to quit (SIGTERM, which a Chromium browser takes as a normal quit that saves the
    session) and stopped with SIGKILL when it has not quit after `quit_wait` seconds. Then its
    profiles are set to continue where they left off (continue_where_left_off) and it is opened
    with --restore-last-session, and the restart counts once it answers a tab listing again. A
    browser stopped by force reopens the session it saved last, so the pages opened since then can
    be missing: compare the tabs before and after.

    Returns (outcome, detail): "success" or "failure", with "message" and "how" ("quit" or
    "stopped")."""
    import signal   # noqa: PLC0415
    p = procs or Processes(app, env)
    pids = p.pids()
    if len(pids) != 1:
        return "failure", {"message": f"expected one {app} process, found {len(pids)}; nothing was stopped"}
    pid = pids[0]
    p.signal(pid, signal.SIGTERM)
    how = "quit"
    waited = 0.0
    while p.alive(pid):
        if waited >= quit_wait:
            p.signal(pid, signal.SIGKILL)
            how = "stopped"
            for _ in range(40):
                if not p.alive(pid):
                    break
                p.sleep(0.25)
            else:
                return "failure", {"message": f"{app} did not stop", "how": how}
            break
        p.sleep(1)
        waited += 1
    p.prepare()
    if not p.open():
        return "failure", {"message": f"{app} {how}, and could not be opened again", "how": how}
    waited = 0.0
    while not p.answers():
        if waited >= answer_wait:
            return "failure", {"message": f"{app} opened again but showed no window within {answer_wait:.0f} s "
                                          f"(it did not answer, or it waits for a person on a page such as its "
                                          f"profile picker)", "how": how}
        p.sleep(3)
        waited += 3
    return "success", {"message": f"{app} {how} and reopened its last session", "how": how}


def start(app: str = APP, *, answer_wait: float = 90.0, procs: Processes | None = None,
          env: Mapping[str, str] | None = None) -> tuple[str, dict]:
    """Open a browser that is not running with its last session, and wait until it answers.

    For a browser that something else ended (a crash, a signal to every process of the user):
    nothing is stopped, so nothing can be lost, and a running browser is left as it is ("skipped").
    Its profiles are set to continue where they left off and it is opened with
    --restore-last-session, as restart does. Returns (outcome, detail): "success" once it answers a
    tab listing, "skipped" when it was running, "failure" when it could not be opened or did not
    answer within `answer_wait` seconds; detail carries "message"."""
    p = procs or Processes(app, env)
    if p.pids():
        return "skipped", {"message": f"{app} is running; nothing was started"}
    p.prepare()
    if not p.open():
        return "failure", {"message": f"{app} could not be opened"}
    waited = 0.0
    while not p.answers():
        if waited >= answer_wait:
            return "failure", {"message": f"{app} opened but showed no window within {answer_wait:.0f} s (it did "
                                          f"not answer, or it waits for a person on a page such as its profile "
                                          f"picker)"}
        p.sleep(3)
        waited += 3
    return "success", {"message": f"{app} was not running, and it reopened its last session"}


def tabs(app: str = APP, *, timeout: float = 30, env: Mapping[str, str] | None = None) -> list[dict] | None:
    """Every tab. [] when the browser is not running, which is known: nothing is open. None when it
    runs and could not be asked, which is unknown, never "no tabs"."""
    up = running(app, env=env)
    if up is None:
        return None
    if not up:
        return []
    return list_tabs(app, timeout=timeout, env=env)


#: how many times close_tab reads the tabs back, and the pause between reads (the browser may list a
#: tab it was just told to close for a moment, most often when it was the window's last one)
CLOSE_READS, CLOSE_GAP = 4, 0.5


def close_window(window: str, app: str = APP, *, timeout: float | None = None,
                 env: Mapping[str, str] | None = None) -> bool | None:
    """Close a window: its other tabs first, one by one, then the window. True when the browser no longer
    lists it, False when it still does, None when its windows could not be read. What `births` wrote about the
    window goes with it, and says "over" when the window is still there, so that a later try can close it.

    A browser profile can ask "Close all tabs?" before it closes a window of several tabs (a new Brave
    profile does), and while that question is up the window stays, though the close was answered with no
    error. Closing the tabs under that question ended the whole browser, every window with it (measured
    with Brave). Closing one tab never asks, so the window is down to one tab before it is closed."""
    if not str(window).isdigit():
        return False
    wait = CLOSE_GRACE if timeout is None else timeout
    rc, out = osa(f'tell application "{app}" to get id of tabs of (first window whose id is {window})', wait, env=env)
    ids = [t.strip() for t in out.split(",") if t.strip().isdigit()] if rc == 0 else []
    for tab in ids[1:]:
        osa(f'tell application "{app}" to close (tab id {tab} of window id {window})', wait, env=env)
    osa(f'tell application "{app}" to close (first window whose id is {window})', wait, env=env)
    after = _read_window_ids(app, env=env)
    if after is not None and str(window) not in after:
        births.forget(window)
        return True
    births.change(window, lasts="over")          # the next `births.close_left` closes it
    return None if after is None else False


def close_tab(window: str, tab: str, app: str = APP, *, env: Mapping[str, str] | None = None,
              reads: int = CLOSE_READS, gap: float = CLOSE_GAP, sleep=time.sleep) -> str:
    """Close one tab by its id: "success" | "failure" | "unknown". Gone on a re-read is the only
    success, and a re-read that could not be taken is unknown. The tabs are read back up to `reads`
    times, `gap` seconds apart, before a tab still listed counts as a failure. A window goes away by
    itself when its last tab closes; `close_window` closes a whole window."""
    if not (str(window).isdigit() and str(tab).isdigit()):
        return "failure"
    osa(f'tell application "{app}" to close (tab id {tab} of window id {window})', 10, env=env)
    for i in range(max(1, reads)):
        if i:
            sleep(gap)
        after = tabs(app, env=env)
        if after is None:
            return "unknown"
        if not any(t["tab"] == str(tab) for t in after):
            return "success"
    return "failure"


def active_tab(window: str, app: str = APP, *, env: Mapping[str, str] | None = None) -> str | None:
    """The id of a window's active tab, or None."""
    if not str(window).isdigit():
        return None
    rc, out = osa(f'tell application "{app}" to return (id of active tab of window id {window}) as text',
                  10, env=env)
    return out if rc == 0 and out.isdigit() else None


def front_window(app: str = APP, *, env: Mapping[str, str] | None = None) -> str | None:
    """The id of the browser's front window; None when it does not run or did not answer."""
    if not running(app, env=env):
        return None
    rc, out = osa(f'tell application "{app}" to return (id of window 1) as text', 10, env=env)
    return out if rc == 0 and out.isdigit() else None


def bring_forward(window: str, app: str = APP, *, hold: float = 0.5,
                  env: Mapping[str, str] | None = None) -> bool:
    """Make `window` the browser's last active window, the one a link clicked in another app opens
    in. Setting the window's index alone reorders the windows but is not what the browser counts as
    last active; the browser also has to come to the front, for about half a second (`hold`). Hand
    focus back to the app the person was in afterwards (claude_human.screenshot.activate). Nothing
    of this registers on a locked screen. True when the browser then reports `window` in front."""
    if not str(window).isdigit():
        return False
    osa(f'tell application "{app}" to set index of window id {int(window)} to 1\n'
        f'tell application "{app}" to activate', 10, env=env)
    time.sleep(hold)
    return front_window(app, env=env) == str(window)


def window_origin(window: str, app: str = APP, *,
                  env: Mapping[str, str] | None = None) -> tuple[float, float] | None:
    """A window's top-left corner, as the browser reports its bounds."""
    if not str(window).isdigit():
        return None
    rc, out = osa(f'tell application "{app}" to get bounds of window id {window}', 10, env=env)
    try:
        x, y, *_ = [float(v) for v in out.split(",")]
        return x, y
    except ValueError:
        return None


def window_name(window: str, app: str = APP, *, env: Mapping[str, str] | None = None) -> str | None:
    """The browser's name for its window (its active tab's title); yabai shows "<name> - Brave", and
    "<name> - Brave - <profile>" when the browser has more than one profile."""
    if not str(window).isdigit():
        return None
    rc, out = osa(f'tell application "{app}" to get name of window id {window}', 10, env=env)
    return out if rc == 0 else None


def _titled(title: str, name: str) -> bool:
    """Pure. Whether a listed window title is the browser's window `name`. A browser with more than one profile
    adds the profile's name at the end ("<name> - Brave - <profile>"). A name of 12 letters or more also counts
    by its beginning, since a listing can cut a long title."""
    if title in (name, f"{name} - Brave") or (len(name) >= 12 and title.startswith(name[:40])):
        return True
    start, mark, profile = title.rpartition(" - Brave - ")
    # a page can carry these words in its own title, and then its window ends with "- Brave" after them
    return bool(mark) and start == name and bool(profile.strip()) and not profile.endswith(" - Brave")


def match_by_origin(origin: tuple[float, float], yabai_windows: list[dict], app: str = APP,
                    name: str | None = None) -> int | None:
    """Pure. The one yabai window of `app` at that corner, or None. When several share the corner
    (every window filled to the screen does), the window's own name tells them apart: yabai titles a
    Brave window "<name> - Brave", with the profile's name after it when the browser has several (_titled).
    Still several, or none: None, never a guess."""
    hits = [w for w in yabai_windows if w.get("app") == app
            and round(w["frame"]["x"]) == round(origin[0])
            and round(w["frame"]["y"]) == round(origin[1])]
    if len(hits) > 1 and name:
        hits = [w for w in hits if _titled(w.get("title") or "", name)]
    return hits[0]["id"] if len(hits) == 1 else None


def join_by_origin(items: list[dict], yabai_windows: list[dict], app: str = APP) -> dict[int, dict]:
    """Pure. {yabai id: item} for an app's own window list (each item has "origin" and "name"),
    joined to yabai's windows of that app by corner, then name, then elimination. yabai knows a
    window's title only while its desktop is showing, so two windows at one corner on hidden
    desktops cannot be told apart by name; once every other window is joined, a corner left with
    exactly one of each is that pair. Anything else stays unjoined."""
    joined: dict[int, dict] = {}
    left = []
    for it in items:
        wid = match_by_origin(it["origin"], yabai_windows, app, it.get("name"))
        if wid is not None and wid not in joined:
            joined[wid] = it
        else:
            left.append(it)
    free = [w for w in yabai_windows if w.get("app") == app and w.get("id") not in joined]

    def corner(xy) -> tuple[int, int]:
        return round(xy[0]), round(xy[1])
    for c in {corner(it["origin"]) for it in left}:
        mine = [it for it in left if corner(it["origin"]) == c]
        theirs = [w for w in free if corner((w["frame"]["x"], w["frame"]["y"])) == c]
        if len(mine) == 1 and len(theirs) == 1:
            joined[theirs[0]["id"]] = mine[0]
    return joined


def default_key(*, env: Mapping[str, str] | None = None) -> str | None:
    """The tmux session this runs in, which names the caller; None outside tmux."""
    if not (env if env is not None else os.environ).get("TMUX"):
        return None
    try:
        r = subprocess.run(["tmux", "display-message", "-p", "#S"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    name = r.stdout.strip()
    return name if name and all(ch.isalnum() or ch in "-_." for ch in name) else None


def kept(key: str, *, state: Path = STATE, open_ids: set[str] | None = None, app: str = APP,
         profile: str | None = None) -> dict | None:
    """The window `key` kept last time, while the browser still has it: {"window", "yabai"} or None.
    A record whose window the browser no longer lists is removed, so it never names a closed
    window. When the window list cannot be read, the record stays. A window kept in another profile
    than `profile` is not given (its record stays), because its pages would carry the other profile's
    sign-ins."""
    path = state / f"{key}.json"
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if got.get("profile") != profile:
        return None
    ids = _read_window_ids(app) if open_ids is None else open_ids
    if ids is None:
        return None
    if str(got.get("window")) in ids:
        return got
    path.unlink(missing_ok=True)
    return None


def keep(key: str, window: str, yabai: int | None, *, state: Path = STATE, profile: str | None = None) -> None:
    state.mkdir(parents=True, exist_ok=True)
    tmp = state / f"{key}.json.tmp"
    tmp.write_text(json.dumps({"window": window, "yabai": yabai, **({"profile": profile} if profile else {})}))
    os.replace(tmp, state / f"{key}.json")


#: the most JavaScript one AppleScript call carries. A longer script (or a file for `upload`) is
#: sent in parts of at most this many characters, each checked as it lands, and put together in
#: the page. One call of this size takes about half a second
CHUNK = 4_000_000
#: the largest file `upload` sends unless the caller says otherwise
MAX_UPLOAD = 25 * 1024 * 1024
#: where sent text waits in the page until it is used
INBOX = "__claude_in"
#: CRC-32 of a string's UTF-16 code units, in the page (the same as zlib.crc32 of its UTF-16LE bytes)
_CRC_JS = ("function(s){var t=window.__claude_crc;if(!t){t=[];for(var n=0;n<256;n++){var c=n;"
           "for(var k=0;k<8;k++)c=c&1?0xEDB88320^(c>>>1):c>>>1;t[n]=c>>>0;}window.__claude_crc=t;}"
           "var c=0xFFFFFFFF;for(var i=0;i<s.length;i++){var u=s.charCodeAt(i);"
           "c=t[(c^u)&255]^(c>>>8);c=t[(c^(u>>>8))&255]^(c>>>8);}return ((c^0xFFFFFFFF)>>>0);}")


def _escape(code: str) -> str:
    return code.replace("\\", "\\\\").replace('"', '\\"')


def _target(window: str, tab: str | None) -> str:
    """The AppleScript for the tab a script runs in: the window's active tab, or one tab by its id."""
    if tab:
        return f"(tab id {tab} of window id {window})"
    return f"active tab of (first window whose id is {window})"


def _js_once(window: str, code: str, app: str, tab: str | None = None) -> str:
    rc, out = osa(f'tell application "{app}" to execute {_target(window, tab)} javascript "{_escape(code)}"')
    if rc == -1:
        raise NoAnswer(f"{app} did not answer the script in the time left")
    if rc != 0:
        if SCRIPTING_OFF_TEXT in out:
            raise ScriptingOff(f"{app} runs no script in this window: \"Allow JavaScript from Apple Events\" "
                               f"(View, Developer) is off for the window's profile. It is a setting of each "
                               f"profile, and a new profile starts with it off")
        raise RuntimeError(out or f"{app} refused the script and gave no reason (osascript exit {rc})")
    return out


def _units(text: str) -> bytes:
    return text.encode("utf-16-le", "surrogatepass")


def _parts(text: str, chunk: int) -> list[str]:
    """Pure. `text` cut into parts whose escaped JSON literal is at most `chunk` characters."""
    out, i = [], 0
    while i < len(text):
        n = chunk
        while True:
            part = text[i:i + n]
            if len(_escape(json.dumps(part))) <= chunk or n == 1:
                break
            n = max(1, n // 2)
        out.append(part)
        i += len(part)
    return out


def _short(out: str) -> str:
    """An error text with any long run that could be sent data cut out, so no part of a file or a
    script reaches an exception or a log."""
    return re.sub(r'[A-Za-z0-9+/=\\"]{40,}', "...", out)[:300]


def send(window: str, text: str, app: str = APP, *, chunk: int = CHUNK, tab: str | None = None) -> str:
    """Put `text` into the page in parts, each small enough for one AppleScript call, and return
    the key it waits under: `window.__claude_in[key]`. Each part's arrival is checked by the length
    the page then holds, and the whole by its CRC-32, so a part that is lost, repeated or put in the
    wrong place raises RuntimeError rather than leaving a different text in the page. The caller
    uses the text and deletes it; a page that navigates away loses it."""
    import secrets   # noqa: PLC0415
    import zlib   # noqa: PLC0415
    key = secrets.token_hex(6)
    slot = f'window.{INBOX}["{key}"]'
    parts = _parts(text, chunk)
    _js_once(window, f'(window.{INBOX}=window.{INBOX}||{{}})["{key}"]="";"0"', app, tab)
    held = 0
    try:
        for i, part in enumerate(parts):
            held += len(_units(part)) // 2
            try:
                got = _js_once(window, f"{slot}+={json.dumps(part)};String({slot}.length)", app, tab)
            except ScriptingOff:
                raise
            except RuntimeError as e:
                raise RuntimeError(f"part {i + 1} of {len(parts)} did not reach the page: "
                                   f"{_short(str(e))}") from None
            if got != str(held):
                raise RuntimeError(f"part {i + 1} of {len(parts)} did not arrive whole: the page holds "
                                   f"{_short(got)} characters, {held} were sent")
        want = zlib.crc32(_units(text))
        got = _js_once(window, f"String(({_CRC_JS})({slot}))", app, tab)
        if got != str(want):
            raise RuntimeError(f"the {len(parts)} parts arrived but differ from what was sent "
                               f"(CRC-32 {_short(got)} in the page, {want} sent)")
    except BaseException:
        drop(window, key, app, tab=tab)
        raise
    return key


def drop(window: str, key: str, app: str = APP, *, tab: str | None = None) -> None:
    """Delete what `send` left in the page under `key`. Never raises."""
    try:
        _js_once(window, f'window.{INBOX}&&delete window.{INBOX}["{key}"];"ok"', app, tab)
    except RuntimeError:
        pass


def js_in(window: str, code: str, app: str = APP, *, chunk: int = CHUNK, tab: str | None = None) -> str:
    """Run `code` in the active tab of `window` (or in the tab whose id is `tab`, active or not) and
    return the value of its last expression, as text. A script longer than one AppleScript call can
    carry is sent in parts (`send`), checked, and then run with an indirect eval, which gives it the
    same global scope and the same result.

    The script runs in the browser's isolated world for AppleScript: it shares the page's DOM but
    not its JavaScript. The page's own functions and libraries are not visible from it; reach them
    by adding a `<script>` element to the page."""
    if len(_escape(code)) <= chunk:
        return _js_once(window, code, app, tab)
    key = send(window, code, app, chunk=chunk, tab=tab)
    return _js_once(window, f'(function(k){{var s=window.{INBOX}[k];delete window.{INBOX}[k];'
                            f'return (0,eval)(s);}})("{key}")', app, tab)


def _settled(read, *, settle: float, timeout: float, step: float = 0.5, clock=None, sleep=None) -> str:
    """The value `read()` gives once it is not empty and has stayed the same for `settle` seconds.
    TimeoutError after `timeout` seconds, naming the last value."""
    clock, sleep = clock or time.monotonic, sleep or time.sleep
    end = clock() + timeout
    last, since = None, clock()
    while True:
        now = read()
        if now != last:
            last, since = now, clock()
        elif now and clock() - since >= settle:
            return now
        if clock() > end:
            raise TimeoutError(f"the upload did not settle within {timeout:.0f} s "
                               f"(last value {_short(last or '')!r})")
        sleep(step)


def upload(window: str, selector: str, paths, *, app: str = APP, done: str | None = None,
           settle: float = 4.0, timeout: float = 120, max_bytes: int = MAX_UPLOAD,
           names: list[str] | None = None, types: list[str] | None = None,
           chunk: int = CHUNK) -> dict:
    """Put one file or several into the page's file input, as if the person had chosen them.

    `selector` is a CSS selector for an `<input type=file>` in the active tab of `window`. `paths`
    is one path or a list. Each file is sent into the page in checked parts (`send`), becomes a
    File there (named `names[i]` or the file's own name, of type `types[i]` or the type its
    extension suggests), and the files are set on the input together through a DataTransfer. Then
    the input fires `input` and `change`, as it does for a person's choice, and the page's own
    upload starts.

    `done` is a JavaScript expression the page fills when its upload has finished (a file name
    field, an uploaded-list entry). When given, this waits until its value is not empty and has
    stayed the same for `settle` seconds: some pages upload more than once per change. TimeoutError
    after `timeout` seconds.

    Refused with ValueError before anything is sent: a missing file, a file larger than
    `max_bytes`, several files for an input without `multiple`, a selector that names no file input
    or a disabled one. File contents are never logged and never put in an error.

    Returns {"files": [names], "bytes": [sizes], "done": the settled value or None}."""
    import base64   # noqa: PLC0415
    import mimetypes   # noqa: PLC0415
    files = [Path(paths)] if isinstance(paths, (str, os.PathLike)) else [Path(p) for p in paths]
    if not files:
        raise ValueError("no file to upload")
    names = list(names) if names else [f.name for f in files]
    types = list(types) if types else [mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                                       for f in files]
    if len(names) != len(files) or len(types) != len(files):
        raise ValueError("give one name and one type per file")
    sizes = []
    for f in files:
        if not f.is_file():
            raise ValueError(f"{f} is not a file")
        size = f.stat().st_size
        if size > max_bytes:
            raise ValueError(f"{f.name} is {size} bytes, over the {max_bytes}-byte limit; pass a larger "
                             f"max_bytes if the page takes it")
        sizes.append(size)
    sel = json.dumps(selector)
    state = _js_once(window, f"(function(){{var e=document.querySelector({sel});"
                             "if(!e)return 'missing';if(e.tagName!=='INPUT'||e.type!=='file')return 'not-file';"
                             "if(e.disabled)return 'disabled';return e.multiple?'multiple':'single';})()", app)
    why = {"missing": f"no element matches {selector!r}",
           "not-file": f"{selector!r} is not an <input type=file>",
           "disabled": f"the file input {selector!r} is disabled"}.get(state)
    if why:
        raise ValueError(why)
    if state != "multiple" and len(files) > 1:
        raise ValueError(f"the file input {selector!r} takes one file (it has no multiple attribute), "
                         f"{len(files)} were given")
    if state not in ("single", "multiple"):
        raise RuntimeError(f"could not read the file input: {_short(state)}")
    keys: list[str] = []
    try:
        for f in files:
            keys.append(send(window, base64.b64encode(f.read_bytes()).decode("ascii"), app, chunk=chunk))
        spec = json.dumps([{"key": k, "name": n, "type": t} for k, n, t in zip(keys, names, types)])
        got = _js_once(window, f"(function(sel,spec){{var e=document.querySelector(sel);"
                               "if(!e||e.type!=='file')return 'missing';var dt=new DataTransfer();"
                               f"spec.forEach(function(s){{var raw=atob(window.{INBOX}[s.key]);"
                               "var b=new Uint8Array(raw.length);for(var i=0;i<raw.length;i++)b[i]=raw.charCodeAt(i);"
                               "dt.items.add(new File([b],s.name,{type:s.type}));});"
                               "e.files=dt.files;e.dispatchEvent(new Event('input',{bubbles:true}));"
                               "e.dispatchEvent(new Event('change',{bubbles:true}));"
                               f"return String(e.files.length);}})({sel},{spec})", app)
    finally:
        for k in keys:
            drop(window, k, app)
    if got != str(len(files)):
        raise RuntimeError(f"the files were sent but the input holds {_short(got)} of {len(files)}")
    value = None
    if done:
        probe = (f"(function(){{var v=({done});return v===undefined||v===null||v===false?'':String(v);}})()")
        value = _settled(lambda: _js_once(window, probe, app), settle=settle, timeout=timeout)
    return {"files": names, "bytes": sizes, "done": value}


def run(url: str, code: str, *, wait_for: str = READY, timeout: float = 40, keep_open: bool = False,
        window: str | None = None, key: str | None = None, app: str = APP,
        state: Path = STATE, blocker=None, profile: str | None = None, new_profile: bool = False) -> dict:
    """Run `code` on `url` in a window of the browser. Returns {"result", "window", "yabai",
    "reused", "ended"}, where "ended" is True when this run closed a window a kept run had made, None when it
    was to close it and the browser did not say that it is gone, and False when there was none to
    close. The script may be async: it assigns its answer to window.__claude_r (a string); when it
    does not, the value of its last expression is the result. A window this opened is closed unless
    `keep_open`. One passed as `window` is closed at the end of a run that succeeds, without `keep_open`,
    only when a kept run made it (the last step of a flow of several), and its record goes with it; any
    other window passed in is never closed. Raises TimeoutError when the page or the
    script does not answer in `timeout` seconds.

    A window that is reused keeps its previous page until the new one arrives, so the run first
    waits for the window's own document to change (`address`), and only then checks `wait_for`.
    Without that the condition is answered by the page that was already there, and the script reads
    it instead of the page that was asked for.

    `wait_for` is a condition on the page, checked BEFORE the script runs (the default waits for the
    page to finish loading). The script's answer is waited for by itself. So a `wait_for` that names
    window.__claude_r can never hold, since only the script sets it: that is refused with ValueError
    rather than left to time out. Wait for something on the page instead, such as
    `document.querySelector(".comments")`.

    A macOS prompt that holds every Apple Event (a consent prompt, `blocked_by`) raises Blocked at
    once, before a window is opened, and in either wait when it appears during the run: behind one,
    each AppleScript call waits out its own timeout and the run went on for minutes. `blocker`
    stands in for `blocked_by` in a test.

    `timeout` holds for the whole run, opening the window included: every AppleScript call is cut to
    the time left. Only closing the window may take up to CLOSE_GRACE seconds more, and asking the
    page where it is, for the message of a run whose time is over, up to LOOK_GRACE.

    A run that fails says what it saw. TimeoutError names what was waited for (a window, the page to
    change, `wait_for`, the script to come back, the script's answer) and how many calls the page
    answered. RuntimeError says that the script threw, with its message, and PageLeft (a RuntimeError)
    that the page was replaced before the script had answered.

    `profile` (a folder name from `profiles`) opens the window in that profile, and a kept window is
    reused only by a run in the same profile. A profile the browser does not have is refused with
    ValueError unless `new_profile`, which makes it. It cannot be combined with `window`, whose
    profile this cannot read."""
    if profile is not None:
        if window is not None:
            raise ValueError("profile picks the profile of a window this run opens, and a window passed in "
                             "already has its own; pass one or the other")
        check_profile(profile, create=new_profile)
    if RESULT in (wait_for or ""):
        raise ValueError(f"wait_for is checked before the script runs, and only the script sets "
                         f"window.{RESULT}, so {wait_for!r} can never hold. Leave wait_for out (the "
                         f"answer is waited for by itself) or wait for something on the page")
    _refuse_if_blocked(blocker)
    global _deadline
    outer, _deadline = _deadline, time.monotonic() + timeout
    try:
        return _run_within(url, code, wait_for, timeout, keep_open, window, key, app, state, blocker, profile)
    finally:
        _deadline = outer


def address(window: str, app: str = APP) -> str | None:
    """The address of the document in the window's active tab, or None when it cannot be read.

    Read from the page and not from the tab. A tab reports the address it was last sent to as soon
    as it is sent, while the document behind it is still the previous one, so the tab cannot say
    whether a page has actually changed. A page the browser does not let a script into, such as its
    own settings, answers nothing, and None says so rather than guessing."""
    try:
        return js_in(window, "location.href", app)
    except ScriptingOff:
        raise
    except RuntimeError:
        return None


#: where run leaves a mark in the document a window holds before it is sent to another address
DOC_MARK = "__claude_doc"


def _mark_document(window: str, app: str) -> str | None:
    """Leave a mark in the document the window holds now and return it, or None when the page lets
    no script in. A new document starts without it, whatever its address."""
    import secrets   # noqa: PLC0415
    mark = secrets.token_hex(8)
    try:
        return mark if js_in(window, f'window.{DOC_MARK} = "{mark}"', app) == mark else None
    except ScriptingOff:
        raise
    except RuntimeError:
        return None


def _still_marked(window: str, app: str, mark: str) -> bool | None:
    """Whether the window still holds the document `mark` was left in, or None when it cannot be read."""
    try:
        return js_in(window, f'window.{DOC_MARK} === "{mark}"', app) == "true"
    except ScriptingOff:
        raise
    except RuntimeError:
        return None


def _await_new_document(window: str, app: str, before: str | None, url: str, blocker,
                        timeout: float, pause: float = 0.25, mark: str | None = None) -> None:
    """Wait until the window holds a document other than the one it held before.

    Without this, a window that is reused runs the script against the page it already had. The
    address is set, the caller's condition is checked at once, and the previous document is still
    there and still complete, so the condition holds and the script reads the wrong page. Any
    address other than the one before means the document has changed, which also covers a redirect,
    where the page that answers is not the one that was asked for.

    Nothing is waited for when the previous address could not be read.

    A window that already holds the address being asked for loads it again (measured in a real window,
    with and without a fragment), so the old document stands there for a moment and answers the
    caller's condition. Its address will not change, so there only the mark tells the two apart, and
    without a mark nothing is waited for.

    An address alone cannot tell a new document from the old one when the site sends the new page
    back to the address the window held, as a site that adds a slash does (asked for
    /messages?mode=user, landed on /messages/?mode=user, which the window already showed). The
    wait then ran out, and said Brave had not answered. So the old document carries `mark`
    (`_mark_document`), and a document without it is new at any address."""
    if before is None or (before == url and mark is None):
        return
    calls = _Calls(window, app)
    while True:
        try:
            now = calls.ask("location.href")
        except ScriptingOff:
            raise
        except RuntimeError:
            now = None
        if now is None:
            _refuse_if_blocked(blocker)        # a prompt holds every call; do not poll behind one
        elif now != before:
            return
        elif mark is not None and _still_marked(window, app, mark) is False:
            return
        if time.monotonic() >= _deadline:
            _ran_out(blocker, f"the window to {'load' if before == url else 'leave'} {_no_query(before)}{' again' if before == url else ''}", timeout, calls)
        time.sleep(pause)


#: how long a run whose time is over may still ask the page where it is, for its message
LOOK_GRACE = 5.0


def _no_query(url: str) -> str:
    """Pure. An address without its query and fragment, which can hold a key and are in no message."""
    return re.split(r"[?#]", url, maxsplit=1)[0][:200]


class _Calls:
    """The calls one wait makes to a page, counted, so that a wait that runs out can say what it saw
    instead of guessing whose fault it was."""

    def __init__(self, window: str, app: str, tab: str | None = None):
        self.window, self.app, self.on = window, app, ({"tab": tab} if tab else {})
        self.made = self.answered = 0
        self.error: str | None = None          # the last error the browser gave as an answer

    def ask(self, code: str) -> str:
        self.made += 1
        try:
            out = js_in(self.window, code, self.app, **self.on)
        except NoAnswer:
            raise
        except RuntimeError as e:
            self.error = str(e)
            raise
        self.answered += 1
        return out

    def where(self) -> str | None:
        """Where the page is now, without the query, or None when it does not say within LOOK_GRACE."""
        global _deadline
        held, _deadline = _deadline, time.monotonic() + LOOK_GRACE
        try:
            return _no_query(js_in(self.window, "location.href", self.app, **self.on)) or None
        except RuntimeError:
            return None
        finally:
            _deadline = held

    def saw(self) -> str:
        """What this wait saw, for a message."""
        if self.answered:
            at = self.where()
            return (f"The page answered {self.answered} of {self.made} calls, so the browser works and what was "
                    f"waited for did not come" + (f". The page is {at} now" if at else ""))
        if self.error:
            return f"The browser refused the calls, and its last error was: {_short(self.error)}"
        return (f"The browser answered none of {self.made} call{'s' if self.made != 1 else ''}, so what the page "
                f"shows is not known")


def _ran_out(blocker, what: str, timeout: float, calls: "_Calls | None" = None) -> None:
    """Raise Blocked when a prompt is on screen, else TimeoutError naming `what` was waited for and
    what the wait saw (`_Calls.saw`)."""
    _refuse_if_blocked(blocker)
    raise TimeoutError(f"timed out after {timeout:g} s waiting for {what}" + (f". {calls.saw()}" if calls else ""))


def _refuse_if_gone(window: str, app: str) -> None:
    """RuntimeError when the browser lists its windows and `window` is not one of them. A window id
    the browser does not know makes every call fail, and a run that took those failures for a page
    still loading waited out its whole timeout and named the page's condition instead."""
    ids = _read_window_ids(app)
    if ids is not None and str(window) not in ids:
        raise RuntimeError(f"{app} has no window {window}. Pass the browser's own window id (the WINDOW "
                           f"line of a --keep-open run, or a window from brave.list_tabs()), never a "
                           f"window manager's id. A window that did exist was closed by a run with --window "
                           f"and no --keep-open, which is the last step of its flow, or by the person")


#: how long closing the run's own window may take after its time ran out
CLOSE_GRACE = 5.0


def _record_of(window: str, state: Path) -> Path | None:
    """The record file of the kept run that made `window`, or None when no kept run did."""
    try:
        files = sorted(state.glob("*.json"))
    except OSError:
        return None
    for f in files:
        try:
            if str(json.loads(f.read_text()).get("window")) == str(window):
                return f
        except (OSError, ValueError, AttributeError):
            continue
    return None


def _run_within(url, code, wait_for, timeout, keep_open, window, key, app, state, blocker, profile=None) -> dict:
    """`run`'s body, under its deadline."""
    global _deadline
    owned, yid, reused = window is None, None, False
    given = window is not None
    # a window a kept run made, given back with `window` and no keep_open, is that flow's last step:
    # it is closed at the end, and its record goes with it. A window the caller did not get from a kept
    # run is never closed, whatever opened it.
    ending = _record_of(window, state) if (given and not keep_open) else None
    ok = False
    if given and births.still_left(window):
        births.change(window, lasts="kept")          # this run works in it, so nobody may close it meanwhile
    if owned:
        mine = kept(key, state=state, app=app, profile=profile) if (keep_open and key) else None
        if mine:
            window, yid, owned, reused = str(mine["window"]), mine.get("yabai"), False, True
            births.change(window, lasts="kept")      # a run could not close it once, and now it is wanted again
        else:
            window, yid = new_window(app, profile=profile, lasts="process")
            if window is None:
                if time.monotonic() >= _deadline:
                    _ran_out(blocker, "a new browser window", timeout)
                raise RuntimeError("could not identify the new browser window")
            if keep_open and key:
                keep(key, window, yid, state=state, profile=profile)
    try:
        if url != "-":
            before = address(window, app)
            if before is None:
                # the page answered nothing: a prompt holding every call, or a window id the browser
                # does not know, is worth ending the run for, and cheaper to find out now
                _refuse_if_blocked(blocker)
                if given:
                    _refuse_if_gone(window, app)
            mark = _mark_document(window, app) if before is not None else None
            osa(f'tell application "{app}" to set URL of active tab of (first window whose id is '
                f'{window}) to "{_quoted(url)}"')
            _await_new_document(window, app, before, url, blocker, timeout, mark=mark)
        calls, checked = _Calls(window, app), False
        while True:
            try:
                if calls.ask(f"!!({wait_for})") == "true":
                    break
            except ScriptingOff:
                raise
            except RuntimeError:
                _refuse_if_blocked(blocker)
                if given and not checked:
                    _refuse_if_gone(window, app)
                    checked = True
            if time.monotonic() >= _deadline:
                _ran_out(blocker, f"the page to hold {wait_for!r} (the script has not run)", timeout, calls)
            time.sleep(0.5)
        result = _answer(window, code, app, blocker, timeout)
        ok = True
        out = {"result": result, "window": window, "yabai": yid, "reused": reused, "ended": None if ending else False}
        return out                              # "ended" is filled below, once the browser has said so
    finally:
        # a window this run opened to keep is worth nothing to anybody when the run failed and no key leads back to it
        if owned and keep_open and (ok or key):
            births.change(window, lasts="kept")
        elif owned or (ending and ok):
            births.change(window, lasts="over")
            # behind a prompt the close would only wait out its own timeout too; past the deadline it
            # gets CLOSE_GRACE seconds of its own
            if not (blocker or blocked_by)():
                _deadline = None
                gone = close_window(window, app)
                if ending and ok:
                    out["ended"] = gone or None
                if ending:
                    ending.unlink(missing_ok=True)


#: what the page answers, followed by the parser's message, for a script that does not parse
UNPARSED = "__claude_unparsed__"

#: added to the parser's message when a script parses as a function body and not as a script
AS_BODY_ONLY = "it parses as a function body but not as a script, and a top-level return is the usual cause"


#: what the page answers at once for a script that awaits, whose own answer arrives later, and what
#: the answer begins with when the awaiting script threw
ASYNC = "__claude_async__"
ASYNC_ERROR = "__claude_async_error__"
#: what the page answers, followed by the value, for a script that had set window.__claude_r when it ended
ANSWER = "__claude_answer__"
#: the mark a run leaves in the document its script runs in, and what a document without it answers
RUN_MARK = "__claude_run"
LEFT = "__claude_left__"


#: in `scoped`: forget the last run's answer and mark the document as this run's. After the parse, so
#: a script that does not parse leaves the page as it was
BEGIN = 'window.__claude_r=undefined;window.' + RUN_MARK + '=1;'
#: in `scoped`: a throw becomes the answer, unless the script had given one
FAILED = ('var failed=function(x){if(window.__claude_r===undefined)'
          'window.__claude_r="' + ASYNC_ERROR + '"+(x&&x.message?x.message:String(x));};')


def scoped(code: str) -> str:
    """Pure. The script that runs `code` in the page: it is parsed first and, when it parses, run
    with an indirect eval, which keeps the global scope and gives the value of its last expression.

    The browser never answers a script it cannot parse, so a syntax error used to be waited for
    until the whole timeout ran out and then reported with no words at all. Now the page answers
    UNPARSED and the parser's message at once. A tab keeps the scripts' isolated world from one
    run to the next, so a top-level `const` or `let` stayed behind, and the next script in the same
    tab that declared the same name did not parse ("Identifier 't' has already been declared").
    An indirect eval keeps such declarations to the run that made them, while `var` and
    `function` declarations still land on the global object as before. A value meant for a later
    script still goes on `window`.

    Two readers answer "does this parse", and they must agree. `new Function` reads the script as a
    function body and the eval that runs it reads it as a script, and the two differ on a
    top-level `return`, which a function body allows. So the script is also parsed as a script
    inside a block that never runs (`if(0){...}`), and one that passes the first reading and fails
    the second comes back as UNPARSED with AS_BODY_ONLY. `new Function` stays first because it
    reads the body on its own, so a stray closing brace cannot end that block early and run what
    follows it. A SyntaxError a running script throws itself, such as one from JSON.parse, is
    not a parse failure. It is a throw like any other. A script that starts with "use strict"
    loses that directive inside the block, but the first reading keeps it (a function body has a
    directive prologue too), so a syntax error only strict mode has (`delete x`) is still refused
    there.

    A script that awaits (`await` at its top level, which a script cannot hold) runs as the body of
    an async function, so one run can type, wait and read back. Only a script that does not parse
    as a script and does parse as an async function body takes this path, and `await` must be in
    its text, so every script that ran before runs as it did, and one with a top-level `return`
    and no `await` is still refused. The page answers ASYNC at once, and the script's answer is
    what it returns, or what it set as window.__claude_r (a script that names window.__claude_r
    and returns nothing leaves the answer to itself). `var` and `function` declarations stay
    inside the body here. A throw ends the wait with ASYNC_ERROR and its message. A script whose
    only `await` is written as a call, `await (x)`, reads as a call of a function named await, which a
    script may hold, so it is not an awaiting script. Write `await x`, or `return await (x)`.

    A script that throws answers ASYNC, with the throw waiting as ASYNC_ERROR and its message, since
    the browser itself gives a throw no words ("missing value", which read as the script's result).
    The same holds for a promise the script ends with, such as `(async () => {...})()`, when it is
    rejected before an answer was set. What a script had already set as window.__claude_r stands, and
    the page answers it at once (ANSWER), so a page that moves on right after does not lose it."""
    return ('(function(s){try{new Function(s);}catch(e){'
            'var AF=null;if(/\\bawait\\b/.test(s)){try{AF=(async function(){}).constructor;new AF(s);}'
            'catch(e2){AF=null;}}'
            'if(!AF)return "' + UNPARSED + '"+e;'
            + FAILED + BEGIN +
            '(async function(){try{var v=await (new AF(s))();'
            'if(window.__claude_r===undefined&&(v!==undefined||s.indexOf("__claude_r")<0))'
            'window.__claude_r=v===undefined?"":String(v);}'
            'catch(x){if(window.__claude_r!=="__REFUSED__")window.__claude_r=undefined;failed(x);}})();'
            'return "' + ASYNC + '";}'
            'try{(0,eval)("if(0){\\n"+s+"\\n}");}catch(e){return "' + UNPARSED + '"+e+'
            + json.dumps(" (" + AS_BODY_ONLY + ")") + ';}'
            + FAILED + BEGIN +
            'var v;try{v=(0,eval)(s);}catch(x){failed(x);return "' + ASYNC + '";}'
            'if(v&&typeof v.then==="function")v.then(null,failed);'
            'return window.__claude_r===undefined?v:"' + ANSWER + '"+String(window.__claude_r);})(' + json.dumps(code) + ')')


def _answer(window: str, code: str, app: str, blocker, timeout: float, tab: str | None = None) -> str:
    """Run `code` in the tab (`scoped`) and return its answer: what it set as window.__claude_r
    (waited for while the script names it), else the value of its last expression. ValueError,
    with the parser's message, when the script does not parse, and then nothing of it has run."""
    calls = _Calls(window, app, tab)
    try:
        last = calls.ask(scoped(code))
    except NoAnswer:
        _refuse_if_blocked(blocker)
        raise TimeoutError(f"timed out after {timeout:g} s waiting for the script to come back. It was sent and "
                           f"the browser did not answer, so it may have run, or run still. Look at the page "
                           f"before running it again") from None
    if last.startswith(UNPARSED):
        raise ValueError(f"the script does not parse, so nothing of it ran ({last[len(UNPARSED):]})")
    if last.startswith(ANSWER):
        return last[len(ANSWER):]
    if last != ASYNC and "window.__claude_r" not in code:
        return last
    while True:
        try:
            r = calls.ask(f'window.{RUN_MARK} !== 1 ? "{LEFT}" : window.__claude_r === undefined ? "__PENDING__" '
                          f': String(window.__claude_r)')
        except NoAnswer:
            _refuse_if_blocked(blocker)
            r = "__PENDING__"
        if r == LEFT:
            at = calls.where()
            raise PageLeft(f"the page was replaced before the script set window.{RESULT}"
                           + (f", and it is {at} now" if at else "") + ". What the script did before that is done, "
                           "such as a click or a save, so look at the page before running it again. A script that "
                           "makes the page move sets its answer before it does")
        if r != "__PENDING__":
            if r.startswith(ASYNC_ERROR):
                raise RuntimeError(f"the script threw ({r[len(ASYNC_ERROR):]})")
            return r
        if time.monotonic() >= _deadline:
            _ran_out(blocker, f"the script to set window.{RESULT} (it ran, and threw nothing that could be seen)",
                     timeout, calls)
        time.sleep(0.5)


def find_tab(part: str, app: str = APP, *, timeout: float = 30) -> dict:
    """The one open tab whose address contains `part`, as `list_tabs` gives it ({"window", "tab",
    "url", "title"}). LookupError saying how many tabs matched when that is not exactly one, since
    a script meant for one page must never run in another. RuntimeError when the browser did not
    list its tabs, which is unknown, never "no match"."""
    if not part:
        raise ValueError("no part of an address to look for")
    listed = list_tabs(app, timeout=timeout)
    if listed is None:
        raise RuntimeError(f"{app} did not list its tabs")
    hits = [t for t in listed if part in t["url"]]
    if len(hits) != 1:
        more = ", so give a longer part of the address" if hits else ""
        raise LookupError(f"{len(hits)} open tabs have an address containing {part!r}, and the script "
                          f"runs only when exactly one does{more}")
    return hits[0]


#: what run_in_tab says when it refuses, so a refusal reads as this rule and never as a broken tool
TAB_RULE = ("password and payment fields are not filled by this tool, they stay with the person or "
            "their password manager")

#: hosts (and every host under them) of payment pages and the frames payment providers put in other
#: sites' pages: run_in_tab refuses a tab on one, or a page that holds a frame from one
PAYMENT_HOSTS = (
    "stripe.com", "stripe.network", "paypal.com", "paypalobjects.com", "pay.google.com",
    "payments.google.com", "pay.amazon.com", "payments.amazon.com", "braintreegateway.com",
    "braintree-api.com", "adyen.com", "adyenpayments.com", "checkout.com", "squareup.com",
    "square.site", "klarna.com", "paddle.com", "lemonsqueezy.com", "2checkout.com", "mollie.com",
    "worldpay.com", "authorize.net", "opayo.co.uk", "checkout.visa.com", "src.mastercard.com",
    "vivapayments.com", "vivawallet.com", "everypay.gr", "revolut.com", "wise.com",
)


class Refused(PermissionError):
    """run_in_tab will not run in that tab, or stopped the script, under TAB_RULE."""


def payment_host(url: str) -> str | None:
    """Pure. The host of `url` when it is one of PAYMENT_HOSTS or under one, else None."""
    from urllib.parse import urlsplit   # noqa: PLC0415
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return None
    return host if any(host == h or host.endswith("." + h) for h in PAYMENT_HOSTS) else None


#: why the page is a payment page, or "": a frame from a payment host that a person can see, or a
#: card field. A hidden frame does not count: Stripe.js adds one to every page that loads it (a
#: metrics frame, visibility hidden and one pixel high), so a booking page that only loads the
#: library, and takes no payment, read as a payment page. A frame less than 2 px high or wide holds
#: no field either. Each call checks again, so a card frame that a later step shows is refused then.
PAYMENT_PAGE_JS = (
    "(function(H){function pay(u){var h;try{h=new URL(u,location.href).hostname.toLowerCase();}"
    "catch(e){return '';}for(var i=0;i<H.length;i++){if(h===H[i]||h.slice(-H[i].length-1)==='.'+H[i])"
    "return h;}return '';}function seen(e){var r=e.getBoundingClientRect();if(r.width<2||r.height<2)"
    "return false;if(typeof e.checkVisibility==='function')return e.checkVisibility({checkOpacity:true,"
    "checkVisibilityCSS:true});var s=getComputedStyle(e);return e.getClientRects().length>0&&"
    "s.display!=='none'&&s.visibility!=='hidden'&&s.opacity!=='0';}"
    "var h=pay(location.href);if(h)return 'the tab is a payment page ('+h+')';"
    "var f=document.querySelectorAll('iframe[src],frame[src]');for(var i=0;i<f.length;i++){var p=pay("
    "f[i].src);if(p&&seen(f[i]))return 'the page holds a payment frame ('+p+')';}"
    "var c=document.querySelector("
    "'input[autocomplete*=\"cc-\"]');if(c)return 'the page holds a card field (autocomplete '+"
    "c.getAttribute('autocomplete')+')';return '';})(" + json.dumps(list(PAYMENT_HOSTS)) + ")")

#: where the guard leaves its refusal in the page
REFUSED = "__claude_refused"

#: where the guard is switched on, for the length of one run_in_tab call
GUARD_ON = "__claude_guard_on"

#: Put in the browser's isolated world for scripts before the caller's script runs, in the page and
#: in every same-origin frame it holds. While window.__claude_guard_on is true it refuses, by
#: throwing, any write to a password input: its value or defaultValue, its type (by the property or
#: an attribute), setRangeText, a value attribute, and execCommand's insert commands while one has
#: the focus. The page's own scripts run in another world, with other prototypes, so the page itself
#: is not touched, and once the call has switched it off a later script (`run`) is not touched
#: either. A refusal is left in window.__claude_refused and as the answer, so a script that catches
#: the error still ends.
GUARD_JS = r"""(function(R){
var W = window;
W.__claude_refused = "";
W.__claude_guard_on = true;
function refuse(why){ var m = R + " (" + why + ")"; W.__claude_refused = m; W.__claude_r = "__REFUSED__";
  throw new Error(m); }
function pw(el){ return W.__claude_guard_on === true && !!el && el.tagName === "INPUT" && String(el.getAttribute("type") || "").toLowerCase() === "password"; }
function guard(w){
  var P = w.HTMLInputElement.prototype, E = w.Element.prototype, D = w.Document.prototype;
  if (Object.getOwnPropertyDescriptor(P, "__claude_guarded")) return;
  ["value", "defaultValue", "type"].forEach(function(k){
    var d = Object.getOwnPropertyDescriptor(P, k);
    Object.defineProperty(P, k, {configurable: true, enumerable: d.enumerable, get: d.get,
      set: function(v){ if (pw(this)) refuse("the script set the " + k + " of a password input"); return d.set.call(this, v); }});
  });
  var srt = P.setRangeText;
  P.setRangeText = function(){ if (pw(this)) refuse("the script set the text of a password input"); return srt.apply(this, arguments); };
  ["setAttribute", "setAttributeNS", "removeAttribute", "toggleAttribute"].forEach(function(k){
    var f = E[k];
    if (!f) return;
    E[k] = function(){ var n = String(arguments[k === "setAttributeNS" ? 1 : 0]).toLowerCase();
      if (pw(this) && (n === "value" || n === "type")) refuse("the script set the " + n + " attribute of a password input");
      return f.apply(this, arguments); };
  });
  var ec = D.execCommand;
  D.execCommand = function(c){ if (pw(this.activeElement) && /^insert/i.test(String(c))) refuse("the script typed into a password input");
    return ec.apply(this, arguments); };
  Object.defineProperty(P, "__claude_guarded", {value: true});
}
guard(W);
for (var i = 0; i < W.frames.length; i++) { try { guard(W.frames[i]); } catch (e) {} }
return "guarded";
})"""


def _refuse_payment(w: str, tab: str, app: str, url: str) -> None:
    """Refused when the tab is on a payment host, or the page holds a payment provider's frame a
    person can see or a card field. RuntimeError when that could not be read, since a page that was
    not checked is not a page that is clear."""
    host = payment_host(url)
    if host:
        raise Refused(f"{TAB_RULE} (the tab is a payment page ({host}))")
    why = js_in(w, PAYMENT_PAGE_JS, app, tab=tab)
    if why == "missing value":
        raise RuntimeError("whether the page is a payment page could not be read, so the script "
                           "did not run")
    if why:
        raise Refused(f"{TAB_RULE} ({why})")


def _put_guard(w: str, tab: str, app: str) -> None:
    """Put GUARD_JS into the tab's page, or RuntimeError when it did not go in."""
    if js_in(w, f"{GUARD_JS}({json.dumps(TAB_RULE)})", app, tab=tab) != "guarded":
        raise RuntimeError("the guard against writes to a password input could not be put into the "
                           "page, so the script did not run")


def _guard_off(w: str, tab: str, app: str, blocker=None) -> None:
    """Switch the guard off for whatever runs in the page next. Past the deadline it gets
    CLOSE_GRACE seconds of its own, as closing a window does in `run`, and behind a prompt it is
    not tried."""
    global _deadline
    if not (blocker or blocked_by)():
        _deadline = None
        off = _escape(f'window.{GUARD_ON} = false; "off"')
        osa(f'tell application "{app}" to execute {_target(w, tab)} javascript "{off}"', CLOSE_GRACE)


def _this_tab(window: str, tab: str, part: str, app: str) -> dict:
    """The tab with these ids, as find_tab answers it, when its address contains `part` (LookupError else)."""
    url = js_in(window, "location.href", app, tab=tab)
    if not url or url == "missing value":
        raise LookupError(f"tab {tab} of window {window} did not answer")
    if not part or part not in url:
        raise LookupError(f"tab {tab} of window {window} is not on an address containing {part!r}, so the script "
                          f"did not run")
    return {"window": window, "tab": tab, "url": url}


def run_in_tab(part: str, code: str, *, timeout: float = 40, app: str = APP, blocker=None,
               window: str | None = None, tab: str | None = None) -> dict:
    """Run `code` in the one open tab whose address contains `part`, on the page it holds now.
    Nothing is loaded, and no window or tab is brought forward or made active, so what an earlier
    step left in the page (a half-filled form, a scroll position) is still there. Returns
    {"result", "window", "tab", "url"}, with the result found as `run` finds it.

    The tab is chosen by `find_tab`: no match, or more than one, is refused (LookupError) before
    anything runs. A caller that knows its tab gives `window` and `tab` (their ids), and then that tab
    is the one, whatever else is open at the same address, and its address must still contain `part`.
    The tab may be one the person opened, so password and payment fields are out of
    its reach, with no way to turn that off (TAB_RULE, raised as Refused):
    - a tab on a payment host (PAYMENT_HOSTS) is refused before any script runs in it, and a page
      that holds a payment provider's frame a person can see, or a card field (autocomplete cc-*),
      before the caller's (a hidden frame, such as the one Stripe.js adds to every page, holds none);
    - GUARD_JS goes into the page first, and a script that writes to a password input is stopped
      there, with the input left as it was.
    `run` has no such guard: it works in a window of its own.

    A macOS prompt that holds every Apple Event raises Blocked before anything runs, as in `run`,
    and `timeout` holds for the whole call."""
    if (window is None) != (tab is None):
        raise ValueError("give both window and tab, or neither")
    _refuse_if_blocked(blocker)
    global _deadline
    outer, _deadline = _deadline, time.monotonic() + timeout
    guarded, w = False, None
    try:
        t = find_tab(part, app, timeout=timeout) if window is None else _this_tab(window, tab, part, app)
        w, tab = t["window"], t["tab"]
        _refuse_payment(w, tab, app, t["url"])
        guarded = True
        _put_guard(w, tab, app)
        result = _answer(w, code, app, blocker, timeout, tab=tab)
        refused = js_in(w, f'String(window.{REFUSED} || "")', app, tab=tab)
        if refused:
            raise Refused(refused)
        return {"result": result, "window": w, "tab": tab, "url": t["url"]}
    finally:
        if guarded:
            _guard_off(w, tab, app, blocker)
        _deadline = outer


READ_RULE = "a read-only run changes nothing on the page or on the site"

#: where the read-only guard marks a page it is in
READ_ONLY_ON = "__claude_read_only"

#: Put in the isolated world for scripts before a read-only script runs, in the page and every
#: same-origin frame it holds. From then on, in that document, a script can only read: it throws, and
#: leaves its refusal in window.__claude_refused, on a request other than GET or HEAD (fetch,
#: XMLHttpRequest), navigator.sendBeacon, a WebSocket, window.open, a form's submit or requestSubmit,
#: an element's click, any dispatchEvent, execCommand, and a write to the value or checked state of an
#: input, a textarea or a select (so no sign-in, password or card field is filled either). Each
#: replacement is non-configurable and there is no switch, so a script cannot turn the guard off, and it
#: lasts until the tab loads another document. The page's own scripts run in another world and are
#: not touched, so the page still works, and a click a script cannot make is the only way the page
#: would act. It guards against a script that writes by mistake, and it is not a sandbox. A script
#: written to evade it can still write, for example by creating its own frame and running there, so it
#: is not a security boundary.
READ_ONLY_JS = r"""(function(R){
var W = window;
if (W.__claude_read_only === true) return "read only";
function refuse(why){ var m = R + " (" + why + ")"; W.__claude_refused = m; W.__claude_r = "__REFUSED__";
  throw new Error(m); }
function fix(o, k, v){ if (o && k in o) Object.defineProperty(o, k, {value: v, writable: false, configurable: false}); }
function reads(m){ m = String(m || "GET").toUpperCase(); return m === "GET" || m === "HEAD"; }
function guard(w){
  if (Object.getOwnPropertyDescriptor(w, "__claude_read_only")) return;
  var f = w.fetch;
  if (f) fix(w, "fetch", function(input, init){
    var m = init && init.method ? init.method : (input && typeof input === "object" && input.method) || "GET";
    if (!reads(m)) refuse("the script sent a " + String(m).toUpperCase() + " request");
    return f.apply(this, arguments); });
  if (w.XMLHttpRequest) { var o = w.XMLHttpRequest.prototype.open;
    fix(w.XMLHttpRequest.prototype, "open", function(m){
      if (!reads(m)) refuse("the script opened a " + String(m).toUpperCase() + " request");
      return o.apply(this, arguments); }); }
  if (w.navigator && w.navigator.sendBeacon) fix(w.navigator, "sendBeacon", function(){ refuse("the script sent a beacon"); });
  if (w.WebSocket) fix(w, "WebSocket", function(){ refuse("the script opened a WebSocket"); });
  fix(w, "open", function(){ refuse("the script opened a window"); });
  if (w.HTMLFormElement) ["submit", "requestSubmit"].forEach(function(k){
    fix(w.HTMLFormElement.prototype, k, function(){ refuse("the script submitted a form"); }); });
  if (w.HTMLElement) fix(w.HTMLElement.prototype, "click", function(){ refuse("the script clicked an element"); });
  if (w.EventTarget) fix(w.EventTarget.prototype, "dispatchEvent", function(e){
    refuse("the script dispatched a " + (e && e.type ? e.type : "") + " event"); });
  if (w.Document) fix(w.Document.prototype, "execCommand", function(c){ refuse("the script ran " + c); });
  ["HTMLInputElement", "HTMLTextAreaElement", "HTMLSelectElement"].forEach(function(c){
    if (!w[c]) return;
    var P = w[c].prototype;
    ["value", "checked", "selectedIndex"].forEach(function(k){
      var d = Object.getOwnPropertyDescriptor(P, k);
      if (!d || !d.set) return;
      Object.defineProperty(P, k, {configurable: false, enumerable: d.enumerable, get: d.get,
        set: function(){ refuse("the script set the " + k + " of a form field"); }});
    });
  });
  Object.defineProperty(w, "__claude_read_only", {value: true, writable: false, configurable: false});
}
guard(W);
for (var i = 0; i < W.frames.length; i++) { try { guard(W.frames[i]); } catch (e) {} }
return "read only";
})"""


def _put_read_only(w: str, tab: str, app: str) -> None:
    """Put READ_ONLY_JS into the tab's page, or RuntimeError when it did not go in."""
    if js_in(w, f"{READ_ONLY_JS}({json.dumps(READ_RULE)})", app, tab=tab) != "read only":
        raise RuntimeError("the read-only guard could not be put into the page, so the script did not run")


def run_read_only(window: str, tab: str, code: str, *, timeout: float = 40, app: str = APP,
                  blocker=None) -> dict:
    """Run `code` in tab `tab` of window `window`, on the page it holds now, so that it can only read.
    Nothing is loaded and nothing is brought forward. Returns {"result", "window", "tab", "url"}, with
    the result found as `run` finds it.

    The checks of run_in_tab come first (a payment page is refused, and no password input can be
    written), then READ_ONLY_JS goes into the page, and a script that would change anything is stopped
    at that call and raises Refused under READ_RULE. The guard has no switch and stays in that page
    until the tab loads another document, so load another page after the run when the tab is to be
    written in again. For a tab a caller keeps for reading (a signed-in tab kept in the background),
    found by its window and tab ids rather than by its address.

    It guards against a script that writes by mistake, and it is not a sandbox. A script written to
    evade it can still write, for example by creating its own frame and running there, so it is not a
    security boundary."""
    _refuse_if_blocked(blocker)
    global _deadline
    outer, _deadline = _deadline, time.monotonic() + timeout
    guarded = False
    try:
        url = js_in(window, "location.href", app, tab=tab)
        if not url or url == "missing value":
            raise LookupError(f"tab {tab} of window {window} did not answer")
        _refuse_payment(window, tab, app, url)
        guarded = True
        _put_guard(window, tab, app)
        _put_read_only(window, tab, app)
        result = _answer(window, code, app, blocker, timeout, tab=tab)
        refused = js_in(window, f'String(window.{REFUSED} || "")', app, tab=tab)
        if refused:
            raise Refused(refused)
        return {"result": result, "window": window, "tab": tab, "url": url}
    finally:
        if guarded:
            _guard_off(window, tab, app, blocker)
        _deadline = outer


#: what the page shows, read at a gate and when a step times out
SNAPSHOT_JS = ('JSON.stringify({url: location.href, title: document.title, '
               'text: (document.body ? document.body.innerText : "").slice(0, 4000)})')

#: the keys a step may carry
STEP_KEYS = {"script", "wait", "name", "timeout", "gate", "irreversible", "show"}


class StepTimeout(TimeoutError):
    """A step of `run_steps` did not finish in its time, or the whole call ran out. `index`, `name`
    and `waiting_for` say which step and what it waited for, `done` holds the steps that finished
    (as in the result's "results"), and `page` is what the page showed then (None when it could not
    be read)."""

    def __init__(self, message, *, index, name, waiting_for, done, page):
        super().__init__(message)
        self.index, self.name, self.waiting_for, self.done, self.page = index, name, waiting_for, done, page


def _check_steps(steps) -> list[dict]:
    """The list of steps as a list of dictionaries, or ValueError saying what is wrong with it.
    Nothing has run when this raises."""
    if not isinstance(steps, (list, tuple)) or not steps:
        raise ValueError("steps is a list of at least one step, each a dictionary with a script or a wait")
    out, scripts = [], 0
    for i, s in enumerate(steps):
        if not isinstance(s, dict):
            raise ValueError(f"step {i} is not a dictionary")
        if set(s) - STEP_KEYS:
            raise ValueError(f"step {i} has keys that are not steps' keys ({', '.join(sorted(set(s) - STEP_KEYS))})")
        for k in ("script", "wait", "show", "name"):
            if k in s and not (isinstance(s[k], str) and s[k].strip()):
                raise ValueError(f"step {i}: {k} is a text that is not empty")
        if "timeout" in s and not (isinstance(s["timeout"], (int, float)) and s["timeout"] > 0):
            raise ValueError(f"step {i}: timeout is a number of seconds above 0")
        if "script" in s and "wait" in s:
            raise ValueError(f"step {i} has both a script and a wait, and a step is one or the other")
        if "show" in s and not s.get("gate"):
            raise ValueError(f"step {i}: show says what to read at a gate, and this step is not one")
        if not s.get("gate") and "script" not in s and "wait" not in s:
            raise ValueError(f"step {i} has no script and no wait")
        if s.get("irreversible"):
            if s.get("gate"):
                raise ValueError(f"step {i} is both a gate and irreversible, and a gate is never run")
            if "script" not in s:
                raise ValueError(f"step {i} is irreversible and has no script")
            if scripts:
                raise ValueError(f"step {i} is irreversible, so it must be the first script of its call. "
                                 f"Stop the earlier steps at a gate, read what the page shows, and run "
                                 f"the act in a call of its own")
        if "script" in s and not s.get("gate"):
            scripts += 1
        out.append(dict(s))
    return out


def _snapshot(w: str, tab: str, app: str, wait: float = 3.0) -> dict | None:
    """What the page shows ({"url", "title", "text"}), or None when it cannot be read in `wait` s."""
    global _deadline
    keep, _deadline = _deadline, time.monotonic() + wait
    try:
        got = json.loads(js_in(w, SNAPSHOT_JS, app, tab=tab))
        return got if isinstance(got, dict) else None
    except ScriptingOff:
        raise
    except (RuntimeError, ValueError):
        return None
    finally:
        _deadline = keep


def _wait_for(w: str, tab: str, app: str, cond: str, blocker) -> None:
    """Return when `cond` holds on the page, TimeoutError at the deadline."""
    error = None
    while True:
        try:
            if js_in(w, f"!!({cond})", app, tab=tab) == "true":
                return
        except ScriptingOff:
            raise
        except RuntimeError as e:
            _refuse_if_blocked(blocker)
            if time.monotonic() < _deadline:      # a call cut by this step's own end says nothing
                error = str(e)
        if time.monotonic() >= _deadline:
            _refuse_if_blocked(blocker)
            raise TimeoutError(f"it did not hold in time" + (f", and the last error was: {_short(error)}" if error else ""))
        time.sleep(0.5)


def run_steps(part: str, steps, *, timeout: float = 120, step_timeout: float = 20, app: str = APP,
              blocker=None, accept=None) -> dict:
    """Run a list of steps in the one open tab whose address contains `part`, on the page it holds,
    with nothing loaded and no window or tab brought forward (as `run_in_tab`). Each step is a
    dictionary with one of

    - "script": JavaScript to run, answered as `run_in_tab` answers;
    - "wait": a condition on the page that must hold before the next step. It is checked again and
      again, so it can wait for what the step before it caused (`run` checks its condition only
      before its script);

    and, on any step, "name" (shown in results and errors), "timeout" (seconds for this step, `step_timeout`
    when absent, and never more than what is left of `timeout`, the ceiling for the whole call),
    "gate" and "irreversible".

    A step marked "gate" is never run. The list stops before it and the result says so ("stopped":
    "gate", "gate": its number) and shows what the page shows there ("page": address, title and the
    first 4000 characters of the visible text, and "shown", the answer of the gate's "show" script,
    when it has one). The caller reads that. The act that cannot be taken back (send, confirm a
    cancellation, pay) is then a second call, so it is confirmed against what was on the screen and
    never against what a script predicted. To keep that true, a step marked "irreversible" is
    refused, before anything runs, unless it is the first script step of its call (waits may come
    before it, to check the page is the one expected, and steps after it may read the result).

    The tab is chosen once, by `find_tab`, and its window and tab ids are kept, so a flow that moves
    the page to another address stays in its tab. The refusals of `run_in_tab` (TAB_RULE) apply to
    every step, wait steps included: a flow can reach a payment page between two steps, so the
    payment check and the guard against writes to a password input are made again before each one,
    and the guard is switched off when the call ends.

    Returns {"results": [{"index", "name", "kind", "result"}], "stopped": None or "gate", "gate",
    "page", "window", "tab", "url"}. The first step that does not finish raises StepTimeout (a
    TimeoutError that says which step and what it waited for, and holds what finished). Refused and
    ValueError (a script that does not parse) say the step as well, as `index`, with what finished
    as `done`. A prompt that holds Apple Events raises Blocked, as in `run`.

    PageLeft (the page moved on before a script had answered) carries them too.

    `accept`, when given, is called as `accept(index, step, result, done)` after each step that ran,
    before the next one starts, and may raise to stop the call there (the guard is still switched off).
    `claude_human.page_actions.run_actions` uses it to stop at a step whose answer is not the one it
    needed."""
    given = list(steps) if isinstance(steps, (list, tuple)) else steps
    steps = _check_steps(steps)
    _refuse_if_blocked(blocker)
    global _deadline
    outer = _deadline
    whole_end = time.monotonic() + timeout
    _deadline = whole_end
    guarded, w, tab, url, done = False, None, None, None, []
    try:
        t = find_tab(part, app, timeout=timeout)
        w, tab, url = t["window"], t["tab"], t["url"]
        for i, s in enumerate(steps):
            name = s.get("name", "")
            own = float(s.get("timeout", step_timeout))
            began = time.monotonic()
            end = min(whole_end, began + own)
            _deadline = end
            kind = "wait" if "wait" in s else "script"
            what = s["wait"] if kind == "wait" else "the script's answer"
            try:
                url = js_in(w, "location.href", app, tab=tab)
                _refuse_payment(w, tab, app, url)
                guarded = True
                _put_guard(w, tab, app)
                if s.get("gate"):
                    shown = _answer(w, s["show"], app, blocker, own, tab=tab) if "show" in s else None
                    got = {"results": done, "stopped": "gate", "gate": i, "page": _snapshot(w, tab, app),
                           "window": w, "tab": tab, "url": url}
                    if shown is not None:
                        got["shown"] = shown
                    return got
                if kind == "wait":
                    _wait_for(w, tab, app, s["wait"], blocker)
                    result = True
                else:
                    result = _answer(w, s["script"], app, blocker, own, tab=tab)
                    refused = js_in(w, f'String(window.{REFUSED} || "")', app, tab=tab)
                    if refused:
                        raise Refused(refused)
            except Blocked:
                raise
            except Refused as e:
                e.index, e.done = i, list(done)
                raise
            except ValueError as e:
                err = ValueError(f"step {i}{' (' + name + ')' if name else ''}: {e}")
                err.index, err.done = i, list(done)
                raise err from e
            except (TimeoutError, RuntimeError) as e:
                if isinstance(e, PageLeft):
                    e.index, e.done = i, list(done)
                    raise
                if not isinstance(e, TimeoutError) and time.monotonic() < end:
                    raise
                ceiling = whole_end <= began + own
                said = (f"step {i}{' (' + name + ')' if name else ''} timed out after "
                        f"{(timeout if ceiling else own):g} s waiting for {what}"
                        + (", the time of the whole call" if ceiling else "") + f" ({e})")
                raise StepTimeout(said, index=i, name=name, waiting_for=what, done=list(done),
                                  page=_snapshot(w, tab, app)) from e
            if accept is not None:
                accept(i, given[i], result, list(done))
            done.append({"index": i, "name": name, "kind": kind, "result": result})
        return {"results": done, "stopped": None, "gate": None, "page": None, "window": w, "tab": tab,
                "url": url}
    finally:
        if guarded:
            _guard_off(w, tab, app, blocker)
        _deadline = outer


#: the pages' video players, which print black when a saved page is read offline
PLAYER_HOSTS = r"vimeo\.com|youtube\.com|youtube-nocookie\.com"


def prepare_js(step_ms: int = 350, settle_ms: int = 2000, max_ms: int = 60000) -> str:
    """Pure. The script `save_page` runs in the page before it saves it.

    Images that wait to be seen (loading="lazy"), hidden ones included, are made eager first.
    It replaces each video player (PLAYER_HOSTS) by the page's own og:image, at the player's size and
    with a play mark, because a player prints black offline. It scrolls the page through once, so
    images that load only when seen are asked for, and then waits until every image has finished
    (loaded, or failed) and the page's height has not changed for `settle_ms`. It answers JSON with
    swapped, players_left (players it could not swap, for want of an og:image), images, broken (images
    that finished with no width), not_loaded (still loading when `max_ms` ran out) and height."""
    return r"""(function(C){
window.__claude_r = undefined;
var meta = document.querySelector('meta[property="og:image"]') || document.querySelector('meta[name="twitter:image"]');
var og = (meta && meta.content) || "", swapped = 0, left = 0, re = new RegExp(C.players);
var fr = document.querySelectorAll("iframe");
for (var i = 0; i < fr.length; i++) {
  var f = fr[i];
  if (!re.test(f.src || "")) continue;
  if (!og) { left++; continue; }
  var box = document.createElement("div");
  box.style.cssText = "position:relative;width:" + f.offsetWidth + "px;height:" + f.offsetHeight + "px;background:#000;overflow:hidden";
  var img = document.createElement("img");
  img.loading = "eager"; img.setAttribute("data-claude-poster", "1"); img.src = og;
  img.style.cssText = "width:100%;height:100%;object-fit:cover;display:block";
  var play = document.createElement("div");
  play.style.cssText = "position:absolute;left:50%;top:50%;width:0;height:0;margin:-22px 0 0 -14px;border-left:38px solid rgba(255,255,255,.9);border-top:22px solid transparent;border-bottom:22px solid transparent";
  box.appendChild(img); box.appendChild(play);
  f.replaceWith(box); swapped++;
}
Array.prototype.forEach.call(document.images, function(m){ if (m.loading === "lazy") m.loading = "eager"; });
var y = 0, scrolled = false, began = Date.now(), height = -1, changed = Date.now();
var iv = setInterval(function(){
  var all = Array.prototype.slice.call(document.images);
  var h = document.documentElement.scrollHeight;
  if (h !== height) { height = h; changed = Date.now(); }
  if (!scrolled) {
    y += 700; window.scrollTo(0, y);
    if (y > h + 700) { scrolled = true; window.scrollTo(0, 0); changed = Date.now(); }
    return;
  }
  var pending = all.filter(function(m){ return !m.complete; }).length;
  var broken = all.filter(function(m){ return m.complete && m.naturalWidth === 0; }).length;
  var over = Date.now() - began > C.max;
  if ((pending === 0 && Date.now() - changed >= C.settle) || over) {
    clearInterval(iv);
    window.__claude_r = JSON.stringify({swapped: swapped, players_left: left, images: all.length,
                                        broken: broken, not_loaded: pending, height: h});
  }
}, C.step);
return "started";
})(""" + json.dumps({"players": PLAYER_HOSTS, "step": step_ms, "settle": settle_ms, "max": max_ms}) + ")"


def _file_settled(path: Path, timeout: float, step: float = 1.0) -> int:
    """The size of `path` once it exists, is not empty and is the same on two reads `step` seconds
    apart. Brave's save command returns before the file is written, so the file is waited for.
    TimeoutError after `timeout` seconds."""
    end, last = time.monotonic() + timeout, -1
    while True:
        size = path.stat().st_size if path.exists() else 0
        if size > 0 and size == last:
            return size
        last = size
        if time.monotonic() >= end:
            raise TimeoutError(f"{path} was not written (or kept growing) within {timeout:g} s of the save")
        time.sleep(step)


def _need_playwright() -> None:
    try:
        import playwright.sync_api   # noqa: F401, PLC0415
    except ImportError as e:
        raise RuntimeError("a PDF is made with Playwright, which is not installed. Install the extra "
                           "(pip install 'claude-human[pdf]') and then its browser (playwright install "
                           "chromium). Nothing was installed by this call") from e


def _render_pdf(mhtml: str, pdf: str) -> None:
    """Print a saved page as it looks on the screen, as one tall page (a page break in the middle of
    a post reads badly), offline and with scripts off, so the file shows what was saved and loads
    nothing."""
    from playwright.sync_api import sync_playwright   # noqa: PLC0415
    with sync_playwright() as p:
        b = p.chromium.launch()
        try:
            page = b.new_context(viewport={"width": 1280, "height": 900}, java_script_enabled=False,
                                 offline=True).new_page()
            page.goto("file://" + mhtml, wait_until="load", timeout=60000)
            page.emulate_media(media="screen")
            h = page.evaluate("Math.max(document.documentElement.scrollHeight, "
                              "document.body ? document.body.scrollHeight : 0)")
            page.pdf(path=pdf, width="1280px", height=f"{min(h + 40, 14000)}px", print_background=True,
                     margin={"top": "0", "bottom": "0", "left": "0", "right": "0"})
        finally:
            b.close()


def save_page(url: str, out: str, kind: str | None = None, *, wait_for: str = READY, settle: float = 2.0,
              timeout: float = 120, overwrite: bool = False, app: str = APP, blocker=None) -> dict:
    """Save `url`, a page the person is signed in to, as a file at `out`. `kind` is "mhtml" (the
    browser's own single file save) or "pdf" (the saved page printed offline as one tall page,
    which needs Playwright, the `pdf` extra), and follows the name's ending when not given.
    Returns {"path", "kind", "bytes", "swapped", "players_left", "images", "broken"}.

    The page is opened in a window of its own, which is closed afterwards, and three things are done
    before it is saved, each found by saving pages by hand:
    - a video player (Vimeo, YouTube) prints black offline, so each is replaced by the page's own
      og:image once the page has settled (`prepare_js`);
    - every image, a cover image included, must have finished loading, so the page is scrolled
      through once and the save waits for them (TimeoutError when some did not finish);
    - Brave's save command returns before the file is written, so the file is waited for until it
      exists and has stopped growing.
    ValueError for a kind or a name it cannot take, FileExistsError for a file that is there
    (unless `overwrite`). Nothing is written elsewhere, and nothing is installed."""
    low = str(out).lower()
    kind = kind or ("pdf" if low.endswith(".pdf") else "mhtml" if low.endswith((".mhtml", ".mht")) else None)
    if kind not in ("pdf", "mhtml"):
        raise ValueError("kind is pdf or mhtml, or the name of the file ends in .pdf or .mhtml")
    if '"' in str(out) or "\\" in str(out) or "\n" in str(out):
        raise ValueError("the file's name has a quote, a backslash or a line break, which AppleScript cannot take")
    path = Path(out).expanduser().resolve()
    if path.exists() and not overwrite:
        raise FileExistsError(f"{path} is there already (overwrite=True replaces it)")
    if kind == "pdf":
        _need_playwright()
    began = time.monotonic()
    made = run(url, prepare_js(settle_ms=int(settle * 1000), max_ms=int(timeout * 600)), wait_for=wait_for,
               keep_open=True, timeout=timeout, app=app, blocker=blocker)
    window = made["window"]
    births.change(window, lasts="process")       # kept for the lines below, and for nobody after this process
    saved = path if kind == "mhtml" else path.with_name(path.name + ".mhtml")
    try:
        try:
            info = json.loads(made["result"])
        except ValueError as e:
            raise RuntimeError(f"the page did not report what it prepared ({_short(made['result'])})") from e
        if info.get("not_loaded"):
            raise TimeoutError(f"{info['not_loaded']} image(s) had not finished loading, so the page was not saved")
        left = max(10.0, timeout - (time.monotonic() - began))
        saved.unlink(missing_ok=True)
        rc, said = osa(f'tell application "{app}" to save active tab of (first window whose id is {window}) '
                       f'in (POSIX file "{saved}") as "single file"', min(left, 60))
        if rc != 0:
            raise RuntimeError(f"{app} could not save the page ({_short(said)})")
        size = _file_settled(saved, left)
        if kind == "pdf":
            _render_pdf(str(saved), str(path))
            size = path.stat().st_size
    finally:
        if kind == "pdf":
            saved.unlink(missing_ok=True)
        births.change(window, lasts="over")
        if not (blocker or blocked_by)():
            close_window(window, app)
    return {"path": str(path), "kind": kind, "bytes": size, "swapped": info.get("swapped", 0),
            "players_left": info.get("players_left", 0), "images": info.get("images", 0),
            "broken": info.get("broken", 0)}


def _save_main(a: list[str]) -> int:
    opts, rest, i = {}, [], 0
    while i < len(a):
        if a[i] in ("--kind", "--timeout", "--settle", "--app") and i + 1 < len(a):
            opts[a[i]] = a[i + 1]
            i += 2
        elif a[i] == "--overwrite":
            opts[a[i]] = True
            i += 1
        else:
            rest.append(a[i])
            i += 1
    if len(rest) != 2 or any(x.startswith("--") for x in rest):
        print("usage: brave save URL OUT.pdf|OUT.mhtml [--kind pdf|mhtml] [--overwrite] [--timeout S] "
              "[--settle S] [--app NAME]", file=sys.stderr)
        return 2
    try:
        out = save_page(rest[0], rest[1], opts.get("--kind"), settle=float(opts.get("--settle", 2)),
                        timeout=float(opts.get("--timeout", 120)), overwrite=bool(opts.get("--overwrite")),
                        app=opts.get("--app", APP))
    except (ValueError, FileExistsError) as e:
        print(str(e), file=sys.stderr)
        return 2
    except (TimeoutError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0


#: where Brave keeps each profile's saved logins
PROFILES = Path("~/Library/Application Support/BraveSoftware/Brave-Browser").expanduser()


def has_login(site: str, *, profiles: Path = PROFILES) -> bool | None:
    """Whether the browser's saved logins hold an entry for `site` (matched inside the address), in
    any profile: True, False, or None when no profile's login store could be read.

    Only the address column is read, from a copy of each store (the browser keeps it locked while it
    runs). The passwords there are encrypted with a key in the login keychain and are never touched,
    so this asks for no permission and shows nothing on screen."""
    import shutil   # noqa: PLC0415
    import sqlite3   # noqa: PLC0415
    import tempfile   # noqa: PLC0415
    if not site:
        raise ValueError("no site to look for")
    found, read = False, False
    for store in sorted(profiles.glob("*/Login Data")):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp) / "logins"
            try:
                shutil.copyfile(store, copy)
                with sqlite3.connect(copy) as db:
                    n = db.execute("SELECT count(*) FROM logins WHERE origin_url LIKE ?",
                                   (f"%{site}%",)).fetchone()[0]
            except (OSError, sqlite3.Error):
                continue
        read = True
        found = found or n > 0
    return found if read else None


#: the flags of `brave URL JS_FILE` that take a value
RUN_VALUE_FLAGS = ("--wait-for", "--timeout", "--window", "--key", "--app", "--profile")


def main(argv: list[str]) -> int:
    """`brave URL JS_FILE [--wait-for EXPR] [--timeout S] [--keep-open] [--window ID] [--key KEY]
    [--app NAME] [--profile FOLDER [--new-profile]]`: the result on stdout; with --keep-open,
    "WINDOW <id>[ YABAI <id>]" on stderr. A run with --window and no --keep-open is the last step of its
    flow and closes that window, so pass --keep-open on every step but the last. --profile opens the window in that profile of the browser.
    `brave profiles [--app-root DIR]`: the browser's profiles, one "FOLDER<TAB>NAME" per line.
    `brave --tab-url PART JS_FILE [--timeout S] [--app NAME]`: run the script in the one open tab
    whose address contains PART, on the page it holds, with nothing loaded or brought forward
    (`run_in_tab`); the result on stdout, "TAB <id> WINDOW <id>" on stderr, exit 2 when no tab or
    more than one matched, or when it refused under TAB_RULE (a payment page, or a write to a
    password input). For a page of several steps, where loading it again would lose what an earlier
    step filled in.
    `brave --tab-url PART --steps STEPS.json [--timeout S] [--step-timeout S] [--app NAME]`: run a
    list of steps in that tab (`run_steps`), each a script or a condition to wait for, stopping at the
    first that times out and before a step marked "gate"; the result as JSON on stdout, exit 3 at a
    gate, 1 for a timeout, 2 for a refusal or a wrong list.
    `brave save URL OUT.pdf|OUT.mhtml [--kind K] [--overwrite] [--timeout S] [--settle S] [--app NAME]`:
    save a page the person is signed in to (`save_page`); the result as JSON on stdout.
    `brave read-many URLS_FILE JS_FILE OUT.jsonl [--pace S] [--back-off S] [--tries N]`: the script's
    answer on each address, in one window, at a pace the site accepts (`claude_human.paced`).
    `brave windows [--close-left] [--app NAME]`: what is written about each open window that `new_window` made, one JSON
    object per line (`births.windows`). With --close-left, the ones whose script has ended are closed first and
    printed with what came of it; exit 2 when the browser's windows could not be read, 1 when one stayed open.
    `brave has-login SITE`: exit 0 when a saved login matches the site, 1 when none, 2 when the
    login stores could not be read.
    `brave upload WINDOW SELECTOR FILE... [--done EXPR] [--settle S] [--timeout S] [--max-bytes N]
    [--app NAME]`: put the files into that file input; the result as JSON on stdout, exit 2 when
    refused before sending, 1 when the upload failed or did not settle."""
    a = list(argv)
    if a[:1] == ["upload"]:
        return _upload_main(a[1:])
    if a[:1] == ["profiles"]:
        root = a[a.index("--app-root") + 1] if "--app-root" in a[:-1] else PROFILES_ROOT
        found = profiles(root)
        if found is None:
            print(f"could not read the profiles under {root}", file=sys.stderr)
            return 2
        for folder, name in sorted(found.items()):
            print(f"{folder}{SEP}{name}")
        return 0
    if a[:1] == ["read-many"]:
        from . import paced   # noqa: PLC0415 - it reads through this module
        return paced.main(a[1:])
    if a[:1] == ["save"]:
        return _save_main(a[1:])
    if a[:1] == ["windows"]:
        return births.main(a[1:])
    if a[:1] == ["has-login"]:
        if len(a) != 2:
            print("usage: brave has-login SITE", file=sys.stderr)
            return 2
        got = has_login(a[1])
        return 0 if got else (1 if got is False else 2)

    if "--tab-url" in a:
        return _tab_main(a)
    # the flags are read apart from the two positionals, wherever they stand: `--keep-open URL JS`
    # took --keep-open for the address and the address for the script's file
    opts, rest, i = {}, [], 0
    while i < len(a):
        if a[i] in RUN_VALUE_FLAGS and i + 1 < len(a):
            opts[a[i]] = a[i + 1]
            i += 2
        elif a[i] in ("--keep-open", "--new-profile"):
            opts[a[i]] = True
            i += 1
        else:
            rest.append(a[i])
            i += 1
    other = [x for x in rest if x.startswith("--")]
    if other or len(rest) != 2:
        print(main.__doc__ + (f"\n(not {' '.join(other)})" if other else ""), file=sys.stderr)
        return 2
    a = rest

    def opt(name, default=None):
        return opts.get(name, default)

    keep_open = bool(opts.get("--keep-open"))
    key = opt("--key") or (default_key() if keep_open else None)
    _close_when_told_to_end()
    try:
        out = run(a[0], Path(a[1]).read_text(), wait_for=opt("--wait-for", READY),
                  timeout=float(opt("--timeout", 40)), keep_open=keep_open, window=opt("--window"),
                  key=key, app=opt("--app", APP), profile=opt("--profile"),
                  new_profile=bool(opts.get("--new-profile")))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    except (TimeoutError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        return 1
    if keep_open:
        print(f"WINDOW {out['window']}" + (f" YABAI {out['yabai']}" if out["yabai"] else ""), file=sys.stderr)
    elif out.get("ended"):
        print(f"WINDOW {out['window']} CLOSED, since a run with --window and no --keep-open is the last step of "
              f"its flow. Pass --keep-open on every step but the last", file=sys.stderr)
    elif out.get("ended", False) is None:
        print(f"WINDOW {out['window']} was to be closed, and {opt('--app', APP)} did not say that it is gone", file=sys.stderr)
    print(out["result"])
    return 0


def _close_when_told_to_end() -> None:
    """Let a time limit or a closed terminal end this program the way an error does, so its window is closed on the way
    out. Python ends at once on either signal and runs no `finally`. A second signal while it closes changes nothing, and
    one that cannot be caught (SIGKILL) leaves the window to `births`."""
    import signal   # noqa: PLC0415
    kinds = (signal.SIGTERM, signal.SIGHUP)

    def end(number, _frame):
        for k in kinds:
            signal.signal(k, signal.SIG_IGN)
        sys.exit(128 + number)
    try:
        for k in kinds:
            if signal.getsignal(k) is signal.SIG_DFL:         # one that is ignored (nohup) stays ignored
                signal.signal(k, end)
    except ValueError:                                        # not the main thread
        pass


def _tab_main(a: list[str]) -> int:
    opts, rest, i = {}, [], 0
    while i < len(a):
        if a[i] in ("--tab-url", "--timeout", "--app", "--steps", "--step-timeout") and i + 1 < len(a):
            opts[a[i]] = a[i + 1]
            i += 2
        else:
            rest.append(a[i])
            i += 1
    other = [x for x in rest if x.startswith("--")]
    steps = "--steps" in opts
    if other or len(rest) != (0 if steps else 1) or not opts.get("--tab-url"):
        print("usage: brave --tab-url PART JS_FILE [--timeout S] [--app NAME], or brave --tab-url PART "
              "--steps STEPS.json [--timeout S] [--step-timeout S] [--app NAME] (it runs in a tab as it "
              "is, so it takes no URL" + (f", and not {' '.join(other)}" if other else "") + ")",
              file=sys.stderr)
        return 2
    if steps:
        return _steps_main(opts)
    try:
        out = run_in_tab(opts["--tab-url"], Path(rest[0]).read_text(),
                         timeout=float(opts.get("--timeout", 40)), app=opts.get("--app", APP))
    except (ValueError, LookupError, Refused) as e:
        print(str(e), file=sys.stderr)
        return 2
    except (TimeoutError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"TAB {out['tab']} WINDOW {out['window']}", file=sys.stderr)
    print(out["result"])
    return 0


def _read_steps(path: Path) -> list:
    """The steps in a JSON file. A step may give "file" for its script and "show_file" for its show
    script, a path beside the steps file. ValueError when the file is not a list of steps."""
    try:
        steps = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} is not readable as JSON ({e})") from e
    if not isinstance(steps, list):
        raise ValueError(f"{path} holds a list of steps")
    out = []
    for s in steps:
        if isinstance(s, dict):
            s = dict(s)
            for key, into in (("file", "script"), ("show_file", "show")):
                if key in s:
                    if into in s:
                        raise ValueError(f"a step gives both {key} and {into}")
                    try:
                        s[into] = (path.parent / str(s.pop(key))).read_text()
                    except OSError as e:
                        raise ValueError(f"the file a step names cannot be read ({e})") from e
        out.append(s)
    return out


def _steps_main(opts: dict) -> int:
    """`brave --tab-url PART --steps FILE`: the result as JSON on stdout. Exit 0 when every step ran,
    3 when it stopped at a gate (the expected stop, with what the page shows), 1 when a step timed
    out or failed (stdout holds what finished and what the page showed), 2 when it refused under
    TAB_RULE or the list or its file was wrong."""
    try:
        steps = _read_steps(Path(opts["--steps"]))
        out = run_steps(opts["--tab-url"], steps, timeout=float(opts.get("--timeout", 120)),
                        step_timeout=float(opts.get("--step-timeout", 20)), app=opts.get("--app", APP))
    except (ValueError, LookupError, Refused) as e:
        print(str(e), file=sys.stderr)
        done = getattr(e, "done", None)
        if done is not None:
            print(json.dumps({"error": str(e), "index": e.index, "done": done}, ensure_ascii=False))
        return 2
    except StepTimeout as e:
        print(str(e), file=sys.stderr)
        print(json.dumps({"error": str(e), "index": e.index, "waiting_for": e.waiting_for,
                          "done": e.done, "page": e.page}, ensure_ascii=False))
        return 1
    except (TimeoutError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(f"TAB {out['tab']} WINDOW {out['window']}", file=sys.stderr)
    print(json.dumps(out, ensure_ascii=False))
    return 3 if out["stopped"] == "gate" else 0


def _upload_main(a: list[str]) -> int:
    opts, rest, i = {}, [], 0
    while i < len(a):
        if a[i] in ("--done", "--settle", "--timeout", "--max-bytes", "--app") and i + 1 < len(a):
            opts[a[i]] = a[i + 1]
            i += 2
        else:
            rest.append(a[i])
            i += 1
    if len(rest) < 3:
        print("usage: brave upload WINDOW SELECTOR FILE... [--done EXPR] [--settle S] [--timeout S] "
              "[--max-bytes N] [--app NAME]", file=sys.stderr)
        return 2
    try:
        out = upload(rest[0], rest[1], rest[2:], app=opts.get("--app", APP), done=opts.get("--done"),
                     settle=float(opts.get("--settle", 4)), timeout=float(opts.get("--timeout", 120)),
                     max_bytes=int(opts.get("--max-bytes", MAX_UPLOAD)))
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    except (TimeoutError, RuntimeError) as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(out))
    return 0
