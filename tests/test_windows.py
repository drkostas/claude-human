"""One window at a time: moving it to a desktop, closing it, sizing it, and finding a browser's
window among yabai's. Every act is read back; an answer that could not be read is unknown."""
import json

from claude_human import brave, desktops, screenshot


class FakeWindows:
    """yabai's windows and spaces, and what each window command does to them."""

    def __init__(self):
        self.spaces = [{"uuid": "U1", "index": 1, "label": "one", "is-visible": True},
                       {"uuid": "U2", "index": 2, "label": "two", "is-visible": False}]
        self.wins = [{"id": 7, "space": 1, "app": "Term", "title": "t",
                      "frame": {"x": 0, "y": 0, "w": 500, "h": 400}}]
        self.locked = False
        self.lost = set()                             # ids listed but never located

    def run(self, cmd, **k):
        class R:
            returncode, stdout, stderr = 0, "", ""
        r, args = R(), cmd[2:]
        if args[:2] == ["query", "--spaces"]:
            r.stdout = json.dumps(self.spaces)
        elif args[:2] == ["query", "--windows"] and "--window" in args:
            w = next((w for w in self.wins if str(w["id"]) == args[3]), None)
            if self.locked or w is None or w["id"] in self.lost:
                r.returncode, r.stderr = 1, f"could not locate window with the specified id '{args[3]}'."
            else:
                r.stdout = json.dumps(w)
        elif args[:2] == ["query", "--windows"]:
            r.stdout = json.dumps(self.wins)
        elif args[:1] == ["window"]:
            w = next((w for w in self.wins if str(w["id"]) == args[1]), None)
            if self.locked or w is None or w["id"] in self.lost:
                r.returncode, r.stderr = 1, "could not locate the window to act on!"
            elif args[2] == "--space":
                w["space"] = next(s["index"] for s in self.spaces if s["label"] == args[3])
            elif args[2] == "--move":
                _, x, y = args[3].split(":")
                w["frame"].update(x=float(x), y=float(y))
            elif args[2] == "--resize":
                _, ww, hh = args[3].split(":")
                w["frame"].update(w=float(ww), h=float(hh))
        return r


def _fake(monkeypatch):
    f = FakeWindows()
    monkeypatch.setattr(desktops.subprocess, "run", f.run)
    return f


def test_a_move_succeeds_only_when_the_window_is_read_back_there(monkeypatch):
    f = _fake(monkeypatch)
    assert desktops.move_window(7, "U2") == ("success", "")
    assert desktops.space_of_window(7) == "U2"


def test_a_failed_move_carries_yabais_own_words(monkeypatch):
    f = _fake(monkeypatch)
    f.locked = True
    out, why = desktops.move_window(7, "U2")
    assert out == "failure" and "could not locate" in why


def test_a_window_yabai_lost_is_told_apart_from_a_locked_screen(monkeypatch):
    f = _fake(monkeypatch)
    f.wins.append({"id": 8, "space": 1, "app": "Term", "title": "",
                   "frame": {"x": 0, "y": 0, "w": 500, "h": 400}})
    f.wins.insert(0, {"id": 6, "space": 1, "app": "Term", "title": "",
                      "frame": {"x": 0, "y": 0, "w": 500, "h": 400}})
    f.lost |= {6, 8}                                  # two lost at once: 7 is the one found
    assert desktops.lost(8) is True and desktops.lost(6) is True and desktops.lost(7) is False
    assert desktops.lost(99) is False                 # not listed at all
    out, why = desktops.move_window(8, "U2")
    assert out == "failure" and why.startswith(desktops.LOST) and "could not locate" in why
    f.locked = True                                   # nothing can be found: cannot be told
    assert desktops.lost(8) is None
    out, why = desktops.move_window(7, "U2")
    assert out == "failure" and not why.startswith(desktops.LOST)


def test_a_lone_window_yabai_cannot_find_is_unknown_not_lost(monkeypatch):
    f = _fake(monkeypatch)
    f.lost.add(7)
    assert desktops.lost(7) is None


def test_a_move_to_a_desktop_that_is_gone_says_so(monkeypatch):
    _fake(monkeypatch)
    assert desktops.move_window(7, "U9")[0] == "failure"


def test_a_window_that_cannot_be_found_after_a_move_is_unknown(monkeypatch):
    _fake(monkeypatch)
    assert desktops.move_window(99, "U2")[0] == "unknown"


def test_close_is_success_only_once_the_window_server_drops_the_id(monkeypatch):
    _fake(monkeypatch)
    assert desktops.close_window(7, wait=1, window_ids=lambda: {1, 2})[0] == "success"
    assert desktops.close_window(7, wait=0.6, window_ids=lambda: {7})[0] == "failure"


def test_the_fill_frame_is_the_usable_area_of_the_windows_screen():
    found = [((0, 0, 1728, 1117), (58, 0, 1670, 1084))]       # Dock on the left, menu bar on top
    win = {"frame": {"x": 10, "y": 30, "w": 587, "h": 467}}
    target = desktops.fill_frame(win, found)
    assert target == {"x": 58, "y": 33, "w": 1670, "h": 1084}
    assert desktops.fills(win, target) is False
    assert desktops.fills({"frame": dict(target)}, target) is True
    assert desktops.fills(win, None) is None and desktops.fill_frame({}, found) is None


def test_frame_window_reads_the_frame_back(monkeypatch):
    _fake(monkeypatch)
    target = {"x": 58, "y": 33, "w": 1670, "h": 1084}
    assert desktops.frame_window(7, target) == ("success", "")


def test_a_window_yabai_lost_is_sized_through_the_fallback(monkeypatch):
    f = _fake(monkeypatch)
    f.locked = True                                   # every window command fails
    target = {"x": 58, "y": 33, "w": 1670, "h": 1084}
    calls = []
    out = desktops.frame_window(7, target, fallback=lambda wid, t: calls.append(wid) or dict(t))
    assert out == ("success", "") and calls == [7]
    assert desktops.frame_window(7, target, fallback=lambda wid, t: None)[0] == "failure"


def test_unknown_listings_are_none_not_empty(monkeypatch):
    def broken(cmd, **k):
        class R:
            returncode, stdout, stderr = 0, "[", ""
        return R()
    monkeypatch.setattr(desktops.subprocess, "run", broken)
    assert desktops.all_windows() is None and desktops.space_of_window(7) is None


# ------------------------------------------------------------------------------- the browser

YW = [{"id": 1, "app": "Brave Browser", "title": "Inbox - Brave", "frame": {"x": 58, "y": 33}},
      {"id": 2, "app": "Brave Browser", "title": "Docs - Brave", "frame": {"x": 58, "y": 33}},
      {"id": 3, "app": "Brave Browser", "title": "", "frame": {"x": 100, "y": 100}},
      {"id": 4, "app": "Other", "title": "", "frame": {"x": 100, "y": 100}}]


def test_one_window_at_a_corner_is_matched_and_a_shared_corner_needs_the_name():
    assert brave.match_by_origin((100, 100), YW) == 3
    assert brave.match_by_origin((58, 33), YW) is None
    assert brave.match_by_origin((58, 33), YW, name="Docs") == 2


def _at_one_corner(*titles):
    return [{"id": i, "app": "Brave Browser", "title": t, "frame": {"x": 58, "y": 33}} for i, t in enumerate(titles, 1)]


def test_a_title_that_ends_with_the_profile_s_name_is_still_the_window_s():
    both = _at_one_corner("Claude - Brave - Work", "Messenger - Brave - Work")
    assert brave.match_by_origin((58, 33), both, name="Claude") == 1
    assert brave.match_by_origin((58, 33), both, name="Messenger") == 2
    items = [{"origin": (58, 33), "name": "Claude", "w": "a"}, {"origin": (58, 33), "name": "Messenger", "w": "b"}]
    assert {k: v["w"] for k, v in brave.join_by_origin(items, both).items()} == {1: "a", 2: "b"}


def test_a_title_that_only_looks_like_the_window_s_is_never_taken():
    # the same name in two profiles is two windows, so neither is guessed
    twins = _at_one_corner("Claude - Brave - Work", "Claude - Brave - Personal")
    assert brave.match_by_origin((58, 33), twins, name="Claude") is None
    # a longer name that begins alike, and a page whose own title carries the browser's words
    near = _at_one_corner("Claude Code - Brave - Work", "Claude - Brave - review - Brave")
    assert brave.match_by_origin((58, 33), near, name="Claude") is None


def test_the_join_eliminates_the_last_pair_at_a_corner():
    items = [{"origin": (58, 33), "name": "Inbox", "w": "a"}, {"origin": (58, 33), "name": "?", "w": "b"},
             {"origin": (100, 100), "name": "", "w": "c"}]
    joined = brave.join_by_origin(items, YW)
    assert {k: v["w"] for k, v in joined.items()} == {1: "a", 2: "b", 3: "c"}


def test_two_unnamed_windows_at_one_corner_stay_unjoined():
    items = [{"origin": (58, 33), "name": "", "w": "a"}, {"origin": (58, 33), "name": "", "w": "b"}]
    assert brave.join_by_origin(items, YW) == {}


def test_tabs_are_empty_when_the_browser_is_not_running_and_none_when_unknown(monkeypatch):
    monkeypatch.setattr(brave, "running", lambda app=brave.APP, env=None: False)
    assert brave.tabs() == []
    monkeypatch.setattr(brave, "running", lambda app=brave.APP, env=None: None)
    assert brave.tabs() is None


def test_a_closed_tab_is_success_only_when_gone_on_a_reread(monkeypatch):
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, ""))
    monkeypatch.setattr(brave, "tabs", lambda app=brave.APP, env=None: [{"tab": "5"}])
    assert brave.close_tab("1", "5") == "failure"
    assert brave.close_tab("1", "6") == "success"
    assert brave.close_tab("1", "x") == "failure"
    monkeypatch.setattr(brave, "tabs", lambda app=brave.APP, env=None: None)
    assert brave.close_tab("1", "6") == "unknown"


def test_keep_front_gives_the_person_their_app_back(monkeypatch):
    given = []
    monkeypatch.setattr(screenshot, "activate", lambda b, env=None: given.append(b) or True)
    assert screenshot.keep_front("com.example.term", lambda: "com.brave.Browser", watch=0) == "com.example.term"
    assert given == ["com.example.term"]
    assert screenshot.keep_front("com.example.term", lambda: "com.example.term", watch=0) is None
    assert screenshot.keep_front(screenshot.LOGIN_WINDOW, lambda: "x", watch=0) is None
    assert screenshot.keep_front(None, lambda: "x", watch=0) is None


def test_keep_front_can_bring_the_app_back_through_the_callers_function(monkeypatch):
    monkeypatch.setattr(screenshot, "activate", lambda b, env=None: (_ for _ in ()).throw(AssertionError("default used")))
    mine = []
    assert screenshot.keep_front("com.example.term", lambda: "com.brave.Browser", watch=0,
                                 activate_app=mine.append) == "com.example.term"
    assert mine == ["com.example.term"]


def _w(wid, owner, pid, x, y, w, h, alpha=1.0, layer=0):
    return {"kCGWindowNumber": wid, "kCGWindowOwnerName": owner, "kCGWindowOwnerPID": pid, "kCGWindowLayer": layer,
            "kCGWindowAlpha": alpha, "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


#: an iTerm2 window lying over the right half of a Viber window, front to back, with the Dock's
#: full-display window and a menu of Viber's own in front of both
OVERLAP = [_w(1, "Dock", 600, 0, 0, 1728, 1117, layer=20), _w(2, "Viber", 300, 300, 300, 200, 150, layer=101),
           _w(3, "iTerm2", 400, 800, 100, 900, 900), _w(4, "Viber", 300, 100, 100, 1200, 800)]


def test_covered_at_names_the_window_on_top_at_the_point_only():
    from claude_human.screenshot import covered_at
    assert covered_at(OVERLAP, 4, 1000, 500) == "iTerm2"          # under the iTerm2 window
    assert covered_at(OVERLAP, 4, 400, 500) is None               # the uncovered left half
    assert covered_at(OVERLAP, 4, 350, 350) is None               # under its own menu
    assert covered_at(OVERLAP, 3, 1000, 500) is None              # iTerm2 is on top there
    assert covered_at(OVERLAP, 4, 1500, 1000) == ""               # outside the window
    assert covered_at(OVERLAP, 9, 400, 500) == ""                 # not on screen
    faint = [_w(5, "Overlay", 700, 0, 0, 1728, 1117, alpha=0.003)] + OVERLAP
    assert covered_at(faint, 4, 400, 500) is None


def test_a_full_screen_overlay_above_the_ordinary_layer_does_not_cover_a_click():
    # the list at a refused click: Tuck (layer 999, alpha 0), Notification Center and the Dock as
    # full-screen windows on layers 21 and 20, then the app's own window on layer 0
    from claude_human.screenshot import covered_at
    raw = [_w(1, "Tuck", 800, 0, 0, 1728, 1117, alpha=0.0, layer=999),
           _w(2, "Notification Center", 500, 0, 0, 1728, 1117, layer=21),
           _w(3, "Dock", 600, 0, 0, 1728, 1117, layer=20),
           _w(15735, "Rakuten Viber", 300, 300, 100, 900, 700)]
    assert covered_at(raw, 15735, 554, 194, (1728, 1117)) is None
    assert covered_at(raw, 15735, 554, 194) == "Notification Center"     # without the display it still counts
    banner = [_w(4, "Notification Center", 500, 1000, 120, 360, 90, layer=21)] + raw
    assert covered_at(banner, 15735, 554, 194, (1728, 1117)) is None             # beside the banner
    assert covered_at(banner, 15735, 1100, 150, (1728, 1117)) == "Notification Center"   # under it
    full_app = [_w(6, "Other", 700, 0, 0, 1728, 1117)] + raw
    assert covered_at(full_app, 15735, 554, 194, (1728, 1117)) == "Other"   # a full-screen ordinary window covers


#: System Settings (pid 300) with the menu of a pop-up button open over it: the menu is a window of
#: the pane's extension process (pid 310), as macOS draws each Settings pane in its own process
SETTINGS = [_w(1, "Users & Groups", 310, 674, 315, 140, 82, layer=101),
            _w(2, "System Settings", 300, 60, 33, 723, 1084)]
APPS = {300: "com.apple.systempreferences", 310: None, 400: "com.googlecode.iterm2"}
POINTS = {310: "com.apple.Settings.extension.ui", 300: None, 400: None}
EXES = {300: "/System/Applications/System Settings.app/Contents/MacOS/System Settings",
        310: "/System/Library/ExtensionKit/Extensions/UsersGroups.appex/Contents/MacOS/UsersGroups",
        400: "/Applications/iTerm.app/Contents/MacOS/iTerm2"}


def test_a_menu_of_the_windows_own_extension_does_not_cover_a_click_on_it():
    from claude_human.screenshot import covered_at, covered_by, kin_pids
    kin = kin_pids(SETTINGS, 2, app_of=APPS.get, host_of=POINTS.get, exe_of=EXES.get)
    assert kin == {310}
    assert covered_at(SETTINGS, 2, 700, 350, kin=kin) is None          # a click on the menu's item
    assert covered_by(SETTINGS, 2, kin) is None
    assert covered_at(SETTINGS, 2, 700, 350) == "Users & Groups"       # without kin, as before


def test_an_extension_of_another_app_is_no_kin_and_still_covers():
    from claude_human.screenshot import covered_at, kin_pids
    raw = [_w(1, "Users & Groups", 310, 674, 315, 140, 82, layer=101), _w(3, "iTerm2", 400, 0, 0, 900, 900)]
    kin = kin_pids(raw, 3, app_of=APPS.get, host_of=POINTS.get, exe_of=EXES.get)
    assert kin == frozenset()
    assert covered_at(raw, 3, 700, 350, kin=kin) == "Users & Groups"
    unread = kin_pids(SETTINGS, 2, app_of=lambda pid: None, host_of=POINTS.get, exe_of=EXES.get)
    assert unread == frozenset()                                       # an app that cannot be read has no kin
    boom = kin_pids(SETTINGS, 2, app_of=APPS.get, host_of=lambda pid: 1 / 0, exe_of=EXES.get)
    assert boom == frozenset()


def test_the_extension_point_comes_from_either_plist_shape():
    from claude_human.screenshot import extension_point
    assert extension_point({"EXAppExtensionAttributes": {"EXExtensionPointIdentifier": "a.b"}}) == "a.b"
    assert extension_point({"NSExtension": {"NSExtensionPointIdentifier": "c.d"}}) == "c.d"
    assert extension_point({}) is None and extension_point(None) is None


def test_a_kin_menu_over_the_window_is_seen_so_the_picture_shows_it():
    from claude_human.screenshot import kin_over
    assert kin_over(SETTINGS, 2, {310}) is True
    assert kin_over(SETTINGS, 2, set()) is False
    beside = [_w(1, "Users & Groups", 310, 900, 315, 140, 82, layer=101), SETTINGS[1]]
    assert kin_over(beside, 2, {310}) is False                         # not over the window


def test_the_kin_windows_over_the_window_are_named_front_to_back():
    from claude_human.screenshot import kin_windows_over
    sheet = _w(3, "Users & Groups", 310, 100, 100, 400, 300, layer=0)
    assert kin_windows_over([SETTINGS[0], sheet, SETTINGS[1]], 2, {310}) == [1, 3]
    assert kin_windows_over(SETTINGS, 2, set()) == []
    assert kin_windows_over(SETTINGS, 99, {310}) == []                 # the window is not on screen


def test_bundle_info_reads_the_innermost_bundle_of_that_kind(tmp_path):
    import plistlib
    from claude_human.process import bundle_info
    appex = tmp_path / "Host.app" / "Contents" / "PlugIns" / "Pane.appex"
    (appex / "Contents" / "MacOS").mkdir(parents=True)
    (tmp_path / "Host.app" / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "host"}))
    (appex / "Contents" / "Info.plist").write_bytes(plistlib.dumps({"CFBundleIdentifier": "pane"}))
    exe = str(appex / "Contents" / "MacOS" / "Pane")
    assert bundle_info(exe, ".appex")["CFBundleIdentifier"] == "pane"
    assert bundle_info(exe, ".app")["CFBundleIdentifier"] == "host"
    assert bundle_info(str(tmp_path / "bin" / "tool"), ".app") is None
    assert bundle_info(None, ".app") is None


def test_an_extension_outside_the_system_and_the_hosts_bundle_is_no_kin(tmp_path):
    # any program can sit in a folder named X.appex and declare the host's extension point; its
    # windows must not be shown or clicked under a grant for the host
    import plistlib
    from claude_human.screenshot import covered_at, kin_pids
    fake = tmp_path / "Pane.appex" / "Contents"
    (fake / "MacOS").mkdir(parents=True)
    (fake / "Info.plist").write_bytes(plistlib.dumps(
        {"EXAppExtensionAttributes": {"EXExtensionPointIdentifier": "com.apple.Settings.extension.ui"}}))
    exes = {**EXES, 310: str(fake / "MacOS" / "Pane")}
    kin = kin_pids(SETTINGS, 2, app_of=APPS.get, exe_of=exes.get)      # the extension point read from disk
    assert kin == frozenset()
    assert covered_at(SETTINGS, 2, 700, 350, kin=kin) == "Users & Groups"
    bundled = {**EXES, 300: "/Applications/Host.app/Contents/MacOS/Host",
               310: "/Applications/Host.app/Contents/PlugIns/Pane.appex/Contents/MacOS/Pane"}
    apps = {**APPS, 300: "com.apple.systempreferences"}
    assert kin_pids(SETTINGS, 2, app_of=apps.get, host_of=POINTS.get, exe_of=bundled.get) == {310}
    beside = {**bundled, 310: "/Applications/Host.app.evil/Pane.appex/Contents/MacOS/Pane"}
    assert kin_pids(SETTINGS, 2, app_of=apps.get, host_of=POINTS.get, exe_of=beside.get) == frozenset()
