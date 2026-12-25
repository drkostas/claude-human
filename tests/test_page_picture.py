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
    pids = {x.pid for x in p}
    try:
        # a framework Python starts itself a second time, and for some milliseconds the kernel has no arguments for it
        until = time.monotonic() + 10
        while len(page_picture._marked(pids, "time.sleep(60)")) < 2 and time.monotonic() < until:
            time.sleep(0.01)
        assert page_picture._marked(pids, "mark-1") == {p[0].pid}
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


def test_a_page_is_cut_between_things_into_parts_of_about_the_same_height():
    lines = [(y, y + 20, 0) for y in range(0, 1000, 30)]
    got = page_picture.cuts(lines, 1000, 400)
    assert got == [(0, 325), (325, 655), (655, 1000)]
    assert all(not (a < end < b) for _, end in got[:-1] for a, b, _ in lines)


def test_a_page_that_just_fits_stays_whole_and_one_pixel_more_is_cut():
    assert page_picture.cuts([(0, 190, 0), (210, 400, 0)], 400, 400) == [(0, 400)]
    assert page_picture.cuts([(0, 190, 0), (210, 401, 0)], 401, 400) == [(0, 200), (200, 401)]


def test_a_heading_goes_with_what_follows_it():
    # the middle of the page is right under the heading, where the space is too
    things = [(0, 270, 0), (280, 300, 1), (302, 320, 1), (330, 600, 0)]
    assert page_picture.cuts(things, 600, 400) == [(0, 275), (275, 600)]
    # the same page with plain words in the heading's place is cut there
    assert page_picture.cuts([(a, b, 0) for a, b, _ in things], 600, 400)[0] == (0, 301)


def test_a_part_begins_with_a_heading_where_one_is_in_reach():
    # a picture, its caption, and then the next heading. The middle of the page is nearer to the caption
    page = [(0, 280, 0), (290, 310, 0), (380, 400, 1), (410, 600, 0)]
    assert page_picture.cuts(page, 600, 400) == [(0, 345), (345, 600)]
    assert page_picture.cuts([(a, b, 0) for a, b, _ in page], 600, 400)[0] == (0, 285)


def test_a_drawing_behind_the_whole_page_does_not_hide_the_spaces_on_it():
    assert page_picture.cuts([(0, 900, 0), (0, 380, 0), (400, 900, 2)], 900, 600)[0] == (0, 390)


def test_a_table_is_kept_whole_while_there_is_another_place_and_is_cut_between_its_rows_when_not():
    rows = [(y, y + 30, 3 if y == 300 else 0) for y in range(300, 600, 30)]
    page = [(0, 20, 0), (200, 220, 0), *rows, (620, 640, 0)]
    assert page_picture.cuts(page, 640, 400)[0] == (0, 360), "the end of a row is nearest, and not the one under the head"
    assert page_picture.cuts([*page, (300, 600, 2)], 640, 400)[0] == (0, 260)
    # taller than a part, with its head at the top: it is cut between two rows, and not under the head
    long = [(y, y + 30, 3 if y == 0 else 0) for y in range(0, 900, 30)]
    got = page_picture.cuts([*long, (0, 900, 2)], 900, 400)
    assert got == [(0, 300), (300, 600), (600, 900)]


def test_a_thing_taller_than_a_part_is_cut_and_a_thin_strip_is_no_part():
    assert page_picture.cuts([(0, 900, 0)], 900, 400) == [(0, 400), (400, 800), (800, 900)]
    # a part of 25 pixels is a strip, so it is taken only when the picture after it would be cut otherwise
    page = [(0, 20, 0), (30, 430, 0), (440, 850, 0)]
    assert page_picture.cuts(page, 850, 420) == [(0, 25), (25, 435), (435, 850)]
    assert page_picture.cuts(page, 850, 440) == [(0, 435), (435, 850)]
    assert page_picture.cuts([], 500, 300) == [(0, 300), (300, 500)]
    with pytest.raises(ValueError):
        page_picture.cuts([], 500, 0)


def test_a_long_page_is_drawn_in_parts_that_cut_no_picture(tmp_path):
    pytest.importorskip("playwright.sync_api")
    f = tmp_path / "p.html"
    red, blue = ("<div style='height:40px'></div><h2 style='margin:0'>A name</h2><img style='display:block;width:390px;height:500px' "
                 f"src=\"data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg'%3E%3Crect width='999' height='999' fill='{c}'/%3E%3C/svg%3E\">"
                 for c in ("red", "blue"))
    f.write_text("<!doctype html><body style='margin:0'>" + red + blue + "</body>")
    try:
        got = page_picture.take_parts(str(f), str(tmp_path / "p.png"), tallest=1.8, scale=1)
    except Exception as e:
        if "playwright install chromium" in str(e):
            pytest.skip("Playwright has no browser installed")
        raise
    assert [os.path.basename(p) for p in got["paths"]] == ["p-1.png", "p-2.png"] and not (tmp_path / "p.png").exists()
    first, second = got["heights"]
    assert 500 < first < 610 and (got["width"], got["cut"]) == (390, False)
    assert _pixel(tmp_path / "p-1.png", 200, first - 60)[:3] == (255, 0, 0)
    assert _pixel(tmp_path / "p-2.png", 380, 2) == (255, 255, 255), "the second begins with the space above its name"
    assert _pixel(tmp_path / "p-2.png", 200, second - 5) == (0, 0, 255)


def test_a_page_wider_than_the_phone_is_drawn_as_wide_as_it_is(tmp_path):
    pytest.importorskip("playwright.sync_api")
    f = tmp_path / "p.html"
    f.write_text(PAGE.format("height:300px;width:700px"))
    try:
        got = page_picture.take_parts(str(f), str(tmp_path / "p.png"), scale=1)
    except Exception as e:
        if "playwright install chromium" in str(e):
            pytest.skip("Playwright has no browser installed")
        raise
    assert got["paths"] == [str(tmp_path / "p.png")] and got["width"] == 700
    assert struct.unpack(">II", (tmp_path / "p.png").read_bytes()[16:24])[0] == 700
