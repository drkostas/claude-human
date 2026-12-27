"""Which step a page asks for that only a person can do, read from what the page shows.

An automation that has filled a sign-in form lands on some page. When no session can be confirmed there, it has to
decide whether to call a person. A page that asks for a code, for consent, for proof of who somebody is or for a yes
to new terms needs one. Any other page (a home page the automation cannot check, an error, a form it does not know)
does not, and a person who is called for it finds nothing to do.

`named` gives the step, one of `STEPS`, or None when the page shows none of them.

- `code`, a page that says a code was sent or asks for one, and has a box to type it in.
- `consent`, a button that lets an application in ("Authorize", "Allow access"), or one that says yes ("Continue",
  "Allow") on a page that says something wants to get in ("Example App wants to access your account").
- `identity`, words that ask who the person is ("Verify it's you", "Use your passkey", "Scan the QR code"). A line about
  an e-mail address, a phone or an account ("Verify your email") counts only beside a box to type in.
- `terms`, a button that accepts, on a page that says its terms changed.

It is careful on the side of None. A cookie banner, a request for the location or for notifications, a footer that
mentions the terms, a line that recommends two-step verification and a menu entry called "Authorizations" are no steps.
A robot check and a page for a new password have
their own modules, `challenge` and `password_page`, and are asked first.

    from claude_human import person_step
    person_step.named(run_js(person_step.read_js()))        # "consent", or None
    person_step.step("We sent a code to your phone", boxes=1)   # "code"

The words are English and Greek. A page in another language answers None.
"""
from __future__ import annotations

import json
import re

#: the steps `named` can answer, each with the words a message to a person can use for it
STEPS = {"code": "a code", "consent": "your consent", "identity": "a check that it is you", "terms": "a yes to new terms"}
#: how much of the page's text is read, and how many of its buttons
TEXT_CHARS, MAX_BUTTONS = 3000, 60

_CODE = re.compile(
    r"\b(?:sent|send|texted|e?mailed|enter|type|input)\b[^.!?]{0,60}?\bcodes?\b"
    r"|\b(?:verification|security|one[- ]time|sign[- ]?in|log[- ]?in|authentication|\d-digit) (?:pass)?code\b"
    r"|\bone[- ]time password\b"
    r"|\bκωδικ\w+ (?:επαλήθευσης|επιβεβαίωσης|μιας χρήσης)", re.I)
#: a code that is no proof of who somebody is
_OTHER_CODE = re.compile(r"\b(?:promo|discount|coupon|voucher|gift|invite|invitation|referral|postal|zip|country|qr|bar) ?codes?\b", re.I)
_IDENTITY = re.compile(
    r"\b(?:verify|confirm|prove) (?:that )?(?:it(?:'|\u2019)?s|it is) (?:really )?you\b"
    r"|\b(?:verify|confirm) your identity\b"
    r"|\b(?:use|touch|insert) your (?:passkey|security key)\b"
    r"|\bscan (?:the|this) qr\b"
    r"|\banswer (?:the|your) security question"
    r"|\bopen your authenticator\b"
    r"|\bclick the link (?:we|that we|in the (?:e-?mail|message))\b"
    r"|\bεπιβεβαιώστε την ταυτότητ\w+", re.I)
#: the same for an address, a number or an account. A signed-in page recommends it too, so it counts only beside a box
_CONTACT = re.compile(r"\b(?:verify|confirm) your (?:e-?mail|phone|account)\b|\bεπιβεβαιώστε (?:το e-?mail|τον αριθμό)", re.I)
#: a button that lets an application in. The whole label is read, so "Authorizations" and "Allow all cookies" are none
_CONSENT = re.compile(
    r"authori[sz]e|(?:authori[sz]e|allow|grant)(?: access| (?!all\b|cookies\b|notifications\b|location\b)[\w .-]{1,40})"
    r"|εξουσιοδότηση|εξουσιοδοτώ", re.I)
#: what a consent page says when its button only says "Continue" or "Allow". A site that asks for the location, the
#: camera or cookies asks for something else, and so does a site that speaks of itself or of its partners ("we would
#: like to use", "our partners want to access")
_LETS_IN = re.compile(
    r"(?<!\bwe )(?<!\bpartners )(?<!\bvendors )(?:\bwants? (?:additional |to )?access\b|\bis requesting (?:access|permission)\b"
    r"|\b(?:wants|would like) to (?:access|read|see|view|manage|use|connect|sign you in)\b)"
    r"(?![^.!?]{0,40}\b(?:location|camera|microphone|notifications?|cookies)\b)"
    r"|\b(?:will|to) allow\b[^!?]{1,80}?\bto access\b|\bζητά(?:ει)? πρόσβαση\b", re.I)
#: a button that says yes to whatever the page asks, so the page has to say that something wants to get in
_GOES_ON = re.compile(r"continue|accept|yes|ok|allow|grant|συνέχεια|αποδοχή|επιτρέπω", re.I)
_TERMS = re.compile(
    r"\b(?:updated|changed|revised|new|latest) (?:our |the )?(?:terms|conditions|privacy policy|user agreement)\b"
    r"|\b(?:terms|conditions|privacy policy|user agreement)[^.!?]{0,30}\b(?:have|has|were|was) (?:been )?(?:updated|changed|revised)\b"
    r"|\b(?:νέοι|νέους|ανανεωμέν\w+) όρ(?:οι|ους)\b", re.I)
_ACCEPT = re.compile(r"(?:i )?(?:accept|agree)(?: (?:and|&) continue| to .{1,40}| .{0,20}terms.{0,20})?|αποδοχή|αποδέχομαι", re.I)

_READ = ("(function(){function shown(e){var r=e.getBoundingClientRect(),s=getComputedStyle(e);"
         "return s.display!=='none'&&s.visibility==='visible'&&r.width>0&&r.height>0;}"
         "function all(q){return Array.prototype.filter.call(document.querySelectorAll(q),shown);}"
         "var b=all('button,input[type=submit],input[type=button],[role=button]').slice(0,%(buttons)d)"
         ".map(function(e){return ((e.tagName==='INPUT'?e.value:e.innerText)||e.getAttribute('aria-label')||'')"
         ".replace(/\\s+/g,' ').trim().slice(0,80);});"
         "var x=all('input').filter(function(e){var t=(e.getAttribute('type')||'text').toLowerCase();"
         "return ['text','tel','number','password'].indexOf(t)>=0;}).length;"
         "return JSON.stringify({text:((document.body&&document.body.innerText)||'').slice(0,%(chars)d),buttons:b,boxes:x});})()")


def read_js() -> str:
    """A JavaScript expression that gives `named` what it reads, as one JSON string: the page's visible text, the
    labels of its drawn buttons and how many boxes it has to type in. What stands in a box is never read."""
    return _READ % {"buttons": MAX_BUTTONS, "chars": TEXT_CHARS}


def step(text: str | None, buttons=(), boxes: int = 0) -> str | None:
    """The step a page asks for that only a person can do (a key of `STEPS`), or None. `buttons` are the labels of its
    buttons and `boxes` how many boxes to type in it shows."""
    words = " ".join(str(text or "").split())
    labels = [" ".join(str(b or "").split()) for b in buttons]
    if boxes and _CODE.search(_OTHER_CODE.sub(" ", words)):
        return "code"
    if any(_CONSENT.fullmatch(b) for b in labels) or (_LETS_IN.search(words) and any(_GOES_ON.fullmatch(b) for b in labels)):
        return "consent"
    if _IDENTITY.search(words) or (boxes and _CONTACT.search(words)):
        return "identity"
    if _TERMS.search(words) and any(_ACCEPT.fullmatch(b) for b in labels):
        return "terms"
    return None


def named(read: str | None) -> str | None:
    """`step` for the answer `read_js` gave. None also when the page gave no answer that can be read, so a caller that
    has to tell the two apart checks its own answer first."""
    try:
        got = json.loads(read or "")
        return step(got.get("text"), got.get("buttons") or (), int(got.get("boxes") or 0))
    except (ValueError, TypeError, AttributeError):
        return None
