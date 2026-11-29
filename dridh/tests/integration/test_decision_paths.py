"""Human and system decisions stay on separate paths, enforced by the service and by the database itself (schema v19)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dridh.approvals.human_approval import check_reviewer, decision_source, record_human_decision, refuse_agent_session
from dridh.common.errors import DridhError
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace


@pytest.fixture()
def store(tmp_path: Path):
    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    with StateStore(info.state_db, info.workspace_id) as opened:
        yield opened, info.workspace_id


def _human(connection, workspace, **overrides):
    values = {"decision_type": "MERGE_APPROVAL", "reviewer": "Rohit Roy", "subject_kind": "RUN", "subject_id": "run-1"}
    values.update(overrides)
    return record_human_decision(connection, workspace, **values)


def test_a_human_decision_is_recorded_with_its_type_source_and_audit_event(store):
    opened, workspace = store
    with opened.transaction() as connection:
        decision_id = _human(connection, workspace, source="DESKTOP")
    row = opened.connection.execute("SELECT * FROM human_decision WHERE id=?", (decision_id,)).fetchone()
    assert (row["actor_type"], row["actor_name"], row["source"], row["decision_type"]) == ("HUMAN", "Rohit Roy", "DESKTOP", "MERGE_APPROVAL")
    audit = opened.connection.execute("SELECT action FROM audit_event WHERE entity_id=?", (decision_id,)).fetchone()
    assert audit["action"] == "HUMAN_DECISION_MERGE_APPROVAL"


@pytest.mark.parametrize("name", ["DRIDH-AUTO", "dridh-auto", " Dridh-Auto ", "DRIDH-AUTO/SYSTEM/LOT_RELEASE", "", "   "])
def test_the_human_service_refuses_the_reserved_system_name_and_empty_names(store, name):
    opened, workspace = store
    with pytest.raises(DridhError), opened.transaction() as connection:
        _human(connection, workspace, reviewer=name)


@pytest.mark.parametrize("decision_type", ["LOT_RELEASE", "PLAN_EXECUTION_READY", "SYSTEM_RELEASE", "ANYTHING"])
def test_the_human_service_refuses_non_human_decision_types(store, decision_type):
    opened, workspace = store
    with pytest.raises(DridhError), opened.transaction() as connection:
        _human(connection, workspace, decision_type=decision_type)


def test_a_document_approval_needs_the_exact_revision_and_hash(store):
    opened, workspace = store
    with pytest.raises(DridhError), opened.transaction() as connection:
        _human(connection, workspace, decision_type="HUMAN_APPROVAL", subject_kind="USE_CASE", subject_id="doc")


def _raw_human(connection, workspace, **overrides):
    values = {"id": "x", "workspace_id": workspace, "decision_type": "MERGE_APPROVAL", "decision": "APPROVED", "actor_type": "HUMAN",
              "actor_name": "Rohit", "source": "CLI", "subject_kind": "RUN", "subject_id": "r", "created_at": "now"}
    values.update(overrides)
    connection.execute(f"INSERT INTO human_decision({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))


@pytest.mark.parametrize("override", [
    {"actor_name": "DRIDH-AUTO"}, {"actor_name": "dridh-auto"}, {"actor_name": "Dridh-Auto/SYSTEM/X"}, {"actor_name": " "},
    {"actor_type": "SYSTEM"}, {"decision_type": "LOT_RELEASE"}, {"source": "AGENT"},
    {"decision_type": "HUMAN_APPROVAL", "subject_kind": "RUN"},
])
def test_the_database_refuses_a_bad_human_row_even_without_the_service(store, override):
    opened, workspace = store
    with pytest.raises(sqlite3.IntegrityError):
        _raw_human(opened.connection, workspace, **override)


def _raw_system(connection, workspace, **overrides):
    values = {"id": "s", "workspace_id": workspace, "decision_type": "LOT_RELEASE", "actor_type": "SYSTEM", "actor_name": "DRIDH-AUTO",
              "provenance_marker": "DRIDH-AUTO/SYSTEM/LOT_RELEASE", "source_module": "dridh.automation.system_approval",
              "feature_id": "f", "subject_kind": "LOT", "subject_id": "l", "policy_version": "1", "contract_digest": "a" * 64,
              "evidence_digest": "b" * 64, "evidence_json": "{}", "idempotency_key": "k", "outcome": "RELEASED", "created_at": "now"}
    values.update(overrides)
    connection.execute(f"INSERT INTO system_decision({','.join(values)}) VALUES({','.join('?' * len(values))})", tuple(values.values()))


@pytest.mark.parametrize("override", [
    {"actor_name": "Rohit"}, {"actor_name": "dridh-auto"}, {"actor_type": "HUMAN"}, {"decision_type": "HUMAN_APPROVAL"},
    {"decision_type": "EXECUTION_STARTED", "provenance_marker": "DRIDH-AUTO/SYSTEM/EXECUTION_STARTED"},
    {"provenance_marker": "DRIDH-AUTO/SYSTEM/PLAN_EXECUTION_READY"}, {"provenance_marker": "signature"},
    {"source_module": "dridh.cli"}, {"evidence_digest": "short"}, {"policy_version": ""},
])
def test_the_database_refuses_a_bad_system_row(store, override):
    opened, workspace = store
    with pytest.raises(sqlite3.IntegrityError):
        _raw_system(opened.connection, workspace, **override)


def test_a_well_formed_system_row_is_accepted_and_decisions_are_immutable(store):
    opened, workspace = store
    _raw_system(opened.connection, workspace)
    _raw_human(opened.connection, workspace)
    for table in ("system_decision", "human_decision"):
        with pytest.raises(sqlite3.IntegrityError):
            opened.connection.execute(f"UPDATE {table} SET subject_id='changed'")
        with pytest.raises(sqlite3.IntegrityError):
            opened.connection.execute(f"DELETE FROM {table}")


def test_agent_sessions_are_refused_and_the_source_is_descriptive_only():
    with pytest.raises(DridhError):
        refuse_agent_session({"DRIDH_AGENT_SESSION": "1"})
    refuse_agent_session({"DRIDH_AGENT_SESSION": "0"})
    refuse_agent_session({})
    assert decision_source({"DRIDH_DECISION_SOURCE": "desktop"}) == "DESKTOP"
    assert decision_source({"DRIDH_DECISION_SOURCE": "TEST"}) == "CLI"  # the test source is only ever set by fixtures directly
    assert decision_source({"DRIDH_DECISION_SOURCE": "anything"}) == "CLI"
    assert check_reviewer("  Rohit Roy ") == "Rohit Roy"
