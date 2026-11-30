"""A read-only, chronological view of who decided what: a person (``HUMAN``) or Dridh's automation (``DRIDH-AUTO``).

It merges the two append-only decision tables and the run-start events into one list for the panels. Nothing here
writes, and nothing here is a basis for a decision: the gates read the tables themselves.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

LABELS = {
    "HUMAN_APPROVAL": "Approved",
    "HUMAN_REVIEW": "Reviewed",
    "PLANNER_APPROVAL": "Plan approved",
    "EXECUTION_START_APPROVAL": "Run started",
    "LOT_REVIEW_APPROVAL": "Lot reviewed",
    "MERGE_APPROVAL": "Merge approved",
    "DEPLOY_APPROVAL": "Deploy approved",
    "DEPENDENCY_APPROVAL": "Dependency change decided",
    "EXCEPTION_APPROVAL": "Deviation decided",
    "FEATURE_COMPLETION": "Feature completed",
    "QUALIFICATION_SIGNOFF": "Qualification signed off",
    "PLAN_EXECUTION_READY": "Plan ready for execution",
    "LOT_RELEASE": "Lot released",
    "AUTOMATION_HOLD": "Held for a person",
    "AUTOMATION_BLOCK": "Blocked",
    "EXECUTION_STARTED": "Run started",
}
SUBJECTS = {"USE_CASE": "Use Cases", "TECHNICAL_DESIGN": "Technical design"}


def _reason(evidence_json: str | None) -> str:
    try:
        evidence = json.loads(evidence_json or "{}")
    except ValueError:
        return ""
    reasons = evidence.get("reasons") if isinstance(evidence, dict) else None
    if isinstance(reasons, list) and reasons:
        return str(reasons[0])[:200]
    return ""


def recent_decisions(connection: sqlite3.Connection, workspace_id: str, *, limit: int = 6) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for row in connection.execute(
            "SELECT decision_type, decision, actor_name, subject_kind, subject_id, reason, created_at FROM human_decision "
            "WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?", (workspace_id, limit)):
        label = LABELS.get(row["decision_type"], row["decision_type"])
        if row["decision"] != "APPROVED":
            label = f"{label} ({row['decision'].lower().replace('_', ' ')})"
        rows.append({"actor": "HUMAN", "by": row["actor_name"], "decision_type": row["decision_type"], "label": label,
                     "subject": SUBJECTS.get(row["subject_kind"], row["subject_kind"].replace("_", " ").lower()),
                     "detail": (row["reason"] or "")[:200], "created_at": row["created_at"]})
    for row in connection.execute(
            "SELECT decision_type, subject_kind, subject_id, outcome, evidence_json, created_at FROM system_decision "
            "WHERE workspace_id=? ORDER BY created_at DESC LIMIT ?", (workspace_id, limit)):
        rows.append({"actor": "DRIDH-AUTO", "by": "DRIDH-AUTO", "decision_type": row["decision_type"],
                     "label": LABELS.get(row["decision_type"], row["decision_type"]),
                     "subject": row["subject_kind"].replace("_", " ").lower(),
                     "detail": _reason(row["evidence_json"]) or f"Dridh's checks: {row['outcome'].lower()}", "created_at": row["created_at"]})
    for row in connection.execute(
            "SELECT payload, created_at FROM automation_event WHERE workspace_id=? AND kind='EXECUTION_STARTED' "
            "ORDER BY seq DESC LIMIT ?", (workspace_id, limit)):
        rows.append({"actor": "DRIDH-AUTO", "by": "DRIDH-AUTO", "decision_type": "EXECUTION_STARTED", "label": LABELS["EXECUTION_STARTED"],
                     "subject": "execution run", "detail": "Under a plan-ready decision whose evidence still holds.", "created_at": row["created_at"]})
    rows.sort(key=lambda item: item["created_at"], reverse=True)
    return rows[:limit]
