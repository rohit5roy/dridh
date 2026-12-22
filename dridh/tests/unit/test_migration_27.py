"""26 → 27: a human decision may come from the chat (source CHAT)."""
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


def insert(connection: sqlite3.Connection, workspace_id: str, source: str, decision_id: str) -> None:
    connection.execute(
        "INSERT INTO human_decision (id, workspace_id, decision_type, decision, actor_type, actor_name, source, subject_kind, subject_id, "
        "revision_id, content_sha256, reason, created_at) VALUES (?, ?, 'RESEARCH_DECISION', 'REJECTED', 'HUMAN', 'Rohit Roy', ?, "
        "'RESEARCH_DOSSIER', 'RS-001', '1', ?, 'too thin', '2026-12-22T10:00:00+00:00')", (decision_id, workspace_id, source, "a" * 64))


def test_a_schema_26_database_accepts_the_chat_as_a_channel_and_keeps_its_decisions(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id):  # the database is created when it is first opened
        pass
    with sqlite3.connect(info.state_db) as connection:
        # the schema-26 table: the same statement without the new source (a rebuilt table loses its triggers and index too)
        now = connection.execute("SELECT sql FROM sqlite_master WHERE name='human_decision'").fetchone()[0]
        before = now.replace(",'CHAT'", "")
        assert before != now
        connection.execute("DROP TABLE human_decision")
        connection.execute(before)
        connection.execute("UPDATE meta SET value='26' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 26

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        with store.transaction() as connection:
            insert(connection, info.workspace_id, "CHAT", "d-chat")
            with pytest.raises(sqlite3.IntegrityError):
                insert(connection, info.workspace_id, "WHATEVER", "d-other")
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION == 27

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)  # the upgraded database is the new database
