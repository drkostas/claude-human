"""A list of steps in one kept tab (brave.run_steps), and the command that runs it."""
import json
import types

import pytest

from claude_human import brave

TAB = {"window": "20", "tab": "201", "url": "https://forms.example.org/apply", "title": "Apply"}


class Clock:
    def __init__(self):
        self.t = 1000.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Page:
    """A scripted tab. `answers` maps a script to its answer, `waits` maps a condition to the list
    of answers its successive checks give (the last one repeats), `then` maps a script to a function
    that changes the page when it runs, and `pay` is what the payment check says now."""

    def __init__(self, answers=None, waits=None, then=None):
        self.url = TAB["url"]
        self.answers, self.waits, self.then = answers or {}, waits or {}, then or {}
        self.pay, self.refused, self.text = "", "", "the page text"
        self.log, self.off, self.found = [], 0, 0

    def osa(self, script, timeout=30, *, env=None):
        if "__claude_guard_on = false" in script:
            self.off += 1
            self.log.append("off")
        return 0, "off"

    def js_in(self, window, code, app=None, **k):
        assert k.get("tab") == "201" and window == "20", (window, k)
        if code == "location.href":
            return self.url
        if code == brave.PAYMENT_PAGE_JS:
            self.log.append("pay")
            return self.pay
        if code.startswith(brave.GUARD_JS):
            self.log.append("guard")
            return "guarded"
        if code.startswith("String(window.__claude_refused"):
            return self.refused
        if "__PENDING__" in code:
            return "__PENDING__"
        if code == brave.SNAPSHOT_JS:
            return json.dumps({"url": self.url, "title": "Apply", "text": self.text})
        if code.startswith("!!("):
            cond = code[3:-1]
            self.log.append(("wait", cond))
            seq = self.waits[cond]
            return "true" if (seq.pop(0) if len(seq) > 1 else seq[0]) else "false"
        for script, answer in self.answers.items():
            if code == brave.scoped(script):
                self.log.append(("script", script))
                if script in self.then:
                    self.then[script](self)
                return answer
        raise AssertionError(f"unexpected script {code[:80]!r}")


def _setup(monkeypatch, page, blocked=None):
    clock = Clock()
    monkeypatch.setattr(brave, "time", types.SimpleNamespace(monotonic=clock.monotonic, sleep=clock.sleep))
    monkeypatch.setattr(brave, "osa", page.osa)
    monkeypatch.setattr(brave, "js_in", page.js_in)
    monkeypatch.setattr(brave, "blocked_by", lambda: blocked)

    def find(part, app=brave.APP, *, timeout=30):
        page.found += 1
        return dict(TAB)
    monkeypatch.setattr(brave, "find_tab", find)
    return clock


def test_steps_run_in_order_in_one_tab_and_wait_between_them(monkeypatch):
    page = Page({"click": "clicked", "read": "Cancel membership"}, {"dialog": [False, False, True]})
    _setup(monkeypatch, page)
    out = brave.run_steps("forms.example.org", [{"script": "click"}, {"wait": "dialog", "name": "the dialog"},
                                                {"script": "read"}])
    assert [r["result"] for r in out["results"]] == ["clicked", True, "Cancel membership"]
    assert out["stopped"] is None and out["tab"] == "201" and out["window"] == "20"
    assert [x for x in page.log if isinstance(x, tuple)] == [
        ("script", "click"), ("wait", "dialog"), ("wait", "dialog"), ("wait", "dialog"), ("script", "read")]
    assert page.found == 1, "the tab is chosen once"
    assert page.off == 1


def test_a_step_that_times_out_names_itself_what_it_waited_for_and_what_finished(monkeypatch):
    page = Page({"click": "clicked"}, {"the dialog is open": [False]})
    clock = _setup(monkeypatch, page)
    start = clock.t
    with pytest.raises(brave.StepTimeout) as e:
        brave.run_steps("forms.example.org", [{"script": "click"},
                                              {"wait": "the dialog is open", "name": "dialog", "timeout": 3}])
    err = e.value
    assert isinstance(err, TimeoutError)
    assert err.index == 1 and err.name == "dialog" and err.waiting_for == "the dialog is open"
    assert [r["result"] for r in err.done] == ["clicked"]
    assert err.page["url"] == TAB["url"]
    assert "step 1 (dialog)" in str(err) and "the dialog is open" in str(err) and "3 s" in str(err)
    assert clock.t - start < 4.5
    assert page.off == 1, "the guard is switched off after a failure too"


def test_the_whole_call_has_a_ceiling_over_every_step(monkeypatch):
    page = Page(waits={"never": [False]})
    clock = _setup(monkeypatch, page)
    start = clock.t
    with pytest.raises(brave.StepTimeout) as e:
        brave.run_steps("forms.example.org", [{"wait": "never"}], timeout=5, step_timeout=60)
    assert clock.t - start < 6.5
    assert "whole call" in str(e.value)


def test_the_list_stops_before_a_gate_and_shows_the_page(monkeypatch):
    page = Page({"open": "ok", "confirm": "SENT", "after": "x"}, {"ready": [True]})
    _setup(monkeypatch, page)
    out = brave.run_steps("forms.example.org", [
        {"script": "open"}, {"wait": "ready"},
        {"script": "confirm", "gate": True, "name": "send"}, {"script": "after"}])
    assert out["stopped"] == "gate" and out["gate"] == 2
    assert out["page"] == {"url": TAB["url"], "title": "Apply", "text": "the page text"}
    assert [r["result"] for r in out["results"]] == ["ok", True]
    assert ("script", "confirm") not in page.log and ("script", "after") not in page.log
    assert page.off == 1


def test_a_gate_may_say_what_to_show(monkeypatch):
    page = Page({"document.querySelector('dialog').innerText": "Cancel your plan?"})
    _setup(monkeypatch, page)
    out = brave.run_steps("forms.example.org", [
        {"gate": True, "show": "document.querySelector('dialog').innerText"}])
    assert out["shown"] == "Cancel your plan?" and out["stopped"] == "gate"


def test_an_irreversible_step_must_be_the_first_script_of_its_call(monkeypatch):
    page = Page({"click": "c", "send": "sent", "read": "r"}, {"ok": [True]})
    _setup(monkeypatch, page)
    with pytest.raises(ValueError, match="irreversible"):
        brave.run_steps("forms.example.org", [{"script": "click"}, {"script": "send", "irreversible": True}])
    assert page.log == [] and page.found == 0, "nothing ran and no tab was looked for"
    out = brave.run_steps("forms.example.org", [{"wait": "ok"}, {"script": "send", "irreversible": True},
                                                {"script": "read"}])
    assert [r["result"] for r in out["results"]] == [True, "sent", "r"]
    with pytest.raises(ValueError, match="gate"):
        brave.run_steps("forms.example.org", [{"script": "send", "irreversible": True, "gate": True}])


@pytest.mark.parametrize("steps", [
    [], "click", [{}], [{"script": "a", "wait": "b"}], [{"script": 3}], [{"script": "a", "bogus": 1}],
    [{"script": "a", "timeout": 0}], ["click"]])
def test_a_list_that_is_not_one_is_refused_before_anything_runs(monkeypatch, steps):
    page = Page()
    _setup(monkeypatch, page)
    with pytest.raises(ValueError):
        brave.run_steps("forms.example.org", steps)
    assert page.log == [] and page.found == 0


def test_a_payment_page_reached_mid_flow_refuses_the_next_step_and_keeps_what_finished(monkeypatch):
    def go_to_pay(p):
        p.url = "https://checkout.stripe.com/c/pay/x"
    page = Page({"click": "clicked", "fill": "filled"}, then={"click": go_to_pay})
    _setup(monkeypatch, page)
    with pytest.raises(brave.Refused) as e:
        brave.run_steps("forms.example.org", [{"script": "click"}, {"script": "fill", "name": "fill"}])
    assert brave.TAB_RULE in str(e.value) and "checkout.stripe.com" in str(e.value)
    assert e.value.index == 1 and [r["result"] for r in e.value.done] == ["clicked"]
    assert ("script", "fill") not in page.log
    assert page.off == 1


def test_a_payment_frame_shown_by_a_step_refuses_the_next_one(monkeypatch):
    page = Page({"a": "1", "b": "2"}, then={"a": lambda p: setattr(p, "pay", "the page holds a payment frame (js.stripe.com)")})
    _setup(monkeypatch, page)
    with pytest.raises(brave.Refused, match="payment frame"):
        brave.run_steps("forms.example.org", [{"script": "a"}, {"script": "b"}])
    assert ("script", "b") not in page.log
    assert page.log.count("pay") == 2 and page.log.count("guard") == 1


def test_the_guard_and_the_payment_check_run_before_every_step_wait_steps_included(monkeypatch):
    page = Page({"a": "1", "b": "2"}, {"w": [True]})
    _setup(monkeypatch, page)
    brave.run_steps("forms.example.org", [{"script": "a"}, {"wait": "w"}, {"script": "b"}])
    assert page.log == ["pay", "guard", ("script", "a"), "pay", "guard", ("wait", "w"),
                        "pay", "guard", ("script", "b"), "off"]


def test_a_write_to_a_password_input_in_a_step_stops_the_list(monkeypatch):
    said = brave.TAB_RULE + " (the script set the value of a password input)"
    page = Page({"fill": "x", "after": "y"}, then={"fill": lambda p: setattr(p, "refused", said)})
    _setup(monkeypatch, page)
    with pytest.raises(brave.Refused) as e:
        brave.run_steps("forms.example.org", [{"script": "fill"}, {"script": "after"}])
    assert str(e.value) == said and e.value.index == 0
    assert ("script", "after") not in page.log


def test_a_prompt_that_holds_the_browser_raises_before_anything(monkeypatch):
    page = Page({"a": "1"})
    _setup(monkeypatch, page, blocked="UserNotificationCenter")
    with pytest.raises(brave.Blocked):
        brave.run_steps("forms.example.org", [{"script": "a"}])
    assert page.log == [] and page.found == 0


def test_a_script_that_does_not_parse_says_which_step_and_keeps_the_earlier_answers(monkeypatch):
    page = Page({"ok": "fine", "1 +": brave.UNPARSED + "SyntaxError"})
    _setup(monkeypatch, page)
    with pytest.raises(ValueError, match="step 1") as e:
        brave.run_steps("forms.example.org", [{"script": "ok"}, {"script": "1 +"}])
    assert [r["result"] for r in e.value.done] == ["fine"]


def test_a_step_whose_page_moves_on_before_its_answer_names_itself_and_what_finished(monkeypatch):
    page = Page({"click": "clicked", "window.__claude_r": "1"})
    _setup(monkeypatch, page)
    js_in = page.js_in
    monkeypatch.setattr(brave, "js_in", lambda w, code, app=None, **k: brave.LEFT if "__PENDING__" in code else js_in(w, code, app, **k))
    with pytest.raises(brave.PageLeft) as e:
        brave.run_steps("forms.example.org", [{"script": "click"}, {"script": "window.__claude_r"}])
    assert e.value.index == 1 and [r["result"] for r in e.value.done] == ["clicked"]
    assert page.off == 1                                           # the guard is off again


def test_the_tab_url_command_takes_a_steps_file(monkeypatch, tmp_path, capsys):
    page = Page({"click": "clicked", "send": "SENT"}, {"ready": [True]})
    _setup(monkeypatch, page)
    (tmp_path / "send.js").write_text("send")
    f = tmp_path / "steps.json"
    f.write_text(json.dumps([{"script": "click"}, {"wait": "ready"},
                             {"file": "send.js", "gate": True, "name": "send"}]))
    assert brave.main(["--tab-url", "forms.example.org", "--steps", str(f)]) == 3
    out = json.loads(capsys.readouterr().out)
    assert out["stopped"] == "gate" and out["gate"] == 2 and out["page"]["title"] == "Apply"
    f.write_text(json.dumps([{"script": "click"}]))
    assert brave.main(["--tab-url", "forms.example.org", "--steps", str(f)]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["result"] == "clicked"


def test_the_tab_url_command_exit_codes_for_a_timeout_a_refusal_and_a_bad_file(monkeypatch, tmp_path, capsys):
    page = Page(waits={"never": [False]})
    _setup(monkeypatch, page)
    f = tmp_path / "steps.json"
    f.write_text(json.dumps([{"wait": "never", "timeout": 1}]))
    assert brave.main(["--tab-url", "forms.example.org", "--steps", str(f)]) == 1
    assert "step 0" in capsys.readouterr().err
    f.write_text("not json")
    assert brave.main(["--tab-url", "forms.example.org", "--steps", str(f)]) == 2
    f.write_text("[]")
    assert brave.main(["--tab-url", "forms.example.org", "--steps", str(f), "x.js"]) == 2
