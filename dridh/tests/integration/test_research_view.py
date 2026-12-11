"""The research view both panels render (RESEARCH-GAPS.md items 6, 11, 12, 13): one payload, built by Dridh, with the
one next action, progress by sub-question, findings with their excerpts, and a stamp for change detection."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import brief, view
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

BRIEF = {"title": "What refund subtracts", "restated": "Find what refund subtracts.",
         "questions": ["What is subtracted?", "Where does the value come from?"],
         "sources": [{"kind": "code", "why": "the code is here"}], "deliverables": ["the answer"], "method": "Read it."}


@pytest.fixture(autouse=True)
def wait_for_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "wait")


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    fee = 2\n    return amount - fee\n")
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "first"]):
        subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                       check=True, capture_output=True)
    info, _ = init_workspace(root, mode="existing")
    return info


def call(info, operation: str, payload: dict | None = None) -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": {**(payload or {}), "observation": {"state": "unset"}},
               "caller": {"source": "plugin", "agent": "dridh/researcher", "session_id": "ses_researcher_0001"}}
    response = handle_request(json.dumps(request)).model_dump()
    assert response["ok"], response
    return response["data"]


def shown(info, session: str) -> dict:
    with StateStore(info.state_db, info.workspace_id) as store:
        return view.build(store.read(), info, session)


def test_the_view_asks_for_the_brief_then_shows_progress_and_findings(project) -> None:
    session = call(project, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})["session_id"]
    first = shown(project, session)
    assert first["state"] == "BRIEFING" and first["needs_you"] == [] and first["stage"] == "proposing the brief"
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    waiting = shown(project, session)
    assert waiting["next_action"]["verb"] == "agree" and waiting["next_action"]["args"][:3] == ["research", "agree", session]
    assert waiting["title"] == "What refund subtracts" and waiting["now"].startswith("Waiting for you")
    assert [p["state"] for p in waiting["progress"]] == ["not started", "not started"]
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, session, "AGREED", actor="human:test", source="TEST")
    captured = call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "lines": [1, 3],
                                                       "excerpts": [[2, 2]]})
    call(project, "research.finding.record", {"session_id": session, "claim": "refund subtracts a fee of 2.",
                                              "classification": "VERIFIED", "evidence": [f"{captured['evidence_id']}.1"],
                                              "question": "Q1"})
    running = shown(project, session)
    assert running["needs_you"] == [] and running["next_action"] is None
    assert [(p["id"], p["state"], p["findings"]) for p in running["progress"]] == [("Q1", "answered", 1), ("Q2", "not started", 0)]
    finding = running["findings"][0]["findings"][0]
    assert finding["sure"] == "the source says this" and "fee = 2" in finding["cited"][0]["text"]
    assert running["sources"][0]["title"].startswith("orders/payments.py lines 1-3")
    assert any("Recorded finding F-001 for Q1" in a["text"] for a in running["activity"])
    assert {b["name"] for b in running["budget"]} >= {"operations", "captures"}


def test_the_stamp_changes_when_research_changes(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["session_id"]
    before = shown(project, session)["stamp"]
    assert shown(project, session)["stamp"] == before  # reading changes nothing
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    assert shown(project, session)["stamp"] != before


def test_both_panels_get_the_same_view_from_the_command(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    out = subprocess.run([sys.executable, "-m", "dridh", "ui", "research-view", session, "--workspace", str(project.project_root)],
                         capture_output=True, text=True, env=env, timeout=120)
    assert out.returncode == 0, out.stderr
    data = json.loads(out.stdout)
    assert data["next_action"]["label"] == "Start research" and data["brief"]["questions"][0]["id"] == "Q1"
    stamp = subprocess.run([sys.executable, "-m", "dridh", "ui", "stamp", "--workspace", str(project.project_root)],
                           capture_output=True, text=True, env=env, timeout=120)
    assert stamp.returncode == 0 and json.loads(stamp.stdout)["stamp"] == data["stamp"]


def test_a_page_captured_again_is_one_source_at_its_latest_revision() -> None:
    from dridh.research.view import _latest_sources

    records = {"EV-001@1": {"evidence_id": "EV-001", "captured_at": "2026-01-01T10:00"},
               "EV-001@2": {"evidence_id": "EV-001", "captured_at": "2026-01-01T11:00"},
               "EV-002@1": {"evidence_id": "EV-002", "captured_at": "2026-01-01T10:30"}}
    shown = _latest_sources(records)
    assert [(s["evidence_id"], s["revision"], s["revisions"]) for s in shown] == [("EV-001", 2, 2), ("EV-002", 1, 1)]
