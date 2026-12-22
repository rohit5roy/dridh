"""What Dridh's agents tell a person to do.

* A decision that has a form in the chat (the plan, a comparison, the dossier, a paused limit) is never answered with a terminal
  command: the agents and the refusals they relay point to the form (`/dridh-decisions` lists what waits).
* Every command an agent profile suggests is complete: it runs with `--help` and its exact arguments, so a person who types it
  gets the command and not an error about a missing word or an option that does not exist.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

import dridh
from dridh.cli.main import app

ROOT = Path(dridh.__file__).resolve().parents[2]
AGENTS = sorted((ROOT / "opencode" / "agents").rglob("*.md"))
COMMAND = re.compile(r"`(dridh [^`]+)`")
# everything the registry says is done inside OpenCode (a form in the chat, or the key's own screen): its terminal command is
# never advice to a person
from dridh.approvals import registry  # noqa: E402

FORMED = re.compile(r"dridh (" + "|".join(sorted((re.escape(c) for a in registry.ACTIONS if a.where == registry.CHAT for c in a.commands),
                                               key=len, reverse=True)) + r")\b")


def _commands() -> list[tuple[str, str]]:
    found = []
    for path in AGENTS:
        for match in COMMAND.finditer(path.read_text(encoding="utf-8")):
            found.append((path.name, match.group(1)))
    return found


def _runnable(command: str) -> list[str] | None:
    """The command's words with its placeholders filled in (RS-NNN → RS-001, <name> → Name, N → 1); None when it names a choice
    (`a|b`) or an ellipsis, which is not one command."""
    if "|" in command or "..." in command or "{" in command:
        return None
    words = []
    for word in command.split()[1:]:
        word = re.sub(r"<[^>]*>", "X", word)
        word = re.sub(r"\bRS-N+\b", "RS-001", word)
        word = re.sub(r"\bF-N+\b", "F-001", word)
        words.append("1" if word == "N" else word.strip('"'))
    return words


def test_no_agent_sends_a_person_to_a_terminal_for_a_decision_that_has_a_form() -> None:
    offenders = [f"{name}: {command}" for name, command in _commands() if FORMED.search(command)]
    assert offenders == [], offenders
    for path in AGENTS:  # and the prose: no 'run it in a terminal' beside these decisions
        text = path.read_text(encoding="utf-8")
        assert not re.search(r"dridh research (approve|reject|confirm)[^.\n]*terminal", text), path.name


def test_the_advice_the_runtime_relays_names_the_chat_form_not_a_terminal_command() -> None:
    from dridh.common.errors import RECOVERY_GUIDANCE, ErrorCode
    from dridh.research import sessions

    for text in (sessions.BUDGET_ADVICE, sessions.RESEARCHER_PAUSED_NEXT, sessions.NEXT_STEP["budget"]):
        assert "form in your chat" in text and "dridh research" not in text, text
    assert "form in your chat" in RECOVERY_GUIDANCE[ErrorCode.BUDGET_EXCEEDED]


def test_every_command_an_agent_suggests_runs_with_its_exact_arguments() -> None:
    """Each command an agent prompt still names (none, now: they point to the chat) parses with its exact arguments."""
    for where, command in sorted(c for c in set(_commands()) if _runnable(c[1]) is not None):  # a choice (a|b) is not one command
        words = _runnable(command)
        result = CliRunner().invoke(app, [*words, "--help"])
        assert result.exit_code == 0, f"{where}: `{command}` -> {result.output[:200]}"


# ------------------------------------------------------------------------------------------------- the whole of it (E.4)
#
# The goal: nothing a person does needs a terminal. `advice_debt.json` is what still names a `dridh <command>` for a person, in the
# agent prompts and in the Python texts (recovery, next steps, cards); it may only shrink. The exceptions are the bootstrap
# install and the documentation's optional command-line section.
import json  # noqa: E402

DEBT = json.loads((Path(__file__).parent / "advice_debt.json").read_text(encoding="utf-8"))
BOOTSTRAP = {"dridh install"}


def test_no_new_terminal_command_in_the_agent_prompts() -> None:
    now = {command for _, command in _commands()} - BOOTSTRAP
    new = sorted(now - set(DEBT["agents"]))
    assert new == [], f"an agent prompt now sends a person to a terminal; point to the chat form or the panel instead: {new}"


def test_no_new_terminal_command_in_the_python_texts() -> None:
    src = ROOT / "src" / "dridh"
    counts = {}
    for path in src.rglob("*.py"):
        relative = path.relative_to(src).as_posix()
        if relative.startswith(("cli/", "assets/")):
            continue
        found = len(re.findall(r"`dridh [a-z]", path.read_text(encoding="utf-8")))
        if found:
            counts[relative] = found
    grown = {file: (count, DEBT["py"].get(file, 0)) for file, count in counts.items() if count > DEBT["py"].get(file, 0)}
    assert grown == {}, f"more `dridh <command>` advice than before (now, allowed): {grown}"


def test_the_debt_list_is_exact_so_it_shrinks_as_each_action_moves_into_opencode() -> None:
    """A command that no longer appears leaves the list at once: what is left is exactly what still sends a person to a terminal."""
    now = {command for _, command in _commands()} - BOOTSTRAP
    assert sorted(set(DEBT["agents"]) - now) == [], "remove these from advice_debt.json: they are no longer advised"
    src = ROOT / "src" / "dridh"
    for file, allowed in DEBT["py"].items():
        found = len(re.findall(r"`dridh [a-z]", (src / file).read_text(encoding="utf-8"))) if (src / file).is_file() else 0
        assert found == allowed, f"{file}: {found} now, {allowed} in advice_debt.json: lower it"
