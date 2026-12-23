"""A page drawn into a PNG. The arguments are tested without a browser, the drawing with Playwright when it is there."""
import os
import signal
import struct
import subprocess
import sys
import time
import zlib

import pytest

from claude_human import page_picture

PAGE = "<!doctype html><meta name=viewport content='width=device-width'><body style='margin:0'><div style='{}'>x</div>"


def test_a_local_file_and_an_address_are_told_apart(tmp_path):
    f = tmp_path / "a page.html"
    f.write_text("x")
    assert page_picture.address(str(f)) == f.resolve().as_uri() == page_picture.address(f"file://{f}")
    assert page_picture.address("https://example.org/a") == "https://example.org/a"
    with pytest.raises(FileNotFoundError, match="there is no file"):
        page_picture.address(str(tmp_path / "missing.html"))


@pytest.mark.parametrize("bad", [{"width": 0}, {"scale": 0}, {"out": "x.jpg"}])
def test_wrong_arguments_are_refused_before_a_browser_starts(bad, tmp_path):
    k = {"out": str(tmp_path / "x.png"), "playwright": lambda: pytest.fail("no browser"), **bad}
    with pytest.raises(ValueError):
        page_picture.take("https://example.org/", k.pop("out"), **k)


def test_a_process_whose_arguments_cannot_be_read_is_not_taken_for_the_browser():
    told = {1: None, 2: ["chrome", "--mark-1"], 3: ["chrome", "--mark-2"]}
    assert page_picture._marked({1, 2, 3}, "mark-1", arguments=told.get) == {2}


def test_only_the_browser_this_call_started_is_ended():
    # 10 is this program. 30 is Playwright's driver with the marked browser 31 and its helper 32. 40 is a shell another
    # thread started with a program under it, and 50 the driver of another picture with its own browser 51
    rows = {pid: {"ppid": parent} for pid, parent in
            {30: 10, 31: 30, 32: 31, 40: 10, 41: 40, 50: 10, 51: 50, 99: 1}.items()}
    asked, killed = [], []

    def marked(pids, mark):
        asked.append((set(pids), mark))
        return {31}
    assert page_picture._end("m", me=10, table=lambda: rows, marked=marked, kill=lambda pid, sig: killed.append(pid)) == [31, 32]
    assert killed == [31, 32] and asked == [({30, 31, 32, 40, 41, 50, 51}, "m")]

    def unreadable():
        raise OSError("no list")
    never = lambda *a, **k: pytest.fail("nothing to end")
    assert page_picture._end("m", me=10, table=unreadable, marked=never, kill=never) == []


@pytest.mark.skipif(sys.platform != "darwin", reason="the arguments are read from the macOS kernel")
def test_a_process_is_found_by_the_mark_in_its_arguments():
    p = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", *extra]) for extra in (["--mark-1"], [])]
    try:
        assert page_picture._marked({x.pid for x in p}, "mark-1") == {p[0].pid}
    finally:
        for x in p:
            x.kill()
            x.wait()


def test_a_missing_browser_is_said_in_words(tmp_path):
    class NoBrowser:
        chromium = property(lambda self: self)

        def launch(self, **k):
            raise Exception("BrowserType.launch: Executable doesn't exist at /x\nLooks like it was just installed")

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    with pytest.raises(RuntimeError, match="playwright install chromium"):
        page_picture.take("https://example.org/", str(tmp_path / "x.png"), playwright=NoBrowser)


def _drawn(tmp_path, style, **k):
    pytest.importorskip("playwright.sync_api")
    f, out = tmp_path / "p.html", tmp_path / "p.png"
    f.write_text(PAGE.format(style))
    try:
        got = page_picture.take(str(f), str(out), **k)
    except Exception as e:
        if "playwright install chromium" in str(e):
            pytest.skip("Playwright has no browser installed")
        raise
    return got, struct.unpack(">II", out.read_bytes()[16:24])


def test_a_long_page_is_drawn_whole_at_the_width_asked_for(tmp_path):
    got, size = _drawn(tmp_path, "height:2000px")
    waited = time.time() - (tmp_path / "p.png").stat().st_mtime
    assert waited < 25, f"the browser was waited for {waited:.0f} s after the picture was written"
    assert (got["width"], got["height"], got["cut"], got["wide"]) == (390, 2000, False, None) and size == (780, 4000)


def test_only_the_first_screen_and_a_page_too_wide_for_the_phone(tmp_path):
    got, size = _drawn(tmp_path, "height:2000px;width:700px", whole=False, scale=1)
    assert got["wide"] == 700 and size == (390, 844)


def _pixel(png, x, y):
    """The colour of one pixel of an 8-bit RGB or RGBA picture, read with the standard library alone."""
    data, at, idat, head = png.read_bytes(), 8, b"", None
    while at < len(data):
        n, kind = struct.unpack(">I4s", data[at:at + 8])
        body = data[at + 8:at + 8 + n]
        head = struct.unpack(">IIBB", body[:10]) if kind == b"IHDR" else head
        idat += body if kind == b"IDAT" else b""
        at += n + 12
    wide, each = head[0], {2: 3, 6: 4}[head[3]]
    raw, line = zlib.decompress(idat), bytearray(wide * each)
    for row in range(y + 1):
        start = row * (wide * each + 1)
        how, now = raw[start], bytearray(raw[start + 1:start + 1 + wide * each])
        for i in range(len(now)):
            left, up = now[i - each] if i >= each else 0, line[i]
            corner = line[i - each] if i >= each else 0
            guess = left + up - corner
            near = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))[2]
            now[i] = (now[i] + (0, left, up, (left + up) // 2, near)[how]) & 255
        line = now
    return tuple(line[x * each:x * each + 3])


def test_a_block_as_tall_as_the_screen_keeps_that_height_in_the_whole_picture(tmp_path):
    # the page was drawn on a screen as tall as itself, so the block grew over everything after it
    got, size = _drawn(tmp_path, "height:100vh;background:#00f'></div><div style='height:600px;background:#f00", scale=1)
    assert got["height"] == 1444 and size == (390, 1444)
    assert _pixel(tmp_path / "p.png", 200, 400) == (0, 0, 255) and _pixel(tmp_path / "p.png", 200, 1200) == (255, 0, 0)


def test_another_process_of_the_program_goes_on_while_a_picture_is_drawn(tmp_path):
    sync = pytest.importorskip("playwright.sync_api").sync_playwright
    other = []

    def starts_one_more():
        other.append(subprocess.Popen(["/bin/sh", "-c", "sleep 60; true"], start_new_session=True))
        return sync()
    try:
        _drawn(tmp_path, "height:100px", playwright=starts_one_more)
        time.sleep(0.2)
        assert other[0].poll() is None, "the clean-up ended a process that is no browser"
    finally:
        for p in other:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
