"""compose: one message typed once, read back exactly, sent once."""
import json
import shutil
import subprocess

import pytest

from claude_human import brave, compose

SPEC = {"box": "#box", "send": "#send", "addressee": "document.title", "sent": "window.done"}


class Page:
    """Stands in for run_in_tab: answers each script the way a page would, and records the scripts."""

    def __init__(self, typed=None, addressee="Ada Example", box_after=None, sent="true"):
        self.typed, self.addressee, self.sent = typed, addressee, sent
        self.box_after = box_after
        self.scripts = []

    def __call__(self, part, code, **kw):
        self.scripts.append(code)
        if "insertText" in code:
            want = json.loads(code.split("want=", 1)[1].split(";", 1)[0])
            typed = want if self.typed is None else self.typed
            return {"result": json.dumps({"typed": typed, "addressee": self.addressee})}
        if "s.click()" in code:
            return {"result": json.dumps({"clicked": True})}
        if "cleared" in code:
            return {"result": "cleared"}
        return {"result": self.sent}


def test_stage_returns_what_the_page_shows():
    page = Page()
    got = compose.stage("chat.example.org", SPEC, "Hello there", run=page)
    assert got.addressee == "Ada Example" and got.text == "Hello there"
    assert len(page.scripts) == 1


def test_a_box_that_reads_back_a_blank_line_is_refused_not_sent():
    page = Page(typed="\n")
    with pytest.raises(compose.Mismatch):
        compose.stage("chat.example.org", SPEC, "Hello there", run=page)
    assert "cleared" in page.scripts[-1]


def test_any_difference_is_refused_not_only_emptiness():
    with pytest.raises(compose.Mismatch):
        compose.stage("x", SPEC, "Hello there", run=Page(typed="Hello ther"))


def test_a_page_with_no_addressee_is_refused():
    with pytest.raises(compose.Mismatch):
        compose.stage("x", SPEC, "Hello", run=Page(addressee=" "))


def test_a_box_that_already_holds_text_is_refused_before_typing():
    def run(part, code, **kw):
        return {"result": json.dumps({"error": "box not empty", "typed": "Hello"})}
    with pytest.raises(compose.AlreadyStaged):
        compose.stage("x", SPEC, "Hello", run=run)


def test_empty_text_and_a_missing_key_are_refused_before_any_script():
    page = Page()
    with pytest.raises(ValueError):
        compose.stage("x", SPEC, "  ", run=page)
    with pytest.raises(ValueError):
        compose.stage("x", {"box": "#b"}, "Hi", run=page)
    assert page.scripts == []


def test_submit_presses_send_once_and_never_twice():
    page = Page()
    staged = compose.stage("x", SPEC, "Hello", run=page)
    assert compose.submit("x", SPEC, staged, run=page) is True
    with pytest.raises(compose.AlreadyStaged):
        compose.submit("x", SPEC, staged, run=page)
    assert sum("s.click()" in s for s in page.scripts) == 1


def test_a_failed_submit_still_counts_as_submitted():
    staged = compose.Staged("Ada Example", "Hello")

    def boom(part, code, **kw):
        raise RuntimeError("the tab went away")
    with pytest.raises(RuntimeError):
        compose.submit("x", SPEC, staged, run=boom)
    with pytest.raises(compose.AlreadyStaged):
        compose.submit("x", SPEC, staged, run=Page())


def test_submit_refuses_when_the_page_changed():
    def run(part, code, **kw):
        return {"result": json.dumps({"error": "changed", "typed": "Hello", "addressee": "Someone Else"})}
    with pytest.raises(compose.Mismatch, match="Someone Else"):
        compose.submit("x", SPEC, compose.Staged("Ada Example", "Hello"), run=run)


def test_the_submit_script_compares_inside_the_page_and_holds_both_values():
    code = compose.submit_script(SPEC, compose.Staged("Ada \"A\" Example", "Hi\nthere"))
    assert 'now!==want||to!==who' in code and code.index("now!==want") < code.index("s.click()")
    assert json.dumps("Ada \"A\" Example") in code and json.dumps("Hi\nthere") in code


def test_confirm_answers_true_false_and_unknown():
    assert compose.confirm("x", SPEC, run=lambda p, c, **k: {"result": "true"}) is True
    assert compose.confirm("x", SPEC, run=lambda p, c, **k: {"result": "false"}) is False
    assert compose.confirm("x", SPEC, run=lambda p, c, **k: {"result": ""}) is None

    def gone(p, c, **k):
        raise LookupError("no tab")
    assert compose.confirm("x", SPEC, run=gone) is None


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to parse the page scripts")
def test_the_page_scripts_parse_as_async_function_bodies(tmp_path):
    staged = compose.Staged("Ada", "Hi")
    for code in (compose.stage_script(SPEC, "Hi"), compose.clear_script(SPEC), compose.submit_script(SPEC, staged)):
        f = tmp_path / "s.js"
        f.write_text("new (async function(){}).constructor(" + json.dumps(code) + ");")
        r = subprocess.run(["node", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, r.stderr


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page scripts")
@pytest.mark.parametrize("tag", ["TEXTAREA", "INPUT", "MESSAGE-BOX"])
def test_a_box_inside_a_web_component_tells_the_component_of_the_text_and_of_the_clearing(tag):
    # node knows no shadow root, so this page passes an event on only when it is composed, as a browser does.
    # MESSAGE-BOX is a custom element with a `value` of its own, which the setter of an input refuses.
    page = """
    global.Event = class { constructor(t, o) { this.type = t; Object.assign(this, o); } };
    const own = () => { const p = {}; Object.defineProperty(p, 'value', {get() { return this.v; },
      set(x) { if (Object.getPrototypeOf(this) !== p) throw new TypeError('Illegal invocation'); this.v = x; }}); return p; };
    for (const n of ['HTMLInputElement', 'HTMLTextAreaElement', 'HTMLSelectElement']) global[n] = {prototype: own()};
    const proto = {INPUT: HTMLInputElement.prototype, TEXTAREA: HTMLTextAreaElement.prototype}[TAG] || own();
    const outside = [];
    const box = Object.create(proto, {tagName: {value: TAG}, v: {value: '', writable: true}, focus: {value() {}},
      dispatchEvent: {value(e) { if (e.bubbles && e.composed) outside.push(e.type + ':' + this.v); }}});
    global.document = {title: 'Ada', querySelector: () => box};
    const run = code => new (async function(){}).constructor(code)();
    run(STAGE).then(async staged => { await run(CLEAR); console.log(JSON.stringify({staged: JSON.parse(staged), left: box.v, outside})); });
    """
    for name, value in (("[TAG]", f"[{json.dumps(tag)}]"), ("{value: TAG}", f"{{value: {json.dumps(tag)}}}"),
                        ("run(STAGE)", f"run({json.dumps(compose.stage_script(SPEC, 'Hi'))})"),
                        ("run(CLEAR)", f"run({json.dumps(compose.clear_script(SPEC))})")):
        assert name in page
        page = page.replace(name, value)
    r = subprocess.run(["node", "-e", page], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"staged": {"typed": "Hi", "addressee": "Ada"}, "left": "", "outside": ["input:Hi", "input:"]}


def test_a_send_button_may_be_named_by_an_expression_and_one_of_the_two_is_needed():
    spec = {k: v for k, v in SPEC.items() if k != "send"}
    with pytest.raises(ValueError, match="send"):
        compose.stage("x", spec, "Hi", run=Page())
    assert compose.stage("x", {**spec, "send_js": "find()"}, "Hi", run=Page()).text == "Hi"


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page scripts")
@pytest.mark.parametrize("spec, button, want", [
    ({"send": "#send"}, {}, {"clicked": True}),
    ({"send_js": "document.byWords('Send')"}, {}, {"clicked": True}),
    ({"send_js": "document.byWords('Post')"}, {}, {"error": "no box or send button"}),
    ({"send": "#send"}, {"disabled": True}, {"error": "the send button is switched off"}),
    ({"send_js": "document.byWords('Send')"}, {"aria": "true"}, {"error": "the send button is switched off"}),
    ({"send_js": "document.byWords('Send')"}, {"aria": "false"}, {"clicked": True}),
])
def test_only_a_button_that_is_there_and_on_is_pressed(spec, button, want):
    page = """
    const b = BUTTON; let pressed = 0;
    const send = {disabled: !!b.disabled, getAttribute: k => (k === 'aria-disabled' && b.aria) || null, click() { pressed++; }};
    global.document = {title: 'Ada', querySelector: s => ({'#box': {value: 'Hi'}, '#send': send})[s] || null,
      byWords: w => (w === 'Send' ? send : null)};
    new (async function(){}).constructor(CODE)().then(r => console.log(JSON.stringify({r: JSON.parse(r), pressed})));
    """
    full = {**{k: v for k, v in SPEC.items() if k != "send"}, **spec}
    code = compose.submit_script(full, compose.Staged("Ada", "Hi"))
    r = subprocess.run(["node", "-e", page.replace("BUTTON", json.dumps(button)).replace("CODE", json.dumps(code))],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"r": want, "pressed": 1 if want.get("clicked") else 0}


@pytest.mark.parametrize("answer", [TimeoutError("no answer"), RuntimeError("the page was replaced"), {"result": ""},
                                    {"result": "[]"}])
def test_a_submit_whose_answer_is_lost_is_unsure_and_never_called_not_sent(answer):
    # the click and the answer are one script, so an answer that did not come back says nothing of the click
    def run(part, code, **kw):
        if isinstance(answer, Exception):
            raise answer
        return answer
    with pytest.raises(compose.Unsure, match="may have been pressed"):
        compose.submit("x", SPEC, compose.Staged("Ada Example", "Hello"), run=run)


@pytest.mark.parametrize("answer", [LookupError("0 open tabs"), brave.Refused("a payment page"),
                                    {"result": '{"error": "no box or send button"}'}])
def test_a_submit_that_never_pressed_says_so(answer):
    def run(part, code, **kw):
        if isinstance(answer, Exception):
            raise answer
        return answer
    with pytest.raises((LookupError, brave.Refused, RuntimeError)) as e:
        compose.submit("x", SPEC, compose.Staged("Ada Example", "Hello"), run=run)
    assert not isinstance(e.value, compose.Unsure)
