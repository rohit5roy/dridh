"""The words of the research confirmations, as the desktop panels show them: read from the real command through the pty helper
the panels use (it relays what Dridh asks for before a typed confirmation)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.research import sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

HELPER = Path(__file__).resolve().parents[2] / "opencode" / "plugins" / "dridh-bridge" / "gui" / "src" / "confirm.py"
DRIDH = str(Path(sys.executable).with_name("dridh"))


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "orders"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    info, _ = init_workspace(root, mode="new")
    store = StateStore(info.state_db, info.workspace_id)
    store.open()
    with store.transaction() as connection:
        sessions.start(connection, info, question="Should orders retry payments?", mode="codebase", actor="agent:dridh/researcher")
        sessions.stop(connection, "RS-001", "cli:person")
    store.close()
    return root


def asked(project: Path, *args: str) -> str:
    """What the command asks the person, before the typed phrase."""
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    process = subprocess.Popen([sys.executable, "-I", "-c", HELPER.read_text(encoding="utf-8"), json.dumps([DRIDH, *args, "--json", "--project", str(project)])],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    line = process.stdout.readline()
    process.stdin.close()  # no answer: the command stops, nothing is recorded
    process.communicate(timeout=60)
    event = json.loads(line)
    assert event["event"] == "prompt", event
    return event["summary"]


def test_raise_budget_names_the_real_limit_and_says_continue(project: Path) -> None:
    text = asked(project, "research", "budget", "RS-001", "--max-total-tokens", "8000000")
    assert "max_total_tokens: 4000000 -> 8000000" in text
    assert "Continue picks the session up afterwards" in text
    assert "resume continues" not in text.lower()


def test_continue_has_no_hard_line_break_inside_its_sentence(project: Path) -> None:
    text = asked(project, "research", "continue", "RS-001")
    lines = [line for line in text.splitlines() if line.strip()]
    assert len(lines) <= 2, lines  # the status line, then one sentence: the dialog wraps it, the text does not
    assert "never a new one" in lines[-1] and lines[-1].startswith("It resumes if it is paused")
    assert not lines[-1].endswith("the") and "to the\n" not in text
