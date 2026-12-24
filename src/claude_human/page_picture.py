"""A picture of a web page at a given width, a local HTML file included, in one command.

    claude-human page-picture report.html report.png --width 390

It is for looking at a page the way a phone or a laptop shows it, before anyone else does. The page is
drawn by Playwright's own Chromium with an empty profile, so it holds none of the person's sign-ins and opens
no window, and a local file is read from the disk as it is, with no web server in between.
"""
from __future__ import annotations

import os
import signal
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from . import process

#: the tallest page drawn whole, in CSS pixels; Chromium draws nothing useful past its texture limit
TALLEST = 16000


def address(page: str) -> str:
    """The address of `page`: an http or https address as it is, anything else a file on this computer."""
    if urlsplit(page).scheme in ("http", "https"):
        return page
    path = Path(page.removeprefix("file://")).expanduser()
    if not path.is_file():
        raise FileNotFoundError(f"there is no file {path}")
    return path.resolve().as_uri()


def _playwright():
    try:
        from playwright.sync_api import sync_playwright   # noqa: PLC0415
    except ImportError as e:
        raise RuntimeError("a page is drawn with Playwright, which is not installed. Install the extra "
                           "(pip install 'claude-human[pdf]') and then its browser (playwright install "
                           "chromium). Nothing was installed by this call") from e
    return sync_playwright


def _under(top: int, rows: dict) -> set[int]:
    """The processes `top` started, and theirs in turn."""
    found, more = set(), {top}
    while more:
        more = {pid for pid, row in rows.items() if row["ppid"] in more} - found
        found |= more
    return found


def _marked(pids: set[int], mark: str, *, arguments=process.arguments) -> set[int]:
    """Those of `pids` that were started with `mark` in their arguments. One whose arguments cannot be read is
    left out, so it is not ended.

    ⛔ Read from the kernel, never with `ps`: on a busy Mac `ps` did not answer in 10 seconds, so nothing was
    ended and every picture waited its half minute again."""
    return {pid for pid in pids if any(mark in a for a in arguments(pid) or ())}


def _end(mark: str, *, me: int | None = None, table: Callable[[], dict] = process.parents, marked=_marked,
         kill=os.kill) -> list[int]:
    """End the browser that was started with `mark` in its arguments, and what it started. Every other process
    of this program is left alone, another picture's browser included.

    ⛔ Headless Chromium on macOS can go on running after it was told to close. Playwright waits 30 seconds for
    it and only then ends it, so each picture took half a minute after it was already written."""
    try:
        rows = table()
    except (OSError, AttributeError):   # no such list on this system
        return []
    under = _under(me or os.getpid(), rows)
    browser = marked(under, mark) if under else set()
    ended = []
    for pid in sorted(browser.union(*(_under(top, rows) for top in browser))):
        try:
            kill(pid, signal.SIGKILL)
            ended.append(pid)
        except (ProcessLookupError, PermissionError):
            pass
    return ended


def _started(p, mark: str):
    """Playwright's Chromium, started with `mark` in its arguments (it passes over an argument it does not know)."""
    try:
        return p.chromium.launch(args=[f"--{mark}"])
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            raise RuntimeError("Playwright is installed and its browser is not. Install it with: playwright "
                               "install chromium. Nothing was installed by this call") from e
        raise RuntimeError(f"the browser did not start: {str(e).splitlines()[0]}") from e


def take(page: str, out: str, *, width: int = 390, height: int = 844, whole: bool = True, scale: float = 2.0,
         dark: bool = False, timeout: float = 30.0, playwright=None) -> dict:
    """Draw `page` at `width` CSS pixels into the PNG `out`. Returns {"path", "width", "height", "cut",
    "wide"}, the sizes in CSS pixels.

    `whole` draws the page to its end, at most TALLEST, and `cut` says when it was longer. Without it only
    the first screen of `height` is drawn. `wide` is how wide the content really is when it does not fit in
    `width` (a page that scrolls sideways on a phone), else None. Web fonts and images have loaded when the
    picture is taken; a page that never finishes loading is a TimeoutError."""
    to = _checked(out, width, height, scale)
    with _page(page, width=width, height=height, scale=scale, dark=dark, timeout=timeout, playwright=playwright) as tab:
        wide, tall = tab.evaluate(_SIZE)
        shown = min(max(tall, height), TALLEST) if whole else height
        # ⛔ the screen keeps its height while the whole page is drawn: a taller one would stretch every block
        # that is sized by the screen (100vh), and push what comes after it out of the picture
        tab.screenshot(path=str(to), full_page=whole, clip={"x": 0, "y": 0, "width": width, "height": shown})
    return {"path": str(to), "width": width, "height": shown, "cut": bool(whole and tall > TALLEST),
            "wide": wide if wide > width else None}


#: how wide and how tall the page is, in CSS pixels
_SIZE = "[document.documentElement.scrollWidth, document.documentElement.scrollHeight]"


def _checked(out: str, width: int, height: int, scale: float) -> Path:
    if width < 1 or height < 1 or scale <= 0:
        raise ValueError("width, height and scale are more than 0")
    if not out.lower().endswith(".png"):
        raise ValueError("the picture is a PNG, so give it a name that ends in .png")
    return Path(out).expanduser()


@contextmanager
def _page(page: str, *, width: int, height: int, scale: float, dark: bool, timeout: float, playwright) -> Iterator:
    """`page` open in a browser of its own, with its fonts and images loaded. The browser has ended afterwards."""
    url = address(page)
    mark = f"page-picture-{uuid.uuid4().hex}"
    with (playwright or _playwright())() as p:
        b = _started(p, mark)
        try:
            tab = b.new_context(viewport={"width": width, "height": height}, device_scale_factor=scale,
                                color_scheme="dark" if dark else "light").new_page()
            try:
                tab.goto(url, wait_until="load", timeout=timeout * 1000)
                tab.evaluate("document.fonts ? document.fonts.ready.then(() => true) : true")
            except Exception as e:
                if type(e).__name__ == "TimeoutError":
                    raise TimeoutError(f"{page} did not finish loading in {timeout:g} s") from e
                raise RuntimeError(f"{page} could not be opened: {str(e).splitlines()[0]}") from e
            yield tab
        finally:
            _end(mark)
            b.close()


#: what a page is made of, from its top to its end in CSS pixels: each line of text, each row of a table and each picture.
#: The third number is 1 for a heading (3 for the head of a table), which stands with what follows it, and 2 for a whole
#: table, paragraph or box, which is better not cut. What is fixed to the screen has no place of its own on the page
_SOLID = r"""() => {
  const out = [], top = window.scrollY;
  const add = (r, kind) => { if (r.height >= 1 && r.width >= 1) out.push([r.top + top, r.bottom + top, kind]); };
  const seen = (e) => {
    const s = getComputedStyle(e);
    return s.visibility !== "hidden" && s.display !== "none" && s.position !== "fixed";
  };
  for (const e of document.body.querySelectorAll("img,svg,canvas,video,iframe,object,tr,button,input,textarea,select,hr"))
    if (seen(e)) add(e.getBoundingClientRect(), e.closest("thead") || (e.tagName === "TR" && !e.querySelector("td")) ? 3 : 0);
  for (const e of document.body.querySelectorAll("*")) {
    const s = getComputedStyle(e), box = parseFloat(s.borderTopWidth) > 0 && parseFloat(s.borderBottomWidth) > 0;
    if ((box || e.matches("table,figure,pre,blockquote,p,li")) && seen(e)) add(e.getBoundingClientRect(), 2);
  }
  const words = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  while (words.nextNode()) {
    const n = words.currentNode, e = n.parentElement;
    if (!n.data.trim() || !e || !seen(e)) continue;
    const r = document.createRange(); r.selectNodeContents(n);
    for (const line of r.getClientRects()) add(line, e.closest("h1,h2,h3,h4,h5,h6") ? 1 : e.closest("thead") ? 3 : 0);
  }
  return out;
}"""


def _between(solid: list, tall: float) -> list[tuple[int, bool]]:
    """The middle of each space between two things of `solid`, and whether a heading comes after it. The space right under
    a heading is left out."""
    whole: list[list] = []   # what overlaps, and a heading with what follows it, joined into one
    for top, end, kind in sorted((max(0.0, a), min(float(tall), b), k) for a, b, k in solid if b > 0 and a < tall):
        last = whole[-1] if whole else None
        if last and (top < last[1] or last[2]):
            # a heading is over once something that is none ends below it
            last[2] = kind in (1, 3) if end >= last[1] else last[2]
            last[1] = max(last[1], end)
        else:
            whole.append([top, end, kind in (1, 3), kind == 1])
    return [(round((a[1] + b[0]) / 2), b[3]) for a, b in zip(whole, whole[1:]) if not a[2]]


def cuts(solid: list, tall: float, most: float) -> list[tuple[int, int]]:
    """Pure. Where a page of `tall` is cut into parts of at most `most`, as (top, end) of each part from top to end.

    `solid` is what stands on the page, each as (top, end, kind), as _SOLID reads it. A part begins with a heading where
    one is in reach, and else in the space between two things, as near as possible to parts of the same height. A table, a
    paragraph or a box (kind 2) is cut between its rows or lines only where no other place is left. What is taller than
    `most` has to be cut, so it says nothing about where."""
    if tall < 1 or most < 1:
        raise ValueError("a page and its parts are at least one pixel tall")
    fits = [x for x in solid if x[1] - x[0] <= most]
    kept, loose = _between(fits, tall), _between([x for x in fits if x[2] != 2], tall)
    choices = [[y for y, named in kept if named], [y for y, _ in kept], [y for y, _ in loose]]
    out, at = [], 0
    while tall - at > most:
        left = tall - at
        goal = at + left / -(-left // most)
        # a part under a third of the goal would be a strip, and is taken only when nothing else is there
        near = [[y for y in ways if at + least < y <= at + most] for least in ((goal - at) / 3, 0) for ways in choices]
        cut = min(next((ways for ways in near if ways), [int(at + most)]), key=lambda y: abs(y - goal))
        out.append((at, cut))
        at = cut
    return [*out, (at, round(tall))]


def take_parts(page: str, out: str, *, width: int = 390, height: int = 844, tallest: float = 2.0, scale: float = 2.0,
               dark: bool = False, timeout: float = 30.0, playwright=None) -> dict:
    """Draw `page` to its end as one PNG or several, each at most `tallest` times as tall as it is wide.

    A messaging app makes a picture smaller by its longer side, so a long page sent as one picture arrives too narrow to
    read. Several parts of a page stay as wide as a photo does. No part ends inside a line of text, a row of a table or
    a picture (cuts). A page whose content does not fit in `width` is drawn as wide as that content, because nobody can
    scroll a picture. Returns {"paths", "width", "heights", "cut"}, with the width it was drawn at: a page that fits in
    one part is `out` itself, and of several the first is `out` with "-1" before its ending."""
    to = _checked(out, width, height, scale)
    if tallest <= 0:
        raise ValueError("tallest is more than 0")
    with _page(page, width=width, height=height, scale=scale, dark=dark, timeout=timeout, playwright=playwright) as tab:
        wide, tall = tab.evaluate(_SIZE)
        if wide > width:
            width = wide
            tab.set_viewport_size({"width": width, "height": height})
            _, tall = tab.evaluate(_SIZE)
        parts = cuts(tab.evaluate(_SOLID), min(tall, TALLEST), width * tallest)
        paths = [to] if len(parts) == 1 else [to.with_name(f"{to.stem}-{n}{to.suffix}") for n in range(1, len(parts) + 1)]
        for path, (top, end) in zip(paths, parts):
            tab.screenshot(path=str(path), full_page=True, clip={"x": 0, "y": top, "width": width, "height": end - top})
    return {"paths": [str(p) for p in paths], "width": width, "heights": [end - top for top, end in parts],
            "cut": tall > TALLEST}
