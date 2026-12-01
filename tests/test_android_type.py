"""android type types only into the app's own field the keyboard serves, never a password, and
android wait-free waits for an awake, unlocked phone nobody is using."""
from __future__ import annotations

import html
import json
import shlex

from claude_human import android, android_type

PKG = "com.example.app"
APP_FOCUS = f"  mCurrentFocus=Window{{1 u0 {PKG}/{PKG}.MainActivity}}"
QUIET_UI = "      mHeadsUpPinnedMode=false\n      mHeadsUpAnimatingAway=false\n"
PINNED_UI = "      mHeadsUpPinnedMode=true\n"
IDLE_POWER = """  mWakefulness=Awake
  mLastInteractivePowerHintTime=79358224 (232958 ms ago)
 mLastUserActivityTime(excludingAttention)=79358224
"""
JUST_USED = """  mWakefulness=Awake
  mLastInteractivePowerHintTime=79728323 (503 ms ago)
 mLastUserActivityTime(excludingAttention)=79728323
"""
ASLEEP = IDLE_POWER.replace("Awake", "Asleep")


def ime(package=PKG, input_type="0x11", shown=True, current=True):
    """`dumpsys input_method` filtered as IME is, laid out as an Android 16 phone printed it: the current
    field's block, a second user's empty one, the input history, then whether the keyboard shows."""
    head = (f"      curEditorInfo:\n        inputType={input_type} imeOptions=0x6 privateImeOptions=null\n"
            f"        packageName={package} autofillId=1073741824 fieldId=2131362000 fieldName=null\n") if current else ""
    return (head + "      curEditorInfo: null\n"
            "      inputType=0x0 imeOptions=0x0 fieldId=0x0 fieldName=null actionId=0 actionLabel=null\n"
            "        packageName=com.example.other autofillId=0 fieldId=0 fieldName=null\n"
            f"      mInputShown={'true' if shown else 'false'}\n")


def tree(text="", focused=True, password=False, pkg=PKG):
    return ("UI hierchary dumped to: /dev/tty<?xml version='1.0' ?><hierarchy rotation=\"0\">"
            f'<node text="Server" resource-id="{pkg}:id/label" class="android.widget.TextView" package="{pkg}" '
            'focused="false" />'
            f'<node text="{html.escape(text, quote=True)}" resource-id="{pkg}:id/address" class="android.widget.EditText" package="{pkg}" '
            f'focused="{str(focused).lower()}" password="{str(password).lower()}" /></hierarchy>')


class Phone:
    """adb as android_type sees it. The field holds `field`, `input keyevent` and `input text` change it
    as the keyboard would, and a list answers once per call in turn and then keeps its last answer."""

    def __init__(self, focus=APP_FOCUS, *, locked=False, systemui=QUIET_UI, power=IDLE_POWER, ime_lines=None,
                 field="", password=False):
        self.focus, self.locked, self.field, self.password, self.calls = focus, locked, field, password, []
        self.answers = {android.SYSTEMUI: _seq(systemui), android.TELEPHONY: _seq("    mCallState=0\n"),
                        android.AUDIO: _seq("- Actual mode = MODE_NORMAL\n"), android.POWER: _seq(power),
                        android_type.WAKE: _seq(power), android_type.IME: _seq(ime() if ime_lines is None else ime_lines)}

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[2:] == ["shell", "dumpsys", "window"]:
            return 0, f"{self.focus}\n  isKeyguardShowing={'true' if self.locked else 'false'}\n"
        if len(argv) == 4 and argv[2] == "shell":
            cmd = argv[3]
            if cmd == android.DUMP:
                return 0, tree(self.field, password=self.password)
            if cmd.startswith("input keyevent "):
                keys = cmd.split()[2:]
                self.field = self.field[:max(0, len(self.field) - keys.count("KEYCODE_DEL"))]
                return 0, ""
            if cmd.startswith("input text "):
                self.field += shlex.split(cmd)[2].replace("%s", " ")
                return 0, ""
            if cmd in self.answers:
                return 0, self.answers[cmd]()
        return 0, ""

    def typed(self):
        return [c[3] for c in self.calls if len(c) == 4 and c[3].startswith(("input text", "input keyevent"))]


def _seq(value):
    items = list(value) if isinstance(value, (list, tuple)) else [value]

    def nxt():
        return items.pop(0) if len(items) > 1 else items[0]
    return nxt


def type_(phone, text, **kw):
    kw.setdefault("sleep", lambda s: None)
    return android_type.checked_type("dev", PKG, text, run=phone, **kw)


def test_types_into_the_apps_own_field_and_reads_its_length_back():
    phone = Phone()
    r = type_(phone, "https://example.org/a b?x=1&y='2'")
    assert r["outcome"] == "success" and r["length"] == len("https://example.org/a b?x=1&y='2'") and r["holds"]
    assert phone.typed() == ["input text " + shlex.quote("https://example.org/a%sb?x=1&y='2'")]
    assert "example.org" not in json.dumps(r), "the report gives the field's length, never its text"


def test_clear_empties_the_field_first():
    phone = Phone(field="old.example")
    r = type_(phone, "new.example", clear=True)
    assert r["outcome"] == "success" and r["cleared"] == 11 and r["holds"] and phone.field == "new.example"
    assert phone.typed()[0] == "input keyevent KEYCODE_MOVE_END " + " ".join(["KEYCODE_DEL"] * 11)
    phone = Phone(field="old")
    assert type_(phone, "new")["holds"] and phone.field == "oldnew", "without clear the text is added"


def test_a_password_field_is_never_typed_into():
    for kind in ("0x81", "0x91", "0xe1", "0x12"):        # text, visible and web password, number password
        phone = Phone(ime_lines=ime(input_type=kind))
        r = type_(phone, "hunter2", wait=0.01)
        assert r["outcome"] == "refused" and "password" in r["why"] and not phone.typed(), kind
    phone = Phone(password=True)
    r = type_(phone, "hunter2")
    assert r["outcome"] == "refused" and "password" in r["why"] and not phone.typed()


def test_the_keyboard_must_serve_this_apps_text_field():
    cases = [(ime(shown=False), "not showing"), (ime(package="com.example.other"), "com.example.other"),
             (ime(input_type="0x0"), "no text field"), (ime(current=False), "could not be read"), ("", "could not be read")]
    for lines, said in cases:
        phone = Phone(ime_lines=lines)
        r = type_(phone, "abc", wait=0.01)
        assert r["outcome"] == "refused" and said in r["why"] and not phone.typed(), (said, r["why"])


def test_waits_for_the_keyboard_and_types_once_it_shows():
    phone = Phone(ime_lines=[ime(shown=False), ime(shown=False), ime()])
    assert type_(phone, "abc")["outcome"] == "success" and phone.field == "abc"


def test_taps_checks_hold_for_typing_too():
    assert type_(Phone(locked=True), "abc") == {"outcome": "refused", "why": "the phone is locked",
                                               "cleared": 0, "length": None, "holds": None}
    shade = Phone(focus="  mCurrentFocus=Window{2 u0 NotificationShade}")
    r = type_(shade, "abc")
    assert r["outcome"] == "refused" and "tapped first" in r["why"] and not shade.typed()
    assert not any("am" in c for c in shade.calls), "typing never starts the app: its field has to be tapped first"
    for phone, said in ((Phone(systemui=PINNED_UI), "heads-up"), (Phone(power=JUST_USED), "was used")):
        r = type_(phone, "abc", wait=0.01)
        assert r["outcome"] == "refused" and said in r["why"] and not phone.typed(), said


def test_a_keyboard_that_closes_before_the_text_goes_in_stops_it():
    # the field is read in between, which takes a couple of seconds: everything is checked once more
    phone = Phone(ime_lines=[ime(), ime(shown=False)])
    r = type_(phone, "abc")
    assert r["outcome"] == "refused" and "not showing" in r["why"] and not phone.typed()


def test_text_adb_cannot_type_is_refused_before_anything_is_read():
    for text, said in (("", "no text"), ("καλημέρα", "printable ASCII"), ("tab\there", "printable ASCII"),
                       ("50%sale", "%s")):
        phone = Phone()
        r = type_(phone, text)
        assert r["outcome"] == "refused" and said in r["why"] and not phone.calls, text


def test_a_field_too_long_to_clear_is_refused():
    phone = Phone(field="x" * (android_type.CLEAR_MAX + 1))
    r = type_(phone, "abc", clear=True)
    assert r["outcome"] == "refused" and "more than clear deletes" in r["why"] and not phone.typed()


def test_served_field_reads_the_current_block_only():
    assert android_type.served_field(ime()) == {"package": PKG, "input_type": 0x11, "shown": True}
    assert android_type.served_field(ime(current=False)) is None
    # a current block that names no package takes none from the history after it
    odd = "      curEditorInfo:\n        inputType=0x1\n      inputType=0x0\n        packageName=x\n      mInputShown=true\n"
    assert android_type.served_field(odd) is None
    assert not android_type.is_password(0x1) and not android_type.is_password(0x21) and android_type.is_password(0x81)


def wait(phone, **kw):
    t = {"now": 0.0}
    kw.setdefault("sleep", lambda s: t.__setitem__("now", t["now"] + s))
    return android_type.wait_free("dev", run=phone, clock=lambda: t["now"], **kw)


def test_wait_free_returns_once_the_phone_is_awake_unlocked_and_untouched():
    r = wait(Phone(power=[JUST_USED, JUST_USED, IDLE_POWER]), idle=90, every=5)
    assert r["outcome"] == "free" and r["waited_s"] == 10.0
    r = wait(Phone(power=JUST_USED), idle=90, until=30, every=5)
    assert r["outcome"] == "timeout" and "was used" in r["why"] and r["waited_s"] >= 30
    assert "screen is off" in wait(Phone(power=ASLEEP), until=0)["why"]
    assert wait(Phone(locked=True), until=0)["why"] == "the phone is locked"
    assert "could not be read" in wait(Phone(power=""), until=0)["why"]


def test_the_command_line_exit_codes(monkeypatch, capsys):
    monkeypatch.setattr(android, "_runner", lambda adb, env: Phone(power=JUST_USED))
    assert android.main(["wait-free", "--serial", "dev", "--until", "0", "--every", "0"]) == 1
    assert capsys.readouterr().out.startswith("TIMEOUT: the phone was used")
    monkeypatch.setattr(android, "_runner", lambda adb, env: Phone(locked=True))
    assert android.main(["type", "--serial", "dev", "--package", PKG, "--text", "abc"]) == 2
    assert "REFUSED: the phone is locked" in capsys.readouterr().out
