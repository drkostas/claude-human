"""A second machine watches the one that sends the messages, and says so when it stops answering.

    python3 -m claude_human.outside_watch --config /path/to/watch.json

A machine that has stopped cannot say that it has stopped. When it is also the one that sends every
message to a person's phone, its silence looks like a quiet day. So another machine, one that is
always on, asks it once a minute and sends the message itself, through an ntfy server of its own.

The config is one JSON file:

    {"answers": "https://main.example.org/v1/health",
     "alive": "192.0.2.10:22",
     "internet": ["192.0.2.53:443", "198.51.100.53:443"],
     "ntfy": "http://127.0.0.1:2586/alerts",
     "state": "/var/lib/outside-watch/state.json",
     "planned": "/var/lib/outside-watch/planned",
     "every_s": 60, "after_s": 300}

``answers`` is the address that has to work: a page (any status from 200 to 399) or ``host:port``.
``alive`` is optional, another door of the same machine. It tells "the machine is gone" from "the
machine runs and cannot send". ``internet`` are addresses that do not belong to the machine: when
none of them answers, the watcher has no internet itself and says nothing, because it cannot know.
``planned`` is a file the machine writes before a stop it knows about: the time, in seconds since
1970, until which it expects to be away. ``words`` replaces any of the sentences in ``WORDS``. The
token of the ntfy server comes from the environment (``CLAUDE_HUMAN_NTFY_TOKEN``), never from the file.

What a person gets:

- one message when the machine has not answered for ``after_s`` seconds, and one when it is back;
- during a planned stop nothing, or one sentence when it takes longer than planned;
- nothing for an outage of the watcher's own internet, and nothing for a gap in its own looks (it was
  off, or its clock moved). The minutes then count from the first look after it.

A message that did not leave is tried again at the next look. What was said is kept in ``state``, so a
restart of the watcher neither repeats a message nor forgets to say that the machine is back.

Only the Python standard library is used, and the module runs on any system with Python 3.10.
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from . import notify

#: What a person reads. None of them names the machine or says what runs on it. {away} is how long
#: it was gone, {after} how long it has been silent.
WORDS = {
    "title": "Your main computer",
    "down": "It has not answered for {after}.",
    "silent": "It runs, but its messages cannot reach you.",
    "late": "The planned restart takes longer than expected.",
    "back": "It is back. It was away for {away}.",
}


@dataclass(frozen=True)
class State:
    """What is known between two looks. Times are seconds since 1970."""
    looked: float = 0.0          # the last look
    since: float | None = None   # the first look of this outage that got no answer
    told: str = ""               # the sentence that was sent about it ("down", "silent", "late")


@dataclass(frozen=True)
class Look:
    """One look at the machine."""
    answers: bool
    alive: bool = False
    internet: bool = True


def length(seconds: float) -> str:
    """A length of time in words: "1 minute", "12 minutes", "2 hours and 5 minutes"."""
    def unit(n: int, word: str) -> str:
        return f"{n} {word}" + ("" if n == 1 else "s")
    minutes = max(1, round(seconds / 60))
    hours, rest = divmod(minutes, 60)
    if not hours:
        return unit(minutes, "minute")
    return unit(hours, "hour") + (f" and {unit(rest, 'minute')}" if rest else "")


def step(state: State, look: Look, now: float, *, after_s: float = 300, every_s: float = 60,
         planned_until: float | None = None) -> tuple[State, str]:
    """The state after this look, and the sentence it owes ("" for none). Pure, so every case is a
    test without a network or a wait. The caller keeps the old ``told`` when the message did not leave."""
    # a gap in the watcher's own looks, or a clock that moved: it did not see what happened in between
    gap = not 0 <= now - state.looked <= 3 * every_s
    state = replace(state, looked=now)
    if look.answers:
        # the message carries the length, so `since` goes with it and not before
        return (state, "back") if state.told else (replace(state, since=None), "")
    if state.told:
        return state, ""                              # it was said, and nothing more is owed until it is back
    if not look.internet:
        return replace(state, since=None), ""         # it cannot know, and minutes it cannot vouch for do not count
    if gap or state.since is None:
        return replace(state, since=now), ""
    if now - state.since < after_s:
        return state, ""
    if planned_until is not None and now < planned_until:
        return state, ""
    if planned_until is not None and planned_until >= state.since:
        return state, "late"
    return state, "silent" if look.alive else "down"


def said(state: State, what: str) -> State:
    """The state once the message has left."""
    return replace(state, since=None, told="") if what == "back" else replace(state, told=what)


def answers(address: str, *, timeout: float = 10.0) -> bool:
    """Whether a page answers with a status from 200 to 399, or a ``host:port`` takes a connection."""
    if address.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(address, timeout=timeout) as r:  # noqa: S310 - the address is the config's own
                return 200 <= r.status < 400
        except (OSError, ValueError, urllib.error.URLError):
            return False
    host, _, port = address.rpartition(":")
    try:
        with socket.create_connection((host.strip("[]"), int(port)), timeout=timeout):
            return True
    except (OSError, ValueError):
        return False


def look(config: dict, ask=answers) -> Look:
    """One look. The other doors are asked only when the first gave no answer, so a good minute costs
    one request. One silent look is asked twice, because a single lost packet is no outage."""
    if ask(config["answers"]) or ask(config["answers"]):
        return Look(True)
    return Look(False, alive=bool(config.get("alive")) and ask(config["alive"]),
                internet=any(ask(a) for a in config["internet"]))


def read_planned(path: str | None) -> float | None:
    """The time the machine wrote for itself, or None when there is no such file or it holds no time."""
    try:
        return float(Path(path).read_text().strip()) if path else None
    except (OSError, ValueError):
        return None


def read_state(path: str) -> State:
    """The state of the last look, or a new one when the file is missing or cannot be read."""
    try:
        return State(**json.loads(Path(path).read_text()))
    except (OSError, ValueError, TypeError):
        return State()


def write_state(path: str, state: State) -> None:
    """Written whole or not at all, so a power cut leaves the last good one."""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    fresh = p.with_name(p.name + ".new")
    fresh.write_text(json.dumps(asdict(state)))
    os.replace(fresh, p)


def once(config: dict, notifier: notify.Notifier, *, now: float | None = None, ask=answers) -> str:
    """One look, the message it owes, and the state kept. Returns one line that says what happened."""
    now = time.time() if now is None else now
    after_s = float(config.get("after_s", 300))
    seen = look(config, ask)
    state, what = step(read_state(config["state"]), seen, now, after_s=after_s,
                       every_s=float(config.get("every_s", 60)), planned_until=read_planned(config.get("planned")))
    line = "answers" if seen.answers else ("no answer" if seen.internet else "no internet here, so nothing is known")
    if what:
        words = {**WORDS, **config.get("words", {})}
        away = length(now - (state.since if state.since is not None else now))
        ok, detail = notifier.notify(words["title"], words[what].format(away=away, after=length(after_s)),
                                     priority=config.get("priority", "high"))
        line += f", said {what!r}" if ok else f", could not say {what!r}: {detail}"
        if ok:
            state = said(state, what)
    write_state(config["state"], state)
    return line


def read_config(path: str) -> dict:
    """The config, with a word for each thing that is missing. Raises ValueError."""
    config = json.loads(Path(path).read_text())
    missing = [k for k in ("answers", "internet", "ntfy", "state") if not config.get(k)]
    if missing:
        raise ValueError(f"the config lacks {', '.join(missing)}")
    if isinstance(config["internet"], str):
        raise ValueError("internet is a list of addresses")
    unknown = set(config.get("words", {})) - set(WORDS)
    if unknown:
        raise ValueError(f"words has {', '.join(sorted(unknown))}, and only {', '.join(WORDS)} are said")
    for name, text in {**WORDS, **config.get("words", {})}.items():
        try:
            text.format(away="", after="")
        except (KeyError, IndexError, ValueError):
            raise ValueError(f"the sentence {name!r} may use {{away}} and {{after}} only") from None
    return config


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="claude_human.outside_watch", allow_abbrev=False,
                                 description="Watch another machine and tell a person when it stops answering.")
    ap.add_argument("--config", required=True, help="the JSON file that says what to ask and where to send")
    ap.add_argument("--once", action="store_true", help="look once, print what was seen, and end")
    args = ap.parse_args(argv)
    try:
        config = read_config(args.config)
        notifier = notify.from_env(config["ntfy"])
    except (OSError, ValueError) as e:
        print(f"outside_watch: {e}", file=sys.stderr)
        return 2
    before = ""
    while True:
        line = once(config, notifier)
        if line != before or args.once:               # a quiet day is one line in the log and not 1,440
            print(line, flush=True)
            before = line
        if args.once:
            return 0
        time.sleep(float(config.get("every_s", 60)))


if __name__ == "__main__":
    raise SystemExit(main())
