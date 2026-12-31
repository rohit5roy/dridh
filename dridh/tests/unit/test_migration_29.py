"""28 → 29: research starts anew, feature work stays, and settings that no longer exist are taken out of dridh.yaml.

``workspace-v28.zip`` is a real backup made by Dridh 0.23.0: a feature with approved documents, a plan and a run, six researches (one approved and linked to the
feature, one with a report), and the limits in its settings."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
import yaml
from research_driver import running

from dridh.state.backup import restore_workspace
from dridh.state.store import STATE_SCHEMA_VERSION, StateStore, schema_version
from dridh.workspace.layout import init_workspace, open_workspace

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "state" / "workspace-v28.zip"
KEPT = ("feature", "human_decision", "system_decision", "review", "document_revision", "story", "execution_run", "execution_attempt", "ledger_event", "audit_event")


@pytest.fixture
def old(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("XDG_DATA_HOME", "XDG_CACHE_HOME", "OPENCODE_CONFIG_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name.lower()))
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    root = tmp_path / "orders"
    restore_workspace(backup_path=FIXTURE, destination=root)
    return root


def tables(db: Path) -> dict[str, int]:
    with sqlite3.connect(db) as connection:
        names = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {name: connection.execute(f'SELECT count(*) FROM "{name}"').fetchone()[0] for name in names if not name.startswith("sqlite_")}


def test_feature_work_is_kept_and_research_starts_anew(old: Path, tmp_path: Path) -> None:
    db = old / ".opencode" / "dridh" / "state" / "dridh.sqlite"
    before = tables(db)
    assert schema_version(db) == 28 and before["research_session"] == 6 and before["research_feature_link"] == 1 and before["feature"] == 1
    info = open_workspace(old)
    with StateStore(info.state_db, info.workspace_id) as store:
        assert store.read().execute("PRAGMA foreign_key_check").fetchall() == []
    after = tables(db)
    assert schema_version(db) == STATE_SCHEMA_VERSION
    present = [name for name in KEPT if name in before]
    assert len(present) >= 5 and all(after[name] >= before[name] for name in present) and after["feature"] == 1
    assert not any(count for name, count in after.items() if name.startswith("research_"))

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert {n for n in after if n.startswith("research_")} == {n for n in tables(fresh.state_db) if n.startswith("research_")}


def test_limits_are_taken_out_of_the_settings_once_and_everything_else_stays(old: Path) -> None:
    path = old / ".opencode" / "dridh" / "dridh.yaml"
    before = yaml.safe_load(path.read_text())
    assert before["research"]["budget"] and before["workflow"]["automation"]["budgets"]
    from dridh.config.dridh_yaml import load_config

    load_config(path)
    after = yaml.safe_load(path.read_text())
    assert "budget" not in str(after) and "qualification" not in after["workflow"]["automation"]
    assert after["workflow"]["automation"]["mode"] == before["workflow"]["automation"]["mode"] and after["execution"] == before["execution"]
    kept = [p for p in path.parent.iterdir() if p.name.startswith("dridh.yaml") and p.name.endswith(".bak")]
    assert len(kept) == 1 and yaml.safe_load(kept[0].read_text()) == before


def test_old_research_files_stay_as_they_are_beside_a_new_research(old: Path) -> None:
    import subprocess

    said = old / "docs" / "dridh" / "research" / "001-WHY-DO-REFUNDS-POST-TWICE" / "001-RESEARCH-DOSSIER.md"
    said.parent.mkdir(parents=True)
    said.write_text("# An old dossier\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(old)], check=True)
    (old / "orders").mkdir()
    (old / "orders" / "queue.py").write_text("jobs = []\n")
    for args in (["add", "orders"], ["-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "first"]):
        subprocess.run(["git", "-C", str(old), *args], check=True)
    running(open_workspace(old))
    assert said.read_text() == "# An old dossier\n"
    folders = sorted(p.name for p in said.parent.parent.iterdir())
    assert len(folders) == 2 and len({name[:3] for name in folders}) == 2  # the next number, never the same one twice
