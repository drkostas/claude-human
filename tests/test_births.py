"""A browser window that is written down when it opens, so that one whose script was killed is found and closed."""
import contextlib
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from claude_human import births, brave, desktops


@pytest.fixture(autouse=True)
def _the_screen_is_not_asked(monkeypatch):
    """What is shown is test_desktops' subject. Here yabai is a stand-in that counts what it is told."""
    monkeypatch.setattr(desktops, "view_kept", lambda *a, **k: contextlib.nullcontext())

REAL_START = births.browser_started       # before the fixture puts a stand-in there
HERE = Path(__file__).resolve().parents[1] / "src"


def _open(**k):
    ids = {"100"}
    return brave.new_window(ids=lambda: set(ids), yids=lambda: {7} | ({41} if "200" in ids else set()),
                            make=lambda: ids.add("200") or "200", step=0.01, **k)


def _record(window="200"):
    return json.loads((births.folder() / f"{window}.json").read_text())


def test_a_window_is_written_down_with_who_opened_it():
    assert _open(lasts="process") == ("200", 41)
    got = _record()
    assert (got["opener"], got["yabai"], got["lasts"], got["pid"], got["app"]) == (
        "a-test", 41, "process", os.getpid(), brave.APP)
    assert _open(opener="another") == ("200", 41) and _record()["opener"] == "another"
    assert not [k for k in got if k in ("url", "title")], "no address and no title is written"


def test_it_is_written_before_anything_else_can_go_wrong():
    # the script may be killed while the window is named or while yabai is asked
    def dies(*a):
        raise KeyboardInterrupt
    ids = {"100"}
    with pytest.raises(KeyboardInterrupt):
        brave.new_window(ids=lambda: set(ids), yids=lambda: None, make=lambda: ids.add("200") or "200", name="x",
                         named=dies, lasts="process")
    assert _record()["lasts"] == "process"


def test_a_window_goes_to_its_desktop_when_it_opens(monkeypatch):
    moved = []
    place = lambda y, d: moved.append((y, d)) or "success"      # noqa: E731
    _open(place=place)
    assert moved == []
    _open(desktop="D-1", place=place)
    assert moved == [(41, "D-1")] and (_record()["desktop"], _record()["placed"]) == ("D-1", "success")
    monkeypatch.setenv("CLAUDE_HUMAN_DESKTOP", "D-2")
    _open(place=place)
    assert moved[-1] == (41, "D-2")


def test_a_move_that_raises_still_gives_the_window(monkeypatch):
    monkeypatch.setattr(desktops, "move_window", lambda *a, **k: 1 / 0)
    assert _open(desktop="D-1") == ("200", 41) and _record()["placed"] == "unknown"


def test_a_window_is_left_only_when_its_own_process_has_ended():
    r = {"lasts": "process", "pid": 5, "started": 100.0}
    say = lambda alive, now, **k: births.left({**r, **k}, alive=lambda p: alive, started=lambda p: now)  # noqa: E731
    assert say(True, 100.0) is False
    assert say(False, None) is True
    assert say(True, 900.0) is True, "another process has the pid now"
    assert say(None, None) is None and say(True, None) is None and say(True, 5.0, started=None) is None
    assert say(False, None, lasts="kept") is False, "kept on purpose"
    assert say(False, None, lasts=None) is False, "the caller did not say, so nothing follows from its end"
    assert say(True, 100.0, lasts="over") is True


def test_the_records_of_closed_windows_go_and_an_unread_list_removes_nothing():
    births.born("1", brave.APP, lasts="process")
    births.born("2", brave.APP, lasts="kept")
    births.born("3", "Another Browser")
    births.change("1", at=time.time() - 300)
    births.change("2", at=time.time() - 200)
    assert births.windows(open_ids={"1", "2"}) and [r["window"] for r in births.windows(open_ids={"1", "2"})] == ["1", "2"]
    assert [r["window"] for r in births.windows(open_ids={"2"})] == ["2"]
    assert not (births.folder() / "1.json").exists() and (births.folder() / "3.json").exists()


def test_a_browser_that_does_not_answer_removes_nothing(monkeypatch):
    births.born("1", brave.APP, lasts="over")
    monkeypatch.setattr(brave, "_read_window_ids", lambda *a, **k: None)
    assert births.windows() is None and births.close_left() is None and births.main([]) == 2
    assert (births.folder() / "1.json").exists()


def test_a_window_that_opened_after_the_list_was_taken_is_not_forgotten():
    births.born("9", brave.APP, lasts="process")
    assert births.windows(open_ids={"1"}) == [] and (births.folder() / "9.json").exists()


def test_a_broken_file_and_a_disk_that_takes_nothing_stop_no_script(monkeypatch):
    births.folder().mkdir(parents=True, exist_ok=True)
    (births.folder() / "5.json").write_text("{")
    assert births.windows(open_ids={"5"}) == []
    monkeypatch.setattr(births.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("full")))
    assert births.born("6", brave.APP) is False and _open() == ("200", 41)


class Browser:
    """The windows a browser has, as `osa` answers for them. `stuck` ones do not close."""

    def __init__(self, monkeypatch, open_, stuck=()):
        self.open, self.stuck, self.asked, self.used = set(open_), set(stuck), [], {}
        monkeypatch.setattr(brave, "osa", self.osa)
        monkeypatch.setattr(brave, "_read_window_ids", lambda *a, **k: set(self.open))
        monkeypatch.setattr(brave, "blocked_by", lambda *a, **k: None)

    def osa(self, script, *a, **k):
        if "count of tabs" in script:
            return 0, self.used.get(script.split("whose id is ")[1].split(")")[0], "1,99,true")
        if "to close (first window whose id is " in script:
            w = script.split("whose id is ")[1].rstrip(")")
            self.asked.append(w)
            if w not in self.stuck:
                self.open.discard(w)
        return 0, "1"


def test_only_the_windows_nobody_needs_are_closed(monkeypatch):
    b = Browser(monkeypatch, {"1", "2", "3", "4", "5"}, stuck={"4"})
    for w, lasts in (("1", "process"), ("2", "kept"), ("3", "over"), ("4", "over"), ("5", None)):
        births.born(w, brave.APP, lasts=lasts)
    got = {r["window"]: r["closed"] for r in births.close_left()}
    assert got == {"3": True, "4": False} and b.open == {"1", "2", "4", "5"}
    assert _record("4")["lasts"] == "over" and not (births.folder() / "3.json").exists()
    b.stuck.clear()
    assert births.main(["--close-left"]) == 0 and "4" not in b.open, "the next try closes it"


def test_a_close_that_did_not_work_is_written_down(monkeypatch):
    b = Browser(monkeypatch, {"1"}, stuck={"1"})
    births.born("1", brave.APP, lasts="process")
    assert brave.close_window("1") is False and _record("1")["lasts"] == "over"
    monkeypatch.setattr(brave, "_read_window_ids", lambda *a, **k: None)
    births.change("1", lasts="process")
    assert brave.close_window("1") is None and _record("1")["lasts"] == "over"
    assert b.asked == ["1", "1"]


def _run(monkeypatch, *, fails=False, **k):
    def opens(app, **kw):
        births.born("7", app, lasts=kw.get("lasts"))
        return "7", None

    def answer(*a, **kw):
        if fails:
            raise RuntimeError("the script threw")
        return "done"
    monkeypatch.setattr(brave, "new_window", opens)
    monkeypatch.setattr(brave, "js_in", lambda *a, **kw: "true")
    monkeypatch.setattr(brave, "_answer", answer)
    return brave.run("-", "1", **k)


def test_a_run_says_how_long_its_window_lasts(monkeypatch, tmp_path):
    b = Browser(monkeypatch, {"7"})
    _run(monkeypatch, state=tmp_path)
    assert b.open == set() and not (births.folder() / "7.json").exists()
    b.open = {"7"}
    _run(monkeypatch, state=tmp_path, keep_open=True)
    assert b.open == {"7"} and _record("7")["lasts"] == "kept"


def test_a_failed_run_leaves_no_window_that_nobody_can_find(monkeypatch, tmp_path):
    b = Browser(monkeypatch, {"7"})
    with pytest.raises(RuntimeError):
        _run(monkeypatch, fails=True, state=tmp_path, keep_open=True)
    assert b.open == set(), "its id was never said, so nobody could go on in it"
    b.open = {"7"}
    with pytest.raises(RuntimeError):
        _run(monkeypatch, fails=True, state=tmp_path, keep_open=True, key="me")
    assert b.open == {"7"} and _record("7")["lasts"] == "kept", "the next run with the key goes on in it"


def test_a_prompt_that_holds_the_browser_leaves_the_window_for_later(monkeypatch, tmp_path):
    b, held = Browser(monkeypatch, {"7"}), iter([None])
    _run(monkeypatch, state=tmp_path, blocker=lambda: next(held, "a prompt"))
    assert b.open == {"7"} and _record("7")["lasts"] == "over"


SCRIPT = """
    import sys, time
    from pathlib import Path
    from claude_human import births, brave
    ids = {{"100"}}
    brave.osa = lambda script, *a, **k: (Path({log!r}).open("a").write(script + "\\n"), (0, "1"))[1]
    brave._read_window_ids = lambda *a, **k: set()
    brave.blocked_by = lambda *a, **k: None
    opens = brave.new_window
    brave.new_window = lambda app, **k: opens(app, ids=lambda: set(ids), yids=lambda: None,
                                              make=lambda: ids.add("200") or "200", **k)
    def waits(*a, **k):
        print("in the middle", flush=True)
        time.sleep(60)
    brave.js_in = waits
    Path({js!r}).write_text("1")
    sys.exit(brave.main(["-", {js!r}]))
"""


@pytest.mark.skipif(sys.platform != "darwin", reason="when a process started is read from macOS")
@pytest.mark.parametrize("number,closed", [(signal.SIGTERM, True), (signal.SIGHUP, True), (signal.SIGKILL, False)])
def test_a_script_killed_in_the_middle_leaves_nothing_behind(tmp_path, number, closed):
    log = tmp_path / "asked"
    code = textwrap.dedent(SCRIPT).format(log=str(log), js=str(tmp_path / "x.js"))
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": str(HERE)})
    try:
        assert p.stdout.readline() == "in the middle\n"
        assert births.windows(open_ids={"200"})[0]["left"] is False, "it is still at work"
        p.send_signal(number)
        p.wait(20)
    finally:
        p.kill()
        p.stdout.close()
    assert ("to close (first window whose id is 200)" in log.read_text() if log.exists() else False) is closed
    rest = births.windows(open_ids={"200"})
    assert rest == [] if closed else [r["left"] for r in rest] == [True]


def test_a_window_is_not_closed_when_its_script_could_not_be_looked_up(monkeypatch):
    b = Browser(monkeypatch, {"1"})
    births.born("1", brave.APP, lasts="process")
    assert births.close_left(alive=lambda pid: None) == [] and b.open == {"1"}


def test_another_browsers_window_with_the_same_number_is_not_taken_for_this_ones(monkeypatch):
    b = Browser(monkeypatch, {"1"})
    births.born("1", "Another Browser", lasts="over")
    assert births.windows(open_ids={"1"}) == [] and births.close_left() == [] and b.open == {"1"}


def test_a_number_the_browser_gave_before_it_was_started_anew_is_no_record(monkeypatch):
    b = Browser(monkeypatch, {"1", "2"})
    births.born("1", brave.APP, lasts="over")
    births.change("1", at=time.time() - 100)
    births.born("2", brave.APP, lasts="kept")
    monkeypatch.setattr(births, "browser_started", lambda *a, **k: None)
    assert births.windows() is None and births.close_left() is None, "when it started is not known"
    monkeypatch.setattr(births, "browser_started", lambda *a, **k: time.time() - 50)
    assert births.close_left() == [] and b.open == {"1", "2"}
    assert [r["window"] for r in births.windows()] == ["2"] and not (births.folder() / "1.json").exists()


@pytest.mark.skipif(sys.platform != "darwin", reason="when a process started is read from macOS")
def test_when_the_browser_started_is_read_from_its_process(monkeypatch):
    monkeypatch.setattr(births, "browser_started", REAL_START)
    monkeypatch.setattr(births.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, f"{os.getpid()}\n"))
    assert 0 < time.time() - births.browser_started("Any Browser") < 3600
    monkeypatch.setattr(births.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, ""))
    assert births.browser_started("Any Browser") is None


def test_yabai_is_told_where_the_window_goes_before_it_is_made(monkeypatch):
    said = []

    def yabai(args, **k):
        said.append(" ".join(args))
        return subprocess.CompletedProcess(args, 0, "", "")
    monkeypatch.setattr(desktops, "_run", yabai)
    monkeypatch.setattr(desktops, "spaces", lambda **k: [{"uuid": "D-1", "index": 7, "label": "", "visible": False}])
    ids = {"100"}

    def make():
        said.append("made")
        ids.add("200")
        return "200"
    opens = lambda **k: brave.new_window(ids=lambda: set(ids), yids=lambda: None, make=make, step=0.01, **k)  # noqa: E731
    opens(desktop="D-1")
    label = said[0].split("label=")[1].split()[0]
    assert said == [f"rule --add --one-shot label={label} app=^Brave Browser$ space=7", "made", f"rule --remove {label}"]
    said.clear()
    opens()
    opens(desktop="D-9")
    assert said == ["made", "made"], "no desktop asked for, and one that is gone"
    said.clear()
    with pytest.raises(ZeroDivisionError):
        brave.new_window(ids=lambda: set(), yids=lambda: None, make=lambda: 1 / 0, desktop="D-1")
    assert said[-1].startswith("rule --remove "), "the rule never waits for a window of the person's"
    # reading what is open takes seconds on a busy machine, and a window the person opens then is not this rule's
    said.clear()
    brave.new_window(ids=lambda: said.append("listed") or set(ids), yids=lambda: said.append("yabai") and None, make=make,
                     step=0.01, desktop="D-1")
    assert [s.split(" label=")[0] for s in said][:4] == ["listed", "yabai", "rule --add --one-shot", "made"]
    # a profile's window comes up after the call, so the rule stands until it is there
    said.clear()
    monkeypatch.setattr(brave, "_open_in_profile", lambda *a: said.append("asked") or ids.add("300"))
    brave.new_window(ids=lambda: said.append("listed") or set(ids), yids=lambda: None, step=0.01, desktop="D-1", profile="P")
    assert [s.split(" ")[0] for s in said] == ["listed", "rule", "asked", "listed", "rule"]


def _two_at_once(monkeypatch, *, ours, corner=(10.0, 10.0), front="D-0", told=None):
    """The person opens window 42 in the moment the script opens 41. `ours` is the desktop yabai put the script's on."""
    moved, yours = [], 7 if ours != 7 else 1
    monkeypatch.setattr(desktops, "expect", lambda *a, **k: "x" if told is None else told.append(a) or "x")
    monkeypatch.setattr(desktops, "unexpect", lambda *a, **k: None)
    monkeypatch.setattr(desktops, "all_windows", lambda **k: [
        {"id": 7, "app": brave.APP, "space": 7, "title": "", "frame": {"x": 1, "y": 1, "w": 5, "h": 5}},
        {"id": 41, "app": brave.APP, "space": ours, "title": "", "frame": {"x": 10, "y": 10, "w": 5, "h": 5}},
        {"id": 42, "app": brave.APP, "space": yours, "title": "", "frame": {"x": 32, "y": 32, "w": 5, "h": 5}}])
    monkeypatch.setattr(desktops, "query", lambda *a, **k: [{"uuid": "D-0", "index": 1, "has-focus": front == "D-0"},
                                                            {"uuid": "D-1", "index": 7, "has-focus": front == "D-1"}])
    monkeypatch.setattr(brave, "window_origin", lambda *a, **k: corner)
    monkeypatch.setattr(desktops, "move_window", lambda w, d, **k: moved.append((w, d)) or ("success", ""))
    ids = {"100"}
    got = brave.new_window(ids=lambda: set(ids), yids=lambda: {7} | ({41, 42} if "200" in ids else set()),
                           make=lambda: ids.add("200") or "200", step=0.01, desktop="D-1")
    return got, moved


def test_a_window_the_person_opens_in_that_moment_stays_where_they_are(monkeypatch):
    assert _two_at_once(monkeypatch, ours=1) == (("200", 41), [(42, "D-0"), (41, "D-1")]), "the rule took the person's"
    assert _two_at_once(monkeypatch, ours=7) == (("200", 41), [(41, "D-1")]), "the rule took the script's"
    assert _two_at_once(monkeypatch, ours=1, corner=None) == (("200", None), [(42, "D-0")]), "neither is hidden in doubt"
    assert _two_at_once(monkeypatch, ours=1, front="D-1") == (("200", 41), [(41, "D-1")]), "the person is on that desktop"


def test_two_scripts_at_once_never_move_each_others_window(monkeypatch):
    # each thread is a script with a window of its own; `meet` holds both between their first listing and their window
    ids, places, rules, moved, meet = {"100"}, {}, [], [], threading.Barrier(2)
    monkeypatch.setattr(desktops, "expect", lambda *a, **k: rules.append(7) or "x")
    monkeypatch.setattr(desktops, "unexpect", lambda *a, **k: None)
    monkeypatch.setattr(desktops, "query", lambda *a, **k: [{"uuid": "D-0", "index": 1, "has-focus": True},
                                                            {"uuid": "D-1", "index": 7, "has-focus": False}])
    monkeypatch.setattr(desktops, "all_windows", lambda **k: [
        {"id": w, "app": brave.APP, "space": s, "title": "", "frame": {"x": w, "y": w, "w": 5, "h": 5}}
        for w, s in dict(places).items()])
    monkeypatch.setattr(desktops, "move_window", lambda w, d, **k: moved.append((w, d)) or ("success", ""))
    monkeypatch.setattr(brave, "window_origin", lambda w, *a, **k: (float(w) - 160, float(w) - 160))

    def script(number):
        def make():
            with contextlib.suppress(threading.BrokenBarrierError):
                meet.wait(0.5)
            places[number - 160] = rules.pop() if rules else 1
            ids.add(str(number))
            time.sleep(0.1)
            return str(number)
        return brave.new_window(ids=lambda: set(ids), yids=lambda: {7} | set(places), make=make, step=0.01, desktop="D-1")
    with ThreadPoolExecutor(2) as pool:
        got = sorted(pool.map(script, (201, 202)))
    assert got == [("201", 41), ("202", 42)] and set(places.values()) == {7}, "each knows its own, on its desktop"
    assert {d for _, d in moved} == {"D-1"}, "and none went to the desktop in front"


def test_a_script_that_cannot_wait_longer_opens_its_window_and_moves_no_other(monkeypatch):
    monkeypatch.setattr(brave, "_deadline", time.monotonic() + 0.2)
    with births.one_at_a_time() as held:
        assert held is True
        began, told = time.monotonic(), []
        got, moved = _two_at_once(monkeypatch, ours=1, told=told)
    assert told == [], "yabai gets no rule, which would take the other script's window"
    assert time.monotonic() - began < 2, "the run's own time limit is kept"
    assert got == ("200", 41) and moved == [(41, "D-1")], "the other one may be another script's"
    monkeypatch.setattr(brave, "_deadline", None)
    monkeypatch.setattr(births.os, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("full")))
    with births.one_at_a_time() as held:
        assert held is False


def test_a_script_that_is_killed_lets_go(tmp_path):
    code = "from claude_human import births\nimport time\nwith births.one_at_a_time():\n print('held', flush=True)\n time.sleep(60)"
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": str(HERE)})
    try:
        assert p.stdout.readline() == "held\n"
        with births.one_at_a_time(0.2) as held:
            assert held is False
    finally:
        p.kill()
        p.wait(10)
        p.stdout.close()
    with births.one_at_a_time(0.2) as held:
        assert held is True


def test_a_window_that_opens_while_the_list_is_read_keeps_its_record(monkeypatch):
    # the list was taken before the window was there, and its file was there when the files were read
    births.born("1", brave.APP, lasts="process")
    monkeypatch.setattr(brave, "_read_window_ids", lambda *a, **k: set())
    assert births.windows() == [] and _record("1")["window"] == "1"
    births.change("1", at=time.time() - births.YOUNG - 1)
    assert births.windows() == [] and not (births.folder() / "1.json").exists(), "a window that is gone loses it"


@pytest.mark.parametrize("said,why", [("2,99,true", "it holds 2 tabs"), ("1,1,true", "it has the focus"),
                                      ("missing value", "the browser did not say what it holds")])
def test_a_window_the_person_took_over_stays(monkeypatch, capsys, said, why):
    b = Browser(monkeypatch, {"1", "2"})
    b.used["1"] = said
    births.born("1", brave.APP, lasts="over")
    births.born("2", brave.APP, lasts="over")
    got = births.close_left()
    assert [(r["window"], r["closed"], r.get("stays")) for r in got] == [("1", None, why), ("2", True, None)]
    assert b.open == {"1"} and births.main(["--close-left"]) == 0, "it is no failure"
    with monkeypatch.context() as m:
        m.setattr(births, "close_left", lambda *a: [{"window": "1", "closed": None}])
        assert births.main(["--close-left"]) == 1, "a close that nobody could confirm is one"
    b.used["1"] = "1,1,false"
    births.close_left()
    assert b.open == set(), "the browser's front window has no focus while the person is in another app"


def test_a_window_that_a_run_goes_on_in_is_not_closed(monkeypatch, tmp_path):
    b = Browser(monkeypatch, {"7"})
    births.born("7", brave.APP, lasts="over")
    brave.keep("me", "7", None, state=tmp_path)
    seen = []


    def at_work(*a, **k):
        seen.append(births.close_left())
        return "true"
    _run(monkeypatch, state=tmp_path)                 # sets the stand-ins, and closes its own window
    b.open = {"7"}
    for how in ({"key": "me", "keep_open": True}, {"window": "7"}):
        births.born("7", brave.APP, lasts="over")
        brave.keep("me", "7", None, state=tmp_path)
        monkeypatch.setattr(brave, "js_in", at_work)
        brave.run("-", "1", state=tmp_path, **how)
        assert seen and all(s == [] for s in seen), how
        seen.clear()
    assert b.open == set(), "the last step of the kept window closes it"


def test_a_run_that_starts_between_the_look_and_the_close_is_seen(monkeypatch):
    b = Browser(monkeypatch, {"1"})
    births.born("1", brave.APP, lasts="over")
    got = births.close_left(used=lambda w: births.change(w, lasts="kept") and None)
    assert got[0]["stays"] == "another run works in it now" and b.open == {"1"}


def test_a_word_that_births_does_not_know_is_refused_before_a_window_is_made():
    made = []
    with pytest.raises(ValueError, match="lasts is one of"):
        brave.new_window(ids=lambda: set(), yids=lambda: None, make=lambda: made.append(1), lasts="script")
    assert made == []


def test_the_view_is_kept_for_a_window_of_another_desktop_only(monkeypatch):
    kept, asked, leave = [], [], lambda: False

    @contextlib.contextmanager
    def view_kept(app, **k):
        kept.append(app)
        asked.append(k["leave"])
        yield
    monkeypatch.setattr(desktops, "view_kept", view_kept)
    monkeypatch.setattr(desktops, "expect", lambda *a, **k: None)
    ids = {"1"}
    brave.new_window(ids=lambda: set(ids), yids=lambda: None, make=lambda: ids.add("2") or "2", step=0.01)
    assert kept == []
    brave.new_window(ids=lambda: set(ids), yids=lambda: None, make=lambda: ids.add("3") or "3", step=0.01, desktop="D-1", leave=leave)
    assert asked == [leave, leave] and kept == [brave.APP, brave.APP], "once around the making and once around the whole call"
