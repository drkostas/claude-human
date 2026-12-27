"""compose — type one message into a page the person is signed in to, check it, and send it once.

Sending a message on a site is the same act every time: find the box, type the text once, read it
back, check who it is to, press send, and see that it went. Done by hand with page scripts it takes
many runs, and the one mistake that matters is typing twice, because a send cannot be undone. This
module is that act in two steps, with the checks built in, so a caller cannot skip them.

    staged = stage(part, spec, text)       # types once, reads back, returns what the page shows
    # ... the caller shows `staged.addressee` and `staged.text` to the person and gets a yes ...
    sent = submit(part, spec, staged)      # presses send, and only if nothing has changed
    state = confirm(part, spec)            # True, False, or None when it cannot be read

`part` is a piece of the tab's address, as in `brave.run_in_tab`, so the page is the one the person
already has open and nothing is loaded. A site is described by `spec`, a dict the caller owns:

    box        CSS selector of the field the text goes into (a text input or a contenteditable)
    send       CSS selector of the send button, or, for a button no selector names (one of many with
               the same role, told apart only by its words), `send_js`: a JavaScript expression that
               gives the element
    addressee  JavaScript expression that gives the name the page shows for who the message is to
    sent       JavaScript expression that is true once the page shows the message as sent

What the module promises:
- The text read back from the box is compared with the exact text and refused on ANY difference, not
  on emptiness. A field that reads back a blank line instead of the text is a wrong value, and a check
  that only asks whether something is there would send it.
- The box must be empty before the text goes in. A box that already holds text is refused, so a
  second call after a doubtful first one cannot type the same message twice.
- The addressee is the one the page shows, read from the page, never one the caller passed in. The
  caller shows it to the person before `submit`.
- `submit` re-reads the box and the addressee in the page itself, in the same script that presses
  send, and presses nothing unless both equal what `stage` returned. A send button that is switched off
  (`disabled` or `aria-disabled`) is not pressed either, since a press on it sends nothing and looks
  like one that did.
- A staged message can be submitted once. A second `submit` of the same one is refused, whatever
  the first one answered, so a send that could not be confirmed is never repeated by this module.
- Password and payment fields stay out of reach, as in `brave.run_in_tab`, which every step uses.

`submit` answers that send was pressed, and `confirm` reads whether the page shows it as sent. When
`confirm` answers None the message may already be with the other person, and only a person can look.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Callable

from . import brave, page_actions

#: how long the page waits between typing and reading back, so a field that fills in a moment later
#: is read after it has filled
SETTLE_MS = 300

SPEC_KEYS = ("box", "send", "addressee", "sent")
#: what may stand in the place of `send`
SEND_JS = "send_js"


class Mismatch(RuntimeError):
    """What the page holds is not what was meant, so nothing was sent."""


class Unsure(RuntimeError):
    """Send may have been pressed and nobody could read the page's answer. The message may be with the
    other person already, so only a look at the page can tell, and it is never sent again from here."""


class AlreadyStaged(RuntimeError):
    """The box already holds text, or this staged message was already submitted."""


@dataclass
class Staged:
    """One message typed into the page and read back. `addressee` and `text` are what the page
    showed, which the caller shows to the person."""
    addressee: str
    text: str
    submitted: bool = field(default=False, compare=False)


def _check_spec(spec: dict) -> None:
    def said(key: str) -> bool:
        return isinstance(spec.get(key), str) and bool(spec[key].strip())
    missing = [k for k in SPEC_KEYS if not said(k) and not (k == "send" and said(SEND_JS))]
    if missing:
        raise ValueError(f"the site description lacks {', '.join(missing)}")


#: reads what a field holds, whichever kind it is
_READ = ("const rd=b=>b.value!==undefined?String(b.value):String(b.innerText);")
#: writes a box that has a value. The event leaves a web component the box is in, or the component never hears of it
_WRITE = page_actions.write_js(change=False, composed=True)


def stage_script(spec: dict, text: str) -> str:
    """Pure. The script that types `text` into the box once and reads the box and the addressee."""
    return (_READ + "const sp=" + json.dumps(spec) + ",want=" + json.dumps(text) + ";"
            "const b=document.querySelector(sp.box);"
            "if(!b)return JSON.stringify({error:'no box'});"
            "if(rd(b).trim()!=='')return JSON.stringify({error:'box not empty',typed:rd(b)});"
            "b.focus();"
            "if(b.value!==undefined){(" + _WRITE + ")(b,want);}"
            "else{document.execCommand('insertText',false,want);}"
            f"await new Promise(r=>setTimeout(r,{SETTLE_MS}));"
            "return JSON.stringify({typed:rd(b),addressee:String((0,eval)(sp.addressee))});")


def clear_script(spec: dict) -> str:
    """Pure. The script that empties the box again."""
    return (_READ + "const sp=" + json.dumps(spec) + ";const b=document.querySelector(sp.box);"
            "if(!b)return 'no box';b.focus();"
            "if(b.value!==undefined){(" + _WRITE + ")(b,'');}"
            "else{document.execCommand('selectAll');document.execCommand('delete');}"
            "return 'cleared';")


def submit_script(spec: dict, staged: Staged) -> str:
    """Pure. The script that presses send only when the box and the addressee still equal `staged`."""
    return (_READ + "const sp=" + json.dumps(spec) + ",want=" + json.dumps(staged.text)
            + ",who=" + json.dumps(staged.addressee) + ";"
            "const b=document.querySelector(sp.box),"
            "s=sp.send_js?(0,eval)(sp.send_js):document.querySelector(sp.send);"
            "if(!b||!s)return JSON.stringify({error:'no box or send button'});"
            "const now=rd(b),to=String((0,eval)(sp.addressee));"
            "if(now!==want||to!==who)return JSON.stringify({error:'changed',typed:now,addressee:to});"
            "if(s.disabled||(s.getAttribute&&s.getAttribute('aria-disabled')==='true'))"
            "return JSON.stringify({error:'the send button is switched off'});"
            "s.click();return JSON.stringify({clicked:true});")


def _answer(out: dict) -> dict:
    try:
        data = json.loads(out["result"])
    except (KeyError, TypeError, ValueError):
        raise RuntimeError(f"the page answered something unreadable ({str(out)[:200]})")
    if not isinstance(data, dict):
        raise RuntimeError("the page answered something unreadable")
    return data


def stage(part: str, spec: dict, text: str, *, run: Callable[..., dict] | None = None) -> Staged:
    """Type `text` into the box once and return what the page shows. Nothing is sent.

    Raises ValueError for an empty text or a site description with a missing key, AlreadyStaged
    when the box already holds text, and Mismatch when the box does not read back as exactly
    `text` (the box is emptied again, so no stray text stays in it)."""
    run = run or brave.run_in_tab
    _check_spec(spec)
    if not text or not text.strip():
        raise ValueError("there is no text to send")
    data = _answer(run(part, stage_script(spec, text)))
    err = data.get("error")
    if err == "box not empty":
        raise AlreadyStaged("the box already holds text, so nothing was typed (typing again could send it twice)")
    if err:
        raise RuntimeError(f"the page has no {err}, so nothing was typed" if err == "no box" else err)
    typed, who = data.get("typed"), data.get("addressee")
    if typed != text:
        run(part, clear_script(spec))
        raise Mismatch(f"the box reads back {typed!r}, not the text, so nothing was sent")
    if not isinstance(who, str) or not who.strip():
        run(part, clear_script(spec))
        raise Mismatch("the page shows no addressee, so nothing was sent")
    return Staged(addressee=who, text=typed)


def submit(part: str, spec: dict, staged: Staged, *, run: Callable[..., dict] | None = None) -> bool:
    """Press send, once, and only if the box and the addressee are still what `staged` holds.

    Returns True when send was pressed. Raises AlreadyStaged when this staged message was submitted
    before (whatever happened then) and Mismatch when the page changed since `stage`. Raises Unsure when
    the script went to the page and no answer that can be read came back, because the press may have
    happened. Every other error means that nothing was sent. It does not say the message arrived.
    `confirm` reads that."""
    run = run or brave.run_in_tab
    _check_spec(spec)
    if staged.submitted:
        raise AlreadyStaged("this message was already submitted, so it is not sent again")
    staged.submitted = True     # before the click, so a failure after it can never lead to a second one
    try:
        data = _answer(run(part, submit_script(spec, staged)))
    except (LookupError, brave.Refused):
        raise                   # no such tab, or a page this tool never writes in: the press did not happen
    except Exception as e:      # noqa: BLE001 - the script may have pressed before the answer was lost
        raise Unsure(f"send may have been pressed, and the page's answer could not be read ({e.__class__.__name__}), "
                     f"so look at the page before anything is sent again") from e
    if data.get("error") == "changed":
        raise Mismatch(f"the page changed since the text was typed (box {data.get('typed')!r}, "
                       f"addressee {data.get('addressee')!r}), so nothing was sent")
    if data.get("error"):
        raise RuntimeError(f"{data['error']}, so nothing was sent")
    return data.get("clicked") is True


def confirm(part: str, spec: dict, *, run: Callable[..., dict] | None = None) -> bool | None:
    """Whether the page shows the message as sent: True, False, or None when it cannot be read.
    None means the message may be with the other person already."""
    run = run or brave.run_in_tab
    _check_spec(spec)
    try:
        out = run(part, "String(Boolean((0,eval)(" + json.dumps(spec["sent"]) + ")))")
    except Exception:       # noqa: BLE001 - an unreadable page is unknown, never a guess
        return None
    return {"true": True, "false": False}.get(str(out.get("result", "")).strip())
