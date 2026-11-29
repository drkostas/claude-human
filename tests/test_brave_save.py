"""brave.save_page, which saves a page the person is signed in to as an MHTML or a PDF file."""
import json
import shutil
import subprocess
import sys
import types

import pytest

from claude_human import brave


class Clock:
    def __init__(self, on_sleep=None):
        self.t, self.sleeps, self.on_sleep = 1000.0, 0, on_sleep

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s
        self.sleeps += 1
        if self.on_sleep:
            self.on_sleep(self.sleeps)


class Browser:
    """Stands in for `run` and osascript. The save command returns at once and the file is written
    over the next few sleeps, as Brave's does."""

    def __init__(self, tmp_path, monkeypatch, prep=None, save_rc=0, writes=("", "abc", "abcdef")):
        self.ran, self.osa_calls, self.closed = [], [], []
        self.target, self.prep, self.save_rc, self.writes = None, prep or '{"swapped": 1, "images": 3, "broken": 0}', save_rc, writes
        self.clock = Clock(self.tick)
        monkeypatch.setattr(brave, "time", types.SimpleNamespace(monotonic=self.clock.monotonic, sleep=self.clock.sleep))
        monkeypatch.setattr(brave, "run", self.run)
        monkeypatch.setattr(brave, "osa", self.osa)
        monkeypatch.setattr(brave, "blocked_by", lambda: None)

    def run(self, url, code, **k):
        self.ran.append((url, code, k))
        return {"result": self.prep, "window": "55", "yabai": None, "reused": False}

    def osa(self, script, timeout=30, *, env=None):
        self.osa_calls.append(script)
        if "close (first window" in script:
            self.closed.append(script)
        if " as \"single file\"" in script:
            self.target = script.split('POSIX file "')[1].split('"')[0]
            return self.save_rc, "" if self.save_rc == 0 else "could not save"
        return 0, ""

    def tick(self, n):
        if self.target:
            self.base = getattr(self, "base", n)
            text = self.writes[min(n - self.base, len(self.writes) - 1)]
            if text:
                with open(self.target, "w") as f:
                    f.write(text)


def test_mhtml_waits_until_the_file_is_written_and_stops_growing(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch)
    out = brave.save_page("https://example.org/post/1", str(tmp_path / "post.mhtml"), kind="mhtml")
    assert out["bytes"] == 6 and (tmp_path / "post.mhtml").read_text() == "abcdef"
    assert out["kind"] == "mhtml" and out["swapped"] == 1 and out["images"] == 3
    assert b.ran[0][0] == "https://example.org/post/1" and b.ran[0][2]["keep_open"] is True
    assert len(b.closed) == 1 and "window whose id is 55" in b.closed[0]


def test_the_window_is_closed_when_the_save_fails(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch, save_rc=1)
    with pytest.raises(RuntimeError, match="could not save"):
        brave.save_page("https://example.org/p", str(tmp_path / "p.mhtml"), kind="mhtml")
    assert len(b.closed) == 1


def test_a_file_that_never_appears_times_out_and_says_so(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch, writes=("",))
    with pytest.raises(TimeoutError, match="was not written"):
        brave.save_page("https://example.org/p", str(tmp_path / "p.mhtml"), kind="mhtml", timeout=10)
    assert len(b.closed) == 1


@pytest.mark.parametrize("kw", [{"kind": "docx"}, {"kind": "pdf", "out": "x\"y.pdf"}, {"out": "x\\y.mhtml"}])
def test_a_wrong_kind_or_a_path_that_cannot_be_quoted_is_refused_before_a_window_opens(monkeypatch, tmp_path, kw):
    b = Browser(tmp_path, monkeypatch)
    args = {"kind": "mhtml", "out": str(tmp_path / "p.mhtml")} | kw
    with pytest.raises(ValueError):
        brave.save_page("https://example.org/p", args.pop("out") if "out" in args else None, **args)
    assert b.ran == []


def test_an_existing_file_is_refused_unless_overwrite(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch)
    (tmp_path / "p.mhtml").write_text("old")
    with pytest.raises(FileExistsError):
        brave.save_page("https://example.org/p", str(tmp_path / "p.mhtml"), kind="mhtml")
    assert b.ran == [] and (tmp_path / "p.mhtml").read_text() == "old"
    brave.save_page("https://example.org/p", str(tmp_path / "p.mhtml"), kind="mhtml", overwrite=True)
    assert (tmp_path / "p.mhtml").read_text() == "abcdef"


def test_pdf_is_made_from_the_saved_mhtml_which_is_then_removed(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch)
    seen = {}

    def render(mhtml, pdf):
        seen["mhtml"], seen["text"] = mhtml, open(mhtml).read()
        open(pdf, "wb").write(b"%PDF-1.4 fake")
    monkeypatch.setattr(brave, "_render_pdf", render)
    monkeypatch.setattr(brave, "_need_playwright", lambda: None)     # the renderer is stood in for
    out = brave.save_page("https://example.org/p", str(tmp_path / "p.pdf"))
    assert seen["text"] == "abcdef" and not (tmp_path / "p.pdf.mhtml").exists()
    assert out["kind"] == "pdf" and out["bytes"] == len(b"%PDF-1.4 fake")
    assert b.target.endswith(".mhtml") and b.target != str(tmp_path / "p.pdf")


def test_pdf_without_playwright_is_refused_before_a_window_opens_and_names_the_extra(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch)
    monkeypatch.setitem(sys.modules, "playwright", None)
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(RuntimeError, match=r"claude-human\[pdf\]"):
        brave.save_page("https://example.org/p", str(tmp_path / "p.pdf"))
    assert b.ran == []


def test_the_kind_follows_the_name_when_not_given(monkeypatch, tmp_path):
    b = Browser(tmp_path, monkeypatch)
    assert brave.save_page("https://example.org/p", str(tmp_path / "p.mhtml"))["kind"] == "mhtml"


# the page script, run in node against a small stand-in for a page

def _prepare_in_node(page):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = r"""
const cfg = %s;
const frames = cfg.frames.map(f => ({src: f.src, offsetWidth: f.w, offsetHeight: f.h,
  replaceWith(n) { this.replacedBy = n; frames.splice(frames.indexOf(this), 1); }}));
let ticks = 0;
const imgs = cfg.images.map(i => ({_after: i.after, _w: i.w, get complete() { return ticks >= this._after; },
  get naturalWidth() { return ticks >= this._after ? this._w : 0; }, setAttribute() {}, style: {}, loading: 'lazy'}));
function el() { return {style: {}, children: [], setAttribute() {}, appendChild(c) { this.children.push(c); }}; }
globalThis.window = globalThis;
window.scrollTo = () => {};
globalThis.document = {
  querySelector: s => /og:image/.test(s) && cfg.og ? {content: cfg.og} : null,
  querySelectorAll: s => s === 'iframe' ? frames.slice() : [],
  createElement: el, get images() { return imgs; },
  documentElement: {get scrollHeight() { return cfg.height; }}, body: {}};
setInterval(() => { ticks++; }, 5);
const code = %s;
(0, eval)(code);
const t0 = Date.now();
(function poll() {
  if (window.__claude_r !== undefined || Date.now() - t0 > 3000) {
    console.log(JSON.stringify({r: window.__claude_r, left: frames.length, ticks, eager: imgs.every(i => i.loading === 'eager')}));
    process.exit(0);
  }
  setTimeout(poll, 5);
})();
""" % (json.dumps(page), json.dumps(brave.prepare_js(step_ms=5, settle_ms=40, max_ms=2000)))
    out = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=30, check=True).stdout
    return json.loads(out)


def test_players_are_swapped_for_the_pages_image_and_the_script_waits_for_every_image():
    got = _prepare_in_node({"og": "https://cdn.example.org/cover.jpg", "height": 3000,
                            "frames": [{"src": "https://player.vimeo.com/video/1", "w": 640, "h": 360},
                                       {"src": "https://www.youtube.com/embed/x", "w": 640, "h": 360},
                                       {"src": "https://ads.example.org/f", "w": 300, "h": 250}],
                            "images": [{"after": 3, "w": 800}, {"after": 12, "w": 640}]})
    r = json.loads(got["r"])
    assert r["swapped"] == 2 and r["players_left"] == 0 and got["left"] == 1, got
    assert r["images"] >= 2 and r["broken"] == 0
    assert got["eager"] is True, "lazy images, hidden ones too, must be asked for"
    assert got["ticks"] >= 12, "the script did not answer before the slowest image had loaded"


def test_without_a_page_image_the_players_are_left_and_counted():
    got = _prepare_in_node({"og": "", "height": 1000,
                            "frames": [{"src": "https://player.vimeo.com/video/1", "w": 640, "h": 360}],
                            "images": []})
    r = json.loads(got["r"])
    assert r["swapped"] == 0 and r["players_left"] == 1 and got["left"] == 1


def test_an_image_that_fails_is_counted_and_does_not_hold_the_save_for_ever():
    got = _prepare_in_node({"og": "", "height": 500, "frames": [],
                            "images": [{"after": 2, "w": 0}, {"after": 2, "w": 300}]})
    r = json.loads(got["r"])
    assert r["broken"] == 1


def test_the_save_command_takes_a_kind_and_an_overwrite_flag(monkeypatch, tmp_path, capsys):
    b = Browser(tmp_path, monkeypatch)
    f = str(tmp_path / "p.mhtml")
    assert brave.main(["save", "https://example.org/p", f]) == 0
    assert json.loads(capsys.readouterr().out)["bytes"] == 6
    assert brave.main(["save", "https://example.org/p", f]) == 2          # exists
    assert brave.main(["save", "https://example.org/p"]) == 2
    assert brave.main(["save", "https://example.org/p", f, "--kind", "docx", "--overwrite"]) == 2
