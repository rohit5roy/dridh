"""Forward-only migrations of the workspace database (RESEARCH.md §2.1).

A newer Dridh that opens an older workspace database upgrades it the first time, in this order, with a defined
recovery for a crash at every point:

1. take the workspace lock exclusively (§2.4);
2. back up the workspace with the existing backup routine, outside the workspace;
3. verify the backup;
4. write the intent record ``state/migration-intent.json`` with the database's stable fingerprint;
5. in **one** transaction: every step, then ``integrity_check``, ``foreign_key_check`` and the ledger chain, then the
   new ``schema_version`` and the ``schema_migration`` log row, then ``COMMIT``;
6. record the post-migration snapshot (§2.3) and delete the intent record.

A migration changes the database only: never files under ``state/``, never the repository. A database newer than this
Dridh is refused, as is one older than :data:`MIN_MIGRATABLE_SCHEMA`.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dridh
from dridh.common.errors import DridhError, ErrorCode
from dridh.state import store as _store
from dridh.state.fingerprint import fingerprint, require_foreign_keys

# The oldest database version this Dridh can upgrade. Every step from here to the current version is kept.
MIN_MIGRATABLE_SCHEMA = 20
# from-version → statements that upgrade it by one version and that a new workspace also runs after the base schema
# (new tables, indexes, triggers), so a new database and an upgraded one have the same schema. The research tables
# arrive in 20 → 21.
ADDITIVE: dict[int, tuple[str, ...]] = {}
# from-version → work an upgrade needs beyond ADDITIVE (rebuilding a table whose constraint changed, moving data),
# run after that version's additive statements. A new workspace gets the result from its base schema directly. Each
# runs inside the migration transaction and must only change the database.
STEPS: dict[int, Callable[[sqlite3.Connection], None]] = {}


def step_for(version: int) -> Callable[[sqlite3.Connection], None] | None:
    if version not in STEPS and version not in ADDITIVE:
        return None
    statements, extra = ADDITIVE.get(version, ()), STEPS.get(version)

    def run(connection: sqlite3.Connection) -> None:
        for statement in statements:
            connection.execute(statement)
        if extra is not None:
            extra(connection)

    return run


def created_schema_statements() -> list[str]:
    """What a new workspace runs after the base schema: every additive step up to this Dridh's version."""
    return [statement for version in sorted(ADDITIVE) if version < target_version() for statement in ADDITIVE[version]]

INTENT_NAME = "migration-intent.json"
INTENT_FORMAT = "dridh-migration-intent-v1"
SNAPSHOT_EXCLUDED = frozenset({"dridh.sqlite", "dridh.sqlite-wal", "dridh.sqlite-shm", INTENT_NAME})

SCHEMA_MIGRATION_DDL = (
    "CREATE TABLE IF NOT EXISTS schema_migration (id INTEGER PRIMARY KEY AUTOINCREMENT, "
    "from_version INTEGER NOT NULL, to_version INTEGER NOT NULL CHECK (to_version > from_version), "
    "dridh_version TEXT NOT NULL, migrated_at TEXT NOT NULL, backup_path TEXT NOT NULL, backup_sha256 TEXT NOT NULL, "
    "original_backup_path TEXT, reason TEXT)"
)


# ------------------------------------------------------------------------------------------------------ paths


def workspace_dir_of(db_path: Path) -> Path:
    """``<project>/.opencode/dridh`` for ``<project>/.opencode/dridh/state/dridh.sqlite``."""
    return Path(db_path).parent.parent


def project_root_of(db_path: Path) -> Path:
    return workspace_dir_of(db_path).parent.parent


def intent_path(db_path: Path) -> Path:
    return Path(db_path).parent / INTENT_NAME


def data_dir() -> Path:
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "dridh"


def backup_destination(workspace_id: str, source: int, target: int) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    return data_dir() / "backups" / workspace_id / f"pre-migration-{source}-to-{target}-{stamp}.zip"


def target_version() -> int:
    return _store.STATE_SCHEMA_VERSION


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


# ------------------------------------------------------------------------------------------- classification


def classify(version: int | None) -> str:
    """``current``, ``migratable``, ``too_new`` or ``unsupported`` (too old, or no version at all)."""
    target = target_version()
    if version == target:
        return "current"
    if version is None:
        return "unsupported"
    if version > target:
        return "too_new"
    if MIN_MIGRATABLE_SCHEMA <= version < target and all(step_for(v) is not None for v in range(version, target)):
        return "migratable"
    return "unsupported"


def too_new_error(found: int) -> DridhError:
    return DridhError(
        ErrorCode.SCHEMA_UNSUPPORTED,
        "This project was opened by a newer Dridh, so this Dridh cannot open it.",
        details=(f"found schema {found}, this Dridh supports up to {target_version()}",),
        recovery="Nothing was changed. Update Dridh (“Update Dridh now” in /dridh-actions), or roll back from /dridh-actions to "
                 "restore the pre-migration backup the newer Dridh made.",
    )


# --------------------------------------------------------------------------------------------- intent record


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read_intent(db_path: Path) -> dict[str, Any] | None:
    path = intent_path(db_path)
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        payload = None
    if not isinstance(payload, dict) or payload.get("format") != INTENT_FORMAT:
        raise DridhError(ErrorCode.STATE_CORRUPT, "The migration intent record is unreadable.", details=(str(path),),
                         recovery="Keep the file. Restore the project from the pre-migration backup with `dridh restore`.")
    return payload


# ------------------------------------------------------------------------------------------------- checking


def check_database(connection: sqlite3.Connection) -> list[str]:
    """Integrity, foreign keys and the ledger chain. Returns what failed (empty when every check passes)."""
    failed: list[str] = []
    verdict = connection.execute("PRAGMA integrity_check").fetchone()[0]
    if verdict != "ok":
        failed.append(f"integrity_check: {verdict}")
    if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
        failed.append("foreign_key_check: violations found")
    previous_factory = connection.row_factory
    connection.row_factory = sqlite3.Row
    try:
        if not _store.verify_ledger(connection)["ok"]:
            failed.append("ledger: the hash chain does not verify")
    finally:
        connection.row_factory = previous_factory
    return failed


def _connect(db_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(db_path, timeout=_store.busy_timeout_ms() / 1000, isolation_level=None)
    require_foreign_keys(connection)
    connection.execute(f"PRAGMA busy_timeout = {_store.busy_timeout_ms()}")
    return connection


def _meta(connection: sqlite3.Connection, key: str) -> str | None:
    row = connection.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return None if row is None else str(row[0])


# ------------------------------------------------------------------------------------------------- snapshot


def state_manifest(db_path: Path) -> dict[str, Any]:
    """The post-migration snapshot of one project (§2.3): the database's stable fingerprint and the SHA-256 of every
    file under ``state/``, including ``state/research/``, except the database files and the intent record."""
    state_dir = Path(db_path).parent
    files: dict[str, str] = {}
    for candidate in sorted(state_dir.rglob("*")):
        if not candidate.is_file() or candidate.is_symlink() or candidate.name in SNAPSHOT_EXCLUDED:
            continue
        if candidate.name.endswith((".lock", ".log")) or candidate.name.startswith("."):
            continue
        digest = hashlib.sha256()
        with candidate.open("rb") as handle:
            for block in iter(lambda: handle.read(1 << 20), b""):
                digest.update(block)
        files[candidate.relative_to(state_dir).as_posix()] = digest.hexdigest()
    return {"database": fingerprint(db_path, workspaces=[project_root_of(db_path)]), "files": files}


# ---------------------------------------------------------------------------------------------- the sequence


def migrate(db_path: Path, workspace_id: str, *, reason: str | None = None,
            original_backup: dict[str, Any] | None = None, accepted_by: str | None = None) -> dict[str, Any]:
    """Upgrade one workspace database to this Dridh's version. The caller holds the workspace lock exclusively."""
    from dridh.state.backup import backup_workspace, verify_backup

    db_path = Path(db_path)
    source = _store.schema_version(db_path)
    target = target_version()
    if classify(source) != "migratable":
        raise DridhError(ErrorCode.SCHEMA_UNSUPPORTED, "This project's database cannot be upgraded by this Dridh.",
                         details=(f"found schema {source}, supported {MIN_MIGRATABLE_SCHEMA}..{target}",))
    assert source is not None
    # 2. Back up, outside the workspace.
    destination = backup_destination(workspace_id, source, target)
    backup = backup_workspace(workspace_root=project_root_of(db_path), db_path=db_path, destination=destination,
                              dridh_version=dridh.__version__)
    # 3. Verify the backup; a bad archive is removed and the migration does not start.
    try:
        verified = verify_backup(destination, expected_schema=source)
    except DridhError:
        destination.unlink(missing_ok=True)
        raise
    # 4. The intent record, with the fingerprint before migration.
    intent = {
        "format": INTENT_FORMAT, "from": source, "to": target, "dridh_version": dridh.__version__,
        "backup_path": str(destination), "backup_sha256": verified["sha256"],
        "fingerprint": fingerprint(db_path, workspaces=[project_root_of(db_path)]), "written_at": _now(),
    }
    if original_backup is not None:
        intent.update({"original_backup_path": original_backup["path"],
                       "original_backup_sha256": original_backup["sha256"], "reason": reason,
                       "accepted_by": accepted_by, "accepted_at": _now()})
    _atomic_write_json(intent_path(db_path), intent)
    _migrate_in_one_transaction(db_path, intent)
    return {**_finish(db_path, workspace_id, intent), "backup": backup["path"]}


def _migrate_in_one_transaction(db_path: Path, intent: dict[str, Any]) -> None:
    source, target = int(intent["from"]), int(intent["to"])
    with closing(_connect(db_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        try:
            if _meta(connection, "schema_version") != str(source):
                raise DridhError(ErrorCode.STATE_CORRUPT, "The database changed version while it was being upgraded.")
            for version in range(source, target):
                step = step_for(version)
                assert step is not None
                step(connection)
            connection.execute(SCHEMA_MIGRATION_DDL)
            failed = check_database(connection)
            if failed:
                raise DridhError(ErrorCode.STATE_CORRUPT, "The upgraded database failed its checks; nothing was changed.",
                                 details=tuple(failed), recovery="Keep the project as it is and report this issue.")
            connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(target),))
            connection.execute(
                "INSERT INTO schema_migration (from_version, to_version, dridh_version, migrated_at, backup_path, "
                "backup_sha256, original_backup_path, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (source, target, dridh.__version__, _now(), intent["backup_path"], intent["backup_sha256"],
                 intent.get("original_backup_path"), intent.get("reason")))
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def _finish(db_path: Path, workspace_id: str, intent: dict[str, Any]) -> dict[str, Any]:
    """Step 6: the post-migration snapshot, recorded for rollback, then the intent record goes."""
    from dridh import updates

    manifest = state_manifest(db_path)
    entry = {
        "project": str(project_root_of(db_path)), "workspace_dir": str(workspace_dir_of(db_path)),
        "workspace_id": workspace_id, "from": intent["from"], "to": intent["to"],
        "backup": intent["backup_path"], "backup_sha256": intent["backup_sha256"],
        "manifest": manifest, "migrated_at": _now(), "dridh_version": dridh.__version__,
    }
    updates.record_migration(entry)
    intent_path(db_path).unlink(missing_ok=True)
    return {"migrated": True, "from": intent["from"], "to": intent["to"]}


# --------------------------------------------------------------------------------------------- crash recovery


def recover(db_path: Path, workspace_id: str) -> dict[str, Any] | None:
    """Act on an intent record left by an interrupted migration, before anything else uses the database.

    The caller holds the workspace lock exclusively. Returns what was done, or None when there was no intent."""
    intent = read_intent(db_path)
    if intent is None:
        return None
    version = _store.schema_version(db_path)
    backup = intent.get("backup_path")
    if version == intent["from"]:
        current = fingerprint(db_path, workspaces=[project_root_of(db_path)])
        if current == intent["fingerprint"]:
            intent_path(db_path).unlink()  # the commit never happened and nothing touched it: start again
            return {"recovered": "restarted", **migrate(db_path, workspace_id)}
        raise DridhError(
            ErrorCode.STATE_CORRUPT,
            "This project's database changed after an interrupted upgrade began, so Dridh will not open it.",
            details=(f"verified backup: {backup}", f"recorded fingerprint: {intent['fingerprint']}",
                     f"current fingerprint: {current}"),
            recovery=f"Either restore the backup with `dridh restore {backup} <new folder>`, or accept the database as it "
                     "is now (the chat offers it: “Accept the database as it is now and finish the upgrade”).",
        )
    if version == intent["to"]:
        with closing(_connect(db_path)) as connection:
            failed = check_database(connection)
        if not failed:
            return {"recovered": "finished", **_finish(db_path, workspace_id, intent)}
    raise DridhError(
        ErrorCode.STATE_CORRUPT,
        "This project's database is not in a state an upgrade can produce, so Dridh will not open it.",
        details=(f"found schema {version}", f"upgrade was {intent['from']} → {intent['to']}", f"verified backup: {backup}"),
        recovery=f"Restore the backup with `dridh restore {backup} <new folder>`.",
    )


def continue_after_changed_hash(db_path: Path, workspace_id: str, descriptor_workspace_id: str,
                                confirm: Callable[[str, str], None], operator: str) -> dict[str, Any]:
    """``dridh recovery migration --continue``: accept a database that changed after the intent was written as the
    migration's new starting point, only after every check passes (§2.1). The caller holds the lock exclusively."""
    from dridh.state.backup import verify_backup

    intent = read_intent(db_path)
    if intent is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "There is no interrupted upgrade to continue for this project.")
    failed: list[str] = []
    with closing(_connect(db_path)) as connection:
        failed += check_database(connection)
        version = _meta(connection, "schema_version")
        database_workspace = _meta(connection, "workspace_id")
    if version != str(intent["from"]):
        failed.append(f"schema version is {version}, the interrupted upgrade started from {intent['from']}")
    if database_workspace != descriptor_workspace_id or database_workspace != workspace_id:
        failed.append("the database belongs to another workspace")
    if failed:
        raise DridhError(ErrorCode.STATE_CORRUPT, "The database cannot be accepted; nothing was changed.",
                         details=tuple(failed))
    original = verify_backup(Path(intent["backup_path"]), expected_schema=int(intent["from"]))
    current = fingerprint(db_path, workspaces=[project_root_of(db_path)])
    changed_at = datetime.fromtimestamp(max(p.stat().st_mtime for p in db_path.parent.glob("dridh.sqlite*")), UTC)
    summary = "\n".join([
        f"Project: {project_root_of(db_path)}", f"Database: {db_path}",
        f"Recorded fingerprint: {intent['fingerprint']}", f"Current fingerprint:  {current}",
        f"Last changed: {changed_at.isoformat(timespec='seconds')}",
        f"Original backup (kept): {original['path']}",
        "Its current contents become the starting point of the upgrade.",
    ])
    confirm(f"continue {workspace_id[:8]}", summary)
    # A new backup of the current database, verified; the intent is then replaced atomically with one that names the
    # accepted fingerprint, both backups, who confirmed and why, and the migration restarts from step 4.
    result = migrate(db_path, workspace_id, reason="continue_after_changed_hash", original_backup=original,
                     accepted_by=operator)
    return {**result, "accepted_by": operator, "original_backup": original["path"]}


def _rebuild_human_decision(connection: sqlite3.Connection) -> None:
    """20 → 21: ``human_decision`` gains the RESEARCH_DECISION type and its check. SQLite cannot change a CHECK in
    place, so the table is rebuilt with exactly the statement a new workspace runs: the rows are copied aside, the
    table dropped and created again, the rows copied back unchanged, and its index and the triggers refusing updates
    and deletes recreated. Foreign keys that point at it (a qualification's sign-off) are checked at the commit, when
    every row is back; nothing renames the table, so those references never change."""
    from dridh.state.decisions import DECISION_STATEMENTS

    table, index, no_update, no_delete = (next(s for s in DECISION_STATEMENTS if marker in s) for marker in (
        "CREATE TABLE IF NOT EXISTS human_decision", "CREATE INDEX IF NOT EXISTS human_decision_subject",
        "human_decision_no_update", "human_decision_no_delete"))
    before = connection.execute("SELECT count(*) FROM human_decision").fetchone()[0]
    connection.execute("PRAGMA defer_foreign_keys = ON")
    connection.execute("CREATE TEMP TABLE human_decision_copy AS SELECT * FROM human_decision")
    connection.execute("DROP TABLE human_decision")  # drops its index and triggers with it
    connection.execute(table)
    connection.execute("INSERT INTO human_decision SELECT * FROM human_decision_copy")
    connection.execute("DROP TABLE human_decision_copy")
    for statement in (index, no_update, no_delete):
        connection.execute(statement)
    if connection.execute("SELECT count(*) FROM human_decision").fetchone()[0] != before:
        raise DridhError(ErrorCode.STATE_CORRUPT, "Human decisions were not all carried over; nothing was changed.")


def _rebuild_research_tables(connection: sqlite3.Connection, tables: tuple[str, ...]) -> None:
    """Rebuild each table with exactly the statement a new workspace runs: rows copied aside, the table dropped and
    created again with its triggers and indexes, the rows copied back (a new column takes its default)."""
    from dridh.research.schema import RESEARCH_STATEMENTS

    connection.execute("PRAGMA defer_foreign_keys = ON")
    for table in tables:
        before = connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed table names
        old_columns = [row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')]
        connection.execute(f"CREATE TEMP TABLE {table}_copy AS SELECT * FROM {table}")  # noqa: S608
        connection.execute(f"DROP TABLE {table}")  # its triggers and indexes go with it
        for statement in RESEARCH_STATEMENTS:
            head = statement.split("(", 1)[0]
            if f"TABLE IF NOT EXISTS {table} " in head + " " or f" ON {table} " in statement:
                connection.execute(statement)
        new_columns = {row[1] for row in connection.execute(f'PRAGMA table_info("{table}")')}
        kept = ", ".join(c for c in old_columns if c in new_columns)
        connection.execute(f"INSERT INTO {table} ({kept}) SELECT {kept} FROM {table}_copy")  # noqa: S608
        connection.execute(f"DROP TABLE {table}_copy")
        if connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0] != before:  # noqa: S608
            raise DridhError(ErrorCode.STATE_CORRUPT, f"{table} rows were not all carried over; nothing was changed.")


def _rebuild_research_22(connection: sqlite3.Connection) -> None:
    """21 → 22: research sessions gain the BRIEFING state, evidence the MCP and BROWSER types, and discovery records
    their diagnostics; new tables hold briefs, finding tags and links, estimates, source tiers and reports. The new
    tables come from the statements every new workspace runs (CREATE ... IF NOT EXISTS). Each changed table is rebuilt
    with exactly the statement a new workspace runs, as in 20 → 21: rows copied aside, the table dropped and created
    again with its triggers and indexes, the rows copied back (a new column takes its default)."""
    from dridh.research.schema import REBUILT_IN_22, RESEARCH_STATEMENTS

    _rebuild_research_tables(connection, REBUILT_IN_22)
    for statement in RESEARCH_STATEMENTS:  # the new tables, and anything else a new workspace has
        connection.execute(statement)


def _add_first_operation_23(connection: sqlite3.Connection) -> None:
    """22 → 23: a research turn records when its first research operation came, where its research time starts (the
    turn may have started earlier). The table is rebuilt as in 21 → 22; turns recorded before count from their start,
    as they did."""
    _rebuild_research_tables(connection, ("research_execution",))
    connection.execute("UPDATE research_execution SET first_operation_at=created_at WHERE first_operation_at IS NULL")


def _rebuild_story_gate_24(connection: sqlite3.Connection) -> None:
    """23 → 24: ``story_gate`` may record the feature-wide engineering scan (FEATURE_ENGINEERING). SQLite cannot
    change a CHECK in place, so the table is rebuilt with exactly the statement a new workspace runs: rows copied
    aside, the table dropped and created again, the rows copied back unchanged."""
    from dridh.state.store import schema_statement

    table = schema_statement("story_gate")
    before = connection.execute("SELECT count(*) FROM story_gate").fetchone()[0]
    connection.execute("CREATE TEMP TABLE story_gate_copy AS SELECT * FROM story_gate")
    connection.execute("DROP TABLE story_gate")
    connection.execute(table)
    connection.execute("INSERT INTO story_gate SELECT * FROM story_gate_copy")
    connection.execute("DROP TABLE story_gate_copy")
    if connection.execute("SELECT count(*) FROM story_gate").fetchone()[0] != before:
        raise DridhError(ErrorCode.STATE_CORRUPT, "Story gates were not all carried over; nothing was changed.")


def _rebuild_research_usage_25(connection: sqlite3.Connection) -> None:
    """24 → 25: research_usage may record cache reads apart from the counted tokens (they are never counted against
    the token budget). Rebuilt with exactly the statement a new workspace runs, as in 21 → 22."""
    _rebuild_research_tables(connection, ("research_usage",))


def _add_form_use_26(connection: sqlite3.Connection) -> None:
    """25 → 26: approval_form_use records each answered decision form, so a replayed form is refused for every kind.
    The table is already in the base schema a new workspace runs."""
    from dridh.state.decisions import DECISION_STATEMENTS

    statement = next(s for s in DECISION_STATEMENTS if "CREATE TABLE IF NOT EXISTS approval_form_use" in s)
    connection.execute(statement)


def _add_action_job_28(connection: sqlite3.Connection) -> None:
    """27 → 28: approval_action_job keeps each action a person chose in a chat form (queued, run once, its result). The
    table is already in the base schema a new workspace runs."""
    from dridh.state.decisions import DECISION_STATEMENTS

    statement = next(s for s in DECISION_STATEMENTS if "CREATE TABLE IF NOT EXISTS approval_action_job" in s)
    connection.execute(statement)


def _register() -> None:
    from dridh.research.schema import RESEARCH_STATEMENTS
    ADDITIVE[20] = (SCHEMA_MIGRATION_DDL, *RESEARCH_STATEMENTS)  # 20 → 21: the migration log and research
    STEPS[20] = _rebuild_human_decision
    STEPS[21] = _rebuild_research_22  # 21 → 22: the brief, MCP and browser evidence, reports
    STEPS[22] = _add_first_operation_23  # 22 → 23: when each research turn's first operation came
    STEPS[23] = _rebuild_story_gate_24  # 23 → 24: the feature-wide engineering gate
    STEPS[24] = _rebuild_research_usage_25  # 24 → 25: cache reads are recorded apart from the counted tokens
    STEPS[25] = _add_form_use_26  # 25 → 26: one row per answered decision form (a replayed form is refused)
    STEPS[26] = _rebuild_human_decision  # 26 → 27: a human decision may come from the chat (source CHAT)
    STEPS[27] = _add_action_job_28  # 27 → 28: actions chosen in a chat form, queued and run once


_register()
