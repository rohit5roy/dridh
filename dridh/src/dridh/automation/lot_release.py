"""Lot release in ``post_approval``: an eligible lot is released by a DRIDH-AUTO ``LOT_RELEASE`` decision.

A lot is eligible only when its stories' evidence says so (``automation.evidence.lot_release_evidence``): passing
attempts with commits, no review warnings, Jev at or above threshold, and an ``AUTO_ELIGIBLE`` risk decision for each
attempt. Otherwise the lot is held for a person (``AUTOMATION_HOLD`` and a notification), and the human lot review
remains the way forward. A system release is never recorded as a human review.
"""

from __future__ import annotations

from typing import Any

from dridh.automation import evidence as loaders
from dridh.automation.system_approval import SystemDecisionRequest, record_system_decision
from dridh.workspace.layout import WorkspaceInfo


def evaluate(workspace: WorkspaceInfo, *, feature_id: str, run_id: str, lot_id: str) -> dict[str, Any]:
    from dridh.notifications.inbox import notify

    eligible, _evidence, problems = loaders.lot_release_evidence(workspace, run_id, lot_id)
    if eligible:
        decision = record_system_decision(workspace, SystemDecisionRequest(
            decision_type="LOT_RELEASE", feature_id=feature_id, run_id=run_id, lot_id=lot_id,
            idempotency_key=f"lot-release:{lot_id}"))
        _apply_release(workspace, run_id, lot_id, decision["id"])
        return decision
    held = record_system_decision(workspace, SystemDecisionRequest(
        decision_type="AUTOMATION_HOLD", feature_id=feature_id, subject_kind="LOT", subject_id=lot_id,
        reasons=tuple(problems[:20]) or ("The lot is not eligible.",), idempotency_key=f"lot-hold:{lot_id}"))
    notify(workspace, feature_id=feature_id, severity="ACTION_REQUIRED", kind="LOT_HELD", title="A lot needs your review",
           message="; ".join(problems[:3]) or "The lot did not pass the automatic release checks.",
           details={"run_id": run_id, "lot_id": lot_id, "system_decision_id": held["id"]}, idempotency_key=f"notify:lot-hold:{lot_id}")
    return held


def _apply_release(workspace: WorkspaceInfo, run_id: str, lot_id: str, decision_id: str) -> None:
    """Mark the lot released and its stories completed, citing the system decision (idempotent)."""
    from dridh.executor.controller import ExecutionController

    ExecutionController(workspace).release_lot_by_system(run_id, lot_id, system_decision_id=decision_id)
