"""Dridh refuses a state database it cannot upgrade, before anything writes to it: one older than the oldest version it
migrates (with a recovery that re-creates the workspace) or one written by a newer Dridh. Upgrades themselves are
tested in test_migrations.py."""

from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import STATE_SCHEMA_VERSION, StateStore, schema_version
from dridh.workspace.layout import init_workspace


def _workspace(tmp_path: Path):
    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    with StateStore(info.state_db, info.workspace_id):
        pass
    return info


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_a_fresh_workspace_is_created_at_the_current_version(tmp_path):
    info = _workspace(tmp_path)
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION
    with StateStore(info.state_db, info.workspace_id) as store:
        tables = {row[0] for row in store.read().execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"ledger", "sessions", "feature", "human_decision", "system_decision"} <= tables
    assert not tables & {"workflows", "tasks", "worker_runs", "acceptance_results", "qa_results"}  # the generic engine is gone


@pytest.mark.parametrize("version", ["1", "11", "19"])
def test_any_other_version_is_refused_and_left_byte_for_byte_unchanged(tmp_path, version):
    info = _workspace(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")  # settle WAL into the main file before taking the digest
        connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (version,))
    before = _digest(info.state_db)
    siblings = sorted(p.name for p in info.state_db.parent.iterdir())
    with pytest.raises(DridhError) as refused:
        StateStore(info.state_db, info.workspace_id).open()
    assert refused.value.code is ErrorCode.SCHEMA_UNSUPPORTED
    assert "dridh workspace diagnose" in refused.value.recovery and "dridh workspace recreate" in refused.value.recovery
    assert f"found schema {version}" in refused.value.details[0]
    assert _digest(info.state_db) == before  # not even the journal mode was switched
    assert sorted(p.name for p in info.state_db.parent.iterdir()) == siblings  # no -wal / -shm files appeared


def test_a_database_from_a_newer_dridh_is_refused_unchanged(tmp_path):
    info = _workspace(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(STATE_SCHEMA_VERSION + 1),))
    before = _digest(info.state_db)
    with pytest.raises(DridhError) as refused:
        StateStore(info.state_db, info.workspace_id).open()
    assert refused.value.code is ErrorCode.SCHEMA_UNSUPPORTED and "newer Dridh" in refused.value.message
    assert "/dridh-actions" in refused.value.recovery
    assert _digest(info.state_db) == before


def test_a_database_without_a_version_is_refused(tmp_path):
    info = _workspace(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("DELETE FROM meta WHERE key='schema_version'")
    with pytest.raises(DridhError) as refused:
        StateStore(info.state_db, info.workspace_id).open()
    assert refused.value.code is ErrorCode.SCHEMA_UNSUPPORTED


def test_the_cli_reports_an_old_workspace_as_a_blocked_prerequisite(tmp_path):
    import json
    import subprocess
    import sys

    info = _workspace(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("UPDATE meta SET value='19' WHERE key='schema_version'")
    result = subprocess.run([str(Path(sys.executable).with_name("dridh")), "feature", "list", "--json", "--project", str(info.project_root)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode != 0
    error = json.loads(result.stdout or result.stderr)["error"]
    assert error["code"] == "SCHEMA_UNSUPPORTED" and "unsupported Dridh version" in error["message"]
    assert "migrate" not in json.dumps(error).lower().replace("not migrated", "")
