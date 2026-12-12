"""An accepted engineering finding: one person's exception, recorded as a human decision.

A finding is identified by its stable ID (``ENG-...``). The exception is bound to it (with the
finding's evidence hash), and states who accepted it, why, its scope and when it expires. It is
recorded through ``approvals.human_approval`` like every other human decision, so the Executor and
Jev can never record one, and the reviewer name is attribution, not an authenticated identity.
After the expiry the finding is a failure again.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date
from typing import Any

DECISION_TYPE = "EXCEPTION_APPROVAL"  # the existing type for an exception a person approves
SUBJECT_KIND = "ENGINEERING_FINDING"
SCOPES = ("story", "feature")
_REASON = re.compile(r"^scope=(story|feature); expires=(\d{4}-\d{2}-\d{2}); (.+)$", re.S)
_FINDING = re.compile(r"^ENG-[0-9a-f]{10}$")


def _today() -> date:
    return date.today()


def accept(connection: sqlite3.Connection, workspace_id: str, *, finding_id: str, reviewer: str, reason: str,
           scope: str, expires: str, feature_id: str | None = None, evidence_sha256: str | None = None,
           source: str | None = None, today: date | None = None) -> dict[str, Any]:
    """Record the exception inside the caller's transaction. Refuses an unknown finding ID, an empty
    reason, an unknown scope or a date that is not in the future."""
    from dridh.approvals.human_approval import record_human_decision
    from dridh.common.errors import DridhError, ErrorCode

    if not _FINDING.fullmatch((finding_id or "").strip()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A finding ID is ENG- followed by 10 hex characters.", details=(str(finding_id),))
    if scope not in SCOPES:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The scope is story or feature.", details=(str(scope),))
    if not (reason or "").strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "An exception needs a reason.")
    try:
        until = date.fromisoformat(expires)
    except (TypeError, ValueError):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The expiry is a date (YYYY-MM-DD).", details=(str(expires),)) from None
    if until <= (today or _today()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The exception must expire in the future.", details=(expires,))
    decision_id = record_human_decision(
        connection, workspace_id, decision_type=DECISION_TYPE, reviewer=reviewer, subject_kind=SUBJECT_KIND,
        subject_id=finding_id, feature_id=feature_id, content_sha256=evidence_sha256,
        reason=f"scope={scope}; expires={expires}; {reason.strip()}", source=source)
    return {"finding_id": finding_id, "decision_id": decision_id, "reviewer": reviewer.strip(), "reason": reason.strip(),
            "scope": scope, "expires": expires}


def _latest(connection: sqlite3.Connection, workspace_id: str, finding_id: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM human_decision WHERE workspace_id=? AND decision_type=? AND subject_kind=? AND subject_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (workspace_id, DECISION_TYPE, SUBJECT_KIND, finding_id)).fetchone()


def state(connection: sqlite3.Connection, workspace_id: str, finding_id: str, *, today: date | None = None) -> dict[str, Any] | None:
    """The exception in force for a finding, or the last one with ``expired`` true (shown as a failure again)."""
    row = _latest(connection, workspace_id, finding_id)
    if row is None:
        return None
    match = _REASON.match(row["reason"] or "")
    if match is None:  # an exception recorded in another shape is not taken as in force
        return {"finding_id": finding_id, "reviewer": row["actor_name"], "reason": row["reason"], "scope": "",
                "expires": "", "expired": True, "decision_id": row["id"], "accepted_at": row["created_at"]}
    expires = match.group(2)
    try:
        expired = date.fromisoformat(expires) <= (today or _today())
    except ValueError:
        expired = True
    return {"finding_id": finding_id, "reviewer": row["actor_name"], "reason": match.group(3), "scope": match.group(1),
            "expires": expires, "expired": expired, "decision_id": row["id"], "accepted_at": row["created_at"]}


def active(connection: sqlite3.Connection, workspace_id: str, finding_ids: list[str], *, today: date | None = None) -> dict[str, dict[str, Any]]:
    """The unexpired exceptions among these finding IDs, by ID."""
    out: dict[str, dict[str, Any]] = {}
    for finding_id in sorted(set(finding_ids)):
        found = state(connection, workspace_id, finding_id, today=today)
        if found is not None and not found["expired"]:
            out[finding_id] = found
    return out


def accepted_map(connection: sqlite3.Connection, workspace_id: str, *, today: date | None = None) -> dict[str, dict[str, Any]]:
    """Every exception in force in the workspace, by finding ID (the latest decision per finding)."""
    subjects = [row[0] for row in connection.execute(
        "SELECT DISTINCT subject_id FROM human_decision WHERE workspace_id=? AND decision_type=? AND subject_kind=?",
        (workspace_id, DECISION_TYPE, SUBJECT_KIND))]
    return active(connection, workspace_id, subjects, today=today)
