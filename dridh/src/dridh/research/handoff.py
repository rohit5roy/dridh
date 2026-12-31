"""From an approved research to a feature.

A person accepts findings of a report they approved; only those reach the Ideator or the Technical Designer, as proposed context: an agent may
phrase a draft answer from one, and the person confirms or changes it. A feature records which report it uses.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import findings, report, sessions
from dridh.state.store import append_ledger, utc_now


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED) -> DridhError:
    return DridhError(code, message, details=details)


def _approved(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    decided, written = report.decision(connection, session_id), report.latest(connection, session_id)
    if written is None or decided is None or decided["decision"] != "APPROVED" or decided["report_revision"] != written["revision"]:
        raise _error("Only findings of a report you approved can be used for a feature.", session_id, code=ErrorCode.APPROVAL_REQUIRED)
    return written


def accept(connection: sqlite3.Connection, session_id: str, finding_ids: list[str], reviewer: str) -> dict[str, Any]:
    """Human-only: choose findings of the approved report for a feature."""
    from dridh.approvals.human_approval import check_reviewer, refuse_agent_session

    refuse_agent_session()
    name, written = check_reviewer(reviewer), _approved(connection, session_id)
    known = {f["finding_id"] for f in findings.list_findings(connection, session_id)}
    unknown = [f for f in finding_ids if f not in known]
    if not finding_ids or unknown:
        raise _error("Name findings of this research.", *unknown)
    for finding_id in finding_ids:
        connection.execute("INSERT OR IGNORE INTO research_acceptance (session_id, finding_id, report_revision, accepted_by, accepted_at) VALUES (?, ?, ?, ?, ?)",
                           (session_id, finding_id, written["revision"], f"human:{name}", utc_now()))
    append_ledger(connection, "RESEARCH_FINDINGS_ACCEPTED", f"human:{name}", {"session_id": session_id, "findings": finding_ids, "report_revision": written["revision"]})
    return {"session_id": session_id, "accepted": accepted(connection, session_id)}


def accepted(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    out = []
    for row in connection.execute("SELECT * FROM research_acceptance WHERE session_id=? ORDER BY rowid", (session_id,)):
        finding = findings.get_finding(connection, session_id, row["finding_id"])
        out.append({"finding_id": row["finding_id"], "claim": finding["claim"], "proves": finding["proves"], "classification": finding["classification"],
                    "report_revision": row["report_revision"], "accepted_by": row["accepted_by"]})
    return out


def _feature(connection: sqlite3.Connection, feature: str) -> sqlite3.Row:
    row = connection.execute("SELECT id, slug FROM feature WHERE slug=? OR id=?", (feature, feature)).fetchone()
    if row is None:
        raise _error("No such feature.", feature)
    return row


def link(connection: sqlite3.Connection, *, feature: str, session_id: str, actor: str) -> dict[str, Any]:
    """`research.handoff.link`: this feature uses this approved report."""
    row, written = _feature(connection, feature), _approved(connection, session_id)
    connection.execute("INSERT OR IGNORE INTO research_feature_link (feature_id, session_id, report_revision, markdown_sha256, linked_by, linked_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (row["id"], session_id, written["revision"], written["markdown_sha256"], actor, utc_now()))
    return {"feature": row["slug"], "session_id": session_id, "report": written["path"]}


def context(connection: sqlite3.Connection, feature: str) -> dict[str, Any]:
    """`research.handoff.context`: what the Ideator or Technical Designer may use for a feature."""
    row = _feature(connection, feature)
    used = [{"session_id": item["session_id"], "question": sessions.original(connection, item["session_id"]),
             "accepted_findings": [a for a in accepted(connection, item["session_id"]) if a["report_revision"] == item["report_revision"]]}
            for item in connection.execute("SELECT * FROM research_feature_link WHERE feature_id=? ORDER BY rowid", (row["id"],)).fetchall()]
    return {"feature": row["slug"], "research": used,
            "rule": "Proposed context only: draft an answer from a finding, name it (RS-001 Q1-F1), and let the person confirm or change it. Never record a finding as an answer by yourself."}


def research_references(workspace: Any, ideator_session_id: str) -> list[str]:
    """The research behind a feature, for its documents: each approved report it uses, and the findings the person accepted."""
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        row = connection.execute("SELECT id FROM feature WHERE ideator_session_id=?", (ideator_session_id,)).fetchone()
        lines = []
        for item in connection.execute("SELECT session_id, report_revision FROM research_feature_link WHERE feature_id=? ORDER BY rowid", (row["id"],)).fetchall() if row else []:
            lines.append(f"- Research {item['session_id']}, approved report revision {item['report_revision']}")
            lines += [f"  - {item['session_id']} {a['finding_id']}: {' '.join(a['claim'].split())[:300]}" for a in accepted(connection, item["session_id"])
                      if a["report_revision"] == item["report_revision"]]
    return lines
