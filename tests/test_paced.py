"""Reading many pages slowly: the waits, the retries, and going on after a stop. No browser is used."""
import json
import shutil
import subprocess

import pytest

from claude_human import brave, paced


class Site:
    """A browser and a clock. `answers` maps an address to the statuses it gives, one per load."""

    def __init__(self, answers=None, fail=()):
        self.answers = {u: list(s) for u, s in (answers or {}).items()}
        self.fail, self.t, self.loads, self.slept, self.closed, self.windows = set(fail), 0.0, [], [], [], []
        self.at = None

    def run(self, url, code, *, timeout, keep_open, window, app):
        assert keep_open is True, "a run without it would close the window after one page"
        self.windows.append(window)
        if url != "-":
            self.at = url
            self.loads.append((url, self.t))
            left = self.answers.get(url) or [200]
            status = left.pop(0) if len(left) > 1 else left[0]
            if status == "none":
                raise TimeoutError("no answer")
            assert code == paced.STATUS_JS
            return {"result": str(status), "window": "7"}
        if self.at in self.fail:
            raise RuntimeError("TypeError: x is null")
        return {"result": f"read {self.at}", "window": "7"}

    def sleep(self, s):
        self.slept.append(s)
        self.t += s

    def read(self, urls, **k):
        return paced.read(urls, "code", run=self.run, sleep=self.sleep, clock=lambda: self.t,
                          close=lambda w, app: self.closed.append(w), **k)


def test_pages_are_read_in_one_window_at_a_pace_and_the_window_is_closed():
    s = Site()
    rows = list(s.read(["a", "b", "c"], pace=5))
    assert [r["result"] for r in rows] == ["read a", "read b", "read c"]
    assert [t for _, t in s.loads] == [0, 5, 10]
    assert s.windows[0] is None and set(s.windows[1:]) == {"7"} and s.closed == ["7"]


@pytest.mark.parametrize("refusal", [429, 503, -1, "none"])
def test_a_refused_page_is_asked_for_again_later_each_time(refusal):
    s = Site({"a": [refusal, refusal, 200]})
    said = []
    rows = list(s.read(["a"], pace=5, back_off=60, say=said.append))
    assert rows == [{"url": "a", "status": 200, "result": "read a"}]
    assert s.slept == [60, 120] and len(said) == 2


def test_a_site_that_goes_on_refusing_stops_the_reading_and_keeps_what_was_read():
    s = Site({"b": [429]})
    got = []
    with pytest.raises(paced.Stopped, match="b was refused 3 times"):
        for row in s.read(["a", "b", "c"], tries=3):
            got.append(row["url"])
    assert got == ["a"] and [u for u, _ in s.loads] == ["a", "b", "b", "b"] and s.closed == ["7"]


@pytest.mark.parametrize("status", [404, 0, 500])
def test_any_other_answer_is_the_pages_own(status):
    s = Site({"a": [status]})
    assert list(s.read(["a"]))[0]["status"] == status and s.slept == []


def test_a_script_that_fails_on_one_page_does_not_end_the_reading():
    s = Site(fail={"a"})
    rows = list(s.read(["a", "b"]))
    assert "x is null" in rows[0]["error"] and rows[1]["result"] == "read b"


def test_a_prompt_that_holds_the_browser_ends_it_at_once():
    s = Site()

    def held(*a, **k):
        raise brave.Blocked("a prompt is open")
    s.run = held
    with pytest.raises(brave.Blocked):
        list(s.read(["a", "b"]))
    assert s.slept == []


def test_a_second_command_reads_only_what_has_no_answer_yet(tmp_path, monkeypatch, capsys):
    (tmp_path / "u").write_text("a\nb\n\nb\nc\nd\n")
    (tmp_path / "s.js").write_text("code")
    out = tmp_path / "o.jsonl"
    out.write_text('{"url": "a", "status": 200, "result": "x"}\n{"url": "b", "status": 200, "error": "y"}\n{"url": "c", "sta')
    asked = []
    monkeypatch.setattr(paced, "read", lambda urls, code, **k: asked.append((list(urls), k["pace"])) or
                        iter([{"url": u, "status": 200, "result": "é"} for u in urls]))
    argv = [str(tmp_path / "u"), str(tmp_path / "s.js"), str(out), "--pace", "9"]
    assert paced.main(argv) == 0
    assert asked == [(["b", "c", "d"], 9.0)]
    assert paced.answered(out) >= {"a", "c", "d", "b"}, "a line cut short does not swallow the next one"
    assert "é" in out.read_text(encoding="utf-8")
    assert paced.main(argv[:2]) == 2 and "usage" in capsys.readouterr().err


def test_the_status_script_reads_how_the_page_was_answered():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = ("const vm = require('vm'); const ask = (protocol, status) => vm.runInNewContext("
          + json.dumps(paced.STATUS_JS) + ", {location: {protocol}, performance: {getEntriesByType: () => "
          "status === null ? [] : [{responseStatus: status}]}});"
          "console.log(JSON.stringify([ask('https:', 429), ask('https:', null), ask('chrome-error:', 200)]))")
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    assert json.loads(out) == [429, 0, -1]
