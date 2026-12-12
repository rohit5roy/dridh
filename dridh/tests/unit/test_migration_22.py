"""21 → 22 (schema of Dridh 0.13.0 → this one): research sessions gain BRIEFING, evidence MCP and BROWSER, discovery
records their diagnostics, and new tables hold briefs, finding tags and links, estimates, source tiers and reports.

A schema-21 database is made from a new one by putting back the 0.13.0 definitions of the changed tables (with rows in
them) and removing the new tables, so the test runs the real step on real rows."""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from dridh.research import sessions
from dridh.research.schema import RESEARCH_STATEMENTS
from dridh.state.store import STATE_SCHEMA_VERSION, StateStore, schema_version
from dridh.workspace.layout import init_workspace

NEW_TABLES = ("research_brief", "research_brief_decision", "research_finding_tag", "research_finding_link",
              "research_estimate", "research_source_tier", "research_report", "research_decision_report",
              "research_chart_record")


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))


def as_0_13(statement: str) -> str:
    """The 0.13.0 (schema 21) text of a changed table's statement."""
    return (statement.replace("'BRIEFING',", "").replace(",'MCP','BROWSER'", "")
            .replace("      diagnostics_json TEXT NOT NULL DEFAULT '{}',\n", ""))


def make_schema_21(db: Path) -> None:
    with sqlite3.connect(db) as connection:
        connection.execute("PRAGMA foreign_keys = OFF")
        for table in NEW_TABLES:
            connection.execute(f"DROP TABLE {table}")
        for table in ("research_session", "research_evidence_revision", "research_discovery"):
            connection.execute(f"CREATE TABLE {table}_old AS SELECT * FROM {table}")
            columns = [c for c in (r[1] for r in connection.execute(f'PRAGMA table_info("{table}")')) if c != "diagnostics_json"]
            connection.execute(f"DROP TABLE {table}")
            for statement in RESEARCH_STATEMENTS:
                if f"TABLE IF NOT EXISTS {table} (" in statement or f" ON {table} " in statement:
                    connection.execute(as_0_13(statement))
            connection.execute(f"INSERT INTO {table} ({', '.join(columns)}) SELECT {', '.join(columns)} FROM {table}_old")
            connection.execute(f"DROP TABLE {table}_old")
        connection.execute("ALTER TABLE research_execution DROP COLUMN first_operation_at")  # added in 23
        connection.execute("UPDATE meta SET value='21' WHERE key='schema_version'")
        sql = connection.execute("SELECT sql FROM sqlite_master WHERE name='research_session'").fetchone()[0]
        assert "BRIEFING" not in sql


def schema(db: Path) -> dict[str, str]:
    with sqlite3.connect(db) as connection:
        return {name: sql for name, sql in connection.execute(
            "SELECT name, sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name <> 'schema_migration'")}


def test_a_0_13_database_upgrades_keeping_every_research_row(tmp_path: Path) -> None:
    root = tmp_path / "proj"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Why do refunds post twice?", mode="problem", actor="human:test")
        connection.execute("INSERT INTO research_discovery (session_id, id, query, provider, results_json, fallback_used, "
                           "searched_by, searched_at) VALUES ('RS-001', 'D-001', 'q', 'searxng', '[]', 0, 'agent:x', '2026-12-01')")
    make_schema_21(info.state_db)
    assert schema_version(info.state_db) == 21

    with StateStore(info.state_db, info.workspace_id) as store:  # opening it upgrades it
        connection = store.read()
        assert connection.execute("SELECT question FROM research_session WHERE id='RS-001'").fetchone()[0] == "Why do refunds post twice?"
        assert connection.execute("SELECT diagnostics_json FROM research_discovery WHERE id='D-001'").fetchone()[0] == "{}"
        names = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert set(NEW_TABLES) <= names
    assert schema_version(info.state_db) == STATE_SCHEMA_VERSION  # through 22 to the current one

    fresh_root = tmp_path / "fresh"
    fresh_root.mkdir()
    fresh, _ = init_workspace(fresh_root, mode="new")
    with StateStore(fresh.state_db, fresh.workspace_id):
        pass
    assert schema(info.state_db) == schema(fresh.state_db)  # the upgraded schema is exactly a new workspace's

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE research_session SET state='BRIEFING' WHERE id='RS-001'")  # the new state is allowed
