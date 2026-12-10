"""The recipe runner with the Mac replaced: a fake window server, clock and subprocess."""
import subprocess


import pytest

from claude_human.station import prepare
from claude_human.station.prepare import Preparer, argv_phase, phase_of, succeeded


class Clock:
    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def sleep(self, s):
        self.now += float(s)


class Mac:
    def __init__(self, app, *, present=True, running=True, elsewhere=False, refuse=False,
                 vanish_every=False, reopens=True):
        self.app, self.present, self.running, self.elsewhere = app, present, running, elsewhere
        self.refuse, self.vanish_every, self.reopens = refuse, vanish_every, reopens
        self.inputs, self.argv = [], []

    def windows(self):
        return [{"app": self.app, "width": 723, "height": 1084}] if self.present else []

    def all_windows(self):
        return [{"app": self.app}] if (self.present or self.elsewhere) else []

    def do_input(self, msg):
        self.inputs.append(msg)
        if self.vanish_every:
            self.present = False
        return {"ok": False, "locked": True} if self.refuse else {"ok": True}

    def run(self, argv, **kw):
        self.argv.append(list(argv))
        if argv[:2] == ["/usr/bin/pgrep", "-x"]:
            return subprocess.CompletedProcess(argv, 0 if self.running else 1, "", "")
        if argv[0] == "/usr/bin/open" and "-a" in argv and argv[-1] == self.app and self.reopens:
            self.present = self.running = True
        return subprocess.CompletedProcess(argv, 0, "", "")


def rig(app="System Settings", **kw):
    mac = Mac(app, **kw)
    return mac, Preparer(mac, all_windows=mac.all_windows, run=mac.run, clock=Clock())


def test_a_full_recipe_reports_each_step_and_ends_still_open():
    mac, p = rig()
    out = p.run("System Settings", ["open x-apple.systempreferences:x", "wait 1", "search Login", "key return"])
    assert succeeded(out) and out[0] == "System Settings: window present"
    assert ["/usr/bin/open", "-g", "x-apple.systempreferences:x"] in mac.argv
    assert [m["type"] for m in mac.inputs] == ["click", "key", "text", "key"]
    assert mac.inputs[0]["x"] == pytest.approx(132 / 723) and mac.inputs[1]["flags"] == 1048576


def test_a_refused_input_is_a_failed_step_after_one_retry():
    mac, p = rig(refuse=True)
    out = p.run("System Settings", ["key return"])
    assert not succeeded(out) and "the Mac is locked" in out[-1]
    assert len(mac.inputs) == 2


def test_place_phase_defers_input_and_never_opens_a_second_window():
    mac, p = rig("Demo", present=False, elsewhere=True)
    out = p.run("Demo", ["open x-apple.foo", "click 0.5 0.5"], phase="place")
    assert "click 0.5 0.5: deferred to the input phase" in out and succeeded(out)
    assert mac.inputs == [] and not any("-a" in a for a in mac.argv)


def test_a_dead_app_is_launched_in_the_background_in_the_place_phase():
    mac, p = rig("Demo", present=False, running=False)
    p.run("Demo", ["open x-apple.foo"], phase="place")
    assert mac.argv[1] == ["/usr/bin/open", "-g", "-a", "Demo"]


def test_a_window_that_vanishes_every_time_is_reported():
    mac, p = rig("Demo", vanish_every=True, reopens=False)
    out = p.run("Demo", ["click 0.1 0.1"])
    assert not succeeded(out)


def test_a_browser_url_gets_its_own_window_and_a_hung_browser_says_why():
    mac, p = rig("Brave Browser")
    p.run("Brave Browser", ["open https://example.com"])
    assert any(a[0] == "/usr/bin/osascript" and "make new window" in a[2] for a in mac.argv)

    def hang(argv, **kw):
        if argv[0] == "/usr/bin/osascript":
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
        return mac.run(argv, **kw)
    p.sh = hang
    out = p.run("Brave Browser", ["open https://example.com"], phase="place")
    assert not succeeded(out) and "dialog" in out[-1]


def test_phase_helpers():
    assert phase_of("open x") == "place" and phase_of("search y") == "input" and phase_of("# c") == "skip"
    assert argv_phase(["A", "--phase", "place", "open x"]) == ("place", ["A", "open x"])
    assert argv_phase(["A", "s"]) == ("all", ["A", "s"])
    with pytest.raises(SystemExit):
        argv_phase(["A", "--phase", "plce"])
    assert not succeeded([]) and not succeeded(["x: still open", "x: WINDOW DISAPPEARED"])
    assert prepare.KEYS["esc"] == prepare.KEYS["escape"] == 53


def test_unknown_search_field_and_key_fail_the_step():
    mac, p = rig("Demo")
    assert "no search field" in p.run("Demo", ["search x"])[-1]
    assert "unknown key" in p.run("Demo", ["key hyper"])[-1]
    with pytest.raises(ValueError):
        p.run("Demo", [], phase="later")


def test_the_default_all_windows_without_yabai_is_the_screen(monkeypatch):
    monkeypatch.setattr(prepare.shutil, "which", lambda name: None)
    mac = Mac("Demo")
    p = Preparer(mac, run=mac.run, clock=Clock())
    assert p.all_windows == mac.windows


def test_activate_focuses_the_known_window_by_id_and_not_the_app():
    mac, p = rig("Browser")
    p.yabai = "/usr/local/bin/yabai"
    out = p.run("Browser", ["activate"], window=6505, phase="input")
    assert succeeded(out)
    assert ["/usr/local/bin/yabai", "-m", "window", "6505", "--focus"] in mac.argv
    assert not any(a[0] == "/usr/bin/osascript" for a in mac.argv)


def test_activate_falls_back_to_the_app_without_a_window_or_when_yabai_refuses():
    mac, p = rig("Browser")
    p.yabai = "/usr/local/bin/yabai"
    p.run("Browser", ["activate"], phase="input")
    assert ["/usr/bin/osascript", "-e", 'tell application "Browser" to activate'] in mac.argv
    mac.argv.clear()
    refuse = mac.run
    mac.run = lambda argv, **kw: (subprocess.CompletedProcess(argv, 1, "", "could not locate the window")
                                  if argv[:2] == ["/usr/local/bin/yabai", "-m"] else refuse(argv, **kw))
    p.sh = mac.run
    p.run("Browser", ["activate"], window=7, phase="input")
    assert ["/usr/bin/osascript", "-e", 'tell application "Browser" to activate'] in mac.argv


def test_the_input_phase_brings_its_known_window_back_before_reopening_the_app():
    mac, p = rig("System Settings", present=False, elsewhere=True)
    p.yabai = "/usr/local/bin/yabai"
    plain = mac.run

    def run(argv, **kw):
        if argv[:4] == ["/usr/local/bin/yabai", "-m", "window", "4242"] and argv[-1] == "--focus":
            mac.present = True                       # its desktop is shown again
            mac.argv.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, "", "")
        return plain(argv, **kw)
    mac.run = p.sh = run
    out = p.run("System Settings", ["activate", "scroll 0 -700"], window=4242, phase="input")
    assert succeeded(out) and out[0] == "System Settings: window present"
    assert ["/usr/local/bin/yabai", "-m", "window", "4242", "--focus"] in mac.argv
    assert not any(a[:2] == ["/usr/bin/open", "-a"] for a in mac.argv), "the app is not reopened"


def test_a_known_window_that_stays_off_screen_says_where_the_screen_is():
    mac, p = rig("System Settings", present=False, elsewhere=True, reopens=False)
    p.yabai = "/usr/local/bin/yabai"
    plain = mac.run

    def run(argv, **kw):
        if argv[:4] == ["/usr/local/bin/yabai", "-m", "query", "--spaces"]:
            return subprocess.CompletedProcess(argv, 0, '[{"label": "Home", "is-visible": true},'
                                                        ' {"label": "task-1", "is-visible": false}]', "")
        if argv == ["/usr/bin/lsappinfo", "front"]:
            return subprocess.CompletedProcess(argv, 0, "ASN:0x0-0x1234:\n", "")
        if argv[:2] == ["/usr/bin/lsappinfo", "info"]:
            return subprocess.CompletedProcess(argv, 0, '"LSDisplayName"="Mail"\n', "")
        return plain(argv, **kw)
    mac.run = p.sh = run
    out = p.run("System Settings", ["activate"], window=4242, phase="input")
    assert not succeeded(out)
    assert out == ["System Settings: its window 4242 is not on the visible desktop "
                   "(Home is showing, Mail is in front)"]


def test_argv_window():
    assert prepare.argv_window(["A", "--window", "42", "activate"]) == (42, ["A", "activate"])
    assert prepare.argv_window(["A", "activate"]) == (None, ["A", "activate"])
    with pytest.raises(SystemExit):
        prepare.argv_window(["A", "--window", "x"])


def test_place_phase_skips_a_wait_that_only_input_steps_follow():
    # A wait is for the step after it. When every later step is an input step, the place phase
    # defers them, and the time a person needs to open the window is longer than the wait.
    mac, p = rig("Demo", present=False, elsewhere=True)
    clock = p.clock
    out = p.run("Demo", ["open x-apple.foo", "wait 2.0", "activate", "scroll 0 -700"], phase="place")
    assert succeeded(out) and "wait 2.0: left to the input phase, which starts later" in out
    assert clock.now - 1000.0 < 2.0
    # a wait that a later place step still needs keeps its time
    mac, p = rig("Demo", present=False, elsewhere=True)
    out = p.run("Demo", ["open x-apple.foo", "wait 2.0", "open x-apple.bar", "activate"], phase="place")
    assert "wait 2.0: ok" in out and p.clock.now - 1000.0 >= 2.0
    # and the whole recipe in one go still waits before its input
    mac, p = rig("Demo")
    out = p.run("Demo", ["open x-apple.foo", "wait 2.0", "activate"])
    assert "wait 2.0: ok" in out and p.clock.now - 1000.0 >= 2.0


def test_wait_ends_when_the_window_stops_changing():
    # frames change for the first looks (a pane animating) and then stay the same
    frames = iter([b"a", b"b", b"c", b"c", b"c", b"c"])
    p = Preparer(Mac("Demo"), all_windows=Mac("Demo").all_windows, run=lambda *a, **k: None,
                 clock=Clock(), look=lambda app: next(frames, b"c"))
    waited = p.settle_wait("Demo", 2.0)
    assert 0.5 < waited < 2.0 and waited == pytest.approx(1.0)  # four looks, the last two equal


def test_wait_spends_the_whole_ceiling_when_the_window_cannot_be_looked_at():
    p = Preparer(Mac("Demo"), all_windows=Mac("Demo").all_windows, run=lambda *a, **k: None,
                 clock=Clock(), look=lambda app: None)
    assert p.settle_wait("Demo", 2.0) == pytest.approx(2.0)


def test_wait_never_runs_past_the_ceiling_while_the_window_keeps_changing():
    n = iter(range(1000))
    p = Preparer(Mac("Demo"), all_windows=Mac("Demo").all_windows, run=lambda *a, **k: None,
                 clock=Clock(), look=lambda app: str(next(n)).encode())
    assert p.settle_wait("Demo", 1.5) == pytest.approx(1.5)
