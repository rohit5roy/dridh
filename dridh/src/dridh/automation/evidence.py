"""Evidence the system decision writer loads itself, from Dridh's own records, before any DRIDH-AUTO decision.

Every loader re-reads the current state and returns ``(eligible, evidence, problems)``. Nothing a caller passes in is
trusted: the writer computes the evidence digest from what these functions return. A loader that cannot establish
eligibility returns the problems instead; it never fills a gap with an assumption.

Policy, for the first release (``AUTOMATION_POLICY_VERSION``):

* A plan is ready when the Planner's deterministic gate checks pass for the current Use Case/Technical Design
  revisions, and the Jev planning checkpoint ran, did not fall back and scored at or above its threshold. Jev can only
  hold a plan for a person; it never makes an invalid plan ready.
* A lot can be released when it awaits review, is not a starvation lot, and every story in it has a passing attempt
  with a commit, no review warnings, a Jev story checkpoint at or above its threshold, and an ``AUTO_ELIGIBLE`` risk
  decision for that attempt. A missing risk decision or Jev result is a hold, not a pass.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from dridh.common.errors import DridhError
from dridh.workspace.layout import WorkspaceInfo

AUTOMATION_POLICY_VERSION = "1.0"


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def jev_passes(result: dict[str, Any] | None) -> tuple[bool, str]:
    """Negative-only: a missing, fallback, flagged or below-threshold result holds the work for a person."""
    if not isinstance(result, dict):
        return False, "no Jev checkpoint result"
    if result.get("used_fallback") or result.get("decision") == "FALLBACK_DETERMINISTIC" or result.get("status") == "UNAVAILABLE":
        return False, f"Jev was unavailable ({result.get('detail') or result.get('status')})"
    if result.get("decision") == "ADVICE_ONLY" or result.get("advice_only"):
        return False, "Jev answered with a chat model, whose readiness is advice only: a person decides"
    if result.get("flagged"):
        return False, f"Jev flagged it ({result.get('decision')})"
    readiness, threshold = result.get("readiness"), result.get("threshold")
    if not isinstance(readiness, int | float) or not isinstance(threshold, int | float) or readiness < threshold:
        return False, f"Jev readiness {readiness} is below the threshold {threshold}"
    return True, f"Jev readiness {readiness} >= {threshold}"


def plan_contract(workspace: WorkspaceInfo, session_id: str) -> tuple[dict[str, Any], str]:
    """The approved baseline a plan is bound to, and its digest (the Approved Feature Contract digest)."""
    from dridh.contract.approved_contract import feature_contract

    contract = feature_contract(workspace, session_id)
    return contract, contract["digest"]


def plan_ready_evidence(workspace: WorkspaceInfo, session_id: str) -> tuple[bool, dict[str, Any], list[str]]:
    from dridh.planner.service import PlannerService

    planner = PlannerService(workspace)
    problems: list[str] = []
    try:
        checked = planner._gate_checks(session_id)  # noqa: SLF001 - the Planner's own deterministic checks, reused verbatim
        payload = planner._load(session_id)  # noqa: SLF001
        plan_digest = planner.plan_definition_digest(session_id)
        _contract, contract_digest = plan_contract(workspace, session_id)
    except DridhError as exc:
        return False, {"planner_session_id": session_id}, [exc.message]
    if not checked.get("ok"):
        problems.append(str(checked.get("reason") or "The Planner's deterministic checks failed."))
    jev_ok, jev_note = jev_passes(payload.get("jev_checkpoint"))
    if not jev_ok:
        problems.append(jev_note)
    evidence = {
        "planner_session_id": session_id, "plan_digest": plan_digest, "contract_digest": contract_digest,
        "source": payload.get("source"), "jev": payload.get("jev_checkpoint"), "jev_note": jev_note,
        "policy_version": AUTOMATION_POLICY_VERSION,
    }
    return not problems, evidence, problems


def lot_release_evidence(workspace: WorkspaceInfo, run_id: str, lot_id: str) -> tuple[bool, dict[str, Any], list[str]]:
    from dridh.state.runs import RunRepository
    from dridh.state.store import StateStore

    problems: list[str] = []
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        repo = RunRepository(connection, workspace.workspace_id)
        run = repo.get_run(run_id)
        lot = repo.get_lot(lot_id)
        attempts = repo.attempts(run_id)
        risks = {r["subject_id"]: dict(r) for r in connection.execute(
            "SELECT * FROM risk_decision WHERE workspace_id=? AND subject_kind='STORY_ATTEMPT' ORDER BY created_at",
            (workspace.workspace_id,))}
    if lot["run_id"] != run_id:
        problems.append("The lot belongs to another run.")
    if lot["status"] != "AWAITING_REVIEW":
        problems.append(f"The lot is {lot['status']}, not awaiting release.")
    if lot["kind"] == "STARVATION":
        problems.append("A starvation lot holds blocked stories; a person decides it.")
    stories: list[dict[str, Any]] = []
    for story_id in lot["story_ids"]:
        passed = [a for a in attempts if a["story_id"] == story_id and a["status"] == "PASSED"]
        if not passed:
            problems.append(f"{story_id} has no passing attempt.")
            continue
        attempt = passed[-1]
        attempt_key = attempt["id"]
        risk = risks.get(attempt_key)
        jev_ok, jev_note = jev_passes((attempt.get("evidence") or {}).get("jev"))
        warnings = (attempt.get("evidence") or {}).get("warnings") or []
        if not attempt.get("commit_sha"):
            problems.append(f"{story_id}: the passing attempt has no commit.")
        if warnings:
            problems.append(f"{story_id}: {len(warnings)} review warning(s) need a person.")
        if not jev_ok:
            problems.append(f"{story_id}: {jev_note}.")
        if risk is None:
            problems.append(f"{story_id}: no risk decision was recorded for attempt {attempt['attempt_no']}.")
        elif risk["outcome"] != "AUTO_ELIGIBLE":
            problems.append(f"{story_id}: risk outcome {risk['outcome']} ({risk['matched_rules']}).")
        stories.append({"story_id": story_id, "attempt_no": attempt["attempt_no"], "commit_sha": attempt.get("commit_sha"),
                        "risk": risk and {"id": risk["id"], "outcome": risk["outcome"]}, "jev_note": jev_note, "warnings": len(warnings)})
    evidence = {"run_id": run_id, "lot_id": lot_id, "ordinal": lot["ordinal"], "kind": lot["kind"],
                "plan_digest": run["plan_digest"], "stories": stories, "policy_version": AUTOMATION_POLICY_VERSION}
    return not problems, evidence, problems
