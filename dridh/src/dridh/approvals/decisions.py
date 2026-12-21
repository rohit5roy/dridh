"""One decision service for every surface: the chat, the CLI and the panels.

A decision is described once - what is decided, for which object and revision, with its hash, the
answers allowed, and what to say when the object changed - and recorded once, with who, when and
which channel (CHAT, CLI, PANEL). The surfaces only present it:

* the CLI prints a short readable summary and one ``[y/N]`` (an empty answer is No);
* the panels show one button per answer (their helpers read the same prompt);
* the chat shows a plugin form that Dridh creates itself, answered with one click.

The person's name is asked at most once: it is remembered in the user's own settings file, and the
OS user name is the fallback. Agents can never make a decision (``refuse_agent_session``).
"""

from __future__ import annotations

import getpass
import os
import sys
from dataclasses import dataclass, field
from typing import Any

YES, NO = "yes", "no"


@dataclass(frozen=True)
class Answer:
    value: str
    label: str
    description: str = ""


@dataclass(frozen=True)
class Decision:
    """What a person is asked, once, for one object and revision."""
    kind: str                     # research.approve, designer.approve, deliver.merge, ...
    subject: str                  # RS-003, the TDD path, the run id
    title: str                    # one line: what is decided
    detail: str = ""              # the readable body (what was checked, where it is)
    revision: int | None = None
    sha256: str | None = None
    answers: tuple[Answer, ...] = (Answer(YES, "Yes, do it"), Answer(NO, "No, cancel"))
    outdated: str = "It changed since you looked, so nothing was recorded. Run the command again to see the new revision."
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def answer_values(self) -> tuple[str, ...]:
        return tuple(answer.value for answer in self.answers)

    def default(self) -> str:
        """What an empty answer means: No when there is one (never a silent yes)."""
        return NO if NO in self.answer_values else self.answers[-1].value


def summary(decision: Decision) -> str:
    """The readable summary every surface shows before asking: never JSON."""
    lines = [decision.title] if decision.title else []
    if decision.revision is not None or decision.sha256:
        bound = " · ".join(part for part in (f"revision {decision.revision}" if decision.revision is not None else "",
                                            f"SHA-256 {decision.sha256[:16]}…" if decision.sha256 else "") if part)
        lines.append(f"  {decision.subject} · {bound}")
    elif decision.subject and decision.subject not in decision.title:
        lines.append(f"  {decision.subject}")
    for line in str(decision.detail or "").splitlines():
        lines.append(line.rstrip())  # as written: the panels' dialogs wrap it, the text does not
    return "\n".join(lines)


def prompt(decision: Decision) -> str:
    """The one question: [y/N] for a yes/no decision, a numbered choice otherwise (its default last)."""
    if set(decision.answer_values) == {YES, NO}:
        return "Proceed? [y/N] " if decision.answers[0].value == YES else "Proceed? [N/y] "
    return "Choose " + ", ".join(f"{number}={answer.value}" for number, answer in enumerate(decision.answers, start=1)) \
        + f" (default {decision.default()}): "


def read(decision: Decision, typed: str) -> str:
    """The answer a typed line means: empty is the default (No for a yes/no decision), y/yes/n/no, or a
    number for a numbered choice. An unknown line is refused (ValueError): nothing is guessed."""
    text = (typed or "").strip().lower()
    if not text:
        return decision.default()
    if set(decision.answer_values) == {YES, NO}:
        if text in ("y", "yes"):
            return YES
        if text in ("n", "no"):
            return NO
        raise ValueError(f"Answer y or n (empty is No): {typed!r}")
    if text.isdigit() and 1 <= int(text) <= len(decision.answers):
        return decision.answers[int(text) - 1].value
    match = next((answer.value for answer in decision.answers if text == answer.value or text == answer.label.lower()), None)
    if match is None:
        raise ValueError(f"Answer one of {', '.join(decision.answer_values)}: {typed!r}")
    return match


def ask(decision: Decision, *, answer: str | None = None, input: Any = None, output: Any = None) -> str:
    """Show the summary and ask once. ``answer`` skips the question (a panel passing the button's answer)."""
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()
    if answer is not None:
        return read(decision, answer)
    out = output or sys.stderr
    out.write(summary(decision) + "\n")
    out.write(prompt(decision))
    out.flush()
    typed = (input or sys.stdin).readline()
    if typed == "":  # no input at all (not even a newline): nothing is decided
        raise ValueError("No answer was given.")
    return read(decision, typed)


# --------------------------------------------------------------------------------- the person's name


def _settings_path():
    from dridh.config.dridh_yaml import user_config_path

    return user_config_path()


def remembered() -> str | None:
    """The name the person gave once, from their own settings file."""
    import yaml

    path = _settings_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        name = ((data.get("person") or {}).get("name") or "").strip()
        return name or None
    except (OSError, ValueError, AttributeError):
        return None


def remember(name: str) -> str:
    """Keep the name for next time, in the user's settings file (never in the project)."""
    import yaml

    clean = (name or "").strip()
    if not clean:
        return ""
    path = _settings_path()
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {} if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    data.setdefault("person", {})["name"] = clean
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return clean


def reviewer(explicit: str | None = None) -> str:
    """Who decides: the name given, else the remembered one, else the OS user name (asked once by the CLI)."""
    return (explicit or remembered() or getpass.getuser()).strip()


def channel() -> str:
    """Where the decision was made, descriptive only (not a measure of authentication)."""
    from dridh.approvals.human_approval import decision_source

    return decision_source(os.environ)
