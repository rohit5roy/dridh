"""23 → 24: story_gate may record the feature-wide engineering scan (FEATURE_ENGINEERING). A schema-23 database is
made from a new one by rebuilding story_gate with the older CHECK."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dridh.state.store import STATE_SCHEMA_VERSION, StateStore, schema_version
from dridh.workspace.layout import init_workspace


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))


def schema(db: Path) -> dict[str, str]:
    with sqlite3.connect(db) as connection:
        return {name: sql for name, sql in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name <> 'schema_migration'")}


def test_a_schema_23_database_keeps_its_gates_and_gains_the_feature_engineering_one(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("INSERT INTO story_gate (id, workspace_id, story_id, gate, status, evidence_json, recorded_at) "
                           "VALUES ('g1', ?, 'ST-1.1', 'TESTS_PASSED', 'PASS', '{}', '2026-12-01T10:00:00+00:00')", (info.workspace_id,))
    with sqlite3.connect(info.state_db) as connection:
        statement = connection.execute("SELECT sql FROM sqlite_master WHERE name='story_gate'").fetchone()[0]
        connection.execute("ALTER TABLE story_gate RENAME TO story_gate_old")
        connection.execute(statement.replace(",'FEATURE_ENGINEERING'", ""))
        connection.execute("INSERT INTO story_gate SELECT * FROM story_gate_old")
        connection.execute("DROP TABLE story_gate_old")
        connection.execute("UPDATE meta SET value='23' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 23

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        rows = store.read().execute("SELECT gate, status FROM story_gate").fetchall()
        assert [tuple(row) for row in rows] == [("TESTS_PASSED", "PASS")]
        with store.transaction() as connection:
            connection.execute("INSERT INTO story_gate (id, workspace_id, story_id, gate, status, evidence_json, recorded_at) "
                               "VALUES ('g2', ?, 'ST-1.1', 'FEATURE_ENGINEERING', 'FAIL', '{}', '2026-12-02T10:00:00+00:00')", (info.workspace_id,))
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION == 24

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)  # exactly a new workspace's schema


def test_the_execution_repository_records_the_feature_engineering_gate(tmp_path: Path) -> None:
    from dridh.state.execution import ExecutionRepository

    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        repo = ExecutionRepository(connection, info.workspace_id)
        repo.record_gate(gate_id="g1", story_id="ST-1.1", gate="FEATURE_ENGINEERING", status="FAIL",
                         evidence={"findings": [{"id": "ENG-0123456789"}], "blocking": 1})
        repo.record_gate(gate_id="g2", story_id="ST-1.1", gate="FEATURE_ENGINEERING", status="PASS", evidence={"blocking": 0})
        row = connection.execute("SELECT status, evidence_json FROM story_gate WHERE story_id='ST-1.1' AND gate='FEATURE_ENGINEERING'").fetchone()
    import json
    assert row["status"] == "PASS" and json.loads(row["evidence_json"]) == {"blocking": 0}  # one row per story and gate
