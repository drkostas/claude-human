"""saved_for says which logins a password manager holds for a site, reads no password and never unlocks it."""
import json
import subprocess

import pytest

from claude_human import saved_logins as s

ENV = {"PATH": "/usr/bin:/bin"}

# what `rbw search --raw example` prints: no password and no notes, and a substring search also finds
# other sites whose name or address contains the word
ENTRIES = [
    {"id": "1", "name": "Card", "user": None, "folder": None, "uris": [], "type": "Card"},
    {"id": "2", "name": "examplestore.net", "user": "a", "folder": None,
     "uris": ["https://examplestore.net/login"], "type": "Login"},
    {"id": "3", "name": "Example", "user": "person@example.org", "folder": None,
     "uris": ["https://www.example.com/", "androidapp://com.example.business"], "type": "Login"},
    {"id": "4", "name": "Business", "user": "person@example.org", "folder": None,
     "uris": ["business.example.com/signin"], "type": "Login"},
    {"id": "5", "name": "a note about business.example.com", "user": None, "folder": None,
     "uris": [], "type": "SecureNote"},
]


def fake(unlocked=0, out=ENTRIES, rc=0, raises=None):
    calls = []

    def run(argv, **k):
        calls.append((argv, k.get("env")))
        if raises:
            raise raises
        if argv[1] == "unlocked":
            return subprocess.CompletedProcess(argv, unlocked, "", "")
        return subprocess.CompletedProcess(argv, rc, out if isinstance(out, str) else json.dumps(out),
                                           "" if rc == 0 else "boom")
    return run, calls


def test_a_login_saved_for_the_host_is_found_and_its_neighbours_are_not():
    run, calls = fake()
    got = s.saved_for("business.example.com", run=run, env=ENV)
    assert [g["id"] for g in got] == ["4"]
    assert got[0] == {"id": "4", "name": "Business", "user": "person@example.org",
                      "uris": ["business.example.com/signin"]}
    # the parent site, an app id and a note that names the host are near misses, not logins for it
    assert [c[0] for c in calls] == [["rbw", "unlocked"], ["rbw", "search", "--raw", "business.example.com"]]
    assert all(env is ENV for _argv, env in calls)


def test_a_subdomain_and_a_www_name_count_as_the_site():
    run, _ = fake()
    assert [g["id"] for g in s.saved_for("example.com", run=run, env=ENV)] == ["3", "4"]
    assert [g["id"] for g in s.saved_for("https://www.example.com/en/", run=run, env=ENV)] == ["3", "4"]


def test_no_login_is_an_empty_answer_not_an_unknown_one():
    run, _ = fake(out=[])
    assert s.saved_for("example.org", run=run, env=ENV) == []


def test_a_locked_vault_is_never_unlocked_and_cannot_answer():
    run, calls = fake(unlocked=1)
    with pytest.raises(s.CannotAsk, match="locked"):
        s.saved_for("business.example.com", run=run, env=ENV)
    assert [c[0] for c in calls] == [["rbw", "unlocked"]]


@pytest.mark.parametrize("kw, words", [
    ({"rc": 1}, "boom"),
    ({"raises": FileNotFoundError("rbw")}, "rbw"),
    ({"raises": subprocess.TimeoutExpired(["rbw"], 30)}, "30"),
    ({"out": "not json"}, "could not read"),
    ({"out": {"not": "a list"}}, "could not read"),
])
def test_a_manager_that_does_not_answer_cannot_answer(kw, words):
    run, _ = fake(**kw)
    with pytest.raises(s.CannotAsk, match=words):
        s.saved_for("business.example.com", run=run, env=ENV)


@pytest.mark.parametrize("text, host", [
    ("business.example.com", "business.example.com"),
    ("https://Business.Example.com/signin?x=1", "business.example.com"),
    ("www.example.org", "example.org"),
    ("example.org:8443", "example.org"),
])
def test_a_site_is_read_as_its_host(text, host):
    assert s.host_of(text) == host


@pytest.mark.parametrize("text", ["", "example", "has space.com", "https://", "a..b.com", "-x.com"])
def test_a_text_that_names_no_host_is_refused(text):
    with pytest.raises(ValueError):
        s.host_of(text)
