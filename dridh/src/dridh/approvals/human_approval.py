"""The one service through which a person's decisions are recorded (desktop app, terminal panel and CLI alike).

A human decision is an explicit interactive action: Dridh shows the exact subject (for documents, the revision and its
SHA-256), the person types the confirmation that names that revision, and the reviewer name they give is recorded as
attribution. That name is not an authenticated identity, and this module does not claim otherwise.

The service fixes ``actor_type=HUMAN`` itself and accepts only the human decision types. It refuses:

* the reserved system identity ``DRIDH-AUTO`` (any letter case) as a reviewer name;
* use from inside an agent session (``DRIDH_AGENT_SESSION`` set by Dridh's OpenCode integration). That marker is a
  soft guard against an agent running the documented approval command; deny-hooks and the Executor's shell-less
  profile are the primary restrictions, and none of these stop a process that deliberately bypasses them.

System decisions never go through here: ``dridh.automation.system_approval`` is their only writer.
"""

from __future__ import annotations

import contextlib
import contextvars
import os
import sqlite3
import uuid
from collections.abc import Iterator
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.decisions import HUMAN_DECISION_TYPES, HUMAN_SOURCES, SYSTEM_ACTOR_NAME
from dridh.state.store import utc_now

AGENT_SESSION_MARKER = "DRIDH_AGENT_SESSION"
SOURCE_VARIABLE = "DRIDH_DECISION_SOURCE"  # set by the terminal panel and the desktop app when they run a decision
DOCUMENT_SUBJECTS = {"use_cases": "USE_CASE", "tdd": "TECHNICAL_DESIGN"}


# True only while the server plugin's form handler records a person's answer (approval.record, after its secret was
# checked). Every bridge call carries the agent marker, because the bridge runs for agents; this one is the person's own
# answer to a form, so the marker does not apply inside it and the decision's channel is CHAT.
_FORM_HANDLER: contextvars.ContextVar[bool] = contextvars.ContextVar("dridh_form_handler", default=False)


@contextlib.contextmanager
def form_handler_scope() -> Iterator[None]:
    token = _FORM_HANDLER.set(True)
    try:
        yield
    finally:
        _FORM_HANDLER.reset(token)


# True only inside the runner of an action the person chose in a chat form (approvals.jobs): the form was their answer, so
# the command's own "Proceed? [y/N]" is already answered yes. Set only after the job was claimed from a row that only the
# form handler (approval.record, with its secret) writes.
_FORM_CONFIRMED: contextvars.ContextVar[bool] = contextvars.ContextVar("dridh_form_confirmed", default=False)


@contextlib.contextmanager
def form_confirmed_scope() -> Iterator[None]:
    with form_handler_scope():
        token = _FORM_CONFIRMED.set(True)
        try:
            yield
        finally:
            _FORM_CONFIRMED.reset(token)


def form_confirmed() -> bool:
    return _FORM_CONFIRMED.get()


def in_agent_session(environ: dict[str, str] | None = None) -> bool:
    if _FORM_HANDLER.get():
        return False
    return (environ if environ is not None else os.environ).get(AGENT_SESSION_MARKER, "") not in ("", "0")


def refuse_agent_session(environ: dict[str, str] | None = None) -> None:
    """Called before any human decision prompt. A soft guard, stated as such."""
    if in_agent_session(environ):
        raise DridhError(
            ErrorCode.AUTHORIZATION_DENIED,
            "Human decisions cannot be made from an agent session.",
            details=(f"{AGENT_SESSION_MARKER} is set: this command runs inside an OpenCode agent's shell.",),
            recovery="A person approves from the Dridh panel, the desktop app or their own terminal.",
        )


def decision_source(environ: dict[str, str] | None = None) -> str:
    """The interface the decision came from (descriptive only, not a measure of authentication strength)."""
    if _FORM_HANDLER.get():
        return "CHAT"
    value = (environ if environ is not None else os.environ).get(SOURCE_VARIABLE, "CLI").strip().upper() or "CLI"
    return value if value in HUMAN_SOURCES and value not in ("TEST", "CHAT") else "CLI"


def check_reviewer(name: str) -> str:
    cleaned = (name or "").strip()
    if not cleaned:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A reviewer name is required for a human decision.")
    lowered = cleaned.lower()
    if lowered == SYSTEM_ACTOR_NAME.lower() or lowered.startswith(SYSTEM_ACTOR_NAME.lower() + "/"):
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"{SYSTEM_ACTOR_NAME} is reserved for Dridh's own automation.",
                         recovery="Give your own name as the reviewer.")
    return cleaned


def record_human_decision(
    connection: sqlite3.Connection,
    workspace_id: str,
    *,
    decision_type: str,
    reviewer: str,
    subject_kind: str,
    subject_id: str,
    decision: str = "APPROVED",
    feature_id: str | None = None,
    revision_id: str | None = None,
    content_sha256: str | None = None,
    reason: str = "",
    source: str | None = None,
) -> str:
    """Record one human decision inside the caller's transaction, with its audit event. Returns the decision ID."""
    from dridh.state.reviews import _audit

    if not connection.in_transaction:
        raise DridhError(ErrorCode.INTERNAL_ERROR, "Human decisions must be recorded inside a transaction.")
    if decision_type not in HUMAN_DECISION_TYPES:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{decision_type} is not a human decision type.",
                         details=("allowed: " + ", ".join(HUMAN_DECISION_TYPES),))
    if decision_type == "HUMAN_APPROVAL" and (subject_kind not in DOCUMENT_SUBJECTS.values() or not revision_id or not content_sha256):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "HUMAN_APPROVAL is only for a Use Case or Technical Design revision and its hash.")
    name = check_reviewer(reviewer)
    origin = source or decision_source()
    decision_id = str(uuid.uuid4())
    connection.execute(
        "INSERT INTO human_decision(id,workspace_id,decision_type,decision,actor_type,actor_name,source,feature_id,subject_kind,"
        "subject_id,revision_id,content_sha256,reason,created_at) VALUES(?,?,?,?,'HUMAN',?,?,?,?,?,?,?,?,?)",
        (decision_id, workspace_id, decision_type, decision, name, origin, feature_id, subject_kind, subject_id,
         revision_id, content_sha256, reason, utc_now()),
    )
    _audit(connection, workspace_id, f"human:{name}", f"HUMAN_DECISION_{decision_type}", "human_decision", decision_id,
           {"decision": decision, "source": origin, "subject_kind": subject_kind, "subject_id": subject_id,
            "revision_id": revision_id, "content_sha256": content_sha256})
    return decision_id


def latest_human_decision(connection: sqlite3.Connection, workspace_id: str, *, decision_type: str,
                          subject_kind: str, subject_id: str) -> dict[str, Any] | None:
    row = connection.execute(
        "SELECT * FROM human_decision WHERE workspace_id=? AND decision_type=? AND subject_kind=? AND subject_id=? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1", (workspace_id, decision_type, subject_kind, subject_id)).fetchone()
    return dict(row) if row else None
