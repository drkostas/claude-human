"""Mission Control desktops (spaces) and the windows on them, asked of yabai.

CGWindowList sees only the desktop that is showing (measured: it reported two windows while yabai
reported sixteen), so it answers "can this be rendered right now", never "does this window exist and
where is it". This module asks the second question, through `yabai -m query`, and every command
verifies its effect by asking again, because yabai has exited 0 having done nothing more than once
(the bottled 7.1.x's `space --create` on newer macOS needs a HEAD build; `space --focus` is ignored
during a space animation).

- Labels, never indices, leave this module as an identifier: indices renumber when yabai restarts or
  the user reorders desktops. A space's `uuid` is macOS's own identity and survives both; labels live
  in yabai's memory, so `relabel(uuid, label)` puts a forgotten one back.
- yabai takes a number or a label and never a uuid, so an unnamed desktop can only be named by its number, and
  that number changes when anything else makes or removes a desktop. `create`, `relabel` and `destroy` therefore
  take turns across every program of the user (`_turn`), and each reads back which desktop got the label.
- Nothing works while the console is locked: `query --windows` still lists (stale), but every command
  answers "could not locate the window to act on!". A locked screen also truncates a query's output
  ("[" and nothing after), which raises here as unreadable rather than reading as an empty machine.
- `focus` is the one function that moves the user's screen. Give it exactly one caller. `view_kept` only
  takes the screen back to where the person had it.
"""
from __future__ import annotations

import contextlib
import ctypes
import fcntl
import json
import os
import re
import subprocess
import time
from collections.abc import Iterable, Mapping

YABAI = "/opt/homebrew/bin/yabai"


def _run(args: list[str], *, yabai: str = YABAI, env: Mapping[str, str] | None = None):
    return subprocess.run([yabai, "-m", *args], capture_output=True, text=True, timeout=10, env=env)


def query(what: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict]:
    """Ask yabai, and fail loudly: an empty or truncated answer is an unreadable machine (often a
    locked screen), never an empty one."""
    r = _run(["query", what], yabai=yabai, env=env)
    if r.returncode != 0 or not r.stdout.strip():
        raise RuntimeError(f"yabai query {what}: {r.stderr.strip()[:200] or 'no output'}")
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"yabai query {what}: unreadable answer ({r.stdout.strip()[:20]!r}); "
                           f"the screen may be locked") from None


def _space(*args: str, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> None:
    r = _run(["space", *args], yabai=yabai, env=env)
    if r.returncode != 0:
        raise RuntimeError(f"yabai space {' '.join(args)}: {r.stderr.strip()[:200] or 'failed'}")


#: held by the one program that makes, names or removes a desktop now. One fixed path for the whole Mac on purpose, and
#: not the temporary folder, which can differ from program to program
LOCK = f"/tmp/claude-human-desktops-{os.getuid()}.lock"
#: seconds a program waits for its turn
TURN_S = 30.0


@contextlib.contextmanager
def _turn():
    """The turn to make, name or remove a desktop, which a program that crashed gives back by itself."""
    fd = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        until = time.monotonic() + TURN_S
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= until:
                    raise RuntimeError(f"another program has been changing the desktops for {TURN_S:.0f} s") from None
                time.sleep(0.05)
        yield
    finally:
        os.close(fd)


#: the most displays asked one at a time when the all-desktops query cannot be read
MAX_DISPLAYS = 8


def _spaces_by_display(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict]:
    """The desktops asked one display at a time, until a display does not exist. While the screen is
    locked, yabai answers `query --spaces` with a cut-off list, but `query --spaces --display N`
    still answers in full. Raises when a display did not answer, so the list is never short, and when
    there is none."""
    out: list[dict] = []
    for d in range(1, MAX_DISPLAYS + 1):
        r = _run(["query", "--spaces", "--display", str(d)], yabai=yabai, env=env)
        if r.returncode != 0:
            # only a display that does not exist ends the list: any other failure would leave it short
            if "could not locate display" in r.stderr:
                break
            raise RuntimeError(f"yabai query --spaces --display {d}: {r.stderr.strip()[:200] or 'failed'}")
        try:
            out.extend(json.loads(r.stdout))
        except json.JSONDecodeError:
            raise RuntimeError(f"yabai query --spaces --display {d}: unreadable answer "
                               f"({r.stdout.strip()[:20]!r})") from None
    if not out:
        raise RuntimeError("yabai query --spaces: no display answered")
    return out


def spaces(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict]:
    """Every desktop: {"uuid", "index", "label", "visible"}. The uuid survives a renumbering and a
    yabai restart; the label does not, so record the uuid for anything that must find the desktop
    again later. When the all-desktops answer cannot be read (a locked screen), the desktops are
    asked one display at a time; when that fails too, the first error is raised."""
    try:
        raw = query("--spaces", yabai=yabai, env=env)
    except RuntimeError as first:
        try:
            raw = _spaces_by_display(yabai=yabai, env=env)
        except RuntimeError:
            raise first from None
    return [{"uuid": s["uuid"], "index": s["index"], "label": s.get("label") or "",
             "visible": bool(s.get("is-visible"))} for s in raw]


def windows(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict]:
    """Every window on every desktop — the thing CGWindowList cannot answer."""
    return [{"id": w["id"], "space": w.get("space"), "app": w.get("app") or "",
             "title": w.get("title") or ""} for w in query("--windows", yabai=yabai, env=env)]


def index_of(label: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> int | None:
    """A label's index right now; None when no desktop carries it, never a guess (a plausible number
    would address whatever desktop sits at that position today)."""
    if not label:
        return None
    return next((s["index"] for s in spaces(yabai=yabai, env=env) if s["label"] == label), None)


def _name(uuid: str, label: str, *, yabai: str, env: Mapping[str, str] | None) -> int | None:
    """Put `label` on the desktop `uuid` and return its index; None when no such desktop exists. The caller holds `_turn`.

    The number can still change between the look and the command, because a person or another tool makes and removes
    desktops too. So the desktop that got the label is read back by its uuid, and when it is the wrong one, that one
    gets its own label back and the look is taken again."""
    for _ in range(3):
        before = {s["uuid"]: s for s in spaces(yabai=yabai, env=env)}
        if uuid not in before:
            return None
        if before[uuid]["label"] == label:
            return before[uuid]["index"]
        if not label:                              # a label is taken off by itself, which needs no number
            _space(before[uuid]["label"], "--label", "", yabai=yabai, env=env)
            return before[uuid]["index"]
        said = None
        try:
            _space(str(before[uuid]["index"]), "--label", label, yabai=yabai, env=env)
        except RuntimeError as e:
            said = e
        got = next((s for s in spaces(yabai=yabai, env=env) if s["label"] == label), None)
        if got is not None and got["uuid"] == uuid:
            return got["index"]
        if got is None:
            if said is not None:
                raise said
            continue
        if got["uuid"] in before and before[got["uuid"]]["label"] != label:
            _space(label, "--label", before[got["uuid"]]["label"], yabai=yabai, env=env)
    raise RuntimeError(f"the label {label!r} did not stick on the desktop {uuid}")


def create(label: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> dict:
    """Make a new desktop carrying `label`; returns {"index", "uuid"}. The new desktop is found by
    the delta of uuids, never by "the last index": with two displays the new space is inserted
    mid-sequence and every later index shifts. Refuses a label that already exists, which would make
    every placement built on `index_of` ambiguous."""
    if not label:
        raise ValueError("a desktop needs a label")
    with _turn():
        before = spaces(yabai=yabai, env=env)
        if any(s["label"] == label for s in before):
            raise RuntimeError(f"a desktop labelled {label!r} already exists")
        _space("--create", yabai=yabai, env=env)
        after = spaces(yabai=yabai, env=env)
        new = [s for s in after if s["uuid"] not in {b["uuid"] for b in before}]
        if len(after) != len(before) + 1 or len(new) != 1:
            raise RuntimeError(f"space --create exited 0 but the desktop count went "
                               f"{len(before)} -> {len(after)}; nothing was created")
        idx = _name(new[0]["uuid"], label, yabai=yabai, env=env)
    if idx is None:
        raise RuntimeError(f"created the desktop {new[0]['uuid']}, and it was gone before it had the label {label!r}")
    return {"index": idx, "uuid": new[0]["uuid"]}


def relabel(uuid: str, label: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool:
    """Put `label` back on the desktop macOS knows as `uuid`. False when no such desktop exists any
    more — the one case where "the desktop is gone" is true rather than assumed. Raises when the label
    did not end on that desktop. An empty label takes off the one it has."""
    with _turn():
        return _name(uuid, label, yabai=yabai, env=env) is not None


def _own_label(uuid: str) -> str:
    return "d-" + uuid.split("-")[0].lower()


def label_for(uuid: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> str | None:
    """The label a command can address the desktop `uuid` by: its own, or a stable one made from the
    uuid ("d-<first part>") put on it now when it has none. None when no such desktop exists. yabai
    takes a number or a label, never a uuid, and the number changes under the user's hands."""
    s = next((x for x in spaces(yabai=yabai, env=env) if x["uuid"] == uuid), None)
    if s is None:
        return None
    if s["label"]:
        return s["label"]
    label = _own_label(uuid)
    return label if relabel(uuid, label, yabai=yabai, env=env) else None


def destroy(label: str, uuid: str | None = None, *, yabai: str = YABAI,
            env: Mapping[str, str] | None = None) -> bool:
    """Remove the desktop carrying `label`. True if it is gone afterwards, whether or not it was
    there to begin with, so a cleanup run twice does not fail the second time. macOS refuses to destroy
    the visible space; that raises, because the user may be looking at it.

    Give the `uuid` recorded at creation: then that desktop is removed and never another one. A label it
    lost is put back first, and one that stands on another desktop now is no reason to remove that one.

    A label was once written by a number that had just changed, so it stood on a desktop of the user, and the
    clean-up that trusted the label removed that desktop."""
    with _turn():
        if uuid is None:
            if index_of(label, yabai=yabai, env=env) is None:
                return True
            _space(label, "--destroy", yabai=yabai, env=env)
            return index_of(label, yabai=yabai, env=env) is None
        now = spaces(yabai=yabai, env=env)
        mine = next((s for s in now if s["uuid"] == uuid), None)
        if mine is None:
            return True
        by = mine["label"]
        if not by:
            by = label if all(s["label"] != label for s in now) else _own_label(uuid)
            if _name(uuid, by, yabai=yabai, env=env) is None:
                return True
        _space(by, "--destroy", yabai=yabai, env=env)       # by its label, which no change of the numbers can move
        return all(s["uuid"] != uuid for s in spaces(yabai=yabai, env=env))


def move_to(label: str, index: int, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool:
    """Put the desktop carrying `label` at position `index` (1 first); True once a re-read says so."""
    if index_of(label, yabai=yabai, env=env) == index:
        return True
    _space(label, "--move", str(index), yabai=yabai, env=env)
    return index_of(label, yabai=yabai, env=env) == index


def windows_on(label: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict]:
    """The windows on one labelled desktop; [] for a label no desktop carries, indistinguishable
    from an empty desktop on purpose: both mean nothing of yours is there."""
    idx = index_of(label, yabai=yabai, env=env)
    return [] if idx is None else [w for w in windows(yabai=yabai, env=env) if w["space"] == idx]


def visible_label(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> str:
    """The label of the desktop the user is looking at."""
    return next((s["label"] for s in spaces(yabai=yabai, env=env) if s["visible"]), "")


def focus(index: int, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool:
    """Show the desktop at `index`; True once it is actually the visible one. The only function here
    that moves the user's screen: give it one caller, and have that caller ask first. Verified,
    because macOS ignores a focus request during a space animation and yabai still exits 0.

    A desktop that is already the visible one is shown, so it is True. yabai answers that request
    with an error ("cannot focus an already focused space"), and raising on it made a caller that
    shows the same desktop again (a person coming back to a view) fail with the desktop in front.
    The check below decides, as for any other focus."""
    try:
        _space("--focus", str(index), yabai=yabai, env=env)
    except RuntimeError as e:
        if "already focused" not in str(e):
            raise
    return any(s["visible"] and s["index"] == index for s in spaces(yabai=yabai, env=env))


#: how long `view_kept` waits for the jump, which comes up to a second after the window
JUMP_S = 1.0


def _view(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> tuple[list[str], tuple | None] | None:
    """What the person looks at: (the desktops shown, the one with the focus last; (id, app) of the window in front or
    None). None when yabai did not answer."""
    try:
        places = query("--spaces", yabai=yabai, env=env)
        front = next((w for w in query("--windows", yabai=yabai, env=env) if w.get("has-focus")), None)
        shown = [s["uuid"] for s in sorted(places, key=lambda s: bool(s.get("has-focus"))) if s.get("is-visible")]
        return shown, (front["id"], front.get("app")) if front else None
    except Exception:  # noqa: BLE001 - not answering, or half an answer, is unknown
        return None


def _person_idle() -> float | None:
    from . import keep_active   # noqa: PLC0415
    return keep_active.person_idle(keep_active.idle_seconds(), keep_active.DEFAULT_STATE)


@contextlib.contextmanager
def view_kept(app: str, *, idle=_person_idle, wait: float = JUMP_S, step: float = 0.2, only_untouched: bool = False,
              leave=None, yabai: str = YABAI, env: Mapping[str, str] | None = None):
    """Work on windows of `app` that stand on other desktops, and leave the person the desktop they look at.

    macOS shows another desktop by itself when an app comes to the front whose windows are elsewhere (a browser that made
    a window for another desktop does this, up to a second later), and when a hidden window is shown again (a page that
    asks for the keyboard does this). This remembers what is shown, and after the block shows it again, with the
    window that was in front.

    A person who changed the desktop during the block keeps theirs: when they used the keyboard or the mouse meanwhile, or
    when that cannot be read, the screen is only taken back from a window of `app`. In a block of more than a second or
    two they may have gone to a window of `app` themselves, so say `only_untouched` there, and any input leaves the
    screen alone. `leave` is asked after the block, and True leaves it too: it is for a caller who knows that the screen
    was moved on purpose meanwhile, without a key, such as for a person who looks from a phone. Nothing is raised when
    yabai is missing or silent; the screen then stays as it is."""
    since = time.monotonic()        # before the look, which takes a while: a key pressed during it is the person's too
    before = _view(yabai=yabai, env=env)
    try:
        yield
    finally:
        if before is not None:
            with contextlib.suppress(Exception):
                _take_back(before, None if only_untouched else app, since, idle, wait, step, leave, yabai, env)


def _take_back(before, app, since, idle, wait, step, leave, yabai, env) -> None:
    shown, front = before
    until = time.monotonic() + wait
    while True:
        now = _view(yabai=yabai, env=env)
        if now is None:
            return
        gone = [u for u in shown if u not in now[0]]
        if gone or time.monotonic() >= until:
            break
        time.sleep(step)
    if not gone or (leave is not None and leave()):
        return
    away = idle()
    untouched = away is not None and away >= time.monotonic() - since
    if not untouched and (app is None or now[1] is None or now[1][1] != app):
        return
    index = {s["uuid"]: s["index"] for s in spaces(yabai=yabai, env=env)}
    for uuid in gone:
        if uuid in index:
            focus(index[uuid], yabai=yabai, env=env)
    if front is not None:
        now = _view(yabai=yabai, env=env)
        if now is not None and now[1] != front:
            focus_window(front[0], yabai=yabai, env=env)


# ----------------------------------------------------------------------------- one window

def all_windows(*, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> list[dict] | None:
    """yabai's full record of every window (frame, pid, app, title, space, has-ax-reference...), or
    None when yabai did not answer. `windows()` keeps only the id, space, app and title; this keeps
    the frame, which every size check needs."""
    try:
        return query("--windows", yabai=yabai, env=env)
    except Exception:  # noqa: BLE001 - not answering is unknown, never "no windows"
        return None


def space_of_window(window_id: int | None, *, yabai: str = YABAI,
                    env: Mapping[str, str] | None = None) -> str | None:
    """The uuid of the desktop a window is on, or None when it is unknown."""
    if window_id is None:
        return None
    try:
        w = next((w for w in windows(yabai=yabai, env=env) if w["id"] == window_id), None)
        if w is None:
            return None
        return next((s["uuid"] for s in spaces(yabai=yabai, env=env) if s["index"] == w["space"]), None)
    except Exception:  # noqa: BLE001 - not answering is unknown
        return None


def _said(r) -> str:
    return ((r.stderr or r.stdout or "").strip() if r is not None else "yabai did not answer")[:200]


def _window_cmd(window_id: int, *args: str, yabai: str = YABAI, env: Mapping[str, str] | None = None):
    try:
        return _run(["window", str(int(window_id)), *args], yabai=yabai, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None


def focus_window(window_id: int, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool:
    """Bring one window to the front, on its own desktop: True once yabai says it has the focus. Like
    `focus`, it moves the user's screen, so give it one caller that asks first. A click sent through a
    screen-sharing view lands only on a window in front on the visible desktop, which is what this is for.
    Verified, because yabai can exit 0 while macOS refuses the focus."""
    _window_cmd(window_id, "--focus", yabai=yabai, env=env)
    try:
        w = query("--windows", yabai=yabai, env=env)
    except RuntimeError:
        return False
    return any(x.get("id") == int(window_id) and x.get("has-focus") for x in w)


#: how move_window's reason starts when yabai has lost the window (see `lost`)
LOST = "yabai has lost this window"


def _locates(window_id: int, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool | None:
    try:
        r = _run(["query", "--windows", "--window", str(int(window_id))], yabai=yabai, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.returncode == 0 and bool(r.stdout.strip())


def lost(window_id: int, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> bool | None:
    """True when yabai has lost a window: its full list still holds the id, but a query or command
    for that one id answers "could not locate", while another window of the list can be found. No
    command reaches such a window until yabai sees it again (often never), so a caller that must
    move it needs another route, such as opening the content in a new window. False when it can be
    found or is not listed; None when that cannot be told (yabai not answering, a locked screen,
    or no other window that can be found)."""
    ws = all_windows(yabai=yabai, env=env)
    if ws is None:
        return None
    if not any(w.get("id") == int(window_id) for w in ws):
        return False
    one = _locates(window_id, yabai=yabai, env=env)
    if one is not False:
        return None if one is None else False
    # ⭐ several windows can be lost at once, so any other window that can be found will do
    for w in ws:
        if w.get("id") != int(window_id) and _locates(w["id"], yabai=yabai, env=env):
            return True
    return None


#: the framework whose window server call says whether a window is shown (private to macOS, so it may go away)
SKYLIGHT = "/System/Library/PrivateFrameworks/SkyLight.framework/SkyLight"


def shown(window_ids: Iterable[int], *, library: str = SKYLIGHT) -> dict[int, bool | None]:
    """Whether each window is shown on its desktop, also while another desktop is the visible one.

    An app can keep a window without showing it (a browser window made hidden, a minimized window). `query
    --windows` lists it with a desktop and a frame like any other, the person sees nothing of it, and yabai
    answers "could not locate" when it is told to move it, which `lost` cannot tell from a window that yabai
    has lost track of. True for a window that is shown, False for one that is not, None when macOS did not say
    (no window server session, or a macOS without the call), and None is never "hidden". A number that is no
    window reads as False too, so ask about windows that a listing has just given."""
    ids = [int(w) for w in window_ids]
    unknown: dict[int, bool | None] = dict.fromkeys(ids)
    try:
        sl = ctypes.CDLL(library)
        connection = sl.SLSMainConnectionID()
        ask = sl.SLSWindowIsOrderedIn
    except (OSError, AttributeError):
        return unknown
    if not connection:
        return unknown
    out = unknown
    for w in ids:
        answer = ctypes.c_uint8(UNSAID)
        if ask(ctypes.c_int(connection), ctypes.c_uint32(w), ctypes.byref(answer)) == 0 and answer.value in (0, 1):
            out[w] = answer.value == 1
    return out


#: what the answer holds before macOS writes it, so a call that writes nothing is not read as "hidden"
UNSAID = 255


def move_window(window_id: int, uuid: str, *, yabai: str = YABAI,
                env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Move one window onto the desktop macOS knows as `uuid`: ("success" | "failure" | "unknown",
    why). Success only when a re-read says so, and a failure carries yabai's own words: on a locked
    screen yabai answers "could not locate the window to act on!" for every window, and a failure
    recorded without that reason cannot be told from a real one. When yabai has lost the window
    (`lost`), the reason starts with LOST, so a caller can choose another route."""
    try:
        label = label_for(uuid, yabai=yabai, env=env)    # by its label, never its number
    except Exception as e:  # noqa: BLE001
        return "unknown", f"yabai could not list the desktops: {str(e)[:160]}"
    if label is None:
        return "failure", f"no desktop {uuid} exists any more"
    said = _said(_window_cmd(window_id, "--space", label, yabai=yabai, env=env))
    where = space_of_window(int(window_id), yabai=yabai, env=env)
    if where is None:
        return "unknown", said or "the window could not be found after the move"
    if where == uuid:
        return "success", ""
    why = said or f"the window is still on {where}"
    if lost(window_id, yabai=yabai, env=env):
        why = f"{LOST}: {why}"
    return "failure", why


def expect(app: str, uuid: str, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> str | None:
    """Tell yabai that the next window `app` opens belongs on the desktop `uuid`, so it is made there and never shows on
    the one in front. Returns the label to give `unexpect` once the window is there (or is not coming), None when yabai
    could not be told. The next window is any window of the app, so call this just before making it."""
    label = f"expect-{os.getpid()}-{time.monotonic_ns()}"
    try:
        index = next((s["index"] for s in spaces(yabai=yabai, env=env) if s.get("uuid") == uuid), None)
        if index is None:
            return None
        r = _run(["rule", "--add", "--one-shot", f"label={label}", "app=^" + re.escape(app).replace("\\ ", " ") + "$",
                  f"space={index}"], yabai=yabai, env=env)
    except Exception:  # noqa: BLE001 - no yabai, or no answer
        return None
    return label if r.returncode == 0 else None


def unexpect(label: str | None, *, yabai: str = YABAI, env: Mapping[str, str] | None = None) -> None:
    """Take back what `expect` said. Harmless when the window came, since yabai drops the rule then."""
    if label:
        try:
            _run(["rule", "--remove", label], yabai=yabai, env=env)
        except Exception:  # noqa: BLE001
            pass


def close_window(window_id: int, *, wait: float = 6.0, window_ids=None, yabai: str = YABAI,
                 env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Close one window with its own close button (through yabai), never its app: (outcome, why).
    Success only when the window server no longer lists the id (`window_ids`, by default
    claude_human.screenshot.window_ids); an app that asks first (unsaved work) keeps its window, and
    that is a failure in its own words, never a forced quit."""
    import time   # noqa: PLC0415
    if window_ids is None:
        from claude_human.screenshot import window_ids   # noqa: PLC0415
    said = _said(_window_cmd(window_id, "--close", yabai=yabai, env=env))
    deadline = time.time() + wait
    while time.time() < deadline:
        ids = window_ids()
        if ids is not None and int(window_id) not in ids:
            return "success", ""
        time.sleep(0.5)
    return "failure", said or "the window is still open"


# ----------------------------------------------------------------------------- window size

def screens() -> list[tuple[tuple, tuple]] | None:
    """Each screen's (frame, usable area) as (x, y, w, h) in Cocoa's coordinates, origin bottom
    left. The usable area leaves out the menu bar and the Dock. None when AppKit cannot say."""
    try:
        import AppKit   # noqa: PLC0415 - only the size checks need it
        out = []
        for s in AppKit.NSScreen.screens():
            f, v = s.frame(), s.visibleFrame()
            out.append(((f.origin.x, f.origin.y, f.size.width, f.size.height),
                        (v.origin.x, v.origin.y, v.size.width, v.size.height)))
        return out or None
    except Exception:  # noqa: BLE001 - no answer is unknown
        return None


def fill_frame(window: dict, found: list[tuple[tuple, tuple]] | None = None) -> dict | None:
    """Pure with `found`. The frame that fills the usable area of the screen this window is on, in
    yabai's coordinates (origin top left), or None when that is unknown. Terminals open new windows
    at a small default size in a corner; this is the size a window "filling the screen beside the
    Dock" has."""
    found = screens() if found is None else found
    fr = (window or {}).get("frame") or {}
    if not found or not fr:
        return None
    main_h = found[0][0][3]          # Cocoa measures y up from the bottom of the first screen
    cx, cy = fr.get("x", 0) + fr.get("w", 0) / 2, fr.get("y", 0) + fr.get("h", 0) / 2
    for (fx, fy, fw, fh), (vx, vy, vw, vh) in found:
        top = main_h - (fy + fh)
        if fx <= cx < fx + fw and top <= cy < top + fh:
            return {"x": vx, "y": main_h - (vy + vh), "w": vw, "h": vh}
    return None


def fills(window: dict, target: dict | None, slack: float = 2.0) -> bool | None:
    """Pure. Whether the window already has this frame; None when the target is unknown."""
    fr = (window or {}).get("frame") or {}
    if target is None or not fr:
        return None
    return all(abs(fr.get(k, -1e9) - target[k]) <= slack for k in ("x", "y", "w", "h"))


def frame_window(window_id: int, target: dict, *, fallback=None, yabai: str = YABAI,
                 env: Mapping[str, str] | None = None) -> tuple[str, str]:
    """Give one window this frame: (outcome, why). Success only when a re-read says it has it.

    yabai can lose a window: it stays in its list with an empty title while every command answers
    "could not locate the window". For that case, pass `fallback(window_id, target)`, which sets the
    frame through the app's own scripting and returns the frame it reads back (or None when the app
    does not know the window); a terminal's window bounds are the usual one."""
    said = []
    for flag, arg in (("--move", f"abs:{int(target['x'])}:{int(target['y'])}"),
                      ("--resize", f"abs:{int(target['w'])}:{int(target['h'])}")):
        said.append(_said(_window_cmd(window_id, flag, arg, yabai=yabai, env=env))[:160])
    ws = all_windows(yabai=yabai, env=env)
    w = next((w for w in (ws or []) if w.get("id") == int(window_id)), None)
    if w is not None and fills(w, target):
        return "success", ""
    if fallback is not None:
        got = fallback(int(window_id), target)
        if got is not None:
            return (("success", "") if fills({"frame": got}, target) else
                    ("failure", "; ".join(s for s in said if s) or f"the window is {got}"))
    if ws is None:
        return "unknown", "yabai could not list the windows"
    if w is None:
        return "unknown", "; ".join(s for s in said if s) or "the window could not be found"
    return "failure", "; ".join(s for s in said if s) or f"the window is {w.get('frame')}"
