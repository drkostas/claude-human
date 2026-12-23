"""page_file's scripts, run in node against a stand-in for a page: `fetch` answers from a small table of files."""
import hashlib
import json
import shutil
import subprocess

import pytest

from claude_human import page_file as pf

PDF = b"%PDF-1.7\n" + bytes(range(256)) * 40 + b"\n%%EOF\n"
_PAGE = r"""
globalThis.window = globalThis;
const FILES = JSON.parse(process.argv[1]);
globalThis.location = { href: 'https://site.example.org/doc.pdf' };
globalThis.fetch = async (u, o) => {
  const at = new URL(u, location.href).href, f = FILES[at];
  if (o.credentials !== 'include') throw new Error('no cookies were sent');
  if (!f) throw new TypeError('Failed to fetch');
  if (f.never) return new Promise(() => {});
  const d = Buffer.from(f.body || '', 'base64');
  return { status: f.status || 200, url: f.to || at, headers: { get: k => ({ 'content-type': f.type, 'content-length': f.said }[k] ?? null) },
           arrayBuffer: async () => new Uint8Array(d).buffer };
};
require('readline').createInterface({ input: process.stdin }).on('line', l => { let out;
  try { out = (0, eval)(JSON.parse(l)); } catch (e) { out = null; }
  setTimeout(() => process.stdout.write(JSON.stringify(out === undefined ? null : out) + '\n'), 5); });
"""


def _b64(data: bytes) -> str:
    import base64
    return base64.b64encode(data).decode()


FILES = {
    "https://site.example.org/doc.pdf": {"body": _b64(PDF), "type": "application/pdf; charset=binary"},
    "https://site.example.org/page": {"body": _b64(b"<html><style>p{}</style><p>Please  sign in</p></html>"), "type": "text/html"},
    "https://site.example.org/gone": {"status": 404, "type": "text/html"},
    "https://site.example.org/large": {"body": "", "said": "999999999", "type": "application/pdf"},
    "https://site.example.org/unsaid": {"body": _b64(b"x" * 3000), "type": "text/plain"},
    "https://site.example.org/never": {"never": True},
    "https://site.example.org/moved": {"body": _b64(PDF), "type": "application/pdf", "to": "https://cdn.example.org/a.pdf"},
}


@pytest.fixture(scope="module")
def js():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    p = subprocess.Popen([node, "-e", _PAGE, json.dumps(FILES)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

    def ask(code):
        p.stdin.write(json.dumps(code) + "\n")
        p.stdin.flush()
        return json.loads(p.stdout.readline())
    yield ask
    p.stdin.close()
    p.wait(timeout=10)


def read(js, address="", **more):
    return pf.read(js, address, step_s=0.01, **{"wait_s": 5.0, **more})


@pytest.mark.parametrize("address", ["", "/doc.pdf", "https://site.example.org/doc.pdf"])
def test_a_file_comes_back_whole_and_leaves_the_page(js, address):
    got = read(js, address, starts=b"%PDF-", chunk=1000)
    assert got["ok"] and got["data"] == PDF and got["length"] == len(PDF)
    assert got["sha256"] == hashlib.sha256(PDF).hexdigest() and got["type"] == "application/pdf"
    assert js("JSON.stringify(Object.keys(window.__pageFile))") == "[]"


def test_the_address_is_the_one_the_file_came_from(js):
    assert read(js, "/moved")["address"] == "https://cdn.example.org/a.pdf"


def test_another_kind_of_file_is_not_read_back_and_says_its_words(js):
    got = read(js, "/page", starts=b"%PDF-")
    assert (got["ok"], got["why"], got["type"], got["text"]) == (False, "other_file", "text/html", "Please sign in")
    assert "data" not in got


@pytest.mark.parametrize("address, more, why", [
    ("/gone", {}, "http"), ("https://other.example.net/x", {}, "blocked"), ("/large", {}, "too_big"),
    ("/unsaid", {"max_bytes": 2000}, "too_big"), ("/never", {"wait_s": 0.05}, "timeout")])
def test_each_failure_has_its_word(js, address, more, why):
    got = read(js, address, **more)
    assert (got["ok"], got["why"], got["said"]) == (False, why, pf.WHY[why])


def test_a_part_that_is_lost_or_changed_is_no_file(js):
    lost = read(lambda c: None if "subarray(3000" in c else js(c), "/doc.pdf", chunk=1000)
    wrong = read(lambda c: json.dumps(_b64(b"z" * 1000)) if "subarray(3000" in c else js(c), "/doc.pdf", chunk=1000)
    assert (lost["why"], wrong["why"]) == ("read_back", "read_back")


def test_a_page_that_answers_nothing_says_so():
    assert read(lambda c: None)["why"] == "no_answer"


def test_a_value_is_never_read_as_a_marker(js):
    assert read(js, "/__PF_MAX__")["why"] == "blocked"
    with pytest.raises(ValueError):
        pf.poll_js("x');alert(1)//")
