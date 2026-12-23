"""Page-action steps (claude_human.page_actions): the scripts they build, run in node against a small
stand-in page, and run_actions' check of each answer."""
import json
import shutil
import subprocess

import pytest

from claude_human import brave, page_actions as pa

NODE = shutil.which("node")

#: a stand-in page: elements are plain objects, events are recorded, and the value property of an
#: element is a setter that only the prototype's own setter reaches (as a framework's wrapper would)
PAGE = r"""
const log = [];
class Ev { constructor(t, o) { this.type = t; Object.assign(this, o || {}); } }
global.Event = Ev; global.InputEvent = Ev; global.KeyboardEvent = Ev;
function proto(name) {
  const p = {}; let hidden = new WeakMap();
  Object.defineProperty(p, 'value', {get() { return hidden.get(this) || ''; },
    set(v) { hidden.set(this, v); log.push(name + '.set:' + v); }});
  return p;
}
global.HTMLInputElement = function() {}; HTMLInputElement.prototype = proto('input');
global.HTMLTextAreaElement = function() {}; HTMLTextAreaElement.prototype = proto('textarea');
global.HTMLSelectElement = function() {}; HTMLSelectElement.prototype = proto('select');
function el(Cls, tag, extra) {
  const e = Object.create(Cls.prototype);
  Object.assign(e, {tagName: tag, textContent: '', checked: false, attrs: {},
    getBoundingClientRect() { return {width: this.shown === false ? 0 : 10, height: 10}; },
    getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; },
    focus() { log.push('focus'); }, blur() { log.push('blur'); },
    click() { log.push('click:' + (this.id || this.textContent)); },
    dispatchEvent(ev) { log.push('ev:' + ev.type + (ev.inputType ? ':' + ev.inputType : '')); }}, extra);
  return e;
}
const things = {
  '#name': [el(HTMLInputElement, 'INPUT', {id: 'name'})],
  '#bio': [el(HTMLTextAreaElement, 'TEXTAREA', {id: 'bio'})],
  '#country': [el(HTMLSelectElement, 'SELECT', {id: 'country'})],
  '#full': [el(HTMLInputElement, 'INPUT', {id: 'full'})],
  '.twice': [el(HTMLInputElement, 'INPUT', {id: 'hidden', shown: false}), el(HTMLInputElement, 'INPUT', {id: 'seen'})],
  '#pw': [el(HTMLInputElement, 'INPUT', {id: 'pw', attrs: {type: 'Password'}})],
  '#cc': [el(HTMLInputElement, 'INPUT', {id: 'cc', attrs: {autocomplete: 'cc-number'}})],
  '#csc': [el(HTMLInputElement, 'INPUT', {id: 'csc', attrs: {autocomplete: 'section-x cc-csc'}})],
  '#exp': [el(HTMLInputElement, 'INPUT', {id: 'exp', attrs: {autocomplete: 'cc-exp'}})],
  '#near': [el(HTMLInputElement, 'INPUT', {id: 'near', attrs: {type: 'text', autocomplete: 'username'}})],
  '#box': [el(HTMLInputElement, 'INPUT', {id: 'box'})],
  '#ticked': [el(HTMLInputElement, 'INPUT', {id: 'ticked', checked: true})],
  '#title': [el(HTMLInputElement, 'DIV', {id: 'title', textContent: '  Hello  '})],
  '#opener': [el(HTMLInputElement, 'DIV', {id: 'opener'})],
  [pa_clickable]: [el(HTMLInputElement, 'BUTTON', {textContent: ' Next step ', shown: false}),
                   el(HTMLInputElement, 'BUTTON', {textContent: 'Next'}),
                   el(HTMLInputElement, 'A', {textContent: 'Cancel'})],
  '[role=option]': [el(HTMLInputElement, 'DIV', {textContent: 'Germany'}), el(HTMLInputElement, 'DIV', {textContent: 'Greece'})],
};
things['#full'][0].value = 'already'; log.length = 0;
global.document = {querySelector: s => (things[s] || [])[0] || null, querySelectorAll: s => things[s] || []};
const out = eval(SCRIPT);
console.log(JSON.stringify({out, log}));
"""


def run_js(script: str) -> dict:
    prog = PAGE.replace("pa_clickable", json.dumps(pa.CLICKABLE)).replace("SCRIPT", json.dumps(script))
    r = subprocess.run([NODE, "-e", prog], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")


@needs_node
def test_fill_uses_the_native_setter_for_each_kind_and_sends_events():
    for sel, kind in (("#name", "input"), ("#bio", "textarea"), ("#country", "select")):
        got = run_js(pa.fill(sel, "v1")["script"])
        assert got["out"] == "filled"
        assert f"{kind}.set:v1" in got["log"]
        assert got["log"][-2:] == ["ev:input", "ev:change"]


@needs_node
def test_fill_empty_only_keeps_a_field_that_has_text_and_fills_an_empty_one():
    assert run_js(pa.fill("#full", "x", empty_only=True)["script"]) == {"out": "kept", "log": []}
    assert run_js(pa.fill("#name", "x", empty_only=True)["script"])["out"] == "filled"


@needs_node
def test_fill_visible_only_takes_the_first_one_with_a_size():
    got = run_js(pa.fill(".twice", "p", visible_only=True)["script"])
    assert got["out"] == "filled" and "input.set:p" in got["log"]
    plain = run_js(pa.fill(".twice", "p")["script"])
    assert plain["out"] == "filled"


@needs_node
def test_fill_options_send_a_real_input_event_keyup_and_blur():
    got = run_js(pa.fill("#name", "abc", insert_text=True, keyup=True, blur=True)["script"])
    assert "ev:input:insertText" in got["log"]
    assert got["log"][-3:] == ["ev:keyup", "ev:blur", "blur"]


SECRET = "-".join(["value", "for", "refusal", "check"])


@needs_node
def test_fill_refuses_a_password_and_each_card_field_before_writing_anything():
    for sel in ("#pw", "#cc", "#csc", "#exp"):
        for step in (pa.fill(sel, SECRET), pa.fill(sel, SECRET, insert_text=True, keyup=True, blur=True),
                     pa.press_enter(sel, SECRET)):
            got = run_js(step["script"])
            assert got == {"out": "refused", "log": []}, (sel, got)
            assert SECRET not in json.dumps(got)
            assert not step.accepts(got["out"])


@needs_node
def test_an_ordinary_text_input_beside_them_is_still_filled():
    got = run_js(pa.fill("#near", "ada")["script"])
    assert got["out"] == "filled" and "input.set:ada" in got["log"]
    assert run_js(pa.press_enter("#near", "ada")["script"])["out"] == "entered"


@needs_node
def test_a_value_is_data_not_code():
    nasty = "'); throw new Error('x'); ('"
    got = run_js(pa.fill("#name", nasty)["script"])
    assert got["out"] == "filled" and f"input.set:{nasty}" in got["log"]


@needs_node
def test_missing_element_answers_missing():
    for step in (pa.fill("#nope", "x"), pa.click("#nope"), pa.press_enter("#nope"), pa.check("#nope"),
                 pa.read_text("#nope"), pa.pick_option("#nope", "Greece")):
        assert run_js(step["script"])["out"] == "missing"


@needs_node
def test_click_text_prefers_a_visible_match_and_ignores_case():
    got = run_js(pa.click_text("NEXT")["script"])
    assert got == {"out": "clicked", "log": ["click:Next"]}
    assert run_js(pa.click_text("Next step")["script"])["log"] == ["click: Next step "]
    assert run_js(pa.click_text("next", exact=True)["script"])["log"] == ["click:Next"]
    assert run_js(pa.click_text("Delete")["script"])["out"] == "missing"


@needs_node
def test_pick_option_clicks_the_opener_then_the_option_by_its_words():
    got = run_js(pa.pick_option("#opener", "greece")["script"])
    assert got == {"out": "picked", "log": ["click:opener", "click:Greece"]}
    assert run_js(pa.pick_option("#opener", "Spain")["script"])["out"] == "no-option"


@needs_node
def test_press_enter_sends_the_three_key_events_after_the_value():
    got = run_js(pa.press_enter("#name", "a@b.org")["script"])
    assert got["out"] == "entered"
    assert got["log"] == ["input.set:a@b.org", "ev:input", "focus", "ev:keydown", "ev:keypress", "ev:keyup"]


@needs_node
def test_check_clicks_only_an_unticked_box_and_read_text_trims():
    assert run_js(pa.check("#box")["script"]) == {"out": "checked", "log": ["click:box"]}
    assert run_js(pa.check("#ticked")["script"]) == {"out": "checked", "log": []}
    assert run_js(pa.read_text("#title")["script"])["out"] == "Hello"


def test_steps_are_run_steps_steps():
    steps = [pa.wait("!!document.body", name="loaded"), pa.fill("#a", "b", name="a", timeout=5),
             pa.click_text("Go"), pa.read_text("h1")]
    assert brave._check_steps(steps)
    assert steps[1]["name"] == "a" and steps[1]["timeout"] == 5


def _fake_run_steps(answers, ran):
    def run_steps(part, steps, accept=None, **k):
        done = []
        for i, s in enumerate(steps):
            ran.append(i)
            r = answers[i]
            if accept:
                accept(i, s, r, list(done))
            done.append({"index": i, "name": s.get("name", ""), "kind": "script", "result": r})
        return {"results": done, "stopped": None}
    return run_steps


def test_run_actions_stops_at_the_first_answer_that_is_not_accepted(monkeypatch):
    ran = []
    monkeypatch.setattr(brave, "run_steps", _fake_run_steps(["filled", "missing", "clicked"], ran))
    steps = [pa.fill("#a", "1", name="first"), pa.fill("#b", "2", name="second"), pa.click_text("Go")]
    with pytest.raises(pa.ActionFailed) as e:
        pa.run_actions("example.org", steps)
    assert ran == [0, 1] and e.value.index == 1 and e.value.name == "second"
    assert e.value.answered == "missing" and e.value.wanted == ["filled"]
    assert [d["result"] for d in e.value.done] == ["filled"]


def test_run_actions_passes_when_every_answer_is_wanted(monkeypatch):
    ran = []
    monkeypatch.setattr(brave, "run_steps", _fake_run_steps(["kept", "Hello", "anything"], ran))
    steps = [pa.fill("#a", "1", empty_only=True), pa.read_text("h1"), {"script": "1"}]
    assert pa.run_actions("example.org", steps)["stopped"] is None and ran == [0, 1, 2]


def test_run_actions_refuses_a_read_that_found_nothing(monkeypatch):
    monkeypatch.setattr(brave, "run_steps", _fake_run_steps(["missing"], []))
    with pytest.raises(pa.ActionFailed):
        pa.run_actions("example.org", [pa.read_text("h1")])


def test_run_steps_calls_accept_after_each_step_and_a_raise_stops_it(monkeypatch):
    seen = []

    class Boom(Exception):
        pass

    def accept(i, step, result, done):
        seen.append((i, result, len(done)))
        if i == 1:
            raise Boom

    from test_brave_steps import Clock, Page, TAB
    page = Page(answers={"one": "1", "two": "2", "three": "3"})
    clock = Clock()
    for name, val in (("find_tab", lambda *a, **k: dict(TAB)), ("js_in", page.js_in), ("osa", page.osa)):
        monkeypatch.setattr(brave, name, val)
    monkeypatch.setattr(brave.time, "monotonic", clock.monotonic)
    monkeypatch.setattr(brave.time, "sleep", clock.sleep)
    with pytest.raises(Boom):
        brave.run_steps("forms", [{"script": "one"}, {"script": "two"}, {"script": "three"}], accept=accept)
    assert seen == [(0, "1", 0), (1, "2", 1)]


@needs_node
def test_write_js_writes_an_element_found_by_other_means_and_sends_only_the_events_asked_for():
    script = f"var e=document.querySelector('#name');{pa.write_js(change=False)}(e,'v1');'done'"
    assert run_js(script)["log"] == ["input.set:v1", "ev:input"]
    script = f"var e=document.querySelector('#name');{pa.write_js(input_event=False, change=False)}(e,'v2');'done'"
    assert run_js(script)["log"] == ["input.set:v2"]


@needs_node
def test_composed_events_reach_a_listener_outside_the_web_component():
    # node's own Event and EventTarget know no shadow root, so the page below passes an event on to the
    # component's element only when it is composed, which is the browser's rule for a shadow root.
    page = """
    class Ev { constructor(t, o) { this.type = t; Object.assign(this, o || {}); } }
    global.Event = Ev; global.InputEvent = Ev; global.KeyboardEvent = Ev;
    const heard = {inside: [], outside: []};
    const box = {}; Object.defineProperty(box, 'value', {get() { return this.v; }, set(x) { this.v = x; }});
    for (const n of ['HTMLInputElement', 'HTMLTextAreaElement', 'HTMLSelectElement']) global[n] = {prototype: box};
    const field = Object.assign(Object.create(box), {tagName: 'INPUT', focus() {}, blur() {}, getAttribute: () => null,
      dispatchEvent(ev) { heard.inside.push(ev.type); if (ev.bubbles && ev.composed) heard.outside.push(ev.type); }});
    global.document = {querySelector: () => field};
    eval(SCRIPT);
    console.log(JSON.stringify({value: field.value, ...heard}));
    """
    all_four = ["input", "change", "keyup", "blur"]

    def heard(script: str) -> dict:
        r = subprocess.run([NODE, "-e", page.replace("SCRIPT", json.dumps(script))], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    for insert_text in (False, True):
        ask = {"keyup": True, "blur": True, "insert_text": insert_text}
        write = "var e=document.querySelector('x');%s(e,'v')"
        assert heard(write % pa.write_js(**ask)) == {"value": "v", "inside": all_four, "outside": []}
        assert heard(write % pa.write_js(**ask, composed=True)) == {"value": "v", "inside": all_four, "outside": all_four}
        assert heard(pa.fill("#x", "v", **ask)["script"])["outside"] == []
        assert heard(pa.fill("#x", "v", **ask, composed=True)["script"])["outside"] == all_four


@needs_node
def test_write_js_writes_a_custom_element_with_a_value_and_refuses_one_without():
    # a page's own element: the setter of an input refuses it, and one with no value at all must fail, not look written
    page = """
    const native = {}; Object.defineProperty(native, 'value', {set() { throw new TypeError('Illegal invocation'); }});
    for (const n of ['HTMLInputElement', 'HTMLTextAreaElement', 'HTMLSelectElement']) global[n] = {prototype: native};
    const write = %s, sent = [];
    const make = extra => Object.assign({tagName: 'X-BOX', dispatchEvent(e) { sent.push(e.type); }}, extra);
    const plain = make({value: ''}); write(plain, 'v');
    let refused = ''; try { write(make({}), 'v'); } catch (e) { refused = e.message; }
    console.log(JSON.stringify({plain: plain.value, refused, sent}));
    """ % pa.write_js()
    r = subprocess.run([NODE, "-e", page], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == {"plain": "v", "refused": "X-BOX has no value to write", "sent": ["input", "change"]}
