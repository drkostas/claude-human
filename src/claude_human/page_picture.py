"""A picture of a web page at a given width, a local HTML file included, in one command.

    claude-human page-picture report.html report.png --width 390

It is for looking at a page the way a phone or a laptop shows it, before anyone else does. The page is
drawn by Playwright's own Chromium with an empty profile, so it holds none of the person's sign-ins and opens
no window, and a local file is read from the disk as it is, with no web server in between.
"""
from __future__ import annotations

import os
import signal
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


def _under(me: int, table: Callable[[], dict]) -> set[int]:
    """The processes this one started, and theirs in turn, or none when the list cannot be read."""
    try:
        rows = table()
    except (OSError, AttributeError):   # no such list on this system
        return set()
    found, more = set(), {me}
    while more:
        more = {pid for pid, row in rows.items() if row["ppid"] in more} - found
        found |= more
    return found


def _end(before: set[int], *, me: int | None = None, table=process.parents, kill=os.kill) -> list[int]:
    """End the browser this call started: every process under this one that `before` did not hold and whose
    parent is new as well (the driver Playwright starts is the parent, and it stays to close the session).

    ⛔ Headless Chromium on macOS can go on running after it was told to close. Playwright waits 30 seconds for
    it and only then ends it, so each picture took half a minute after it was already written."""
    new = _under(me or os.getpid(), table) - before
    rows = table() if new else {}
    ended = []
    for pid in sorted(new):
        if rows.get(pid, {}).get("ppid") in new:
            try:
                kill(pid, signal.SIGKILL)
                ended.append(pid)
            except (ProcessLookupError, PermissionError):
                pass
    return ended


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
    before = _under(os.getpid(), process.parents)
    with (playwright or _playwright())() as p:
        b = p.chromium.launch()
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
            if shown != height:
                tab.set_viewport_size({"width": width, "height": shown})
            tab.screenshot(path=str(to))
        finally:
            _end(before)
            b.close()
    return {"path": str(to), "width": width, "height": shown, "cut": bool(whole and tall > TALLEST),
            "wide": wide if wide > width else None}
