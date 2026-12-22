"""The agent marker refuses every human decision. The one exception, the chat form's own answer, is a scope that only
approval.record enters, after it has checked the handler's secret; nothing else in Dridh can be decided under the marker."""
from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from dridh.approvals import decisions, human_approval
from dridh.common.errors import DridhError
from dridh.research import comparison, dossier, handoff

SOURCE = Path(__file__).resolve().parents[2] / "src" / "dridh"


@pytest.fixture(autouse=True)
def under_the_marker(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")


def test_every_human_only_decision_refuses_under_the_marker() -> None:
    connection = MagicMock()  # the refusal is the first thing each does: nothing is touched
    with pytest.raises(DridhError):
        dossier.decide(connection, MagicMock(), session_id="RS-001", decision="APPROVED", reviewer="Mallory")
    with pytest.raises(DridhError):
        handoff.accept(connection, "RS-001", ["F-001"], "Mallory")
    with pytest.raises(DridhError):
        comparison.confirm(connection, "RS-001", expected_revision=1, expected_sha256="a" * 8, reviewer="Mallory")
    with pytest.raises(DridhError):
        decisions.ask(MagicMock(), answer="approve")
    with pytest.raises(DridhError):
        human_approval.refuse_agent_session()


def test_the_exception_is_a_scope_that_ends_with_it_even_when_the_decision_fails() -> None:
    with human_approval.form_handler_scope():
        human_approval.refuse_agent_session()  # not refused inside: this is the form handler's own answer
        assert human_approval.decision_source() == "CHAT"
    with pytest.raises(DridhError):
        human_approval.refuse_agent_session()  # refused again outside
    with pytest.raises(RuntimeError), human_approval.form_handler_scope():
        raise RuntimeError("the decision failed")
    with pytest.raises(DridhError):
        human_approval.refuse_agent_session()  # a failure does not leave the exception open
    assert human_approval.decision_source() == "CLI"


def test_the_chat_channel_cannot_be_claimed_from_the_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(human_approval.SOURCE_VARIABLE, "CHAT")
    assert human_approval.decision_source() == "CLI"


def test_only_approval_record_enters_the_scope() -> None:
    """A source-level guard: the scope is opened in one place, the record handler, and nowhere else."""
    users = []
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"form_handler_scope\(\)", text):
            users.append((path.relative_to(SOURCE).as_posix(), text[: match.start()].count("\n") + 1))
    definitions = [u for u in users if u[0] == "approvals/human_approval.py"]
    others = [u for u in users if u[0] != "approvals/human_approval.py"]
    # approval.record opens it twice (research decisions, and the documents whose services open their own transactions): both
    # inside `record`, after the secret, the source and the caller were checked; nowhere else in Dridh. human_approval itself
    # defines it and opens it once more, inside form_confirmed_scope (the runner of a recorded action: guarded below).
    assert len(definitions) == 2 and others and {path for path, _ in others} == {"approvals/pending.py"}, users
    helper = (SOURCE / "approvals" / "human_approval.py").read_text(encoding="utf-8")
    confirmed = helper[helper.index("def form_confirmed_scope"):]
    assert confirmed.index("with form_handler_scope()") < confirmed.index("\ndef "), "the second use is inside form_confirmed_scope"
    text = (SOURCE / "approvals" / "pending.py").read_text(encoding="utf-8")
    before = text[: text.index("with form_handler_scope()")]
    assert "hmac.compare_digest(given, stored)" in before, "the secret is checked before the scope opens"
    assert 'source != "plugin-form"' in text and "is not available to any agent" in text, "the source and the agent are checked too"


def test_the_confirmed_scope_runs_only_an_action_the_form_handler_queued() -> None:
    """form_confirmed_scope answers a command's own [y/N]: it is opened only by the runner of a queued action, and a job is queued
    only by approval.record, after its secret, source and caller checks (an agent never writes the table)."""
    users = []
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        users.extend(path.relative_to(SOURCE).as_posix() for _ in re.finditer(r"form_confirmed_scope\(\)", text))
    assert sorted(set(users) - {"approvals/human_approval.py"}) == ["approvals/jobs.py"], users
    queued = []
    for path in SOURCE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if re.search(r"jobs\.queue\(", text) or "INSERT INTO approval_action_job" in text:
            queued.append(path.relative_to(SOURCE).as_posix())
    assert sorted(queued) == ["approvals/jobs.py", "approvals/pending.py"], queued
    text = (SOURCE / "approvals" / "pending.py").read_text(encoding="utf-8")
    assert text.index("check_form_handler(payload, caller)", text.index("def record(")) < text.index("jobs.queue(")
