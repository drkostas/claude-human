"""library_paper against a stand-in for the browser window, and its page script in node against a small page."""
import json
import shutil
import subprocess

import pytest

from claude_human import library_paper as lp

DOI = "10.1000/Example(18)1"
PROXY = "https://proxy.example.edu/login?url="
SITE = "https://journal-example-org.proxy.example.edu"
PAGE, FILE = SITE + "/article/1", SITE + "/article/1.pdf"
CDN = "https://files.example.net/get?key=secret"
PDF = b"%PDF-1.5\nwords\n%%EOF\n"


def shows(at, title="", **more):
    return {"at": at, "type": "text/html", "ready": "complete", "title": title, "doi": None, "links": [], "asks": False,
            "check": False, **more}


def article(**more):
    return shows(PAGE, "A paper", **{"doi": DOI.upper(), "paper": "A paper", "author": "Müller, Anna", "year": "2020",
                                     "links": [FILE], **more})


CHECK = shows("https://files.example.net/check", "Security verification")


class Window:
    """Pages by address. A list of pages is shown one after the other, a look each, and the last one stays."""

    def __init__(self, pages, files=None, now=None):
        self.pages, self.files, self.now, self.went, self.closed = pages, files or {}, now, [], False

    def go(self, address):
        self.went.append(address)
        self.now = self.pages.get(address, self.now)

    def js(self, code):
        page = self.now
        if isinstance(page, list):
            page = self.now[0]
            self.now = self.now[1:] if len(self.now) > 1 else self.now[0]
        return json.dumps(page) if page else None

    def close(self):
        self.closed = True


@pytest.fixture
def run(monkeypatch, tmp_path):
    t = [0.0]

    def read(js, address, *, starts, max_bytes, wait_s):
        w = js.__self__
        body = w.files.get(address or w.now["at"])
        if body is None or not body.startswith(starts):
            return {"ok": False, "why": "other_file", "said": "the address gave another kind of file"}
        return {"ok": True, "data": body, "length": len(body), "sha256": "ab", "address": address or w.now["at"]}
    monkeypatch.setattr(lp.page_file, "read", read)

    def go(w, **more):
        given = {} if "window" in more else {"opener": lambda: ("7", 70)}
        return lp.fetch(DOI, tmp_path, **{"proxy": PROXY, "handle": lambda _: w, "is_open": lambda: {"7"},
                                          "sleep": lambda s: t.__setitem__(0, t[0] + s), "clock": lambda: t[0], **given, **more})
    go.time = t
    return go


START = PROXY + "https://doi.org/10.1000/Example(18)1"


def test_a_paper_is_read_from_its_own_page_and_the_window_is_closed(run, tmp_path):
    w = Window({START: [None, shows("https://doi.org/x", "Redirecting"), article()]}, {FILE: PDF})
    r = run(w)
    assert r["status"] == "saved" and w.closed and w.went == [START]
    assert r["path"] == str(tmp_path / "Muller_2020_10.1000_Example(18)1.pdf") and open(r["path"], "rb").read() == PDF
    assert (r["size"], r["title"], r["source"]) == (len(PDF), "A paper", "journal-example-org.proxy.example.edu")
    assert "window" not in r and [p.name for p in tmp_path.iterdir()] == ["Muller_2020_10.1000_Example(18)1.pdf"]


def test_a_check_for_a_person_keeps_the_window_and_names_it(run):
    w = Window({START: article(), FILE: CHECK})
    r = run(w)
    assert (r["status"], r["window"], r["yabai"], w.closed) == ("bot_check", "7", 70, False)
    assert r["title"] == "A paper" and r["source"] == "files.example.net" and "path" not in r


def test_after_a_person_passed_the_check_the_same_window_gives_the_pdf(run):
    w = Window({}, {CDN: PDF}, now=shows(CDN, type="application/pdf"))
    r = run(w, window="7")
    assert r["status"] == "saved" and w.closed and w.went == []
    assert r["address"] == "https://files.example.net/get"          # never the key in the query


def test_a_check_that_is_still_there_is_said_again_and_a_closed_window_too(run):
    w = Window({}, now=CHECK)
    assert run(w, window="7", yabai=70)["status"] == "bot_check" and not w.closed
    assert run(w, window="8")["status"] == "window_gone"
    assert run(w, window="7", is_open=lambda: None)["status"] == "stopped"


def test_a_check_that_passes_by_itself_is_no_step_for_a_person(run):
    w = Window({START: [shows(PAGE, "Just a moment...")] * 4 + [article()]}, {FILE: PDF})
    assert run(w)["status"] == "saved"


def test_a_sign_in_page_counts_only_when_it_stays(run):
    form = shows("https://login.example.edu/", "Sign in", asks=True)
    assert run(Window({START: [form] * 3 + [article()]}, {FILE: PDF}))["status"] == "saved"
    w = Window({START: form})
    r = run(w)
    assert (r["status"], r["source"], w.closed) == ("sign_in", "login.example.edu", True)


@pytest.mark.parametrize("page, status", [
    (article(links=[]), "no_pdf"), (article(), "no_pdf"), (article(doi="10.1000/another"), "not_opened"),
    (shows(SITE + "/search", "Search results"), "not_opened"), (None, "not_opened")])
def test_a_page_that_gives_no_pdf_is_never_saved(run, tmp_path, page, status):
    w = Window({START: page, FILE: shows(FILE, "Buy this paper")}, {FILE: b"<html>"})
    r = run(w)
    assert r["status"] == status and w.closed and not list(tmp_path.iterdir()) and r["said"]


def test_a_paper_page_that_draws_its_link_late_is_waited_for(run):
    assert run(Window({START: [article(links=[])] * 4 + [article()]}, {FILE: PDF}))["status"] == "saved"


def test_a_link_that_only_starts_a_download_is_named(run):
    r = run(Window({START: article(), FILE: article()}))
    assert r["status"] == "no_pdf" and "downloaded" in r["said"]


def test_a_link_to_another_site_goes_through_the_library(run):
    far = "https://journal.example.org/1.pdf"
    w = Window({START: article(links=[far]), PROXY + far: shows(FILE, type="application/pdf")}, {FILE: PDF})
    assert run(w)["status"] == "saved" and w.went == [START, PROXY + far]


def test_a_pdf_without_its_end_is_not_saved(run, tmp_path):
    r = run(Window({START: article(), FILE: shows(FILE, type="application/pdf")}, {FILE: PDF[:-7]}))
    assert r["status"] == "no_pdf" and "ended early" in r["said"] and not list(tmp_path.iterdir())


def test_the_time_ends_the_run(run):
    w = Window({START: {**shows(PAGE), "ready": "loading"}})
    assert run(w, timeout=30)["status"] == "not_opened" and run.time[0] <= 31 and w.closed


def test_a_browser_without_a_window_is_said(run):
    assert run(Window({}), opener=lambda: (None, None))["status"] == "stopped"


@pytest.mark.parametrize("doi", ["", "example", "10.1000/two words", "https://doi.org/10.1000/x"])
def test_what_is_no_doi_opens_nothing(doi, tmp_path):
    with pytest.raises(ValueError):
        lp.fetch(doi, tmp_path, opener=lambda: pytest.fail("a window was opened"))
    with pytest.raises(ValueError):
        lp.fetch(DOI, tmp_path, proxy="http://proxy.example.edu/login?url=", opener=lambda: pytest.fail("opened"))


def test_the_proxy_takes_the_address_as_it_wants_it():
    assert lp.proxied("https://p.example.edu/login?qurl=", "https://doi.org/a?b") == "https://p.example.edu/login?qurl=https%3A%2F%2Fdoi.org%2Fa%3Fb"
    assert lp.proxied("", "https://doi.org/a") == "https://doi.org/a"
    assert lp.paper_address('10.1002/a<b>#1"') == "https://doi.org/10.1002/a%3Cb%3E%231%22"
    assert lp._through(PROXY, SITE) and not lp._through(PROXY, "https://notproxy.example.edu/x")


_DOM = r"""
globalThis.window = globalThis; window.innerWidth = 1200; window.innerHeight = 800;
const seen = { visibility: 'visible', display: 'block', opacity: '1', overflowX: 'visible', overflowY: 'visible' };
globalThis.getComputedStyle = e => e.hidden ? { ...seen, display: 'none' } : seen;
const el = o => Object.assign({ nodeType: 1, parentElement: null, closest: () => null, getBoundingClientRect: () => ({ left: 0, top: 0, right: 300, bottom: 60 }) }, o);
let raw = ''; process.stdin.on('data', d => raw += d).on('end', () => { const [p, code] = JSON.parse(raw);
  globalThis.location = new URL(p.at);
  globalThis.document = { title: p.title || '', contentType: 'text/html', readyState: 'complete', body: {}, documentElement: {},
    querySelector: s => { const n = s.match(/name="([^"]+)"/)[1]; return n in (p.meta || {}) ? { content: p.meta[n] } : null; },
    querySelectorAll: s => s === 'a[href]' ? (p.a || []).map(h => ({ href: new URL(h, p.at).href })) : s === 'iframe' ? (p.frames || []).map(src => el({ src }))
      : s.startsWith('input') ? (p.inputs || []).map(el) : [] };
  process.stdout.write(eval(code)); });
"""


def look(page):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    r = subprocess.run([node, "-e", _DOM], input=json.dumps([page, lp.look_js()]), capture_output=True, text=True, timeout=60)
    return json.loads(r.stdout)


def test_the_page_script_reads_the_paper_and_only_its_own_links():
    got = look({"at": SITE + "/science/article/pii/S0001?via=x", "title": "A paper", "meta": {
        "citation_doi": "https://doi.org/10.1000/X1", "citation_title": "A paper", "citation_author": "Anna Muller", "citation_date": "2020/05/01"},
        "a": ["/pii/S0001/pdfft?md5=1", "/pii/S0002/pdfft?md5=2", "/pii/S0001/mmc1.pdf", "/doi/pdf/10.1000%2Fx1", "/doi/suppl/10.1000/x1/a.pdf",
              "/doi/10.1000/x1", "/pii/S0001/pdfft?md5=1"], "inputs": [{"hidden": True}]})
    assert got["links"] == [SITE + "/pii/S0001/pdfft?md5=1", SITE + "/doi/pdf/10.1000%2Fx1"]
    assert (got["doi"], got["year"], got["author"], got["asks"], got["check"]) == ("10.1000/X1", "2020", "Anna Muller", False, False)
    assert lp.kind_of(got, "10.1000/x1") == "paper"


def test_the_page_script_sees_a_sign_in_and_a_drawn_check():
    form = look({"at": "https://login.example.edu/", "inputs": [{}]})
    check = look({"at": SITE + "/x", "frames": ["https://challenges.cloudflare.com/turnstile/v0/x"]})
    bare = look({"at": SITE + "/x", "a": ["/any.pdf"], "meta": {"citation_pdf_url": "/any.pdf"}})
    assert [lp.kind_of(p, "10.1000/x1") for p in (form, check, bare)] == ["sign_in", "check", "other"] and bare["links"] == []


def test_the_command_says_by_its_exit_what_happened(monkeypatch, capsys):
    for status, code in (("saved", 0), ("bot_check", 3), ("no_pdf", 4)):
        monkeypatch.setattr(lp, "fetch", lambda *a, **k: {"status": status})
        assert lp.main([DOI, "--out", "/tmp/x"]) == code and json.loads(capsys.readouterr().out)["status"] == status


def test_the_window_is_opened_directed_and_closed_in_the_environment_that_was_given(monkeypatch):
    seen = {}
    monkeypatch.setattr(lp.brave, "blocked_by", lambda app: None)
    monkeypatch.setattr(lp.brave, "new_window", lambda app, env=None, lasts=None: seen.update(open=env) or ("7", 70))
    monkeypatch.setattr(lp.brave, "osa", lambda script, env=None: seen.update(go=env) or (0, ""))
    monkeypatch.setattr(lp.brave, "js_in", lambda *a: (_ for _ in ()).throw(lp.brave.ScriptingOff("off")))
    monkeypatch.setattr(lp.brave, "close_window", lambda window, app, env=None: seen.update(close=env))
    got = lp.fetch("10.1000/x1", "/nowhere", env={"HOME": "/invented"})
    assert got["status"] == "stopped" and seen == dict.fromkeys(("open", "go", "close"), {"HOME": "/invented"})
