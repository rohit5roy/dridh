#!/usr/bin/env python3
"""Seed a project for the research journeys of the real-app smokes (RESEARCH.md §8.4, §14).

`research_fixture.py prepare PROJECT` creates a Git repository with a workspace and two research sessions:

* RS-001: codebase research on "Why do refunds post twice?" with captured code, findings and a dossier in review;
* RS-002: an open session ("Which channels support scheduling?") that the smoke stops and resumes from the panel.

`research_fixture.py lifecycle PROJECT` creates one paused session for each pause reason the Researcher's turn can end
in (budget, interrupted, failed, outcome_unknown, awaiting_resume), each reached through the code that sets it in the
product (the budget pause and the execution events the plugin forwards).

`research_fixture.py report PROJECT` creates a dossier in review with its report, written and checked as in use.

`research_fixture.py decisions PROJECT` creates four dossiers in review with fresh evidence: one each to approve,
request changes to and reject from the terminal panel, and a twin approved on the command line, so the two decision
records can be compared.

Run with Dridh's own Python. Prints the project and the session IDs as JSON.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

# Synthetic sessions built in place, as `research.brief: auto` opens them: these fixtures show the panels a session's
# later states; the brief itself is shown by the live run and tested in tests/integration/test_research_brief.py.
os.environ.setdefault("DRIDH_RESEARCH_BRIEF", "auto")

ACTOR = "agent:dridh/researcher"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Dridh E2E", "-c", "user.email=e2e@example.invalid", *args],
                   check=True, capture_output=True)


def seed_review(info, session_id: str) -> None:
    """A stored Jev review of the session's latest dossier, as a real one would be recorded (two concerns among six
    checks), plus the Researcher's persisted answer to one concern, so the panels show the full feedback loop.
    Jev itself is not needed: what is shown is read from the stored record."""
    from dridh.research import dossier, review
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        latest = dossier.latest_dossier(store.read(), session_id)
    answers = {"F-001.support": "partly", "F-001.strength": "appropriate", "F-002.support": "supports", "F-002.strength": "appropriate",
               "reasoning": "follows", "conclusion": "overstated"}
    items = []
    for key, choice in answers.items():
        spec = review.FINDING_QUESTIONS[key.split(".")[1]] if "." in key else review.DOSSIER_QUESTIONS[key]
        items.append(review._item(key, key.split(".")[0] if "." in key else "dossier", spec, {"choice": choice, "confidence": 0.8},
                                  "judge", "judge-1"))
    review._record(info, session_id, latest["revision"], latest["markdown_sha256"], "COMPLETED", "Jev reviewed the dossier.", items, [],
                   "automatic", "dridh:review", ("judge", "judge-1", False), 0, "model_probabilities")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        review.respond(connection, session_id, [{"key": "F-001.support", "response": "ADDRESSED",
                                                 "note": "Narrowed the claim to what the excerpt states."}],
                       actor=ACTOR)


def prepare(project: Path) -> dict[str, str]:
    from dridh.research import dossier, evidence, findings, sessions
    from dridh.state.store import StateStore
    from dridh.workspace.layout import init_workspace

    (project / "orders").mkdir(parents=True)
    (project / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
    (project / "orders" / "webhooks.py").write_text(
        "from orders.payments import refund\n\n\ndef on_event(event):\n    return refund(event['order'], event['amount'])\n")
    git(project, "init", "-q", "-b", "main")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "Refunds and webhooks")
    info, _ = init_workspace(project, mode="existing")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        sessions.start(c, info, question="Why do refunds post twice?", mode="codebase", actor=ACTOR,
                       model={"recipients": [{"role": "dridh/researcher", "model": "dridhtest/scripted", "provider": "dridhtest",
                                              "label": "Local endpoint; upstream unknown"}]})
        sessions.record_plan(c, "RS-001", {"questions": ["Is refund() idempotent?"], "method": "read the code"}, ACTOR)
        a = evidence.capture_code(c, info, session_id="RS-001", repository=project.name, root=project,
                                  path="orders/payments.py", actor=ACTOR)
        b = evidence.capture_code(c, info, session_id="RS-001", repository=project.name, root=project,
                                  path="orders/webhooks.py", lines=(4, 5), actor=ACTOR)
        findings.record_finding(c, info, session_id="RS-001", claim="refund() takes no idempotency key.",
                                classification="VERIFIED", evidence=[f"{a['evidence_id']}.1"],
                                question="Is refund() idempotent?", actor=ACTOR)
        findings.record_finding(c, info, session_id="RS-001", claim="Every payment event calls refund().",
                                classification="VERIFIED", evidence=[f"{b['evidence_id']}.1"], actor=ACTOR)
        dossier.generate(c, info, session_id="RS-001", actor=ACTOR, sections={
            "brief": "Refunds sometimes post twice.", "method": "Read the payment and webhook code at HEAD.",
            "analysis": "Nothing de-duplicates a repeated event.", "conclusions": ["Add an idempotency key to refund()."],
            "code_locations": ["orders/payments.py", "orders/webhooks.py"]})
        sessions.start(c, info, question="Which channels support scheduling?", mode="codebase", actor=ACTOR, new=True)
    seed_review(info, "RS-001")
    return {"project": str(project), "in_review": "RS-001", "open": "RS-002"}


def _project(project: Path):
    from dridh.workspace.layout import init_workspace, open_workspace

    if (project / ".opencode" / "dridh" / "workspace.json").is_file():  # an existing workspace: seed into it
        return open_workspace(project)
    (project / "orders").mkdir(parents=True)
    (project / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
    git(project, "init", "-q", "-b", "main")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "Refunds")
    info, _ = init_workspace(project, mode="existing")
    return info


def lifecycle(project: Path) -> dict[str, str]:
    from dridh.research import executions, sessions
    from dridh.state.store import RecordedRefusal, StateStore

    info = _project(project)
    out: dict[str, str] = {"project": str(project)}
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        def opened(question: str) -> str:
            return sessions.start(c, info, question=question, mode="codebase", actor=ACTOR, new=True)["session_id"]

        def turn(sid: str, conversation: str) -> None:  # the Researcher's first research call, then its turn's start
            executions.on_operation(c, session_id=sid, opencode_session_id=conversation, agent="dridh/researcher",
                                    idle={"state": "unset"})
            executions.on_event(c, opencode_session_id=conversation, type_=executions.STARTED, seq=1, event_id="e1",
                                continuous_from=1)

        sid = opened("Is the refund path covered by tests?")  # Dridh measures a limit reached: the next call pauses it
        sessions.record_usage(c, sid, "tokens", json.loads(sessions.get(c, sid)["budget_json"])["max_total_tokens"])
        try:
            sessions.require_open(c, sid, ACTOR)
        except RecordedRefusal:
            pass
        out["budget"] = sid
        sid = opened("Where are refunds logged?")
        turn(sid, "conv-interrupted")
        executions.on_event(c, opencode_session_id="conv-interrupted", type_="session.execution.interrupted", seq=2,
                            event_id="e2", continuous_from=1, data={"reason": "the person pressed Escape"})
        out["interrupted"] = sid
        sid = opened("Which services call refund()?")
        turn(sid, "conv-failed")
        executions.on_event(c, opencode_session_id="conv-failed", type_="session.execution.failed", seq=2, event_id="e2",
                            continuous_from=1, data={"error": {"message": "the provider returned 503"}})
        out["failed"] = sid
        for reason, question in (("outcome_unknown", "Do refunds retry on timeout?"),
                                 ("awaiting_resume", "Are refunds idempotent per order?")):
            sid = opened(question)
            conversation = f"conv-{reason}"
            turn(sid, conversation)
            # The plugin's event stream had a gap: this terminal cannot be paired, so the outcome is unknown.
            executions.on_event(c, opencode_session_id=conversation, type_="session.execution.succeeded", seq=5,
                                event_id="e5", continuous_from=4)
            if reason == "awaiting_resume":  # the replay recovers the turn's own terminal event: a success
                executions.on_event(c, opencode_session_id=conversation, type_="session.execution.succeeded", seq=3,
                                    event_id="e3", continuous_from=1, source="replay")
            out[reason] = sid
        sid = opened("Which tests call refund()?")  # the Researcher pauses itself near a limit, saying what is unanswered
        sessions.agent_pause(c, sid, ACTOR, ["Which tests call refund()?"])
        out["researcher_paused"] = sid
    return out


def decisions(project: Path) -> dict[str, str]:
    from dridh.research import dossier, evidence, findings, sessions
    from dridh.state.store import StateStore

    info = _project(project)
    out: dict[str, str] = {"project": str(project)}
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        for role in ("approve", "cli_approve", "request_changes", "reject"):
            question = "Does refund() return the amount refunded?"
            sid = sessions.start(c, info, question=question, mode="codebase", actor=ACTOR, new=True)["session_id"]
            sessions.record_plan(c, sid, {"questions": [question], "method": "read the code"}, ACTOR)
            ref = evidence.capture_code(c, info, session_id=sid, repository=project.name, root=project,
                                        path="orders/payments.py", lines=(1, 2), actor=ACTOR)
            findings.record_finding(c, info, session_id=sid, claim="refund() returns the amount it was given.",
                                    classification="VERIFIED", evidence=[f"{ref['evidence_id']}.1"], question=question,
                                    actor=ACTOR)
            dossier.generate(c, info, session_id=sid, actor=ACTOR, sections={
                "brief": question, "method": "Read the code at HEAD.", "analysis": "refund() returns its amount argument.",
                "conclusions": ["It returns the amount."], "code_locations": ["orders/payments.py"]})
            out[role] = sid
    return out


def seed(project: Path) -> dict[str, str]:
    """Into an existing workspace (the desktop smoke's): a dossier in review whose evidence has since changed (stale),
    an open session, and one the person stopped."""
    from dridh.research import dossier, evidence, findings, sessions
    from dridh.state.store import StateStore
    from dridh.workspace import repositories
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    repository = repositories.repositories(info)[0]
    path = "research/refunds.py"  # the code the research reads, committed so its capture is clean
    (repository.root / "research").mkdir(exist_ok=True)
    (repository.root / path).write_text("def refund(order_id, amount):\n    return amount\n")
    git(repository.root, "add", path)
    git(repository.root, "commit", "-q", "-m", "Refund code for the research journey")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        reviewed = sessions.start(c, info, question="Why do refunds post twice?", mode="codebase", actor=ACTOR, new=True)["session_id"]
        sessions.record_plan(c, reviewed, {"questions": ["Is refund() idempotent?"], "method": "read the code"}, ACTOR)
        record = evidence.capture_code(c, info, session_id=reviewed, repository=repository.name, root=repository.root,
                                       path=path, lines=(1, 1), actor=ACTOR)
        findings.record_finding(c, info, session_id=reviewed, claim=f"{path} is part of the payment flow.",
                                classification="VERIFIED", evidence=[f"{record['evidence_id']}.1"], actor=ACTOR)
        dossier.generate(c, info, session_id=reviewed, actor=ACTOR, sections={
            "brief": "Refunds sometimes post twice.", "method": "Read the code at HEAD.",
            "analysis": "Nothing de-duplicates a repeated event.", "conclusions": ["Add an idempotency key."],
            "code_locations": [path]})
        fresh = []  # two more dossiers in review whose evidence does not change: one to approve, one to reject
        fees = "research/fees.py"
        (repository.root / fees).write_text("def fee(amount):\n    return round(amount * 0.029, 2)\n")
        git(repository.root, "add", fees)
        git(repository.root, "commit", "-q", "-m", "Fee code for the research journey")
        for question in ("How are card fees rounded?", "Do fees apply to refunds?"):
            sid = sessions.start(c, info, question=question, mode="codebase", actor=ACTOR, new=True)["session_id"]
            sessions.record_plan(c, sid, {"questions": [question], "method": "read the code"}, ACTOR)
            ref = evidence.capture_code(c, info, session_id=sid, repository=repository.name, root=repository.root,
                                        path=fees, lines=(2, 2), actor=ACTOR)
            findings.record_finding(c, info, session_id=sid, claim="fee() rounds the fee to the cent.", classification="VERIFIED",
                                    evidence=[f"{ref['evidence_id']}.1"], question=question, actor=ACTOR)
            dossier.generate(c, info, session_id=sid, actor=ACTOR, sections={
                "brief": question, "method": "Read the code at HEAD.", "analysis": "fee() rounds with round().",
                "conclusions": ["Rounding is half to even."], "code_locations": [fees]})
            fresh.append(sid)
        opened = sessions.start(c, info, question="Which channels support scheduling?", mode="codebase", actor=ACTOR, new=True)
        stopped = sessions.start(c, info, question="Should orders retry payments?", mode="codebase", actor=ACTOR, new=True)
        sessions.stop(c, stopped["session_id"], "cli:person")
    seed_review(info, reviewed)  # Jev's advice on the revision the person is about to find stale
    target = repository.root / path  # the cited line changes after the dossier: the dossier becomes stale
    target.write_text("# changed after the research\n" + target.read_text())
    git(repository.root, "commit", "-q", "-am", "Change after the research")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        evidence.check_freshness(c, info, {repository.name: repository.root})
    return {"project": str(project), "in_review": reviewed, "open": opened["session_id"], "stopped": stopped["session_id"],
            "to_approve": fresh[0], "to_reject": fresh[1]}


def report(project: Path) -> dict[str, str]:
    """A dossier in review with the report the Report Writer wrote for it, checked by Dridh as in use: one question
    answered and one not (with its open point), and parts that say why they are empty."""
    from dridh.research import dossier, evidence, findings, sessions
    from dridh.research import report as reports
    from dridh.state.store import StateStore

    info = _project(project)
    root = Path(info.project_root)
    path = "orders/payments.py" if (root / "orders" / "payments.py").is_file() else None
    if path is None:
        (root / "orders").mkdir(exist_ok=True)
        (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
        git(root, "add", ".")
        git(root, "commit", "-q", "-m", "Refunds")
        path = "orders/payments.py"
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        sid = sessions.start(c, info, question="Does refund() guard against a repeated call?", mode="codebase", actor=ACTOR,
                             new=True)["session_id"]
        sessions.record_plan(c, sid, {"questions": ["Is refund() idempotent?", "How often do refunds repeat?"],
                                      "method": "read the code"}, ACTOR)
        ref = evidence.capture_code(c, info, session_id=sid, repository=root.name, root=root, path=path, lines=(1, 2), actor=ACTOR)
        findings.record_finding(c, info, session_id=sid, claim="refund() takes no idempotency key.", classification="VERIFIED",
                                evidence=[f"{ref['evidence_id']}.1"], question="Is refund() idempotent?", actor=ACTOR)
        dossier.generate(c, info, session_id=sid, actor=ACTOR, sections={
            "brief": "refund() has no idempotency key.", "method": "Read the code at HEAD.",
            "analysis": "Nothing stops a repeated call.", "conclusions": ["Add an idempotency key."], "code_locations": [path]})
        revision = c.execute("SELECT MAX(revision) FROM research_dossier WHERE session_id=?", (sid,)).fetchone()[0]
        written = reports.write(c, info, sid, {
            "dossier_revision": revision, "title": "Refunds can repeat",
            "answer": {"text": "refund() takes no idempotency key, so a repeated call refunds again [F-001].", "sure": "medium",
                       "why_sure": "The code shows it [F-001]; how often it happens was not measured."},
            "actions": [{"text": "Add an idempotency key to refund().", "who": "payments team"}],
            "parts": {"overview": {"paragraphs": ["refund() takes no idempotency key [F-001]."]},
                      "architecture": {"state": "not_available", "why": "Only one component was read."},
                      "flow": {"paragraphs": ["A refund request goes straight to refund() [F-001]."]},
                      "change_points": {"paragraphs": ["The key belongs in refund() [F-001]."]},
                      "surprises": {"state": "not_applicable", "why": "Nothing unexpected was found."}},
            "open_points": [{"text": "How often refunds repeat.", "why": "No logs were read.", "who": "operations", "question": "Q2"}],
        }, "agent:dridh/reporter")
    return {"project": str(project), "session": sid, "report": written["path"]}


def engineering(project: Path) -> dict[str, str]:
    """A story attempt carrying the engineering checks and a feature-wide gate: the panel shows a failed architecture
    rule with its finding, a measured warning and a blocking delivery finding to accept."""
    from dridh.state.execution import ExecutionRepository
    from dridh.state.runs import RunRepository
    from dridh.state.store import StateStore

    info = _project(project)
    finding = "ENG-0123456789"
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        source = connection.execute("SELECT feature_id, planner_session_id, plan_digest FROM execution_run "
                                    "ORDER BY created_at DESC LIMIT 1").fetchone()
        if source is None:
            raise SystemExit("the engineering fixture needs an execution run")
        story = connection.execute("SELECT story_id FROM story WHERE workspace_id=? ORDER BY story_id LIMIT 1",
                                   (info.workspace_id,)).fetchone()[0]
        repo = RunRepository(connection, info.workspace_id)
        run = repo.create_run(feature_id=source["feature_id"], planner_session_id=source["planner_session_id"],
                              plan_digest=source["plan_digest"], max_parallel=1, max_repairs=0,
                              confirmed_by="Dridh E2E Reviewer", actor="human:Dridh E2E Reviewer")
        repo.open_lot(run_id=run["id"], kind="PATHFINDER", story_ids=[story], threshold_percent=None, actor="t")
        attempt = repo.start_attempt(run_id=run["id"], story_id=story, kind="IMPLEMENT", actor="t")
        repo.finish_attempt(attempt["id"], status="FAILED", commit_sha=None, actor="t", evidence={"engineering": {
            "architecture": {"state": "failed", "findings": [f"{finding} AR-01: CMP-02 depends on CMP-01, which AR-01 forbids (src/orders/sender.py:12)."]},
            "duplicates": {"state": "passed", "findings": []},
            "invariants": {"state": "passed", "findings": []},
            "interfaces": {"state": "passed", "findings": []},
            "measured": {"state": "warning", "findings": ["SRP-FUNCTION: placeOrder is 120 lines (limit 80)."]}}})
        ExecutionRepository(connection, info.workspace_id).record_gate(
            gate_id="feature-engineering-desktop", story_id=story, gate="FEATURE_ENGINEERING", status="FAIL",
            evidence={"findings": [{"id": finding, "check": "architecture", "rule": "AR-01",
                                    "message": "CMP-02 depends on CMP-01, which AR-01 forbids",
                                    "path": "src/orders/sender.py", "blocking": True}], "blocking": 1, "warnings": 0})
    return {"run": run["id"], "story": story, "finding": finding}


def main(argv: list[str]) -> int:
    run = {"prepare": prepare, "seed": seed, "lifecycle": lifecycle, "decisions": decisions, "report": report,
           "engineering": engineering}
    if len(argv) != 3 or argv[1] not in run:
        print(__doc__, file=sys.stderr)
        return 2
    print(json.dumps(run[argv[1]](Path(argv[2]).resolve())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
