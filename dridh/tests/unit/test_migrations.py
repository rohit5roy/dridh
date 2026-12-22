"""Forward-only migrations, crash recovery and the stable fingerprint (RESEARCH.md §2.1, §2.4; acceptance tests in §14).

The fixture ``workspace-v20.zip`` is a real Dridh backup of a schema-20 workspace with a feature, approved Use Cases and
Technical Design, a plan, an execution run, human and system decisions and a ledger: built by the supervisor E2E
fixture with the Dridh that wrote schema 20. Each test restores it into a fresh project.

Upgrades are tested to a synthetic **next** version (this Dridh's version + 1, one extra step), so the framework is
exercised the same way however many real steps exist: the fixture first runs every real step, then the synthetic one.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.state import migrations
from dridh.state import store as store_module
from dridh.state.backup import EXCLUDED_NAMES, restore_workspace, verify_backup
from dridh.state.fingerprint import compute, fingerprint
from dridh.state.store import StateStore, schema_version
from dridh.workspace.layout import open_workspace
from dridh.workspace.lock import WorkspaceLock, lock_path

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "state" / "workspace-v20.zip"
CURRENT = store_module.STATE_SCHEMA_VERSION
NEXT = CURRENT + 1
PRESERVED = ("feature", "human_decision", "human_approval", "system_decision", "execution_run", "ledger", "document",
             "document_revision", "use_case", "story")


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Backups, the updater's record and the fingerprint's scratch space go to this test's own folders."""
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))


def probe_step(connection: sqlite3.Connection) -> None:
    connection.execute("CREATE TABLE migration_probe (id INTEGER PRIMARY KEY, note TEXT NOT NULL)")
    connection.execute("INSERT INTO migration_probe (note) VALUES ('added by the synthetic step')")


@pytest.fixture
def next_version(monkeypatch: pytest.MonkeyPatch):
    """This Dridh pretends to be one schema version newer, with one synthetic step."""
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)
    monkeypatch.setitem(migrations.STEPS, CURRENT, probe_step)
    return NEXT


def restore_fixture(tmp_path: Path, name: str = "project"):
    restore_workspace(backup_path=FIXTURE, destination=tmp_path / name)
    return open_workspace(tmp_path / name)


def counts(db: Path) -> dict[str, int]:
    with sqlite3.connect(db) as connection:
        return {table: connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] for table in PRESERVED}


def ledger_head(db: Path) -> str:
    with sqlite3.connect(db) as connection:
        return connection.execute("SELECT hash FROM ledger ORDER BY seq DESC LIMIT 1").fetchone()[0]


def open_store(info) -> None:
    with StateStore(info.state_db, info.workspace_id):
        pass


def migration_rows(db: Path) -> list[tuple]:
    with sqlite3.connect(db) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE name='schema_migration'").fetchone():
            return []
        return connection.execute("SELECT from_version, to_version, backup_path FROM schema_migration").fetchall()


# ------------------------------------------------------------------------------------------------- upgrades


def test_the_fixture_is_a_real_schema_20_workspace_with_history() -> None:
    verified = verify_backup(FIXTURE, expected_schema=20)
    assert verified["ledger"]["ok"] and verified["ledger"]["events"] > 0


def test_every_supported_version_upgrades_to_this_dridh_preserving_everything(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    before, head = counts(info.state_db), ledger_head(info.state_db)
    open_store(info)
    assert schema_version(info.state_db) == CURRENT
    assert counts(info.state_db) == before and ledger_head(info.state_db) == head


def test_an_upgrade_backs_up_checks_logs_and_preserves_every_record(tmp_path: Path, next_version: int) -> None:
    info = restore_fixture(tmp_path)
    before, head = counts(info.state_db), ledger_head(info.state_db)
    with sqlite3.connect(info.state_db) as connection:
        workspace = connection.execute("SELECT value FROM meta WHERE key='workspace_id'").fetchone()[0]
    open_store(info)
    assert schema_version(info.state_db) == next_version
    assert counts(info.state_db) == before and ledger_head(info.state_db) == head
    with sqlite3.connect(info.state_db) as connection:
        assert connection.execute("SELECT value FROM meta WHERE key='workspace_id'").fetchone()[0] == workspace
        assert connection.execute("SELECT note FROM migration_probe").fetchone()[0] == "added by the synthetic step"
    rows = migration_rows(info.state_db)
    assert [(f, t) for f, t, _ in rows][-1] == (20, next_version)  # every step in one transaction, one log row
    backup = Path(rows[-1][2])
    assert backup.is_file() and (tmp_path / "data" / "dridh" / "backups") in backup.parents
    assert verify_backup(backup)["schema_version"] in (20, CURRENT)
    assert not migrations.intent_path(info.state_db).exists()
    from dridh import updates

    recorded = updates.load_state(tmp_path / "opencode")["migrated"]
    assert any(entry["workspace_dir"] == str(info.root) for entries in recorded.values() for entry in entries)


def test_a_new_workspace_and_an_upgraded_one_have_the_same_schema(tmp_path: Path) -> None:
    from dridh.workspace.layout import init_workspace

    upgraded = restore_fixture(tmp_path)
    open_store(upgraded)
    (tmp_path / "fresh").mkdir()
    fresh, _ = init_workspace(tmp_path / "fresh", mode="new")
    open_store(fresh)

    def schema(db: Path) -> set[tuple]:
        with sqlite3.connect(db) as connection:
            return {(t, n, " ".join((s or "").split())) for t, n, s in
                    connection.execute("SELECT type, name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}

    assert schema(upgraded.state_db) == schema(fresh.state_db)


def test_a_database_older_than_the_oldest_migratable_version_is_refused_untouched(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("UPDATE meta SET value='19' WHERE key='schema_version'")
    digest = hashlib.sha256(info.state_db.read_bytes()).hexdigest()
    with pytest.raises(DridhError) as refused:
        open_store(info)
    assert refused.value.code is ErrorCode.SCHEMA_UNSUPPORTED
    assert hashlib.sha256(info.state_db.read_bytes()).hexdigest() == digest


def test_a_database_newer_than_this_dridh_is_refused_untouched(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    open_store(info)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(CURRENT + 5),))
    digest = hashlib.sha256(info.state_db.read_bytes()).hexdigest()
    with pytest.raises(DridhError) as refused:
        open_store(info)
    assert "newer Dridh" in refused.value.message
    assert hashlib.sha256(info.state_db.read_bytes()).hexdigest() == digest


# --------------------------------------------------------------------------------------------- failures


def _fails(*_args, **_kwargs):
    raise DridhError(ErrorCode.INTERNAL_ERROR, "injected failure")


@pytest.mark.parametrize("where", ["backup", "verify", "intent", "step", "schema_log"])
def test_a_failure_at_each_step_leaves_the_database_usable_and_unchanged(tmp_path: Path, next_version: int,
                                                                          monkeypatch: pytest.MonkeyPatch, where: str) -> None:
    info = restore_fixture(tmp_path)
    _at_current(info, monkeypatch)  # the fixture first reaches this Dridh's real version
    before = fingerprint(info.state_db)
    from dridh.state import backup as backup_module

    if where == "backup":
        monkeypatch.setattr(backup_module, "backup_workspace", _fails)
    elif where == "verify":
        monkeypatch.setattr(backup_module, "verify_backup", _fails)
    elif where == "intent":
        monkeypatch.setattr(migrations, "_atomic_write_json", _fails)
    elif where == "step":
        def half_then_fail(connection: sqlite3.Connection) -> None:
            probe_step(connection)
            raise sqlite3.OperationalError("injected failure inside the step")

        monkeypatch.setitem(migrations.STEPS, CURRENT, half_then_fail)
    elif where == "schema_log":
        monkeypatch.setattr(migrations, "SCHEMA_MIGRATION_DDL", "CREATE TABLE schema_migration (")
    with pytest.raises((DridhError, sqlite3.Error)):
        open_store(info)
    assert schema_version(info.state_db) == CURRENT
    assert fingerprint(info.state_db) == before
    if where in ("backup", "verify"):
        assert not migrations.intent_path(info.state_db).exists()
    monkeypatch.undo()
    with monkeypatch.context() as again:  # still usable: the next open of the same Dridh upgrades it
        again.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
        again.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
        again.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
        again.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)
        again.setitem(migrations.STEPS, CURRENT, probe_step)
        open_store(info)
        assert schema_version(info.state_db) == NEXT


@pytest.mark.parametrize("failing", ["integrity_check: corrupt", "foreign_key_check: violations found",
                                     "ledger: the hash chain does not verify"])
def test_a_failing_check_inside_the_transaction_rolls_back(tmp_path: Path, next_version: int,
                                                           monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    info = restore_fixture(tmp_path)
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", CURRENT)
    open_store(info)
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)
    before, rows = fingerprint(info.state_db), migration_rows(info.state_db)
    monkeypatch.setattr(migrations, "check_database", lambda _connection: [failing])
    with pytest.raises(DridhError) as refused:
        open_store(info)
    assert failing in refused.value.details
    assert schema_version(info.state_db) == CURRENT and migration_rows(info.state_db) == rows
    assert fingerprint(info.state_db) == before


def test_the_real_checks_catch_a_broken_ledger_and_a_foreign_key_violation(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        connection.execute("UPDATE ledger SET hash = 'tampered' WHERE seq = (SELECT min(seq) FROM ledger)")
        connection.execute("INSERT INTO document_revision (id, document_id, revision_number, content_sha256, content, "
                           "byte_size, line_count, standards_version, source_path, created_at) VALUES "
                           "('orphan', 'no-such-document', 1, ?, '', 0, 0, 'x', 'x', 'x')", ("0" * 64,))
        connection.isolation_level = None
        failed = migrations.check_database(connection)
    assert any(f.startswith("ledger") for f in failed) and any(f.startswith("foreign_key_check") for f in failed)


def test_a_backup_that_fails_verification_stops_the_migration_and_is_removed(tmp_path: Path, next_version: int,
                                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", CURRENT)
    open_store(info)
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)
    from dridh.state import backup as backup_module

    real_backup = backup_module.backup_workspace

    def corrupt_backup(**kwargs):
        result = real_backup(**kwargs)
        with open(kwargs["destination"], "r+b") as archive:  # damage the archive after it was written
            archive.seek(40)
            archive.write(b"\xff" * 64)
        return result

    monkeypatch.setattr(backup_module, "backup_workspace", corrupt_backup)
    with pytest.raises(DridhError):
        open_store(info)
    assert schema_version(info.state_db) == CURRENT
    assert not migrations.intent_path(info.state_db).exists()
    assert not list((tmp_path / "data" / "dridh" / "backups").rglob(f"*-to-{NEXT}-*.zip"))


# ------------------------------------------------------------------------------------------ crash recovery


class Crash(BaseException):
    """A process dying: not an Exception, so nothing on the way up handles it."""


def _at_current(info, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", CURRENT)
    open_store(info)
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)


def test_crash_after_the_backup_leaves_the_original_and_the_next_open_migrates(tmp_path: Path, next_version: int,
                                                                              monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    _at_current(info, monkeypatch)
    from dridh.state import backup as backup_module

    with monkeypatch.context() as crash:
        crash.setattr(backup_module, "verify_backup", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            open_store(info)
    assert schema_version(info.state_db) == CURRENT and not migrations.intent_path(info.state_db).exists()
    open_store(info)
    assert schema_version(info.state_db) == NEXT


def test_crash_after_the_intent_record_restarts_from_a_fresh_backup(tmp_path: Path, next_version: int,
                                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    _at_current(info, monkeypatch)
    with monkeypatch.context() as crash:
        crash.setattr(migrations, "_migrate_in_one_transaction", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            open_store(info)
    first = migrations.read_intent(info.state_db)
    assert first is not None and schema_version(info.state_db) == CURRENT
    open_store(info)
    assert schema_version(info.state_db) == NEXT and not migrations.intent_path(info.state_db).exists()
    assert migration_rows(info.state_db)[-1][2] != first["backup_path"]  # a new backup was taken


def test_crash_after_commit_before_step_6_is_finished_on_the_next_open(tmp_path: Path, next_version: int,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    _at_current(info, monkeypatch)
    from dridh import updates

    with monkeypatch.context() as crash:
        crash.setattr(updates, "record_migration", lambda *a, **k: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            open_store(info)
    assert schema_version(info.state_db) == NEXT and migrations.intent_path(info.state_db).exists()
    rows = migration_rows(info.state_db)
    open_store(info)
    assert not migrations.intent_path(info.state_db).exists() and migration_rows(info.state_db) == rows
    assert updates.load_state(tmp_path / "opencode")["migrated"]


def _changed_after_intent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    info = restore_fixture(tmp_path)
    _at_current(info, monkeypatch)
    with monkeypatch.context() as crash:
        crash.setattr(migrations, "_migrate_in_one_transaction", lambda *a: (_ for _ in ()).throw(Crash()))
        with pytest.raises(Crash):
            open_store(info)
    with sqlite3.connect(info.state_db) as connection:  # something wrote to it after the intent was recorded
        connection.execute("UPDATE feature SET name = name || ' (edited)'")
    return info


def test_recovery_refuses_a_database_that_changed_after_the_intent(tmp_path: Path, next_version: int,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    info = _changed_after_intent(tmp_path, monkeypatch)
    intent = migrations.read_intent(info.state_db)
    with pytest.raises(DridhError) as refused:
        open_store(info)
    assert "changed after an interrupted upgrade" in refused.value.message
    assert "dridh restore" in refused.value.recovery and "finish the upgrade" in refused.value.recovery
    assert migrations.read_intent(info.state_db) == intent and schema_version(info.state_db) == CURRENT


def test_continue_needs_the_typed_confirmation_then_keeps_both_backups(tmp_path: Path, next_version: int,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    info = _changed_after_intent(tmp_path, monkeypatch)
    original = migrations.read_intent(info.state_db)
    asked: list[str] = []

    def wrong(expected: str, _summary: str) -> None:
        asked.append(expected)
        raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The confirmation did not match. Nothing was changed.")

    with WorkspaceLock(info.root, "exclusive"), pytest.raises(DridhError):
        migrations.continue_after_changed_hash(info.state_db, info.workspace_id, info.workspace_id, wrong, "cli:test")
    assert migrations.read_intent(info.state_db) == original and schema_version(info.state_db) == CURRENT
    with WorkspaceLock(info.root, "exclusive"):
        result = migrations.continue_after_changed_hash(info.state_db, info.workspace_id, info.workspace_id,
                                                        lambda _e, _s: None, "cli:test")
    assert result["migrated"] and result["original_backup"] == original["backup_path"]
    assert Path(original["backup_path"]).is_file()  # kept, never replaced
    assert schema_version(info.state_db) == NEXT
    with sqlite3.connect(info.state_db) as connection:
        row = connection.execute("SELECT backup_path, original_backup_path, reason FROM schema_migration "
                                 "ORDER BY id DESC LIMIT 1").fetchone()
    assert row[1] == original["backup_path"] and row[0] != original["backup_path"]
    assert row[2] == "continue_after_changed_hash"


@pytest.mark.parametrize("broken", ["integrity", "foreign_keys", "ledger", "schema_version", "workspace", "backup"])
def test_continue_refuses_on_each_failed_check_and_changes_nothing(tmp_path: Path, next_version: int,
                                                                  monkeypatch: pytest.MonkeyPatch, broken: str) -> None:
    info = _changed_after_intent(tmp_path, monkeypatch)
    intent = migrations.read_intent(info.state_db)
    workspace = info.workspace_id
    if broken == "integrity":
        monkeypatch.setattr(migrations, "check_database", lambda _c: ["integrity_check: injected"])
    elif broken == "foreign_keys":
        monkeypatch.setattr(migrations, "check_database", lambda _c: ["foreign_key_check: violations found"])
    elif broken == "ledger":
        with sqlite3.connect(info.state_db) as connection:
            connection.execute("UPDATE ledger SET hash='tampered' WHERE seq=(SELECT max(seq) FROM ledger)")
    elif broken == "schema_version":
        with sqlite3.connect(info.state_db) as connection:
            connection.execute("UPDATE meta SET value='999' WHERE key='schema_version'")
    elif broken == "workspace":
        workspace = "another-workspace"
    elif broken == "backup":
        Path(intent["backup_path"]).write_bytes(b"not a zip")
    before = fingerprint(info.state_db)
    with WorkspaceLock(info.root, "exclusive"), pytest.raises(DridhError):
        migrations.continue_after_changed_hash(info.state_db, info.workspace_id, workspace, lambda _e, _s: None, "cli:test")
    assert migrations.read_intent(info.state_db) == intent and fingerprint(info.state_db) == before


def test_recovery_refuses_a_state_no_migration_can_produce(tmp_path: Path, next_version: int,
                                                          monkeypatch: pytest.MonkeyPatch) -> None:
    info = _changed_after_intent(tmp_path, monkeypatch)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
    with pytest.raises(DridhError) as refused:
        open_store(info)
    assert "not in a state an upgrade can produce" in refused.value.message


# ------------------------------------------------------------------------------------------ concurrency


def test_two_processes_upgrading_one_workspace_one_migrates_the_other_waits(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    script = textwrap.dedent(f"""
        import sqlite3, time, json, sys
        from dridh.state import migrations, store
        def slow(connection):
            time.sleep(1.5)
            connection.execute("CREATE TABLE migration_probe (id INTEGER PRIMARY KEY, note TEXT NOT NULL)")
        store.STATE_SCHEMA_VERSION = {NEXT}
        migrations.STEPS[{CURRENT}] = slow
        from dridh.state.store import StateStore
        with StateStore(__import__('pathlib').Path({str(info.state_db)!r}), {info.workspace_id!r}):
            pass
        print("opened")
    """)
    with StateStore(info.state_db, info.workspace_id):  # the fixture first reaches this Dridh's real version
        pass
    env = {**os.environ, "DRIDH_SQLITE_BUSY_TIMEOUT_MS": "60000"}
    procs = [subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              env=env) for _ in range(2)]
    outputs = [p.communicate(timeout=120) for p in procs]
    assert [p.returncode for p in procs] == [0, 0], outputs
    assert schema_version(info.state_db) == NEXT
    assert [(f, t) for f, t, _ in migration_rows(info.state_db)].count((CURRENT, NEXT)) == 1  # migrated exactly once


def test_a_shared_holder_keeps_an_upgrade_waiting_and_then_it_reports_the_project_in_use(tmp_path: Path, next_version: int,
                                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    from dridh.workspace import lock as lock_module

    monkeypatch.setattr(lock_module, "DEFAULT_EXCLUSIVE_TIMEOUT_SECONDS", 0.3)
    holder = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import time
        from pathlib import Path
        from dridh.workspace.lock import WorkspaceLock
        lock = WorkspaceLock(Path({str(info.root)!r}), "shared")
        print("held", flush=True)
        time.sleep(30)
    """)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(DridhError) as busy:
            open_store(info)
        assert "Another Dridh process is using this project" in busy.value.message
        assert schema_version(info.state_db) == 20  # the fixture's version: untouched
    finally:
        holder.kill()
        holder.wait()


def test_the_lock_file_is_created_once_and_never_replaced(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    open_store(info)
    inode = lock_path(info.root).stat().st_ino
    open_store(info)
    with WorkspaceLock(info.root, "exclusive"):
        pass
    assert lock_path(info.root).stat().st_ino == inode


def test_backups_never_contain_the_lock_the_marker_or_an_intent(tmp_path: Path, next_version: int) -> None:
    import zipfile

    info = restore_fixture(tmp_path)
    (info.root / "ROLLBACK-IN-PROGRESS").write_text("x")
    (info.root / "state" / "migration-intent.json").write_text("{}")
    from dridh.state.backup import backup_workspace

    archive = backup_workspace(workspace_root=info.project_root, db_path=info.state_db,
                               destination=tmp_path / "out.zip", dridh_version="test")
    names = {Path(n).name for n in zipfile.ZipFile(archive["path"]).namelist()}
    assert not names & {"workspace.lock", "ROLLBACK-IN-PROGRESS", "migration-intent.json"}
    assert {"workspace.lock", "ROLLBACK-IN-PROGRESS", "migration-intent.json"} <= EXCLUDED_NAMES


# ------------------------------------------------------------------------------------------- fingerprint


def _db(path: Path, statements: list[str], *, wal: bool = False) -> Path:
    connection = sqlite3.connect(path, isolation_level=None)
    if wal:
        connection.execute("PRAGMA journal_mode = WAL")
    for statement in statements:
        connection.execute(statement)
    connection.close()
    return path


BASE = ["CREATE TABLE t (a INTEGER, b TEXT, c REAL, d BLOB)",
        "INSERT INTO t VALUES (1, 'x', 1.5, x'00ff'), (2, NULL, -0.0, NULL), (1, 'x', 1.5, x'00ff')",
        "CREATE TABLE s (id INTEGER PRIMARY KEY AUTOINCREMENT, v TEXT)", "INSERT INTO s (v) VALUES ('one')",
        "CREATE INDEX t_a ON t(a)", "CREATE VIEW tv AS SELECT a FROM t",
        "CREATE TRIGGER tt AFTER INSERT ON t BEGIN SELECT 1; END"]


def test_same_content_gives_the_same_fingerprint_whatever_the_layout_or_wal_state(tmp_path: Path) -> None:
    a = _db(tmp_path / "a.sqlite", BASE)
    shuffled = [BASE[0], "INSERT INTO t VALUES (1, 'x', 1.5, x'00ff')", "INSERT INTO t VALUES (2, NULL, -0.0, NULL)",
                "INSERT INTO t VALUES (1, 'x', 1.5, x'00ff')", *BASE[2:]]
    b = _db(tmp_path / "b.sqlite", shuffled, wal=True)
    held = sqlite3.connect(b)  # keep the WAL un-checkpointed while fingerprinting
    held.execute("SELECT 1")
    try:
        assert fingerprint(a) == fingerprint(b)
    finally:
        held.close()
    with sqlite3.connect(a) as connection:
        connection.execute("VACUUM")
        connection.execute("ANALYZE")  # sqlite_stat1 appears: optimiser statistics, not content
    assert fingerprint(a) == fingerprint(b)


@pytest.mark.parametrize("change", [
    "DROP TRIGGER tt", "CREATE TRIGGER tt2 AFTER DELETE ON t BEGIN SELECT 2; END", "DROP INDEX t_a",
    "CREATE INDEX t_b ON t(b)", "DROP VIEW tv", "INSERT INTO t VALUES (1, 'x', 1.5, x'00ff')",
    "DELETE FROM t WHERE rowid = 3", "UPDATE sqlite_sequence SET seq = 10", "PRAGMA user_version = 3",
    "PRAGMA application_id = 7", "UPDATE t SET c = 2.5 WHERE a = 2", "UPDATE t SET b = 'X' WHERE a = 1",
])
def test_any_change_changes_the_fingerprint(tmp_path: Path, change: str) -> None:
    db = _db(tmp_path / "a.sqlite", BASE)
    before = fingerprint(db)
    _db(db, [change])
    assert fingerprint(db) != before


def test_the_connection_foreign_keys_setting_is_not_part_of_the_fingerprint(tmp_path: Path) -> None:
    db = _db(tmp_path / "a.sqlite", BASE)
    work = tmp_path / "work"
    work.mkdir()
    first = compute(db, work)
    with sqlite3.connect(db) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        assert compute(db, work) == first


def test_virtual_tables_are_fingerprinted_through_their_shadow_tables(tmp_path: Path) -> None:
    db = _db(tmp_path / "a.sqlite", ["CREATE VIRTUAL TABLE f USING fts5(x)", "INSERT INTO f VALUES ('hello')"])
    before = fingerprint(db)
    _db(db, ["INSERT INTO f VALUES ('world')"])
    assert fingerprint(db) != before


def test_the_fingerprint_matches_an_in_memory_reference(tmp_path: Path) -> None:
    from dridh.state.fingerprint import VERSION_TAG, _frame, _normalise_sql, encode_value

    db = _db(tmp_path / "a.sqlite", BASE)
    connection = sqlite3.connect(db)
    objects = connection.execute("SELECT type, name, tbl_name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_stat%' "
                                 "AND name NOT LIKE 'sqlite_autoindex_%' ORDER BY type, name").fetchall()
    digest = hashlib.sha256(_frame(VERSION_TAG))
    schema = hashlib.sha256()
    for row in objects:
        for part in (row[0], row[1], row[2], _normalise_sql(row[3])):
            schema.update(_frame(part.encode()))
    digest.update(_frame(schema.digest()))
    for setting in ("user_version", "application_id", "encoding"):
        digest.update(_frame(setting.encode()) + encode_value(connection.execute(f"PRAGMA {setting}").fetchone()[0]))
    for name in sorted(n for t, n, _, s in objects if t == "table"):
        columns = [c[1] for c in connection.execute(f'PRAGMA table_info("{name}")')]
        rows = sorted(hashlib.sha256(b"".join(encode_value(v) for v in r)).digest()
                      for r in connection.execute(f'SELECT {", ".join(columns)} FROM "{name}"'))
        table = hashlib.sha256(_frame(name.encode()) + _frame(json.dumps(columns).encode()))
        for r in rows:
            table.update(r)
        digest.update(_frame(name.encode()) + _frame(table.digest()))
    connection.close()
    assert fingerprint(db) == digest.hexdigest()


def test_a_large_table_fingerprints_with_bounded_memory_and_leaves_nothing_behind(tmp_path: Path) -> None:
    rows = 1_000_000
    db = tmp_path / "big.sqlite"
    with sqlite3.connect(db) as connection:  # no primary key, many duplicates
        connection.execute("CREATE TABLE big (a INTEGER, b TEXT)")
        connection.execute(f"WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < {rows - 1}) "
                           "INSERT INTO big SELECT i % 1000, 'row ' || (i % 5000) FROM n")
    cache = tmp_path / "cache"
    script = textwrap.dedent(f"""
        import resource, sys, json
        from pathlib import Path
        from dridh.state.fingerprint import fingerprint
        print(json.dumps({{"fingerprint": fingerprint(Path({str(db)!r})),
                           "peak_kib": resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss}}))
    """)
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=600,
                            env={**os.environ, "XDG_CACHE_HOME": str(cache)}, check=True)
    payload = json.loads(result.stdout)
    assert payload["peak_kib"] < 120 * 1024, payload  # a million 32-byte hashes held in Python would exceed this
    assert not any((cache / "dridh" / "tmp").iterdir())


def test_the_fingerprint_refuses_when_temporary_storage_is_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.state import fingerprint as fp

    db = _db(tmp_path / "a.sqlite", BASE)
    work = tmp_path / "w"
    work.mkdir()

    class MemoryBuild:
        def __init__(self, real: sqlite3.Connection, options: list[str], reads_back: int) -> None:
            self.real, self.options, self.reads_back = real, options, reads_back

        def execute(self, sql: str, *args):
            if sql == "PRAGMA compile_options":
                return [(o,) for o in self.options]
            if sql == "PRAGMA temp_store":
                return type("R", (), {"fetchone": lambda _self: (self.reads_back,)})()
            return self.real.execute(sql, *args)

    real = sqlite3.connect(":memory:")
    with pytest.raises(DridhError) as refused:
        fp._check_temp_store(MemoryBuild(real, ["TEMP_STORE=3"], 1))  # type: ignore[arg-type]
    assert "TEMP_STORE=3" in refused.value.message
    with pytest.raises(DridhError):
        fp._check_temp_store(MemoryBuild(real, ["TEMP_STORE=1"], 2))  # type: ignore[arg-type]
    assert compute(db, work)  # the real build here keeps temporary data on disk


def test_the_fingerprint_keeps_temporary_files_out_of_the_workspace(tmp_path: Path) -> None:
    info = restore_fixture(tmp_path)
    inside = info.root / "tmp-inside"
    inside.mkdir()
    def listing() -> list[Path]:  # SQLite's own -wal/-shm beside the database are not temporary files
        return sorted(p.relative_to(info.project_root) for p in info.project_root.rglob("*")
                      if not p.name.endswith(("-wal", "-shm")))

    before = listing()
    script = textwrap.dedent(f"""
        from pathlib import Path
        from dridh.state.fingerprint import fingerprint
        print(fingerprint(Path({str(info.state_db)!r}), workspaces=[Path({str(info.project_root)!r})]))
    """)
    subprocess.run([sys.executable, "-c", script], cwd=info.project_root, check=True, capture_output=True, text=True,
                   env={**os.environ, "TMPDIR": str(inside), "SQLITE_TMPDIR": str(inside),
                        "XDG_CACHE_HOME": str(tmp_path / "cache")})
    assert listing() == before
    assert not any((tmp_path / "cache" / "dridh" / "tmp").iterdir())


def test_the_fingerprint_refuses_a_scratch_directory_inside_the_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = restore_fixture(tmp_path)
    monkeypatch.setenv("XDG_CACHE_HOME", str(info.root / "cache"))
    with pytest.raises(DridhError) as refused:
        fingerprint(info.state_db, workspaces=[info.project_root])
    assert "inside a workspace" in refused.value.message
    assert not any((info.root / "cache" / "dridh" / "tmp").iterdir())


def test_a_failed_fingerprint_removes_its_scratch_directory(tmp_path: Path) -> None:
    with pytest.raises(DridhError):
        fingerprint(tmp_path / "missing.sqlite")
    assert not any((tmp_path / "cache" / "dridh" / "tmp").iterdir())


def test_foreign_keys_must_read_back_on(monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.state.fingerprint import require_foreign_keys

    class NoForeignKeys:
        def execute(self, sql: str):
            return type("R", (), {"fetchone": lambda _self: (0,)})()

    with pytest.raises(DridhError) as refused:
        require_foreign_keys(NoForeignKeys())  # type: ignore[arg-type]
    assert "foreign-key" in refused.value.message
    connection = sqlite3.connect(":memory:")
    require_foreign_keys(connection)
    assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
