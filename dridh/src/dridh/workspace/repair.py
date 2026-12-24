"""Diagnose a workspace, rebuild it in place, or move it with its project.

* ``diagnose`` only reads. One verdict: ``ok``, ``migratable``, ``too_old``, ``too_new``, ``corrupt_descriptor``,
  ``corrupt_database`` or ``root_mismatch`` (and ``no_workspace`` when there is none), with the exact next command.
* ``recreate`` makes a verified backup outside the project, MOVES (never deletes) ``.opencode/dridh`` to a timestamped
  archive and creates a fresh workspace at the same root. It never touches source files, ``.git``, ``docs/dridh/``, the
  person's settings or another repository, and can be run again after an interruption.
* ``relocate`` points a workspace that moved with its project at its new folder, after checking it is the same project.

Both changing commands take a ``confirm`` callable (the confirmation of the CLI) and refuse an agent session.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
import uuid
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dridh
from dridh.common.errors import DridhError, ErrorCode
from dridh.state.migrations import MIN_MIGRATABLE_SCHEMA, classify, data_dir, target_version
from dridh.workspace.layout import (
    WORKSPACE_DIR,
    WORKSPACE_SCHEMA,
    WORKSPACE_SCHEMA_VERSION,
    _atomic_write_json,
    git_identity,
    init_workspace,
)

VERDICTS = ("ok", "migratable", "too_old", "too_new", "corrupt_descriptor", "corrupt_database", "root_mismatch", "no_workspace")
JOURNAL = "recreate-pending.json"
ARCHIVE_PREFIX = "dridh-archive-"


def _stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _read_descriptor_raw(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"unreadable ({type(exc).__name__})"
    if not isinstance(payload, dict):
        return None, "not an object"
    if payload.get("schema") != WORKSPACE_SCHEMA:
        return None, "not a Dridh workspace descriptor"
    if payload.get("schema_version") != WORKSPACE_SCHEMA_VERSION:
        return None, f"descriptor schema {payload.get('schema_version')}, supported {WORKSPACE_SCHEMA_VERSION}"
    try:
        uuid.UUID(str(payload.get("workspace_id")))
    except ValueError:
        return None, "no valid workspace ID"
    return payload, None


def _read_database(db: Path) -> dict[str, Any]:
    """The database as it is, read-only: its schema, workspace ID and integrity. Never raises."""
    out: dict[str, Any] = {"exists": db.is_file(), "schema": None, "workspace_id": None, "problems": [], "readable": True}
    if not db.is_file():
        return out
    try:
        with closing(sqlite3.connect(f"{db.resolve().as_uri()}?mode=ro", uri=True)) as connection:
            verdict = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if verdict != "ok":
                out["problems"].append(f"integrity_check: {verdict}"[:200])
            if connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                out["problems"].append("foreign_key_check: violations found")
            try:
                row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
                out["schema"] = int(row[0]) if row else None
                row = connection.execute("SELECT value FROM meta WHERE key='workspace_id'").fetchone()
                out["workspace_id"] = str(row[0]) if row else None
            except (sqlite3.DatabaseError, ValueError):
                out["schema"] = None
    except sqlite3.DatabaseError as exc:
        out["readable"] = False
        out["problems"].append(f"cannot be opened: {exc}"[:200])
    return out


def diagnose(project_root: Path) -> dict[str, Any]:
    """Read-only. What is wrong with this project's workspace, in one verdict, and the exact command that fixes it."""
    root = Path(project_root).expanduser().resolve()
    workspace = root / WORKSPACE_DIR
    descriptor_path = workspace / "workspace.json"
    report: dict[str, Any] = {"project_root": str(root), "workspace_dir": str(workspace), "recorded_root": None,
                              "descriptor_schema": None, "database_schema": None, "supported_schema": target_version(),
                              "migratable_from": MIN_MIGRATABLE_SCHEMA, "workspace_id": None, "integrity": None, "problems": []}

    def verdict(name: str, why: str, next_command: str | None) -> dict[str, Any]:
        return {**report, "verdict": name, "why": why, "next": next_command}

    if not descriptor_path.is_file():
        pending = _pending(root)
        if pending:
            return verdict("no_workspace", "A rebuild of this workspace was interrupted after the old one was archived.",
                           "dridh workspace recreate")
        return verdict("no_workspace", "This project has no Dridh workspace.", "dridh init")
    payload, bad = _read_descriptor_raw(descriptor_path)
    if payload is None:
        report["problems"].append(f"workspace.json: {bad}")
        return verdict("corrupt_descriptor", f"The workspace descriptor is {bad}.", "dridh workspace recreate")
    report.update(recorded_root=payload.get("project_root"), descriptor_schema=payload.get("schema_version"),
                  workspace_id=str(payload["workspace_id"]))
    db = _read_database(workspace / "state" / "dridh.sqlite")
    report["database_schema"] = db["schema"]
    report["integrity"] = "ok" if db["exists"] and not db["problems"] else ("no database yet" if not db["exists"] else "failed")
    report["problems"] += db["problems"]
    if payload.get("project_root") != str(root):
        return verdict("root_mismatch", f"The workspace was made for {payload.get('project_root')}, not {root}.",
                       "dridh workspace relocate")
    if db["exists"] and (not db["readable"] or db["problems"]):
        return verdict("corrupt_database", "The state database fails its checks: " + "; ".join(db["problems"][:2]),
                       "dridh workspace recreate")
    if db["workspace_id"] and db["workspace_id"] != report["workspace_id"]:
        report["problems"].append("the database belongs to another workspace ID")
        return verdict("corrupt_database", "The database belongs to a different workspace than the descriptor.",
                       "dridh workspace recreate")
    if not db["exists"]:
        return verdict("ok", "The workspace has no database yet; it is created on first use.", None)
    schema = db["schema"]
    kind = classify(schema)
    if kind == "current":
        return verdict("ok", f"The workspace is healthy (schema {schema}).", None)
    if kind == "migratable":
        return verdict("migratable", f"Schema {schema} is upgraded to {target_version()} automatically, after a verified backup, "
                       "the next time a Dridh command opens it.", "dridh status")
    if kind == "too_new":
        return verdict("too_new", f"A newer Dridh wrote this workspace (schema {schema}; this Dridh supports up to {target_version()}).",
                       "dridh update")
    return verdict("too_old", f"Schema {schema if schema is not None else 'none'} is older than this Dridh can upgrade "
                   f"(from {MIN_MIGRATABLE_SCHEMA}).", "dridh workspace recreate")


# ---------------------------------------------------------------------------------------------------- backups


def _tree_hashes(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for block in iter(lambda: handle.read(1 << 20), b""):
                    digest.update(block)
            out[path.relative_to(root).as_posix()] = digest.hexdigest()
    return out


def _key(root: Path) -> str:
    return hashlib.sha256(str(root).encode()).hexdigest()[:16]


def _backup_dir(root: Path) -> Path:
    return data_dir() / "backups" / "workspace-repair" / _key(root)


def verified_backup(root: Path, reason: str) -> dict[str, Any]:
    """A backup of the whole workspace outside the project, verified before anything changes. The normal backup (a
    consistent database snapshot) is used when the database allows; otherwise a raw copy of the folder, verified file by
    file by SHA-256, so a corrupt workspace can still be kept."""
    from dridh.state.backup import backup_workspace, verify_backup

    workspace = root / WORKSPACE_DIR
    destination = _backup_dir(root) / f"{reason}-{_stamp()}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    db = workspace / "state" / "dridh.sqlite"
    if db.is_file():
        try:
            archive = destination.with_suffix(".zip")
            made = backup_workspace(workspace_root=root, db_path=db, destination=archive, dridh_version=dridh.__version__)
            verify_backup(archive)
            return {"kind": "archive", "path": made["path"], "sha256": made["sha256"]}
        except DridhError:
            pass
    shutil.copytree(workspace, destination, symlinks=True)
    if _tree_hashes(workspace) != _tree_hashes(destination):
        shutil.rmtree(destination, ignore_errors=True)
        raise DridhError(ErrorCode.STATE_CORRUPT, "The backup could not be verified, so nothing was changed.", details=(str(destination),))
    return {"kind": "copy", "path": str(destination), "sha256": hashlib.sha256(json.dumps(_tree_hashes(destination), sort_keys=True).encode()).hexdigest()}


# ------------------------------------------------------------------------------------------------- recreate


def _pending(root: Path) -> dict[str, Any] | None:
    path = _backup_dir(root) / JOURNAL
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) and value.get("project_root") == str(root) else None


def _write_journal(root: Path, entry: dict[str, Any]) -> None:
    _atomic_write_json(_backup_dir(root) / JOURNAL, entry)


def _clear_journal(root: Path) -> None:
    (_backup_dir(root) / JOURNAL).unlink(missing_ok=True)


def recreate(project_root: Path, confirm: Callable[[str, str], None], *, force: bool = False,
             on_stage: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Back up, archive and rebuild this project's workspace at the same root. ``on_stage`` is told each stage as it
    starts (``confirmed``, ``backed_up``, ``archived``, ``created``)."""
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()
    root = Path(project_root).expanduser().resolve()
    stage = on_stage or (lambda _name: None)
    pending = _pending(root)
    if pending and not (root / WORKSPACE_DIR / "workspace.json").exists():  # an earlier run stopped after archiving
        return _finish(root, pending, stage)
    found = diagnose(root)
    verdict = found["verdict"]
    if verdict == "too_new":
        raise DridhError(ErrorCode.SCHEMA_UNSUPPORTED, "Update Dridh or use the supported rollback: a newer runtime wrote this state.",
                         details=(found["why"],), recovery="Choose “Update Dridh now” in /dridh-actions, or roll back from /dridh-actions (Dridh updates) to restore the state a newer Dridh upgraded.")
    if verdict == "root_mismatch":
        raise DridhError(ErrorCode.WORKSPACE_ROOT_MISMATCH, "This workspace belongs to another folder; rebuilding would lose its history.",
                         details=(found["why"],), recovery="If this is the same project, moved, choose “point the workspace at this folder” on the chat's repair form.")
    if verdict == "no_workspace":
        raise DridhError(ErrorCode.WORKSPACE_NOT_FOUND, "There is no workspace to rebuild.", recovery="Run `dridh init`.")
    if verdict in ("ok", "migratable") and not force:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"The workspace is {verdict}: it does not need rebuilding.",
                         details=(found["why"],), recovery="Pass --force to rebuild it anyway (it is backed up and archived first).")
    workspace = root / WORKSPACE_DIR
    archive = root / ".opencode" / f"{ARCHIVE_PREFIX}{_stamp()}"
    label = found["workspace_id"][:8] if found.get("workspace_id") else root.name
    confirm(f"recreate {label}", "\n".join([
        f"Project: {root}", f"Verdict: {verdict}: {found['why']}",
        "A verified backup is made outside the project, the old workspace is MOVED (not deleted) to:", f"  {archive}",
        "and a fresh workspace is created here. Source files, .git, docs/dridh/ and your settings are not touched.",
        "Features, reviews and research in the old workspace are not carried over; they stay in the archive and the backup."]))
    stage("confirmed")
    mode = "new"
    descriptor, _bad = _read_descriptor_raw(workspace / "workspace.json")
    if descriptor and descriptor.get("mode") in ("new", "existing"):
        mode = descriptor["mode"]
    elif (root / ".git").exists():
        mode = "existing"
    backup = verified_backup(root, "pre-recreate")
    entry = {"project_root": str(root), "backup": backup, "archive": str(archive), "mode": mode, "verdict": verdict,
             "old_workspace_id": found.get("workspace_id"), "stage": "backed_up", "written_at": _stamp()}
    _write_journal(root, entry)
    stage("backed_up")
    archive.parent.mkdir(parents=True, exist_ok=True)
    workspace.rename(archive)  # a move on the same filesystem: nothing is copied or deleted
    (archive / ".gitignore").write_text("*\n", encoding="utf-8")
    _write_journal(root, {**entry, "stage": "archived"})
    stage("archived")
    return _finish(root, {**entry, "stage": "archived"}, stage)


def _finish(root: Path, entry: dict[str, Any], stage: Callable[[str], None]) -> dict[str, Any]:
    info, _created = init_workspace(root, mode=entry.get("mode") or "new")
    stage("created")
    _clear_journal(root)
    return {"ok": True, "recreated": True, "project_root": str(root), "workspace_id": info.workspace_id,
            "backup": entry["backup"]["path"], "archive": entry["archive"], "old_workspace_id": entry.get("old_workspace_id")}


# ------------------------------------------------------------------------------------------------- relocate


def relocate(project_root: Path, confirm: Callable[[str, str], None], *, accept_unverified: bool = False) -> dict[str, Any]:
    """Point a workspace that moved with its project at its new folder. Refuses a workspace copied from a different project."""
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()
    root = Path(project_root).expanduser().resolve()
    found = diagnose(root)
    if found["verdict"] != "root_mismatch":
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"The workspace is {found['verdict']}, not moved: there is nothing to relocate.",
                         details=(found["why"],), recovery=f"Next: {found['next']}" if found.get("next") else None)
    workspace = root / WORKSPACE_DIR
    descriptor, _bad = _read_descriptor_raw(workspace / "workspace.json")
    assert descriptor is not None
    db = _read_database(workspace / "state" / "dridh.sqlite")
    if db["exists"] and db["workspace_id"] not in (None, descriptor["workspace_id"]):
        raise DridhError(ErrorCode.STATE_CORRUPT, "The database and the descriptor name different workspaces; not relocating.")
    recorded, current = descriptor.get("git") or {}, git_identity(root)
    verified = False
    for key in ("root_commit", "origin"):
        if recorded.get(key) and current.get(key):
            if recorded[key] != current[key]:
                raise DridhError(ErrorCode.WORKSPACE_ROOT_MISMATCH, "This workspace was copied from a different project: its Git history differs.",
                                 details=(f"recorded {key}: {recorded[key][:40]}", f"here: {current[key][:40]}"),
                                 recovery="Dridh never shares state between projects. Create a separate workspace here (move .opencode/dridh "
                                          "aside and run `dridh init`), or relocate from the project it really belongs to.")
            verified = True
    if not verified and not accept_unverified:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Dridh cannot confirm this is the same project: the workspace recorded no Git identity "
                         "to compare (it was made before Dridh recorded one), or there is no Git history here.",
                         recovery="If you know it is the same project, choose “Move it although Dridh cannot confirm…” on the chat's repair form.")
    old = str(descriptor.get("project_root"))
    confirm(f"relocate {str(descriptor['workspace_id'])[:8]}", "\n".join([
        f"Workspace ID: {descriptor['workspace_id']}", f"Old location: {old}", f"New location: {root}",
        "Same project: " + ("yes, the Git history matches." if verified else "NOT VERIFIED (you accepted that)."),
        "A verified backup is made first; then only the workspace's recorded location changes."]))
    backup = verified_backup(root, "pre-relocate")
    descriptor["project_root"] = str(root)
    descriptor["git"] = current or descriptor.get("git") or {}
    descriptor.setdefault("relocated_from", []).append({"from": old, "at": _stamp()})
    _atomic_write_json(workspace / "workspace.json", descriptor)
    return {"ok": True, "relocated": True, "workspace_id": descriptor["workspace_id"], "from": old, "to": str(root),
            "verified_same_project": verified, "backup": backup["path"]}
