"""The only writer of DRIDH-AUTO system decisions.

Callers name the subject (which plan, which lot) and an idempotency key. This module then:

1. accepts only the closed system decision types (``PLAN_EXECUTION_READY``, ``LOT_RELEASE``, ``AUTOMATION_HOLD``,
   ``AUTOMATION_BLOCK``); document approvals, feature completion, ``EXECUTION_STARTED`` and anything else are refused;
2. loads the evidence itself from Dridh's records (``automation.evidence``) and recomputes its digest; nothing the
   caller says about evidence is trusted;
3. refuses a ready/release decision whose evidence does not make the subject eligible;
4. writes the decision with the fixed identity ``DRIDH-AUTO``, ``actor_type=SYSTEM``, this module as the source and
   the marker ``DRIDH-AUTO/SYSTEM/<type>`` (a provenance label, not a cryptographic signature), plus an audit event,
   in one transaction; replaying the same idempotency key returns the first decision.

Only the supervisor and the plan-readiness and lot-release services may call this module; an architecture test keeps
it off the CLI, the bridge and every agent tool. A process running arbitrary code as the same OS user could still
import it; that is outside the local-first threat model this harness is designed for.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.decisions import SYSTEM_ACTOR_NAME, SYSTEM_DECISION_TYPES, SYSTEM_SOURCE_MODULE
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo

REFUSED = ("EXECUTION_STARTED", "HUMAN_APPROVAL", "USE_CASE_APPROVAL", "TECHNICAL_DESIGN_APPROVAL", "FEATURE_COMPLETION",
           "REQUIREMENT_DEVIATION_APPROVAL", "PLANNER_APPROVAL", "LOT_REVIEW_APPROVAL", "MERGE_APPROVAL")


@dataclass(frozen=True)
class SystemDecisionRequest:
    """What a caller may say: the decision type, the subject, and why (for holds and blocks). Never the actor."""

    decision_type: str
    feature_id: str
    idempotency_key: str
    planner_session_id: str | None = None
    run_id: str | None = None
    lot_id: str | None = None
    subject_kind: str | None = None  # holds/blocks only: what is held
    subject_id: str | None = None
    reasons: tuple[str, ...] = field(default_factory=tuple)


def _load(workspace: WorkspaceInfo, request: SystemDecisionRequest) -> tuple[str, str, dict[str, Any], str]:
    """(subject_kind, subject_id, evidence, contract_digest), loaded here. Raises when a ready/release is not earned."""
    from dridh.automation import evidence as loaders

    if request.decision_type == "PLAN_EXECUTION_READY":
        if not request.planner_session_id:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "PLAN_EXECUTION_READY names the planner session it is about.")
        eligible, evidence, problems = loaders.plan_ready_evidence(workspace, request.planner_session_id)
        if not eligible:
            raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The plan is not ready for automatic execution.", details=tuple(problems[:10]))
        return "PLAN", request.planner_session_id, evidence, evidence["contract_digest"]
    if request.decision_type == "LOT_RELEASE":
        if not request.run_id or not request.lot_id:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "LOT_RELEASE names the run and lot it is about.")
        eligible, evidence, problems = loaders.lot_release_evidence(workspace, request.run_id, request.lot_id)
        if not eligible:
            raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The lot is not eligible for automatic release.", details=tuple(problems[:10]))
        return "LOT", request.lot_id, evidence, _run_contract_digest(workspace, request.run_id)
    # AUTOMATION_HOLD / AUTOMATION_BLOCK: the evidence is the recorded reasons and the subject's current state.
    if not request.subject_kind or not request.subject_id or not request.reasons:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A hold or block names its subject and at least one reason.")
    evidence = {"subject_kind": request.subject_kind, "subject_id": request.subject_id, "reasons": list(request.reasons),
                "policy_version": loaders.AUTOMATION_POLICY_VERSION}
    contract = _feature_contract_digest(workspace, request.feature_id)
    return request.subject_kind, request.subject_id, evidence, contract


def _run_contract_digest(workspace: WorkspaceInfo, run_id: str) -> str:
    from dridh.automation.evidence import plan_contract
    from dridh.state.runs import RunRepository

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        run = RunRepository(store.read(), workspace.workspace_id).get_run(run_id)
    return plan_contract(workspace, run["planner_session_id"])[1]


def _feature_contract_digest(workspace: WorkspaceInfo, feature_id: str) -> str:
    from dridh.automation.evidence import digest, plan_contract

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute("SELECT planner_session_id FROM feature WHERE id=? AND workspace_id=?",
                                   (feature_id, workspace.workspace_id)).fetchone()
    if row and row["planner_session_id"]:
        try:
            return plan_contract(workspace, row["planner_session_id"])[1]
        except DridhError:
            pass
    return digest({"feature_id": feature_id, "contract": None})  # no plan yet: the hold is bound to the feature alone


def record_system_decision(workspace: WorkspaceInfo, request: SystemDecisionRequest) -> dict[str, Any]:
    """Record one DRIDH-AUTO decision (or return the one already recorded under the same idempotency key)."""
    from dridh.automation.evidence import AUTOMATION_POLICY_VERSION, digest
    from dridh.state.reviews import _audit

    if request.decision_type in REFUSED or request.decision_type not in SYSTEM_DECISION_TYPES:
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"{request.decision_type} is not a system decision.",
                         details=("allowed: " + ", ".join(SYSTEM_DECISION_TYPES),))
    if not request.idempotency_key.strip() or not request.feature_id.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A system decision needs a feature and an idempotency key.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        existing = store.read().execute("SELECT * FROM system_decision WHERE workspace_id=? AND idempotency_key=?",
                                        (workspace.workspace_id, request.idempotency_key)).fetchone()
    if existing is not None:
        return {**dict(existing), "replayed": True}
    subject_kind, subject_id, evidence, contract_digest = _load(workspace, request)
    evidence_json = json.dumps(evidence, sort_keys=True, default=str)
    record = {
        "id": str(uuid.uuid4()), "workspace_id": workspace.workspace_id, "decision_type": request.decision_type,
        "actor_type": "SYSTEM", "actor_name": SYSTEM_ACTOR_NAME,
        "provenance_marker": f"{SYSTEM_ACTOR_NAME}/SYSTEM/{request.decision_type}", "source_module": SYSTEM_SOURCE_MODULE,
        "feature_id": request.feature_id, "subject_kind": subject_kind, "subject_id": subject_id,
        "policy_version": AUTOMATION_POLICY_VERSION, "contract_digest": contract_digest, "evidence_digest": digest(evidence),
        "evidence_json": evidence_json, "idempotency_key": request.idempotency_key,
        "outcome": {"PLAN_EXECUTION_READY": "READY", "LOT_RELEASE": "RELEASED", "AUTOMATION_HOLD": "HELD"}.get(request.decision_type, "BLOCKED"),
        "created_at": utc_now(),
    }
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        again = connection.execute("SELECT * FROM system_decision WHERE workspace_id=? AND idempotency_key=?",
                                   (workspace.workspace_id, request.idempotency_key)).fetchone()
        if again is not None:  # another driver recorded it between our read and this transaction
            return {**dict(again), "replayed": True}
        connection.execute(f"INSERT INTO system_decision({','.join(record)}) VALUES({','.join('?' * len(record))})", tuple(record.values()))
        _audit(connection, workspace.workspace_id, f"system:{SYSTEM_ACTOR_NAME}", f"SYSTEM_DECISION_{request.decision_type}",
               "system_decision", record["id"], {"subject_kind": subject_kind, "subject_id": subject_id,
                                                 "evidence_digest": record["evidence_digest"], "idempotency_key": request.idempotency_key})
    return {**record, "replayed": False}


def latest_system_decision(workspace: WorkspaceInfo, *, decision_type: str, subject_kind: str, subject_id: str) -> dict[str, Any] | None:
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute(
            "SELECT * FROM system_decision WHERE workspace_id=? AND decision_type=? AND subject_kind=? AND subject_id=? "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1", (workspace.workspace_id, decision_type, subject_kind, subject_id)).fetchone()
    return dict(row) if row else None
