"""unsent's script, run in node against a small stand-in page, and why a window stays."""
import json
import shutil
import subprocess

import pytest

from claude_human import brave, unsent

_DOM = r"""
function el(o) {
  const kids = (o.kids || []).map(el), attrs = o.attrs || {};
  return { tagName: o.tag, type: o.type === undefined ? 'text' : o.type, value: o.value || '', defaultValue: o.was || '',
    files: o.files, readOnly: !!o.readonly, innerText: o.text || '', offsetParent: o.hidden ? null : {},
    shadowRoot: o.shadow ? root(o.shadow) : null, contentDocument: o.page ? root(o.page) : null, kids,
    getBoundingClientRect: () => o.hidden ? { width: 0, height: 0 } : { width: 200, height: 30 },
    matches: s => !!o.disabled, closest: s => o.search ? {} : null,
    getAttribute: a => a in attrs ? attrs[a] : null };
}
function root(list) { const all = list.map(el); return { querySelectorAll: () => all }; }
const rl = require('readline').createInterface({ input: process.stdin });
rl.on('line', l => { const [p, code] = JSON.parse(l);
  globalThis.location = { href: p.url || 'https://example.org/' };
  globalThis.document = Object.assign(root(p.els || []), { title: p.title || '' });
  let out; try { out = eval(code); } catch (err) { out = 'error: ' + err; }
  process.stdout.write(JSON.stringify(out) + '\n'); });
"""


@pytest.fixture(scope="module")
def look():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.Popen([node, "-e", _DOM], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(*els, **page):
        proc.stdin.write(json.dumps([{"els": list(els), **page}, unsent.PAGE_JS]) + "\n")
        proc.stdin.flush()
        return unsent.parse(json.loads(proc.stdout.readline()))
    yield ask
    proc.stdin.close()
    proc.wait(10)


def test_text_a_person_typed_counts(look):
    assert look({"tag": "TEXTAREA", "value": "Dear all"}) == (1, 0)
    assert look({"tag": "DIV", "attrs": {"contenteditable": "true"}, "text": "a reply"}) == (1, 0)
    assert look({"tag": "DIV", "attrs": {"contenteditable": ""}, "text": "a reply"}) == (1, 0)
    assert look({"tag": "INPUT", "value": "12 High Street"}) == (1, 0)
    assert look({"tag": "INPUT", "type": "file", "files": [1]}) == (1, 0)
    assert look({"tag": "X-FORM", "shadow": [{"tag": "TEXTAREA", "value": "inside"}]}) == (1, 0)
    assert look({"tag": "IFRAME", "page": [{"tag": "TEXTAREA", "value": "inside"}]}) == (1, 0)


def test_what_the_page_filled_by_itself_does_not_count(look):
    assert look({"tag": "TEXTAREA", "value": "as it came", "was": "as it came"}, {"tag": "TEXTAREA", "value": "  "},
                {"tag": "DIV", "attrs": {"contenteditable": "false"}, "text": "words"}, {"tag": "DIV", "text": "words"},
                {"tag": "INPUT", "value": "as it came", "was": "as it came"}, {"tag": "INPUT", "type": "hidden", "value": "x"},
                {"tag": "INPUT", "value": "drawn nowhere", "hidden": True}, {"tag": "INPUT", "value": "x", "readonly": True},
                {"tag": "INPUT", "value": "x", "disabled": True}, {"tag": "INPUT", "value": "shoes", "search": True},
                {"tag": "INPUT", "type": "file", "files": []}) == (0, 0)
    assert look({"tag": "INPUT", "value": "Red Shoes"}, url="https://example.org/?q=red+shoes") == (0, 0)


def test_a_part_of_another_site_is_unknown_only_when_it_is_seen(look):
    assert look({"tag": "IFRAME"}) == (0, 1)
    assert look({"tag": "IFRAME", "hidden": True}) == (0, 0)


def test_an_answer_of_another_form_is_no_answer():
    for said in (None, "", "missing value", "T1 I0", "T1 I0 Xa", "I1 T0 X0"):
        assert unsent.parse(said) is None


def _why(answers, private=False, urls=None):
    def run(tab, _code):
        got = answers[int(tab)]
        if isinstance(got, Exception):
            raise got
        return got
    tabs = [{"window": "7", "tab": str(i), "url": (urls or {}).get(i, "https://example.org/")} for i in range(len(answers))]
    return unsent.why_keep("7", tabs=tabs, run=run, private=lambda w: private)


def test_a_window_closes_only_when_every_page_said_it_holds_nothing():
    assert _why(["T0 I0 X0", "T0 I0 X0"]) is None
    assert _why(["T0 I0 X0", "T1 I0 X0"]) == "1 page holds text that was not sent"
    assert _why(["T0 I2 X0", "T1 I0 X1"]) == "2 pages hold text that was not sent"
    assert _why(["T0 I0 X1"]) == "1 page shows a part of another site that cannot be read"
    assert "did not answer" in _why(["T0 I0 X0", brave.NoAnswer("late")])
    assert "did not answer" in _why(["missing value"])
    assert "could not be listed" in _why([])
    assert _why(["T0 I0 X0"], private=True) == "it is a private window"
    assert "did not say" in _why(["T0 I0 X0"], private=None)
    assert _why([brave.NoAnswer("no script runs there")], urls={0: "chrome://newtab/"}) is None
