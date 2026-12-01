"""Type into an Android app's field over adb, and wait for the phone to be free, behind tap's checks.

`adb shell input` can type, but text typed while another window has the keyboard goes to that window,
and text typed while the person is using the phone races them. `checked_type` waits for the same
conditions as `android.checked_tap` (the app's own window has focus, no banner shows, no call rings or
runs, nobody has touched the phone for `idle` seconds), and also for the keyboard to show for one of
this app's own text fields (`dumpsys input_method`'s current editor). It never types into a password
field, by the field's input type or the view tree's password flag: a password is the person's to type.
`clear` empties the field first. It then reads the field back and reports its length and whether it
holds the text, never the text itself.

`adb shell input text` types printable ASCII only, and turns `%s` into a space, so other text is
refused with the reason rather than typed wrong.

`wait_free` waits until the phone is awake, unlocked and has not been touched for `idle` seconds, or
until `until` seconds have passed, so a script can wait for the person to put the phone down in one
command before it taps or types.

    claude-human android type --serial HOST:PORT --package com.example.app --text "https://example.org" [--clear]
    claude-human android wait-free --serial HOST:PORT [--idle 90] [--until 3600]
"""
from __future__ import annotations

import re
import shlex
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping

from claude_human import android

#: the input method's current field and whether its keyboard shows, filtered on the phone
IME = "dumpsys input_method | grep -E 'curEditorInfo:|inputType=|packageName=|mInputShown='"
#: whether the screen is on, the last input on the phone's uptime clock, and lines that give that clock's now
WAKE = "dumpsys power | grep -E 'mWakefulness=|mLastUserActivityTime|ms ago'"
#: the most characters `clear` deletes; a field holding more is refused
CLEAR_MAX = 500


def typable(text: str) -> str | None:
    """Pure. Why `adb shell input text` cannot type `text` as it is, or None."""
    if not text:
        return "there is no text to type"
    odd = sorted({c for c in text if not 32 <= ord(c) <= 126})
    if odd:
        return f"adb's input text types printable ASCII only, and the text holds {', '.join(map(repr, odd[:5]))}"
    if "%s" in text:
        return "the text holds %s, which adb's input text turns into a space"
    return None


def served_field(ime: str) -> dict | None:
    """Pure. {"package", "input_type", "shown"} of the field the input method serves now, from IME's
    lines, or None when they do not say. The first `curEditorInfo:` block is the current field; the
    lines after it are the input history, so its own input type and package are the next of each."""
    lines = [line.strip() for line in ime.splitlines()]
    shown = next((line.split("=", 1)[1] == "true" for line in lines if line.startswith("mInputShown=")), None)
    if "curEditorInfo:" not in lines:
        return None
    kind = package = None
    for line in lines[lines.index("curEditorInfo:") + 1:]:
        if line.startswith("inputType="):
            if kind is not None:
                break                       # the next field's line: this one named no package
            m = re.match(r"inputType=0x([0-9a-fA-F]+)", line)
            kind = int(m.group(1), 16) if m else None
        elif line.startswith("packageName="):
            package = line.split("=", 1)[1].split()[0]
            break
    if kind is None or package is None or shown is None:
        return None
    return {"package": package, "input_type": kind, "shown": shown}


def is_password(input_type: int) -> bool:
    """Pure. Whether an Android input type is a password field: a text password, a visible or web
    password, or a number password."""
    kind, variation = input_type & 0xF, input_type & 0xFF0
    return (kind == 1 and variation in (0x80, 0x90, 0xE0)) or (kind == 2 and variation == 0x10)


def field_why(field: dict | None, package: str) -> str | None:
    """Pure. Why the keyboard is not ready for text into `package`'s field, or None."""
    if field is None:
        return "the field the keyboard serves could not be read (dumpsys input_method)"
    if not field["shown"]:
        return f"the keyboard is not showing, so no field of {package} is ready for text (tap the field first)"
    if field["package"] != package:
        return f"the keyboard serves a field of {field['package']}, not of {package}"
    if field["input_type"] == 0:
        return "the keyboard serves no text field"
    if is_password(field["input_type"]):
        return "the field is a password field, and a password is the person's to type"
    return None


def focused_field(xml: str | None, package: str) -> dict | None:
    """Pure. {"text", "password", "id"} of the focused node of `package` in a uiautomator dump, or None."""
    if not xml or "<hierarchy" not in xml:
        return None
    try:
        root = ET.fromstring(xml[xml.index("<hierarchy"):])
    except ET.ParseError:
        return None
    for n in root.iter("node"):
        if n.get("focused") == "true" and n.get("package") == package:
            return {"text": n.get("text", ""), "password": n.get("password") == "true", "id": n.get("resource-id", "")}
    return None


def _why(serial: str, package: str, run, idle: float, sleep) -> str | None:
    """Why typing into `package` is not safe now (tap's checks, then the keyboard's field), or None."""
    why = android.why_not(serial, package, 0, run, idle=idle, still=False, sleep=sleep)
    return why or field_why(served_field(android._read(serial, run, IME) or ""), package)


def checked_type(serial: str, package: str, text: str, *, clear: bool = False, idle: float = 3.0,
                 wait: float = 10.0, settle: float = 0.5, adb: str = android.ADB,
                 env: Mapping[str, str] | None = None, run=None, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Type `text` into the focused field of `package` on the device `serial` once every check holds.

    {"outcome": "success" | "refused", "why", "cleared", "length", "holds"}. Nothing is typed on a
    refusal: text adb cannot type, a locked phone, the app not in front (it is never started here: a
    field has to be tapped first), a password field, or a check that did not hold within `wait`
    seconds (its reason). `cleared` is how many characters `clear` deleted. After `settle` seconds the
    field is read back: `length` is its length, and `holds` whether it is the text (with `clear`) or
    contains it, both None when it could not be read."""
    run = run or android._runner(adb, env)
    report: dict = {"outcome": "refused", "why": "", "cleared": 0, "length": None, "holds": None}
    if why := typable(text):
        report["why"] = why
        return report
    if android.locked(serial, run):
        report["why"] = "the phone is locked"
        return report
    now = android.focus(serial, run)
    if package not in now:
        report["why"] = f"{package} does not have focus ({now or 'nothing focused'}), and a field has to be tapped first"
        return report
    end = clock() + wait
    while (why := _why(serial, package, run, idle, sleep)) is not None:
        if clock() >= end:
            report["why"] = why
            return report
        sleep(0.5)
    field = focused_field(android._read(serial, run, android.DUMP), package)
    if field is not None and field["password"]:
        report["why"] = "the field is a password field, and a password is the person's to type"
        return report
    if clear:
        if field is None:
            report["why"] = "the focused field could not be read, so it cannot be cleared"
            return report
        if len(field["text"]) > CLEAR_MAX:
            report["why"] = f"the field holds {len(field['text'])} characters, more than clear deletes ({CLEAR_MAX})"
            return report
    # the dump takes a couple of seconds: focus, banners, calls and the keyboard once more, right before typing
    if (why := _why(serial, package, run, 0, sleep)) is not None:
        report["why"] = why
        return report
    if clear and field["text"]:
        keys = " ".join(["KEYCODE_MOVE_END", *["KEYCODE_DEL"] * len(field["text"])])
        code, said = run(["-s", serial, "shell", f"input keyevent {keys}"])
        if code != 0:
            report["why"] = f"adb could not clear the field: {said.strip()[:200]}"
            return report
        report["cleared"] = len(field["text"])
    code, said = run(["-s", serial, "shell", f"input text {shlex.quote(text.replace(' ', '%s'))}"])
    if code != 0:
        report["why"] = f"adb could not type: {said.strip()[:200]}"
        return report
    report.update(outcome="success", why=f"typed {len(text)} characters into {package}")
    sleep(settle)
    back = focused_field(android._read(serial, run, android.DUMP), package)
    if back is not None:
        report["length"] = len(back["text"])
        report["holds"] = back["text"] == text if clear else text in back["text"]
    return report


def free_why(power: str, shut: bool, idle: float) -> str | None:
    """Pure. Why the phone is not free for a script now (screen off, locked, or used within `idle` seconds), or None."""
    wake = re.search(r"mWakefulness=(\w+)", power)
    if wake is None:
        return "whether the screen is on could not be read (dumpsys power)"
    if wake.group(1) != "Awake":
        return f"the screen is off ({wake.group(1)})"
    if shut:
        return "the phone is locked"
    quiet = android.idle_s(power)
    if quiet is None:
        return "the time of the last input could not be read"
    if quiet < idle:
        return f"the phone was used {quiet:.0f} s ago (free means {idle:g} s without input)"
    return None


def wait_free(serial: str, *, idle: float = 90.0, until: float = 3600.0, every: float = 5.0,
              adb: str = android.ADB, env: Mapping[str, str] | None = None, run=None,
              sleep=time.sleep, clock=time.monotonic) -> dict:
    """Wait until the phone is awake, unlocked and untouched for `idle` seconds, reading it every `every`
    seconds, for at most `until` seconds. {"outcome": "free" | "timeout", "why", "waited_s"}: at the
    deadline `why` is the last reason it was not free."""
    run = run or android._runner(adb, env)
    start = clock()
    while True:
        why = free_why(android._read(serial, run, WAKE) or "", android.locked(serial, run), idle)
        waited = round(clock() - start, 1)
        if why is None:
            return {"outcome": "free", "why": f"awake, unlocked and untouched for {idle:g} s", "waited_s": waited}
        if clock() - start >= until:
            return {"outcome": "timeout", "why": why, "waited_s": waited}
        sleep(every)


def summary(report: dict) -> str:
    """Pure. One line for a person: what was typed or why not."""
    if report["outcome"] != "success":
        return report["why"]
    parts = [report["why"]]
    if report["cleared"]:
        parts.append(f"cleared {report['cleared']} first")
    if report["length"] is not None:
        parts.append(f"the field holds {report['length']} characters"
                     + ("" if report["holds"] else ", and not the text typed"))
    return "; ".join(parts)
