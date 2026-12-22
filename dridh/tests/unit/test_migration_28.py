"""27 → 28: actions chosen in a chat form are queued in approval_action_job and run once."""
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


def test_a_schema_27_database_gets_the_action_jobs_table_and_matches_a_new_one(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id):
        pass
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("DROP TABLE approval_action_job")
        connection.execute("UPDATE meta SET value='27' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 27

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:  # opening it upgrades it
        connection.execute("INSERT INTO approval_action_job (id, workspace_id, form_id, kind, subject, answer, argv_json, reviewer, title, status, "
                           "created_at) VALUES ('j1', ?, 'frm_1', 'feature.complete', 'orders', 'complete', '[]', 'Rohit Roy', 'Complete', 'QUEUED', 'now')",
                           (info.workspace_id,))
        with pytest.raises(sqlite3.IntegrityError):  # one job per answered form
            connection.execute("INSERT INTO approval_action_job (id, workspace_id, form_id, kind, subject, answer, argv_json, reviewer, title, status, "
                               "created_at) VALUES ('j2', ?, 'frm_1', 'feature.complete', 'orders', 'complete', '[]', 'Rohit Roy', 'Complete', 'QUEUED', 'now')",
                               (info.workspace_id,))
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION == 28

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)
