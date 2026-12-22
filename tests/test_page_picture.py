"""A page drawn into a PNG. The arguments are tested without a browser, the drawing with Playwright when it is there."""
import struct
import time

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


def test_only_the_browser_this_call_started_is_ended():
    # 10 is this program, 20 an older child with its own browser, 30 the new driver, 31 and 32 its browser
    rows = {20: 10, 21: 20, 30: 10, 31: 30, 32: 31, 99: 1}
    table = lambda: {pid: {"ppid": parent} for pid, parent in rows.items()}   # noqa: E731
    killed = []
    before = {20, 21}
    assert page_picture._end(before, me=10, table=table, kill=lambda pid, sig: killed.append(pid)) == [31, 32]
    assert killed == [31, 32]

    def unreadable():
        raise OSError("no list")
    assert page_picture._end(set(), me=10, table=unreadable, kill=lambda *a: pytest.fail("nothing to end")) == []


def _drawn(tmp_path, style, **k):
    pytest.importorskip("playwright.sync_api")
    f, out = tmp_path / "p.html", tmp_path / "p.png"
    f.write_text(PAGE.format(style))
    try:
        got = page_picture.take(str(f), str(out), **k)
    except Exception as e:
        if "Executable doesn't exist" in str(e):
            pytest.skip("Playwright has no browser installed")
        raise
    return got, struct.unpack(">II", out.read_bytes()[16:24])


def test_a_long_page_is_drawn_whole_at_the_width_asked_for(tmp_path):
    began = time.monotonic()
    got, size = _drawn(tmp_path, "height:2000px")
    assert time.monotonic() - began < 28, "the browser was waited for after the picture was written"
    assert (got["width"], got["height"], got["cut"], got["wide"]) == (390, 2000, False, None) and size == (780, 4000)


def test_only_the_first_screen_and_a_page_too_wide_for_the_phone(tmp_path):
    got, size = _drawn(tmp_path, "height:2000px;width:700px", whole=False, scale=1)
    assert got["wide"] == 700 and size == (390, 844)
