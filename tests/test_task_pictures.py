"""Pictures for a task: stored by content, shrunk on macOS, handed back only by id."""
import base64
import os
import shutil
import struct
import threading
import time
import zlib

import pytest

from claude_human.tasks import pictures


def png(width: int, height: int) -> bytes:
    """A grey PNG of this size, written by hand so the tests need no imaging library."""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    rows = b"".join(b"\x00" + b"\x80" * width for _ in range(height))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


@pytest.fixture()
def store_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(pictures.ENV_FOLDER, str(tmp_path / "pics"))
    return tmp_path / "pics"


def test_a_picture_is_stored_by_its_content_and_read_back_by_id(tmp_path, store_dir):
    src = tmp_path / "front.png"
    src.write_bytes(png(40, 20))
    p = pictures.store(src)
    assert p["name"] == "front.png" and len(p["id"]) == 64
    assert pictures.store(src)["id"] == p["id"] and len(list(store_dir.iterdir())) == 1
    uri = pictures.data_uri(p["id"])
    assert uri.startswith("data:image/png;base64,")
    assert base64.b64decode(uri.split(",", 1)[1]) == src.read_bytes()
    assert oct((store_dir / f"{p['id']}.png").stat().st_mode & 0o777) == "0o600"


def test_the_shrink_keeps_the_longest_side(tmp_path, store_dir):
    if shutil.which("sips") is None:
        pytest.skip("sips is macOS only")
    src = tmp_path / "wide.png"
    src.write_bytes(png(3200, 400))
    p = pictures.store(src, max_side=800)
    assert (p["width"], p["height"]) == (800, 100)
    assert pictures.data_uri(p["id"]).startswith("data:image/png;base64,")


@pytest.mark.parametrize("data, why", [
    (b"not a picture at all", "is not a PNG"),
    (b"%PDF-1.7\n", "is not a PNG"),
])
def test_what_is_not_a_picture_is_refused(tmp_path, store_dir, data, why):
    src = tmp_path / "x.png"            # the name says png, the bytes decide
    src.write_bytes(data)
    with pytest.raises(pictures.NotAPicture, match=why):
        pictures.store(src)
    with pytest.raises(pictures.NotAPicture, match="is not a file"):
        pictures.store(tmp_path / "missing.png")


def test_only_an_id_of_its_own_form_reads_a_file(tmp_path, store_dir):
    (tmp_path / "secret.png").write_bytes(png(2, 2))
    for bad in ("../secret", "../../etc/passwd", "a" * 63, "A" * 64, "", "0" * 64):
        assert pictures.data_uri(bad) is None


def test_paths_named_in_a_text_are_found_once_each(tmp_path):
    a, b = tmp_path / "card-v7.png", tmp_path / "plate.JPG"
    a.write_bytes(png(2, 2))
    b.write_bytes(b"\xff\xd8\xff\xe0" + b"\x00" * 20)
    (tmp_path / "fake.png").write_bytes(b"text")
    text = (f"The card is ready (picture at {a} and on the bench). Compare {b}, then {a} again. "
            f"Not these: {tmp_path / 'missing.png'}, {tmp_path / 'fake.png'}, http://example.org/x.png.")
    assert pictures.paths_in(text) == [str(a), str(b)]
    assert pictures.paths_in("") == [] and pictures.paths_in(None) == []


def test_a_large_picture_has_a_small_copy_made_once(tmp_path, store_dir):
    if shutil.which("sips") is None:
        pytest.skip("sips is macOS only")
    import os
    rows = b"".join(b"\x00" + os.urandom(1200) for _ in range(1200))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    big = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1200, 1200, 8, 0, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    src = tmp_path / "noisy.png"
    src.write_bytes(big)
    p = pictures.store(src, max_side=1600)
    small = pictures.thumb(p["id"], 300)
    assert small.parent.name == "thumbs" and small.suffix == ".jpg"
    assert small.stat().st_size < p["bytes"] / 5
    assert pictures.content_type(small) == "image/jpeg"
    mtime = small.stat().st_mtime_ns
    assert pictures.thumb(p["id"], 300) == small and small.stat().st_mtime_ns == mtime


def test_a_small_picture_is_its_own_copy_and_a_bad_id_has_none(tmp_path, store_dir):
    src = tmp_path / "tiny.png"
    src.write_bytes(png(40, 20))
    p = pictures.store(src)
    assert pictures.thumb(p["id"]) == store_dir / f"{p['id']}.png"
    assert pictures.thumb("../../etc/passwd") is None
    assert pictures.thumb("0" * 64) is None


@pytest.mark.skipif(shutil.which("sips") is None, reason="needs sips (macOS)")
def test_a_picture_small_enough_for_a_card_still_gets_a_smaller_copy(tmp_path, store_dir):
    # a noisy picture that is under the size a card keeps, and far over what a copy of 400 pixels needs
    import os as _os
    w, h = 200, 170
    rows = b"".join(b"\x00" + _os.urandom(3 * w) for _ in range(h))
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    src = tmp_path / "noisy.png"
    src.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))
    p = pictures.store(src)
    assert pictures._keep_bytes(400) < p["bytes"] < pictures.THUMB_KEEP_BYTES
    assert pictures.thumb(p["id"]).parent == store_dir                     # the card shows it as it is
    small = pictures.thumb(p["id"], 400)
    assert small.parent.name == "thumbs" and small.stat().st_size < p["bytes"]


def test_what_a_copy_may_keep_follows_its_size():
    assert pictures._keep_bytes(pictures.THUMB_SIDE) == pictures.THUMB_KEEP_BYTES == pictures._keep_bytes(1600)
    assert pictures._keep_bytes(450) == pictures.THUMB_KEEP_BYTES // 4


def test_forget_takes_the_picture_and_its_small_copies_and_nothing_else(store_dir):
    mine, other = "a" * 64, "b" * 64
    (store_dir / "thumbs").mkdir(parents=True)
    for pid in (mine, other):
        (store_dir / f"{pid}.png").write_bytes(b"x")
        (store_dir / "thumbs" / f"{pid}-900.jpg").write_bytes(b"x")
    (store_dir / "thumbs" / f"{mine}-400.jpg").write_bytes(b"x")
    assert len(pictures.forget(mine)) == 3
    assert pictures.path_of(mine) is None and pictures.path_of(other) is not None
    assert [p.name for p in (store_dir / "thumbs").iterdir()] == [f"{other}-900.jpg"]
    assert pictures.forget(mine) == []                                     # gone already


def test_forget_deletes_nothing_for_an_id_of_another_form(store_dir):
    (store_dir / "notes.png").parent.mkdir(parents=True, exist_ok=True)
    (store_dir / "notes.png").write_bytes(b"x")
    for pid in ("notes", "", None, "../notes", "*", "a" * 63):
        assert pictures.forget(pid) == []
    assert (store_dir / "notes.png").exists()


def test_a_picture_given_again_a_moment_ago_stays_and_an_old_one_goes(store_dir, tmp_path):
    src = tmp_path / "shot.gif"
    src.write_bytes(b"GIF89a" + bytes(40))
    pid = pictures.store(src)["id"]
    kept = pictures.path_of(pid)
    assert pictures.forget(pid, unused_s=600) == []                        # stored just now
    hour_ago = time.time() - 3600
    os.utime(kept, (hour_ago, hour_ago))
    pictures.store(src)                                                    # a second task is given the same picture
    assert pictures.forget(pid, unused_s=600) == [] and kept.exists()
    os.utime(kept, (hour_ago, hour_ago))
    assert pictures.forget(pid, unused_s=600) == [kept] and not kept.exists()


def test_forget_and_store_take_turns_on_the_folder(store_dir, tmp_path):
    src = tmp_path / "shot.gif"
    src.write_bytes(b"GIF89a" + bytes(40))
    pid = pictures.store(src)["id"]
    hour_ago = time.time() - 3600
    os.utime(pictures.path_of(pid), (hour_ago, hour_ago))
    with pictures._held(store_dir):
        waiting = threading.Thread(target=pictures.forget, args=(pid,), kwargs={"unused_s": 600})
        waiting.start()
        waiting.join(0.2)
        assert waiting.is_alive() and pictures.path_of(pid)                # it waits for whoever holds the folder
        os.utime(pictures.path_of(pid))                                    # which is what store does under the lock
    waiting.join(5)
    assert not waiting.is_alive() and pictures.path_of(pid)
