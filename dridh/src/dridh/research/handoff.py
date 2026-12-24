"""Evidence views and the hand-off to the Ideator and Technical Designer (RESEARCH.md §10, §12 R10).

* **Accepted findings only.** A person accepts findings of an **approved** dossier revision
  (``dridh research accept``); only those reach the Ideator or the Technical Designer. Research approval never stands
  in for requirements or design approval.
* **Proposed context, not answers.** The Ideator uses accepted findings to phrase discovery questions and draft
  answers; the person confirms each one through the normal discovery, and only confirmed answers enter the inquiry.
* **A feature records the exact dossier revision and its hash** it uses (``research.handoff.link``, by the Coordinator
  after the person starts the feature). Research stays in ``docs/dridh/research/``, never in the feature's folder.
* **Evidence views:** for a session, each finding with the evidence it cites and each evidence revision with its
  relationships, freshness and succession, plus a Mermaid graph of findings to evidence.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import dossier, evidence, findings
from dridh.state.store import append_ledger, utc_now
from dridh.workspace.layout import WorkspaceInfo


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED) -> DridhError:
    return DridhError(code, message, details=details)


def _approved(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    approved = [d for d in dossier.dossier_revisions(connection, session_id) if d["status"] == "APPROVED"]
    if not approved:
        raise _error("Only findings of an approved dossier can be handed off.", session_id, code=ErrorCode.APPROVAL_REQUIRED)
    return approved[-1]


def accept(connection: sqlite3.Connection, session_id: str, finding_ids: list[str], reviewer: str) -> dict[str, Any]:
    """Human-only: accept findings of the approved dossier revision for hand-off."""
    from dridh.approvals.human_approval import check_reviewer, refuse_agent_session

    refuse_agent_session()
    name = check_reviewer(reviewer)
    revision = _approved(connection, session_id)
    body = dossier.dossier_json(connection, session_id, revision["revision"])
    in_dossier = {f["finding_id"] for f in body["findings"]}
    unknown = [f for f in finding_ids if f not in in_dossier]
    if not finding_ids or unknown:
        raise _error("Name findings of the approved dossier revision.", *unknown)
    for finding_id in finding_ids:
        connection.execute("INSERT OR IGNORE INTO research_acceptance (session_id, finding_id, dossier_revision, "
                           "markdown_sha256, accepted_by, accepted_at) VALUES (?, ?, ?, ?, ?, ?)",
                           (session_id, finding_id, revision["revision"], revision["markdown_sha256"], f"human:{name}", utc_now()))
    append_ledger(connection, "RESEARCH_FINDINGS_ACCEPTED", f"human:{name}",
                  {"session_id": session_id, "findings": finding_ids, "dossier_revision": revision["revision"]})
    return {"session_id": session_id, "dossier_revision": revision["revision"], "accepted": accepted(connection, session_id)}


def accepted(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    rows = connection.execute("SELECT * FROM research_acceptance WHERE session_id=? ORDER BY finding_id", (session_id,)).fetchall()
    out = []
    for row in rows:
        finding = findings.get_finding(connection, session_id, row["finding_id"])
        out.append({"finding_id": row["finding_id"], "claim": finding["claim"], "classification": finding["classification"],
                    "evidence": [e["ref"] for e in finding["evidence"]], "dossier_revision": row["dossier_revision"],
                    "markdown_sha256": row["markdown_sha256"], "accepted_by": row["accepted_by"]})
    return out


def link(connection: sqlite3.Connection, *, feature: str, session_id: str, actor: str) -> dict[str, Any]:
    """`research.handoff.link`: record that a feature uses this approved dossier revision (and its hash)."""
    row = connection.execute("SELECT id, slug FROM feature WHERE slug=? OR id=?", (feature, feature)).fetchone()
    if row is None:
        raise _error("No such feature.", feature)
    revision = _approved(connection, session_id)
    connection.execute("INSERT OR IGNORE INTO research_feature_link (feature_id, session_id, dossier_revision, "
                       "markdown_sha256, linked_by, linked_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (row["id"], session_id, revision["revision"], revision["markdown_sha256"], actor, utc_now()))
    return {"feature": row["slug"], "session_id": session_id, "dossier_revision": revision["revision"],
            "markdown_sha256": revision["markdown_sha256"], "path": revision["path"]}


def research_references(workspace: Any, ideator_session_id: str) -> list[str]:
    """The research behind a feature, for its documents: each approved dossier it links to, and the findings the person accepted."""
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        row = connection.execute("SELECT id FROM feature WHERE ideator_session_id=?", (ideator_session_id,)).fetchone()
        links = connection.execute("SELECT session_id, dossier_revision FROM research_feature_link WHERE feature_id=? ORDER BY id", (row["id"],)).fetchall() if row else []
        lines = []
        for item in links:
            lines.append(f"- Research {item['session_id']}, approved dossier revision {item['dossier_revision']}")
            for finding in accepted(connection, item["session_id"]):
                if finding["dossier_revision"] == item["dossier_revision"]:
                    lines.append(f"  - {item['session_id']} {finding['finding_id']}: {' '.join(str(finding['claim']).split())[:300]}")
    return lines


def context(connection: sqlite3.Connection, feature: str) -> dict[str, Any]:
    """`research.handoff.context`: what the Ideator or Technical Designer may use for a feature: the accepted findings
    of each linked, approved dossier revision, as proposed context the person confirms answer by answer."""
    row = connection.execute("SELECT id, slug FROM feature WHERE slug=? OR id=?", (feature, feature)).fetchone()
    if row is None:
        raise _error("No such feature.", feature)
    links = connection.execute("SELECT * FROM research_feature_link WHERE feature_id=? ORDER BY id", (row["id"],)).fetchall()
    sources = []
    for item in links:
        usable = [a for a in accepted(connection, item["session_id"]) if a["dossier_revision"] == item["dossier_revision"]]
        sources.append({"session_id": item["session_id"], "dossier_revision": item["dossier_revision"],
                        "markdown_sha256": item["markdown_sha256"], "accepted_findings": usable})
    return {"feature": row["slug"], "research": sources,
            "rule": "Proposed context only: draft an answer from a finding, cite it (RS-NNN F-NNN), and let the person "
                    "confirm or change it. Never record a finding as an answer without the person's confirmation."}


def evidence_view(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    """Each finding with what it cites, each evidence revision with its relationships and state, and a Mermaid graph."""
    found = findings.list_findings(connection, session_id)
    cited = sorted({(e["evidence_id"], e["revision"]) for f in found for e in f["evidence"]})
    items = []
    for evidence_id, revision in cited:
        record = evidence.get(connection, workspace, evidence_id, revision, verify=False)
        related = [dict(r) for r in connection.execute(
            "SELECT other_evidence_id, other_revision, kind, detail FROM research_relationship WHERE evidence_id=? AND revision=? "
            "UNION SELECT evidence_id, revision, kind, detail FROM research_relationship WHERE other_evidence_id=? AND other_revision=?",
            (evidence_id, revision, evidence_id, revision))]
        items.append({"evidence_id": evidence_id, "revision": revision, "type": record["type"], "source": record["source"],
                      "succession": record["succession"], "freshness": record["freshness"]["state"],
                      "uncommitted": record["uncommitted"], "relationships": related,
                      "cited_by": [f["finding_id"] for f in found if any(e["evidence_id"] == evidence_id and e["revision"] == revision
                                                                         for e in f["evidence"])]})
    graph = ["graph LR"]
    for f in found:
        graph.append(f'  {f["finding_id"].replace("-", "")}["{f["finding_id"]} {f["classification"]}"]')
        for e in f["evidence"]:
            graph.append(f'  {f["finding_id"].replace("-", "")} --> {e["evidence_id"].replace("-", "")}_{e["revision"]}'
                         f'["{e["evidence_id"]}@{e["revision"]}"]')
    return {"session_id": session_id, "findings": found, "evidence": items, "mermaid": "\n".join(graph)}
