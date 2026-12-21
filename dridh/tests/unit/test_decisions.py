"""The one decision service: the readable summary, the [y/N] rules, and the remembered name."""

from __future__ import annotations

import io
from pathlib import Path

import pytest

from dridh.approvals import decisions
from dridh.common.errors import DridhError


def decision(**changes) -> decisions.Decision:
    base = decisions.Decision(kind="research.approve", subject="RS-900", title="Approve the research dossier",
                              detail="2 findings, 1 verified.", revision=3, sha256="a" * 64)
    return decisions.Decision(**{**base.__dict__, **changes})


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("DRIDH_AGENT_SESSION", raising=False)


def test_the_summary_is_readable_never_json() -> None:
    text = decisions.summary(decision())
    assert text.splitlines()[0] == "Approve the research dossier"
    assert "RS-900 · revision 3 · SHA-256 aaaaaaaaaaaaaaaa…" in text
    assert "2 findings, 1 verified." in text
    assert "{" not in text and '"' not in text


def test_an_empty_answer_is_no_and_an_unknown_one_is_refused() -> None:
    assert decisions.read(decision(), "") == decisions.NO
    for typed in ("y", "YES", " yes "):
        assert decisions.read(decision(), typed) == decisions.YES
    for typed in ("n", "No"):
        assert decisions.read(decision(), typed) == decisions.NO
    with pytest.raises(ValueError):
        decisions.read(decision(), "maybe")


def test_a_numbered_choice_reads_its_number_or_its_value() -> None:
    answers = (decisions.Answer("start", "Start research"), decisions.Answer("weights", "Use equal weights"),
               decisions.Answer("change", "Change the plan"))
    choice = decision(answers=answers)
    assert decisions.read(choice, "2") == "weights"
    assert decisions.read(choice, "change") == "change"
    assert decisions.read(choice, "") == "change"  # the default is the last, never a silent yes
    with pytest.raises(ValueError):
        decisions.read(choice, "9")


def test_ask_prints_the_summary_then_one_question() -> None:
    out = io.StringIO()
    answer = decisions.ask(decision(), input=io.StringIO("\n"), output=out)
    assert answer == decisions.NO
    shown = out.getvalue()
    assert shown.startswith("Approve the research dossier") and shown.rstrip().endswith("[y/N]")
    assert decisions.ask(decision(), input=io.StringIO("y\n"), output=io.StringIO()) == decisions.YES
    with pytest.raises(ValueError):
        decisions.ask(decision(), input=io.StringIO(""), output=io.StringIO())  # nothing at all


def test_an_agent_session_can_never_decide(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "ses_agent")
    with pytest.raises(DridhError):
        decisions.ask(decision(), answer="yes")


def test_the_name_is_asked_once_then_remembered() -> None:
    assert decisions.remembered() is None
    decisions.remember("Rohit Roy")
    path = decisions._settings_path()
    assert path.is_file() and oct(path.stat().st_mode)[-3:] == "600"
    assert decisions.remembered() == "Rohit Roy"
    assert decisions.reviewer() == "Rohit Roy"
    assert decisions.reviewer("Someone Else") == "Someone Else"
    assert decisions.remember("") == ""  # nothing to remember: unchanged
    assert decisions.remembered() == "Rohit Roy"


def test_the_channel_is_descriptive(monkeypatch: pytest.MonkeyPatch) -> None:
    assert decisions.channel() == "CLI"
    monkeypatch.setenv("DRIDH_DECISION_SOURCE", "DESKTOP")
    assert decisions.channel() == "DESKTOP"
    monkeypatch.setenv("DRIDH_DECISION_SOURCE", "TEST")  # never a real channel
    assert decisions.channel() == "CLI"


def test_saving_a_jev_key_keeps_the_remembered_name() -> None:
    """Both live in the one user settings file: its one writer must never drop either."""
    from dridh.jev import providers

    decisions.remember("Rohit Roy")
    providers.set_key("opencode", "{env:SYNTHETIC_JEV_KEY}")
    assert decisions.remembered() == "Rohit Roy"
    providers.clear_key("opencode")
    assert decisions.remembered() == "Rohit Roy"


def test_an_agent_session_neither_decides_nor_changes_the_remembered_name(monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.cli import research_cli

    decisions.remember("Rohit Roy")
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "ses_agent")
    assert research_cli._reviewer("Mallory") == "Mallory"  # no side effect
    assert decisions.remembered() == "Rohit Roy"
    with pytest.raises(DridhError):
        research_cli._decide("APPROVED", "RS-900", "Mallory", "", None)
    assert decisions.remembered() == "Rohit Roy"  # refused before anything was remembered


def test_the_comparison_summary_is_a_readable_table() -> None:
    from dridh.research import comparison

    definition = {
        "options": [{"id": "alpha", "label": "Alpha"}, {"id": "beta", "label": "Beta"}],
        "criteria": [
            {"id": "price", "definition": "The published price", "direction": "lower", "kind": "numeric", "unit": "USD"},
            {"id": "licence", "definition": "How it is licensed", "direction": "higher", "kind": "categorical"},
        ],
        "weights": {"price": 60, "licence": 40},
        "assumptions": [{"id": "volume", "rationale": "Messages a month", "value": "3000000", "unit": "messages"}],
    }
    assert comparison.summary_text(definition) == "\n".join([
        "Options: Alpha, Beta",
        "Criteria (2):",
        "  ID      Weight  Direction  Unit        What it measures",
        "  price       60  lower      USD         The published price",
        "  licence     40  higher     -           How it is licensed",
        "Assumptions (1):",
        "  volume: Messages a month = 3000000 messages",
    ])


def test_nothing_passes_a_ready_answer_to_the_decision_question() -> None:
    """decisions.ask(answer=...) skips the question, so no CLI option or bridge operation may fill it in: only the
    panels' own records decide, after the person's action."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    pattern = re.compile(r"(?:decisions\.)?ask\([^)]*\banswer\s*=", re.S)
    sources = [*root.glob("src/dridh/**/*.py"), *root.glob("opencode/**/*.ts"), *root.glob("opencode/**/*.js")]
    offenders = [str(path.relative_to(root.parent)) for path in sources
                 if "__pycache__" not in path.parts and "node_modules" not in path.parts
                 and pattern.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert offenders == []
