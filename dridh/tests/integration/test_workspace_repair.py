"""dridh workspace diagnose / recreate / relocate, on real workspaces: the schema-20 fixture, a moved project, a copy from
another project. Trees are hashed to show what was and was not touched."""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.state import store as store_module
from dridh.state.backup import restore_workspace
from dridh.state.store import StateStore
from dridh.workspace import repair
from dridh.workspace.layout import init_workspace, open_workspace

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "state" / "workspace-v20.zip"
CURRENT = store_module.STATE_SCHEMA_VERSION


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("DRIDH_AGENT_SESSION", raising=False)


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@example.test", *args], check=True, capture_output=True)


def project(tmp_path: Path, name: str, message: str = "first") -> Path:
    root = tmp_path / name
    (root / "docs" / "dridh").mkdir(parents=True)
    (root / "docs" / "dridh" / "use-cases.md").write_text(f"# Use cases of {name}\n")
    (root / "app.py").write_text("print('hello')\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", message)
    return root


def tree(root: Path, *parts: str) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for part in parts for p in sorted((root / part).rglob("*")) if p.is_file()}


def set_schema(info, value: int) -> None:
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("PRAGMA journal_mode = DELETE")
        connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(value),))


def fixture_project(tmp_path: Path, name: str = "old"):
    restore_workspace(backup_path=FIXTURE, destination=tmp_path / name)
    return open_workspace(tmp_path / name)


def typed(expected_log: list[str]):
    def confirm(expected: str, summary: str) -> None:
        expected_log.append(expected)
        assert str(Path.cwd()) is not None and summary
    return confirm


# --------------------------------------------------------------------------------------------------- diagnose

def test_diagnose_names_each_state_and_changes_nothing(tmp_path: Path) -> None:
    healthy = project(tmp_path, "healthy")
    init_workspace(healthy, mode="existing")
    assert repair.diagnose(healthy)["verdict"] == "ok"

    migratable = fixture_project(tmp_path, "m")  # schema 20: upgraded on open
    before = hashlib.sha256(migratable.state_db.read_bytes()).hexdigest()
    found = repair.diagnose(migratable.project_root)
    assert (found["verdict"], found["database_schema"], found["next"]) == ("migratable", 20, "dridh status")
    assert hashlib.sha256(migratable.state_db.read_bytes()).hexdigest() == before  # read-only

    too_old = fixture_project(tmp_path, "o")
    set_schema(too_old, 19)
    assert repair.diagnose(too_old.project_root)["verdict"] == "too_old"
    assert repair.diagnose(too_old.project_root)["next"] == "dridh workspace recreate"

    too_new = fixture_project(tmp_path, "n")
    set_schema(too_new, CURRENT + 1)
    assert repair.diagnose(too_new.project_root)["verdict"] == "too_new"

    broken_descriptor = project(tmp_path, "bd")
    init_workspace(broken_descriptor, mode="existing")
    (broken_descriptor / ".opencode" / "dridh" / "workspace.json").write_text("{ not json")
    assert repair.diagnose(broken_descriptor)["verdict"] == "corrupt_descriptor"

    broken_db = fixture_project(tmp_path, "bdb")
    broken_db.state_db.write_bytes(b"this is not a sqlite database" * 40)
    assert repair.diagnose(broken_db.project_root)["verdict"] == "corrupt_database"

    assert repair.diagnose(tmp_path / "healthy")["verdict"] == "ok"
    assert repair.diagnose(project(tmp_path, "bare"))["verdict"] == "no_workspace"


def test_a_moved_project_is_root_mismatch_with_its_own_error_code(tmp_path: Path) -> None:
    root = project(tmp_path, "before")
    init_workspace(root, mode="existing")
    moved = tmp_path / "after"
    root.rename(moved)
    found = repair.diagnose(moved)
    assert found["verdict"] == "root_mismatch" and found["next"] == "dridh workspace relocate"
    assert found["recorded_root"] == str(root) and found["project_root"] == str(moved)
    with pytest.raises(DridhError) as refused:
        open_workspace(moved)
    assert refused.value.code is ErrorCode.WORKSPACE_ROOT_MISMATCH and "dridh workspace diagnose" in (refused.value.recovery or "")


def test_the_refusals_point_to_diagnose_not_init(tmp_path: Path) -> None:
    info = fixture_project(tmp_path)
    set_schema(info, 19)
    with pytest.raises(DridhError) as refused:
        StateStore(info.state_db, info.workspace_id).__enter__()
    assert "dridh workspace diagnose" in (refused.value.recovery or "") and "dridh init" not in (refused.value.recovery or "")


# -------------------------------------------------------------------------------------------------- recreate

def test_an_old_workspace_is_backed_up_moved_aside_and_rebuilt_at_the_same_root(tmp_path: Path) -> None:
    info = fixture_project(tmp_path)
    set_schema(info, 19)
    root = info.project_root
    git(root, "init", "-q", "-b", "main") if not (root / ".git").exists() else None
    (root / "docs" / "dridh").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "dridh" / "tdd.md").write_text("# Design\n")
    (root / "app.py").write_text("print('hello')\n")
    protected = tree(root, "docs", ".git") if (root / ".git").exists() else tree(root, "docs")
    app_before = (root / "app.py").read_bytes()
    old_db = hashlib.sha256(info.state_db.read_bytes()).hexdigest()
    asked: list[str] = []
    result = repair.recreate(root, typed(asked))
    assert asked == [f"recreate {info.workspace_id[:8]}"]
    fresh = open_workspace(root)
    assert fresh.workspace_id != info.workspace_id and fresh.project_root == root
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert repair.diagnose(root)["verdict"] == "ok"
    archive = Path(result["archive"])  # moved, never deleted: the old database is there, unchanged
    assert hashlib.sha256((archive / "state" / "dridh.sqlite").read_bytes()).hexdigest() == old_db
    assert Path(result["backup"]).exists() and str(root) not in result["backup"]  # outside the project
    after = tree(root, "docs", ".git") if (root / ".git").exists() else tree(root, "docs")
    assert after == protected and (root / "app.py").read_bytes() == app_before


def test_a_workspace_from_a_newer_dridh_is_refused_and_never_reset(tmp_path: Path) -> None:
    info = fixture_project(tmp_path)
    set_schema(info, CURRENT + 1)
    digest = hashlib.sha256(info.state_db.read_bytes()).hexdigest()
    with pytest.raises(DridhError) as refused:
        repair.recreate(info.project_root, typed([]), force=True)
    assert refused.value.code is ErrorCode.SCHEMA_UNSUPPORTED and "newer runtime wrote this state" in refused.value.message
    assert hashlib.sha256(info.state_db.read_bytes()).hexdigest() == digest
    assert not list((info.project_root / ".opencode").glob("dridh-archive-*"))


def test_a_healthy_workspace_is_not_rebuilt_without_force(tmp_path: Path) -> None:
    root = project(tmp_path, "fine")
    init_workspace(root, mode="existing")
    with pytest.raises(DridhError) as refused:
        repair.recreate(root, typed([]))
    assert "does not need rebuilding" in refused.value.message


def test_a_corrupt_database_is_kept_in_a_verified_copy_and_rebuilt(tmp_path: Path) -> None:
    info = fixture_project(tmp_path)
    info.state_db.write_bytes(b"garbage" * 100)
    result = repair.recreate(info.project_root, typed([]))
    assert Path(result["backup"]).is_dir()  # a raw copy: a corrupt database cannot be snapshotted
    assert (Path(result["backup"]) / "state" / "dridh.sqlite").read_bytes() == b"garbage" * 100
    assert repair.diagnose(info.project_root)["verdict"] == "ok"


def test_an_interruption_after_archiving_is_finished_by_the_next_run_and_the_backup_is_unchanged(tmp_path: Path) -> None:
    info = fixture_project(tmp_path)
    set_schema(info, 19)
    root = info.project_root
    obstruction = root / ".opencode" / "dridh"

    def obstruct(stage: str) -> None:
        if stage == "archived":  # something real occupies the path the fresh workspace needs
            obstruction.write_text("in the way")

    with pytest.raises((DridhError, OSError)):
        repair.recreate(root, typed([]), on_stage=obstruct)
    pending = repair._pending(root)
    assert pending and pending["stage"] == "archived" and Path(pending["archive"]).is_dir()
    backup = Path(pending["backup"]["path"])
    backup_digest = hashlib.sha256(backup.read_bytes()).hexdigest() if backup.is_file() else None
    archive_before = tree(Path(pending["archive"]), ".")
    obstruction.unlink()  # the person fixes it, then runs the same command again
    result = repair.recreate(root, typed([]))
    assert result["ok"] and repair.diagnose(root)["verdict"] == "ok" and repair._pending(root) is None
    assert result["backup"] == str(backup)  # the same backup: not made again, not overwritten
    if backup_digest:
        assert hashlib.sha256(backup.read_bytes()).hexdigest() == backup_digest
    assert tree(Path(result["archive"]), ".") == archive_before
    assert len(list((root / ".opencode").glob("dridh-archive-*"))) == 1


# -------------------------------------------------------------------------------------------------- relocate

def test_relocate_moves_the_workspace_with_its_project_and_keeps_its_history(tmp_path: Path) -> None:
    root = project(tmp_path, "before")
    info, _ = init_workspace(root, mode="existing")
    moved = tmp_path / "renamed"
    root.rename(moved)
    asked: list[str] = []
    result = repair.relocate(moved, typed(asked))
    assert asked == [f"relocate {info.workspace_id[:8]}"] and result["verified_same_project"] is True
    again = open_workspace(moved)
    assert again.workspace_id == info.workspace_id and repair.diagnose(moved)["verdict"] == "ok"
    assert Path(result["backup"]).exists()


def test_relocate_refuses_a_workspace_copied_from_a_different_project(tmp_path: Path) -> None:
    first = project(tmp_path, "first", "first project")
    init_workspace(first, mode="existing")
    second = project(tmp_path, "second", "something else entirely")
    git(second, "commit", "-q", "--allow-empty", "-m", "another")
    import shutil

    shutil.copytree(first / ".opencode", second / ".opencode")
    before = (second / ".opencode" / "dridh" / "workspace.json").read_bytes()
    with pytest.raises(DridhError) as refused:
        repair.relocate(second, typed([]))
    assert refused.value.code is ErrorCode.WORKSPACE_ROOT_MISMATCH and "copied from a different project" in refused.value.message
    assert (second / ".opencode" / "dridh" / "workspace.json").read_bytes() == before


def test_relocate_without_a_git_identity_needs_an_explicit_acceptance(tmp_path: Path) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    init_workspace(root, mode="new")
    moved = tmp_path / "plain2"
    root.rename(moved)
    with pytest.raises(DridhError) as refused:
        repair.relocate(moved, typed([]))
    assert "cannot confirm this is the same project" in refused.value.message
    assert repair.relocate(moved, typed([]), accept_unverified=True)["verified_same_project"] is False


# ----------------------------------------------------------------------------------------- agents cannot run them

@pytest.mark.parametrize("command", [["workspace", "recreate"], ["workspace", "recreate", "--force"], ["workspace", "relocate"]])
def test_an_agent_session_cannot_run_the_changing_commands(tmp_path: Path, command: list[str]) -> None:
    info = fixture_project(tmp_path)
    set_schema(info, 19)
    digest = hashlib.sha256(info.state_db.read_bytes()).hexdigest()
    result = subprocess.run([sys.executable, "-m", "dridh", *command, "--workspace", str(info.project_root), "--json"], capture_output=True,
                            text=True, timeout=120, env={**os.environ, "DRIDH_AGENT_SESSION": "1"}, input="y\n")
    assert result.returncode != 0
    assert "AUTHORIZATION_DENIED" in result.stdout + result.stderr
    assert hashlib.sha256(info.state_db.read_bytes()).hexdigest() == digest
    assert json.loads(subprocess.run([sys.executable, "-m", "dridh", "workspace", "diagnose", "--workspace", str(info.project_root), "--json"],
                                     capture_output=True, text=True, timeout=120).stdout)["verdict"] == "too_old"  # diagnose stays open


def test_a_workspace_that_cannot_open_is_a_status_with_the_fix_for_the_panels(tmp_path: Path) -> None:
    root = project(tmp_path, "before")
    init_workspace(root, mode="existing")
    moved = tmp_path / "after"
    root.rename(moved)
    out = subprocess.run([sys.executable, "-m", "dridh", "ui", "state", "--workspace", str(moved)], capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    item = json.loads(out.stdout)["status"]["items"][0]
    assert item["id"] == "workspace" and item["state"] == "attention" and item["reason"].startswith("root_mismatch")
    assert item["action"]["command"] == ["workspace", "relocate"]
