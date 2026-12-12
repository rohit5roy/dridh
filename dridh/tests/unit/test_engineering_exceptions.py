"""Accepted engineering findings: a person's exception on the existing human-decision path."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.engineering import exceptions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

FINDING = "ENG-0123456789"


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    return info


def test_an_exception_is_a_human_decision_with_scope_and_expiry(project):
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        recorded = exceptions.accept(connection, project.workspace_id, finding_id=FINDING, reviewer="Rohit Roy",
                                     reason="The legacy adapter cannot be reused yet.", scope="story", expires="2099-01-01")
        state = exceptions.state(connection, project.workspace_id, FINDING)
        row = connection.execute("SELECT decision_type, subject_kind, actor_type, actor_name, source FROM human_decision WHERE id=?",
                                 (recorded["decision_id"],)).fetchone()
        in_force = exceptions.accepted_map(connection, project.workspace_id)
    assert recorded["finding_id"] == FINDING
    assert state["reviewer"] == "Rohit Roy" and state["scope"] == "story" and state["expires"] == "2099-01-01"
    assert state["reason"] == "The legacy adapter cannot be reused yet." and state["expired"] is False
    assert tuple(row) == (exceptions.DECISION_TYPE, exceptions.SUBJECT_KIND, "HUMAN", "Rohit Roy", "CLI")
    assert FINDING in in_force


def test_an_expired_exception_is_no_longer_in_force(project):
    soon = (date.today() + timedelta(days=1)).isoformat()
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        exceptions.accept(connection, project.workspace_id, finding_id=FINDING, reviewer="R", reason="why", scope="feature", expires=soon)
        assert exceptions.accepted_map(connection, project.workspace_id)
        later = exceptions.state(connection, project.workspace_id, FINDING, today=date.today() + timedelta(days=2))
        assert later["expired"] is True
        assert exceptions.accepted_map(connection, project.workspace_id, today=date.today() + timedelta(days=2)) == {}


@pytest.mark.parametrize("bad", [
    {"finding_id": "F-01", "scope": "story", "expires": "2099-01-01", "reason": "why"},
    {"finding_id": FINDING, "scope": "everything", "expires": "2099-01-01", "reason": "why"},
    {"finding_id": FINDING, "scope": "story", "expires": "2020-01-01", "reason": "why"},
    {"finding_id": FINDING, "scope": "story", "expires": "next year", "reason": "why"},
    {"finding_id": FINDING, "scope": "story", "expires": "2099-01-01", "reason": "  "},
])
def test_an_exception_needs_a_finding_id_scope_future_expiry_and_reason(project, bad):
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        with pytest.raises(DridhError):
            exceptions.accept(connection, project.workspace_id, reviewer="R", **bad)


def test_the_reserved_system_name_cannot_accept_an_exception(project):
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        with pytest.raises(DridhError):
            exceptions.accept(connection, project.workspace_id, finding_id=FINDING, reviewer="DRIDH-AUTO",
                              reason="why", scope="story", expires="2099-01-01")


def test_a_card_shows_an_accepted_finding_and_says_when_an_exception_expired():
    from dridh.ui.state import _engineering_card

    checks = {"architecture": {"state": "failed", "findings": ["ENG-0123456789 AR-01: CMP-02 depends on CMP-01"]},
              "measured": {"state": "warning", "findings": ["SRP-FUNCTION: too long"]}}
    live = {"ENG-0123456789": {"reviewer": "Rohit", "expires": "2099-01-01", "reason": "Legacy adapter", "expired": False}}
    card = _engineering_card(checks, live)
    assert card["groups"]["enforced"][0]["accepted"] == [
        {"id": "ENG-0123456789", "line": "accepted by Rohit until 2099-01-01: Legacy adapter"}]
    expired = _engineering_card(checks, {**live, "ENG-0123456789": {**live["ENG-0123456789"], "expired": True}})
    assert expired["groups"]["enforced"][0]["accepted"][0]["line"].startswith("exception expired on 2099-01-01")
