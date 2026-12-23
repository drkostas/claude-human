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
from collections.abc import Callable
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
    if width < 1 or height < 1 or scale <= 0:
        raise ValueError("width, height and scale are more than 0")
    if not out.lower().endswith(".png"):
        raise ValueError("the picture is a PNG, so give it a name that ends in .png")
    url, to = address(page), Path(out).expanduser()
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
            wide, tall = tab.evaluate("[document.documentElement.scrollWidth, document.documentElement.scrollHeight]")
            shown = min(max(tall, height), TALLEST) if whole else height
            # ⛔ the screen keeps its height while the whole page is drawn: a taller one would stretch every block
            # that is sized by the screen (100vh), and push what comes after it out of the picture
            tab.screenshot(path=str(to), full_page=whole, clip={"x": 0, "y": 0, "width": width, "height": shown})
        finally:
            _end(mark)
            b.close()
    return {"path": str(to), "width": width, "height": shown, "cut": bool(whole and tall > TALLEST),
            "wide": wide if wide > width else None}
