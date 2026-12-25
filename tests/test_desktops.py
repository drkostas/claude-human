"""Desktops through yabai: verified effects, labels over indices, and loud unreadable answers."""
import json

import pytest

from claude_human import desktops


class FakeYabai:
    """Answers yabai -m calls from a small model of the machine."""

    def __init__(self, spaces=None, create_works=True):
        self.spaces = spaces if spaces is not None else [
            {"uuid": "U1", "index": 1, "label": "one", "is-visible": True},
            {"uuid": "U2", "index": 2, "label": "", "is-visible": False}]
        self.create_works = create_works
        self.windows = [{"id": 7, "space": 2, "has-focus": False}, {"id": 8, "space": 1, "has-focus": True}]
        self.focus_works = True
        self.commands = []
        self.renumber = []

    def run(self, cmd, **k):
        class R:
            returncode, stdout, stderr = 0, "", ""
        r = R()
        args = cmd[2:]
        self.commands.append(args)
        if args[:2] == ["query", "--spaces"]:
            r.stdout = json.dumps(self.spaces)
        elif args[:2] == ["query", "--windows"]:
            r.stdout = json.dumps(self.windows)
        elif args[:1] == ["window"] and args[2:] == ["--focus"]:
            if self.focus_works:
                for w in self.windows:
                    w["has-focus"] = str(w["id"]) == args[1]
        elif args[:1] == ["space"]:
            rest = args[1:]
            if rest == ["--create"]:
                if self.create_works:
                    self.spaces.append({"uuid": f"U{len(self.spaces) + 1}", "index": len(self.spaces) + 1,
                                        "label": "", "is-visible": False})
            elif len(rest) == 3 and rest[1] == "--label":
                if self.renumber:
                    self.renumber.pop()(self)         # another program changed the desktops just before this command
                for s in self.spaces:
                    if rest[0] in (str(s["index"]), s["label"]):
                        for other in self.spaces:     # yabai moves a label, two desktops never carry the same one
                            if other["label"] == rest[2]:
                                other["label"] = ""
                        s["label"] = rest[2]
                        break
            elif len(rest) == 2 and rest[1] == "--destroy":
                self.spaces = [s for s in self.spaces if s["label"] != rest[0]]
            elif rest[0] == "--focus":
                if any(s["is-visible"] and str(s["index"]) == rest[1] for s in self.spaces):
                    # what yabai answers when the desktop asked for is already the visible one
                    r.returncode, r.stderr = 1, "cannot focus an already focused space."
                    return r
                for s in self.spaces:
                    s["is-visible"] = str(s["index"]) == rest[1]
        return r


@pytest.fixture
def fake(monkeypatch, tmp_path):
    f = FakeYabai()
    monkeypatch.setattr(desktops, "LOCK", str(tmp_path / "turn.lock"))
    monkeypatch.setattr(desktops.subprocess, "run", f.run)
    return f


def test_spaces_and_index_resolve_by_label(fake):
    assert desktops.spaces()[0] == {"uuid": "U1", "index": 1, "label": "one", "visible": True}
    assert desktops.index_of("one") == 1 and desktops.index_of("gone") is None
    assert desktops.index_of("") is None
    assert desktops.visible_label() == "one"


def test_create_finds_the_new_desktop_by_uuid_and_labels_it(fake):
    made = desktops.create("work")
    assert made == {"index": 3, "uuid": "U3"}
    assert desktops.index_of("work") == 3


def test_create_refuses_a_duplicate_label_and_a_noop_create(fake):
    with pytest.raises(RuntimeError, match="already exists"):
        desktops.create("one")
    fake.create_works = False
    with pytest.raises(RuntimeError, match="nothing was created"):
        desktops.create("fresh")


def test_a_forgotten_label_is_put_back_before_destroy(fake):
    assert desktops.relabel("U2", "mine") is True
    assert desktops.destroy("mine", "U2") is True
    assert desktops.index_of("mine") is None
    assert desktops.destroy("mine", "U2") is True          # gone twice is still True
    assert desktops.relabel("U-gone", "x") is False


def _a_desktop_comes_first(f):
    """Another program puts a desktop in front, so every number grows by one."""
    for x in f.spaces:
        x["index"] += 1
    f.spaces.insert(0, {"uuid": "U0", "index": 1, "label": "", "is-visible": False})


def test_a_label_ends_on_the_desktop_it_was_meant_for_when_the_numbers_change(fake):
    # three programs that each made and removed a desktop took the label off a person's own one that way
    fake.renumber = [_a_desktop_comes_first]
    assert desktops.relabel("U2", "mine") is True
    assert {s["uuid"]: s["label"] for s in fake.spaces} == {"U0": "", "U1": "one", "U2": "mine"}


def test_an_empty_label_takes_off_the_one_of_that_desktop_and_no_other(fake):
    fake.spaces.append({"uuid": "U3", "index": 3, "label": "work", "is-visible": False})
    fake.renumber = [_a_desktop_comes_first]
    assert desktops.relabel("U3", "") is True and desktops.relabel("U2", "") is True
    assert {s["uuid"]: s["label"] for s in fake.spaces} == {"U0": "", "U1": "one", "U2": "", "U3": ""}


def test_a_new_desktop_is_named_although_the_numbers_change(fake):
    fake.renumber = [_a_desktop_comes_first]
    assert desktops.create("work") == {"index": 4, "uuid": "U3"}
    assert {s["uuid"]: s["label"] for s in fake.spaces} == {"U0": "", "U1": "one", "U2": "", "U3": "work"}


def test_a_label_that_never_ends_on_its_desktop_raises_and_every_other_label_stays(fake):
    fake.renumber = [_a_desktop_comes_first] * 9
    with pytest.raises(RuntimeError, match="did not stick"):
        desktops.relabel("U2", "mine")
    assert [s["label"] for s in fake.spaces if s["label"]] == ["one"]


def test_destroy_with_a_uuid_never_removes_another_desktop_that_carries_the_label(fake):
    fake.spaces.append({"uuid": "U3", "index": 3, "label": "mine", "is-visible": False})
    assert desktops.destroy("mine", "U2") is True          # U2 lost its label, and U3 carries it
    assert [s["uuid"] for s in fake.spaces] == ["U1", "U3"]
    assert desktops.destroy("mine", "U2") is True and [s["uuid"] for s in fake.spaces] == ["U1", "U3"]


def test_two_programs_take_turns_with_the_desktops(fake, monkeypatch):
    monkeypatch.setattr(desktops, "TURN_S", 0.1)
    with desktops._turn():
        fake.commands.clear()
        for change in (lambda: desktops.create("work"), lambda: desktops.relabel("U2", "x"), lambda: desktops.destroy("one")):
            with pytest.raises(RuntimeError, match="another program"):
                change()
        assert fake.commands == []
    assert desktops.create("work")["uuid"] == "U3"


def test_label_for_makes_a_stable_label_from_the_uuid(fake):
    fake.spaces[1]["uuid"] = "3B2A-99"
    assert desktops.label_for("3B2A-99") == "d-3b2a"
    assert desktops.label_for("U1") == "one"
    assert desktops.label_for("missing") is None


def test_focus_is_verified(fake):
    assert desktops.focus(2) is True
    assert desktops.visible_label() == ""                  # U2 has no label


def test_focusing_the_desktop_already_shown_is_true(fake):
    # yabai refuses to focus the visible desktop again, and that is not a failure to show it
    assert desktops.focus(1) is True
    assert desktops.focus(2) is True and desktops.focus(2) is True


def test_any_other_focus_error_still_raises(fake, monkeypatch):
    class R:
        returncode, stdout, stderr = 1, "", "could not locate space with mission-control index '9'."
    real = fake.run
    monkeypatch.setattr(desktops.subprocess, "run",
                        lambda cmd, **k: R() if cmd[2:4] == ["space", "--focus"] else real(cmd, **k))
    with pytest.raises(RuntimeError, match="could not locate"):
        desktops.focus(9)


def test_an_unreadable_answer_raises_instead_of_reading_empty(monkeypatch):
    class R:
        returncode, stdout, stderr = 0, "[", ""
    monkeypatch.setattr(desktops.subprocess, "run", lambda *a, **k: R())
    with pytest.raises(RuntimeError, match="unreadable"):
        desktops.query("--spaces")


class LockedYabai(FakeYabai):
    """A locked screen: the all-desktops answer is cut off, the per-display one is whole."""

    def __init__(self, displays):
        super().__init__()
        self.displays = displays

    def run(self, cmd, **k):
        class R:
            returncode, stdout, stderr = 0, "", ""
        r = R()
        args = cmd[2:]
        self.commands.append(args)
        if args == ["query", "--spaces"]:
            r.stdout = "[\n"
        elif args[:3] == ["query", "--spaces", "--display"]:
            n = int(args[3])
            if n > len(self.displays):
                r.returncode, r.stderr = 1, f"could not locate display with arrangement index '{n}'."
            else:
                r.stdout = json.dumps(self.displays[n - 1])
        return r


def test_a_locked_screen_is_read_one_display_at_a_time(monkeypatch):
    f = LockedYabai([[{"uuid": "U1", "index": 1, "label": "one", "is-visible": True}],
                     [{"uuid": "U2", "index": 2, "label": "two", "is-visible": True}]])
    monkeypatch.setattr(desktops.subprocess, "run", f.run)
    assert [s["uuid"] for s in desktops.spaces()] == ["U1", "U2"]
    assert ["query", "--spaces", "--display", "3"] in f.commands      # stopped at the first missing one


def test_a_display_that_fails_is_not_the_last_display(monkeypatch):
    f = LockedYabai([[{"uuid": "U1", "index": 1, "label": "one", "is-visible": True}]])
    whole = f.run

    def second_display_fails(cmd, **k):
        r = whole(cmd, **k)
        if cmd[2:] == ["query", "--spaces", "--display", "2"]:
            r.returncode, r.stderr = 1, "failed to connect to socket"
        return r

    monkeypatch.setattr(desktops.subprocess, "run", second_display_fails)
    with pytest.raises(RuntimeError, match="unreadable"):
        desktops.spaces()                                   # never the first display's desktops alone


def test_when_no_display_answers_the_first_error_is_raised(monkeypatch):
    f = LockedYabai([])
    monkeypatch.setattr(desktops.subprocess, "run", f.run)
    with pytest.raises(RuntimeError, match="unreadable"):
        desktops.spaces()


def test_focus_window_is_true_only_once_yabai_says_the_window_has_the_focus(fake):
    assert desktops.focus_window(7) is True
    assert ["window", "7", "--focus"] in fake.commands
    fake.focus_works = False
    assert desktops.focus_window(8) is False, "an exit 0 with the focus elsewhere is not a focus"


class Skylight:
    """Stands in for macOS's own library: `state` holds what it says of each window (0, 1, or nothing written)."""

    def __init__(self, state, connection=7):
        self.state, self.connection = state, connection

    def SLSMainConnectionID(self):
        return self.connection

    def SLSWindowIsOrderedIn(self, connection, window, answer):
        if window.value not in self.state:
            return 1000
        if self.state[window.value] is not None:
            answer._obj.value = self.state[window.value]
        return 0


def test_a_window_that_is_kept_hidden_is_told_from_one_on_another_desktop(monkeypatch):
    monkeypatch.setattr(desktops.ctypes, "CDLL", lambda _path: Skylight({1: 1, 2: 0, 3: None}))
    assert desktops.shown([1, 2, 3, 4]) == {1: True, 2: False, 3: None, 4: None}


def test_without_a_session_or_the_call_nothing_is_called_hidden(monkeypatch):
    monkeypatch.setattr(desktops.ctypes, "CDLL", lambda _path: Skylight({1: 0}, connection=0))
    assert desktops.shown([1]) == {1: None}
    monkeypatch.setattr(desktops.ctypes, "CDLL", lambda _path: object())
    assert desktops.shown([1]) == {1: None}
    monkeypatch.undo()
    assert desktops.shown([1], library="/no/such/library") == {1: None}
    assert desktops.shown([]) == {}


def _screen(monkeypatch, *, jumps_to=2, front_app="Browser"):
    """A Mac with desktops 1 to 3 that yabai speaks for. `jump()` is what macOS does by itself."""
    state = {"shown": 1, "front": {"id": 10, "app": "Editor"}, "focused": []}
    windows = {1: {"id": 10, "app": "Editor"}, 2: {"id": 20, "app": front_app}, 3: None}

    def query(what, **_k):
        if what == "--spaces":
            return [{"uuid": f"D-{i}", "index": i, "is-visible": i == state["shown"], "has-focus": i == state["shown"]} for i in (1, 2, 3)]
        return [{**w, "has-focus": w == state["front"]} for w in windows.values() if w]

    def show(index):
        state.update(shown=index, front=windows[index])

    def focus(index, **_k):
        state["focused"].append(index)
        state.update(shown=index, front=None)
        return True

    def focus_window(window, **_k):
        state["focused"].append(("window", window))
        state["front"] = next(w for w in windows.values() if w and w["id"] == window)
        return True

    monkeypatch.setattr(desktops, "query", query)
    monkeypatch.setattr(desktops, "focus", focus)
    monkeypatch.setattr(desktops, "focus_window", focus_window)
    state["jump"] = lambda: show(jumps_to)
    return state


def test_a_jump_is_taken_back_with_the_window_that_was_in_front(monkeypatch):
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 3600.0, step=0.01):
        s["jump"]()
    assert s["shown"] == 1 and s["focused"] == [1, ("window", 10)]


def test_a_jump_that_comes_after_the_block_is_waited_for(monkeypatch):
    import threading
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 3600.0, wait=5.0, step=0.01):
        late = threading.Timer(0.1, s["jump"])
        late.start()
    late.join()
    assert s["shown"] == 1 and s["focused"] == [1, ("window", 10)], "it is there after the jump, not before it"


def test_a_screen_that_did_not_change_is_left_alone(monkeypatch):
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 3600.0, wait=0.05, step=0.01):
        pass
    assert s["focused"] == []


def test_a_desktop_the_person_chose_meanwhile_stays(monkeypatch):
    for idle in (lambda: 0.0, lambda: None):
        s = _screen(monkeypatch, front_app="Notes")
        with desktops.view_kept("Browser", idle=idle, step=0.01):
            s["jump"]()
        assert s["shown"] == 2 and s["focused"] == [], "they typed or it cannot be read, and no window of the browser is in front"


def test_the_browser_in_front_is_taken_back_also_while_the_person_types(monkeypatch):
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 0.0, step=0.01):
        s["jump"]()
    assert s["shown"] == 1


def test_a_failure_in_the_block_goes_on_and_the_screen_still_returns(monkeypatch):
    s = _screen(monkeypatch)
    with pytest.raises(KeyError), desktops.view_kept("Browser", idle=lambda: 3600.0, step=0.01):
        s["jump"]()
        raise KeyError("x")
    assert s["shown"] == 1


def test_without_yabai_nothing_is_raised(monkeypatch):
    def silent(*_a, **_k):
        raise RuntimeError("no yabai")
    monkeypatch.setattr(desktops, "query", silent)
    with desktops.view_kept("Browser", idle=lambda: 3600.0):
        done = True
    assert done


def test_half_an_answer_of_yabai_is_unknown_and_moves_nothing(monkeypatch):
    s = _screen(monkeypatch)
    monkeypatch.setattr(desktops, "query", lambda what, **_k: [{"index": 1, "has-focus": True, "is-visible": True}])
    with desktops.view_kept("Browser", idle=lambda: 3600.0):
        s["jump"]()
    assert s["focused"] == []


def test_a_long_block_leaves_a_person_who_went_to_the_browser_themselves(monkeypatch):
    for idle in (lambda: 0.0, lambda: None):
        s = _screen(monkeypatch)
        with desktops.view_kept("Browser", idle=idle, step=0.01, only_untouched=True):
            s["jump"]()
        assert s["shown"] == 2 and s["focused"] == []
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 3600.0, step=0.01, only_untouched=True):
        s["jump"]()
    assert s["shown"] == 1


def test_a_key_pressed_during_the_first_look_is_the_persons(monkeypatch):
    # the look at the screen takes a second here, and the person changes the desktop in the middle of it
    s, now = _screen(monkeypatch, front_app="Notes"), [100.0]
    monkeypatch.setattr(desktops.time, "monotonic", lambda: now[0])
    ask = desktops.query

    def slow(what, **k):
        now[0] += 0.5
        return ask(what, **k)
    monkeypatch.setattr(desktops, "query", slow)
    key_at = 100.7
    with desktops.view_kept("Browser", idle=lambda: now[0] - key_at, step=0.01):
        s["jump"]()
    assert s["shown"] == 2 and s["focused"] == []


def test_a_screen_that_was_moved_on_purpose_is_left(monkeypatch):
    for moved, ends_on in ((True, 2), (False, 1)):
        s = _screen(monkeypatch)
        with desktops.view_kept("Browser", idle=lambda: 3600.0, step=0.01, leave=lambda moved=moved: moved):
            s["jump"]()
        assert s["shown"] == ends_on
    s = _screen(monkeypatch)
    with desktops.view_kept("Browser", idle=lambda: 3600.0, wait=0.02, step=0.01, leave=lambda: 1 / 0):
        pass
    assert s["shown"] == 1, "nobody is asked when nothing moved"
