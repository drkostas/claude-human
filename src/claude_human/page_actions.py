"""Steps that drive a web page, for `brave.run_steps`: fill a field, click a button by its words, pick
an option by its words, press Enter, tick a box, read some text.

Each builder returns one step (a dictionary `run_steps` accepts) whose script answers one short word,
such as "filled", "clicked" or "missing". The step also knows which words are a success, and
`run_actions` runs a list of them through `brave.run_steps` and stops at the first step whose answer
is not one of those, saying which step and what it answered. So a page that no longer holds the
field a step names fails at that step, and nothing after it runs on a page that is not the one
expected.

    steps = [
        wait("!!document.querySelector('#name')"),
        fill("#name", "Ada"),
        pick_option("#country", "Greece"),
        click_text("Next"),
    ]
    page_actions.run_actions("forms.example.org/apply", steps)

A value is carried into the script as JSON and never as part of its code. A password input and a card
field (autocomplete cc-number, cc-csc, cc-exp and the other cc- names) are refused by `fill` and
`press_enter` themselves, before any value is read or written, and the step answers "refused", which
`run_actions` treats as a failure. `run_steps` also guards the tab (the rules of `brave.run_in_tab`).

`fill` writes through the browser's own value setter for an input, a textarea or a select, and then
sends the events a framework listens for. Assigning `element.value` alone leaves a controlled input
(React and similar) believing it is still empty, because the framework replaces the value property
on the element itself.
"""
from __future__ import annotations

import json
from collections.abc import Iterable

from claude_human import brave

#: what a click by words may press
CLICKABLE = "button, [role=button], a, input[type=submit], input[type=button]"

#: the single word of a failed step, for the builders that find an element first
MISSING = "missing"


class Action(dict):
    """A step for `brave.run_steps`, with the words its script answers when it worked (`ok`) and, for a
    step that answers text, the one word that means it failed (`bad`). It is a dictionary and is passed
    to `run_steps` as it is."""

    ok: frozenset
    bad: frozenset

    def __init__(self, step: dict, *, ok: Iterable[str] = (), bad: Iterable[str] = ()):
        super().__init__(step)
        self.ok, self.bad = frozenset(ok), frozenset(bad)

    def accepts(self, answer) -> bool:
        """Whether `answer` is what this step wanted. A step that checks nothing accepts anything."""
        text = "" if answer is None else str(answer)
        if self.ok:
            return text in self.ok
        return text not in self.bad


class ActionFailed(RuntimeError):
    """A step ran and the page answered something other than what it needed. `index` and `name` say
    which step, `answered` is the page's word, `wanted` the words that would have passed, and `done`
    the results of the steps before it."""

    def __init__(self, message, *, index, name, answered, wanted, done):
        super().__init__(message)
        self.index, self.name, self.answered, self.wanted, self.done = index, name, answered, wanted, done


#: the word a step answers when it will not write into a password or payment field
REFUSED = "refused"

#: script text that stops a write into the element `e` when it is a password input or a card field
#: (autocomplete cc-number, cc-csc, cc-exp and the other cc- names). It runs before any value is
#: read or written, so the value never reaches the page.
SENSITIVE_JS = (
    "var ty=String(e.getAttribute('type')||'').toLowerCase(),"
    "ac=String(e.getAttribute('autocomplete')||'').toLowerCase();"
    "if(ty==='password'||/(^|\\s)cc-/.test(ac))return 'refused';")


def write_js(*, input_event: bool = True, change: bool = True, insert_text: bool = False,
             keyup: bool = False, blur: bool = False, composed: bool = False) -> str:
    """A JavaScript function `(e, v)` that writes `v` into the input, textarea or select `e` through
    the native value setter (a custom element with a `value` through its own) and then sends the events asked for (`input` and `change` unless turned
    off, and the options `fill` has). Call it as `({write_js()})(element, value)` from a script that
    finds its element by other means than one CSS selector.

    `composed` lets every event leave the shadow root its element is in. An event a script makes stays
    inside the web component otherwise, so a component that listens on its own element (a sign-in form
    built from custom elements, for example) is never told that its field was written.

    It is the write alone and checks nothing. `fill` and `press_enter` refuse a password or card
    field before they use it. A caller that builds its own script decides that for itself.
    """
    up = "bubbles:true,composed:true" if composed else "bubbles:true"
    events = []
    if input_event:
        events.append("new InputEvent('input',{" + up + ",cancelable:true,inputType:'insertText',data:v})"
                      if insert_text else "new Event('input',{" + up + "})")
    if change:
        events.append("new Event('change',{" + up + "})")
    if keyup:
        events.append("new KeyboardEvent('keyup',{" + up + ",key:'a'})")
    if blur:
        events.append("new Event('blur',{" + up + "})")
    return ("(function(e,v){var proto=e.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:"
            "e.tagName==='SELECT'?HTMLSelectElement.prototype:"
            "e.tagName==='INPUT'?HTMLInputElement.prototype:Object.getPrototypeOf(e);"
            "var d=Object.getOwnPropertyDescriptor(proto,'value');if(d&&d.set)d.set.call(e,v);else if('value' in e)e.value=v;else throw new TypeError(e.tagName+' has no value to write');"
            + "".join(f"e.dispatchEvent({ev});" for ev in events)
            + ("try{e.blur()}catch(x){}" if blur else "") + "})")


def _step(script: str, name: str | None, timeout: float | None, **kw) -> Action:
    step: dict = {"script": script}
    if name:
        step["name"] = name
    if timeout is not None:
        step["timeout"] = timeout
    return Action(step, **kw)


def _one(selector: str, body: str) -> str:
    """A script that finds the first element for `selector` and runs `body` (which uses `e`), or
    answers "missing"."""
    return (f"(function(){{var e=document.querySelector({json.dumps(selector)});"
            f"if(!e)return {json.dumps(MISSING)};{body}}})()")


def wait(condition: str, *, name: str | None = None, timeout: float | None = None) -> dict:
    """A step that waits until a JavaScript expression holds on the page, checked again and again."""
    step: dict = {"wait": condition}
    if name:
        step["name"] = name
    if timeout is not None:
        step["timeout"] = timeout
    return step


def fill(selector: str, value: str, *, name: str | None = None, timeout: float | None = None,
         empty_only: bool = False, visible_only: bool = False, insert_text: bool = False,
         keyup: bool = False, blur: bool = False, composed: bool = False) -> Action:
    """Put `value` in the first input, textarea or select that matches `selector`, through the native
    value setter, then send input and change events. Answers "filled".

    - `empty_only`: leave a field that already holds text alone and answer "kept".
    - `visible_only`: take the first match that has a size on screen (a page may hold several hidden
      copies of one field), and fall back to the first match.
    - `insert_text`: send the input event as a real `InputEvent` of type insertText that carries the
      value, which some component libraries need before they update their model.
    - `keyup`: also send a keyup, and `blur`: also move focus away at the end, for a page that
      validates on leaving the field.
    - `composed`: let the events leave the web component (shadow root) the field is in, for a component
      that listens on its own element.
    """
    pick = ("var all=Array.prototype.slice.call(document.querySelectorAll(%s));"
            "var e=all.find(function(x){var r=x.getBoundingClientRect();return r.width>0&&r.height>0})||all[0];"
            % json.dumps(selector)) if visible_only else f"var e=document.querySelector({json.dumps(selector)});"
    script = (
        "(function(){" + pick + f"if(!e)return {json.dumps(MISSING)};" + SENSITIVE_JS + f"var v={json.dumps(str(value))};"
        + ("if(String(e.value||'').length>0)return 'kept';" if empty_only else "")
        + "e.focus();" + write_js(insert_text=insert_text, keyup=keyup, blur=blur, composed=composed)
        + "(e,v);return 'filled'})()")
    return _step(script, name, timeout, ok=("filled", "kept") if empty_only else ("filled",))


def click(selector: str, *, name: str | None = None, timeout: float | None = None) -> Action:
    """Click the first element that matches the CSS `selector`. Answers "clicked"."""
    return _step(_one(selector, "e.click();return 'clicked'"), name, timeout, ok=("clicked",))


def click_text(words: str, *, name: str | None = None, timeout: float | None = None,
               exact: bool = False, within: str = CLICKABLE) -> Action:
    """Click the first visible button, link or button-like element whose own words contain `words`
    (or equal them, with `exact`), ignoring case and surrounding space. A visible one is chosen before
    a hidden one. Answers "clicked"."""
    w = json.dumps(words.strip().lower())
    match = "t===w" if exact else "t.indexOf(w)>=0"
    script = (
        f"(function(){{var w={w};var all=Array.prototype.slice.call(document.querySelectorAll({json.dumps(within)}));"
        "var hit=all.filter(function(x){var t=String(x.textContent||x.value||'').trim().toLowerCase();"
        f"return {match}}});"
        "var e=hit.find(function(x){var r=x.getBoundingClientRect();return r.width>0&&r.height>0})||hit[0];"
        f"if(!e)return {json.dumps(MISSING)};e.click();return 'clicked'}})()")
    return _step(script, name, timeout, ok=("clicked",))


def pick_option(opener: str, words: str, *, name: str | None = None, timeout: float | None = None,
                options: str = "[role=option]") -> Action:
    """Open a custom select by clicking the element `opener` matches, then click the first option
    (`options`, by default every `[role=option]`) whose words contain `words`. Answers "picked", or
    "no-option" when the list holds no such option, or "missing" when the opener is absent."""
    script = (
        f"(function(){{var s=document.querySelector({json.dumps(opener)});if(!s)return {json.dumps(MISSING)};"
        "s.click();var w=" + json.dumps(words.strip().lower()) + ";"
        f"var o=Array.prototype.slice.call(document.querySelectorAll({json.dumps(options)}))"
        ".find(function(x){return String(x.textContent||'').toLowerCase().indexOf(w)>=0});"
        "if(!o)return 'no-option';o.click();return 'picked'})()")
    return _step(script, name, timeout, ok=("picked",))


def press_enter(selector: str, value: str | None = None, *, name: str | None = None,
                timeout: float | None = None) -> Action:
    """Press Enter in the element `selector` matches (keydown, keypress and keyup), after putting
    `value` in it through the native setter when one is given. Answers "entered"."""
    put = ""
    if value is not None:
        put = SENSITIVE_JS + f"{write_js(change=False)}(e,{json.dumps(str(value))});"
    body = (put + "e.focus();['keydown','keypress','keyup'].forEach(function(t){"
            "e.dispatchEvent(new KeyboardEvent(t,{key:'Enter',code:'Enter',keyCode:13,which:13,bubbles:true}))});"
            "return 'entered'")
    return _step(_one(selector, body), name, timeout, ok=("entered",))


def check(selector: str, *, name: str | None = None, timeout: float | None = None) -> Action:
    """Tick a checkbox, or select a row, once: nothing is clicked when `selector`'s element already
    reads checked (`checked` or `aria-checked="true"`). Answers "checked"."""
    body = "if(!e.checked&&e.getAttribute('aria-checked')!=='true')e.click();return 'checked'"
    return _step(_one(selector, body), name, timeout, ok=("checked",))


def read_text(selector: str, *, name: str | None = None, timeout: float | None = None) -> Action:
    """Read the trimmed text of the first element `selector` matches. The answer is that text, which
    is in the step's result, or "missing" when there is no such element (a failure)."""
    return _step(_one(selector, "return String(e.textContent||'').trim()"), name, timeout,
                 bad=(MISSING,))


def run_actions(part: str, steps, **kwargs) -> dict:
    """Run `steps` (builders above, and plain `run_steps` steps) in the open tab whose address holds
    `part`, with `brave.run_steps`, and check each answer as the step finishes. Takes the same keyword
    arguments as `run_steps`. Returns its result. Raises ActionFailed at the first step the page did
    not accept, so no later step runs on a page that is not the one expected."""
    steps = list(steps)

    def accept(index, step, result, done):
        if not isinstance(step, Action) or "script" not in step or step.accepts(result):
            return
        name = step.get("name", "")
        wanted = sorted(step.ok) or [f"anything but {w!r}" for w in sorted(step.bad)]
        raise ActionFailed(f"step {index}{' (' + name + ')' if name else ''} answered {result!r}, "
                           f"not {', '.join(wanted)}", index=index, name=name, answered=result,
                           wanted=wanted, done=done)

    return brave.run_steps(part, steps, accept=accept, **kwargs)
