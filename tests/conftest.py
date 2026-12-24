import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _own_window_records(monkeypatch, tmp_path_factory):
    """A test writes what it opens into a folder of its own, never beside the person's, and asks no tmux who it is."""
    monkeypatch.setenv("CLAUDE_HUMAN_STATE", str(tmp_path_factory.mktemp("state")))
    monkeypatch.setenv("CLAUDE_HUMAN_OPENER", "a-test")
    monkeypatch.delenv("CLAUDE_HUMAN_DESKTOP", raising=False)
    from claude_human import births
    monkeypatch.setattr(births, "browser_started", lambda *a, **k: 1.0)
