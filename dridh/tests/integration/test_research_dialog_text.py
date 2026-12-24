"""The words of the research confirmations, as a person reads them: the real command runs in a real pty and its
summary is read before it asks its one question (the panels show the same text)."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.research import sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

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
    """What the command says before its one question, read from a real pty (then it is left unanswered: nothing is
    recorded). Box-drawing borders and colour codes are stripped, as the panels show plain text."""
    import pty
    import re
    import select
    import time

    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    argv = [DRIDH, *args, "--json", "--project", str(project)]
    pid, descriptor = pty.fork()
    if pid == 0:
        os.execvpe(argv[0], argv, env)
    seen = b""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready, _, _ = select.select([descriptor], [], [], 0.2)
        if not ready:
            continue
        try:
            chunk = os.read(descriptor, 4096)
        except OSError:
            break
        if not chunk:
            break
        seen += chunk
        if re.search(rb"\[(y/N|N/y)\]", seen):
            break
    try:
        os.close(descriptor)
    except OSError:
        pass
    os.waitpid(pid, 0)
    text = re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", seen.decode("utf-8", "replace"))
    lines = [re.sub(r"^[│┃┌┐└┘├┤┬┴┼─━╭╮╰╯>\s]+", "", line).rstrip() for line in text.splitlines()]
    joined = "\n".join(line for line in lines if line and not line.startswith("$ "))
    return re.split(r"Proceed\? \[(?:y/N|N/y)\]", joined)[0].strip()  # the summary, before the one question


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
