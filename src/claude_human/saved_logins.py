"""Which logins a password manager has saved for a site, without reading a password or unlocking it.

A job that waits until a sign-in can work needs a yes or no ("is there a login for this site?"),
never the secret itself. `saved_for(site)` answers that from rbw, the unofficial Bitwarden CLI, whose
agent keeps the vault unlocked between calls.

- `rbw unlocked` is asked first. It reads nothing and starts no agent. A locked vault raises
  `CannotAsk`, because `rbw search` would unlock it and its pinentry would ask the person at the
  computer for the master password, possibly every time the job runs.
- Then `rbw search --raw <host>`, which prints the id, name, user, folder, addresses and type of each
  match, and no password and no notes.
- rbw's search is a substring match over the name, notes, user, addresses and custom fields, so it
  also finds a note that mentions the site and other sites whose names contain the word. Only logins
  with a web address on the site's host, or one of its subdomains, are kept. A leading `www.` is
  ignored on both sides, and app ids (`androidapp://...`) are not web addresses.

`saved_for` returns a list (empty when nothing is saved) or raises `CannotAsk` with the reason when
the vault could not be asked. An empty list and "could not ask" are different answers: only the first
says no login exists.
"""
from __future__ import annotations

import json
import re
import subprocess
from typing import Callable
from urllib.parse import urlsplit

__all__ = ["CannotAsk", "host_of", "saved_for"]

#: one label of a host name: letters, digits and inner hyphens
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


class CannotAsk(RuntimeError):
    """The password manager could not be asked without unlocking it, or did not answer."""


def host_of(text: str) -> str:
    """The host a site name or address means, lower case, without a port or a leading `www.`.
    Raises ValueError for a text that names no host (no dot, a space, an empty label)."""
    t = (text or "").strip().lower()
    host = urlsplit(t if "://" in t else "https://" + t).hostname or ""
    labels = host.split(".")
    if len(labels) < 2 or not all(_LABEL.fullmatch(label) for label in labels):
        raise ValueError(f"{text!r} names no host (one like example.org)")
    return host.removeprefix("www.") if len(labels) > 2 else host


def _web_host(uri: str) -> str | None:
    """The host of a saved address, or None for one that is not on the web (an app id)."""
    u = (uri or "").strip()
    if "://" in u and not u.lower().startswith(("http://", "https://")):
        return None
    try:
        return host_of(u)
    except ValueError:
        return None


def _on_site(uri: str, host: str) -> bool:
    got = _web_host(uri)
    return got is not None and (got == host or got.endswith("." + host))


def saved_for(site: str, *, env: dict | None = None, run: Callable = subprocess.run, cli: str = "rbw",
              timeout: float = 30) -> list[dict]:
    """The logins saved for `site` (a host or an address), each {id, name, user, uris}, read with
    `cli` (rbw, or a program that answers as it does) under `env`. Never a password. Raises
    CannotAsk when the vault is locked or the program does not answer."""
    host = host_of(site)

    def call(*args: str) -> subprocess.CompletedProcess:
        try:
            return run([cli, *args], capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=timeout, env=env)
        except subprocess.TimeoutExpired:
            raise CannotAsk(f"{cli} {args[0]} did not answer in {timeout:g} s") from None
        except OSError as e:
            raise CannotAsk(f"{cli} could not be run: {e}") from None

    if call("unlocked").returncode:
        raise CannotAsk(f"the vault is locked, and {cli} is never asked to unlock it here")
    r = call("search", "--raw", host)
    if r.returncode:
        raise CannotAsk(f"{cli} search failed: {(r.stderr or '').strip()[:160]}")
    try:
        entries = json.loads(r.stdout or "[]")
    except ValueError:
        entries = None
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise CannotAsk(f"could not read {cli} search's answer as a JSON list of entries")
    return [{"id": e.get("id"), "name": e.get("name"), "user": e.get("user"), "uris": list(e.get("uris") or [])}
            for e in entries
            if e.get("type") == "Login" and any(_on_site(u, host) for u in e.get("uris") or [])]
