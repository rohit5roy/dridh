"""Rollback after a migration (RESEARCH.md §2.3, acceptance tests in §14).

A newer Dridh (here 0.14.0, writing schema NEXT) upgrades one or more projects; `dridh update rollback` puts 0.13.0
back and restores every upgraded project's ``state/`` from its pre-migration backup, as one unit, holding every
project's lock throughout, and resumes after an interruption at any sub-step.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import textwrap
import zipfile
from pathlib import Path

import pytest

import dridh
from dridh import updates
from dridh.common.errors import DridhError, ErrorCode
from dridh.state import migrations
from dridh.state import store as store_module
from dridh.state.fingerprint import fingerprint
from dridh.state.store import StateStore, schema_version
from dridh.workspace.lock import WorkspaceLock, lock_path, rollback_marker
from tests.unit.test_migrations import CURRENT, NEXT, probe_step, restore_fixture
from tests.unit.test_updates import Fake


class Crash(BaseException):
    pass


@pytest.fixture
def base(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "opencode"
    (config / "dridh").mkdir(parents=True)
    (config / "dridh" / "install-manifest.json").write_text("{}")
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(config))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr(dridh, "__version__", "0.14.0")
    monkeypatch.setattr(store_module, "STATE_SCHEMA_VERSION", NEXT)
    monkeypatch.setitem(migrations.STEPS, CURRENT, probe_step)
    return config


def upgraded(tmp_path: Path, base: Path, names: tuple[str, ...] = ("one",)) -> list:
    """Projects restored at the fixture's version, then upgraded by "0.14.0" (which records them for rollback)."""
    projects = []
    for name in names:
        info = restore_fixture(tmp_path, name)
        store_module.STATE_SCHEMA_VERSION = CURRENT  # first this Dridh's real version (restored by monkeypatch after)
        with StateStore(info.state_db, info.workspace_id):
            pass
        store_module.STATE_SCHEMA_VERSION = NEXT
        with StateStore(info.state_db, info.workspace_id):
            pass
        assert schema_version(info.state_db) == NEXT
        projects.append(info)
    state = updates.load_state(base)
    updates.save_state({**state, "previous": "0.13.0", "current": "0.14.0"}, base)
    return projects


def reinstall() -> Fake:
    return Fake({updates.release_url("v0.13.0", "install.sh"): b"#!/bin/bash\n"}, installs="0.13.0")


def backup_fingerprint(info, tmp_path: Path) -> str:
    entry = next(e for e in updates.load_state(updates.config_dir())["migrated"]["0.14.0"]
                 if e["workspace_dir"] == str(info.root))
    out = tmp_path / "check" / info.project_root.name
    out.mkdir(parents=True)
    with zipfile.ZipFile(entry["backup"]) as bundle:
        bundle.extract("state.sqlite", out)
    return fingerprint(out / "state.sqlite")


def assert_untouched(projects: list) -> None:
    for info in projects:
        assert schema_version(info.state_db) == NEXT
        assert not rollback_marker(info.root).exists()
        assert not any(p.name.startswith(("state-discarded-", "state-pre-rollback-", ".state-restore-"))
                       for p in info.root.iterdir())
    assert not updates.rollback_intent_path(updates.config_dir()).exists()


# ------------------------------------------------------------------------------------------ the happy path


def test_rollback_restores_an_unchanged_project_exactly(tmp_path: Path, base: Path) -> None:
    (info,) = upgraded(tmp_path, base)
    expected = backup_fingerprint(info, tmp_path)
    descriptor = (info.root / "workspace.json").read_text()
    inode = lock_path(info.root).stat().st_ino
    fake = reinstall()
    result = updates.rollback(base, fake.runtime())
    assert result["action"] == "rolled_back" and fake.install_runs[0][2:4] == ["--release", "v0.13.0"]
    assert schema_version(info.state_db) == CURRENT
    assert fingerprint(info.state_db) == expected
    assert (info.root / "workspace.json").read_text() == descriptor  # nothing outside state/ was installed
    assert lock_path(info.root).stat().st_ino == inode
    kept = Path(result["projects"][0]["kept_aside"])
    assert kept.name.startswith("state-pre-rollback-0.14.0-") and (kept / "dridh.sqlite").is_file()
    assert not rollback_marker(info.root).exists() and not updates.rollback_intent_path(base).exists()
    state = updates.load_state(base)
    assert state["held_back"] == "0.14.0" and "0.14.0" not in state.get("migrated", {})


def test_several_projects_are_restored_together(tmp_path: Path, base: Path) -> None:
    projects = upgraded(tmp_path, base, ("one", "two", "three"))
    expected = {info.project_root.name: backup_fingerprint(info, tmp_path) for info in projects}
    assert updates.rollback(base, reinstall().runtime())["action"] == "rolled_back"
    assert {info.project_root.name: fingerprint(info.state_db) for info in projects} == expected


# ---------------------------------------------------------------------------------------------- refusals


@pytest.mark.parametrize("change", ["database", "file changed", "file added", "file removed"])
def test_rollback_refuses_when_a_project_changed_since_the_upgrade(tmp_path: Path, base: Path, change: str) -> None:
    (info,) = upgraded(tmp_path, base)
    research = info.root / "state" / "research"
    if change in ("file changed", "file removed"):
        research.mkdir(parents=True)
        (research / "note.txt").write_text("captured")
        entry = updates.load_state(base)["migrated"]["0.14.0"][0]
        entry["manifest"] = migrations.state_manifest(info.state_db)  # as if the file existed at upgrade time
        updates.record_migration(entry, base)
    if change == "database":
        with sqlite3.connect(info.state_db) as connection:
            connection.execute("UPDATE feature SET name = name || ' (new work)'")
    elif change == "file changed":
        (research / "note.txt").write_text("captured, then edited")
    elif change == "file added":
        research.mkdir(parents=True)
        (research / "new.txt").write_text("new")
    elif change == "file removed":
        (research / "note.txt").unlink()
    fake = reinstall()
    result = updates.rollback(base, fake.runtime())
    assert result["action"] == "refused" and result["projects"][0]["changed"]
    assert "--discard-changes" in result["reason"] and not fake.install_runs
    assert_untouched([info])


def test_one_changed_project_out_of_several_blocks_all_of_them(tmp_path: Path, base: Path) -> None:
    projects = upgraded(tmp_path, base, ("one", "two"))
    with sqlite3.connect(projects[1].state_db) as connection:
        connection.execute("UPDATE feature SET name = name || ' (new work)'")
    assert updates.rollback(base, reinstall().runtime())["action"] == "refused"
    assert_untouched(projects)


@pytest.mark.parametrize("damage", ["missing", "corrupt"])
def test_a_missing_or_corrupt_backup_for_one_project_refuses_everything(tmp_path: Path, base: Path, damage: str) -> None:
    projects = upgraded(tmp_path, base, ("one", "two"))
    backup = Path(updates.load_state(base)["migrated"]["0.14.0"][1]["backup"])
    if damage == "missing":
        backup.unlink()
    else:
        backup.write_bytes(b"not an archive")
    result = updates.rollback(base, reinstall().runtime())
    assert result["action"] == "refused" and "backup" in result["reason"]
    assert_untouched(projects)


def test_discard_changes_needs_the_typed_confirmation_and_keeps_the_newer_state(tmp_path: Path, base: Path) -> None:
    (info,) = upgraded(tmp_path, base)
    expected = backup_fingerprint(info, tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("UPDATE feature SET name = name || ' (new work)'")
    asked: list[tuple[str, str]] = []

    def refuse(expected_text: str, summary: str) -> None:
        asked.append((expected_text, summary))
        raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The confirmation did not match. Nothing was changed.")

    with pytest.raises(DridhError):
        updates.rollback(base, reinstall().runtime(), discard_changes=True, confirm=refuse)
    assert asked[0][0] == "discard changes in 1 project" and str(info.project_root) in asked[0][1]
    assert_untouched([info])
    assert updates.rollback(base, reinstall().runtime(), discard_changes=True)["action"] == "refused"  # no terminal
    result = updates.rollback(base, reinstall().runtime(), discard_changes=True, confirm=lambda _e, _s: None)
    assert result["action"] == "rolled_back" and fingerprint(info.state_db) == expected
    kept = Path(result["projects"][0]["kept_aside"])
    assert kept.name.startswith("state-discarded-0.14.0-")
    with sqlite3.connect(kept / "dridh.sqlite") as connection:
        assert connection.execute("SELECT name FROM feature").fetchone()[0].endswith("(new work)")


def test_rollback_stops_before_changing_anything_when_a_project_is_in_use(tmp_path: Path, base: Path,
                                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    projects = upgraded(tmp_path, base, ("one", "two"))
    monkeypatch.setattr(updates, "ROLLBACK_LOCK_TIMEOUT_SECONDS", 0.3)
    holder = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import time
        from pathlib import Path
        from dridh.workspace.lock import WorkspaceLock
        lock = WorkspaceLock(Path({str(projects[1].root)!r}), "shared")
        print("held", flush=True)
        time.sleep(30)
    """)], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        result = updates.rollback(base, reinstall().runtime())
        assert result["action"] == "busy" and str(projects[1].project_root) in result["projects"][0]
        assert_untouched(projects)
        with WorkspaceLock(projects[0].root, "exclusive", timeout=0.3):  # the lock it held was released
            pass
    finally:
        holder.kill()
        holder.wait()


def test_two_rollbacks_at_once_one_runs_the_other_is_told(tmp_path: Path, base: Path) -> None:
    upgraded(tmp_path, base)
    with updates.exclusive(base) as mine:
        assert mine
        assert updates.rollback(base, reinstall().runtime())["action"] == "skipped"


# ------------------------------------------------------------------------------------------ interruption


def _crash_on_write(monkeypatch: pytest.MonkeyPatch, call: int) -> None:
    real = updates._write_rollback_intent
    seen = {"n": 0}

    def write(base: Path, intent: dict) -> None:
        seen["n"] += 1
        if seen["n"] == call:
            raise Crash()
        real(base, intent)

    monkeypatch.setattr(updates, "_write_rollback_intent", write)


# Writes: 1 the intent, then per project after extracting (2), moving aside (3), renaming into place (4), done (5).
@pytest.mark.parametrize("call", [2, 3, 4, 5], ids=["extracted", "moved-aside", "renamed", "before-done"])
def test_an_interruption_after_each_sub_step_resumes_to_the_restored_state(tmp_path: Path, base: Path,
                                                                           monkeypatch: pytest.MonkeyPatch, call: int) -> None:
    (info,) = upgraded(tmp_path, base)
    expected = backup_fingerprint(info, tmp_path)
    with monkeypatch.context() as crash:
        _crash_on_write(crash, call)
        with pytest.raises(Crash):
            updates.rollback(base, reinstall().runtime())
    assert rollback_marker(info.root).exists() and updates.rollback_intent_path(base).exists()
    with pytest.raises(DridhError) as refused:  # meanwhile every entry point refuses the project
        StateStore(info.state_db, info.workspace_id).open()
    assert "rollback is in progress" in refused.value.message
    result = updates.rollback(base, reinstall().runtime())
    assert result["action"] == "rolled_back" and fingerprint(info.state_db) == expected
    asides = [p for p in info.root.iterdir() if p.name.startswith("state-pre-rollback-")]
    assert len(asides) == 1 and (asides[0] / "dridh.sqlite").is_file()  # nothing lost or deleted


def test_an_interruption_after_some_projects_resumes_and_completes_all(tmp_path: Path, base: Path,
                                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    projects = upgraded(tmp_path, base, ("one", "two"))
    expected = {info.project_root.name: backup_fingerprint(info, tmp_path) for info in projects}
    with monkeypatch.context() as crash:
        _crash_on_write(crash, 7)  # the first project is done (5), the second extracted (6), crash after moving aside
        with pytest.raises(Crash):
            updates.rollback(base, reinstall().runtime())
    result = updates.rollback(base, reinstall().runtime())
    assert result["action"] == "rolled_back"
    assert {info.project_root.name: fingerprint(info.state_db) for info in projects} == expected


def test_a_failed_reinstall_keeps_the_projects_protected_until_the_next_run(tmp_path: Path, base: Path) -> None:
    (info,) = upgraded(tmp_path, base)
    failing = Fake({updates.release_url("v0.13.0", "install.sh"): b"#!/bin/bash\n"}, installs="0.13.0", install_exit=1)
    result = updates.rollback(base, failing.runtime())
    assert result["action"] == "failed" and "roll back from /dridh-actions (Dridh updates) again" in result["next"]
    assert rollback_marker(info.root).exists()
    assert updates.rollback(base, reinstall().runtime())["action"] == "rolled_back"
    assert not rollback_marker(info.root).exists()


def test_the_lock_stays_held_while_a_project_is_restored(tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (info,) = upgraded(tmp_path, base)
    inode = lock_path(info.root).stat().st_ino
    real = updates._extract_state
    probes: list[int] = []

    def extract_and_probe(project: dict, target: Path) -> None:
        real(project, target)
        probe = subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
            from pathlib import Path
            from dridh.common.errors import DridhError
            from dridh.workspace.lock import WorkspaceLock
            try:
                WorkspaceLock(Path({str(info.root)!r}), "shared", timeout=0.2)
            except DridhError:
                raise SystemExit(7)
        """)], check=False)
        probes.append(probe.returncode)

    monkeypatch.setattr(updates, "_extract_state", extract_and_probe)
    assert updates.rollback(base, reinstall().runtime())["action"] == "rolled_back"
    assert probes and set(probes) == {7}
    assert lock_path(info.root).stat().st_ino == inode


# ------------------------------------------------------------------------------------------ entry points


def _interrupted(tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch):
    (info,) = upgraded(tmp_path, base)
    with monkeypatch.context() as crash:
        _crash_on_write(crash, 3)
        with pytest.raises(Crash):
            updates.rollback(base, reinstall().runtime())
    return info


def test_every_entry_point_refuses_a_project_with_an_unfinished_rollback(tmp_path: Path, base: Path,
                                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.common.protocol import handle_request

    info = _interrupted(tmp_path, base, monkeypatch)
    listing = sorted(p.name for p in info.root.iterdir())
    # the bridge (and with it both panels and every agent)
    response = handle_request(json.dumps({"protocol_version": 1, "request_id": str(__import__("uuid").uuid4()), "workspace_root": str(info.project_root),
                                          "operation": "coordinator.status", "payload": {},
                                          "caller": {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_rollback_0001"}}))
    assert response.model_dump()["ok"] is False and "rollback is in progress" in response.model_dump()["error"]["message"]
    # the CLI
    command = Path(sys.executable).with_name("dridh")
    result = subprocess.run([str(command), "feature", "list", "--json", "--project", str(info.project_root)],
                            capture_output=True, text=True, timeout=60, env=os.environ.copy(), check=False)
    assert result.returncode != 0 and "rollback is in progress" in (result.stdout + result.stderr)
    # the background updater
    assert updates.auto(base, reinstall().runtime(release=None), environ={})["action"] == "rollback_in_progress"
    assert updates.update_now(base, reinstall().runtime())["action"] == "refused"
    # the automation supervisor opens projects through the same state store
    with pytest.raises(DridhError):
        StateStore(info.state_db, info.workspace_id).open()
    assert sorted(p.name for p in info.root.iterdir()) == listing  # nothing was touched


def test_an_unfinished_rollback_record_alone_also_refuses(tmp_path: Path, base: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = _interrupted(tmp_path, base, monkeypatch)
    rollback_marker(info.root).unlink()  # the marker lost, the record still names the project
    with pytest.raises(DridhError) as refused:
        StateStore(info.state_db, info.workspace_id).open()
    assert "rollback is in progress" in refused.value.message
