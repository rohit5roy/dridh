#!/usr/bin/env python3
"""Seed a project for the research journeys of the real-app smokes (RESEARCH.md §8.4, §14).

`research_fixture.py prepare PROJECT` creates a Git repository with a workspace and two research sessions:

* RS-001: codebase research on "Why do refunds post twice?" with captured code, findings and a dossier in review;
* RS-002: an open session ("Which channels support scheduling?") that the smoke stops and resumes from the panel.

Run with Dridh's own Python. Prints the project and the two session IDs as JSON.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ACTOR = "agent:dridh/researcher"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Dridh E2E", "-c", "user.email=e2e@example.invalid", *args],
                   check=True, capture_output=True)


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
    return {"project": str(project), "in_review": "RS-001", "open": "RS-002"}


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
    target = repository.root / path  # the cited line changes after the dossier: the dossier becomes stale
    target.write_text("# changed after the research\n" + target.read_text())
    git(repository.root, "commit", "-q", "-am", "Change after the research")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as c:
        evidence.check_freshness(c, info, {repository.name: repository.root})
    return {"project": str(project), "in_review": reviewed, "open": opened["session_id"], "stopped": stopped["session_id"],
            "to_approve": fresh[0], "to_reject": fresh[1]}


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("prepare", "seed"):
        print(__doc__, file=sys.stderr)
        return 2
    print(json.dumps((prepare if argv[1] == "prepare" else seed)(Path(argv[2]).resolve())))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
