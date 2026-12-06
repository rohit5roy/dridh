"""R1: code evidence capture, Git provenance and the evidence store (RESEARCH.md §5.1, §5.2, §6; tests in §14)."""
from __future__ import annotations

import hashlib
import sqlite3
import subprocess
import zlib
from pathlib import Path

import pytest

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "src").mkdir(parents=True)
    (root / "src" / "payments.py").write_text("import os\n\n\ndef refund(order_id, amount):\n    return amount\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "add", ".")
    git(root, "-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        now = utc_now()
        connection.execute("INSERT INTO research_session (id, workspace_id, number, question, mode, folder, created_by, "
                           "created_at, updated_at) VALUES ('RS-001', ?, 1, 'Why do refunds post twice?', 'codebase', "
                           "'001-refunds', 'cli:test', ?, ?)", (info.workspace_id, now, now))
    return info


def capture(info, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return evidence.capture_code(connection, info, session_id="RS-001", repository="orders", root=info.project_root,
                                     actor=ACTOR, **{"path": "src/payments.py", "lines": (4, 5), **kwargs})


def read(info, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store:
        return evidence.get(store.read(), info, *args, **kwargs)


def test_a_clean_capture_records_the_full_commit_blob_and_content_hash(project) -> None:
    record = capture(project, excerpts=[(4, 4)])
    assert record["evidence_id"] == "EV-001" and record["revision"] == 1 and record["type"] == "CODE"
    source = record["source"]
    assert source["commit"] == git(project.project_root, "rev-parse", "HEAD") and len(source["commit"]) == 40
    assert source["blob"] == git(project.project_root, "rev-parse", "HEAD:src/payments.py")
    assert source["worktree_clean"] is True and "worktree_sha256" not in source and record["uncommitted"] is False
    text = "def refund(order_id, amount):\n    return amount\n"
    assert record["content_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert record["excerpts"] == [{"id": "EV-001.1", "locator": {"lines": [4, 4]}, "text": "def refund(order_id, amount):\n",
                                   "sha256": hashlib.sha256(b"def refund(order_id, amount):\n").hexdigest()}]
    assert read(project, "EV-001", with_text=True)["text"] == text


def test_an_uncommitted_capture_is_marked_and_never_presented_as_the_committed_blob(project) -> None:
    path = project.project_root / "src" / "payments.py"
    path.write_text(path.read_text().replace("return amount", "return amount * 2"))
    record = capture(project)
    committed_blob = git(project.project_root, "rev-parse", "HEAD:src/payments.py")
    assert record["source"]["blob"] == committed_blob  # the blob names what is committed ...
    assert record["source"]["worktree_clean"] is False and record["uncommitted"] is True  # ... and this is not it
    assert record["source"]["worktree_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert "amount * 2" in read(project, "EV-001", with_text=True)["text"]


def test_an_untracked_file_has_no_blob_and_is_uncommitted(project) -> None:
    (project.project_root / "src" / "new.py").write_text("x = 1\n")
    record = capture(project, path="src/new.py", lines=(1, 1))
    assert record["source"]["blob"] is None and record["uncommitted"] is True


@pytest.mark.parametrize("path", ["../outside.py", "/etc/passwd", ".git/config", ".opencode/dridh/workspace.json",
                                  "src/../../x", "src/missing.py"])
def test_paths_outside_the_repository_or_into_git_and_dridh_are_refused(project, path: str) -> None:
    with pytest.raises(DridhError):
        capture(project, path=path, lines=(1, 1))


def test_lines_and_excerpts_must_lie_inside_the_file_and_the_capture(project) -> None:
    with pytest.raises(DridhError):
        capture(project, lines=(4, 99))
    with pytest.raises(DridhError):
        capture(project, excerpts=[(1, 1)])  # outside the captured 4-5
    with pytest.raises(DridhError):
        capture(project, lines=(2, 3), excerpts=[(2, 2)])  # a blank excerpt


def test_evidence_records_cannot_be_modified_or_deleted(project) -> None:
    capture(project, excerpts=[(4, 4)])
    statements = ["UPDATE research_evidence_revision SET content_sha256 = ?", "DELETE FROM research_evidence_revision",
                  "UPDATE research_excerpt SET text = 'x'", "DELETE FROM research_excerpt",
                  "UPDATE research_evidence SET source_key = 'x'", "DELETE FROM research_evidence"]
    for statement in statements:
        with sqlite3.connect(project.state_db) as connection, pytest.raises(sqlite3.DatabaseError, match="immutable"):
            connection.execute(statement, ("0" * 64,) if "?" in statement else ())


def test_recapturing_a_source_creates_a_new_revision_and_keeps_history(project) -> None:
    first = capture(project)
    assert capture(project)["unchanged"] is True  # nothing changed: the same revision
    path = project.project_root / "src" / "payments.py"
    path.write_text(path.read_text().replace("return amount", "return -amount"))
    second = capture(project)
    assert (second["evidence_id"], second["revision"]) == ("EV-001", 2)
    old = read(project, "EV-001", 1, with_text=True)
    assert old["succession"] == "SUPERSEDED" and old["superseded_by"] == 2 and "return amount\n" in old["text"]
    assert read(project, "EV-001")["succession"] == "CURRENT" and first["content_sha256"] != second["content_sha256"]
    other = capture(project, lines=(1, 1))
    assert other["evidence_id"] == "EV-002"  # other lines are another source, never a revision of this one


@pytest.mark.parametrize("damage", ["changed", "missing", "garbled"])
def test_a_capture_changed_outside_dridh_is_detected_on_every_read(project, damage: str) -> None:
    record = capture(project)
    blob = evidence.blobs_dir(project) / record["content_sha256"]
    if damage == "changed":
        blob.write_bytes(zlib.compress(b"def refund(order_id, amount):\n    return 0\n"))
    elif damage == "missing":
        blob.unlink()
    else:
        blob.write_bytes(b"not zlib")
    with pytest.raises(DridhError) as refused:
        read(project, "EV-001", with_text=True)
    assert refused.value.code is ErrorCode.STATE_CORRUPT
    with StateStore(project.state_db, project.workspace_id) as store:
        assert evidence.verify_store(store.read(), project)["ok"] is False


def test_dridh_integrity_checks_every_capture(project) -> None:
    import json
    import sys

    capture(project)
    command = Path(sys.executable).with_name("dridh")
    ok = subprocess.run([str(command), "integrity", "--json", "--project", str(project.project_root)],
                        capture_output=True, text=True, timeout=60)
    assert ok.returncode == 0 and json.loads(ok.stdout)["research"]["captures_checked"] == 1
    blob = next(evidence.blobs_dir(project).iterdir())
    blob.write_bytes(zlib.compress(b"tampered"))
    bad = subprocess.run([str(command), "integrity", "--json", "--project", str(project.project_root)],
                         capture_output=True, text=True, timeout=60)
    assert bad.returncode != 0 and json.loads(bad.stdout)["research"]["problems"]


def test_an_interrupted_capture_leaves_no_record_and_no_temporary_file(project, monkeypatch: pytest.MonkeyPatch) -> None:
    real = evidence.append_ledger

    def die(*args, **kwargs):
        real(*args, **kwargs)
        raise KeyboardInterrupt  # the process is interrupted after everything was written, before the commit

    monkeypatch.setattr(evidence, "append_ledger", die)
    with pytest.raises(KeyboardInterrupt):
        capture(project)
    with sqlite3.connect(project.state_db) as connection:
        assert connection.execute("SELECT count(*) FROM research_evidence_revision").fetchone()[0] == 0
        assert connection.execute("SELECT count(*) FROM research_evidence").fetchone()[0] == 0
    assert not [p for p in evidence.blobs_dir(project).iterdir() if p.name.startswith(".")]


def test_a_capture_needs_an_open_session(project) -> None:
    with sqlite3.connect(project.state_db) as connection:
        connection.execute("UPDATE research_session SET state='PAUSED', pause_reason='stopped'")
    with pytest.raises(DridhError) as refused:
        capture(project)
    assert "open research session" in refused.value.message


def test_freshness_is_recomputed_per_revision_and_independent_of_succession(project) -> None:
    path = project.project_root / "src" / "payments.py"
    capture(project)
    original = path.read_text()
    path.write_text(original.replace("return amount", "return -amount"))
    capture(project)
    roots = {"orders": project.project_root}
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        results = {(r["evidence_id"], r["revision"]): r for r in evidence.check_freshness(connection, project, roots)}
    assert results[("EV-001", 1)]["freshness"] == "STALE" and results[("EV-001", 1)]["succession"] == "SUPERSEDED"
    assert results[("EV-001", 2)]["freshness"] == "FRESH"
    path.write_text(original)  # the source returns to revision 1's content
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        evidence.check_freshness(connection, project, roots)
    assert read(project, "EV-001", 1)["freshness"]["state"] == "FRESH"  # freshness reverts ...
    assert read(project, "EV-001", 1)["succession"] == "SUPERSEDED"  # ... succession never does
    assert read(project, "EV-001", 2)["freshness"]["state"] == "STALE"
    path.unlink()
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        evidence.check_freshness(connection, project, roots)
    assert read(project, "EV-001")["freshness"]["state"] == "STALE"


def test_backup_and_restore_keep_evidence_and_provenance(project, tmp_path: Path) -> None:
    from dridh.state.backup import backup_workspace, restore_workspace
    from dridh.workspace.layout import open_workspace

    record = capture(project, excerpts=[(4, 4)])
    archive = backup_workspace(workspace_root=project.project_root, db_path=project.state_db,
                               destination=tmp_path / "backup.zip", dridh_version="test")
    restore_workspace(backup_path=Path(archive["path"]), destination=tmp_path / "restored")
    restored = open_workspace(tmp_path / "restored")
    again = read(restored, "EV-001", with_text=True)
    assert {k: again[k] for k in ("source", "content_sha256", "excerpts", "captured_at")} == {
        k: record[k] for k in ("source", "content_sha256", "excerpts", "captured_at")}
