"""person_step's reading of a page: the steps it names, the near misses it leaves alone, and its script in node."""
import json
import shutil
import subprocess

import pytest

from claude_human import person_step

ASKS = [
    ("code", "We texted a 6-digit code to the number ending in 42. Enter it below.", ["Continue"], 1),
    ("code", "Two-factor authentication. Authentication code", ["Verify"], 1),
    ("code", "Πληκτρολογήστε τον κωδικό επαλήθευσης", ["Συνέχεια"], 1),
    ("consent", "Example App wants to read your profile", ["Cancel", "Authorize"], 0),
    ("consent", "Example App would like to sign you in", ["Allow access"], 0),
    ("consent", "Example App", ["Authorize example-app"], 0),
    ("consent", "Η εφαρμογή ζητά πρόσβαση στα στοιχεία σας", ["Εξουσιοδότηση"], 0),
    ("consent", "Example App will allow example.org to access this info about you", ["Cancel", "Continue"], 0),
    ("consent", "Example App wants to access your account", ["Continue"], 0),
    ("consent", "Example App would like to read your messages", ["Deny", "Allow"], 0),
    ("consent", "Example App wants to access your account", ["Not now", "Grant"], 0),
    ("consent", "Η εφαρμογή ζητά πρόσβαση στα στοιχεία σας", ["Απόρριψη", "Επιτρέπω"], 0),
    ("identity", "Confirm your phone. Type your number", ["Next"], 1),
    ("identity", "Verify it\u2019s you. Choose how you want to sign in", ["Continue"], 0),
    ("identity", "Use your passkey to continue", [], 0),
    ("identity", "Please confirm your email. Click the link we sent", ["Resend"], 0),
    ("terms", "We have updated our terms of service", ["Decline", "Accept"], 0),
    ("terms", "Our privacy policy has changed", ["I agree"], 0),
]
ASKS_NOTHING = [
    ("a signed-in home page", "Welcome back. Your projects", ["New project"], 1),
    ("a cookie banner", "We use cookies and value your consent", ["Accept all", "Allow all", "Allow cookies", "Reject"], 1),
    ("a footer", "Dashboard. By continuing you agree to our terms and privacy policy", ["Accept", "Save"], 1),
    ("a recommendation", "Welcome. Turn on two-step verification to protect your account", ["Later"], 0),
    ("a menu", "Tax return. Authorizations. Messages", ["Authorizations", "Εξουσιοδοτήσεις"], 1),
    ("a shop", "Enter your promo code. Free delivery on every order", ["Apply"], 1),
    ("a code with no box to type it in", "Security code settings", ["Edit"], 0),
    ("cookies with a bare yes", "We use cookies to improve your visit", ["Allow", "Deny"], 0),
    ("cookies as a wish", "We would like to use cookies and to read your device", ["Allow", "Deny"], 0),
    ("partners and ads", "Our partners would like to use your data for ads", ["Accept", "Reject"], 0),
    ("partners and a device", "We and our partners want to access information on a device", ["Accept", "Reject"], 0),
    ("vendors", "Our vendors want to access information on a device", ["Accept", "Reject"], 0),
    ("cookies in Greek", "Χρησιμοποιούμε cookies", ["Επιτρέπω", "Απόρριψη"], 0),
    ("a wish to notify", "Example wants to send you notifications", ["Allow", "Not now"], 0),
    ("a wish for the location", "Example wants to know your location", ["Allow", "Not now"], 0),
    ("access to the location", "Example wants to access your location", ["Allow", "Not now"], 0),
    ("a home page that recommends", "Welcome back. Please verify your email to get reports", ["Later"], 0),
    ("an error", "Something went wrong. Try again later", ["Try again"], 0),
    ("an empty page", "", [], 0),
    ("notifications", "Home", ["Allow notifications"], 0),
    ("a page that only goes on", "Welcome back, Sam", ["Continue"], 0),
    ("access without a button", "Example App wants to access your account", ["Learn more"], 0),
]


@pytest.mark.parametrize("want,text,buttons,boxes", ASKS)
def test_a_step_only_a_person_can_do_is_named(want, text, buttons, boxes):
    assert person_step.step(text, buttons, boxes) == want
    assert want in person_step.STEPS


@pytest.mark.parametrize("what,text,buttons,boxes", ASKS_NOTHING)
def test_a_page_that_asks_nothing_of_a_person_is_none(what, text, buttons, boxes):
    assert person_step.step(text, buttons, boxes) is None, what


@pytest.mark.parametrize("answer", [None, "", "null", "true", "[]", "{", '{"boxes": "many"}'])
def test_an_answer_that_cannot_be_read_names_no_step(answer):
    assert person_step.named(answer) is None


_DOM = r"""
const el = o => ({ tagName: o.tag, value: o.value || '', innerText: o.text || '',
  getAttribute: n => (o.attrs || {})[n] || null,
  style: { display: o.hidden ? 'none' : 'block', visibility: 'visible' },
  getBoundingClientRect: () => o.flat ? { width: 0, height: 0 } : { width: 90, height: 30 } });
const p = JSON.parse(process.argv[1]);
globalThis.getComputedStyle = e => e.style;
const boxes = p.boxes.map(el), buttons = p.buttons.map(el);
globalThis.document = { body: { innerText: p.text }, querySelectorAll: q => q === 'input' ? boxes : buttons };
process.stdout.write(eval(process.argv[2]));
"""


def _page(**p) -> str:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    page = {"text": "", "buttons": [], "boxes": [], **p}
    return subprocess.run([node, "-e", _DOM, json.dumps(page), person_step.read_js()], capture_output=True, text=True,
                          timeout=30, check=True).stdout


def test_the_script_reads_the_drawn_buttons_and_boxes_and_never_what_is_typed():
    got = _page(text="Example App wants access",
                buttons=[{"tag": "BUTTON", "text": " Authorize\n example "}, {"tag": "INPUT", "value": "Cancel"},
                         {"tag": "BUTTON", "text": "Allow", "hidden": True}],
                boxes=[{"tag": "INPUT", "value": "typed-words", "attrs": {"type": "text"}},
                       {"tag": "INPUT", "attrs": {"type": "checkbox"}}, {"tag": "INPUT", "flat": True}])
    assert json.loads(got) == {"text": "Example App wants access", "buttons": ["Authorize example", "Cancel"], "boxes": 1}
    assert "typed-words" not in got
    assert person_step.named(got) == "consent"


def test_a_hidden_consent_button_is_no_step():
    assert person_step.named(_page(text="Home", buttons=[{"tag": "BUTTON", "text": "Authorize", "hidden": True}])) is None
