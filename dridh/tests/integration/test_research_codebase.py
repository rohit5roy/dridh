"""R7: codebase and problem-investigation research with Code Reacher call paths and Git history, all producing R1
evidence (RESEARCH.md §4, §12)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dridh.code_reacher.embeddings import HashingEmbedder
from dridh.code_reacher.indexer import CodeIndexer
from dridh.common.errors import DridhError
from dridh.research import codebase, dossier, evidence, findings, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"
HANDLER = '''from orders.payments import refund


def on_webhook(event):
    return refund(event["order"], event["amount"])
'''
PAYMENTS = '''def refund(order_id, amount):
    record(order_id, amount)
    return amount


def record(order_id, amount):
    return (order_id, amount)
'''


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "__init__.py").write_text("")
    (root / "orders" / "payments.py").write_text(PAYMENTS)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "Add refunds")
    (root / "orders" / "webhooks.py").write_text(HANDLER)
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "Refund from the payment webhook (retries on timeout)")
    info, _ = init_workspace(root, mode="existing")
    monkeypatch.setattr("dridh.code_reacher.search.default_provider", lambda: HashingEmbedder())
    CodeIndexer(info, provider=HashingEmbedder()).index()
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Why do refunds post twice?", mode="problem", actor=ACTOR)
    return info


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


def test_a_call_path_is_captured_hop_by_hop_as_code_evidence(project) -> None:
    result = run(project, codebase.call_paths, project, session_id="RS-001", symbol="refund", direction="both", depth=2,
                 repository="orders", root=project.project_root, actor=ACTOR)
    names = {(c["side"], c["qualified_name"].split(".")[-1]) for c in result["captured"]}
    assert ("root", "refund") in names and ("callers", "on_webhook") in names and ("callees", "record") in names
    for hop in result["captured"]:
        record = run(project, evidence.get, project, hop["evidence_id"], with_text=True)
        assert record["source"]["path"] == hop["path"] and record["source"]["commit"] == git(project.project_root, "rev-parse", "HEAD")
        assert record["excerpts"][0]["text"].lstrip().startswith("def ")


def test_git_history_is_searched_and_each_commit_captured(project) -> None:
    by_text = run(project, codebase.history, project, session_id="RS-001", repository="orders", root=project.project_root,
                  text="retries", actor=ACTOR)
    assert [c["subject"] for c in by_text["captured"]] == ["Refund from the payment webhook (retries on timeout)"]
    record = run(project, evidence.get, project, by_text["captured"][0]["evidence_id"], with_text=True)
    assert record["source"]["kind"] == "commit" and len(record["source"]["commit"]) == 40
    assert "orders/webhooks.py" in record["text"]
    by_change = run(project, codebase.history, project, session_id="RS-001", repository="orders", root=project.project_root,
                    change="record(order_id", actor=ACTOR)
    assert [c["subject"] for c in by_change["captured"]] == ["Add refunds"]
    by_path = run(project, codebase.history, project, session_id="RS-001", repository="orders", root=project.project_root,
                  path="orders/webhooks.py", actor=ACTOR)
    assert by_path["captured"][0]["evidence_id"] == by_text["captured"][0]["evidence_id"]  # the same commit, once
    with pytest.raises(DridhError):
        run(project, codebase.history, project, session_id="RS-001", repository="orders", root=project.project_root,
            path="../elsewhere", actor=ACTOR)
    fresh = run(project, evidence.check_freshness, project, {"orders": project.project_root})
    assert {r["freshness"] for r in fresh if r["evidence_id"] == by_text["captured"][0]["evidence_id"]} == {"FRESH"}


def test_a_commit_and_the_lines_it_introduced_are_one_change(project) -> None:
    commit = run(project, codebase.history, project, session_id="RS-001", repository="orders", root=project.project_root,
                 text="retries", actor=ACTOR)["captured"][0]["ref"]
    handler = run(project, evidence.capture_code, project, session_id="RS-001", repository="orders",
                  root=project.project_root, path="orders/webhooks.py", lines=(4, 5), excerpts=[(5, 5)], actor=ACTOR)
    with pytest.raises(DridhError) as refused:
        run(project, findings.record_finding, project, session_id="RS-001", claim="The webhook refunds on every delivery.",
            classification="CORROBORATED", evidence=[commit, f"{handler['evidence_id']}.1"], claim_kind="BEHAVIOUR", actor=ACTOR)
    assert "same_change" in " ".join(refused.value.details)


def test_a_problem_investigation_dossier_needs_its_mode_sections(project) -> None:
    path = run(project, codebase.call_paths, project, session_id="RS-001", symbol="refund", direction="callers", depth=1,
               repository="orders", root=project.project_root, actor=ACTOR)
    caller = next(c for c in path["captured"] if c["side"] == "callers")
    run(project, sessions.record_plan, "RS-001", {"questions": ["What calls refund()?"], "method": "call graph"}, ACTOR)
    run(project, findings.record_finding, project, session_id="RS-001", claim="The payment webhook calls refund().",
        classification="VERIFIED", evidence=[caller["ref"]], question="What calls refund()?", actor=ACTOR)
    common = {"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"]}
    with pytest.raises(DridhError) as missing:
        run(project, dossier.generate, project, session_id="RS-001", sections=common, actor=ACTOR)
    assert "the verified cause section is missing" in missing.value.details
    result = run(project, dossier.generate, project, session_id="RS-001", actor=ACTOR, sections={
        **common, "symptoms": ["Refunds post twice"], "hypotheses": ["The webhook is retried"],
        "observations": ["on_webhook calls refund() directly"], "verified_cause": "Unconfirmed: retries not observed"})
    text = (project.project_root / result["path"]).read_text()
    assert "## Verified cause" in text and "orders/webhooks.py" in text and "at commit " in text  # location and revision shown
