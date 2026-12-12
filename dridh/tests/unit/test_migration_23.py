"""22 → 23: a research turn records when its first research operation came (research time starts there, not at the
turn's start). A schema-22 database is made from a new one by rebuilding research_execution without the column."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dridh.research import sessions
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


def test_a_schema_22_database_gains_first_operation_and_its_turns_keep_counting_from_their_start(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Why do refunds post twice?", mode="problem", actor="human:test")
        connection.execute("INSERT INTO research_execution (session_id, opencode_session_id, created_at, settled_at) "
                           "VALUES ('RS-001', 'oc-1', '2026-12-01T10:00:00+00:00', '2026-12-01T10:15:00+00:00')")
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("ALTER TABLE research_execution DROP COLUMN first_operation_at")
        connection.execute("UPDATE meta SET value='22' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 22

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        row = store.read().execute("SELECT created_at, first_operation_at FROM research_execution").fetchone()
        assert row[1] == row[0] == "2026-12-01T10:00:00+00:00"  # as before: from the turn's start
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION == 23

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)  # exactly a new workspace's schema
