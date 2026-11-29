"""Plan readiness in ``post_approval``: a generated plan becomes ``EXECUTION_READY`` through a DRIDH-AUTO decision.

This replaces the human Planner approval only in ``post_approval``. The Use Case and Technical Design approvals stay
human. When the plan's evidence does not make it ready (a deterministic check fails, or Jev is unavailable, flagged
or below its threshold) the plan is held for a person with an ``AUTOMATION_HOLD`` decision and a notification.
"""

from __future__ import annotations

from typing import Any

from dridh.automation import evidence as loaders
from dridh.automation.system_approval import SystemDecisionRequest, latest_system_decision, record_system_decision
from dridh.workspace.layout import WorkspaceInfo


def evaluate(workspace: WorkspaceInfo, *, feature_id: str, planner_session_id: str) -> dict[str, Any]:
    """Record PLAN_EXECUTION_READY when earned, else AUTOMATION_HOLD (with a notification). Idempotent per plan digest."""
    from dridh.notifications.inbox import notify
    from dridh.planner.service import PlannerService

    plan_digest = PlannerService(workspace).plan_definition_digest(planner_session_id)
    eligible, _evidence, problems = loaders.plan_ready_evidence(workspace, planner_session_id)
    if eligible:
        return record_system_decision(workspace, SystemDecisionRequest(
            decision_type="PLAN_EXECUTION_READY", feature_id=feature_id, planner_session_id=planner_session_id,
            idempotency_key=f"plan-ready:{planner_session_id}:{plan_digest}"))
    held = record_system_decision(workspace, SystemDecisionRequest(
        decision_type="AUTOMATION_HOLD", feature_id=feature_id, subject_kind="PLAN", subject_id=planner_session_id,
        reasons=tuple(problems[:20]) or ("The plan is not ready.",), idempotency_key=f"plan-hold:{planner_session_id}:{plan_digest}"))
    notify(workspace, feature_id=feature_id, severity="ACTION_REQUIRED", kind="PLAN_HELD",
           title="The plan needs you before execution",
           message="; ".join(problems[:3]) or "The plan did not pass the automatic readiness checks.",
           details={"planner_session_id": planner_session_id, "system_decision_id": held["id"]},
           idempotency_key=f"notify:plan-hold:{planner_session_id}:{plan_digest}")
    return held


def ready_decision(workspace: WorkspaceInfo, planner_session_id: str, plan_digest: str) -> dict[str, Any] | None:
    """The current PLAN_EXECUTION_READY decision for exactly this plan digest, if any."""
    decision = latest_system_decision(workspace, decision_type="PLAN_EXECUTION_READY", subject_kind="PLAN", subject_id=planner_session_id)
    if decision is None:
        return None
    import json

    return decision if json.loads(decision["evidence_json"]).get("plan_digest") == plan_digest else None
