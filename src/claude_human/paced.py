"""Read many pages of one site in one browser window, slowly enough for the site.

A script that reads a few hundred pages as fast as they load is told to stop: the site answers 429
("too many requests") and then nothing at all, and the pages read after that point are lost without a
word, because each one still loads as a page. `read` goes through a list of addresses in one kept window,
waits between them, and looks at how each page was answered before it runs the script. An answer of 429 or
503, or no answer, makes it wait and ask for the same page again, longer each time. When the site still
refuses after `tries` attempts it stops, since going on would only make the refusal longer.

Each answer is a line of JSON in a file as soon as it is read, so a run that stops loses nothing and the
same command goes on from where it stopped.

    claude-human brave read-many URLS.txt read.js answers.jsonl --pace 5
"""
from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from . import brave

#: how the server answered the page the window holds: its HTTP status, 0 when the browser does not say, and
#: -1 for the browser's own error page (no connection, a reset)
STATUS_JS = ("(() => { if (location.protocol === 'chrome-error:') return -1; "
             "const n = performance.getEntriesByType('navigation')[0]; "
             "return (n && n.responseStatus) || 0; })()")

#: answers that mean "slower", so the page is asked for again
SLOW_DOWN = frozenset({429, 503, -1})
#: the longest single wait between two attempts
LONGEST_WAIT = 900.0


class Stopped(RuntimeError):
    """The site went on refusing, so the reading stopped before the end of the list."""


def _status(text: str) -> int:
    try:
        return int(float(text))
    except (TypeError, ValueError):
        return 0


def _window(app: str, open_window=None) -> str:
    """The one window the pages are read in. It is made before the first page is asked for, because a load that
    never answers gives no window back, and each new try would then open one more that nobody closes."""
    window, _ = (open_window or (lambda a: brave.new_window(a, lasts="process")))(app)
    if window is None:
        if holder := brave.blocked_by(app):
            raise brave.Blocked(f"{holder} is open and holds the browser, so no window could be made for the pages")
        raise RuntimeError("the browser made no window to read the pages in")
    return str(window)


def _load(url: str, window: str, timeout: float, app: str, run) -> tuple[int, str]:
    """(status, why) of one page load. A page that never answered is -1."""
    try:
        out = run(url, STATUS_JS, timeout=timeout, keep_open=True, window=window, app=app)
    except TimeoutError as e:
        return -1, str(e)
    status = _status(out["result"])
    return status, "the browser shows its own error page" if status == -1 else f"HTTP {status}"


def read(urls: Iterable[str], code: str, *, pace: float = 5.0, back_off: float = 60.0, tries: int = 5,
         timeout: float = 40.0, app: str = brave.APP, run: Callable[..., dict] = brave.run,
         open_window: Callable[..., tuple] | None = None, close: Callable[..., object] = brave.close_window,
         sleep=time.sleep, clock=time.monotonic,
         say: Callable[[str], None] | None = None) -> Iterator[dict]:
    """Run `code` on each address in turn and yield {"url", "status", "result"}, in one window that is
    made before the first page and closed at the end, however the reading ends.

    Two page loads start at least `pace` seconds apart. A page answered with one of SLOW_DOWN is asked for
    again after `back_off` seconds, then twice as long, at most LONGEST_WAIT, and after `tries` attempts
    `Stopped` is raised with the address and what the site answered. Any other status (a 404 included) is
    the page's answer: the script runs on it and the status says what it was. A script that fails on a page
    yields {"url", "status", "error"} and the reading goes on, except for a script that does not parse,
    which fails on every page alike and raises ValueError at once."""
    if pace < 0 or back_off <= 0 or tries < 1:
        raise ValueError("pace is 0 or more seconds, back_off more than 0, and tries at least 1")
    tell = say or (lambda _: None)
    window, started = None, None
    try:
        for url in urls:
            window = window or _window(app, open_window)
            wait = back_off
            for attempt in range(1, tries + 1):
                if started is not None and (left := started + pace - clock()) > 0:
                    sleep(left)
                started = clock()
                status, why = _load(url, window, timeout, app, run)
                if status not in SLOW_DOWN:
                    break
                if attempt == tries:
                    raise Stopped(f"{url} was refused {tries} times in a row ({why}), so the reading stopped "
                                  f"there. The answers so far are kept")
                tell(f"{url}: {why}, asking again in {wait:g} s (attempt {attempt} of {tries})")
                sleep(wait)
                wait = min(wait * 2, LONGEST_WAIT)
            try:
                out = run("-", code, timeout=timeout, keep_open=True, window=window, app=app)
                yield {"url": url, "status": status, "result": out["result"]}
            except (brave.Blocked, brave.ScriptingOff):
                raise
            except (TimeoutError, RuntimeError) as e:
                yield {"url": url, "status": status, "error": str(e)}
    finally:
        if window is not None:
            close(window, app)


def answered(out: Path) -> set[str]:
    """The addresses `out` already holds an answer for. A line with an error, or cut short, is not one."""
    done = set()
    if out.exists():
        for line in out.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and "result" in row:
                done.add(row.get("url"))
    return done


def main(argv: list[str]) -> int:
    """`brave read-many URLS_FILE JS_FILE OUT.jsonl [--pace S] [--back-off S] [--tries N] [--timeout S]
    [--app NAME]`: exit 0 when every address has a line, 1 when the site or the browser stopped it (run the
    same command again to go on), 2 for wrong arguments."""
    names = {"--pace": float, "--back-off": float, "--tries": int, "--timeout": float, "--app": str}
    opts, rest, i = {}, [], 0
    try:
        while i < len(argv):
            if argv[i] in names and i + 1 < len(argv):
                opts[argv[i][2:].replace("-", "_")] = names[argv[i]](argv[i + 1])
                i += 2
            else:
                rest.append(argv[i])
                i += 1
        if len(rest) != 3 or any(x.startswith("--") for x in rest):
            raise ValueError("usage: brave read-many URLS_FILE JS_FILE OUT.jsonl [--pace S] [--back-off S] "
                             "[--tries N] [--timeout S] [--app NAME]")
        urls = [u.strip() for u in Path(rest[0]).read_text(encoding="utf-8").splitlines() if u.strip()]
        code, out = Path(rest[1]).read_text(encoding="utf-8"), Path(rest[2]).expanduser()
        done = answered(out)
        left = [u for u in dict.fromkeys(urls) if u not in done]
        print(f"{len(left)} to read, {len(done)} answered before", file=sys.stderr)
        failed = 0
        # a line an earlier run was stopped in the middle of is ended first, or the next answer would join it
        cut = out.exists() and out.stat().st_size and not out.read_bytes().endswith(b"\n")
        with out.open("a", encoding="utf-8") as f:
            if cut:
                f.write("\n")
            for row in read(left, code, say=lambda s: print(s, file=sys.stderr, flush=True), **opts):
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                failed += "error" in row
    except (RuntimeError, TimeoutError) as e:   # before OSError, which TimeoutError is one of
        print(str(e), file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(str(e), file=sys.stderr)
        return 2
    if failed:
        print(f"the script failed on {failed} page(s), whose lines hold an error; run it again to try them",
              file=sys.stderr)
    return 1 if failed else 0
