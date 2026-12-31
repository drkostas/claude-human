from claude_human import screenshot as s


def win(wid, owner, w, h, layer=0, title="", alpha=1.0, x=0, y=0):
    return {"kCGWindowNumber": wid, "kCGWindowOwnerName": owner, "kCGWindowName": title,
            "kCGWindowLayer": layer, "kCGWindowAlpha": alpha,
            "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


def test_to_windows_keeps_ordinary_windows_only_and_sorts():
    raw = [win(1, "Safari", 1200, 800, title="b"), win(2, "Dock", 1500, 80),
           win(3, "Menu", 300, 300, layer=25), win(4, "Notes", 100, 100),
           win(5, "safari", 900, 700, title="a")]
    out = s.to_windows(raw)
    assert [w["id"] for w in out] == [5, 1]
    assert out[0] == {"id": 5, "app": "safari", "title": "a", "x": 0, "y": 0, "width": 900, "height": 700}


def test_pick_window_prefers_exact_name_then_largest():
    wins = s.to_windows([win(1, "Code Helper", 2000, 1500), win(2, "Code", 800, 600),
                         win(3, "Code", 1000, 900)])
    assert s.pick_window(wins, "code") == 3
    assert s.pick_window(wins, "helper") == 1
    assert s.pick_window(wins, "nothing") is None


def test_find_blocker_looks_at_every_layer_and_every_window():
    raw = [win(1, "Safari", 1200, 800), win(2, "Finder", 900, 700),
           win(3, "SecurityAgent", 400, 300, layer=1000)]
    assert s.find_blocker(raw) == "SecurityAgent"
    assert s.find_blocker(raw[:2]) is None


def test_auth_panel_is_a_sized_visible_securityagent_window():
    display = (1512, 982)
    helper = win(7, "SecurityAgent", 40, 40, layer=1000)
    lock_surface = win(8, "SecurityAgent", 1512, 982, layer=1000)
    hidden = win(9, "SecurityAgent", 400, 300, alpha=0)
    panel = win(10, "SecurityAgent", 420, 330, layer=1000, title="Login Items")
    other = win(11, "Safari", 420, 330)
    assert s.find_auth_panel([helper, lock_surface, hidden, other], display) is None
    assert s.find_auth_panel([helper, other, panel], display) == {
        "wid": 10, "owner": "SecurityAgent", "title": "Login Items"}


def test_sckshot_arguments_and_output():
    assert s.sckshot_args("/b/sckshot", "/t/x.jpg", None, 1100) == [
        "/b/sckshot", "--out", "/t/x.jpg", "--max-width", "1100"]
    assert s.sckshot_args("/b/sckshot", "/t/x.jpg", 42, 0)[-2:] == ["--window", "42"]
    assert s.parse_sckshot_output(b"OK 1100x700\n") == (1100, 700)
    assert s.parse_sckshot_output("OK 3x4") == (3, 4)
    assert s.parse_sckshot_output(b"capture: denied") is None


def test_frame_refuses_while_locked_without_a_panel(monkeypatch):
    captured = []
    monkeypatch.setattr(s, "capture", lambda wid=None, **kw: captured.append(wid) or (b"jpg", 1, 1))
    monkeypatch.setattr(s, "screen_locked", lambda: True)
    monkeypatch.setattr(s, "auth_prompt", lambda: None)
    assert s.frame(5) is None and captured == []
    # a credential panel sets the locked bit while the desktop stays live
    monkeypatch.setattr(s, "auth_prompt", lambda: {"wid": 1, "owner": "SecurityAgent", "title": ""})
    assert s.frame(5) == (b"jpg", 1, 1) and captured == [5]
    monkeypatch.setattr(s, "screen_locked", lambda: False)
    monkeypatch.setattr(s, "auth_prompt", lambda: None)
    assert s.frame(None) == (b"jpg", 1, 1)


def test_save_reports_a_missing_helper(tmp_path):
    import pytest
    with pytest.raises(FileNotFoundError):
        s.save(tmp_path / "x.png", sckshot=tmp_path / "missing")


def test_resolve_with_an_id_is_that_window_only_while_it_is_the_apps(monkeypatch):
    wins = [{"id": 5, "app": "Safari", "title": "", "x": 0, "y": 0, "width": 100, "height": 100},
            {"id": 6, "app": "Safari", "title": "", "x": 0, "y": 0, "width": 900, "height": 900},
            {"id": 7, "app": "Notes", "title": "", "x": 0, "y": 0, "width": 900, "height": 900}]
    monkeypatch.setattr(s, "windows", lambda: list(wins))
    assert s.resolve("Safari", None) == 6          # the app alone: its largest window, as before
    assert s.resolve("Safari", 5) == 5             # both: that window, not the largest
    assert s.resolve("Safari", 7) is None          # another app's window is not this app's
    assert s.resolve("Safari", 99) is None         # a window that is gone is gone, never another
    assert s.resolve(None, 7) == 7


def test_front_window_is_the_first_ordinary_window_front_to_back():
    raw = [{"kCGWindowNumber": 1, "kCGWindowLayer": 25, "kCGWindowOwnerName": "Dock",
            "kCGWindowBounds": {"Width": 500, "Height": 500}},
           {"kCGWindowNumber": 2, "kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes",
            "kCGWindowBounds": {"Width": 10, "Height": 10}},
           {"kCGWindowNumber": 3, "kCGWindowLayer": 0, "kCGWindowOwnerName": "Safari",
            "kCGWindowBounds": {"Width": 800, "Height": 600}},
           {"kCGWindowNumber": 4, "kCGWindowLayer": 0, "kCGWindowOwnerName": "Notes",
            "kCGWindowBounds": {"Width": 800, "Height": 600}}]
    assert s.front_window(raw) == 3
    assert s.front_window([]) is None


def test_window_ids_reads_every_desktop(monkeypatch):
    from claude_human import screenshot as ss

    class Q:
        kCGWindowListOptionAll = 0
        kCGNullWindowID = 0

        @staticmethod
        def CGWindowListCopyWindowInfo(opts, wid):
            return [{"kCGWindowNumber": 5}, {"kCGWindowNumber": 18738}]

    monkeypatch.setattr(ss, "_quartz", lambda: Q)
    assert ss.window_ids() == {5, 18738}

    class Empty(Q):
        @staticmethod
        def CGWindowListCopyWindowInfo(opts, wid):
            return []

    monkeypatch.setattr(ss, "_quartz", lambda: Empty)
    assert ss.window_ids() is None          # an empty answer is a failed read


def test_activate_uses_open_b(monkeypatch):
    import subprocess as sp
    from claude_human import screenshot as ss
    seen = []
    monkeypatch.setattr(ss.subprocess, "run", lambda argv, **kw: (seen.append(argv), sp.CompletedProcess(argv, 0))[1])
    assert ss.activate("com.googlecode.iterm2") and seen == [["/usr/bin/open", "-b", "com.googlecode.iterm2"]]
    assert not ss.activate(None)


def test_finder_is_never_sent_a_reopen(monkeypatch):
    # Finder answers a reopen with no window open by opening a new one at its default folder, so
    # giving focus back to Finder (the desktop had focus) made a window appear on the visible desktop
    from claude_human import screenshot as ss
    seen = []
    monkeypatch.setattr(ss.subprocess, "run", lambda argv, **k: seen.append(argv))
    assert ss.activate("com.apple.finder") is False and seen == []


# --- a covered window is never captured through the display crop (reported by Dennis, 0.5.0) ------

def test_covered_by_finds_another_app_in_front_that_overlaps():
    settings = win(5, "System Settings", 700, 500, x=200, y=200)
    arc = win(9, "Arc", 800, 600, x=100, y=100)
    assert s.covered_by([arc, settings], 5) == "Arc"
    assert s.covered_by([win(9, "Arc", 100, 100, x=0, y=0), settings], 5) is None, "no overlap"
    assert s.covered_by([settings, arc], 5) is None, "a window behind it does not cover it"
    assert s.covered_by([win(9, "Arc", 800, 600, x=100, y=100, alpha=0.0), settings], 5) is None
    assert s.covered_by([win(7, "System Settings", 300, 200, x=300, y=300), settings], 5) is None, \
        "the same application's own sheet is part of what the grant shows"
    assert s.covered_by([arc], 5) == "", "a window not on screen reads as covered"


def test_system_chrome_in_front_of_everything_does_not_count_but_a_banner_does():
    settings = win(5, "System Settings", 700, 500, x=200, y=200)
    # measured on a Mac: the Dock's window is the whole display, opaque, on layer 20
    dock = win(8, "Dock", 1728, 1117, layer=20)
    menubar = win(2904, "Window Server", 1728, 33, layer=24)
    faint = win(13494, "BetterDisplay", 1, 1, layer=1000, alpha=0.003, x=250, y=250)
    assert s.covered_by([faint, menubar, dock, settings], 5) is None
    banner = win(77, "Notification Center", 400, 120, layer=23, x=600, y=220)
    assert s.covered_by([banner, dock, settings], 5) == "Notification Center", \
        "a notification banner carries another app's message, so it covers"


def test_legacy_capture_refuses_a_covered_window_without_grabbing(monkeypatch):
    grabbed = []

    class Q:
        CGRectInfinite = kCGWindowListOptionOnScreenOnly = kCGNullWindowID = 0
        kCGWindowImageNominalResolution = 0

        @staticmethod
        def CGWindowListCreateImage(*a):
            grabbed.append(a)
            return "the whole display"

    monkeypatch.setattr(s, "_quartz", lambda: Q)
    monkeypatch.setattr(s, "_raw_windows", lambda: [win(9, "Arc", 800, 600, x=100, y=100),
                                                    win(5, "System Settings", 700, 500, x=200, y=200)])
    assert s._grab_legacy(5) is None
    assert grabbed == [], "the display is not even captured for a window that is covered"


class _Session:
    def __init__(self, answer):
        self.answer = answer

    def CGSessionCopyCurrentDictionary(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_screen_locked_reads_the_session_bit(monkeypatch):
    monkeypatch.setattr(s, "_quartz", lambda: _Session({"CGSSessionScreenIsLocked": 1}))
    assert s.screen_locked() is True
    monkeypatch.setattr(s, "_quartz", lambda: _Session({"CGSSessionOnConsoleKey": 1}))
    assert s.screen_locked() is False


def test_no_session_dictionary_is_unknown_not_unlocked(monkeypatch):
    # a process outside the login session gets None, whether the screen is locked or not
    monkeypatch.setattr(s, "_quartz", lambda: _Session(None))
    assert s.screen_locked() is None
    monkeypatch.setattr(s, "_quartz", lambda: _Session(RuntimeError("no window server")))
    assert s.screen_locked() is None


def test_is_locked_uses_the_same_reader(monkeypatch):
    from claude_human import unlock
    monkeypatch.setattr(s, "_quartz", lambda: _Session(None))
    assert unlock.is_locked() is None
    monkeypatch.setattr(s, "_quartz", lambda: _Session({"CGSSessionScreenIsLocked": True}))
    assert unlock.is_locked() is True


def test_capture_approvals_are_read_with_their_dates_in_utc(tmp_path):
    import plistlib
    from datetime import datetime, timezone

    f = tmp_path / "ScreenCaptureApprovals.plist"
    f.write_bytes(plistlib.dumps({
        "file:///Users/someone/Applications/My%20Viewer.app/": {
            "kScreenCaptureApprovalLastAlerted": datetime(2030, 1, 12, 16, 44, 18),
            "kScreenCapturePrivacyHintDate": datetime(2030, 2, 11, 16, 44, 18),
            "kScreenCapturePrivacyHintPolicy": 2592000},
        "com.example.recorder": {"kScreenCaptureApprovalLastAlerted": datetime(2030, 1, 1)},
        "broken": "not a dictionary"}))
    got = s.capture_approvals(f)
    viewer = s.capture_approval_of(got, "/Users/someone/Applications/My Viewer.app")
    assert viewer == {"asked": datetime(2030, 1, 12, 16, 44, 18, tzinfo=timezone.utc),
                      "asks_again": datetime(2030, 2, 11, 16, 44, 18, tzinfo=timezone.utc),
                      "every_s": 2592000}
    assert s.capture_approval_of(got, "com.example.recorder")["asks_again"] is None
    assert s.capture_approval_of(got, "com.example.other") is None and "broken" not in got
    assert s.capture_approvals(tmp_path / "missing.plist") is None


# --- a menu of the window's own helper shows, whatever lies in front of every window ------------

def _pwin(wid, owner, pid, w, h, layer=0, x=0, y=0, alpha=1.0):
    d = win(wid, owner, w, h, layer=layer, x=x, y=y, alpha=alpha)
    d["kCGWindowOwnerPID"] = pid
    return d


def test_sckshot_args_add_each_helper_window():
    assert s.sckshot_args("/b/sckshot", "/t/x.jpg", 42, 0, [7, 8])[-6:] == \
        ["--window", "42", "--with", "7", "--with", "8"]
    assert "--with" not in s.sckshot_args("/b/sckshot", "/t/x.jpg", None, 0, [7])


def test_a_helper_menu_under_a_full_display_overlay_still_gives_a_frame(monkeypatch):
    # measured on a Mac: a notification window that spans the display stays in front of every
    # ordinary window (layer 21, alpha 1.0), and the pane's menu is a window of the pane's
    # extension process, over the settings window
    overlay = _pwin(501, "Notification Center", 500, 1728, 1117, layer=21)
    menu = _pwin(31, "Users & Groups", 310, 140, 82, layer=101, x=674, y=315)
    settings = _pwin(22, "System Settings", 300, 723, 1084, x=60, y=33)
    raw = [overlay, menu, settings]
    monkeypatch.setattr(s, "_raw_windows", lambda: list(raw))
    monkeypatch.setattr(s, "kin_pids", lambda r, wid, **kw: frozenset({310}))
    asked = []

    def sck(wid, max_w, binary, *, env=None, with_ids=()):
        asked.append((wid, list(with_ids)))
        return b"jpeg", 723, 1084

    class Q:
        CGRectInfinite = kCGWindowListOptionOnScreenOnly = kCGNullWindowID = 0
        kCGWindowImageNominalResolution = 0

        @staticmethod
        def CGWindowListCreateImage(*a):
            return None

    monkeypatch.setattr(s, "_quartz", lambda: Q)
    monkeypatch.setattr(s, "_sckshot_frame", sck)
    assert s.capture(22) == (b"jpeg", 723, 1084)
    assert asked == [(22, [31])], "sckshot is given the menu, so the picture shows it"


def test_without_a_helper_window_over_it_the_window_is_captured_alone(monkeypatch):
    settings = _pwin(22, "System Settings", 300, 723, 1084, x=60, y=33)
    beside = _pwin(31, "Users & Groups", 310, 140, 82, layer=101, x=900, y=315)
    monkeypatch.setattr(s, "_raw_windows", lambda: [beside, settings])
    monkeypatch.setattr(s, "kin_pids", lambda r, wid, **kw: frozenset({310}))
    asked = []
    monkeypatch.setattr(s, "_sckshot_frame",
                        lambda wid, m, b, *, env=None, with_ids=(): asked.append(list(with_ids)) or (b"j", 1, 1))
    assert s.capture(22) == (b"j", 1, 1)
    assert asked == [[]]


def test_a_sheet_of_the_window_counts_as_the_window_in_front():
    # the password sheet of a System Settings pane is a window of the pane's extension process,
    # ordered in front of the settings window and over it; typing reaches the sheet, which is the
    # window the person means
    settings = _pwin(22, "System Settings", 300, 723, 1084, x=60, y=33)
    sheet = _pwin(31, "Users & Groups", 310, 420, 260, x=210, y=120)
    own_sheet = _pwin(32, "System Settings", 300, 420, 260, x=210, y=120)
    elsewhere = _pwin(33, "Users & Groups", 310, 420, 260, x=1200, y=120)
    other = _pwin(40, "Notes", 400, 600, 500, x=200, y=100)
    assert s.fronts([settings], 22) is True
    assert s.fronts([sheet, settings], 22, kin={310}) is True
    assert s.fronts([own_sheet, settings], 22) is True
    assert s.fronts([sheet, settings], 22) is False, "an extension that is not kin is another app"
    assert s.fronts([elsewhere, settings], 22, kin={310}) is False, "kin, but not over the window"
    assert s.fronts([other, settings], 22, kin={310}) is False
    assert s.fronts([sheet], 22, kin={310}) is False, "the window itself is not on screen"
    assert s.fronts([], 22) is False


def test_in_front_reads_the_live_list_with_its_kin(monkeypatch):
    settings = _pwin(22, "System Settings", 300, 723, 1084, x=60, y=33)
    sheet = _pwin(31, "Users & Groups", 310, 420, 260, x=210, y=120)
    monkeypatch.setattr(s, "_raw_windows", lambda: [sheet, settings])
    monkeypatch.setattr(s, "kin_pids", lambda r, wid, **kw: frozenset({310}))
    assert s.in_front(22) is True
    monkeypatch.setattr(s, "kin_pids", lambda r, wid, **kw: frozenset())
    assert s.in_front(22) is False


class _Server:
    """A window server with one window on the desktop that shows and two on other desktops."""
    kCGWindowListOptionAll = 0
    kCGWindowListOptionOnScreenOnly = 1
    kCGWindowListExcludeDesktopElements = 16
    kCGNullWindowID = 0
    shown = [dict(win(1, "Notes", 900, 700, title="today"), kCGWindowIsOnscreen=True)]
    elsewhere = [win(2, "Browser", 1200, 800, title="docs"), win(3, "Terminal", 800, 600),
                 win(4, "Browser", 1200, 30), win(5, "Menu", 400, 400, layer=25)]

    @classmethod
    def CGWindowListCopyWindowInfo(cls, opts, wid):
        return list(cls.shown) if opts & cls.kCGWindowListOptionOnScreenOnly else cls.shown + cls.elsewhere


def test_windows_lists_the_desktop_that_shows_and_all_desktops_lists_every_one(monkeypatch):
    monkeypatch.setattr(s, "_quartz", lambda: _Server)
    assert [w["id"] for w in s.windows()] == [1]
    assert "on_screen" not in s.windows()[0]
    every = s.windows(all_desktops=True)
    assert [(w["id"], w["on_screen"]) for w in every] == [(2, False), (1, True), (3, False)]


def test_windows_elsewhere_counts_ordinary_windows_on_other_desktops(monkeypatch):
    monkeypatch.setattr(s, "_quartz", lambda: _Server)
    assert s.windows_elsewhere() == 2

    class Empty(_Server):
        shown, elsewhere = [], []

    monkeypatch.setattr(s, "_quartz", lambda: Empty)
    assert s.windows_elsewhere() == 0


class _Sized:
    """A stand-in for Quartz that knows one image's size and records any scaled context."""

    def __init__(self, w, h):
        self.size = (w, h)
        self.contexts = []

    def CGImageGetWidth(self, img):
        return self.size[0]

    def CGImageGetHeight(self, img):
        return self.size[1]

    def CGBitmapContextCreate(self, data, w, h, *rest):
        self.contexts.append((w, h))
        return ("ctx", w, h)

    def __getattr__(self, name):
        return lambda *a, **k: ("scaled",) if name == "CGBitmapContextCreateImage" else None


def test_downscale_with_no_width_limit_keeps_the_size(monkeypatch):
    Q = _Sized(2880, 1800)
    monkeypatch.setattr(s, "_quartz", lambda: Q)
    assert s._downscale("img", 0) == ("img", 2880, 1800)
    assert s._downscale("img", -1) == ("img", 2880, 1800)
    assert Q.contexts == []


def test_downscale_still_scales_to_a_positive_width(monkeypatch):
    Q = _Sized(2880, 1800)
    monkeypatch.setattr(s, "_quartz", lambda: Q)
    _img, w, h = s._downscale("img", 1100)
    assert (w, h) == (1100, 687) and Q.contexts == [(1100, 687)]
    assert s._downscale("img", 2880) == ("img", 2880, 1800)
