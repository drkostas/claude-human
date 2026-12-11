"""password_page's words, addresses and script, the script run in node against small stand-in pages that carry an
address, a list of inputs (each with a type, an autocomplete and whether it is drawn) and the page's text."""
import json
import shutil
import subprocess

import pytest

from claude_human import password_page

_DOM = r"""
function input(o) {
  return { type: o.type || 'text', autocomplete: o.ac || '', shown: o.shown !== false,
    getBoundingClientRect() { return this.shown ? { width: 200, height: 30 } : { width: 0, height: 0 }; } };
}
globalThis.window = globalThis;
globalThis.getComputedStyle = e => ({ display: 'block', visibility: 'visible' });
function page(p) {
  const all = (p.inputs || []).map(input);
  globalThis.location = { pathname: p.path || '/', search: p.search || '' };
  globalThis.document = { body: { innerText: p.text || '' },
    querySelectorAll: s => s.indexOf('new-password') >= 0 ? all.filter(e => e.autocomplete === 'new-password')
                         : s.indexOf('password') >= 0 ? all.filter(e => e.type === 'password') : [] };
}
const rl = require('readline').createInterface({ input: process.stdin });
rl.on('line', l => { const [p, code] = JSON.parse(l); page(p); let out;
  try { out = eval(code); } catch (err) { out = 'error: ' + err; }
  process.stdout.write(JSON.stringify(out) + '\n'); });
"""


@pytest.fixture(scope="module")
def run():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    proc = subprocess.Popen([node, "-e", _DOM], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(p: dict) -> object:
        proc.stdin.write(json.dumps([p, password_page.asks_js()]) + "\n")
        proc.stdin.flush()
        return json.loads(proc.stdout.readline())

    yield ask
    proc.stdin.close()
    proc.wait(timeout=10)


@pytest.mark.parametrize("path,search", [
    ("/localAccess/changePassword", "?username=someone"),
    ("/account/password/expired", ""),
    ("/reset-password", ""),
    ("/users/new_password", ""),
])
def test_an_address_that_names_a_password_change_is_one(run, path, search):
    assert run({"path": path, "search": search}) is True


def test_a_field_marked_for_a_new_password_is_one(run):
    assert run({"path": "/step", "inputs": [{"type": "password", "ac": "new-password"}]}) is True


def test_a_hidden_field_marked_for_a_new_password_is_not(run):
    assert run({"path": "/step", "inputs": [{"type": "password", "ac": "new-password", "shown": False}]}) is False


def test_two_password_fields_and_the_words_are_one(run):
    assert run({"path": "/step", "inputs": [{"type": "password"}, {"type": "password"}],
                "text": "Your password has expired. Choose a new password."}) is True


def test_two_password_fields_without_the_words_are_not(run):
    # a sign-in page that asks for the password twice (a re-entry) is no password change
    assert run({"path": "/step", "inputs": [{"type": "password"}, {"type": "password"}],
                "text": "Enter your password and confirm it to continue."}) is False


@pytest.mark.parametrize("p", [
    {"path": "/login", "inputs": [{"type": "text"}, {"type": "password", "ac": "current-password"}],
     "text": "Sign in. Forgot your password?"},
    {"path": "/home", "text": "Welcome back. Account settings, change your password from your profile."},
    {"path": "/passwords-and-keys", "inputs": [{"type": "password"}]},
])
def test_a_login_page_or_a_signed_in_page_is_not(run, p):
    assert run(p) is False


@pytest.mark.parametrize("text", ["Choose a new password", "Your password has expired",
                                  "You must change your password before you continue", "CONFIRM  NEW  PASSWORD"])
def test_the_words_a_change_page_says(text):
    assert password_page.says_change(text)


@pytest.mark.parametrize("text", ["Forgot your password?", "Enter your password", "Password", "", None])
def test_words_that_are_not_a_change(text):
    assert not password_page.says_change(text)


def test_address_asks_reads_the_path_and_query_only():
    assert password_page.address_asks("https://portal.example.org/localAccess/changePassword?username=x")
    assert not password_page.address_asks("https://change-password.example.org/login")
    assert not password_page.address_asks("https://example.org/login#change-password")
    assert not password_page.address_asks(None)
