"""Higher-level codebase research (RESEARCH.md §4 Codebase and Problem investigation modes, §12 R7).

Everything here produces R1 evidence; nothing here captures differently:

* **Call paths** from Code Reacher: the symbol and its callers or callees up to a depth, each definition captured as
  code evidence (its exact lines, bound to Git), so a finding about a path cites every hop.
* **Git history**: commits found by path, by message text or by a change in a string (``git log -S``), each captured
  as commit evidence (the commit's metadata and changed files, with the full SHA). Commits are immutable, so their
  freshness is whether the commit still exists.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence
from dridh.research.gitbind import _git
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

MAX_COMMITS = 30
_SHA = re.compile(r"^[0-9a-f]{40}$")


def call_paths(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, symbol: str,
               direction: str = "callers", depth: int = 2, repository: str, root: Path, actor: str) -> dict[str, Any]:
    """Capture a symbol's definition and its callers or callees (Code Reacher's call graph) as code evidence."""
    from dridh.code_reacher.search import CodeSearch

    search = CodeSearch(workspace)
    found = search.symbol(symbol)
    if not found["matches"] or not found["unique"]:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{symbol}' must name exactly one indexed definition.",
                         details=tuple(m["qualified_name"] for m in found["matches"][:10]))
    graph = search.dependencies(found["matches"][0]["qualified_name"], direction=direction, depth=depth)
    hops = [("root", 0, found["matches"][0])]
    for side in ("callers", "callees"):
        hops += [(side, item["depth"], item) for item in graph.get(side, [])]
    captured = []
    for side, distance, entity in hops:
        record = evidence.capture_code(connection, workspace, session_id=session_id, repository=repository, root=root,
                                       path=entity["path"], lines=(int(entity["start_line"]), int(entity["end_line"])),
                                       excerpts=[(int(entity["start_line"]), int(entity["start_line"]))], actor=actor)
        captured.append({"side": side, "depth": distance, "qualified_name": entity["qualified_name"],
                         "path": entity["path"], "lines": [entity["start_line"], entity["end_line"]],
                         "evidence_id": record["evidence_id"], "revision": record["revision"],
                         "ref": f"{record['evidence_id']}.1"})
    return {"symbol": graph["symbol"], "direction": direction, "depth": graph["depth"], "captured": captured,
            "unresolved_callees": graph.get("unresolved_callees", []), "note": graph.get("note")}


def _commit_text(root: Path, sha: str) -> str:
    shown = _git(root, "show", "--no-patch", "--format=commit %H%nAuthor: %an%nDate: %aI%n%n%B", sha)
    files = _git(root, "show", "--format=", "--name-status", sha)
    if shown.returncode != 0:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such commit.", details=(sha,))
    return shown.stdout.rstrip() + "\n\nChanged files:\n" + files.stdout.strip() + "\n"


def capture_commit(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, repository: str,
                   root: Path, sha: str, actor: str) -> dict[str, Any]:
    """One commit as evidence: its metadata, message and changed files, with the full SHA. Excerpt 1 is the subject."""
    from dridh.research import relationships

    evidence._require_open_session(connection, session_id)
    resolved = _git(root, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}").stdout.strip()
    if not _SHA.match(resolved):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such commit.", details=(sha,))
    text = _commit_text(root, resolved)
    subject = text.split("\n\n", 1)[1].splitlines()[0] + "\n" if "\n\n" in text else text.splitlines()[0] + "\n"
    source_key = f"COMMIT:{repository}:{resolved}"
    existing = connection.execute("SELECT id FROM research_evidence WHERE source_key=?", (source_key,)).fetchone()
    if existing is not None:
        return {**evidence.get(connection, workspace, existing["id"], verify=False), "unchanged": True}
    evidence_id, number = evidence._next_evidence_id(connection)
    digest = evidence.write_blob(workspace, text)
    source = {"repository": repository, "kind": "commit", "commit": resolved, "path": None, "lines": None,
              "blob": None, "worktree_clean": True}
    now = utc_now()
    connection.execute("INSERT INTO research_evidence (id, workspace_id, number, type, source_key, created_at) "
                       "VALUES (?, ?, ?, 'CODE', ?, ?)", (evidence_id, workspace.workspace_id, number, source_key, now))
    connection.execute(
        "INSERT INTO research_evidence_revision (evidence_id, revision, type, session_id, source_json, content_sha256, "
        "byte_size, uncommitted, captured_by, captured_at) VALUES (?, 1, 'CODE', ?, ?, ?, ?, 0, ?, ?)",
        (evidence_id, session_id, canonical_json(source), digest, len(text.encode()), actor, now))
    connection.execute("INSERT INTO research_excerpt (id, evidence_id, revision, ordinal, locator_json, text, sha256) "
                       "VALUES (?, ?, 1, 1, ?, ?, ?)", (f"{evidence_id}.1", evidence_id, canonical_json({"field": "subject"}),
                                                        subject, hashlib.sha256(subject.encode()).hexdigest()))
    relationships.record(connection, evidence_id, 1, session_id, {
        "repository": repository, "path": f"<commit {resolved[:12]}>", "file_sha256": resolved, "blame_commits": [resolved],
        "generated": False, "vendored": False, "origin": None, "defines": [], "mentions": [], "file_defines": [],
        "file_mentions": [], "is_test": False, "is_doc": False, "kind": "commit"})
    append_ledger(connection, "RESEARCH_EVIDENCE_CAPTURED", actor,
                  {"evidence_id": evidence_id, "revision": 1, "session_id": session_id, "content_sha256": digest, "source": source})
    return evidence.get(connection, workspace, evidence_id, 1, verify=False)


def history(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, repository: str, root: Path,
            path: str | None = None, text: str | None = None, change: str | None = None, limit: int = 10,
            actor: str) -> dict[str, Any]:
    """Search Git history (by path, message text or a changed string) and capture each commit found."""
    if not (path or text or change):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Search history by path, message text or changed string.")
    args = ["log", "--format=%H", f"-n{max(1, min(int(limit), MAX_COMMITS))}"]
    if text:
        args += ["-i", f"--grep={text}"]
    if change:
        args += [f"-S{change}"]
    if path:
        candidate = path.replace("\\", "/")
        parts = candidate.split("/")
        if candidate.startswith("/") or ".." in parts or ".git" in parts or candidate.startswith(".opencode/dridh"):
            raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "The path must stay inside the repository.", details=(path,))
        args += ["--", candidate]
    found = _git(root, *args)
    if found.returncode != 0:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Git history could not be searched.", details=(found.stderr.strip()[:300],))
    commits = [line.strip() for line in found.stdout.splitlines() if _SHA.match(line.strip())]
    captured = []
    for sha in commits:
        record = capture_commit(connection, workspace, session_id=session_id, repository=repository, root=root, sha=sha, actor=actor)
        captured.append({"commit": sha, "evidence_id": record["evidence_id"], "ref": f"{record['evidence_id']}.1",
                         "subject": record["excerpts"][0]["text"].strip()})
    return {"query": {"path": path, "text": text, "change": change}, "captured": captured}
