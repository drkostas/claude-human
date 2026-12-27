"""claude_human.outside_watch: every case of an outage, with no network and no wait."""
import json
import socket

import pytest

from claude_human import outside_watch as ow
from claude_human.outside_watch import Look, State

UP, DOWN, SILENT = Look(True), Look(False), Look(False, alive=True)
CUT_OFF = Look(False, internet=False)
T0 = 1_800_000_000.0


def play(looks, *, planned=None, state=State(), start=T0, every=60):
    """The sentences a row of looks owes, each with its minute. Every message leaves."""
    out = []
    for i, seen in enumerate(looks):
        now = start + i * every
        state, what = ow.step(state, seen, now, planned_until=planned)
        if what:
            out.append((i, what))
            state = ow.said(state, what)
    return out


def test_one_message_after_five_minutes_and_one_when_it_is_back():
    assert play([UP] + [DOWN] * 20 + [UP] * 3) == [(6, "down"), (21, "back")]


def test_an_outage_shorter_than_five_minutes_is_not_told():
    assert play([UP] + [DOWN] * 5 + [UP] * 3) == []


def test_two_short_outages_do_not_add_up():
    assert play([UP] + [DOWN] * 4 + [UP] + [DOWN] * 4 + [UP]) == []


def test_a_machine_that_runs_and_cannot_send_has_its_own_sentence():
    assert play([UP] + [SILENT] * 8 + [UP]) == [(6, "silent"), (9, "back")]


def test_an_outage_that_changes_its_kind_is_told_once():
    assert play([UP] + [SILENT] * 8 + [DOWN] * 20 + [UP]) == [(6, "silent"), (29, "back")]


def test_nothing_is_said_while_the_watcher_has_no_internet():
    assert play([UP] + [CUT_OFF] * 60 + [UP]) == []


def test_after_the_internet_is_back_the_minutes_begin_again():
    # four silent minutes, a cut, then silence that has to last its own five minutes
    assert play([UP] + [DOWN] * 4 + [CUT_OFF] * 10 + [DOWN] * 8) == [(20, "down")]


def test_a_told_outage_survives_a_cut_of_the_internet():
    assert play([UP] + [DOWN] * 7 + [CUT_OFF] * 5 + [DOWN] * 5 + [UP]) == [(6, "down"), (18, "back")]


def test_a_planned_stop_is_silent_when_it_ends_in_time():
    assert play([UP] + [DOWN] * 9 + [UP] * 3, planned=T0 + 900) == []


def test_a_planned_stop_that_takes_longer_is_one_sentence():
    assert play([UP] + [DOWN] * 25 + [UP], planned=T0 + 900) == [(15, "late"), (26, "back")]


def test_an_old_plan_does_not_explain_a_new_outage():
    assert play([UP] + [DOWN] * 8, planned=T0 - 3600) == [(6, "down")]


def test_a_gap_in_the_watchers_own_looks_counts_for_nothing():
    state = State(looked=T0, since=T0 - 120)
    state, what = ow.step(state, DOWN, T0 + 3600)
    assert what == "" and state.since == T0 + 3600


def test_a_clock_that_moved_back_counts_for_nothing():
    state, what = ow.step(State(looked=T0, since=T0 - 290), DOWN, T0 - 86400)
    assert what == "" and state.since == T0 - 86400


def test_a_restart_of_the_watcher_still_says_that_it_is_back():
    state, what = ow.step(State(looked=T0, since=T0 - 600, told="down"), UP, T0 + 7200)
    assert what == "back" and state.since == T0 - 600


@pytest.mark.parametrize("seconds, words", [(20, "1 minute"), (60, "1 minute"), (720, "12 minutes"),
                                            (3600, "1 hour"), (7500, "2 hours and 5 minutes"), (3660, "1 hour and 1 minute")])
def test_length(seconds, words):
    assert ow.length(seconds) == words


class Sender:
    def __init__(self, ok=True):
        self.ok, self.sent = ok, []

    def notify(self, title, body, **_):
        self.sent.append((title, body))
        return self.ok, "sent" if self.ok else "the server is down"


@pytest.fixture
def config(tmp_path):
    return {"answers": "https://main.example.org/health", "alive": "192.0.2.10:22",
            "internet": ["192.0.2.53:443", "198.51.100.53:443"], "ntfy": "http://127.0.0.1:2586/alerts",
            "state": str(tmp_path / "kept" / "state.json"), "planned": str(tmp_path / "planned")}


def run(config, sender, minutes, up=(), start=0):
    lines = []
    for m in range(start, start + minutes):
        lines.append(ow.once(config, sender, now=T0 + m * 60, ask=lambda a: a in up))
    return lines


def test_the_whole_way_with_its_words(config):
    outside = {"198.51.100.53:443"}
    sender = Sender()
    run(config, sender, 1, up={config["answers"]})
    run(config, sender, 12, up=outside, start=1)
    lines = run(config, sender, 1, up={config["answers"]}, start=13)
    assert [b for _, b in sender.sent] == ["It has not answered for 5 minutes.", "It is back. It was away for 12 minutes."]
    assert lines == ["answers, said 'back'"]


def test_a_message_that_did_not_leave_is_tried_again(config):
    sender = Sender(ok=False)
    run(config, sender, 8, up={"192.0.2.53:443"})
    assert len(sender.sent) == 3                       # at minutes 5, 6 and 7
    sender.ok = True
    run(config, sender, 5, up={"192.0.2.53:443"}, start=8)
    assert len(sender.sent) == 4                       # it left once, and is not repeated


def test_the_way_back_keeps_its_length_until_it_left(config):
    sender = Sender()
    run(config, sender, 10, up={"192.0.2.53:443"})
    sender.ok = False
    run(config, sender, 2, up={config["answers"]}, start=10)
    sender.ok = True
    run(config, sender, 2, up={config["answers"]}, start=12)
    assert [b for _, b in sender.sent][-1] == "It is back. It was away for 12 minutes."
    assert len(sender.sent) == 4


def test_a_planned_stop_is_read_from_its_file(config):
    (open(config["planned"], "w")).write(f"{T0 + 900}\n")
    sender = Sender()
    run(config, sender, 14, up={"192.0.2.53:443"})
    assert sender.sent == []


def test_a_plan_that_holds_no_time_is_no_plan(config):
    (open(config["planned"], "w")).write("soon")
    sender = Sender()
    run(config, sender, 7, up={"192.0.2.53:443"})
    assert len(sender.sent) == 1


def test_one_lost_answer_is_asked_again_and_a_good_minute_asks_once(config):
    asked = []
    assert ow.look(config, lambda a: asked.append(a) or len(asked) == 2) == Look(True)
    asked.clear()
    assert ow.look(config, lambda a: asked.append(a) or True) == Look(True) and len(asked) == 1


def test_the_two_kinds_of_address():
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
        assert ow.answers(f"127.0.0.1:{port}", timeout=2)
    assert not ow.answers(f"127.0.0.1:{port}", timeout=2)
    assert not ow.answers(f"http://127.0.0.1:{port}/health", timeout=2)
    assert not ow.answers("no port here", timeout=2)


def test_a_broken_state_file_is_a_new_beginning(tmp_path):
    p = tmp_path / "state.json"
    p.write_text("{half")
    assert ow.read_state(str(p)) == State()
    ow.write_state(str(p), State(looked=3.0, since=2.0, told="down"))
    assert ow.read_state(str(p)) == State(looked=3.0, since=2.0, told="down")


@pytest.mark.parametrize("change, word", [({"answers": ""}, "answers"), ({"internet": "192.0.2.53:443"}, "list"),
                                          ({"words": {"dead": "x"}}, "dead"), ({"words": {"down": "{host}"}}, "down")])
def test_a_config_with_a_fault_says_which(config, tmp_path, change, word, capsys):
    p = tmp_path / "watch.json"
    p.write_text(json.dumps({**config, **change}))
    assert ow.main(["--config", str(p), "--once"]) == 2
    assert word in capsys.readouterr().err


def test_the_command_looks_once(config, tmp_path, capsys, monkeypatch):
    with socket.create_server(("127.0.0.1", 0)) as s:
        p = tmp_path / "watch.json"
        p.write_text(json.dumps({**config, "answers": f"127.0.0.1:{s.getsockname()[1]}"}))
        assert ow.main(["--config", str(p), "--once"]) == 0
    assert capsys.readouterr().out == "answers\n"
