"""A browser window that is written down when it opens, so that one whose script was killed is found and closed."""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from claude_human import births, brave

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
    from claude_human import desktops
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
        self.open, self.stuck, self.asked = set(open_), set(stuck), []
        monkeypatch.setattr(brave, "osa", self.osa)
        monkeypatch.setattr(brave, "_read_window_ids", lambda *a, **k: set(self.open))
        monkeypatch.setattr(brave, "blocked_by", lambda *a, **k: None)

    def osa(self, script, *a, **k):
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
    monkeypatch.undo()
    monkeypatch.setattr(births.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, f"{os.getpid()}\n"))
    assert 0 < time.time() - births.browser_started("Any Browser") < 3600
    monkeypatch.setattr(births.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, ""))
    assert births.browser_started("Any Browser") is None


def test_yabai_is_told_where_the_window_goes_before_it_is_made(monkeypatch):
    from claude_human import desktops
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
    monkeypatch.setattr(brave, "_make_window", lambda *a: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        opens(desktop="D-1")
    assert said[-1].startswith("rule --remove "), "the rule never waits for a window of the person's"
