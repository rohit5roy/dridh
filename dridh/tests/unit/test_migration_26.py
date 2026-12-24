"""25 → 26: approval_form_use records each answered decision form, so a replayed form is refused."""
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


def test_a_schema_25_database_gains_the_form_use_table(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id):  # the database is created when it is first opened
        pass
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("DROP TABLE approval_form_use")
        connection.execute("UPDATE meta SET value='25' WHERE key='schema_version'")
    assert schema_version(info.state_db) == 25

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        with store.transaction() as connection:
            connection.execute("INSERT INTO approval_form_use (form_id, workspace_id, kind, subject, answer, reviewer, recorded_at) "
                               "VALUES ('frm_1', ?, 'research.budget', 'RS-001', 'raise', 'Rohit Roy', '2026-12-22T10:00:00+00:00')",
                               (info.workspace_id,))
            with pytest.raises(sqlite3.IntegrityError):
                connection.execute("INSERT INTO approval_form_use (form_id, workspace_id, kind, subject, answer, reviewer, recorded_at) "
                                   "VALUES ('frm_1', ?, 'research.budget', 'RS-001', 'continue', 'Rohit Roy', '2026-12-22T10:01:00+00:00')",
                                   (info.workspace_id,))  # its primary key is the form's id
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)
