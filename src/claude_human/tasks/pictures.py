"""Pictures that go with a task or a question, for a person to look at on a phone.

A question about how something looks ("is the new layout right?") needs the picture beside it. A
path on the computer means nothing on the phone, so the picture is copied into a folder of its own,
named by its content, and handed back by that name as a ``data:`` URI that a page can show as it is.

    from claude_human.tasks import pictures

    p = pictures.store("/tmp/render/front.png")    # {"id", "name", "width", "height", "bytes"}
    uri = pictures.data_uri(p["id"])                # "data:image/png;base64,..." or None
    pictures.paths_in("The card is ready (picture at /tmp/render/front.png).")

- ``store`` refuses a path that is not a file, not a PNG, JPEG, GIF, WebP or HEIC picture (read
  from its first bytes, never its name), or larger than ``MAX_BYTES``. On macOS it shrinks a picture
  whose longer side is over ``max_side`` with ``sips``, and turns HEIC into JPEG, which browsers
  show. Elsewhere the file is copied as it is.
- The id is the SHA-256 of the original file, so the same picture stored twice is one file.
- ``data_uri`` takes only an id of that form, so a request can never name a path outside the folder.
- ``paths_in`` finds the absolute (or ``~/``) paths of existing pictures in a text, in order, once each.

The folder is ``CLAUDE_HUMAN_PICTURES``, else ``~/.local/share/claude-human/pictures``.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

ENV_FOLDER = "CLAUDE_HUMAN_PICTURES"
#: a picture larger than this is refused rather than copied
MAX_BYTES = 25 * 1024 * 1024
#: the longest side a stored picture keeps, in pixels
MAX_SIDE = 1600
_ID = re.compile(r"^[0-9a-f]{64}$")
_PATH = re.compile(r"(?<![\w/.~-])((?:~|/)[^\s'\"()<>\[\]`]*?\.(?:png|jpe?g|gif|webp|heic))(?![\w])",
                   re.IGNORECASE)
_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp"}


class NotAPicture(ValueError):
    """The path is not a picture this module stores, and why."""


def folder(override: str | os.PathLike | None = None) -> Path:
    if override:
        return Path(override).expanduser()
    env = os.environ.get(ENV_FOLDER)
    return Path(env).expanduser() if env else Path.home() / ".local" / "share" / "claude-human" / "pictures"


def kind(head: bytes) -> str | None:
    """The picture's extension from its first bytes: .png, .jpg, .gif, .webp or .heic, else None."""
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if head.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return ".webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"hevc"):
        return ".heic"
    return None


def _sips() -> str | None:
    return shutil.which("sips") or ("/usr/bin/sips" if Path("/usr/bin/sips").exists() else None)


def _size(path: Path, sips: str | None) -> tuple[int | None, int | None]:
    if sips is None:
        return None, None
    try:
        out = subprocess.run([sips, "-g", "pixelWidth", "-g", "pixelHeight", str(path)],
                             capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None, None
    w = re.search(r"pixelWidth:\s*(\d+)", out)
    h = re.search(r"pixelHeight:\s*(\d+)", out)
    return (int(w.group(1)) if w else None), (int(h.group(1)) if h else None)


def store(path: str | os.PathLike, *, into: str | os.PathLike | None = None, max_side: int = MAX_SIDE) -> dict:
    """Copy the picture at `path` into the folder (shrunk, see the module), and describe it:
    {"id", "name", "width", "height", "bytes"}. Raises NotAPicture with the reason."""
    src = Path(path).expanduser()
    if not src.is_file():
        raise NotAPicture(f"{src} is not a file")
    size = src.stat().st_size
    if size > MAX_BYTES:
        raise NotAPicture(f"{src} is {size} bytes, more than {MAX_BYTES}")
    data = src.read_bytes()
    ext = kind(data[:16])
    if ext is None:
        raise NotAPicture(f"{src} is not a PNG, JPEG, GIF, WebP or HEIC picture")
    pid = hashlib.sha256(data).hexdigest()
    out_dir = folder(into)
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    sips = _sips()
    w, h = _size(src, sips)
    shrink = bool(sips and (ext == ".heic" or (w and h and max(w, h) > max_side)))
    # sips writes HEIC and WebP badly or not at all, so those become JPEG and PNG (PNG keeps alpha)
    keep = {".heic": ".jpg", ".webp": ".png"}.get(ext, ext) if shrink else ext
    dest = out_dir / f"{pid}{keep}"
    with _held(out_dir):
        if known := dest.exists():
            os.utime(dest)              # given again now, which `forget` reads as in use
    if not known:
        tmp = out_dir / f".{pid}{keep}"
        if shrink:
            fmt = {".jpg": "jpeg", ".png": "png", ".gif": "gif"}[keep]
            args = [sips, "-Z", str(max_side), "-s", "format", fmt]
            r = subprocess.run(args + [str(src), "--out", str(tmp)], capture_output=True, text=True, timeout=120)
            if r.returncode != 0 or not tmp.is_file():
                raise NotAPicture(f"sips could not read {src}: {(r.stderr or r.stdout).strip()[:200]}")
        elif ext == ".heic":
            raise NotAPicture(f"{src} is HEIC, and without sips it cannot be turned into a picture browsers show")
        else:
            tmp.write_bytes(data)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dest)
    w, h = _size(dest, sips)
    return {"id": pid, "name": src.name, "width": w, "height": h, "bytes": dest.stat().st_size}


@contextlib.contextmanager
def _held(here: Path):
    """The folder's own lock, for the moment in which a picture is found in use or deleted. It adds no file."""
    fd = os.open(here, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def path_of(pid: str, *, into: str | os.PathLike | None = None) -> Path | None:
    """The stored file for an id, or None for an id of another form or one not stored."""
    if not _ID.match(pid or ""):
        return None
    for ext in _TYPES:
        p = folder(into) / f"{pid}{ext}"
        if p.is_file():
            return p
    return None


def forget(pid: str, *, into: str | os.PathLike | None = None, unused_s: float = 0) -> list[Path]:
    """Delete a stored picture and every small copy ``thumb`` made of it, and return the files that went.

    An id of another form, or one not stored, deletes nothing. A picture is stored once however often it was
    given, because its id is its content, so ask first whether something else still shows it.

    Whoever stores a picture writes its id down a moment later, and until then nothing shows it. So pass
    `unused_s`: a picture that was stored or given again in the last `unused_s` seconds stays. ``store`` and
    this look take turns, so a picture is never deleted between being given again and that look.
    """
    if not _ID.match(pid or ""):
        return []
    here = folder(into)
    if not here.is_dir():
        return []
    gone = []
    with _held(here):
        kept = [p for ext in _TYPES if (p := here / f"{pid}{ext}").is_file()]
        if unused_s and any(time.time() - p.stat().st_mtime < unused_s for p in kept):
            return []
        for p in kept + sorted((here / "thumbs").glob(f"{pid}-*.jpg")):
            p.unlink(missing_ok=True)
            gone.append(p)
    return gone


#: the longest side a card-sized copy keeps, and the largest file that is shown as it is instead
THUMB_SIDE = 900
THUMB_KEEP_BYTES = 150 * 1024


def _keep_bytes(side: int) -> int:
    """How large a file may be and still be shown as it is at `side`: THUMB_KEEP_BYTES for a card and above, and less
    for a smaller copy, by its area, because thirty small pictures beside each other are fetched together."""
    return min(THUMB_KEEP_BYTES, int(THUMB_KEEP_BYTES * (side / THUMB_SIDE) ** 2))


def thumb(pid: str, side: int = THUMB_SIDE, *, into: str | os.PathLike | None = None) -> Path | None:
    """A small copy of a stored picture for showing it at card size, or the picture itself.

    Returns the stored file when it is already small for that size (_keep_bytes) or when this
    computer cannot resize (no ``sips``), and otherwise a JPEG whose longer side is ``side``,
    made once and kept in a ``thumbs`` folder beside the pictures, named by id and side. A phone
    over a slow link then fetches tens of kilobytes where the picture itself is megabytes. None
    for an id that is not stored. ``side`` is held between 100 and MAX_SIDE so a request cannot
    ask for an unbounded number of copies.
    """
    src = path_of(pid, into=into)
    if src is None:
        return None
    side = max(100, min(int(side), MAX_SIDE))
    sips = _sips()
    if sips is None or src.stat().st_size <= _keep_bytes(side):
        return src
    w, h = _size(src, sips)
    if w and h and max(w, h) <= side and src.suffix == ".jpg":
        return src
    out_dir = folder(into) / "thumbs"
    dest = out_dir / f"{pid}-{side}.jpg"
    if dest.is_file():
        return dest
    out_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = out_dir / f".{pid}-{side}.{os.getpid()}.jpg"
    try:
        r = subprocess.run([sips, "-Z", str(min(side, max(w, h)) if w and h else side), "-s", "format", "jpeg", "-s", "formatOptions", "78",
                            str(src), "--out", str(tmp)], capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return src
    if r.returncode != 0 or not tmp.is_file() or tmp.stat().st_size >= src.stat().st_size:
        tmp.unlink(missing_ok=True)
        return src
    os.chmod(tmp, 0o600)
    os.replace(tmp, dest)
    return dest


def content_type(p: Path) -> str:
    """The media type of a stored or thumbnail file, from its extension."""
    return _TYPES.get(p.suffix, "application/octet-stream")


def data_uri(pid: str, *, into: str | os.PathLike | None = None) -> str | None:
    """The stored picture as a data: URI, or None (see path_of)."""
    p = path_of(pid, into=into)
    if p is None:
        return None
    return f"data:{_TYPES[p.suffix]};base64," + base64.b64encode(p.read_bytes()).decode()


def _head_kind(p: Path) -> str | None:
    try:
        with p.open("rb") as f:
            return kind(f.read(16))
    except OSError:
        return None


def paths_in(text: str | None) -> list[str]:
    """The existing pictures a text names by absolute or ~/ path, in order, each once."""
    seen, out = set(), []
    for m in _PATH.finditer(text or ""):
        raw = m.group(1).rstrip(".,;:")
        p = Path(raw).expanduser()
        if raw not in seen and p.is_file() and _head_kind(p) is not None:
            seen.add(raw)
            out.append(raw)
    return out
