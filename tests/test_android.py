"""android.tap taps only when the tap can land where it is meant to, and reads the screen back."""
from __future__ import annotations

import json
import os
import subprocess
import sys

from claude_human import android

PKG = "com.example.app"
APP_FOCUS = f"  mCurrentFocus=Window{{1 u0 {PKG}/{PKG}.MainActivity}}"
SHADE = "  mCurrentFocus=Window{2 u0 NotificationShade}"
#: SystemUI's heads-up lines with no banner, as an Android 16 phone printed them (filtered by SYSTEMUI)
QUIET_UI = """      mHeadsUpPinnedMode=false
      mHeadsUpAnimatingAway=false
      HeadsUpManager state:
        mTouchableRegion=SkRegion()
        mTouchableRegion=SkRegion((0,0,1272,141)(597,141,675,177))
"""
#: dumpsys power's lines when the last input was four minutes ago, as printed on the same phone
IDLE_POWER = """  mLastWakeTime=77850373 (1740809 ms ago)
  mLastInteractivePowerHintTime=79358224 (232958 ms ago)
 mLastUserActivityTime(excludingAttention)=79358224
"""
JUST_USED = """  mLastInteractivePowerHintTime=79728323 (503 ms ago)
 mLastUserActivityTime(excludingAttention)=79728323
"""
FRAME = "        1272        2772           1           1\n14103952\n"
UNRESOLVED = "Starting: Intent { act=android.intent.action.MAIN }\nError: Activity not started, unable to resolve Intent\n"
#: what `am start -n` printed for a launcher activity the package manager had just named
MISSING = ("Starting: Intent { cmp=com.viber.voip/.WelcomeActivity }\n"
           "Error: Activity class {com.viber.voip/com.viber.voip.WelcomeActivity} does not exist.\n")


def dump(*items: str) -> str:
    nodes = "".join(f'<node text="{t}" content-desc="" />' for t in items)
    return f"<?xml version='1.0' ?><hierarchy rotation=\"0\">{nodes}</hierarchy>"


class Fake:
    """adb as the tap sees it: each read answered by what it asks for. A list answers once per call
    in turn and then keeps its last answer."""

    def __init__(self, focuses, locked=False, launcher=f"{PKG}/.MainActivity", *, systemui=QUIET_UI,
                 telephony="    mCallState=0\n    mCallState=0\n", audio="- Actual mode = MODE_NORMAL\n",
                 power=IDLE_POWER, bands=("a" * 32,), dumps=(dump("Inbox"),), am=None):
        self.focuses, self.locked, self.launcher, self.calls = list(focuses), locked, launcher, []
        self.am = am or (lambda argv: (0, "Starting: Intent { cmp=x }\n") if "-n" in argv else (0, UNRESOLVED))
        self.answers = {android.SYSTEMUI: _seq(systemui), android.TELEPHONY: _seq(telephony),
                        android.AUDIO: _seq(audio), android.POWER: _seq(power), android.FRAME: _seq(FRAME),
                        android.DUMP: _seq(dumps)}
        self.bands = _seq(bands)

    def __call__(self, argv):
        self.calls.append(list(argv))
        if argv[2:] == ["shell", "dumpsys", "window"]:
            f = self.focuses[0] if len(self.focuses) == 1 else self.focuses.pop(0)
            return 0, f"{f}\n  isKeyguardShowing={'true' if self.locked else 'false'}\n"
        if argv[2:5] == ["shell", "am", "start"]:
            return self.am(argv)
        if "resolve-activity" in argv:
            return 0, f"priority=0\n{self.launcher}\n" if self.launcher else "No activity found\n"
        if len(argv) == 4 and argv[2] == "shell":
            if argv[3] in self.answers:
                return 0, self.answers[argv[3]]()
            if argv[3].startswith("screencap | tail"):
                return 0, f"{self.bands()}  -\n"
        return 0, ""

    def taps(self):
        return [c for c in self.calls if "tap" in c]

    def starts(self):
        return [c for c in self.calls if "start" in c]


def _seq(value):
    items = list(value) if isinstance(value, (list, tuple)) else [value]

    def nxt():
        return items.pop(0) if len(items) > 1 else items[0]
    return nxt


def tap(f, **kw):
    kw.setdefault("sleep", lambda s: None)
    return android.checked_tap("dev", PKG, 10, 20, run=f, **kw)


def test_taps_when_the_app_has_focus():
    f = Fake([APP_FOCUS])
    assert android.tap("dev", PKG, 10, 20, run=f, sleep=lambda s: None)[0] == "success"
    assert f.taps() == [["-s", "dev", "shell", "input", "tap", "10", "20"]] and not f.starts()


def test_a_shade_over_the_app_is_not_focus():
    f = Fake([SHADE])
    outcome, why = android.tap("dev", PKG, 10, 20, run=f, wait=0.01, sleep=lambda s: None)
    assert outcome == "refused" and "NotificationShade" in why and not f.taps()


def test_brings_the_app_forward_with_am_start_never_monkey():
    f = Fake([SHADE, SHADE, APP_FOCUS])
    assert android.tap("dev", PKG, 1, 2, run=f, sleep=lambda s: None, open_and_tap=True)[0] == "success"
    assert f.starts() == [["-s", "dev", "shell", "am", "start", "-n", f"{PKG}/.MainActivity"]]
    assert not any("monkey" in c for c in f.calls) and len(f.taps()) == 1


def test_an_app_it_had_to_open_is_opened_and_not_tapped():
    # The point was aimed at the screen the caller saw, and that was not this app's screen, so a tap after
    # opening the app would land on a screen nobody has looked at. It opens the app and stops there.
    other = "  mCurrentFocus=Window{3 u0 com.example.other/com.example.other.UsageActivity}"
    f = Fake([other, other, APP_FOCUS])
    r = tap(f)
    assert r["outcome"] == "refused" and not f.taps()
    assert r["launched"].startswith("activity") and len(f.starts()) == 1
    assert f"{PKG}/{PKG}.MainActivity" in r["focus_after"]
    assert "not tapped" in r["why"] and f"{PKG}/{PKG}.MainActivity" in r["why"] and "Read the screen again" in r["why"]
    outcome, why = android.tap("dev", PKG, 10, 20, run=Fake([other, other, APP_FOCUS]), sleep=lambda s: None)
    assert outcome == "refused" and "not tapped" in why


def test_open_and_tap_keeps_the_old_way_when_asked():
    other = "  mCurrentFocus=Window{3 u0 com.example.other/com.example.other.UsageActivity}"
    f = Fake([other, other, APP_FOCUS])
    r = tap(f, open_and_tap=True)
    assert r["outcome"] == "success" and len(f.taps()) == 1 and r["launched"].startswith("activity")


def test_an_app_already_in_front_is_tapped_without_opening_it():
    f = Fake([APP_FOCUS])
    r = tap(f)
    assert r["outcome"] == "success" and len(f.taps()) == 1 and r["launched"] is None and not f.starts()


def test_a_locked_phone_or_no_launcher_is_refused():
    f = Fake([APP_FOCUS], locked=True)
    assert android.tap("dev", PKG, 1, 2, run=f) == ("refused", "the phone is locked") and not f.taps()
    f = Fake([SHADE], launcher="")
    assert android.tap("dev", PKG, 1, 2, run=f)[0] == "refused" and not f.taps()


def test_a_heads_up_banner_is_refused_though_the_app_has_focus():
    # a banner takes no focus: mCurrentFocus still names the app while one shows
    for ui, words in ((QUIET_UI.replace("mHeadsUpPinnedMode=false", "mHeadsUpPinnedMode=true"), "pinned"),
                      (QUIET_UI.replace("mHeadsUpAnimatingAway=false", "mHeadsUpAnimatingAway=true"), "leaving"),
                      (QUIET_UI + "      isHeadsUpState()=true isPinned()=true\n", "heads-up"),
                      (QUIET_UI.replace("SkRegion()", "SkRegion((0,0,1272,420))", 1), "takes touches")):
        f = Fake([APP_FOCUS], systemui=ui)
        r = tap(f, wait=0)
        assert r["outcome"] == "refused" and words in r["why"] and not f.taps(), (words, r)


def test_the_heads_up_reading_of_a_quiet_screen():
    assert android.heads_up(QUIET_UI) is None
    assert android.heads_up("") is None


def test_a_call_is_refused_by_its_call_state_or_its_audio_mode():
    f = Fake([APP_FOCUS], telephony="    mCallState=0\n    mCallState=2\n")
    r = tap(f, wait=0)
    assert r["outcome"] == "refused" and "call state 2" in r["why"] and not f.taps()
    f = Fake([APP_FOCUS], audio="- Requested mode = MODE_IN_COMMUNICATION\n- Actual mode = MODE_IN_COMMUNICATION\n")
    r = tap(f, wait=0)   # a call an app makes over the internet leaves the SIMs' state at 0
    assert r["outcome"] == "refused" and "MODE_IN_COMMUNICATION" in r["why"] and not f.taps()


def test_the_phone_in_use_is_waited_for_then_refused():
    assert android.idle_s(IDLE_POWER) == 232.958 and android.idle_s(JUST_USED) == 0.503
    assert android.idle_s("") is None
    f = Fake([APP_FOCUS], power=JUST_USED)
    r = tap(f, wait=0)
    assert r["outcome"] == "refused" and "0.5 s ago" in r["why"] and not f.taps()
    f = Fake([APP_FOCUS], power=[JUST_USED, IDLE_POWER])
    clock = iter(range(100))
    assert tap(f, wait=5, clock=lambda: next(clock))["outcome"] == "success" and len(f.taps()) == 1


def test_a_screen_still_moving_around_the_point_is_refused():
    f = Fake([APP_FOCUS], bands=("a" * 32, "b" * 32, "c" * 32, "d" * 32))
    r = tap(f, wait=0)
    assert r["outcome"] == "refused" and "still moving" in r["why"] and not f.taps()
    hashed = [c[3] for c in f.calls if len(c) == 4 and c[3].startswith("screencap | tail")]
    assert hashed[0] == f"screencap | tail -c +{16 + 0 * 1272 * 4 + 1} | head -c {140 * 1272 * 4} | md5sum"


def test_the_frame_header_is_measured_not_assumed():
    assert android.frame("dev", Fake([APP_FOCUS])) == (1272, 2772, 4, 16)
    f = Fake([APP_FOCUS])
    f.answers[android.FRAME] = lambda: "  100  50  1  4278190080\n20012\n"   # a 12-byte header
    assert android.frame("dev", f) == (100, 50, 4, 12)


def test_the_screen_is_read_back_and_what_changed_is_named():
    after = "  mCurrentFocus=Window{3 u0 com.example.app/com.example.app.DetailActivity}"
    f = Fake([APP_FOCUS, APP_FOCUS, APP_FOCUS, APP_FOCUS, APP_FOCUS, after],
             dumps=(dump("Inbox", "Archive"), dump("Inbox", "Message from a friend")))
    r = tap(f)
    assert r["outcome"] == "success" and r["appeared"] == ["Message from a friend"] and r["gone"] == ["Archive"]
    assert "DetailActivity" in r["focus_after"]
    line = android.summary(r)
    assert "1 text(s) appeared, 1 went" in line and "focus is now" in line


def test_a_dump_that_fails_is_reported_as_not_read_back():
    f = Fake([APP_FOCUS], dumps=("ERROR: could not get idle state.\n",))
    r = tap(f)
    assert r["outcome"] == "success" and r["appeared"] is None
    assert "not read back" in android.summary(r)


def test_long_texts_are_cut_and_the_json_report_is_whole():
    long = "x" * 200
    f = Fake([APP_FOCUS], dumps=(dump("a"), dump("a", long)))
    r = tap(f)
    assert r["appeared"] == ["x" * (android.TEXT_MAX - 1) + "…"]
    assert json.loads(json.dumps(r, ensure_ascii=False))["outcome"] == "success"


def _way(argv):
    return "-n" if "-n" in argv else "link" if "-d" in argv else "intent"


def test_launch_falls_back_to_the_launcher_intent_then_a_link_and_says_which_worked():
    viber = "com.viber.voip"
    tried = []

    def am(argv):
        tried.append(_way(argv))
        return {"-n": (0, MISSING), "intent": (1, UNRESOLVED), "link": (0, "Starting: Intent { dat=viber:/... }\n")}[_way(argv)]
    f = Fake([SHADE], launcher=f"{viber}/.WelcomeActivity", am=am)
    assert android.launch_how("dev", viber, f) == "link viber://chats" and android.launch("dev", viber, f)
    assert tried[:3] == ["-n", "intent", "link"]
    link = next(c for c in f.starts() if "-d" in c)
    assert link[-4:] == ["-d", "viber://chats", "-p", viber]   # limited to the package: no other app takes it
    assert not any("monkey" in c for c in f.calls)


def test_launch_takes_the_launcher_intent_or_a_link_the_caller_names():
    f = Fake([SHADE], launcher="", am=lambda argv: (0, "Starting: Intent { act=MAIN }\n"))
    assert android.launch_how("dev", PKG, f) == "launcher intent"
    assert f.starts()[0][-2:] == ["-p", PKG]
    f = Fake([SHADE], launcher="", am=lambda argv: (0, "Starting\n") if "-d" in argv else (0, UNRESOLVED))
    assert android.launch_how("dev", PKG, f, link="example://home") == "link example://home"
    f = Fake([SHADE], launcher="")
    assert android.launch_how("dev", PKG, f) is None and android.launch("dev", PKG, f) is False


def test_an_app_already_in_front_counts_as_started():
    assert android.started(0, "Warning: Activity not started, intent has been delivered to currently running top-most instance.\n")
    assert not android.started(0, MISSING) and not android.started(1, "Starting: Intent {}\n")


def test_the_tap_reports_how_it_started_the_app():
    f = Fake([SHADE, SHADE, APP_FOCUS], launcher="", am=lambda argv: (0, "Starting\n") if "-d" in argv else (0, UNRESOLVED))
    r = tap(f, link="example://home", open_and_tap=True)
    assert r["outcome"] == "success" and r["launched"] == "link example://home" and len(f.taps()) == 1
    f = Fake([SHADE], launcher="")
    r = tap(f)
    assert r["outcome"] == "refused" and "could not be started" in r["why"] and not f.taps()


def node(text="", desc="", rid="", pkg=PKG, bounds="[0,0][100,50]", clickable=False):
    return (f'<node text="{text}" resource-id="{rid}" class="android.widget.TextView" package="{pkg}" '
            f'content-desc="{desc}" clickable="{str(clickable).lower()}" scrollable="false" focused="false" '
            f'selected="false" bounds="{bounds}" />')


def tree(*items):
    return f"UI hierchary dumped to: /dev/tty<?xml version='1.0' ?><hierarchy rotation=\"0\">{''.join(items)}</hierarchy>"


def read(f, **kw):
    kw.setdefault("sleep", lambda s: None)
    return android.checked_read("dev", PKG, run=f, **kw)


def test_read_names_texts_bounds_and_clickable_flags_of_the_app_only():
    screen = tree(node("Chats", bounds="[0,100][300,160]"), node(desc="Search", rid=f"{PKG}:id/search", clickable=True),
                  node(rid=f"{PKG}:id/fab", clickable=True), node(rid=f"{PKG}:id/plain"),
                  node("12:04", pkg="com.android.systemui"))
    f = Fake([APP_FOCUS], dumps=(screen,))
    r = read(f)
    assert r["outcome"] == "success" and r["left_out"] == 1 and not f.taps() and not f.starts()
    assert [(n["text"] or n["desc"] or n["id"]) for n in r["nodes"]] == ["Chats", "Search", f"{PKG}:id/fab"]
    assert r["nodes"][0]["bounds"] == [0, 100, 300, 160] and r["nodes"][1]["clickable"]
    assert r["xml"].startswith("UI hierchary")


def test_read_refuses_a_locked_phone_and_another_window_in_front():
    f = Fake([APP_FOCUS], locked=True, dumps=(tree(node("secret")),))
    r = read(f)
    assert r["outcome"] == "refused" and r["why"] == "the phone is locked" and r["nodes"] is None
    other = "  mCurrentFocus=Window{4 u0 com.instagram.android/com.instagram.mainactivity.MainActivity}"
    f = Fake([other], dumps=(tree(node("someone's story", pkg="com.instagram.android")),))
    r = read(f, start=False)
    assert r["outcome"] == "refused" and "com.instagram.android" in r["why"] and r["nodes"] is None
    assert not any(c[3:4] == [android.DUMP] for c in f.calls)   # nothing of another app's screen is read


def test_read_that_cannot_start_the_app_reads_nothing():
    # the launch failed silently once, and the read caught whatever app was in front
    other = "  mCurrentFocus=Window{4 u0 com.instagram.android/com.instagram.mainactivity.MainActivity}"
    f = Fake([other], launcher="", dumps=(tree(node("someone's story", pkg="com.instagram.android")),))
    r = read(f)
    assert r["outcome"] == "refused" and "could not be started" in r["why"] and r["nodes"] is None
    f = Fake([other], dumps=(tree(node("someone's story", pkg="com.instagram.android")),))
    clock = iter(range(100))
    r = read(f, wait=3, clock=lambda: next(clock))   # started, but another window kept the focus
    assert r["outcome"] == "refused" and "does not have focus" in r["why"] and r["nodes"] is None


def test_read_waits_for_the_started_app_and_a_tree_that_parses():
    f = Fake([SHADE, SHADE, APP_FOCUS], dumps=("ERROR: could not get idle state.\n", tree(node("Chats"))))
    clock = iter(range(100))
    r = read(f, wait=10, clock=lambda: next(clock))
    assert r["outcome"] == "success" and r["launched"].startswith("activity") and r["nodes"][0]["text"] == "Chats"


def test_read_refuses_when_the_focus_or_the_lock_changes_during_the_dump():
    later = "  mCurrentFocus=Window{5 u0 NotificationShade}"
    f = Fake([APP_FOCUS, APP_FOCUS, later], dumps=(tree(node("Chats")),))
    r = read(f)
    assert r["outcome"] == "refused" and "moved to" in r["why"] and r["nodes"] is None
    f = Fake([APP_FOCUS], dumps=(tree(node("Chats", pkg="com.android.systemui")),))
    r = read(f)
    assert r["outcome"] == "refused" and "only other apps" in r["why"]


def test_the_nodes_of_something_that_is_not_a_tree():
    assert android.nodes(None) is None and android.nodes("ERROR") is None
    assert android.nodes("<hierarchy><node text='a'") is None


def cast(own_focus: str) -> str:
    """`dumpsys window`'s display contents while the phone casts to a second display, laid out as a phone
    printed them: the cast display's block first with no focus, then the phone's own screen."""
    return ("WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)\n"
            "  Display: mDisplayId=6 (organized)\n"
            "  mCurrentFocus=null\n"
            "  mFocusedApp=null\n"
            "  Display: mDisplayId=0 (organized)\n"
            f"{own_focus}\n"
            f"  mFocusedApp=ActivityRecord{{17 u0 {PKG}/.MainActivity t53}}\n"
            "WINDOW MANAGER TOKENS (dumpsys window tokens)\n")


def test_the_focus_of_a_casting_phone_is_its_own_screens():
    assert android.focus_line(cast(APP_FOCUS)) == APP_FOCUS.strip()
    assert android.focus_line(cast(SHADE)) == SHADE.strip()
    # no display blocks: the first focus line, as before
    assert android.focus_line(f"{APP_FOCUS}\n{SHADE}\n") == APP_FOCUS.strip()
    # display 0's block without a focus line (a layout that keeps it with the windows): the first focus line
    held_elsewhere = ("WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)\n"
                      "  Display: mDisplayId=0 (organized)\n  mFocusedApp=null\n"
                      f"WINDOW MANAGER WINDOWS (dumpsys window windows)\n{APP_FOCUS}\n")
    assert android.focus_line(held_elsewhere) == APP_FOCUS.strip()
    # a focus line after display 0's block ends is never taken as display 0's: while casting it may be the cast's
    casting_elsewhere = ("WINDOW MANAGER DISPLAY CONTENTS (dumpsys window displays)\n"
                         "  Display: mDisplayId=6 (organized)\n  mCurrentFocus=null\n"
                         "  Display: mDisplayId=0 (organized)\n  mFocusedApp=null\n"
                         f"WINDOW MANAGER WINDOWS (dumpsys window windows)\n{APP_FOCUS}\n")
    assert android.focus_line(casting_elsewhere) == "mCurrentFocus=null"
    assert android.focus_line("") == ""


def test_tap_and_read_work_while_the_phone_casts():
    f = Fake([cast(APP_FOCUS)])
    assert android.tap("dev", PKG, 10, 20, run=f, sleep=lambda s: None)[0] == "success" and len(f.taps()) == 1
    f = Fake([cast(APP_FOCUS)], dumps=(tree(node("Sign in")),))
    r = read(f, start=False)
    assert r["outcome"] == "success" and [n["text"] for n in r["nodes"]] == ["Sign in"]


def test_a_shade_on_a_casting_phones_own_screen_is_still_refused():
    f = Fake([cast(SHADE)])
    outcome, why = android.tap("dev", PKG, 10, 20, run=f, wait=0.01, sleep=lambda s: None)
    assert outcome == "refused" and "NotificationShade" in why and not f.taps()
    f = Fake([cast(SHADE)], dumps=(tree(node("secret")),))
    r = read(f, start=False)
    assert r["outcome"] == "refused" and r["nodes"] is None


def phone_lines(wake="Awake", keyguard="false", occluded="false", call=0, mode="MODE_NORMAL"):
    """IN_USE's lines as an Android 17 phone prints them."""
    return (f"  mWakefulness={wake}\nmKeyguardOccluded={occluded}\nisKeyguardShowing={keyguard}\n"
            f"    mCallState={call}\n- Actual mode = {mode}\n")


def test_a_phone_is_in_use_while_it_is_unlocked_with_the_screen_on_or_in_a_call():
    assert android.in_use_why(phone_lines()) == "the screen is on and unlocked"
    assert "over the lock screen" in android.in_use_why(phone_lines(keyguard="true", occluded="true"))
    assert "call state 2" in android.in_use_why(phone_lines(wake="Asleep", keyguard="true", call=2))
    assert "MODE_IN_COMMUNICATION" in android.in_use_why(phone_lines(wake="Asleep", mode="MODE_IN_COMMUNICATION"))


def test_a_locked_or_dark_phone_is_free():
    assert android.in_use_why(phone_lines(keyguard="true")) is None
    assert android.in_use_why(phone_lines(wake="Dozing", keyguard="true")) is None
    # the screen went off and the lock has not come yet: nobody looks at it
    assert android.in_use_why(phone_lines(wake="Asleep")) is None


def test_what_the_phone_did_not_say_counts_as_in_use():
    assert "whether its screen is on" in android.in_use_why("isKeyguardShowing=true\n")
    unlocked = phone_lines().replace("isKeyguardShowing=false\n", "")
    assert "whether it is locked" in android.in_use_why(unlocked)
    whole = phone_lines(wake="Dozing", keyguard="true")
    for part in ("mCallState", "Actual mode"):
        silent = "".join(line for line in whole.splitlines(True) if part not in line)
        assert "whether a call is in progress" in android.in_use_why(silent), part
    assert android.in_use("dev", run=lambda argv: (1, "error: device offline")) == "the phone does not answer over adb"
    assert android.in_use("dev", run=lambda argv: (0, "\n")) == "the phone does not answer over adb"


def test_in_use_reads_once_and_touches_nothing():
    calls = []

    def run(argv):
        calls.append(list(argv))
        return 0, phone_lines(wake="Dozing", keyguard="true")

    assert android.in_use("dev", run=run) is None
    assert calls == [["-s", "dev", "shell", android.IN_USE]]
    assert not any(word in android.IN_USE for word in ("input ", "am start", "uiautomator", "svc "))


def test_the_is_free_command_says_it_and_exits_by_it(monkeypatch, capsys):
    monkeypatch.setattr(android, "_runner", lambda adb, env: lambda argv: (0, phone_lines()))
    assert android.main(["is-free", "--serial", "dev"]) == 3
    assert capsys.readouterr().out == "IN USE: the screen is on and unlocked\n"
    monkeypatch.setattr(android, "_runner", lambda adb, env: lambda argv: (0, phone_lines(wake="Dozing")))
    assert android.main(["is-free", "--serial", "dev", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == {"in_use": False, "why": None}


def test_a_command_that_fails_never_reads_as_free(tmp_path):
    """Started as a program would start it: with a broken import, with an argument missing, and with no adb."""
    ask = [sys.executable, "-c", "import sys; from claude_human import android; sys.exit(android.main(sys.argv[1:]))",
           "is-free"]
    src = os.path.dirname(os.path.dirname(android.__file__))

    def code(argv, *folders):
        env = {**os.environ, "PYTHONPATH": os.pathsep.join([*folders, src])}
        return subprocess.run([*ask, *argv], env=env, capture_output=True, text=True, timeout=60)

    broken = tmp_path / "claude_human"
    broken.mkdir()
    (broken / "__init__.py").write_text("raise ImportError('no such part')\n")
    crashed = code(["--serial", "dev"], str(tmp_path))
    assert crashed.returncode == 1 and "no such part" in crashed.stderr
    assert code([]).returncode == 2
    assert code(["--serial", "dev", "--adb", str(tmp_path / "none")]).returncode not in (0, 2)
