"""android_touch: a pinch is written as the touch screen's own multi-touch events, only when it can
land where it is meant to, and both fingers always lift."""
from __future__ import annotations

import struct

from claude_human import android, android_touch as touch
from test_android import APP_FOCUS, PKG, SHADE, Fake

#: `getevent -pl` of an invented phone: keys, a touch pad without INPUT_PROP_DIRECT, the screen
GETEVENT = """add device 1: /dev/input/event0
  name:     "gpio-keys"
  events:
    KEY (0001): KEY_VOLUMEDOWN        KEY_VOLUMEUP
  input props:
    <none>
add device 2: /dev/input/event1
  name:     "touchpad"
  events:
    ABS (0003): ABS_MT_SLOT           : value 0, min 0, max 4, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X     : value 0, min 0, max 1000, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y     : value 0, min 0, max 1000, fuzz 0, flat 0, resolution 0
  input props:
    INPUT_PROP_POINTER
add device 3: /dev/input/event4
  name:     "touchscreen"
  events:
    KEY (0001): BTN_TOOL_FINGER       BTN_TOUCH
    ABS (0003): ABS_MT_SLOT           : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                ABS_MT_TOUCH_MAJOR    : value 0, min 0, max 255, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X     : value 0, min 0, max 4319, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y     : value 0, min 0, max 9599, fuzz 0, flat 0, resolution 0
                ABS_MT_TRACKING_ID    : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
  input props:
    INPUT_PROP_DIRECT
"""
PANEL = touch.Panel("/dev/input/event4", 4319, 9599, 9, True)
SCREEN = (1080, 2400)


def events(frame: bytes) -> list[tuple[int, int, int]]:
    return [struct.unpack("<qqHHi", frame[i:i + 24])[2:] for i in range(0, len(frame), 24)]


def xs(frame: bytes) -> list[int]:
    return [v for k, c, v in events(frame) if (k, c) == (touch.EV_ABS, touch.ABS_MT_POSITION_X)]


def test_the_touch_screen_is_the_direct_multi_touch_device():
    assert touch.touchscreen(GETEVENT) == PANEL
    assert touch.touchscreen(GETEVENT.split("add device 3")[0]) is None
    assert touch.touchscreen("") is None


def test_screen_size_and_rotation_are_read():
    assert touch.screen_size("Physical size: 1080x2400\n") == (1080, 2400)
    assert touch.screen_size("Physical size: 1080x2400\nOverride size: 720x1600\n") == (720, 1600)
    assert touch.screen_size("") is None
    assert touch.rotation("mRotation=ROTATION_0") == 0 and touch.rotation("mRotation=1") == 1
    assert touch.rotation("") is None


def test_an_event_is_the_kernel_struct():
    assert len(touch.event(3, 0x35, 7)) == 24 and len(touch.event(3, 0x35, 7, wide=False)) == 16
    assert struct.unpack("<qqHHi", touch.event(3, 0x39, -1)) == (0, 0, 3, 0x39, -1)


def test_a_pinch_in_puts_two_fingers_down_brings_them_together_and_lifts_them():
    frames = touch.pinch_frames(540, 1200, "in", panel=PANEL, screen=SCREEN, span=600, steps=6)
    assert len(frames) == 7
    first, last = events(frames[0]), events(frames[-1])
    assert (touch.EV_ABS, touch.ABS_MT_TRACKING_ID, touch.TRACKING_IDS[0]) in first
    assert (touch.EV_ABS, touch.ABS_MT_TRACKING_ID, touch.TRACKING_IDS[1]) in first
    assert (touch.EV_ABS, touch.ABS_MT_SLOT, 8) in first and (touch.EV_ABS, touch.ABS_MT_SLOT, 9) in first
    assert (touch.EV_KEY, touch.BTN_TOUCH, 1) in first
    assert last.count((touch.EV_ABS, touch.ABS_MT_TRACKING_ID, -1)) == 2 and (touch.EV_KEY, touch.BTN_TOUCH, 0) in last
    assert all(events(f)[-1] == (touch.EV_SYN, touch.SYN_REPORT, 0) for f in frames)
    # only the first frame puts fingers down
    assert not any(c == touch.ABS_MT_TRACKING_ID for f in frames[1:-1] for _k, c, _v in events(f))
    spans = [abs(a - b) for a, b in (xs(f) for f in frames[:-1])]
    assert spans == sorted(spans, reverse=True) and spans[0] > 3 * spans[-1]
    # 600 pixels at 4 device units a pixel
    assert abs(spans[0] - 2400) <= 8


def test_a_pinch_out_spreads_the_fingers_and_stays_on_the_screen():
    frames = touch.pinch_frames(20, 1200, "out", panel=PANEL, screen=SCREEN, span=600, steps=6)
    spans = [abs(a - b) for a, b in (xs(f) for f in frames[:-1])]
    assert spans == sorted(spans)
    assert all(0 <= v <= PANEL.max_x for f in frames for v in xs(f))


def test_a_pinch_goes_in_or_out_only():
    try:
        touch.pinch_frames(1, 1, "sideways", panel=PANEL, screen=SCREEN)
    except ValueError as e:
        assert "in or out" in str(e)
    else:
        raise AssertionError("a pinch sideways was accepted")


def test_the_script_lifts_the_fingers_on_any_exit():
    script = touch.play_script("/dev/input/event4", 0.016)
    assert "trap 'cat lift.ev > /dev/input/event4' EXIT" in script and "sleep 0.016" in script


class PhoneFake(Fake):
    """adb for a pinch: the tap's answers, plus the touch screen, the screen size, the ABI and the
    rotation, and a push and a play that can be made to fail."""

    def __init__(self, focuses, *, rotation="mRotation=ROTATION_0", play_code=0, writable=True, **kw):
        super().__init__(focuses, **kw)
        self.writable = writable
        self.answers.update({touch.GETEVENT: lambda: GETEVENT, touch.WM_SIZE: lambda: "Physical size: 1080x2400\n",
                             touch.ABI: lambda: "arm64-v8a\n", touch.ROTATION: lambda: rotation})
        self.play_code, self.pushed = play_code, []

    def __call__(self, argv):
        if argv[2:3] == ["push"]:
            self.calls.append(list(argv))
            from pathlib import Path
            self.pushed = sorted(p.name for p in Path(argv[3].rstrip(".")).iterdir())
            return 0, "pushed\n"
        if argv[2:3] == ["shell"] and argv[3].startswith("printf ''"):
            self.calls.append(list(argv))
            return (0, "writable\n") if self.writable else (1, "/system/bin/sh: can't create /dev/input/event4: Permission denied\n")
        if argv[2:3] == ["shell"] and argv[3].startswith("sh "):
            self.calls.append(list(argv))
            return self.play_code, "" if self.play_code == 0 else "write error"
        return super().__call__(argv)

    def shell(self, start):
        return [c for c in self.calls if c[2:3] == ["shell"] and c[3].startswith(start)]


def pinch(f, serial="dev", **kw):
    kw.setdefault("sleep", lambda s: None)
    return touch.checked_pinch(serial, PKG, 540, 1200, "in", run=f, **kw)


def test_a_pinch_waits_for_the_tap_checks_and_plays_the_frames():
    f = PhoneFake([APP_FOCUS])
    report = pinch(f)
    assert report["outcome"] == "success" and report["device"] == "/dev/input/event4"
    assert report["frames"] == 13 and "lift.ev" in f.pushed and "play.sh" in f.pushed and "f000.ev" in f.pushed
    assert len(f.shell("sh ")) == 1 and not f.shell("cat ")


def test_slow_takes_four_times_the_steps():
    assert pinch(PhoneFake([APP_FOCUS]), slow=True)["frames"] == 49


def test_nothing_touches_the_screen_on_a_refusal():
    for f, why in ((PhoneFake([APP_FOCUS], locked=True), "locked"),
                   (PhoneFake([SHADE], launcher=None), "no launcher"),
                   (PhoneFake([APP_FOCUS], telephony="    mCallState=1\n"), "call"),
                   (PhoneFake([APP_FOCUS], rotation="mRotation=1"), "turned")):
        clock = iter(range(0, 1000, 5))
        report = pinch(f, clock=lambda: next(clock))
        assert report["outcome"] == "refused" and why in report["why"], report["why"]
        assert not f.shell("sh ") and not f.pushed


def test_a_gesture_that_fails_half_way_still_lifts_both_fingers():
    f = PhoneFake([APP_FOCUS], play_code=1)
    report = pinch(f)
    assert report["outcome"] == "refused" and "lifted" in report["why"]
    assert f.shell("cat /data/local/tmp/claude-human-pinch/lift.ev > /dev/input/event4")


def test_the_checks_are_the_taps_own():
    assert touch.android.why_not is android.why_not


def test_a_touch_screen_the_shell_may_not_write_is_refused_before_anything_moves():
    f = PhoneFake([APP_FOCUS], writable=False)
    report = pinch(f)
    assert report["outcome"] == "refused" and "not writable" in report["why"] and "android_browser.pinch" in report["why"]
    assert not f.pushed and not f.shell("sh ")


#: `getevent -pl` of an invented emulator: one panel for each possible display, none of them marked
#: INPUT_PROP_DIRECT, and the first display's own panel is not the first one listed
EMULATOR_GETEVENT = """add device 1: /dev/input/event12
  name:     "virtio_input_multi_touch_10"
  events:
    ABS (0003): ABS_MT_SLOT           : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                ABS_MT_TOUCH_MAJOR    : value 0, min 0, max 999, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X     : value 0, min 0, max 999, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y     : value 0, min 0, max 999, fuzz 0, flat 0, resolution 0
                ABS_MT_TRACKING_ID    : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
                ABS_MT_PRESSURE       : value 0, min 0, max 999, fuzz 0, flat 0, resolution 0
  input props:
    <none>
add device 2: /dev/input/event3
  name:     "virtio_input_multi_touch_1"
  events:
    KEY (0001): BTN_TOOL_FINGER       BTN_TOUCH
    ABS (0003): ABS_MT_SLOT           : value 0, min 0, max 9, fuzz 0, flat 0, resolution 0
                ABS_MT_TOUCH_MAJOR    : value 0, min 0, max 2147483647, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_X     : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_POSITION_Y     : value 0, min 0, max 32767, fuzz 0, flat 0, resolution 0
                ABS_MT_TRACKING_ID    : value 0, min 0, max 65535, fuzz 0, flat 0, resolution 0
                ABS_MT_PRESSURE       : value 0, min 0, max 1024, fuzz 0, flat 0, resolution 0
  input props:
    <none>
"""


class EmulatorFake(PhoneFake):
    """adb for a pinch on an emulator: the shell may not write to the panel, and the console takes the
    events. `ko` names the console calls (from 1) it refuses, `interrupt` the one Ctrl-C arrives in."""

    def __init__(self, focuses, *, qemu="1\n", ko=(), interrupt=None, emu_code=0, **kw):
        super().__init__(focuses, writable=False, **kw)
        self.ko, self.interrupt, self.emu_code = ko, interrupt, emu_code
        self.answers.update({"getevent -pl": lambda: EMULATOR_GETEVENT, "getprop ro.boot.qemu": lambda: qemu})

    def __call__(self, argv):
        if argv[2:5] == ["emu", "event", "send"]:
            self.calls.append(list(argv))
            n = len(self.emu())
            if n == self.interrupt:
                raise KeyboardInterrupt
            said = f"KO: invalid event {n}\n" if n in self.ko else "OK\n"
            return self.emu_code, "" if self.emu_code else said
        return super().__call__(argv)

    def emu(self):
        """The events of each console call."""
        return [c[5:] for c in self.calls if c[2:5] == ["emu", "event", "send"]]


EMULATOR = "emulator-5554"


def is_lift(words: list[str]) -> bool:
    return words.count("EV_ABS:ABS_MT_TRACKING_ID:-1") == 2 and "EV_KEY:BTN_TOUCH:0" in words


def test_a_pinch_on_an_emulator_goes_through_its_console():
    f = EmulatorFake([APP_FOCUS])
    report = pinch(f, EMULATOR)
    assert report["outcome"] == "success", report["why"]
    assert report["device"] == "/dev/input/event3" and report["frames"] == 13
    sent = f.emu()
    assert len(sent) == 13 and all(c[:2] == ["-s", EMULATOR] for c in f.calls)
    first = sent[0]
    assert [w for w in first if "TRACKING_ID" in w] == ["EV_ABS:ABS_MT_TRACKING_ID:61000", "EV_ABS:ABS_MT_TRACKING_ID:61001"]
    # Android reads a contact without pressure as hovering
    assert [w for w in first if "PRESSURE" in w] == ["EV_ABS:ABS_MT_PRESSURE:512"] * 2
    # pixels 240 and 840 of 1080, on a panel of 32768
    assert [w for w in first if "POSITION_X" in w] == ["EV_ABS:ABS_MT_POSITION_X:7282", "EV_ABS:ABS_MT_POSITION_X:25486"]
    assert "EV_KEY:BTN_TOUCH:1" in first and "EV_KEY:BTN_TOOL_FINGER:1" in first
    assert all(words[-1] == "EV_SYN:0:0" for words in sent)
    assert is_lift(sent[-1]) and not any(is_lift(words) for words in sent[:-1])
    assert not f.pushed and not any(c[2] == "push" for c in f.calls)
    assert not f.shell("printf") and not f.shell("sh ") and not f.shell("rm ")


def test_an_event_the_emulator_refuses_ends_the_gesture_and_lifts_both_fingers():
    f = EmulatorFake([APP_FOCUS], ko=(3,))
    report = pinch(f, EMULATOR)
    assert report["outcome"] == "refused" and "were lifted" in report["why"] and "invalid event" in report["why"]
    assert len(f.emu()) == 4 and is_lift(f.emu()[-1])


def test_a_lift_the_emulator_refuses_is_not_called_a_lift():
    # also when only the lift was refused (the 13th call), the gesture is no success
    for ko, calls in (((3, 4), 4), ((13,), 13)):
        f = EmulatorFake([APP_FOCUS], ko=ko)
        report = pinch(f, EMULATOR)
        assert report["outcome"] == "refused" and len(f.emu()) == calls and is_lift(f.emu()[-1])
        assert "were lifted" not in report["why"] and "may still be down" in report["why"], report["why"]
        assert all(f"invalid event {n}" in report["why"] for n in ko), report["why"]


def test_an_adb_that_fails_without_a_word_from_the_console_is_a_refusal():
    f = EmulatorFake([APP_FOCUS], emu_code=1)
    report = pinch(f, EMULATOR)
    assert report["outcome"] == "refused" and "may still be down" in report["why"] and len(f.emu()) == 2
    assert "adb exited 1" in report["why"]


def test_a_pinch_on_an_emulator_that_is_interrupted_lifts_both_fingers():
    f = EmulatorFake([APP_FOCUS], interrupt=3)
    try:
        pinch(f, EMULATOR)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt was swallowed")
    assert len(f.emu()) == 4 and is_lift(f.emu()[-1])


def test_an_interrupt_in_the_lift_itself_sends_the_lift_again():
    f = EmulatorFake([APP_FOCUS], interrupt=13)
    try:
        pinch(f, EMULATOR)
    except KeyboardInterrupt:
        pass
    else:
        raise AssertionError("the interrupt was swallowed")
    assert len(f.emu()) == 14 and is_lift(f.emu()[-1])


def test_an_emulator_gets_the_same_checks_as_a_phone():
    quiet, rings = "    mCallState=0\n", "    mCallState=1\n"
    for f, why in ((EmulatorFake([APP_FOCUS], telephony=rings), "call"),
                   # the call comes after the first check, right before the fingers go down
                   (EmulatorFake([APP_FOCUS], telephony=(quiet, rings)), "call"),
                   (EmulatorFake([APP_FOCUS], locked=True), "locked"),
                   (EmulatorFake([APP_FOCUS], rotation="mRotation=1"), "turned")):
        clock = iter(range(0, 1000, 5))
        report = pinch(f, EMULATOR, clock=lambda: next(clock))
        assert report["outcome"] == "refused" and why in report["why"], report["why"]
        assert not f.emu()


def test_only_an_emulator_is_pinched_through_the_console():
    # a serial that is not adb's own form for an emulator is never asked whether it is one
    for serial in ("dev", "192.0.2.10:5555", "emulator-5554x", "my-emulator-5554"):
        f = EmulatorFake([APP_FOCUS])
        report = pinch(f, serial)
        assert report["outcome"] == "refused" and "no touch screen" in report["why"]
        assert not f.emu() and not any("qemu" in word for c in f.calls for word in c)
    for qemu in ("", "0\n", "10\n"):
        f = EmulatorFake([APP_FOCUS], qemu=qemu)
        report = pinch(f, EMULATOR)
        assert report["outcome"] == "refused" and "no touch screen" in report["why"] and not f.emu()
    f = PhoneFake([APP_FOCUS])
    assert pinch(f)["outcome"] == "success"
    assert not any(c[2] == "emu" or "qemu" in word for c in f.calls for word in c)


def test_the_emulators_panel_is_the_one_of_its_first_display():
    assert touch.touchscreen(EMULATOR_GETEVENT, emulator=True) == touch.Panel(
        "/dev/input/event3", 32767, 32767, 9, True, 1024)
    assert touch.touchscreen(EMULATOR_GETEVENT) is None and touch.touchscreen(GETEVENT, emulator=True) is None
    others = EMULATOR_GETEVENT.split("add device 2")[0]
    for name in ("virtio_input_multi_touch_10", "virtio_input_multi_touch_touchpad_0"):
        assert touch.touchscreen(others.replace("virtio_input_multi_touch_10", name), emulator=True) is None
    # a panel that lists no pressure gets no pressure event
    bare = "\n".join(line for line in EMULATOR_GETEVENT.splitlines() if "PRESSURE" not in line)
    panel = touch.touchscreen(bare, emulator=True)
    assert panel.max_pressure == 0
    frame = touch.pinch_frames(540, 1200, "in", panel=panel, screen=SCREEN)[0]
    assert not any("PRESSURE" in word for word in touch.console_events(frame))
