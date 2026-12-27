"""Working in the person's own browser: tab listing, window reuse, and yabai ids at birth."""
import json
import shutil
import subprocess

import pytest

from claude_human import brave


def test_tabs_are_parsed_from_the_bulk_listing():
    raw = "11\t21\thttps://example.org/a\tA\n11\t22\thttps://example.org/b\tB\n\n"
    assert brave.parse_tabs(raw) == [
        {"window": "11", "tab": "21", "url": "https://example.org/a", "title": "A"},
        {"window": "11", "tab": "22", "url": "https://example.org/b", "title": "B"}]
    assert brave.parse_tabs(None) is None


def test_the_listing_asks_by_property_not_tab_by_tab():
    script = brave._list_script("Brave Browser")
    assert "set urls to URL of tabs of w" in script and "repeat with t in" not in script
    assert "{window id 7}" in brave._list_script("Brave Browser", "7")


def test_a_listing_that_could_not_read_an_open_window_is_no_answer():
    row = "11\t21\thttps://example.org/a\tA\n"
    assert brave.parse_tabs(row + brave.CUT + "\n") is None
    # a page title that holds the words is still a row, the marker is a line of its own
    assert brave.parse_tabs("11\t21\thttps://example.org/a\t" + brave.CUT + "\n")[0]["title"] == brave.CUT
    script = brave._list_script("Brave Browser")
    assert "on error" in script and "exists window id" in script and brave.CUT in script
    # a listing of one window knows its id before reading it, so a window that is gone is an empty list
    assert 'set wid to ""' in script and 'set wid to "77"' in brave._list_script("Brave Browser", "77")


def test_a_process_check_that_failed_is_not_a_browser_that_is_closed(monkeypatch):
    for code, want in ((0, True), (1, False), (2, None), (3, None)):
        monkeypatch.setattr(brave.subprocess, "run", lambda *a, code=code, **k: subprocess.CompletedProcess(a, code))
        assert brave.running() is want, code


def test_a_new_window_and_its_yabai_id_are_the_ones_listed_after():
    ids, yids = {"100"}, {7000}

    def make():
        ids.add("200")
        yids.add(7041)

    assert brave.new_window(ids=lambda: set(ids), yids=lambda: set(yids), make=make, step=0.01) == ("200", 7041)


def test_two_new_yabai_windows_at_once_give_no_yabai_id():
    ids, yids = {"100"}, {7000}

    def make():
        ids.add("300")
        yids.update({7100, 7101})

    assert brave.new_window(ids=lambda: set(ids), yids=lambda: set(yids), make=make, step=0.01) == ("300", None)


def test_no_yabai_gives_no_yabai_id():
    ids = {"100"}
    assert brave.new_window(ids=lambda: set(ids), yids=lambda: None, make=lambda: ids.add("400"),
                            step=0.01) == ("400", None)


def test_a_kept_window_is_found_while_the_browser_has_it(tmp_path):
    brave.keep("claude-a", "200", 7041, state=tmp_path)
    assert json.loads((tmp_path / "claude-a.json").read_text()) == {"window": "200", "yabai": 7041}
    assert brave.kept("claude-a", state=tmp_path, open_ids={"200"}) == {"window": "200", "yabai": 7041}
    assert brave.kept("claude-a", state=tmp_path, open_ids={"100"}) is None
    assert brave.kept("claude-b", state=tmp_path, open_ids={"200"}) is None


def test_a_kept_window_that_is_gone_is_forgotten(tmp_path, monkeypatch):
    brave.keep("claude-a", "200", 7041, state=tmp_path)
    assert brave.kept("claude-a", state=tmp_path, open_ids={"100"}) is None
    assert not (tmp_path / "claude-a.json").exists(), "the record of a closed window is removed"
    brave.keep("claude-a", "200", 7041, state=tmp_path)
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (1, ""))
    assert brave.kept("claude-a", state=tmp_path) is None
    assert (tmp_path / "claude-a.json").exists(), "a window list that could not be read removes nothing"
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, "100, 300"))
    assert brave.kept("claude-a", state=tmp_path) is None
    assert not (tmp_path / "claude-a.json").exists()


def test_outside_tmux_there_is_no_default_key():
    assert brave.default_key(env={}) is None


def test_new_window_runs_every_command_with_the_callers_environment(monkeypatch):
    seen = []

    def fake_run(cmd, **k):
        seen.append(k.get("env"))

        class R:
            returncode, stdout, stderr = 0, "", ""
        return R()
    monkeypatch.setattr(brave.subprocess, "run", fake_run)
    brave.new_window(env={"PATH": "/usr/bin"}, wait=0.2, step=0.1)
    assert seen and all(e == {"PATH": "/usr/bin"} for e in seen)


def _store(folder, *origins):
    import sqlite3
    folder.mkdir(parents=True)
    with sqlite3.connect(folder / "Login Data") as db:
        db.execute("CREATE TABLE logins (origin_url TEXT, password_value BLOB)")
        db.executemany("INSERT INTO logins VALUES (?, ?)", [(o, b"\x00enc") for o in origins])


def test_has_login_reads_every_profile(tmp_path):
    from claude_human import brave
    _store(tmp_path / "Default", "https://mail.example.org/")
    _store(tmp_path / "Profile 1", "https://shop.example.com/login")
    assert brave.has_login("shop.example.com", profiles=tmp_path) is True
    assert brave.has_login("example.org", profiles=tmp_path) is True
    assert brave.has_login("nowhere.example.net", profiles=tmp_path) is False


def test_has_login_is_unknown_when_no_store_reads(tmp_path):
    from claude_human import brave
    assert brave.has_login("example.org", profiles=tmp_path) is None
    (tmp_path / "Default").mkdir()
    (tmp_path / "Default" / "Login Data").write_text("not a database")
    assert brave.has_login("example.org", profiles=tmp_path) is None


def test_has_login_command(tmp_path, monkeypatch):
    from claude_human import brave
    _store(tmp_path / "Default", "https://mail.example.org/")
    monkeypatch.setattr(brave, "PROFILES", tmp_path)
    monkeypatch.setattr(brave.has_login, "__kwdefaults__", {"profiles": tmp_path})
    assert brave.main(["has-login", "example.org"]) == 0
    assert brave.main(["has-login", "example.net"]) == 1
    assert brave.main(["has-login"]) == 2


def test_continue_where_left_off_marks_each_profile(tmp_path):
    import json as _j
    for prof in ("Default", "Profile 1", "System Profile"):
        (tmp_path / prof).mkdir()
        (tmp_path / prof / "Preferences").write_text(_j.dumps({"profile": {"exit_type": "Crashed", "name": prof}, "other": 1}))
    changed = brave.continue_where_left_off(tmp_path)
    d = _j.loads((tmp_path / "Default" / "Preferences").read_text())
    assert changed == ["Default", "Profile 1"]
    assert d["session"]["restore_on_startup"] == 1 and d["profile"]["exit_type"] == "Normal"
    assert d["profile"]["exited_cleanly"] is True and d["other"] == 1 and d["profile"]["name"] == "Default"
    assert _j.loads((tmp_path / "System Profile" / "Preferences").read_text())["profile"]["exit_type"] == "Crashed"


class FakeProcs:
    def __init__(self, pids=(200,), quits=True, answers_after=1, opens=True):
        self._pids, self.quits, self.answers_after, self.opens = list(pids), quits, answers_after, opens
        self.signals, self.prepared, self.opened, self.asked, self.dead = [], 0, 0, 0, False

    def pids(self):
        return self._pids

    def signal(self, pid, sig):
        import signal as _s
        self.signals.append(sig)
        if sig == _s.SIGKILL or self.quits:
            self.dead = True

    def alive(self, pid):
        return not self.dead

    def open(self):
        self.opened += 1
        return self.opens

    def answers(self):
        self.asked += 1
        return self.asked >= self.answers_after

    def prepare(self):
        self.prepared += 1
        return ["Default"]

    def sleep(self, s):
        pass


def test_restart_quits_then_reopens_the_last_session():
    import signal as _s
    p = FakeProcs(answers_after=2)
    outcome, detail = brave.restart(procs=p)
    assert outcome == "success" and detail["how"] == "quit" and p.signals == [_s.SIGTERM]
    assert p.prepared == 1 and p.opened == 1


def test_restart_stops_a_browser_that_will_not_quit():
    import signal as _s
    p = FakeProcs(quits=False)
    outcome, detail = brave.restart(procs=p, quit_wait=5)
    assert outcome == "success" and detail["how"] == "stopped" and p.signals == [_s.SIGTERM, _s.SIGKILL]


def test_start_opens_a_browser_that_is_not_running_with_its_last_session():
    p = FakeProcs(pids=(), answers_after=2)
    outcome, detail = brave.start(procs=p)
    assert outcome == "success" and p.prepared == 1 and p.opened == 1 and p.asked == 2 and p.signals == []
    p = FakeProcs(pids=(), answers_after=10**6)
    assert brave.start(procs=p, answer_wait=9)[0] == "failure"
    p = FakeProcs(pids=(), opens=False)
    assert brave.start(procs=p)[0] == "failure"


def test_start_leaves_a_running_browser_alone():
    p = FakeProcs()
    outcome, detail = brave.start(procs=p)
    assert outcome == "skipped" and p.prepared == 0 and p.opened == 0 and p.signals == []


def test_restart_refuses_without_exactly_one_process():
    p = FakeProcs(pids=())
    assert brave.restart(procs=p)[0] == "failure" and p.signals == []
    p = FakeProcs(answers_after=10**6)
    assert brave.restart(procs=p, answer_wait=9)[0] == "failure"


def test_a_wait_for_on_the_result_is_refused_before_any_window_opens(monkeypatch, capsys):
    # wait_for is checked before the script runs and only the script sets the result, so waiting
    # for the result can never hold; it used to wait out the whole timeout
    opened = []
    monkeypatch.setattr(brave, "new_window", lambda *a, **k: opened.append(1) or ("1", None))
    try:
        brave.run("https://example.org/", "window.__claude_r = 'x'", wait_for="window.__claude_r")
    except ValueError as e:
        assert "before the script runs" in str(e)
    else:
        raise AssertionError("a wait on the result was not refused")
    assert opened == []
    assert brave.main(["https://example.org/", __file__, "--wait-for", "window.__claude_r !== undefined"]) == 2
    assert "can never hold" in capsys.readouterr().err and opened == []


def test_close_tab_reads_back_until_the_tab_is_gone(monkeypatch):
    listings = [[{"window": "1", "tab": "7", "url": "u", "title": "t"}], []]
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, ""))
    monkeypatch.setattr(brave, "tabs", lambda *a, **k: listings.pop(0) if len(listings) > 1 else listings[0])
    slept = []
    assert brave.close_tab("1", "7", sleep=slept.append) == "success" and slept == [brave.CLOSE_GAP]


def test_close_tab_fails_only_when_every_read_still_lists_it(monkeypatch):
    still = [{"window": "1", "tab": "7", "url": "u", "title": "t"}]
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, ""))
    monkeypatch.setattr(brave, "tabs", lambda *a, **k: still)
    slept = []
    assert brave.close_tab("1", "7", sleep=slept.append) == "failure" and len(slept) == brave.CLOSE_READS - 1
    monkeypatch.setattr(brave, "tabs", lambda *a, **k: None)
    assert brave.close_tab("1", "7", sleep=lambda s: None) == "unknown"
    assert brave.close_tab("1", "x7", sleep=lambda s: None) == "failure"


# Sending long scripts and files into a page, against a fake page that keeps what it is sent the way
# the browser does and runs the checks the page would run.
import base64
import re
import zlib


class FakePage:
    """Stands in for osascript and the page. `lose` drops that append (0-based) and `swap` holds that
    append back until the next one has landed, while the lengths it reports stay true."""

    def __init__(self, lose=None, swap=None, state="single", done=(), fail_append=None):
        self.store, self.calls, self.ran, self.files = {}, [], [], []
        self.lose, self.swap, self.state, self.done = lose, swap, state, list(done)
        self.fail_append, self.appends, self.held = fail_append, 0, None

    @staticmethod
    def js(script):
        body = script.split(' javascript "', 1)[1][:-1]
        return re.sub(r'\\(.)', r'\1', body)

    def __call__(self, script, timeout=30, *, env=None):
        self.calls.append(script)
        js = self.js(script)
        m = re.fullmatch(r'\(window\.__claude_in=window\.__claude_in\|\|\{\}\)\["(\w+)"\]="";"0"', js)
        if m:
            self.store[m[1]] = ""
            return 0, "0"
        m = re.fullmatch(r'window\.__claude_in\["(\w+)"\]\+=(.*);String\(window\.__claude_in\["\w+"\]\.length\)',
                         js, re.S)
        if m:
            n, self.appends = self.appends, self.appends + 1
            if n == self.fail_append:
                return 1, f"execution error: bad script near {m[2][:120]} (-2741)"
            part = json.loads(m[2])
            if n != self.lose:
                if n == self.swap:
                    self.held = part
                else:
                    self.store[m[1]] += part
                    if self.held is not None:
                        self.store[m[1]] += self.held
                        self.held = None
            units = len(self.store[m[1]].encode("utf-16-le", "surrogatepass")) // 2
            held = len(self.held.encode("utf-16-le", "surrogatepass")) // 2 if self.held else 0
            return 0, str(units + held)
        m = re.search(r'\)\(window\.__claude_in\["(\w+)"\]\)\)$', js)
        if m and js.startswith("String((function(s){"):
            return 0, str(zlib.crc32(self.store[m[1]].encode("utf-16-le", "surrogatepass")))
        m = re.fullmatch(r'window\.__claude_in&&delete window\.__claude_in\["(\w+)"\];"ok"', js)
        if m:
            self.store.pop(m[1], None)
            return 0, "ok"
        m = re.search(r'return \(0,eval\)\(s\);\}\)\("(\w+)"\)$', js)
        if m:
            self.ran.append(self.store.pop(m[1]))
            return 0, "ran"
        if "return e.multiple?" in js:
            return 0, self.state
        if "new DataTransfer()" in js:
            spec = json.loads(re.search(r'\}\)\(".*?",(\[.*\])\)$', js, re.S)[1])
            self.files = [(s["name"], s["type"], base64.b64decode(self.store[s["key"]])) for s in spec]
            return 0, str(len(spec))
        if js.startswith("(function(){var v=("):
            return 0, self.done.pop(0) if len(self.done) > 1 else self.done[0]
        self.ran.append(js)
        return 0, "direct"


def _text(n):
    # quotes, backslashes, newlines, accents and a character outside the BMP, so an escape or a
    # surrogate pair cut in half shows; numbered, so no two parts are alike and an order change shows
    out, size, i = [], 0, 0
    while size < n:
        out.append(f'{i}a"b\\c\nδ€😀 ')
        size, i = size + len(out[-1]), i + 1
    return "".join(out)[:n]


def test_a_short_script_still_goes_in_one_call(monkeypatch):
    page = FakePage()
    monkeypatch.setattr(brave, "osa", page)
    assert brave.js_in("7", 'document.title + "x"') == "direct"
    assert page.ran == ['document.title + "x"'] and len(page.calls) == 1
    assert page.calls[0] == ('tell application "Brave Browser" to execute active tab of (first window '
                             'whose id is 7) javascript "document.title + \\"x\\""')


def test_a_long_script_reaches_the_page_whole_and_in_order(monkeypatch):
    page = FakePage()
    monkeypatch.setattr(brave, "osa", page)
    code = _text(1_500_000)
    assert brave.js_in("7", code, chunk=200_000) == "ran"
    assert page.ran == [code] and page.store == {}
    assert len(page.calls) > 9 and max(len(c) for c in page.calls) < 200_000 + 300


def test_a_long_applescript_goes_to_osascript_on_standard_input(monkeypatch):
    # an argument list is held to about 1 MB, standard input is not
    seen = []

    def fake_run(cmd, **k):
        seen.append((cmd, k.get("input")))

        class R:
            returncode, stdout, stderr = 0, "ok\n", ""
        return R()
    monkeypatch.setattr(brave.subprocess, "run", fake_run)
    long = 'return "' + "A" * 2_000_000 + '"'
    assert brave.osa("return 1") == (0, "ok") and brave.osa(long) == (0, "ok")
    assert seen == [(["/usr/bin/osascript", "-e", "return 1"], None), (["/usr/bin/osascript", "-"], long)]


def test_parts_cut_small_keep_every_character(monkeypatch):
    page = FakePage()
    monkeypatch.setattr(brave, "osa", page)
    code = _text(5_000)
    assert brave.js_in("7", code, chunk=64) == "ran" and page.ran == [code]
    parts = brave._parts(code, 64)
    assert "".join(parts) == code and all(len(brave._escape(json.dumps(p))) <= 64 for p in parts)


def test_a_lost_part_raises_and_nothing_runs(monkeypatch):
    page = FakePage(lose=2)
    monkeypatch.setattr(brave, "osa", page)
    try:
        brave.js_in("7", _text(5_000), chunk=500)
    except RuntimeError as e:
        assert "part 3 of" in str(e) and "did not arrive whole" in str(e)
    else:
        raise AssertionError("a lost part was not noticed")
    assert page.ran == [] and page.store == {}


def test_parts_out_of_order_raise_and_nothing_runs(monkeypatch):
    page = FakePage(swap=1)
    monkeypatch.setattr(brave, "osa", page)
    try:
        brave.js_in("7", _text(5_000), chunk=500)
    except RuntimeError as e:
        assert "differ from what was sent" in str(e)
    else:
        raise AssertionError("parts out of order were not noticed")
    assert page.ran == [] and page.store == {}


def test_upload_sets_the_files_and_waits_until_done_holds_still(monkeypatch, tmp_path):
    a, b = tmp_path / "a.pdf", tmp_path / "b.bin"
    a.write_bytes(b"%PDF-1.4 " + bytes(range(256)) * 3000)
    b.write_bytes(b"\x00\x01\x02")
    page = FakePage(state="multiple", done=["", "a", "a.pdf", "a.pdf", "a.pdf"])
    monkeypatch.setattr(brave, "osa", page)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    got = brave.upload("7", "#receipt", [a, b], done="document.querySelector('#name').value", settle=0,
                       chunk=10_000)
    assert got == {"files": ["a.pdf", "b.bin"], "bytes": [a.stat().st_size, 3], "done": "a.pdf"}
    assert page.files == [("a.pdf", "application/pdf", a.read_bytes()),
                          ("b.bin", "application/octet-stream", b"\x00\x01\x02")]
    assert page.store == {}


def test_upload_refuses_before_sending_anything(monkeypatch, tmp_path):
    f = tmp_path / "r.pdf"
    f.write_bytes(b"x" * 100)
    for page, kwargs, why in [
            (FakePage(), {"paths": f, "max_bytes": 99}, "over the 99-byte limit"),
            (FakePage(), {"paths": [f, f]}, "takes one file"),
            (FakePage(state="missing"), {"paths": f}, "no element matches"),
            (FakePage(state="not-file"), {"paths": f}, "is not an <input type=file>"),
            (FakePage(), {"paths": tmp_path / "gone.pdf"}, "is not a file")]:
        monkeypatch.setattr(brave, "osa", page)
        try:
            brave.upload("7", "#receipt", **kwargs)
        except ValueError as e:
            assert why in str(e), (why, str(e))
        else:
            raise AssertionError(f"not refused: {why}")
        assert page.appends == 0 and page.files == []


def test_an_upload_error_carries_no_file_contents(monkeypatch, tmp_path):
    f = tmp_path / "r.pdf"
    f.write_bytes(b"secret-receipt-number-0123456789" * 50)
    page = FakePage(fail_append=0)
    monkeypatch.setattr(brave, "osa", page)
    try:
        brave.upload("7", "#receipt", f)
    except RuntimeError as e:
        encoded = base64.b64encode(f.read_bytes()).decode()
        assert "did not reach the page" in str(e) and encoded[:24] not in str(e)
    else:
        raise AssertionError("a failed part was not reported")
    assert page.store == {}


def test_settled_needs_the_value_to_hold_for_the_whole_settle_time():
    now = [0.0]
    seq = iter(["", "a", "ab", "ab", "ab", "ab", "ab"])
    got = brave._settled(lambda: next(seq), settle=1.0, timeout=60, step=0.5, clock=lambda: now[0],
                         sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert got == "ab" and now[0] == 2.0   # "ab" first read at 1.0
    try:
        brave._settled(lambda: "", settle=1, timeout=3, clock=lambda: now[0],
                       sleep=lambda s: now.__setitem__(0, now[0] + s))
    except TimeoutError as e:
        assert "did not settle" in str(e)
    else:
        raise AssertionError("an empty value settled")


def test_upload_command(monkeypatch, tmp_path, capsys):
    f = tmp_path / "r.pdf"
    f.write_bytes(b"pdf")
    page = FakePage()
    monkeypatch.setattr(brave, "osa", page)
    assert brave.main(["upload", "7", "#receipt", str(f)]) == 0
    assert json.loads(capsys.readouterr().out) == {"files": ["r.pdf"], "bytes": [3], "done": None}
    assert brave.main(["upload", "7", "#receipt", str(f), "--max-bytes", "2"]) == 2
    assert brave.main(["upload", "7"]) == 2


def test_a_consent_prompt_on_screen_fails_the_run_at_once(monkeypatch, capsys, tmp_path):
    # behind a consent prompt each AppleScript call waits out its own timeout, and a run with
    # --timeout 90 went on for more than six minutes; now it says why before it opens anything
    opened = []
    monkeypatch.setattr(brave, "new_window", lambda *a, **k: opened.append(1) or ("1", None))
    try:
        brave.run("https://example.org/", "1", blocker=lambda: "UserNotificationCenter")
    except brave.Blocked as e:
        assert str(e).startswith("blocked_by UserNotificationCenter")
    else:
        raise AssertionError("a run behind a consent prompt was not refused")
    assert opened == []
    monkeypatch.setattr(brave, "blocked_by", lambda: "UserNotificationCenter")
    js = tmp_path / "x.js"
    js.write_text("1")
    assert brave.main(["https://example.org/", str(js)]) == 1
    assert "blocked_by UserNotificationCenter" in capsys.readouterr().err and opened == []


def test_a_prompt_that_appears_during_the_wait_ends_it(monkeypatch):
    up = []
    monkeypatch.setattr(brave, "new_window", lambda *a, **k: ("1", None))
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, ""))

    def js_in(*a, **k):
        up.append(1)           # the prompt is up from now on, and the browser does not answer
        raise RuntimeError("AppleEvent timed out")
    monkeypatch.setattr(brave, "js_in", js_in)
    try:
        brave.run("https://example.org/", "1", timeout=600, blocker=lambda: "UserNotificationCenter" if up else None)
    except brave.Blocked:
        pass
    else:
        raise AssertionError("the wait went on behind the prompt")
    assert len(up) == 1


def test_no_prompt_is_no_block(monkeypatch):
    import claude_human.consent as consent
    asked = []
    silent = lambda app: asked.append(app) or False  # noqa: E731
    monkeypatch.setattr(consent, "prompts", lambda: [{"owner": "CoreServicesUIAgent"}])
    assert brave.blocked_by(answering=silent) is None
    monkeypatch.setattr(consent, "prompts", lambda: None)
    assert brave.blocked_by(answering=silent) is None
    assert asked == []         # with no prompt of a blocking owner the browser is not asked at all
    monkeypatch.setattr(consent, "prompts", lambda: [{"owner": "UserNotificationCenter"}])
    assert brave.blocked_by(answering=silent) == "UserNotificationCenter"
    assert asked == [brave.APP]


def test_a_prompt_that_leaves_the_browser_answering_is_no_block(monkeypatch):
    # a prompt of the same owner can ask for something else (another app's files, say) and hold no
    # Apple Event, and refusing every run while it waits for a person stopped work that would have run
    import claude_human.consent as consent
    monkeypatch.setattr(consent, "prompts", lambda: [{"owner": "UserNotificationCenter"}])
    assert brave.blocked_by(answering=lambda app: True) is None


def test_answers_asks_one_cheap_question_with_a_short_wait(monkeypatch):
    seen = []

    def osa(script, timeout=30, **k):
        seen.append((script, timeout))
        return reply
    monkeypatch.setattr(brave, "osa", osa)
    reply = (0, "3")
    assert brave.answers("Brave Browser") is True
    reply = (-1, "")             # osa's answer when the call timed out
    assert brave.answers("Brave Browser") is False
    reply = (1, "execution error")
    assert brave.answers("Brave Browser") is False
    script, timeout = seen[0]
    assert timeout == brave.ANSWER_WAIT_S
    # an app that is not running is not started by the question
    assert script.startswith('if application "Brave Browser" is running then ')
    assert script.endswith("count windows")


#: how far past its own limit a timed run may end before a test calls it a run that does not stop. A
#: busy machine oversleeps every sleep and schedules a process late, and a margin of one second failed
#: under a load of 18 to 26 on ten cores. A run that waits without end, as each AppleScript call once
#: waited its own 30 s, is still far past this.
SLACK_S = 5.0


def test_a_new_window_waits_by_the_clock_not_by_a_count_of_slow_listings():
    import time
    calls = []

    def slow_ids():
        calls.append(1)
        time.sleep(0.05)      # a listing that answers slowly, as AppleScript does behind a prompt
        return {"100"}
    t = time.monotonic()
    assert brave.new_window(ids=slow_ids, yids=lambda: None, make=lambda: None, wait=0.2, step=0.01) == (None, None)
    assert time.monotonic() - t < 0.2 + SLACK_S and len(calls) < 20


def _hang(monkeypatch):
    """Every command waits out its whole timeout, as osascript does while a prompt holds Brave."""
    import subprocess
    import time
    calls = []

    def run(cmd, **k):
        calls.append(k.get("timeout"))
        time.sleep(k.get("timeout") or 0)
        raise subprocess.TimeoutExpired(cmd, k.get("timeout"))
    monkeypatch.setattr(brave.subprocess, "run", run)
    monkeypatch.setattr(brave, "CLOSE_GRACE", 0.2, raising=False)
    return calls


def test_the_timeout_holds_for_the_whole_run_when_brave_answers_nothing(monkeypatch, capsys, tmp_path):
    # a prompt that is not recognised, or a browser that hangs: each AppleScript call used to wait
    # its own 30 s, and a run given --timeout 90 went on for more than six minutes
    import time
    calls = _hang(monkeypatch)
    t = time.monotonic()
    try:
        brave.run("https://example.org/", "1", timeout=1.5, blocker=lambda: None)
    except TimeoutError as e:
        assert "timed out after 1.5 s" in str(e)
    else:
        raise AssertionError("a run against a hung browser did not time out")
    assert time.monotonic() - t < 1.5 + SLACK_S, time.monotonic() - t
    assert calls and max(calls) <= 1.5
    monkeypatch.setattr(brave, "blocked_by", lambda: None)
    js = tmp_path / "x.js"
    js.write_text("1")
    t = time.monotonic()
    assert brave.main(["https://example.org/", str(js), "--timeout", "1"]) == 1
    assert time.monotonic() - t < 1 + SLACK_S and "timed out after 1 s" in capsys.readouterr().err
    assert brave._deadline is None


def test_a_prompt_seen_when_the_time_runs_out_is_named(monkeypatch):
    _hang(monkeypatch)
    seen = []

    def blocker():
        seen.append(1)
        return "UserNotificationCenter" if len(seen) > 1 else None   # it appears after the start
    try:
        brave.run("https://example.org/", "1", timeout=1, blocker=blocker)
    except brave.Blocked as e:
        assert "a macOS prompt is blocking Brave" in str(e)
    else:
        raise AssertionError("the prompt was not named")


class FakeTab:
    """A tab whose document changes a few polls after it is sent somewhere, as a real one does.

    `pages` maps an address to what a script reads there, and `lag` is how many reads of the
    address still answer the old page before the new one arrives.
    """

    def __init__(self, href, pages, lag=2, lands_on=None):
        self.href, self.pages, self.lag = href, pages, lag
        self.lands_on, self.sent, self.left = lands_on, None, 0
        self.ran, self.mark = [], None

    def osa(self, script, *a, **k):
        if "get id of every window" in script:
            return (0, "7")                              # the browser knows the window
        if "set URL of active tab" in script:
            self.sent = script.split('to "')[1].rstrip('"')
            self.left = self.lag
        return (0, "")

    def js_in(self, window, code, app=None, **k):
        if code == "location.href":
            if self.sent is not None:
                if self.left > 0:
                    self.left -= 1                       # still the old document
                else:
                    self.href, self.sent = self.lands_on or self.sent, None
                    self.mark = None                     # a new document carries no mark
            return self.href
        if code.startswith("window." + brave.DOC_MARK + " = "):
            self.mark = code.split('"')[1]
            return self.mark
        if code.startswith("window." + brave.DOC_MARK + " === "):
            return "true" if self.mark and self.mark == code.split('"')[1] else "false"
        if code.startswith("!!("):
            return "true"
        if "__PENDING__" in code:
            return self.pages[self.href]
        self.ran.append(self.href)                        # the script, on whichever page is there
        return self.pages[self.href]


def _one_window(monkeypatch, tab):
    monkeypatch.setattr(brave, "osa", tab.osa)
    monkeypatch.setattr(brave, "js_in", tab.js_in)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    # these tests are about navigation, not about prompts, and a machine running them may have a
    # notification window of its own that the real reader counts as one
    monkeypatch.setattr(brave, "blocked_by", lambda: None)


def test_a_reused_window_runs_the_script_on_the_page_that_was_asked_for(monkeypatch):
    # the window held another page, and the condition was answered by that page before the new one
    # arrived, so the script read the wrong document and the answer looked plausible
    tab = FakeTab("https://old.example.org/", {"https://old.example.org/": "old",
                                               "https://new.example.org/": "new"})
    _one_window(monkeypatch, tab)
    out = brave.run("https://new.example.org/", "1", window="7")
    assert out["result"] == "new"
    assert tab.ran == ["https://new.example.org/"]


def test_a_redirect_counts_as_the_document_having_changed(monkeypatch):
    # the address that answers is not the one that was asked for, and waiting for the asked-for one
    # would wait out the whole timeout
    tab = FakeTab("https://old.example.org/", {"https://old.example.org/": "old",
                                               "https://signin.example.org/": "the sign-in page"},
                  lands_on="https://signin.example.org/")
    _one_window(monkeypatch, tab)
    out = brave.run("https://app.example.org/private", "1", window="7")
    assert out["result"] == "the sign-in page"
    assert tab.ran == ["https://signin.example.org/"]


def test_a_redirect_back_to_the_address_the_window_held_counts_as_a_new_document(monkeypatch):
    # a site that adds a slash: asked for /messages?mode=user, the new page landed on
    # /messages/?mode=user, which the window already showed, and waiting for the address to change
    # ran out and said the browser had not answered
    held = "https://site.example.org/messages/?mode=user"
    tab = FakeTab(held, {held: "the new page"}, lands_on=held)
    _one_window(monkeypatch, tab)
    out = brave.run("https://site.example.org/messages?mode=user", "1", window="7", timeout=5)
    assert out["result"] == "the new page" and tab.ran == [held]


def test_the_old_document_still_there_is_still_waited_for(monkeypatch):
    held = "https://site.example.org/messages/?mode=user"
    tab = FakeTab(held, {held: "old"}, lag=10**6)
    _one_window(monkeypatch, tab)
    try:
        brave.run("https://site.example.org/messages?mode=user", "1", window="7", timeout=0.01)
    except TimeoutError as e:
        assert "to leave https://site.example.org/messages/." in str(e) and "mode=user" not in str(e)
    else:
        raise AssertionError("the run read the old document as the new one")
    assert tab.ran == []

def test_the_address_a_window_already_holds_is_loaded_again_and_waited_for(monkeypatch):
    # the browser loads it again, and the old document stood there long enough to answer the caller's
    # condition, so the script ran on the page from before the load
    held = "https://example.org/list"
    tab = FakeTab(held, {held: "here"}, lag=3)
    _one_window(monkeypatch, tab)
    assert brave.run(held, "1", window="7", timeout=5)["result"] == "here"
    assert tab.ran == [held] and tab.sent is None and tab.mark is None      # it ran in the new document


def test_an_address_that_does_not_load_again_is_never_read_from_the_old_page(monkeypatch):
    held = "https://example.org/list?key=1"
    tab = FakeTab(held, {held: "old"}, lag=10**6)
    _one_window(monkeypatch, tab)
    try:
        brave.run(held, "1", window="7", timeout=0.01)
    except TimeoutError as e:
        assert "to load https://example.org/list again" in str(e) and "key=1" not in str(e)
    else:
        raise AssertionError("the run read the document from before the load")
    assert tab.ran == []


def test_a_page_that_takes_no_mark_is_not_waited_for_at_its_own_address(monkeypatch):
    held = "https://example.org/"
    tab = FakeTab(held, {held: "here"}, lag=10**6)
    _one_window(monkeypatch, tab)
    monkeypatch.setattr(brave, "_mark_document", lambda window, app: None)
    assert brave.run(held, "1", window="7")["result"] == "here"


def test_a_document_that_never_changes_times_out_and_says_what_it_waited_for(monkeypatch):
    tab = FakeTab("https://old.example.org/", {"https://old.example.org/": "old"}, lag=10**6)
    _one_window(monkeypatch, tab)
    try:
        brave.run("https://new.example.org/", "1", window="7", timeout=0.01)
    except TimeoutError as e:
        assert "to leave https://old.example.org/" in str(e)
    else:
        raise AssertionError("the run did not time out on a page that never changed")


def test_a_page_whose_address_cannot_be_read_is_not_waited_for(monkeypatch):
    # a page the browser lets no script in answers nothing, and that must not become a wait
    tab = FakeTab("https://old.example.org/", {"https://old.example.org/": "old"}, lag=10**6)

    def js_in(window, code, app=None, **k):
        if code == "location.href":
            raise RuntimeError("cannot run a script here")
        return tab.js_in(window, code, app, **k)
    monkeypatch.setattr(brave, "osa", tab.osa)
    monkeypatch.setattr(brave, "js_in", js_in)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    monkeypatch.setattr(brave, "blocked_by", lambda: None)
    assert brave.run("https://new.example.org/", "1", window="7")["result"] == "old"


# Running a script in an open tab chosen by its address, and a window id the browser does not know.
import time
import types


class FakeBrowser:
    """Stands in for osascript and a browser with tabs in two windows. A script run in a tab is
    recorded with that tab's id, and its answer is that tab's `pages` value."""

    def __init__(self, tabs, listing=True, pay="", guard="guarded", refuse=None):
        self.tabs = tabs                                  # [(window, tab, url, answer)]
        self.listing, self.calls, self.ran = listing, [], []
        # what the payment check answers, what the guard answers, and the refusal the guard leaves
        # when the caller's script writes to a password input (None: it writes to none)
        self.pay, self.guard, self.refuse = pay, guard, refuse
        self.refused, self.steps = "", []

    def __call__(self, script, timeout=30, *, env=None):
        self.calls.append(script)
        if "repeat with w in" in script:
            if not self.listing:
                return 1, "the browser did not answer"
            return 0, "".join(f"{w}\t{t}\t{u}\tA title\n" for w, t, u, _ in self.tabs)
        if "get id of every window" in script:
            return 0, ", ".join(sorted({w for w, *_ in self.tabs}))
        m = re.search(r"execute \(tab id (\d+) of window id (\d+)\) javascript \"(.*)\"$", script, re.S)
        if not m:
            return 1, f"Can't get that window (-1719): {script[:80]}"
        tab = next((x for x in self.tabs if x[1] == m[1] and x[0] == m[2]), None)
        if tab is None:
            return 1, "Can't get tab id (-1728)"
        js = re.sub(r'\\(.)', r'\1', m[3])
        if js == brave.PAYMENT_PAGE_JS:
            self.steps.append("pay check")
            return 0, self.pay
        if js.startswith(brave.GUARD_JS):
            self.steps.append("guard")
            return 0, self.guard
        if js.startswith("window.__claude_guard_on = false"):
            self.steps.append("off")
            return 0, "off"
        if js.startswith("String(window.__claude_refused"):
            return 0, self.refused
        if "__PENDING__" in js:
            return 0, "__REFUSED__" if self.refused else "__PENDING__"
        self.ran.append((m[1], js))
        self.steps.append("script")
        if self.refuse:
            self.refused = self.refuse
            return 0, "missing value"                     # the guard's throw ends the script
        return 0, tab[3]


TABS = [("10", "101", "https://shop.example.org/checkout?step=2", "step two"),
        ("10", "102", "https://example.org/news", "news"),
        ("20", "201", "https://forms.example.org/apply#part-3", "the form, filled")]


def _browser(monkeypatch, extra=(), **k):
    b = FakeBrowser(list(TABS) + list(extra), **k)
    monkeypatch.setattr(brave, "osa", b)
    monkeypatch.setattr(brave, "blocked_by", lambda: None)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    return b


def test_run_in_tab_runs_in_the_one_matching_tab_and_loads_nothing(monkeypatch):
    # a form filled over several steps: loading its page again, or running in the active tab of
    # another window, would read the fields back empty
    b = _browser(monkeypatch)
    out = brave.run_in_tab("forms.example.org/apply", "document.title")
    assert out == {"result": "the form, filled", "window": "20", "tab": "201",
                   "url": "https://forms.example.org/apply#part-3"}
    assert b.ran == [("201", brave.scoped("document.title"))]
    assert not any("set URL" in c or "activate" in c or "active tab" in c or "set index" in c
                   for c in b.calls), b.calls


def _says_where(monkeypatch, b):
    """The browser of _browser, which also answers where a tab is."""
    def osa(script, timeout=30, *, env=None):
        m = re.search(r'execute \(tab id (\d+) of window id (\d+)\) javascript "location\.href"', script)
        if not m:
            return b(script, timeout)
        at = next((t[2] for t in b.tabs if (t[1], t[0]) == m.groups()), "")
        return 0, at
    monkeypatch.setattr(brave, "osa", osa)
    return b


def test_a_known_tab_is_the_one_even_when_another_is_open_at_the_same_address(monkeypatch):
    twin = ("30", "301", "https://forms.example.org/apply#part-3", "the same form, open twice")
    b = _says_where(monkeypatch, _browser(monkeypatch, extra=[twin]))
    with pytest.raises(LookupError, match="2 open tabs"):
        brave.run_in_tab("forms.example.org/apply", "document.title")
    out = brave.run_in_tab("forms.example.org/apply", "document.title", window="30", tab="301")
    assert out["result"] == "the same form, open twice" and out["tab"] == "301"
    assert [t for t, _js in b.ran] == ["301"]
    assert b.steps == ["pay check", "guard", "script", "off"], b.steps


def test_a_known_tab_that_went_elsewhere_or_is_gone_runs_nothing(monkeypatch):
    b = _says_where(monkeypatch, _browser(monkeypatch))
    for part, window, tab in (("forms.example.org", "10", "102"), ("forms.example.org", "20", "999"), ("", "20", "201")):
        with pytest.raises(LookupError):
            brave.run_in_tab(part, "1", window=window, tab=tab)
    with pytest.raises(ValueError, match="both"):
        brave.run_in_tab("forms.example.org", "1", window="20")
    assert b.ran == [] and b.steps == []


def test_run_in_tab_refuses_no_match_and_several_before_running(monkeypatch):
    b = _browser(monkeypatch)
    for part, n in (("nowhere.example.org", 0), ("example.org", 3)):
        try:
            brave.run_in_tab(part, "1")
        except LookupError as e:
            assert f"{n} open tabs" in str(e) and ("longer part" in str(e)) == (n > 1), str(e)
        else:
            raise AssertionError(f"{part} ran with {n} matches")
    assert b.ran == []
    try:
        brave.run_in_tab("", "1")
    except ValueError:
        pass
    else:
        raise AssertionError("an empty part matched every tab")


def test_a_listing_with_no_answer_is_unknown_not_no_match(monkeypatch):
    _browser(monkeypatch, listing=False)
    try:
        brave.run_in_tab("forms.example.org", "1")
    except RuntimeError as e:
        assert "did not list its tabs" in str(e)
    else:
        raise AssertionError("a browser that did not answer read as a tab found or not found")


def test_a_long_script_reaches_the_chosen_tab_in_parts(monkeypatch):
    page = FakePage()
    monkeypatch.setattr(brave, "osa", page)
    code = _text(5_000)
    assert brave.js_in("20", code, chunk=500, tab="201") == "ran" and page.ran == [code]
    assert page.calls and all("execute (tab id 201 of window id 20) javascript" in c for c in page.calls)


def test_the_tab_url_command(monkeypatch, tmp_path, capsys):
    _browser(monkeypatch)
    js = tmp_path / "read.js"
    js.write_text("document.title")
    assert brave.main(["--tab-url", "forms.example.org", str(js)]) == 0
    got = capsys.readouterr()
    assert got.out.strip() == "the form, filled" and "TAB 201 WINDOW 20" in got.err
    assert brave.main(["--tab-url", "example.org", str(js)]) == 2
    assert "3 open tabs" in capsys.readouterr().err
    assert brave.main(["--tab-url", "forms.example.org", str(js), "--window", "20"]) == 2
    assert "not --window" in capsys.readouterr().err



def test_a_script_that_does_not_parse_is_refused_at_once_with_the_parsers_words(monkeypatch, tmp_path, capsys):
    # the browser never answers a script it cannot parse: the run waited out its whole timeout and
    # the command then printed an empty line and exited 1
    said = brave.UNPARSED + "SyntaxError: Identifier 't' has already been declared"
    _browser(monkeypatch, extra=[("30", "301", "https://steps.example.org/two", said)])
    start = time.monotonic()
    try:
        brave.run_in_tab("steps.example.org", "const t = 2;", timeout=30)
    except ValueError as e:
        assert "does not parse" in str(e) and "Identifier 't' has already been declared" in str(e), str(e)
    else:
        raise AssertionError("a script that does not parse read as an answer")
    assert time.monotonic() - start < 5
    js = tmp_path / "step.js"
    js.write_text("const t = 2;")
    assert brave.main(["--tab-url", "steps.example.org", str(js)]) == 2
    assert "Identifier 't' has already been declared" in capsys.readouterr().err


def test_a_browser_that_never_answers_a_script_is_said_in_words(monkeypatch):
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (-1, ""))
    try:
        brave._js_once("20", "1", brave.APP, "201")
    except RuntimeError as e:
        assert "did not answer the script" in str(e), str(e)
    else:
        raise AssertionError("a script with no answer read as one")


def test_scoped_runs_in_a_real_engine_as_it_says():
    # node stands in for the page's isolated world: one global object kept from run to run
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    runs = ['const t = 1; window.__claude_r = "first " + t;',
            'const t = 2; window.__claude_r = "second " + t; "last " + t',
            'window.__claude_r = ;',
            'var kept = 5; function helper(){ return kept * 2 }',
            'helper() + ":" + typeof t',
            'window.__claude_r = "ran"; return 1;',             # a function body, not a script
            '} window.__claude_r = "escaped"; {',               # a brace that would end the block
            '"use strict"; var x = 1; delete x; window.__claude_r = "strict ran";']   # strict only
    js = "const vm = require('vm'); const ctx = vm.createContext({}); vm.runInContext('var window = this;', ctx);\n"
    for code in runs:
        js += f"console.log(JSON.stringify([vm.runInContext({json.dumps(brave.scoped(code))}, ctx), ctx.__claude_r]));\n"
    # the fault itself, so the engine is shown to reproduce it: the same script twice, run as it is
    js += "try { vm.runInContext('const t = 1;', ctx); vm.runInContext('const t = 2;', ctx); console.log('null'); } "
    js += "catch (e) { console.log(JSON.stringify(String(e))); }\n"
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    got = [json.loads(line) for line in out.splitlines()]
    assert "has already been declared" in (got[8] or ""), got[8]
    assert got[0] == [brave.ANSWER + "first 1", "first 1"]
    assert got[1] == [brave.ANSWER + "second 2", "second 2"]       # the same const again
    assert got[2][0].startswith(brave.UNPARSED + "SyntaxError")   # nothing of it ran
    assert got[2][1] == "second 2"
    assert got[4][0] == "10:undefined"                            # var and function stay, const does not
    assert got[5][0].startswith(brave.UNPARSED) and brave.AS_BODY_ONLY in got[5][0], got[5]
    assert got[6][0].startswith(brave.UNPARSED) and brave.AS_BODY_ONLY not in got[6][0], got[6]
    assert got[7][0].startswith(brave.UNPARSED) and "strict mode" in got[7][0], got[7]
    assert got[5][1] is got[6][1] is got[7][1] is None            # none of them ran any of it


def test_a_syntax_error_the_script_throws_itself_is_a_throw_and_not_a_parse_failure():
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    wrapped = json.dumps(brave.scoped('JSON.parse("{")'))
    js = ("const vm = require('vm'); const ctx = vm.createContext({}); vm.runInContext('var window = this;', ctx); "
          "console.log(vm.runInContext(" + wrapped + ", ctx)); console.log(ctx.__claude_r);")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout.splitlines()
    assert out[0] == brave.ASYNC and out[1].startswith(brave.ASYNC_ERROR) and "JSON" in out[1], out

def test_the_run_command_reads_its_flags_wherever_they_stand(monkeypatch, tmp_path, capsys):
    # `--keep-open URL JS` took --keep-open for the address and the address for the script's file
    js = tmp_path / "read.js"
    js.write_text("document.title")
    seen = []

    def run(url, code, **k):
        seen.append((url, code, k["keep_open"], k["window"], k["timeout"]))
        return {"result": "ok", "window": "7", "yabai": None, "reused": False}
    monkeypatch.setattr(brave, "run", run)
    monkeypatch.setattr(brave, "default_key", lambda: "key")
    for argv in (["--keep-open", "https://example.org/", str(js)],
                 ["https://example.org/", "--keep-open", str(js), "--timeout", "9"],
                 ["--window", "7", "--keep-open", "https://example.org/", str(js)]):
        assert brave.main(argv) == 0, argv
    assert [x[:3] for x in seen] == [("https://example.org/", "document.title", True)] * 3
    assert seen[1][4] == 9.0 and seen[2][3] == "7"
    capsys.readouterr()
    assert brave.main(["--keep-oepn", "https://example.org/", str(js)]) == 2
    assert "not --keep-oepn" in capsys.readouterr().err
    assert brave.main(["https://example.org/"]) == 2 and len(seen) == 3

def test_a_window_the_browser_does_not_know_is_refused_at_once(monkeypatch):
    # a window manager's id passed as the browser's: every call failed, the run took that for a page
    # still loading, and after its whole timeout named the page's condition, never the window
    _browser(monkeypatch)
    for url in ("https://forms.example.org/apply#part-4", "-"):
        start = time.monotonic()
        try:
            brave.run(url, "1", window="35849", timeout=30)
        except RuntimeError as e:
            assert "has no window 35849" in str(e) and "WINDOW" in str(e), str(e)
        else:
            raise AssertionError(f"{url}: the run went on with a window the browser does not know")
        assert time.monotonic() - start < 5


def test_a_timeout_names_the_browsers_last_error(monkeypatch):
    # the window is known, and the page never answers: the timeout says what the browser said
    b = _browser(monkeypatch)
    try:
        brave.run("-", "1", window="20", timeout=0.05)
    except TimeoutError as e:
        assert "last error" in str(e) and "Can't get that window" in str(e), str(e)
    else:
        raise AssertionError("the run did not time out")
    assert b.ran == []


# run_in_tab never fills a password or a payment field (TAB_RULE), and says which rule refused it.

PAY_TAB = ("30", "301", "https://checkout.stripe.com/c/pay/session-1", "the card form")


def test_payment_hosts_are_matched_by_host_never_by_text():
    assert brave.payment_host("https://checkout.stripe.com/c/pay/x") == "checkout.stripe.com"
    assert brave.payment_host("https://www.paypal.com/checkoutnow") == "www.paypal.com"
    assert brave.payment_host("https://stripe.com.example.org/") is None
    assert brave.payment_host("https://notstripe.com/") is None
    assert brave.payment_host("https://example.org/?next=https://paypal.com/") is None
    assert brave.payment_host("not an address") is None


def test_a_tab_on_a_payment_host_is_refused_before_any_script(monkeypatch):
    b = _browser(monkeypatch, extra=[PAY_TAB])
    try:
        brave.run_in_tab("checkout.stripe.com", "document.title")
    except brave.Refused as e:
        assert brave.TAB_RULE in str(e) and "payment page (checkout.stripe.com)" in str(e), str(e)
    else:
        raise AssertionError("a script ran on a payment page")
    assert b.ran == [] and b.steps == [] and not any("execute" in c for c in b.calls), b.calls


def test_a_page_with_a_payment_frame_is_refused_before_the_callers_script(monkeypatch):
    b = _browser(monkeypatch, pay="the page holds a payment frame (js.stripe.com)")
    try:
        brave.run_in_tab("forms.example.org", "document.title")
    except brave.Refused as e:
        assert brave.TAB_RULE in str(e) and "payment frame (js.stripe.com)" in str(e), str(e)
    else:
        raise AssertionError("a script ran on a page with a payment frame")
    assert b.ran == [] and b.steps == ["pay check"], b.steps


def _payment_check_in_a_real_engine(cases):
    # node runs PAYMENT_PAGE_JS itself against frames shaped like the ones a browser reports
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = ("function frame(f){var e={src:f.src,_s:{display:f.display||'block',"
          "visibility:f.visibility||'visible',opacity:f.opacity||'1'},"
          "getBoundingClientRect:function(){return {width:f.w,height:f.h};},"
          "getClientRects:function(){return f.display==='none'?[]:[1];}};"
          "if('cv' in f)e.checkVisibility=function(){return f.cv;};return e;}\n"
          "const cases = " + json.dumps(cases) + ";\n"
          "for (const c of cases) {\n"
          "  globalThis.location = {href: c.href || 'https://booking.example.org/book?step=time'};\n"
          "  const frames = (c.frames || []).map(frame);\n"
          "  globalThis.document = {querySelectorAll: () => frames, querySelector: () => c.card ?\n"
          "    {getAttribute: () => 'cc-number'} : null};\n"
          "  globalThis.getComputedStyle = e => e._s;\n"
          "  console.log(JSON.stringify((0, eval)(" + json.dumps(brave.PAYMENT_PAGE_JS) + ")));\n"
          "}\n")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


#: the frame Stripe.js adds to every page that loads it, as a browser reported it on a booking page
#: that takes no payment: hidden, one pixel high, out of the tab order, and with no field in it
STRIPE_METRICS = {"src": "https://js.stripe.com/v3/m-outer-0edadf75.html", "w": 1639, "h": 1,
                  "visibility": "hidden", "cv": False}
#: a card field from the same provider, as a page shows it to a person
STRIPE_CARD = {"src": "https://js.stripe.com/v3/elements-inner-card.html", "w": 300, "h": 40, "cv": True}


def test_a_hidden_payment_frame_is_not_a_payment_page_and_a_visible_one_still_is():
    got = _payment_check_in_a_real_engine([
        {"frames": [STRIPE_METRICS]},
        {"frames": [STRIPE_METRICS, STRIPE_CARD]},
        {"frames": [dict(STRIPE_CARD, cv=False)]},                         # rendered, then hidden
        {"frames": [dict(STRIPE_CARD, h=1)]},                              # a line, not a field
        {"frames": [STRIPE_METRICS], "card": True},
        {"frames": [STRIPE_METRICS], "href": "https://checkout.stripe.com/c/pay/x"},
    ])
    assert got[0] == "", got
    assert got[1] == "the page holds a payment frame (js.stripe.com)", got
    assert got[2] == "" and got[3] == "", got
    assert got[4] == "the page holds a card field (autocomplete cc-number)", got
    assert got[5] == "the tab is a payment page (checkout.stripe.com)", got


def test_an_engine_without_check_visibility_reads_the_frames_style():
    bare = {k: v for k, v in STRIPE_CARD.items() if k != "cv"}
    got = _payment_check_in_a_real_engine([
        {"frames": [bare]},
        {"frames": [dict(bare, visibility="hidden")]},
        {"frames": [dict(bare, display="none")]},
        {"frames": [dict(bare, opacity="0")]},
    ])
    assert got == ["the page holds a payment frame (js.stripe.com)", "", "", ""], got


def test_a_payment_check_that_cannot_be_read_runs_nothing(monkeypatch):
    b = _browser(monkeypatch, pay="missing value")
    try:
        brave.run_in_tab("forms.example.org", "document.title")
    except RuntimeError as e:
        assert "could not be read" in str(e)
    else:
        raise AssertionError("an unread payment check let the script run")
    assert b.ran == []


def test_a_write_to_a_password_input_stops_the_script_and_names_the_rule(monkeypatch):
    said = brave.TAB_RULE + " (the script set the value of a password input)"
    b = _browser(monkeypatch, refuse=said)
    try:
        brave.run_in_tab("forms.example.org", 'document.querySelector("#pw").value = "x"')
    except brave.Refused as e:
        assert str(e) == said
    else:
        raise AssertionError("a write to a password input read as a success")
    assert b.steps == ["pay check", "guard", "script", "off"], b.steps


def test_the_guard_goes_in_first_and_is_switched_off_after_every_call(monkeypatch):
    b = _browser(monkeypatch)
    assert brave.run_in_tab("forms.example.org", "document.title")["result"] == "the form, filled"
    assert b.steps == ["pay check", "guard", "script", "off"], b.steps
    b2 = _browser(monkeypatch, guard="missing value")
    try:
        brave.run_in_tab("forms.example.org", "document.title")
    except RuntimeError as e:
        assert "did not run" in str(e)
    else:
        raise AssertionError("the script ran without its guard")
    assert b2.ran == [] and b2.steps == ["pay check", "guard", "off"], b2.steps


def test_the_tab_url_command_refuses_a_payment_page(monkeypatch, tmp_path, capsys):
    _browser(monkeypatch, extra=[PAY_TAB])
    js = tmp_path / "fill.js"
    js.write_text("1")
    assert brave.main(["--tab-url", "checkout.stripe.com", str(js)]) == 2
    assert brave.TAB_RULE in capsys.readouterr().err


# The guard itself, run in node against a small stand-in for the page's DOM (the prototypes the guard
# replaces), since a test machine has no browser to drive.
GUARD_PAGE = r"""
class Element { constructor(tag, type){ this.tagName = tag; this._a = {}; if (type) this._a.type = type; }
  getAttribute(n){ return n in this._a ? this._a[n] : null; }
  setAttribute(n, v){ this._a[String(n).toLowerCase()] = String(v); }
  removeAttribute(n){ delete this._a[String(n).toLowerCase()]; } }
class HTMLInputElement extends Element {
  get value(){ return this._v || ""; } set value(v){ this._v = String(v); }
  get defaultValue(){ return this._a.value || ""; } set defaultValue(v){ this._a.value = String(v); }
  get type(){ return this._a.type || "text"; } set type(v){ this._a.type = String(v); }
  setRangeText(t){ this._v = String(t); } }
class Document { execCommand(c, u, v){ if (this.activeElement) this.activeElement._v = String(v); return true; } }
globalThis.window = globalThis; window.frames = [];
window.Element = Element; window.HTMLInputElement = HTMLInputElement; window.Document = Document;
const doc = new Document(), user = new HTMLInputElement("INPUT"), pw = new HTMLInputElement("INPUT", "password");
const out = {};
out.guard = eval(GUARD + "(" + JSON.stringify(RULE) + ")");
function tryit(name, f){ try { f(); out[name] = "ran"; } catch (e) { out[name] = e.message; } }
tryit("user", () => { user.value = "someone"; });
tryit("value", () => { pw.value = "secret"; });
tryit("type", () => { pw.type = "text"; });
tryit("attr", () => { pw.setAttribute("value", "secret"); });
tryit("remove", () => { pw.removeAttribute("type"); });
tryit("range", () => { pw.setRangeText("secret"); });
tryit("typed", () => { doc.activeElement = pw; doc.execCommand("insertText", false, "secret"); });
out.pw = pw._v || "", out.pwtype = pw.getAttribute("type"), out.userv = user.value;
out.refused = window.__claude_refused;
window.__claude_guard_on = false;
tryit("off", () => { pw.value = "later"; });
out.after = pw._v || "";
console.log(JSON.stringify(out));
"""


def test_the_guard_refuses_every_write_to_a_password_input_and_only_while_on():
    import shutil
    import subprocess
    import pytest
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    src = f"const GUARD = {json.dumps(brave.GUARD_JS)};\nconst RULE = {json.dumps(brave.TAB_RULE)};\n{GUARD_PAGE}"
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["guard"] == "guarded" and out["user"] == "ran" and out["userv"] == "someone", out
    for k in ("value", "type", "attr", "remove", "range", "typed"):
        assert out[k].startswith(brave.TAB_RULE + " (the script "), (k, out[k])
    assert out["pw"] == "" and out["pwtype"] == "password", out          # the input is as it was
    assert out["refused"].startswith(brave.TAB_RULE), out
    assert out["off"] == "ran" and out["after"] == "later", out         # switched off, `run` is untouched


# the last step of a flow of several, and a script that waits

def _closing(monkeypatch, tab):
    _one_window(monkeypatch, tab)
    closed = []
    inner = tab.osa

    def osa(script, *a, **k):
        if "close (first window" in script:
            closed.append(script)
        if script.endswith("get id of every window"):
            return 0, "" if closed else "7"
        return inner(script, *a, **k)
    monkeypatch.setattr(brave, "osa", osa)
    return closed


def test_a_window_a_kept_run_made_is_closed_by_the_run_that_ends_the_flow(monkeypatch, tmp_path):
    # the usage text says a run closes its window unless --keep-open, and a --window run left it open
    tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
    closed = _closing(monkeypatch, tab)
    brave.keep("claude-a", "7", None, state=tmp_path)
    out = brave.run("-", "1", window="7", state=tmp_path)
    assert out["result"] == "done"
    assert len(closed) == 1 and "window whose id is 7" in closed[0]
    assert not (tmp_path / "claude-a.json").exists(), "the record of a closed window goes with it"
    assert out["ended"] is True


def test_a_run_that_closed_no_kept_window_does_not_say_it_did(monkeypatch, tmp_path):
    tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
    closed = _closing(monkeypatch, tab)
    brave.keep("claude-a", "7", None, state=tmp_path)
    assert brave.run("-", "1", window="7", keep_open=True, state=tmp_path)["ended"] is False
    assert brave.run("-", "1", window="8", state=tmp_path)["ended"] is False and closed == []


def test_an_address_with_a_quote_stays_one_address(monkeypatch, tmp_path):
    said = []
    for name, value in {"osa": lambda script, *a, **k: said.append(script) or (0, ""), "address": lambda *a, **k: "before",
                        "_mark_document": lambda *a, **k: None, "_await_new_document": lambda *a, **k: None,
                        "js_in": lambda *a, **k: "true", "_answer": lambda *a, **k: "done"}.items():
        monkeypatch.setattr(brave, name, value)
    brave.run('https://example.org/a" & "b\\c', "1", window="7", keep_open=True, state=tmp_path)
    line = [s for s in said if "to set URL of active tab" in s]
    assert len(line) == 1 and line[0].endswith('to "https://example.org/a\\" & \\"b\\\\c"')


def test_the_command_says_when_it_closed_the_window_and_how_to_keep_it(monkeypatch, tmp_path, capsys):
    # a reader of many pages passed --window alone, lost its window after one page and got no word about it
    js = tmp_path / "x.js"
    js.write_text("1")
    answer = {"result": "done", "window": "7", "yabai": None, "reused": False}
    monkeypatch.setattr(brave, "run", lambda *a, **k: {**answer, "ended": True})
    assert brave.main(["-", str(js), "--window", "7"]) == 0
    said = capsys.readouterr()
    assert said.out == "done\n" and "WINDOW 7 CLOSED" in said.err and "--keep-open" in said.err
    monkeypatch.setattr(brave, "run", lambda *a, **k: {**answer, "ended": False})
    assert brave.main(["-", str(js), "--window", "7"]) == 0
    assert "CLOSED" not in capsys.readouterr().err
    monkeypatch.setattr(brave, "run", lambda *a, **k: {**answer, "ended": None})
    assert brave.main(["-", str(js), "--window", "7"]) == 0
    said = capsys.readouterr().err
    assert "CLOSED" not in said and "did not say that it is gone" in said


def test_a_run_says_it_closed_a_window_only_when_the_browser_said_so(monkeypatch, tmp_path):
    for gone, ended in ((True, True), (False, None), (None, None)):
        tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
        _closing(monkeypatch, tab)
        monkeypatch.setattr(brave, "close_window", lambda *a, gone=gone, **k: gone)
        brave.keep("claude-a", "7", None, state=tmp_path)
        assert brave.run("-", "1", window="7", state=tmp_path)["ended"] is ended


def test_a_window_no_kept_run_made_is_never_closed(monkeypatch, tmp_path):
    tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
    closed = _closing(monkeypatch, tab)
    brave.keep("claude-a", "9", None, state=tmp_path)             # another window's record
    brave.run("-", "1", window="7", state=tmp_path)
    assert closed == [] and (tmp_path / "claude-a.json").exists()


def test_a_kept_window_stays_when_the_run_keeps_it_or_fails(monkeypatch, tmp_path):
    tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
    closed = _closing(monkeypatch, tab)
    brave.keep("claude-a", "7", None, state=tmp_path)
    brave.run("-", "1", window="7", keep_open=True, state=tmp_path)
    assert closed == []
    bad = FakeTab("https://app.example.org/", {"https://app.example.org/": brave.UNPARSED + "SyntaxError"})
    closed = _closing(monkeypatch, bad)
    with pytest.raises(ValueError):
        brave.run("-", "1 +", window="7", state=tmp_path)
    assert closed == [] and (tmp_path / "claude-a.json").exists(), "a failed last step leaves the window to retry"


def _engine(codes):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = "const vm = require('vm'); const ctx = vm.createContext({setTimeout, Promise}); vm.runInContext('var window = this;', ctx);\n"
    js += "(async () => {\n"
    for code in codes:
        js += (f"{{ ctx.__claude_r = undefined; const a = vm.runInContext({json.dumps(brave.scoped(code))}, ctx);\n"
               "await new Promise(r => setTimeout(r, 60));\n"
               "console.log(JSON.stringify([a, ctx.__claude_r === undefined ? null : ctx.__claude_r])); }\n")
    js += "})();\n"
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    return [json.loads(line) for line in out.splitlines()]


def test_a_script_that_awaits_runs_to_its_end_in_one_run():
    got = _engine(["const t = 'ab'; await new Promise(r => setTimeout(r, 10)); return t + 'c';",
                   "window.__claude_r = 'set'; await 1;",
                   "window.__claude_r = 'x'; await 1; return 'y';",
                   "await 1; throw new Error('no editor');",
                   "await 1; return;",
                   "await 1; setTimeout(() => { window.__claude_r = 'later'; }, 10);"])
    assert got[0] == [brave.ASYNC, "abc"]
    assert got[1] == [brave.ASYNC, "set"]                        # the script's own answer stands
    assert got[2] == [brave.ASYNC, "x"]
    assert got[3][0] == brave.ASYNC and got[3][1] == brave.ASYNC_ERROR + "no editor"
    assert got[4] == [brave.ASYNC, ""]
    assert got[5] == [brave.ASYNC, "later"]                      # it names __claude_r and returns nothing


def test_every_script_that_ran_before_still_runs_as_it_did():
    got = _engine(["1 + 1", "var await = 4; await + 1", "'await'", "window.__claude_r = 'a'",
                   "return 1;", "await 1; return 1; }", "const await = 3;"])
    assert got[0] == [2, None]
    assert got[1] == [5, None]                                    # `await` as a name is still a name
    assert got[2] == ["await", None]                              # and as a word in a string
    assert got[4][0].startswith(brave.UNPARSED) and brave.AS_BODY_ONLY in got[4][0]   # a return alone: refused
    assert got[5][0].startswith(brave.UNPARSED)                   # neither reading takes it
    assert got[6] == [None, None]


def test_the_answer_of_a_script_that_awaits_is_waited_for(monkeypatch):
    monkeypatch.setattr(brave, "_deadline", time.monotonic() + 30)
    seen = iter([brave.ASYNC, "__PENDING__", "__PENDING__", "typed"])

    def js_in(window, code, app=None, **k):
        return next(seen)
    monkeypatch.setattr(brave, "js_in", js_in)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    assert brave._answer("7", "await 1", brave.APP, lambda: None, 5) == "typed"
    seen = iter([brave.ASYNC, brave.ASYNC_ERROR + "no editor"])
    with pytest.raises(RuntimeError, match="no editor"):
        brave._answer("7", "await 1", brave.APP, lambda: None, 5)


def test_a_script_that_throws_says_so_and_what_it_had_set_stands():
    # the browser gives a throw no words: the run answered "missing value" as if it were the result, or
    # waited out its whole time when the script was to set its answer after the line that threw
    got = _engine(["var a = 1; throw new Error('boom');",
                   "window.nothing.here; window.__claude_r = 'never';",
                   "(async () => { window.nothing.here; window.__claude_r = 'never'; })()",
                   "window.__claude_r = 'saved'; throw new Error('after it');",
                   "throw 'a plain text';",
                   "Promise.resolve(3); 'last'"])
    assert got[0] == [brave.ASYNC, brave.ASYNC_ERROR + "boom"]
    assert got[1][0] == brave.ASYNC and got[1][1].startswith(brave.ASYNC_ERROR) and "here" in got[1][1]
    assert got[2][1].startswith(brave.ASYNC_ERROR) and "here" in got[2][1]      # a rejected promise it ends with
    assert got[3] == [brave.ASYNC, "saved"]
    assert got[4] == [brave.ASYNC, brave.ASYNC_ERROR + "a plain text"]
    assert got[5] == ["last", None]


class Answers:
    """A page on which the script gives `first`, each later look the next of `then` (the last repeats), an
    exception among them being raised. The clock moves only when something sleeps or a call is made."""

    def __init__(self, monkeypatch, first=None, then=("__PENDING__",), cond=("true",), at="https://site.example.org/form?key=SECRET"):
        self.now, self.first, self.then, self.cond, self.at, self.seen = 0.0, first, list(then), list(cond), at, []
        monkeypatch.setattr(brave, "time", types.SimpleNamespace(monotonic=lambda: self.now, sleep=self.sleep))
        monkeypatch.setattr(brave, "js_in", self.js_in)
        monkeypatch.setattr(brave, "osa", lambda *a, **k: (0, ""))
        monkeypatch.setattr(brave, "blocked_by", lambda: None)
        monkeypatch.setattr(brave, "_refuse_if_gone", lambda *a: None)

    def sleep(self, s):
        self.now += s

    def js_in(self, window, code, app=None, **k):
        self.now += 0.1
        kind = ("where" if code == "location.href" else "cond" if code.startswith("!!(") else
                "look" if "__PENDING__" in code else "script")
        self.seen.append(kind)
        got = {"where": [self.at], "cond": self.cond, "look": self.then, "script": [self.first]}[kind]
        out = got.pop(0) if len(got) > 1 else got[0]
        if isinstance(out, Exception):
            raise out
        return out


def _fails(kind, code="window.__claude_r = 1", **k):
    with pytest.raises(kind) as got:
        brave.run("-", code, window="7", keep_open=True, timeout=5, **k)
    return str(got.value)


SILENT = brave.NoAnswer("Brave Browser did not answer the script in the time left")


def test_a_condition_that_never_holds_is_not_blamed_on_the_browser(monkeypatch):
    # the page was a sign-in form, and the message said that the browser had not answered
    Answers(monkeypatch, cond=[SILENT] + ["false"] * 5 + [SILENT])
    said = _fails(TimeoutError, wait_for="document.querySelector('.inbox')")
    assert "the page to hold \"document.querySelector('.inbox')\" (the script has not run)" in said, said
    assert "The page answered 5 of " in said and "the browser works" in said and "did not answer" not in said, said
    assert "The page is https://site.example.org/form now" in said and "SECRET" not in said, said


def test_a_browser_that_answers_nothing_is_named_and_the_page_is_not_judged(monkeypatch):
    page = Answers(monkeypatch, cond=[SILENT])
    said = _fails(TimeoutError)
    assert "The browser answered none of " in said and "the browser works" not in said, said
    assert "where" not in page.seen                                # nothing more is asked of it


def test_an_error_the_browser_gave_as_its_answer_is_told(monkeypatch):
    Answers(monkeypatch, cond=[RuntimeError("the tab crashed")])
    assert "its last error was: the tab crashed" in _fails(TimeoutError)


def test_a_script_the_browser_never_came_back_from_may_have_run(monkeypatch):
    Answers(monkeypatch, first=SILENT)
    said = _fails(TimeoutError)
    assert "the script to come back" in said and "may have run" in said, said


def test_a_script_that_never_answers_is_told_from_a_page_that_does_not(monkeypatch):
    Answers(monkeypatch, first="1", then=["__PENDING__"])
    said = _fails(TimeoutError)
    assert "the script to set window.__claude_r (it ran" in said and "The page answered" in said, said


def test_one_look_that_is_not_answered_does_not_end_the_wait(monkeypatch):
    Answers(monkeypatch, first="1", then=[SILENT, "__PENDING__", "done"])
    assert brave.run("-", "setTimeout(() => { window.__claude_r = 'done' }, 9)", window="7", keep_open=True,
                     timeout=5)["result"] == "done"


def test_a_page_that_moves_on_before_the_answer_ends_the_run_at_once(monkeypatch):
    # a click on Save posted the form and loaded the page again, and the answer was lost with the old page
    page = Answers(monkeypatch, first="1", then=[brave.LEFT], at="https://site.example.org/saved?key=SECRET")
    said = _fails(brave.PageLeft)
    assert "replaced before the script" in said and "it is https://site.example.org/saved now" in said, said
    assert "SECRET" not in said and page.now < 2, (said, page.now)
    Answers(monkeypatch, first=brave.ANSWER + "saved", then=[brave.LEFT])       # it had answered before it moved
    assert brave.run("-", "window.__claude_r = 'saved'; form.submit()", window="7", keep_open=True, timeout=5)["result"] == "saved"
    Answers(monkeypatch, first="title", then=[brave.LEFT])                      # its last value is its answer
    assert brave.run("-", "form.submit(); 'title'", window="7", keep_open=True, timeout=5)["result"] == "title"


def test_the_look_at_a_page_tells_a_new_document_from_a_waiting_script(monkeypatch):
    looks = []
    monkeypatch.setattr(brave, "_deadline", time.monotonic() + 30)
    monkeypatch.setattr(brave.time, "sleep", lambda s: None)
    monkeypatch.setattr(brave, "js_in", lambda w, code, app=None, **k: looks.append(code) or ("1" if len(looks) == 1 else "x"))
    brave._answer("7", "window.__claude_r", brave.APP, lambda: None, 5)
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = ("const vm = require('vm'); const run = (setup) => { const c = vm.createContext({}); vm.runInContext('var window = this;' + setup, c); "
          "console.log(vm.runInContext(" + json.dumps(looks[1]) + ", c)); };"
          "run(''); run(" + json.dumps(brave.scoped("var a = 'window.__claude_r'; a")) + "); run(" + json.dumps(brave.scoped("window.__claude_r = 7")) + ");")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout.split()
    assert out == [brave.LEFT, "__PENDING__", "7"]


def test_a_script_that_answers_at_once_costs_one_call(monkeypatch):
    # on a busy machine one call takes two to four seconds, and three were made for every script
    page = Answers(monkeypatch, first=brave.ANSWER + "5")
    assert brave.run("-", "window.__claude_r = 5", window="7", keep_open=True, timeout=5)["result"] == "5"
    assert page.seen == ["cond", "script"]


# The read-only guard, run in node against a small stand-in for the page (the objects it replaces).
READ_ONLY_PAGE = r"""
globalThis.window = globalThis; window.frames = [];
const sent = [];
window.fetch = function(input, init){ sent.push("fetch " + ((init && init.method) || (input && input.method) || "GET")); return "fetched"; };
class XMLHttpRequest { open(m){ sent.push("xhr " + m); } }
class EventTarget { dispatchEvent(e){ sent.push("event " + e.type); return true; } }
class HTMLElement extends EventTarget { click(){ sent.push("click"); } }
class HTMLFormElement extends HTMLElement { submit(){ sent.push("submit"); } requestSubmit(){ sent.push("requestSubmit"); } }
class HTMLInputElement extends HTMLElement {
  get value(){ return this._v || "kept"; } set value(v){ this._v = String(v); sent.push("value"); }
  get checked(){ return !!this._c; } set checked(v){ this._c = !!v; sent.push("checked"); } }
class Document { execCommand(c){ sent.push("exec " + c); return true; } }
Object.assign(window, {XMLHttpRequest, EventTarget, HTMLElement, HTMLFormElement, HTMLInputElement, Document});
Object.defineProperty(window, "navigator", {value: {sendBeacon(){ sent.push("beacon"); return true; }}, configurable: true});
window.WebSocket = function(){ sent.push("socket"); };
window.open = function(){ sent.push("open"); };
const out = {};
out.guard = eval(GUARD + "(" + JSON.stringify(RULE) + ")");
out.again = eval(GUARD + "(" + JSON.stringify(RULE) + ")");
function tryit(name, f){ try { out[name] = String(f()); } catch (e) { out[name] = e.message; } }
const field = new HTMLInputElement(), form = new HTMLFormElement(), doc = new Document();
tryit("get", () => fetch("/inbox"));
tryit("head", () => fetch("/inbox", {method: "head"}));
tryit("post", () => fetch("/send", {method: "POST"}));
tryit("request", () => fetch({method: "DELETE", url: "/x"}));
tryit("xhrget", () => { new XMLHttpRequest().open("GET", "/a"); return "ok"; });
tryit("xhrput", () => new XMLHttpRequest().open("PUT", "/a"));
tryit("beacon", () => navigator.sendBeacon("/b", "x"));
tryit("socket", () => new WebSocket("wss://example.org"));
tryit("open", () => window.open("https://example.org"));
tryit("submit", () => form.submit());
tryit("requestSubmit", () => form.requestSubmit());
tryit("click", () => field.click());
tryit("event", () => field.dispatchEvent({type: "input"}));
tryit("exec", () => doc.execCommand("insertText"));
tryit("value", () => { field.value = "someone"; });
tryit("checked", () => { field.checked = true; });
tryit("read", () => field.value);
out.refused = window.__claude_refused;
tryit("unfetch", () => { "use strict"; window.fetch = function(){ return "free"; }; return fetch("/x", {method: "POST"}); });
tryit("unproto", () => { delete HTMLElement.prototype.click; return field.click(); });
tryit("switch", () => { window.__claude_read_only = false; return eval(GUARD + "(" + JSON.stringify(RULE) + ")") + " " + window.__claude_read_only; });
out.sent = sent;
console.log(JSON.stringify(out));
"""


def test_the_read_only_guard_lets_a_script_read_and_refuses_every_write():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    src = (f"const GUARD = {json.dumps(brave.READ_ONLY_JS)};\nconst RULE = {json.dumps(brave.READ_RULE)};\n"
           f"{READ_ONLY_PAGE}")
    r = subprocess.run([node, "-e", src], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["guard"] == "read only" and out["again"] == "read only", out
    assert out["get"] == "fetched" and out["head"] == "fetched" and out["xhrget"] == "ok", out
    assert out["read"] == "kept", out                                   # reading a field is fine
    for k in ("post", "request", "xhrput", "beacon", "socket", "open", "submit", "requestSubmit", "click",
              "event", "exec", "value", "checked"):
        assert out[k].startswith(brave.READ_RULE + " (the script "), (k, out[k])
    assert out["refused"].startswith(brave.READ_RULE), out
    # nothing a script did to turn it off works: the replacements cannot be changed and there is no switch
    for k in ("unfetch", "unproto"):
        assert brave.READ_RULE in out[k] or "read only" in out[k] or "Cannot" in out[k], (k, out[k])
    assert out["switch"] in ("read only true",) or "Cannot assign" in out["switch"], out
    assert out["sent"] == ["fetch GET", "fetch head", "xhr GET"], out     # only the reads reached the page


def test_run_read_only_checks_the_page_puts_both_guards_and_reports_a_refusal(monkeypatch):
    calls = []
    state = {"refused": ""}

    def js_in(w, code, app, tab=None, **k):
        calls.append(code[:40])
        if code == "location.href":
            return "https://shop.example.org/inbox"
        if code == brave.PAYMENT_PAGE_JS:
            return ""
        if code.startswith(brave.GUARD_JS):
            return "guarded"
        if code.startswith(brave.READ_ONLY_JS):
            return "read only"
        if code.startswith("String(window.__claude_refused"):
            return state["refused"]
        return ""
    monkeypatch.setattr(brave, "js_in", js_in)
    monkeypatch.setattr(brave, "_answer", lambda w, code, app, blocker, timeout, tab=None: "3 unread")
    monkeypatch.setattr(brave, "_guard_off", lambda *a, **k: calls.append("off"))
    monkeypatch.setattr(brave, "blocked_by", lambda *a, **k: None)
    out = brave.run_read_only("7", "41", "document.title")
    assert out == {"result": "3 unread", "window": "7", "tab": "41", "url": "https://shop.example.org/inbox"}
    order = [c for c in calls if c in ("off",) or c.startswith(("(function(R)", "(function(H)"))]
    assert len(order) == 4 and order[-1] == "off", calls
    state["refused"] = brave.READ_RULE + " (the script sent a POST request)"
    with pytest.raises(brave.Refused, match="POST"):
        brave.run_read_only("7", "41", "fetch('/send', {method: 'POST'})")
    monkeypatch.setattr(brave, "js_in", lambda w, code, app, tab=None, **k: "https://checkout.stripe.com/"
                        if code == "location.href" else "")
    with pytest.raises(brave.Refused, match="payment page"):
        brave.run_read_only("7", "41", "document.title")


# --- a window in one of the browser's profiles, so two accounts of one site can each stay signed in ---

def _local_state(root, cache):
    root.mkdir(parents=True, exist_ok=True)
    (root / "Local State").write_text(json.dumps({"profile": {"info_cache": cache}}))
    return root


def test_profiles_are_read_from_the_browsers_local_state(tmp_path):
    root = _local_state(tmp_path / "b", {"Default": {"name": "Person"}, "Profile 1": {"name": "Second"}})
    assert brave.profiles(root) == {"Default": "Person", "Profile 1": "Second"}
    assert brave.profiles(tmp_path / "missing") is None
    (tmp_path / "bad").mkdir()
    (tmp_path / "bad" / "Local State").write_text("{not json")
    assert brave.profiles(tmp_path / "bad") is None


def test_a_profile_name_that_is_not_a_plain_folder_name_is_refused():
    for bad in ("", " Default", "../x", "a/b", "a\\b", "..", "x\n"):
        with pytest.raises(ValueError, match="not a profile folder name"):
            brave.check_profile(bad, known={"Default": "Person"})


def test_a_profile_the_browser_lacks_is_refused_unless_asked_to_make_it():
    # a Chromium browser started with a folder it lacks makes a new, empty profile, so a misspelt name
    # would open a window signed in to nothing
    known = {"Default": "Person", "Profile 1": "Second"}
    with pytest.raises(ValueError, match=r"no profile 'Profile 2'.*Default \(Person\).*new-profile"):
        brave.check_profile("Profile 2", known=known)
    brave.check_profile("Profile 1", known=known)
    brave.check_profile("Profile 2", known=known, create=True)


def test_when_the_profiles_cannot_be_read_only_the_name_is_checked(tmp_path):
    brave.check_profile("Profile 9", root=tmp_path / "missing")
    with pytest.raises(ValueError):
        brave.check_profile("../x", root=tmp_path / "missing")


def test_a_window_in_a_profile_is_made_by_starting_the_browser_with_that_profile(monkeypatch):
    ran = []

    def fake_run(args, **k):
        ran.append(args)
        ids.add("500")
        return subprocess.CompletedProcess(args, 0, "", "")

    ids = {"100"}
    monkeypatch.setattr(brave.subprocess, "run", fake_run)
    monkeypatch.setattr(brave, "osa", lambda *a, **k: pytest.fail("AppleScript's make new window takes no profile"))
    got = brave.new_window(ids=lambda: set(ids), yids=lambda: None, profile="Profile 1", step=0.01)
    assert got == ("500", None)
    assert ran == [["open", "-na", brave.APP, "--args", "--profile-directory=Profile 1", "--new-window",
                    "about:blank"]]


def test_without_a_profile_the_window_is_made_as_before(monkeypatch):
    made = []
    ids = {"100"}

    def osa(script, *a, **k):
        made.append(script)
        ids.add("600")
        return (0, "")
    monkeypatch.setattr(brave, "osa", osa)
    monkeypatch.setattr(brave.subprocess, "run", lambda *a, **k: pytest.fail("no profile, no second start"))
    assert brave.new_window(ids=lambda: set(ids), yids=lambda: None, step=0.01) == ("600", None)
    assert made == [brave._make_script(brave.APP, None)]
    assert "given name" not in made[0]                 # no name asked, none set


def test_a_kept_window_is_given_only_to_a_run_in_the_same_profile(tmp_path):
    brave.keep("claude-a", "200", None, state=tmp_path, profile="Profile 1")
    assert json.loads((tmp_path / "claude-a.json").read_text()) == {"window": "200", "yabai": None,
                                                                    "profile": "Profile 1"}
    assert brave.kept("claude-a", state=tmp_path, open_ids={"200"}, profile="Profile 1")["window"] == "200"
    assert brave.kept("claude-a", state=tmp_path, open_ids={"200"}) is None
    assert brave.kept("claude-a", state=tmp_path, open_ids={"200"}, profile="Default") is None
    assert (tmp_path / "claude-a.json").exists(), "a window kept in another profile is left for its own caller"
    brave.keep("claude-b", "300", 7, state=tmp_path)
    assert json.loads((tmp_path / "claude-b.json").read_text()) == {"window": "300", "yabai": 7}, \
        "a record without a profile is written as before"
    assert brave.kept("claude-b", state=tmp_path, open_ids={"300"}, profile="Profile 1") is None


def test_run_opens_its_window_in_the_profile_and_keeps_it_for_that_profile(monkeypatch, tmp_path):
    tab = FakeTab("about:blank", {"https://app.example.org/": "done"})
    _one_window(monkeypatch, tab)
    monkeypatch.setattr(brave, "profiles", lambda root=None: {"Default": "Person", "Profile 1": "Second"})
    asked = []
    monkeypatch.setattr(brave, "new_window", lambda app=brave.APP, profile=None, **k: asked.append(profile) or ("7", None))
    out = brave.run("https://app.example.org/", "1", keep_open=True, key="claude-a", state=tmp_path,
                    profile="Profile 1")
    assert out["result"] == "done" and asked == ["Profile 1"]
    assert json.loads((tmp_path / "claude-a.json").read_text())["profile"] == "Profile 1"
    again = brave.run("https://app.example.org/", "1", keep_open=True, key="claude-a", state=tmp_path,
                      profile="Profile 1")
    assert again["reused"] and asked == ["Profile 1"], "the same profile's next run reuses its window"


def test_run_refuses_a_missing_profile_and_a_profile_with_a_window_before_opening_anything(monkeypatch, tmp_path):
    monkeypatch.setattr(brave, "profiles", lambda root=None: {"Default": "Person"})
    monkeypatch.setattr(brave, "new_window", lambda *a, **k: pytest.fail("nothing is opened"))
    monkeypatch.setattr(brave, "blocked_by", lambda: None)
    with pytest.raises(ValueError, match="no profile 'Profile 1'"):
        brave.run("https://app.example.org/", "1", profile="Profile 1", state=tmp_path)
    with pytest.raises(ValueError, match="pass one or the other"):
        brave.run("https://app.example.org/", "1", profile="Default", window="7", state=tmp_path)


def test_the_cli_lists_profiles_and_passes_a_profile_to_run(monkeypatch, tmp_path, capsys):
    root = _local_state(tmp_path / "b", {"Default": {"name": "Person"}, "Profile 1": {"name": "Second"}})
    assert brave.main(["profiles", "--app-root", str(root)]) == 0
    assert capsys.readouterr().out.splitlines() == ["Default\tPerson", "Profile 1\tSecond"]
    assert brave.main(["profiles", "--app-root", str(tmp_path / "missing")]) == 2
    seen = {}
    monkeypatch.setattr(brave, "run", lambda url, code, **k: seen.update(k) or {"result": "ok", "window": "7",
                                                                               "yabai": None})
    js = tmp_path / "a.js"
    js.write_text("1")
    assert brave.main(["https://app.example.org/", str(js), "--profile", "Profile 2", "--new-profile"]) == 0
    assert seen["profile"] == "Profile 2" and seen["new_profile"] is True
    assert brave.main(["https://app.example.org/", str(js)]) == 0
    assert seen["profile"] is None and seen["new_profile"] is False


# --- a profile whose scripting is off is said so at once, never waited out ---

OFF = ('36:112: execution error: Brave Browser got an error: Executing JavaScript through AppleScript is turned '
       'off. To turn it on, from the menu bar, go to View > Developer > Allow JavaScript from Apple Events. (12)')


def _scripting_off(monkeypatch):
    calls = []

    def osa(script, *a, **k):
        calls.append(script)
        if "execute" in script and "javascript" in script:
            return (1, OFF)
        if "get id of every window" in script:
            return (0, "7")
        return (0, "")
    monkeypatch.setattr(brave, "osa", osa)
    monkeypatch.setattr(brave.time, "sleep", lambda s: pytest.fail("a refusal that cannot change is not waited on"))
    monkeypatch.setattr(brave, "blocked_by", lambda: None)
    return calls


def test_the_browsers_scripting_refusal_is_its_own_error_naming_the_setting(monkeypatch):
    _scripting_off(monkeypatch)
    with pytest.raises(brave.ScriptingOff, match="Allow JavaScript from Apple Events.*each profile"):
        brave.js_in("7", "1")
    assert issubclass(brave.ScriptingOff, RuntimeError), "callers that catch RuntimeError still see it"


def test_an_other_script_error_is_still_a_plain_runtime_error(monkeypatch):
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (1, "execution error: Brave Browser got an error: x is not defined"))
    with pytest.raises(RuntimeError) as got:
        brave.js_in("7", "x")
    assert not isinstance(got.value, brave.ScriptingOff)


def test_reading_a_windows_address_does_not_hide_the_refusal_as_unreadable(monkeypatch):
    _scripting_off(monkeypatch)
    with pytest.raises(brave.ScriptingOff):
        brave.address("7")


def test_run_stops_at_the_first_refusal_instead_of_waiting_out_its_timeout(monkeypatch, tmp_path):
    calls = _scripting_off(monkeypatch)
    with pytest.raises(brave.ScriptingOff):
        brave.run("https://app.example.org/", "1", window="7", timeout=40, state=tmp_path)
    assert sum("javascript" in c for c in calls) == 1, "one script call, and no retry"
    with pytest.raises(brave.ScriptingOff):
        brave.run("-", "1", window="7", timeout=40, state=tmp_path)


# --- a window is closed tab by tab, and a start never stops at the profile picker ---

def _window_with_tabs(monkeypatch, tab_ids, *, gone=True):
    said = []

    def osa(script, *a, **k):
        said.append(script)
        if "get id of tabs of" in script:
            return (0, ", ".join(tab_ids))
        if "get id of every window" in script:
            return (0, "8" if gone else "7, 8")
        return (0, "")
    monkeypatch.setattr(brave, "osa", osa)
    return said


def test_a_window_of_several_tabs_is_closed_tab_by_tab_and_then_as_a_window(monkeypatch):
    # closing a window of several tabs can raise "Close all tabs?", which keeps the window, and closing
    # the tabs under that question ended the whole browser
    said = _window_with_tabs(monkeypatch, ["11", "12", "13"])
    assert brave.close_window("7") is True
    closes = [s for s in said if "close" in s]
    assert closes == [f'tell application "{brave.APP}" to close (tab id 12 of window id 7)',
                      f'tell application "{brave.APP}" to close (tab id 13 of window id 7)',
                      f'tell application "{brave.APP}" to close (first window whose id is 7)']


def test_a_window_still_listed_after_its_close_is_said_and_never_closed_again(monkeypatch):
    said = _window_with_tabs(monkeypatch, ["11"], gone=False)
    assert brave.close_window("7") is False
    assert sum("close" in s for s in said) == 1, "one tab: only the window is closed, and only once"
    monkeypatch.setattr(brave, "osa", lambda script, *a, **k: (1, "") if "every window" in script else (0, ""))
    assert brave.close_window("7") is None, "windows that could not be read are unknown, not closed"
    assert brave.close_window("not-an-id") is False


def test_run_closes_its_own_window_tab_by_tab(monkeypatch, tmp_path):
    tab = FakeTab("https://app.example.org/", {"https://app.example.org/": "done"})
    closed = _closing(monkeypatch, tab)
    inner, every = brave.osa, []

    def osa(script, *a, **k):
        if "close" in script:
            every.append(script)
        if "get id of tabs of" in script:
            return (0, "21, 22")
        return inner(script, *a, **k)
    monkeypatch.setattr(brave, "osa", osa)
    brave.keep("claude-a", "7", None, state=tmp_path)
    brave.run("-", "1", window="7", state=tmp_path)
    assert every == [f'tell application "{brave.APP}" to close (tab id 22 of window id 7)',
                     f'tell application "{brave.APP}" to close (first window whose id is 7)']
    assert closed == every[1:]


def test_a_start_names_a_profile_only_when_the_browser_would_show_its_picker(tmp_path):
    def state(cache, active=None, last=None):
        root = tmp_path / str(len(list(tmp_path.iterdir())))
        prof = {"info_cache": {k: {"name": k} for k in cache}}
        if active is not None:
            prof["last_active_profiles"] = active
        if last:
            prof["last_used"] = last
        root.mkdir()
        (root / "Local State").write_text(json.dumps({"profile": prof}))
        return root

    assert brave.startup_profile(state(["Default"], [])) is None, "one profile: no picker"
    assert brave.startup_profile(state(["Default", "Profile 1"], ["Profile 1"])) is None, "its last profiles reopen"
    assert brave.startup_profile(state(["Default", "Profile 1"], [], "Profile 1")) == "Default"
    assert brave.startup_profile(state(["Default", "Profile 1"], None, "Profile 1")) == "Default"
    assert brave.startup_profile(state(["Profile 1", "Profile 2"], [], "Profile 2")) == "Profile 2"
    assert brave.startup_profile(tmp_path / "missing") is None


def test_opening_passes_the_profile_that_avoids_the_picker(monkeypatch, tmp_path):
    (tmp_path / "Local State").write_text(json.dumps({"profile": {
        "info_cache": {"Default": {}, "Profile 1": {}}, "last_active_profiles": [], "last_used": "Profile 1"}}))
    ran = []
    monkeypatch.setattr(brave.subprocess, "run", lambda args, **k: ran.append(args) or subprocess.CompletedProcess(args, 0))
    assert brave.Processes(root=tmp_path).open() is True
    assert ran == [["/usr/bin/open", "-a", brave.APP, "--args", "--restore-last-session", "--profile-directory=Default"]]
    (tmp_path / "Local State").write_text(json.dumps({"profile": {"info_cache": {"Default": {}}}}))
    brave.Processes(root=tmp_path).open()
    assert ran[-1] == ["/usr/bin/open", "-a", brave.APP, "--args", "--restore-last-session"]


def test_a_browser_that_answers_with_no_window_has_not_come_back(monkeypatch):
    # the profile picker answers a tab listing with no tabs, and a restart that read that as success
    # reported a browser back with every window still missing
    monkeypatch.setattr(brave, "list_tabs", lambda *a, **k: [])
    assert brave.Processes().answers() is False
    monkeypatch.setattr(brave, "list_tabs", lambda *a, **k: None)
    assert brave.Processes().answers() is False
    monkeypatch.setattr(brave, "list_tabs", lambda *a, **k: [{"window": "7", "tab": "1", "url": "about:blank", "title": ""}])
    assert brave.Processes().answers() is True
    p = FakeProcs(pids=(), answers_after=10**6)
    outcome, detail = brave.start(procs=p, answer_wait=6)
    assert outcome == "failure" and "showed no window" in detail["message"] and "profile picker" in detail["message"]


def _maker(start, *, name_holds=True, blank=("900",)):
    """A stand-in browser: its window ids, the names it holds, what was closed and named."""
    b = {"ids": set(start), "names": {}, "closed": [], "set": []}
    b["seams"] = {
        "ids": lambda: set(b["ids"]), "yids": lambda: None, "step": 0.01, "wait": 0.05,
        "named": lambda w: b["names"].get(w, ""),
        "set_name": lambda w, n: b["set"].append((w, n)) or (b["names"].__setitem__(w, n) if name_holds else None),
        "blank": lambda w: w in blank,
        "close": lambda w: b["closed"].append(w) or b["ids"].discard(w)}
    return b


def test_a_named_window_is_made_and_named_in_one_call_and_given_back():
    b = _maker({"100"})

    def make():
        b["ids"].add("700")
        b["names"]["700"] = "parked sites"
        return "700"
    assert brave.new_window(make=make, name="parked sites", **b["seams"]) == ("700", None)
    assert b["closed"] == [] and b["set"] == []
    script = brave._make_script("Brave Browser", 'parked "x"')
    assert 'set w to make new window\n  set given name of w to "parked \\"x\\""\n  return id of w' in script


def test_a_window_whose_name_did_not_hold_is_named_again_or_closed():
    b = _maker({"100"})
    assert brave.new_window(make=lambda: b["ids"].add("700") or "700", name="parked sites", **b["seams"]) == (
        "700", None)                                    # set once more, and it held
    assert b["set"] == [("700", "parked sites")] and b["closed"] == []
    b = _maker({"100"}, name_holds=False)
    assert brave.new_window(make=lambda: b["ids"].add("700") or "700", name="parked sites", **b["seams"]) == (
        None, None)
    assert b["closed"] == ["700"], "a window that cannot be named is closed, never left for a second copy"


def test_a_made_window_whose_id_never_came_back_is_closed_not_left():
    b = _maker({"100"})
    assert brave.new_window(make=lambda: b["ids"].update({"900", "901"}), **b["seams"]) == (None, None)
    assert b["closed"] == ["900"], "the blank new window is closed and the other new window is left alone"
    b = _maker({"100"})
    assert brave.new_window(make=lambda: None, **b["seams"]) == (None, None) and b["closed"] == []


def test_nothing_is_closed_when_the_windows_before_could_not_be_listed():
    b = _maker({"100"})
    seams = {**b["seams"], "ids": lambda: None}
    assert brave.new_window(make=lambda: b["ids"].add("900"), **seams) == (None, None)
    assert b["closed"] == [], "without the list before, no window is known to be new"


def test_only_blank_reads_every_tab_and_takes_an_unread_window_for_not_blank(monkeypatch):
    rows = {"1": "1\t11\tchrome://newtab/\tNew Tab\n1\t12\tabout:blank\t\n",
            "2": "2\t21\tchrome://newtab/\tNew Tab\n2\t22\thttps://example.org/\tx\n", "3": ""}
    monkeypatch.setattr(brave, "osa", lambda script, *a, **k: (0, rows["1" if "id 1}" in script else
                                                                    "2" if "id 2}" in script else "3"]))
    assert brave.only_blank("1") is True
    assert brave.only_blank("2") is False and brave.only_blank("3") is False
    monkeypatch.setattr(brave, "osa", lambda *a, **k: (-1, ""))
    assert brave.only_blank("1") is False
