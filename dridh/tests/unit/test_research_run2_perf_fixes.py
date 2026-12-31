"""Unit tests for Run 2 bugs (#10, #11), agent-count UI cleanup, and P1–P4 performance improvements."""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from dridh.approvals import chat_cards
from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import ResearchConfig
from dridh.research import bridge_ops, coverage, flow, report, review, rounds, sessions, structure, trust
from dridh.state.store import StateStore, utc_now


def _store(tmp_path: Path) -> StateStore:
    return StateStore(tmp_path / "dridh.sqlite", "ws")


def _seed_session(conn: sqlite3.Connection, session_id: str = "RS-001", n_questions: int = 7) -> None:
    now = utc_now()
    conn.execute(
        "INSERT INTO research_session (id, workspace_id, number, folder, state, kinds_json, models_json, chat, created_by, created_at, updated_at) "
        "VALUES (?, 'ws', 1, '001-test', 'RUNNING', '[\"market\"]', '{\"small\":\"m1\",\"strong\":\"m2\"}', 'ses_chat', 'human:test', ?, ?)",
        (session_id, now, now),
    )
    conn.execute(
        "INSERT INTO research_words (session_id, part, words, said_in, known, recorded_at) VALUES (?, 'question', 'Is this viable?', 'chat', 1, ?)",
        (session_id, now),
    )
    qs = [
        {
            "id": f"Q{i}",
            "text": f"Question {i}?",
            "kind": "market",
            "aspect": "size",
            "done_when": "Evidence recorded",
            "after": [],
            "needs": [{"id": "N1", "text": f"Need {i}A"}, {"id": "N2", "text": f"Need {i}B"}],
            "serves": "Goal",
        }
        for i in range(1, n_questions + 1)
    ]
    from dridh.research import plan as plan_mod

    body = {"rules": plan_mod.ROUNDS, "title": "Test", "questions": qs, "sources": [{"kind": "web", "why": "facts"}], "assumptions": [], "for_report": [], "left_out": []}
    conn.execute(
        "INSERT INTO research_plan (session_id, revision, plan_json, plan_sha256, recorded_by, recorded_at) VALUES (?, 1, ?, ?, 'agent:dridh/researcher', ?)",
        (session_id, json.dumps(body), "a" * 64, now),
    )


def test_bug10_seen_at_not_refreshed_without_session_id(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Bug #10: unstarted RUNNING tasks (opencode_session_id IS NULL) must NOT have seen_at refreshed."""
    with _store(tmp_path) as store, store.transaction() as conn:
        _seed_session(conn, n_questions=2)
        ws = SimpleNamespace(root=tmp_path, project_root=tmp_path, workspace_id="ws", state_db=tmp_path / "dridh.sqlite")
        monkeypatch.setattr(flow, "no_room", lambda _ws: "")
        monkeypatch.setattr("dridh.observability.model_choice.available", lambda _root: [])
        monkeypatch.setattr(sessions, "research_config", lambda _ws: ResearchConfig())
        monkeypatch.setattr(flow, "advance", lambda *_a, **_kw: None)

        old = (datetime.now(UTC) - timedelta(seconds=flow.SILENT_SECONDS + 30)).isoformat()
        t_zombie = flow.add(conn, "RS-001", "review", attempt=1)
        t_alive = flow.add(conn, "RS-001", "investigate", question="Q1", attempt=1)
        conn.execute("UPDATE research_task SET state='RUNNING', owner='o1', opencode_session_id=NULL, started_at=?, seen_at=? WHERE id=?", (old, old, t_zombie))
        conn.execute("UPDATE research_task SET state='RUNNING', owner='o1', opencode_session_id='ses_live', started_at=?, seen_at=? WHERE id=?", (old, old, t_alive))

        res = flow.next_tasks(conn, ws, "o1", [])
        z_row = flow.task(conn, t_zombie)
        a_row = flow.task(conn, t_alive)
        # Zombie task was NOT refreshed, so SILENT_SECONDS reclaimed it and re-dispatched it.
        assert z_row["id"] in [s["task"] for s in res["start"]] or z_row["state"] == "READY"
        assert z_row["started_at"] != old
        # Live task WAS refreshed and kept running.
        assert a_row["opencode_session_id"] == "ses_live"
        assert a_row["seen_at"] != old


def test_bug11_ir_hosts_do_not_bleed_owners(tmp_path: Path) -> None:
    """Bug #11: q4cdn.com isolates issuer paths and wire services never return an apex-domain owner."""
    braze = trust.site_of("https://s25.q4cdn.com/307167611/files/doc_news/2026/03/1/Braze-FY26.pdf")
    meta = trust.site_of("https://s21.q4cdn.com/399680738/files/doc_financials/2025/q4/META-Q4-2025.pdf")
    assert braze == "s25.q4cdn.com/307167611"
    assert meta == "s21.q4cdn.com/399680738"
    assert braze != meta

    with _store(tmp_path) as store, store.transaction() as conn:
        now = utc_now()
        conn.execute(
            "INSERT INTO research_site_fact (domain, fact, value, basis, detail, recorded_at) VALUES (?, 'owner', 'Braze', 'its own legal page', 'EV-1', ?)",
            (braze, now),
        )
        conn.execute(
            "INSERT INTO research_site_fact (domain, fact, value, basis, detail, recorded_at) VALUES ('businesswire.com', 'owner', 'Braze', 'its own legal page', 'EV-2', ?)",
            (now,),
        )
        assert trust.owner(conn, braze) == "Braze"
        assert trust.owner(conn, meta) is None
        assert trust.owner(conn, "businesswire.com") is None


def test_agent_count_ui_drops_moving_denominator() -> None:
    view = {
        "session_id": "RS-001",
        "kinds": ["market"],
        "question": "Is this viable?",
        "agents_max": 73,
        "said": [],
        "plan": {
            "revision": 1,
            "title": "Market viability",
            "questions": [{"id": "Q1", "text": "Market size?", "kind": "market", "aspect": "size", "done_when": "Source"}],
            "sources": [{"kind": "web", "why": "public data"}],
            "must_haves": [],
            "criteria": [],
            "assumptions": [],
            "for_report": [],
            "left_out": [],
        },
    }
    card = chat_cards.start_text(view, view["plan"], [], [])
    assert "73" not in card
    assert "Limits: at most 2 tries per question" in card


def test_p1_for_writer_drops_raw_excerpts_and_keeps_facts() -> None:
    body = {
        "session": {"id": "RS-001", "kinds": ["market"], "question": "Test?"},
        "questions": [{"id": "Q1", "text": "Q?", "kind": "market", "aspect": "size", "done_when": "done", "state": "proven", "tries": 1, "missing": [], "findings": 1, "answer": "Ans"}],
        "findings": [{
            "finding_id": "Q1-F1", "question": "Q1", "claim": "Price is $19/month", "proves": "", "about": "product",
            "notes": "", "claim_kind": "FACT", "classification": "VERIFIED", "reasoning": "", "why_unverified": "",
            "limitations": [], "assumptions": [], "numbers": [{"value": "19", "unit": "USD/month"}],
            "evidence": [{"evidence_id": "EV-001", "revision": 1, "excerpt_id": "EV-001.1"}],
            "proof": "first-hand", "judged": "confirmed", "needs": "",
        }],
        "evidence": [{
            "evidence_id": "EV-001", "revision": 1, "type": "WEB",
            "source": {"url": "https://example.com/pricing", "title": "Pricing", "published": "2026-01-01", "extra": "drop"},
            "captured_at": "2026-01-02T00:00:00Z", "trust": {"level": "high", "why": "official", "site": "example.com"},
            "excerpts": [{"id": "EV-001.1", "text": "x" * 2000, "locator": {"p": 1}}],
        }],
        "calculations": [{
            "calculation_id": "CAL-001", "metric": "Customers", "formula": "a / b", "engine_version": "dridh-1",
            "output": {"value": "129.03", "unit": "customer"}, "uses_assumption": True,
            "inputs": [{"name": "a", "value": 1000, "unit": "email", "rationale": "long rationale " * 20}],
        }],
        "work": {"searches": 10},
    }
    slim = report._for_writer(body)
    assert "work" not in slim
    assert "excerpts" not in slim["evidence"][0]
    assert slim["findings"][0]["sources"] == ["EV-001"]
    assert slim["calculations"][0]["inputs"] == [{"name": "a", "value": 1000, "unit": "email"}]
    assert len(json.dumps(slim)) < len(json.dumps(body)) * 0.4


def test_p1_number_hint_and_plural_unit_match() -> None:
    dossier = {
        "findings": [{"finding_id": "Q1-F1", "claim": "Cost is small", "classification": "VERIFIED", "numbers": []}],
        "calculations": [
            {"calculation_id": "CAL-001", "metric": "Max customers", "output": {"value": "129.032258", "unit": "customer"}, "inputs": []},
            {"calculation_id": "CAL-002", "metric": "Margin", "output": {"value": "76.5", "unit": "%"}, "inputs": []},
        ],
    }
    structure_data = {"estimates": []}
    # Hint points directly to CAL-002 when writer cites CAL-001 for 76.5%
    probs = report._check_numbers("test", "Margin is 76.5% [CAL-001].", ["CAL-001"], dossier, structure_data, [])
    assert probs and "CAL-002" in probs[0]
    # Plural 'customers' matches singular 'customer' in key_record
    rec = report.key_record(dossier, structure_data, {"ref": "CAL-001", "value": "129.03", "unit": "customers"})
    assert rec is not None and rec["ref"] == "CAL-001"


def test_p2_parallel_default_and_unmet_needs(tmp_path: Path) -> None:
    assert ResearchConfig().parallel == 4
    with _store(tmp_path) as store, store.transaction() as conn:
        _seed_session(conn, n_questions=1)
        assert bridge_ops._unmet_needs(conn, "RS-001", "Q1") == ["N1: Need 1A", "N2: Need 1B"]
        sessions._event(conn, "RS-001", "serves", "agent:dridh/investigator", detail={"question": "Q1", "finding": "Q1-F1", "need": "N1"})
        assert bridge_ops._unmet_needs(conn, "RS-001", "Q1") == ["N2: Need 1B"]


def test_p3_challenge_splits_in_parallel_as_one_round(tmp_path: Path) -> None:
    with _store(tmp_path) as store, store.transaction() as conn:
        _seed_session(conn, n_questions=7)
        now = utc_now()
        t_whole = flow.add(conn, "RS-001", "review", question="", attempt=1)
        conn.execute("UPDATE research_task SET state='DONE', started_at=?, ended_at=? WHERE id=?", (now, now, t_whole))
        for i in range(1, 8):
            conn.execute(
                "INSERT INTO research_concern (session_id, place, what, why, task_id, recorded_at) VALUES ('RS-001', ?, ?, 'needed', ?, ?)",
                (f"Q{i}", f"Check {i}", t_whole, now),
            )
        rounds._finish(conn, SimpleNamespace(), "RS-001")
        open_ch = flow.tasks(conn, "RS-001", role="challenge")
        assert [t["question"] for t in open_ch] == ["Q1+Q2+Q3", "Q4+Q5+Q6", "Q7"]
        assert all(t["attempt"] == 1 for t in open_ch)


def test_p3_final_review_refuses_new_for_report_question(tmp_path: Path) -> None:
    with _store(tmp_path) as store, store.transaction() as conn:
        _seed_session(conn, n_questions=1)
        now = utc_now()
        for att in (1, 2):
            tw = flow.add(conn, "RS-001", "write", attempt=att)
            conn.execute("UPDATE research_task SET state='DONE', started_at=?, ended_at=? WHERE id=?", (now, now, tw))
        tr = flow.add(conn, "RS-001", "review-report", attempt=2)
        conn.execute(
            "INSERT INTO research_report (session_id, revision, records_sha256, records_json, synthesis_json, relative_path, markdown_sha256, written_by, generated_at) "
            "VALUES ('RS-001', 1, ?, '{}', '{}', 'p.md', ?, 'agent', ?)",
            ("a" * 64, "b" * 64, now),
        )
        with pytest.raises(DridhError) as exc:
            review.record_report(
                conn,
                flow.task(conn, tr),
                {
                    "understood": {"asked": "a", "why": "b", "found": "c", "do": "d"},
                    "concerns": [{"place": "report", "what": "Missing stat", "why": "need", "needs": "evidence"}],
                },
            )
        assert "no rewrite remains" in str(exc.value.details)


def test_p4_quadrant_positions_word_boundary_trim(tmp_path: Path) -> None:
    with _store(tmp_path) as store, store.transaction() as conn:
        _seed_session(conn, n_questions=1)
        now = utc_now()
        conn.execute(
            "INSERT INTO research_finding (session_id, id, question, claim, proves, about, claim_kind, classification, recorded_by, recorded_at) "
            "VALUES ('RS-001', 'Q1-F1', 'Q1', 'Finding one', 'p', 'product', 'FACT', 'VERIFIED', 'agent', ?)",
            (now,),
        )
        structure.positions(
            conn,
            "RS-001",
            {
                "title": "Ranked differentiation opportunities strength of evidence vs complexity",
                "x": {"name": "Implementation complexity", "low": "low config copy docs templates", "high": "high workflow engine multi-provider orchestration"},
                "y": {"name": "Evidence strength", "low": "weak or vendor-asserted only", "high": "recurring across independent users and providers"},
                "quadrants": ["Quick wins strong pain, low complexity", "Big bets strong pain, high complexity required"],
                "items": [{"name": "A", "x": 0.2, "y": 0.8, "findings": ["Q1-F1"]}, {"name": "B", "x": 0.7, "y": 0.6, "findings": ["Q1-F1"]}],
            },
            "agent:dridh/investigator",
        )
        data = structure.charts_of(conn, "RS-001")["positions"]
        assert data["x"]["high"] == "high workflow engine multi-provider"
        assert data["quadrants"][1] == "Big bets strong pain, high complexity"
        assert coverage.prepare is not None
