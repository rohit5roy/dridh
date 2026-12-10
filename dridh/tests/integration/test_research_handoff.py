"""R10: evidence views and the hand-off of accepted findings to the Ideator and Technical Designer (RESEARCH.md §10)."""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.common.protocol import handle_request
from dridh.coordinator.lifecycle import FeatureLifecycle
from dridh.research import dossier, evidence, findings, handoff, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


@pytest.fixture
def approved(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n\n\ndef retry():\n    return 3\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    run(info, sessions.start, info, question="Why do refunds post twice?", mode="codebase", actor=ACTOR)
    run(info, sessions.record_plan, "RS-001", {"questions": ["q"], "method": "m"}, ACTOR)
    a = run(info, evidence.capture_code, info, session_id="RS-001", repository="orders", root=root, path="orders/payments.py",
            lines=(1, 2), actor=ACTOR)
    b = run(info, evidence.capture_code, info, session_id="RS-001", repository="orders", root=root, path="orders/payments.py",
            lines=(5, 6), actor=ACTOR)
    for claim, ref in (("refund() takes no idempotency key.", a), ("The client retries three times.", b)):
        run(info, findings.record_finding, info, session_id="RS-001", claim=claim, classification="VERIFIED",
            evidence=[f"{ref['evidence_id']}.1"], actor=ACTOR)
    current = run(info, dossier.generate, info, session_id="RS-001", actor=ACTOR,
                  sections={"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"], "code_locations": ["x"]})
    run(info, dossier.decide, info, session_id="RS-001", decision="APPROVED", reviewer="Ada",
        expected_revision=current["revision"], expected_sha256=current["markdown_sha256"])
    return info


def bridge(info, operation: str, payload: dict, agent: str) -> dict:
    return handle_request(json.dumps({"protocol_version": 1, "request_id": str(uuid.uuid4()),
                                      "workspace_root": str(info.project_root), "operation": operation, "payload": payload,
                                      "caller": {"source": "plugin", "agent": agent, "session_id": "ses_handoff_0001"}})).model_dump()


def test_only_findings_a_person_accepts_from_an_approved_dossier_reach_the_ideator(approved) -> None:
    FeatureLifecycle(approved).create_feature("Idempotent refunds", actor="cli:person")
    with StateStore(approved.state_db, approved.workspace_id) as store:
        slug = store.read().execute("SELECT slug FROM feature").fetchone()[0]
    linked = bridge(approved, "research.handoff.link", {"feature": slug, "session_id": "RS-001"}, "dridh/coordinator")
    assert linked["ok"] and linked["data"]["dossier_revision"] == 1 and len(linked["data"]["markdown_sha256"]) == 64
    context = bridge(approved, "research.handoff.context", {"feature": slug}, "dridh/ideator")["data"]
    assert context["research"][0]["accepted_findings"] == [] and "Proposed context only" in context["rule"]
    run(approved, handoff.accept, "RS-001", ["F-001"], "Ada")
    context = bridge(approved, "research.handoff.context", {"feature": slug}, "dridh/technical-designer")["data"]
    assert [f["finding_id"] for f in context["research"][0]["accepted_findings"]] == ["F-001"]
    with pytest.raises(DridhError):
        run(approved, handoff.accept, "RS-001", ["F-009"], "Ada")


def test_the_ideator_can_read_hand_off_context_and_nothing_else_of_research(approved) -> None:
    for operation in ("research.start", "research.status", "research.evidence.get", "research.handoff.link"):
        response = bridge(approved, operation, {"session_id": "RS-001", "question": "q", "evidence_id": "EV-001"}, "dridh/ideator")
        assert not response["ok"] and "not available to dridh/ideator" in response["error"]["message"]


def test_acceptance_needs_an_approved_dossier_and_a_person(approved, monkeypatch: pytest.MonkeyPatch) -> None:
    run(approved, sessions.start, approved, question="Another", mode="codebase", actor=ACTOR, new=True)
    with pytest.raises(DridhError, match="approved dossier"):
        run(approved, handoff.accept, "RS-002", ["F-001"], "Ada")
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    with pytest.raises(DridhError, match="agent session"):
        run(approved, handoff.accept, "RS-001", ["F-001"], "Ada")


def test_the_evidence_view_and_the_dossier_graph(approved) -> None:
    with StateStore(approved.state_db, approved.workspace_id) as store:
        view = handoff.evidence_view(store.read(), approved, "RS-001")
    assert [e["cited_by"] for e in view["evidence"]] == [["F-001"], ["F-002"]]
    assert any(r["kind"] == "same_source" for r in view["evidence"][0]["relationships"])  # the same file
    assert "F001 --> EV001_1" in view["mermaid"]
    text = (approved.project_root / "docs/dridh/research/001-WHY-DO-REFUNDS-POST-TWICE/001-RESEARCH-DOSSIER.md").read_text()
    assert "## Appendix B: Evidence map" in text and "```mermaid" in text


def test_an_approved_dossier_never_creates_a_feature(approved) -> None:
    with StateStore(approved.state_db, approved.workspace_id) as store:
        assert store.read().execute("SELECT count(*) FROM feature").fetchone()[0] == 0
