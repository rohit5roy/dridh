"""24 → 25: research_usage may record cache reads apart from the counted tokens. A schema-24 database is made from a
new one by rebuilding research_usage with the older CHECK."""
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


def test_a_schema_24_database_keeps_its_usage_and_gains_the_cache_read_kind(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        session = sessions.start(connection, info, question="Why do refunds post twice?", mode="problem", actor="human:test")["session_id"]
        connection.execute("INSERT INTO research_usage (session_id, kind, amount, detail, recorded_at) VALUES (?, 'tokens', 1200, '', '2026-12-01T10:00:00+00:00')",
                           (session,))
    with sqlite3.connect(info.state_db) as connection:
        statement = connection.execute("SELECT sql FROM sqlite_master WHERE name='research_usage'").fetchone()[0]
        connection.execute("ALTER TABLE research_usage RENAME TO research_usage_old")
        connection.execute(statement.replace(",'cache_read_tokens'", ""))
        connection.execute("INSERT INTO research_usage SELECT * FROM research_usage_old")
        connection.execute("DROP TABLE research_usage_old")
        connection.execute("UPDATE meta SET value='24' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 24

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        with store.transaction() as connection:
            connection.execute("INSERT INTO research_usage (session_id, kind, amount, detail, recorded_at) VALUES ('RS-001', 'cache_read_tokens', 50000, '', '2026-12-01T10:01:00+00:00')")
        rows = [tuple(r) for r in store.read().execute("SELECT kind, amount FROM research_usage ORDER BY id")]
    assert rows == [("tokens", 1200.0), ("cache_read_tokens", 50000.0)]
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)  # exactly a new workspace's schema
