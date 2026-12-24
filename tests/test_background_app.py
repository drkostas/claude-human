"""background_app: no app is opened or quit here. The running apps, the process table and pmset are stand-ins."""
import subprocess

import pytest

from claude_human import background_app as ba

APP = "com.example.chat"
HEAD = "Assertion status system-wide:\n   PreventUserIdleDisplaySleep    1\nListed by owning process:\n"
#: 500 is the app, 501 its helper, 502 the helper's own child, 900 another program
TABLE = {1: {"ppid": 0}, 500: {"ppid": 1}, 501: {"ppid": 500}, 502: {"ppid": 501}, 900: {"ppid": 1}}


class App:
    def __init__(self, pid, takes=True):
        self.pid, self.takes, self.asked = pid, takes, 0

    def processIdentifier(self):
        return self.pid

    def terminate(self):
        self.asked += 1
        return self.takes


def answers(code=0, out="", err=""):
    seen = []

    def run(argv, **kw):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, code, out, err)
    run.seen = seen
    return run


def broken(*_a, **_k):
    raise OSError("no")


def test_pids_tells_not_running_apart_from_cannot_tell():
    assert ba.pids(APP, running=lambda b: [App(500)]) == [500]
    assert ba.pids(APP, running=lambda b: []) == []
    assert ba.pids(APP, running=broken) is None


def test_open_stays_behind_the_other_windows():
    run = answers()
    assert ba.open_app(APP, run=run) == (True, "opened")
    assert run.seen == [["/usr/bin/open", "-g", "-b", APP]]


def test_open_says_why_it_failed():
    assert ba.open_app(APP, run=answers(1, err="Unable to find application\n")) == (False, "Unable to find application")
    ok, why = ba.open_app(APP, run=broken)
    assert not ok and "could not run" in why


def test_every_copy_is_asked_to_quit_and_a_refusal_is_said():
    two = [App(500), App(600, takes=False)]
    assert ba.ask_to_quit(APP, running=lambda b: two) is False
    assert [a.asked for a in two] == [1, 1]
    assert ba.ask_to_quit(APP, running=lambda b: [App(500)]) is True


def test_quit_of_an_app_that_does_not_run_or_cannot_be_read():
    assert ba.ask_to_quit(APP, running=lambda b: []) is False
    assert ba.ask_to_quit(APP, running=broken) is None


def awake(body, running=None, code=0, head=HEAD):
    return ba.holds_awake(APP, running=running or (lambda b: [App(500)]), run=answers(code, head + body),
                          parents=lambda: TABLE)


@pytest.mark.parametrize("pid", [500, 501, 502])
def test_the_app_or_a_process_below_it_keeps_the_screen_awake(pid):
    assert awake(f'   pid {pid}(Chat Helper): [0x1] 00:01:00 NoDisplaySleepAssertion named: "WebRTC"\n') is True


def test_sound_played_for_the_app_counts():
    assert awake('   pid 300(coreaudiod): [0x2] 00:01:00 PreventUserIdleSystemSleep named: "audio"\n'
                 '\tCreated for PID: 501. \n') is True


def test_another_program_and_its_sound_do_not_count():
    assert awake('   pid 900(Player): [0x3] 00:01:00 PreventUserIdleDisplaySleep named: "video"\n'
                 '   pid 300(coreaudiod): [0x4] 00:01:00 PreventUserIdleSystemSleep named: "audio"\n'
                 '\tCreated for PID: 900. \n') is False


def test_an_assertion_that_keeps_nothing_awake_does_not_count():
    assert awake('   pid 500(Chat): [0x5] 00:01:00 BackgroundTask named: "sync"\n\tCreated for PID: 501. \n') is False


def test_awake_cannot_be_told():
    assert awake("", code=1) is None
    assert awake("", head="") is None                    # an answer without its list is no answer
    assert awake("", running=broken) is None
    assert ba.holds_awake(APP, running=lambda b: [App(500)], run=answers(0, HEAD), parents=broken) is None


def test_an_app_that_does_not_run_holds_nothing():
    assert awake("", running=lambda b: []) is False
