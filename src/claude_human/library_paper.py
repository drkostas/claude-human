"""Save the PDF of one scientific paper through a library the person belongs to, in their own browser.

A university library gives its members the papers it pays for through a proxy, an address that is put in front of
the paper's own. The person's browser is already signed in to it, so the paper's page opens there as it does for
them. This opens that page in a window of its own, reads which PDF the page offers, and reads the file through
the page (`page_file`), so nothing is downloaded by the browser and nothing is clicked.

    from claude_human import library_paper
    r = library_paper.fetch("10.1000/example", "/path/to/folder",
                            proxy="https://proxy.library.example.edu/login?url=")
    print(r["status"], r.get("path"))

Try the free copies of a paper first. This is for one paper that a person needs, never for collecting many. A
library's contract with a publisher forbids that, and the publisher can close the whole library's access.

THE STATUS is one of these words.
  saved       the PDF is in the folder, and `path`, `size`, `sha256`, `source` and `address` describe it
  bot_check   the site wants to check that a person is there. The window stays open, `window` and `yabai` name it, and
              nothing here tries to pass the check. When a person has passed it, call `fetch` again with that `window`
  sign_in     the library wants the person to sign in first
  no_pdf      the paper's page opened and gave no PDF, so the library may not have this paper
  not_opened  the paper's page did not open. `said` names the page that came instead
  window_gone the window given in `window` is closed
  stopped     the browser could not be used (a prompt of macOS holds it, or scripts are switched off in it)

`said` is one sentence about it. A page counts as the paper's own only when it names the paper's DOI in its
metadata, so a search page or another article is never read for it.

ADDRESSES in the answer carry no query, because a publisher's PDF link can hold a key that works for anybody.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
import unicodedata
from pathlib import Path
from urllib.parse import quote, urlsplit

from claude_human import births, brave, challenge, page_file

#: seconds the whole of `fetch` may take, closing the window not counted
TOTAL_S = 100.0
#: seconds a robot check or a sign-in page has to stay before it counts, since both often pass by themselves
STAYS_S = 8.0
#: seconds between two looks at the page
STEP_S = 1.0
#: the most PDF links of one page that are tried
LINKS = 3

#: what a page that checks for a person calls itself. Matched against the title of a page that is not the paper's
CHECK_TITLE = re.compile(r"just a moment|security (?:verification|check)|attention required|are you a robot|"
                         r"bot (?:check|verification)|verify(?:ing)? (?:that )?you|human verification|"
                         r"access to this page has been denied|request verification", re.I)
_DOI = re.compile(r"10\.\d{4,9}(?:\.\d+)*/\S+\Z")

#: what the page is, read in one script: its address, its type, its title, the paper it names, the PDF links it
#: offers for that paper, whether it asks for a sign-in, and whether a robot check is drawn
LOOK = r"""(function(){var drawn=__DRAWN__;
function meta(n){var e=document.querySelector('meta[name="'+n+'" i]');return e&&e.content?e.content.trim():null}
var doi=(meta('citation_doi')||meta('prism.doi')||meta('dc.identifier')||meta('bepress_citation_doi')||'').replace(/^(doi:|https?:\/\/(dx\.)?doi\.org\/)/i,'').trim();
var pii=meta('citation_pii')||((location.pathname.match(/\/pii\/([A-Z0-9]+)/i)||[])[1])||null,links=[],seen={};
function add(u){try{u=new URL(u,location.href)}catch(e){return}if(!/^https?:$/.test(u.protocol)||seen[u.href])return;seen[u.href]=1;links.push(u.href)}
function plain(u){try{return decodeURIComponent(u).toLowerCase()}catch(e){return u.toLowerCase()}}
if(doi){add(meta('citation_pdf_url')||'x:');
 document.querySelectorAll('link[rel=alternate][type="application/pdf"]').forEach(function(e){add(e.href)});
 document.querySelectorAll('a[href]').forEach(function(a){var h=plain(a.href);if(!/pdf/.test(h)||/suppl|\/mmc\d|poster/.test(h))return;
  if(h.indexOf(doi.toLowerCase())>=0||(pii&&h.indexOf(pii.toLowerCase())>=0))add(a.href)})}
var asks=[].some.call(document.querySelectorAll('input[type=password],input[autocomplete=username],input[name=loginfmt]'),drawn);
return JSON.stringify({at:location.href,type:document.contentType,ready:document.readyState,title:(document.title||'').trim().slice(0,160),
 doi:doi||null,paper:meta('citation_title'),author:meta('citation_author'),year:((meta('citation_publication_date')||meta('citation_date')||meta('citation_online_date')||'').match(/\d{4}/)||[])[0]||null,
 links:links.slice(0,__LINKS__),asks:asks,check:__CHECK__})})()"""


def look_js() -> str:
    """The script that says what page the window shows (LOOK)."""
    return (LOOK.replace("__DRAWN__", challenge.drawn_js()).replace("__CHECK__", challenge.present_js())
            .replace("__LINKS__", str(LINKS)))


def proxied(proxy: str, address: str) -> str:
    """`address` as the library's proxy opens it. A proxy that ends with `qurl=` takes it encoded, one that ends
    with `url=` as it is, and an empty proxy (a computer on the library's own network) changes nothing."""
    return address if not proxy else proxy + (quote(address, safe="") if proxy.endswith("qurl=") else address)


def paper_address(doi: str) -> str:
    """The address of the paper itself, by its DOI."""
    return "https://doi.org/" + quote(doi, safe="/:;().,_-")


def _through(proxy: str, address: str) -> bool:
    """Whether the address already goes through the proxy. Its host is the proxy's, or a name under it."""
    host, own = urlsplit(address).hostname or "", urlsplit(proxy).hostname or ""
    return not proxy or host == own or host.endswith("." + own)


def kind_of(page: dict | None, doi: str) -> str:
    """What one look at the window shows. `loading`, `pdf`, `paper`, `check`, `sign_in` or `other`."""
    if not page or page.get("ready") != "complete":
        return "loading"
    if (page.get("type") or "").lower() == "application/pdf":
        return "pdf"
    if (page.get("doi") or "").lower() == doi.lower():
        return "paper"
    if page.get("check") or CHECK_TITLE.search(page.get("title") or "") \
            or challenge.says_robot_check(page.get("title")):
        return "check"
    return "sign_in" if page.get("asks") else "other"


def file_name(page: dict, doi: str) -> str:
    """Author, year and DOI as one safe file name. Whatever the page does not say is left out."""
    author = (page.get("author") or "").split(",")[0].split()
    words = [author[-1] if author and "," not in (page.get("author") or "") else " ".join(author), page.get("year") or "", doi]
    text = unicodedata.normalize("NFKD", "_".join(w for w in words if w)).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9._()-]+", "_", text).strip("._")[:150] + ".pdf"


def _short(address: str | None) -> str | None:
    at = urlsplit(address or "")
    return f"{at.scheme}://{at.netloc}{at.path}" if at.netloc else None


def _write(folder: Path, name: str, data: bytes) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    fd, part = tempfile.mkstemp(dir=folder, prefix=".part-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(part, folder / name)
    except BaseException:
        Path(part).unlink(missing_ok=True)
        raise
    return folder / name


class Window:
    """One browser window, with the few things `fetch` does to it. A test gives its own."""

    def __init__(self, window: str, app: str, env=None):
        self.window, self.app, self.env = str(window), app, env

    def go(self, address: str) -> None:
        brave.osa(f'tell application "{self.app}" to set URL of active tab of (first window whose id is '
                  f'{self.window}) to "{brave._quoted(address)}"', env=self.env)

    def js(self, code: str) -> str | None:
        try:
            return brave.js_in(self.window, code, self.app)
        except brave.ScriptingOff:
            raise
        except RuntimeError:
            return None                # between two pages, or a page that takes no script

    def close(self) -> None:
        brave.close_window(self.window, self.app, env=self.env)


def fetch(doi: str, folder, *, proxy: str = "", window: str | None = None, yabai: int | None = None,
          timeout: float = TOTAL_S, max_bytes: int = page_file.MAX_BYTES, app: str = brave.APP, opener=None,
          is_open=None, handle=None, env=None, sleep=time.sleep, clock=time.monotonic) -> dict:
    """Save the PDF of `doi` in `folder` through the library behind `proxy`. The answer is described above.

    `window` goes on in the window an earlier `bot_check` left open, after a person has passed the check. `opener`
    makes the window and returns (its id, its yabai id), for a caller that places its windows itself. The window is
    closed at the end, except after `bot_check`. `env` is the environment of the programs
    that open, direct and close the window."""
    doi = str(doi or "").strip()
    if not _DOI.match(doi):
        raise ValueError(f"{doi!r} is not a DOI, which looks like 10.1000/example")
    if proxy and urlsplit(proxy).scheme != "https":
        raise ValueError("the library's proxy is an https address that ends with url= or qurl=")
    handle = handle or (lambda w: Window(w, app, env))
    blocked = brave.blocked_by(app) if opener is None and is_open is None else None
    if blocked:
        return {"status": "stopped", "doi": doi, "said": f"a prompt of macOS holds the browser ({blocked})"}
    resumed = window is not None
    if resumed:
        ids = (is_open or (lambda: brave._read_window_ids(app, env=env)))()
        if ids is None:
            return {"status": "stopped", "doi": doi, "said": "the browser did not say which windows it has"}
        if str(window) not in ids:
            return {"status": "window_gone", "doi": doi, "said": "the window with the check is closed"}
    else:
        window, yabai = (opener or (lambda: brave.new_window(app, env=env, lasts="process")))()
        if window is None:
            return {"status": "stopped", "doi": doi, "said": "the browser opened no window"}
    w, end, keep = handle(str(window)), clock() + timeout, False
    try:
        out = _run(w, doi, Path(folder), proxy, resumed, max_bytes, end, sleep, clock)
        keep = out["status"] == "bot_check"
        if keep:
            births.change(str(window), lasts="kept")
        return {**out, "doi": doi, **({"window": str(window), "yabai": yabai} if keep else {})}
    except brave.ScriptingOff as e:
        return {"status": "stopped", "doi": doi, "said": str(e)}
    finally:
        if not keep:
            w.close()


def _settle(w, doi: str, end: float, sleep, clock, *, left: str | None = None) -> tuple[str, dict]:
    """(what the window shows, the page) once it holds still. A PDF counts at once, and so does the
    paper's page with a PDF link on it. Anything else counts only after STAYS_S, because a robot check, a sign-in
    and an empty page are often a step on the way. `left` is the address the window was sent away from, which is no
    answer yet. When it still shows that after STAYS_S, the answer is `stayed`. `late` when the time ends while loading."""
    since, was, page, kind = clock(), None, {}, "loading"
    began = clock()
    while clock() < end:
        got = page_file.load(w.js(look_js()))
        now = kind_of(got, doi)
        if got and left and got.get("at") == left:
            if clock() - began >= STAYS_S:
                return "stayed", got
            now = "loading"
        if now == "pdf" or (now == "paper" and got.get("links")):
            return now, got
        state = (now, (got or {}).get("title"))
        if state != was:
            was, since = state, clock()
        page, kind = got or page, now
        if now != "loading" and clock() - since >= STAYS_S:
            return now, page
        sleep(STEP_S)
    return ("late" if kind == "loading" else kind), page


def _run(w, doi, folder, proxy, resumed, max_bytes, end, sleep, clock) -> dict:
    if not resumed:
        w.go(proxied(proxy, paper_address(doi)))
    kind, page = _settle(w, doi, end, sleep, clock)
    paper = page if kind == "paper" else {}
    why = ""
    if kind == "paper":
        links = page.get("links") or []
        here = [u for u in links if urlsplit(u)[:2] == urlsplit(page["at"])[:2]]
        for u in here:
            got = _read(w, u, max_bytes, end, clock)
            if got["ok"]:
                return _saved(got, folder, page, doi)
            why = got["said"]
        if not links:
            return {"status": "no_pdf", **_about(page), "said": f"the page of the paper on {_host(page)} offers no PDF"}
        # a page that only prepares the download, or a link to another site, is opened in the window as a person would
        first = links[0]
        w.go(first if _through(proxy, first) else proxied(proxy, first))
        kind, page = _settle(w, doi, end, sleep, clock, left=page["at"])
    if kind == "pdf":
        got = _read(w, "", max_bytes, end, clock)
        if got["ok"]:
            return _saved(got, folder, {**page, **{k: v for k, v in paper.items() if k != "at"}}, doi)
        why = got["said"]
    about = _about(paper or page)
    if kind == "check":
        return {"status": "bot_check", **about, "source": _host(page),
                "said": f"{_host(page)} wants to check that a person is there"}
    if kind == "sign_in":
        return {"status": "sign_in", **about, "source": _host(page), "said": f"{_host(page)} asks for a sign-in"}
    if paper or kind in ("pdf", "paper"):
        why = "its link opened no page, so the browser may have downloaded it" if kind == "stayed" else why
        return {"status": "no_pdf", **about,
                "said": f"the page of the paper opened and gave no PDF ({why or 'its link led to another page'})"}
    shown = f"{_host(page)} showed {page.get('title')!r}" if page.get("at") else "no page came"
    return {"status": "not_opened", "said": f"the page of the paper did not open in time, {shown}" if kind == "late"
            else f"the page of the paper did not open, {shown}"}


def _host(page: dict) -> str:
    return urlsplit(page.get("at") or "").hostname or "the site"


def _about(page: dict) -> dict:
    return {"title": page.get("paper"), "author": page.get("author"), "year": page.get("year"), "source": _host(page)}


def _read(w, address: str, max_bytes: int, end: float, clock) -> dict:
    got = page_file.read(w.js, address, starts=b"%PDF-", max_bytes=max_bytes, wait_s=max(1.0, end - clock()))
    if got["ok"] and b"%%EOF" not in got["data"][-2048:]:
        return {"ok": False, "why": "cut", "said": "the PDF ended early"}
    return got


def _saved(got: dict, folder: Path, page: dict, doi: str) -> dict:
    path = _write(folder, file_name(page, doi), got["data"])
    return {"status": "saved", **_about(page), "path": str(path), "size": got["length"], "sha256": got["sha256"],
            "address": _short(got.get("address")), "said": f"the PDF is saved ({got['length']} bytes)"}


def main(argv: list[str] | None = None) -> int:
    """`claude-human library-paper DOI --out FOLDER [--proxy ADDRESS] [--window ID]`. Prints the answer as JSON. Exit 0
    when the file is saved, 3 when a person has to pass a check first, 4 for any other answer, 2 for a wrong call."""
    import argparse   # noqa: PLC0415
    a = argparse.ArgumentParser(prog="claude-human library-paper", description=(__doc__ or "").split("\n\n")[0])
    a.add_argument("doi")
    a.add_argument("--out", required=True, help="the folder the PDF goes into")
    a.add_argument("--proxy", default=os.environ.get("CLAUDE_HUMAN_LIBRARY_PROXY", ""),
                   help="the library's proxy, such as https://proxy.library.example.edu/login?url= "
                        "(CLAUDE_HUMAN_LIBRARY_PROXY when not given)")
    a.add_argument("--window", help="go on in this window, after a person has passed its check")
    a.add_argument("--timeout", type=float, default=TOTAL_S)
    o = a.parse_args(argv)
    try:
        r = fetch(o.doi, o.out, proxy=o.proxy, window=o.window, timeout=o.timeout)
    except ValueError as e:
        a.error(str(e))
    print(json.dumps(r, indent=1, ensure_ascii=False))
    return {"saved": 0, "bot_check": 3}.get(r["status"], 4)
