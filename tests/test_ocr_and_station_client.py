"""OCR lines picked by words and place, and the station client's requests, without a screen."""
import http.client
import io
import json
import urllib.error

from claude_human import ocr
from claude_human.station import client

FOUND = [
    {"text": "Search", "x": 0.05, "y": 0.04, "w": 0.1, "h": 0.03},
    {"text": "Parcel  co", "x": 0.06, "y": 0.20, "w": 0.15, "h": 0.03},
    {"text": "Parcel Co", "x": 0.45, "y": 0.03, "w": 0.15, "h": 0.03},
    {"text": "Your parcel waits", "x": 0.45, "y": 0.50, "w": 0.3, "h": 0.03},
]


def test_find_matches_words_exactly_and_by_side():
    assert [d["x"] for d in ocr.find(FOUND, "parcel co")] == [0.06, 0.45], "spaces and case aside"
    assert [d["x"] for d in ocr.find(FOUND, "Parcel Co", right=0.35)] == [0.06], "the left column only"
    assert ocr.find(FOUND, "Parcel") == []


def test_in_band_and_middle():
    top = ocr.in_band(FOUND, 0.0, 0.1, left=0.35)
    assert [d["text"] for d in top] == ["Parcel Co"], "the header band on the right"
    assert ocr.middle(FOUND[0]) == (0.1, 0.055)


def test_reading_order_is_rows_then_left_to_right():
    rows = ocr._order([{"text": "b", "x": 0.5, "y": 0.104, "w": 0.1, "h": 0.02},
                       {"text": "a", "x": 0.1, "y": 0.1, "w": 0.1, "h": 0.02},
                       {"text": "c", "x": 0.1, "y": 0.3, "w": 0.1, "h": 0.02}])
    assert [d["text"] for d in rows] == ["a", "b", "c"]


def test_lines_of_something_unreadable_is_none(tmp_path):
    bad = tmp_path / "x.png"
    bad.write_bytes(b"not a picture")
    assert ocr.lines(bad) in (None, [])


class Resp(io.BytesIO):
    def __init__(self, body: bytes, headers=None):
        super().__init__(body)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def recorder(answer: bytes = b'{"ok": true}', headers=None):
    seen = []

    def opener(req, timeout=None):
        seen.append(req)
        return Resp(answer, headers)
    return seen, opener


def test_click_posts_the_station_input_with_the_token():
    seen, opener = recorder()
    assert client.click(42, 0.25, 0.5, token="t0k", station="http://192.0.2.1:8789/", opener=opener) == {"ok": True}
    req = seen[0]
    assert req.full_url == "http://192.0.2.1:8789/input" and req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer t0k"
    assert json.loads(req.data) == {"type": "click", "window": 42, "x": 0.25, "y": 0.5}
    client.click(42, 0.1, 0.1, double=True, token="t", opener=opener)
    assert json.loads(seen[1].data)["type"] == "dblclick"


def test_scroll_key_and_text_messages():
    seen, opener = recorder()
    client.scroll(7, 300, token="t", opener=opener)
    client.key(7, 53, token="t", opener=opener)
    client.text(7, "hello", token="t", opener=opener)
    assert [json.loads(r.data)["type"] for r in seen] == ["scroll", "key", "text"]
    assert json.loads(seen[0].data)["dy"] == 300 and json.loads(seen[1].data)["code"] == 53


def test_a_refusal_keeps_the_stations_words_and_an_unreachable_station_says_so():
    def refusing(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 409, "no", {}, io.BytesIO(b'{"detail": "covered"}'))
    assert client.click(1, 0.5, 0.5, token="t", opener=refusing) == {"ok": False, "detail": "covered"}

    def down(req, timeout=None):
        raise OSError("refused")
    got = client.click(1, 0.5, 0.5, token="t", opener=down)
    assert got["ok"] is False and "did not answer" in got["detail"]


def test_shot_returns_the_jpeg_and_its_size():
    seen, opener = recorder(b"\xff\xd8jpeg", {"X-Frame-Size": "1085x682"})
    assert client.shot(9, token="t", opener=opener) == (b"\xff\xd8jpeg", 1085, 682)
    assert seen[0].full_url.endswith("/shot?window=9") and seen[0].get_method() == "GET"
    client.shot(9, token="t", full=True, opener=opener)
    assert seen[1].full_url.endswith("/shot?window=9&full=1"), "a full shot is asked for by name"

    def missing(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b"{}"))
    assert client.shot(9, token="t", opener=missing) is None


def test_lines_reads_a_drawn_picture_with_its_place(tmp_path):
    import pytest
    appkit = pytest.importorskip("AppKit")
    pytest.importorskip("Vision")
    from Foundation import NSMakePoint, NSMakeRect, NSMakeSize
    img = appkit.NSImage.alloc().initWithSize_(NSMakeSize(600, 300))
    img.lockFocus()
    appkit.NSColor.whiteColor().set()
    appkit.NSRectFill(NSMakeRect(0, 0, 600, 300))
    attrs = {appkit.NSFontAttributeName: appkit.NSFont.systemFontOfSize_(28),
             appkit.NSForegroundColorAttributeName: appkit.NSColor.blackColor()}
    appkit.NSString.stringWithString_("Parcel Co").drawAtPoint_withAttributes_(NSMakePoint(40, 230), attrs)
    appkit.NSString.stringWithString_("Bottom line").drawAtPoint_withAttributes_(NSMakePoint(40, 60), attrs)
    img.unlockFocus()
    rep = appkit.NSBitmapImageRep.imageRepWithData_(img.TIFFRepresentation())
    path = tmp_path / "drawn.png"
    rep.representationUsingType_properties_(appkit.NSPNGFileType, None).writeToFile_atomically_(str(path), True)
    got = ocr.lines(path)
    assert [d["text"] for d in got] == ["Parcel Co", "Bottom line"], "top first: the origin is the top left"
    assert got[0]["y"] < 0.3 < 0.6 < got[1]["y"]
    assert ocr.lines_of(path.read_bytes()) == got, "the same picture read from memory gives the same lines"


# --- click_words: read the window, click the one matching line inside a box, read it again

BUTTON = {"text": "Save and Continue", "x": 0.60, "y": 0.70, "w": 0.20, "h": 0.04}
OUTSIDE = {"text": "Save and Continue", "x": 0.10, "y": 0.10, "w": 0.20, "h": 0.04}
FRAME = (0.5, 0.5, 1.0, 1.0)


def station_stub(size="800x600"):
    """An opener that answers /shot with a picture and /input with ok, and keeps the inputs."""
    inputs = []

    def opener(req, timeout=None):
        if "/shot" in req.full_url:
            return Resp(b"\xff\xd8jpeg", {"X-Frame-Size": size})
        inputs.append(json.loads(req.data))
        return Resp(b'{"ok": true}')
    return inputs, opener


def reads(*pages):
    """A stand-in for ocr.lines_of that answers each read with the next page of lines."""
    left = list(pages)

    def read(data):
        assert data == b"\xff\xd8jpeg", "it reads the picture the station sent, as bytes in memory"
        return left.pop(0)
    return read


def test_click_words_clicks_the_one_line_inside_the_box_and_sees_the_change():
    inputs, opener = station_stub()
    got = client.click_words(5, "save and continue", token="t", within=FRAME, opener=opener, sleep=lambda s: None,
                             read=reads([OUTSIDE, BUTTON], [OUTSIDE, {"text": "Thank you", "x": 0.6, "y": 0.7,
                                                                       "w": 0.2, "h": 0.04}]))
    assert got["ok"] and got["changed"] and got["found"] == 1
    assert inputs == [{"type": "click", "window": 5, "x": 0.7, "y": 0.72}], "the middle of the line in the box"
    assert got["at"] == [0.7, 0.72]


def test_click_words_clicks_the_same_place_at_any_frame_size():
    """The box and the click are fractions of the window, so a bigger picture gives the same press."""
    after = {"text": "Thank you", "x": 0.6, "y": 0.7, "w": 0.2, "h": 0.04}
    presses = {}
    for size in ("800x600", "1600x1200"):
        inputs, opener = station_stub(size)
        client.click_words(5, "save and continue", token="t", within=FRAME, opener=opener, sleep=lambda s: None,
                           read=reads([OUTSIDE, BUTTON], [OUTSIDE, after]))
        presses[size] = inputs
    assert presses["800x600"] == presses["1600x1200"]
    assert [(p["x"], p["y"]) for p in presses["1600x1200"]] == [(0.7, 0.72)]


def test_click_words_clicks_nothing_when_no_line_or_two_lines_match_in_the_box():
    inputs, opener = station_stub()
    none = client.click_words(5, "Save and Continue", token="t", within=FRAME, opener=opener,
                              read=reads([OUTSIDE]))
    assert not none["ok"] and none["found"] == 0 and "no line inside the box" in none["detail"]
    twin = dict(BUTTON, y=0.80)
    two = client.click_words(5, "Save and Continue", token="t", within=FRAME, opener=opener,
                             read=reads([BUTTON, twin]))
    assert not two["ok"] and two["found"] == 2 and "none is clicked" in two["detail"]
    assert inputs == [], "nothing is pressed on a guess"


def test_click_words_says_a_click_that_changed_nothing_is_not_ok():
    inputs, opener = station_stub()
    got = client.click_words(5, "Save and Continue", token="t", within=FRAME, opener=opener, sleep=lambda s: None,
                             read=reads([BUTTON], [BUTTON]))
    assert len(inputs) == 1 and not got["ok"] and got["changed"] is False
    assert "landed on nothing" in got["detail"]


def test_click_words_keeps_the_stations_refusal_and_needs_a_picture():
    def covered(req, timeout=None):
        if "/shot" in req.full_url:
            return Resp(b"\xff\xd8jpeg", {"X-Frame-Size": "800x600"})
        raise urllib.error.HTTPError(req.full_url, 409, "no", {}, io.BytesIO(b'{"detail": "covered"}'))
    got = client.click_words(5, "Save and Continue", token="t", within=FRAME, opener=covered, read=reads([BUTTON]))
    assert not got["ok"] and "covered" in got["detail"]

    def no_shot(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b"{}"))
    missing = client.click_words(5, "Save and Continue", token="t", opener=no_shot, read=reads())
    assert not missing["ok"] and missing["found"] == 0 and "could not be captured" in missing["detail"]


def test_click_words_writes_no_picture_to_disk(monkeypatch):
    """A shot can show what a person typed, so it is read in memory and never saved, even for a moment."""
    import tempfile

    def no_files(*a, **k):
        raise AssertionError("a shot was written to a file")
    monkeypatch.setattr(tempfile, "mkstemp", no_files)
    monkeypatch.setattr(tempfile, "NamedTemporaryFile", no_files)
    inputs, opener = station_stub()
    got = client.click_words(5, "save and continue", token="t", within=FRAME, opener=opener, sleep=lambda s: None,
                             read=reads([BUTTON], [{"text": "Thank you", "x": 0.6, "y": 0.7, "w": 0.2, "h": 0.04}]))
    assert got["ok"] and got["found"] == 1


def test_lines_of_something_unreadable_in_memory_is_none():
    assert ocr.lines_of(b"not a picture") in (None, [])


# --- find_words: the same read and match as click_words, without the click

def test_find_words_counts_the_exact_lines_inside_the_box_and_sends_no_input():
    other = {"text": "Cancel", "x": 0.60, "y": 0.60, "w": 0.10, "h": 0.04}
    near = dict(BUTTON, text="Save and Contlnue")
    longer = dict(BUTTON, text="Save and Continue later")
    twin = dict(BUTTON, y=0.80)
    for page, want in (([], {"found": 0, "lines": 0}),
                       ([other], {"found": 0, "lines": 1}),
                       ([OUTSIDE, other, BUTTON], {"found": 1, "lines": 2}),
                       ([OUTSIDE, BUTTON, twin], {"found": 2, "lines": 2}),
                       ([OUTSIDE], {"found": 0, "lines": 0}),
                       ([near], {"found": 0, "lines": 1}),
                       ([longer], {"found": 0, "lines": 1})):
        inputs, opener = station_stub()
        got = client.find_words(5, "save and  continue", token="t", within=FRAME, opener=opener, read=reads(page))
        assert got == want, page
        assert inputs == [], "looking presses nothing"


def test_find_words_asks_only_for_one_full_shot():
    seen, opener = recorder(b"\xff\xd8jpeg", {"X-Frame-Size": "800x600"})
    client.find_words(5, "Save and Continue", token="t", within=FRAME, opener=opener, read=reads([BUTTON]))
    assert [(r.get_method(), r.full_url.split("/")[-1]) for r in seen] == [("GET", "shot?window=5&full=1")]


def test_find_words_without_a_picture_or_a_reading_is_none_and_not_zero():
    def no_shot(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "no", {}, io.BytesIO(b"{}"))
    unknown = {"found": None, "lines": 0}
    assert client.find_words(5, "Save", token="t", within=FRAME, opener=no_shot, read=reads()) == unknown
    inputs, opener = station_stub()
    assert client.find_words(5, "Save", token="t", within=FRAME, opener=opener, read=reads(None)) == unknown
    assert inputs == []


def test_a_shot_cut_off_halfway_is_no_picture():
    class Cut(Resp):
        def read(self, *a):
            raise http.client.IncompleteRead(b"\xff\xd8")

    def opener(req, timeout=None):
        return Cut(b"", {"X-Frame-Size": "800x600"})
    assert client.shot(5, token="t", full=True, opener=opener) is None
    got = client.find_words(5, "Save", token="t", within=FRAME, opener=opener, read=reads())
    assert got == {"found": None, "lines": 0}


def test_find_words_and_click_words_agree_on_the_same_picture():
    twin = dict(BUTTON, y=0.80)
    for page in ([], [OUTSIDE], [BUTTON], [BUTTON, twin], [dict(BUTTON, text="Save and Contlnue")]):
        inputs, opener = station_stub()
        kw = {"token": "t", "within": FRAME, "opener": opener}
        looked = client.find_words(5, "Save and Continue", read=reads(page), **kw)
        clicked = client.click_words(5, "Save and Continue", read=reads(page, []), sleep=lambda s: None, **kw)
        assert looked["found"] == clicked["found"]
        assert len(inputs) == (1 if looked["found"] == 1 else 0)


def test_find_words_writes_nothing_to_disk_and_keeps_the_pictures_text_to_itself(monkeypatch, capfd, caplog):
    import builtins
    import os
    import tempfile
    caplog.set_level(0)
    typed = {"text": "a typed value", "x": 0.6, "y": 0.6, "w": 0.2, "h": 0.04}

    def no_files(*a, **k):
        raise AssertionError("a file was opened")
    inputs, opener = station_stub()
    with monkeypatch.context() as m:
        for where, name in ((tempfile, "mkstemp"), (tempfile, "NamedTemporaryFile"), (builtins, "open"), (os, "open")):
            m.setattr(where, name, no_files)
        got = client.find_words(5, "Save and Continue", token="t", within=FRAME, opener=opener,
                                read=reads([typed, BUTTON]))
    assert got == {"found": 1, "lines": 2}, "numbers only"
    out, err = capfd.readouterr()
    assert "typed value" not in out + err + caplog.text
