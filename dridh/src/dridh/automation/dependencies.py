"""Dependency changes pause for a person in ``post_approval`` mode, before anything installs or builds them.

The Executor may not add dependencies or change lockfiles on its own. After each attempt Dridh looks at the staged
change; when a dependency manifest or lockfile changed and no human ``DEPENDENCY_APPROVAL`` covers that exact diff
(its SHA-256), the story stops before its tests run (tests would install the new set), is not repaired by the agent,
and a notification asks for review. ``dridh automation dependency`` shows the diff and records the approval; reworking
the story then lets the same diff through. Any other diff needs a new approval. In ``manual`` mode the change goes to
the lot review a person does anyway.
"""

from __future__ import annotations

import hashlib
from typing import Any

from dridh.state.store import StateStore
from dridh.workspace.layout import WorkspaceInfo

SUBJECT_KIND = "DEPENDENCY_CHANGE"
FINDING = "DEPENDENCY_REVIEW_REQUIRED"


def subject_id(run_id: str, story_id: str) -> str:
    return f"{run_id}:{story_id}"


def diff_digest(diff: str) -> str:
    return hashlib.sha256(diff.encode("utf-8")).hexdigest()


def approved(workspace: WorkspaceInfo, run_id: str, story_id: str, digest: str) -> bool:
    from dridh.approvals.human_approval import latest_human_decision

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = latest_human_decision(store.read(), workspace.workspace_id, decision_type="DEPENDENCY_APPROVAL",
                                    subject_kind=SUBJECT_KIND, subject_id=subject_id(run_id, story_id))
    return bool(row and row["decision"] == "APPROVED" and row["content_sha256"] == digest)


def request(workspace: WorkspaceInfo, *, feature_id: str | None, run_id: str, story_id: str, paths: list[str], diff: str) -> dict[str, Any]:
    """Record the pending review (event and notification, once per diff)."""
    import json
    import uuid

    from dridh.notifications.inbox import notify
    from dridh.state.store import utc_now

    digest = diff_digest(diff)
    payload = {"run_id": run_id, "story_id": story_id, "paths": paths, "diff_sha256": digest, "diff": diff[:20000]}
    key = f"dependency:{run_id}:{story_id}:{digest[:16]}"
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO automation_event(event_id,workspace_id,feature_id,kind,idempotency_key,payload,created_at) "
            "VALUES(?,?,?,'DEPENDENCY_REVIEW_REQUIRED',?,?,?)",
            (str(uuid.uuid4()), workspace.workspace_id, feature_id, key, json.dumps(payload, sort_keys=True), utc_now()))
    notify(workspace, feature_id=feature_id, severity="ACTION_REQUIRED", kind="DEPENDENCY_REVIEW_REQUIRED",
           title=f"Dependency change in {story_id} needs review",
           message=f"{story_id} changed {', '.join(paths[:3])}. Review it with `dridh automation dependency {run_id} {story_id}`.",
           details={"run_id": run_id, "story_id": story_id, "diff_sha256": digest}, idempotency_key=key)
    return payload


def pending(workspace: WorkspaceInfo, run_id: str, story_id: str) -> dict[str, Any] | None:
    import json

    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute(
            "SELECT payload FROM automation_event WHERE workspace_id=? AND kind='DEPENDENCY_REVIEW_REQUIRED' AND idempotency_key LIKE ? "
            "ORDER BY seq DESC LIMIT 1", (workspace.workspace_id, f"dependency:{run_id}:{story_id}:%")).fetchone()
    return json.loads(row["payload"]) if row else None


def approve(workspace: WorkspaceInfo, run_id: str, story_id: str, *, reviewer: str, decision: str = "APPROVED") -> dict[str, Any]:
    """The human DEPENDENCY_APPROVAL for the latest pending diff of one story (the CLI confirms first)."""
    from dridh.approvals.human_approval import record_human_decision
    from dridh.common.errors import DridhError, ErrorCode

    item = pending(workspace, run_id, story_id)
    if item is None:
        raise DridhError(ErrorCode.INVALID_TRANSITION, f"No dependency change of {story_id} is waiting for review.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        feature = connection.execute("SELECT feature_id FROM execution_run WHERE id=?", (run_id,)).fetchone()
        decision_id = record_human_decision(
            connection, workspace.workspace_id, decision_type="DEPENDENCY_APPROVAL", reviewer=reviewer, decision=decision,
            subject_kind=SUBJECT_KIND, subject_id=subject_id(run_id, story_id), feature_id=feature["feature_id"] if feature else None,
            content_sha256=item["diff_sha256"], reason=f"Dependency change of {story_id}: {', '.join(item['paths'][:5])}.")
    return {"decision_id": decision_id, "decision": decision, "diff_sha256": item["diff_sha256"], "paths": item["paths"]}
