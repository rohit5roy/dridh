"""R5: the Research Dossier, the document tree's Research group and human decisions (RESEARCH.md §8, §9; §14)."""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.research import dossier, evidence, findings, sessions
from dridh.state.store import StateStore
from dridh.ui.documents import document_tree, render_tree
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"
SECTIONS = {"brief": "Why do refunds post twice?", "method": "Read the payment code at HEAD.",
            "analysis": "refund() has no idempotency key.", "conclusions": ["Add an idempotency key."],
            "code_locations": ["orders/payments.py lines 1-2"]}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


def researched(info) -> None:
    run(info, sessions.start, info, question="Why do refunds post twice?", mode="codebase", actor=ACTOR)
    run(info, sessions.record_plan, "RS-001", {"questions": ["Is refund() idempotent?"], "method": "read the code"}, ACTOR)
    record = run(info, evidence.capture_code, info, session_id="RS-001", repository="orders", root=info.project_root,
                 path="orders/payments.py", actor=ACTOR)
    run(info, findings.record_finding, info, session_id="RS-001", claim="refund() takes no idempotency key.",
        classification="VERIFIED", evidence=[f"{record['evidence_id']}.1"], question="Is refund() idempotent?", actor=ACTOR)


def generate(info, sections=SECTIONS):
    return run(info, dossier.generate, info, session_id="RS-001", sections=sections, actor=ACTOR,
               model={"model": "test-model", "provider": "test"})


def decide(info, decision: str, **kwargs):
    return run(info, dossier.decide, info, session_id="RS-001", decision=decision, reviewer="Ada", **kwargs)


def test_a_dossier_is_generated_written_registered_and_in_review(project) -> None:
    researched(project)
    result = generate(project)
    path = project.project_root / "docs/dridh/research/001-WHY-DO-REFUNDS-POST-TWICE/001-RESEARCH-DOSSIER.md"
    assert result["path"] == path.relative_to(project.project_root).as_posix() and result["status"] == "IN_REVIEW"
    text = path.read_text()
    assert "## Findings in detail" in text and "### F-001: " in text and "**Confidence:** Verified" in text
    assert "## Appendix D: Reproducibility" in text
    story = ["## At a glance", "## 1. The problem", "## 2. What we set out to achieve", "## 3. What we looked for",
             "## 4. Where we looked: the sources of truth", "## 5. What we found", "## 6. How we reached the answer",
             "## 7. The answer", "## 8. What we recommend", "## 9. How sure we are, and what we do not know",
             "## 10. How the research was done", "## Findings in detail", "## Appendix A: Evidence register"]
    assert [text.index(h) for h in story] == sorted(text.index(h) for h in story)  # told in this order
    assert "pie title Findings by confidence" in text and "flowchart LR" in text
    assert "| `orders/payments.py` lines 1–2 | Source code | Committed code" in text  # the sources of truth, in words
    assert "test-model via test" in text and "Mechanical validation proves what Dridh can check" in text
    data = json.loads(path.with_suffix(".json").read_text())
    assert data["standards_version"] == dossier.STANDARDS_VERSION and data["reproducibility"]["plan_revision"] == 1
    with sqlite3.connect(project.state_db) as connection:
        kind = connection.execute("SELECT document_type FROM document WHERE relative_path=?", (result["path"],)).fetchone()[0]
    assert kind == "research_dossier"
    assert run(project, sessions.get, "RS-001")["state"] == "IN_REVIEW"


def test_the_same_json_gives_byte_identical_markdown(project) -> None:
    researched(project)
    generate(project)
    data = json.loads((project.project_root / "docs/dridh/research/001-WHY-DO-REFUNDS-POST-TWICE/001-RESEARCH-DOSSIER.json").read_text())
    assert dossier.render(data) == dossier.render(json.loads(json.dumps(data))) == (
        project.project_root / "docs/dridh/research/001-WHY-DO-REFUNDS-POST-TWICE/001-RESEARCH-DOSSIER.md").read_text()


def test_no_dossier_without_passing_validation_required_sections_or_from_a_paused_session(project) -> None:
    run(project, sessions.start, project, question="Q", mode="codebase", actor=ACTOR)
    with pytest.raises(DridhError, match="mechanical validation"):
        generate(project)  # no findings
    researched_more = project
    record = run(researched_more, evidence.capture_code, project, session_id="RS-001", repository="orders",
                 root=project.project_root, path="orders/payments.py", actor=ACTOR)
    run(project, findings.record_finding, project, session_id="RS-001", claim="x", classification="VERIFIED",
        evidence=[f"{record['evidence_id']}.1"], actor=ACTOR)
    with pytest.raises(DridhError) as missing:
        generate(project, {k: v for k, v in SECTIONS.items() if k != "code_locations"})
    assert "the code locations section is missing" in missing.value.details
    run(project, sessions.stop, "RS-001", "cli:person")
    with pytest.raises(DridhError, match="only from an open session"):
        generate(project)


def test_approval_is_bound_to_the_revision_and_its_hash(project) -> None:
    researched(project)
    current = generate(project)
    with pytest.raises(DridhError, match="another dossier revision"):
        decide(project, "APPROVED", expected_revision=current["revision"], expected_sha256="0" * 12)
    with pytest.raises(DridhError, match="another dossier revision"):
        decide(project, "APPROVED", expected_revision=current["revision"] + 1, expected_sha256=current["markdown_sha256"])
    result = decide(project, "APPROVED", expected_revision=current["revision"], expected_sha256=current["markdown_sha256"])
    assert result["status"] == "APPROVED" and result["session_state"] == "APPROVED"
    with sqlite3.connect(project.state_db) as connection:
        row = connection.execute("SELECT decision_type, subject_kind, subject_id, content_sha256, actor_type FROM human_decision").fetchone()
    assert row == ("RESEARCH_DECISION", "RESEARCH_DOSSIER", "RS-001", current["markdown_sha256"], "HUMAN")
    with pytest.raises(DridhError):  # an approved revision never changes, and nothing is in review any more
        decide(project, "REJECTED", reason="no")


def test_a_file_edited_outside_dridh_cannot_be_decided_on(project) -> None:
    researched(project)
    current = generate(project)
    path = project.project_root / current["path"]
    path.write_text(path.read_text() + "\nAn edit.\n")
    with pytest.raises(DridhError, match="changed outside Dridh"):
        decide(project, "APPROVED")


def test_request_changes_reopens_and_the_next_dossier_is_a_new_revision_needing_its_own_decision(project) -> None:
    researched(project)
    first = generate(project)
    with pytest.raises(DridhError, match="needs a reason"):
        decide(project, "CHANGES_REQUESTED")
    decide(project, "CHANGES_REQUESTED", reason="Check the webhook retry too.")
    assert run(project, sessions.get, "RS-001")["state"] == "OPEN"
    second = generate(project, {**SECTIONS, "analysis": "refund() and the webhook both lack idempotency."})
    assert second["revision"] == 2 and second["status"] == "IN_REVIEW"
    revisions = run(project, dossier.dossier_revisions, "RS-001")
    assert revisions[0]["status"] == "CHANGES_REQUESTED" and revisions[0]["markdown_sha256"] == first["markdown_sha256"]


def test_decisions_are_refused_to_agents(project, monkeypatch: pytest.MonkeyPatch) -> None:
    researched(project)
    generate(project)
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    with pytest.raises(DridhError, match="agent session"):
        decide(project, "APPROVED")


@pytest.mark.parametrize("command", ["approve", "reject", "request-changes"])
def test_the_cli_needs_an_interactive_terminal_and_records_nothing_otherwise(project, command: str) -> None:
    researched(project)
    generate(project)
    dridh = Path(sys.executable).with_name("dridh")
    args = [str(dridh), "research", command, "RS-001", "--reviewer", "Ada", "--project", str(project.project_root), "--json"]
    if command != "approve":
        args += ["--reason", "because"]
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    result = subprocess.run(args, capture_output=True, text=True, timeout=60, env=env, stdin=subprocess.DEVNULL)
    assert result.returncode != 0 and "interactive terminal" in result.stdout + result.stderr
    agent = subprocess.run(args, capture_output=True, text=True, timeout=60, env={**env, "DRIDH_AGENT_SESSION": "1"})
    assert agent.returncode != 0 and "agent" in (agent.stdout + agent.stderr).lower()
    with sqlite3.connect(project.state_db) as connection:
        assert connection.execute("SELECT count(*) FROM human_decision").fetchone()[0] == 0


def test_the_research_group_shows_document_status_including_stale(project) -> None:
    researched(project)
    generate(project)
    group = document_tree(project)["research"][0]
    assert group["session_id"] == "RS-001" and group["counts"] == {"in_review": 1, "recorded": 1} and group["activity"] == "IN_REVIEW"
    (project.project_root / "orders" / "payments.py").write_text("def refund(order_id, amount, key):\n    return amount\n")
    run(project, evidence.check_freshness, project, {"orders": project.project_root})
    group = document_tree(project)["research"][0]
    assert group["counts"] == {"evidence_stale": 1, "recorded": 1} and group["dossier"]["stale"]
    assert "001-WHY-DO-REFUNDS-POST-TWICE/" in render_tree(document_tree(project))
    assert all(not p.startswith("docs/dridh/research") for p in json.dumps(document_tree(project)["other"]).split('"') if p)


def test_an_upgraded_workspace_records_research_decisions(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.unit.test_migrations import restore_fixture

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    info = restore_fixture(tmp_path)
    with sqlite3.connect(info.state_db) as connection:
        before = connection.execute("SELECT count(*) FROM human_decision").fetchone()[0]
    with StateStore(info.state_db, info.workspace_id) as store:  # 20 → 21 rebuilds human_decision
        connection = store.read()
        assert connection.execute("SELECT count(*) FROM human_decision").fetchone()[0] == before > 0
        assert "RESEARCH_DECISION" in connection.execute("SELECT sql FROM sqlite_master WHERE name='human_decision'").fetchone()[0]
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    with sqlite3.connect(info.state_db) as raw, pytest.raises(sqlite3.DatabaseError, match="immutable"):
        raw.execute("DELETE FROM human_decision")


def test_a_new_session_reusing_evidence_keeps_its_original_provenance_and_rechecks_freshness(project) -> None:
    """§3: a new question opens a new session; evidence captured earlier is cited with its original session, capture
    time and hash, and its freshness is checked again when the new dossier is built."""
    researched(project)
    first = run(project, evidence.get, project, "EV-001", 1)
    run(project, sessions.start, project, question="Do partial refunds post twice?", mode="codebase", actor=ACTOR, new=True)
    run(project, sessions.record_plan, "RS-002", {"questions": ["Partial refunds?"], "method": "reuse RS-001's capture"}, ACTOR)
    run(project, findings.record_finding, project, session_id="RS-002", claim="refund() treats a partial amount the same way.",
        classification="VERIFIED", evidence=["EV-001.1"], actor=ACTOR)
    (project.project_root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return -amount\n")
    git(project.project_root, "commit", "-qam", "changed")
    result = run(project, dossier.generate, project, session_id="RS-002", sections=SECTIONS, actor=ACTOR)
    card = json.loads((project.project_root / result["path"]).with_suffix(".json").read_text())
    (item,) = card["evidence"]
    assert item["captured_in"] == "RS-001" and item["reused"] is True
    assert item["captured_at"] == first["captured_at"] and item["content_sha256"] == first["content_sha256"]
    assert item["freshness"] == "STALE"  # re-checked now, not copied from the first session


def test_text_fields_given_as_one_string_and_code_locations_as_records_render_as_words(project) -> None:
    """Seen with a real model: a limitation given as one string came out one character per line, code locations came
    out as Python dictionaries, and two excerpts of one capture drew the same graph edge twice."""
    run(project, sessions.start, project, question="Why do refunds post twice?", mode="codebase", actor=ACTOR)
    record = run(project, evidence.capture_code, project, session_id="RS-001", repository="orders", root=project.project_root,
                 path="orders/payments.py", excerpts=[(1, 1), (2, 2)], actor=ACTOR)
    found = run(project, findings.record_finding, project, session_id="RS-001", claim="refund() returns the amount.",
                classification="VERIFIED", evidence=[f"{record['evidence_id']}.1", f"{record['evidence_id']}.2"],
                limitations="Only HEAD was read.", assumptions="Single currency.", actor=ACTOR)
    assert found["limitations"] == ["Only HEAD was read."] and found["assumptions"] == ["Single currency."]
    result = generate(project, {**SECTIONS, "limitations": "No production data was available.",
                                "code_locations": [{"path": "orders/payments.py", "lines": [1, 2], "description": "refund()"}]})
    text = (project.project_root / result["path"]).read_text()
    assert "- No production data was available." in text and "- F-001: Only HEAD was read." in text
    assert "- `orders/payments.py` lines 1-2: refund()" in text and "{'path'" not in text
    assert text.count('F001 --> EV001_1["orders/payments.py"]') == 1


def test_stale_evidence_blocks_approval_but_not_request_changes_or_reject(project) -> None:
    researched(project)
    generate(project)
    (project.project_root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return -amount\n")
    git(project.project_root, "commit", "-qam", "changed after the research")
    with pytest.raises(DridhError, match="Approval is blocked while cited evidence is stale"):
        decide(project, "APPROVED")
    assert run(project, sessions.get, "RS-001")["state"] == "IN_REVIEW"  # nothing recorded
    status = run(project, sessions.status, "RS-001")
    assert status["warnings"][0].startswith("Evidence changed since capture")
    decide(project, "CHANGES_REQUESTED", reason="Re-capture the changed refund code")
    assert run(project, sessions.get, "RS-001")["state"] == "OPEN"


def test_the_cli_refuses_a_stale_approval_before_asking_for_a_confirmation(project, monkeypatch) -> None:
    researched(project)
    generate(project)
    (project.project_root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return -amount\n")
    git(project.project_root, "commit", "-qam", "changed after the research")
    monkeypatch.delenv("DRIDH_AGENT_SESSION", raising=False)
    dridh = Path(sys.executable).with_name("dridh")
    result = subprocess.run([str(dridh), "research", "approve", "RS-001", "--reviewer", "Ada", "--project", str(project.project_root)],
                            capture_output=True, text=True, timeout=60, input="")
    assert result.returncode != 0 and "stale" in (result.stdout + result.stderr) and "Type exactly" not in result.stderr


def test_an_unverified_finding_does_not_resolve_its_question(project) -> None:
    run(project, sessions.start, project, question="Why do refunds post twice?", mode="codebase", actor=ACTOR)
    run(project, sessions.record_plan, "RS-001", {"questions": ["Is refund() idempotent?"], "method": "read"}, ACTOR)
    record = run(project, evidence.capture_code, project, session_id="RS-001", repository="orders", root=project.project_root,
                 path="orders/payments.py", actor=ACTOR)
    run(project, findings.record_finding, project, session_id="RS-001", claim="Idempotency is not documented anywhere.",
        classification="UNVERIFIED", evidence=[], why_unverified="No design document was available.",
        question="Is refund() idempotent?", actor=ACTOR)
    assert run(project, sessions.status, "RS-001")["counts"]["open_questions"] == 1
    run(project, findings.record_finding, project, session_id="RS-001", claim="refund() takes no idempotency key.",
        classification="VERIFIED", evidence=[f"{record['evidence_id']}.1"], question="Is refund() idempotent?", actor=ACTOR)
    status = run(project, sessions.status, "RS-001", project)
    assert status["counts"]["open_questions"] == 0 and status["summary"][:3] == [
        "2 findings · 1 verified", "Validation passing", "1 question resolved · 0 outstanding"]
    assert status["warnings"] == ["1 unverified finding"]


def test_the_terminal_reader_gets_the_dossier_with_its_diagrams_drawn_as_text(project) -> None:
    """From the UX review: the terminal reader showed Mermaid source (```mermaid, flowchart LR, P --> Q1) for the
    dossier's diagrams. Like a feature document, the reader's text now has each drawable diagram drawn."""
    researched(project)
    generate(project)
    dridh = Path(sys.executable).with_name("dridh")
    out = subprocess.run([str(dridh), "ui", "research-dossier", "RS-001", "--project", str(project.project_root), "--json"],
                         capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
    assert out.returncode == 0, out.stderr
    view = json.loads(out.stdout)
    view = view.get("data", view)
    assert "```mermaid\nflowchart" in view["text"]  # the record is unchanged (the desktop app draws it itself)
    assert view["diagrams"]["drawn"] >= 1 and "flowchart LR" not in view["display"]


def test_a_decision_in_a_terminal_reads_as_one_sentence_and_json_keeps_the_record() -> None:
    """From the UX review: after a typed decision, the terminal showed the whole record (IDs, two SHA-256 hashes)."""
    from dridh.cli.render import render

    record = {"session_id": "RS-003", "revision": 1, "decision": {"decision": "CHANGES_REQUESTED", "by": "Ada",
                                                                   "reason": "Cite the webhook caller too."},
              "json_sha256": "b" * 64, "markdown_sha256": "a" * 64, "decision_id": "387cf966"}
    text = render(record, "research-decision")
    assert text.splitlines()[0] == "Requested changes to research RS-003, dossier revision 1, as Ada: Cite the webhook caller too."
    assert "a" * 64 not in text and "387cf966" not in text and "RS-003 is open again" in text
    approved = render({**record, "decision": {"decision": "APPROVED", "by": "Ada", "reason": ""}}, "research-decision")
    assert approved.startswith("Approved research RS-003, dossier revision 1, as Ada.") and "never approves a requirement" in approved
