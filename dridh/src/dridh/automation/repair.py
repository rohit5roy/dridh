"""Repair convergence: stop a repair loop that repeats itself, instead of spending the whole repair budget.

Each failed verification gets a fingerprint of its objective findings (validator and rule IDs, test names, messages
with volatile numbers, hashes and paths under temporary folders normalised away) and a digest of the agent's change.

* the same blocking fingerprint on two consecutive attempts: ``REPEATED_FAILURE``;
* an unchanged change and unchanged findings after a repair: ``NO_PROGRESS``;
* infrastructure failures (provider, network, Docker) are ``INFRASTRUCTURE`` and never count as code repairs;
* anything else: ``CONTINUE`` within the normal repair budget.

Both stop verdicts hand the story to a person. This is policy, versioned with the code; agent instructions cannot
change it.
"""

from __future__ import annotations

import hashlib
import re
import uuid

from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo

_VOLATILE = re.compile(r"(/tmp/[^\s:'\"]+|0x[0-9a-f]+|\b[0-9a-f]{12,64}\b|\b\d+(\.\d+)?\s*(s|ms|seconds?)\b|line \d+|:\d+:\d+)", re.IGNORECASE)
INFRASTRUCTURE_MARKERS = ("The test environment failed", "Agent run failed", "Dridh could not verify", "Worktree preparation failed")


def fingerprint(findings: list[str]) -> str:
    normalised = sorted({_VOLATILE.sub("#", item.strip())[:500] for item in findings if item.strip()})
    return hashlib.sha256("\n".join(normalised).encode()).hexdigest()


def verdict(findings: list[str], diff_digest: str, previous: dict[str, str] | None) -> str:
    if any(item.startswith(INFRASTRUCTURE_MARKERS) for item in findings):
        return "INFRASTRUCTURE"
    if previous is None:
        return "CONTINUE"
    current = fingerprint(findings)
    if current == previous["fingerprint"] and diff_digest == previous["diff_digest"]:
        return "NO_PROGRESS"
    if current == previous["fingerprint"]:
        return "REPEATED_FAILURE"
    return "CONTINUE"


def record(workspace: WorkspaceInfo, *, run_id: str, story_id: str, attempt: int, findings: list[str],
           diff_digest: str, decision: str) -> None:
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO repair_fingerprint(id,workspace_id,run_id,story_id,attempt,fingerprint,diff_digest,verdict,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), workspace.workspace_id, run_id, story_id, attempt, fingerprint(findings), diff_digest, decision, utc_now()))
