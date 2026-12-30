"""The evidence registry (docs/architecture/RESEARCH.md).

Dridh, never the agent, captures evidence: it reads the source, stores the captured text content-addressed under
``state/research/blobs/<sha256>`` (zlib-compressed, the hash re-checked on every read), records provenance and returns
an ``EV-NNN`` identifier. The agent can cite only identifiers Dridh issued.

* **Identity.** Evidence IDs are permanent and never reused. One ID per source (for code: repository, path and line
  range); capturing it again creates a new **revision**, never an overwrite.
* **Succession** is derived, never stored: a revision is ``SUPERSEDED`` when a later revision of the same evidence
  exists, otherwise ``CURRENT``. It is permanent history.
* **Changed since:** quoted lines of code are compared with the file of today when the person decides on the report.
* Excerpts are taken by Dridh from the captured text by location, so an excerpt is verbatim by construction.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import tempfile
import zlib
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research.gitbind import CodeRead, line_range, read_code
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

MAX_CAPTURE_LINES = 2000
MAX_EXCERPTS = 20
PAGE_QUOTE_CHARS, CODE_QUOTE_CHARS = 700, 2500  # two sentences of a page, or a whole function


def blobs_dir(workspace: WorkspaceInfo) -> Path:
    return workspace.root / "state" / "research" / "blobs"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def write_blob(workspace: WorkspaceInfo, text: str) -> str:
    """Store captured text content-addressed; return its SHA-256. Writing the same text twice is a no-op."""
    digest = _sha256(text)
    directory = blobs_dir(workspace)
    target = directory / digest
    if target.exists():
        return digest
    directory.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=".blob-", dir=directory)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(zlib.compress(text.encode("utf-8"), 9))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return digest


def read_blob(workspace: WorkspaceInfo, digest: str) -> str:
    """The captured text, after checking it still matches its hash."""
    path = blobs_dir(workspace) / digest
    try:
        text = zlib.decompress(path.read_bytes()).decode("utf-8")
    except FileNotFoundError:
        raise DridhError(ErrorCode.STATE_CORRUPT, "A captured source is missing from the evidence store.",
                         details=(digest,), recovery="Restore the project from a backup, or capture the source again.") from None
    except (zlib.error, UnicodeDecodeError, OSError):
        raise DridhError(ErrorCode.STATE_CORRUPT, "A captured source in the evidence store is unreadable.",
                         details=(digest,)) from None
    if _sha256(text) != digest:
        raise DridhError(ErrorCode.STATE_CORRUPT, "A captured source no longer matches its hash.", details=(digest,),
                         recovery="Restore the project from a backup, or capture the source again.")
    return text


# --------------------------------------------------------------------------------------------------- capture


def require_running(connection: sqlite3.Connection, session_id: str) -> None:
    row = connection.execute("SELECT state FROM research_session WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such research session.", details=(session_id,))
    if row["state"] != "RUNNING":
        raise DridhError(ErrorCode.INVALID_TRANSITION, "Evidence is collected only while the research runs.", details=(f"{session_id} is {row['state'].lower()}",))


def _next_evidence_id(connection: sqlite3.Connection) -> tuple[str, int]:
    number = connection.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM research_evidence").fetchone()[0]
    return f"EV-{number:03d}", int(number)


def _excerpts(read: CodeRead, start: int, end: int, requested: list[tuple[int, int]]) -> list[dict[str, Any]]:
    if len(requested) > MAX_EXCERPTS:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"At most {MAX_EXCERPTS} excerpts per capture.")
    excerpts = []
    for low, high in requested:
        if not start <= low <= high <= end:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "An excerpt must lie inside the captured lines.",
                             details=(f"captured {start}-{end}, excerpt {low}-{high}",))
        text = line_range(read, low, high)
        if not text.strip():
            raise DridhError(ErrorCode.VALIDATION_FAILED, "An excerpt must contain text.", details=(f"lines {low}-{high}",))
        excerpts.append({"locator": {"lines": [low, high]}, "text": text, "sha256": _sha256(text)})
    return excerpts


def capture_code(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, repository: str,
                 root: Path, path: str, lines: tuple[int, int] | None = None,
                 excerpts: list[tuple[int, int]] | None = None, actor: str) -> dict[str, Any]:
    """Capture lines of a file as code evidence. Call inside a write transaction.

    Returns the evidence record. Capturing the same lines of the same file again returns the existing revision when
    nothing changed (same commit, blob, content and excerpts), otherwise records a new revision."""
    require_running(connection, session_id)
    read = read_code(repository, root, path)
    start, end = lines or (1, len(read.lines))
    if end - start + 1 > MAX_CAPTURE_LINES:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Capture at most {MAX_CAPTURE_LINES} lines at once.")
    text = line_range(read, start, end)
    taken = _excerpts(read, start, end, list(excerpts or []))
    source = {"repository": repository, "commit": read.commit, "path": read.path, "lines": [start, end],
              "blob": read.blob, "worktree_clean": read.worktree_clean}
    if not read.worktree_clean:
        source["worktree_sha256"] = read.worktree_sha256
    source_key = f"CODE:{repository}:{read.path}:{start}-{end}"
    existing = connection.execute("SELECT id FROM research_evidence WHERE source_key=?", (source_key,)).fetchone()
    digest = _sha256(text)
    if existing is not None:
        latest = get(connection, workspace, existing["id"], verify=False)
        if (latest["content_sha256"] == digest and latest["source"] == source
                and (not taken or [(e["locator"], e["sha256"]) for e in latest["excerpts"]] == [(e["locator"], e["sha256"]) for e in taken])):
            return {**latest, "unchanged": True}
        evidence_id, revision = existing["id"], latest["revision"] + 1
    else:
        evidence_id, number = _next_evidence_id(connection)
        revision = 1
        connection.execute("INSERT INTO research_evidence (id, workspace_id, number, type, source_key, created_at) "
                           "VALUES (?, ?, ?, 'CODE', ?, ?)", (evidence_id, workspace.workspace_id, number, source_key, utc_now()))
    write_blob(workspace, text)
    now = utc_now()
    connection.execute(
        "INSERT INTO research_evidence_revision (evidence_id, revision, type, session_id, source_json, content_sha256, "
        "byte_size, uncommitted, captured_by, captured_at) VALUES (?, ?, 'CODE', ?, ?, ?, ?, ?, ?, ?)",
        (evidence_id, revision, session_id, canonical_json(source), digest, len(text.encode("utf-8")),
         0 if read.worktree_clean else 1, actor, now))
    for ordinal, excerpt in enumerate(taken, start=1):
        connection.execute("INSERT INTO research_excerpt (id, evidence_id, revision, ordinal, locator_json, text, sha256) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (f"{evidence_id}.{ordinal}", evidence_id, revision, ordinal, canonical_json(excerpt["locator"]),
                            excerpt["text"], excerpt["sha256"]))
    from dridh.research import relationships

    relationships.record(connection, evidence_id, revision, session_id, relationships.code_facts(read, text, start, end,
                                                                                         connection, workspace))
    append_ledger(connection, "RESEARCH_EVIDENCE_CAPTURED", actor,
                  {"evidence_id": evidence_id, "revision": revision, "session_id": session_id, "content_sha256": digest,
                   "source": source})
    return get(connection, workspace, evidence_id, revision, verify=False)


# ------------------------------------------------------------------------------------------------------ quotes


def locate(text: str, words: str) -> str | None:
    """The exact piece of ``text`` that has these words: spaces, line ends and the kind of quote mark may differ, nothing else."""
    wanted = words.strip().strip("\"“”").strip()
    if not wanted:
        return None
    if wanted in text:
        return wanted
    marks = {"'": "['’‘`]", "’": "['’‘`]", "‘": "['’‘`]", '"': "[\"“”]", "“": "[\"“”]", "”": "[\"“”]", "-": "[-‐‑–—]", "–": "[-‐‑–—]", "—": "[-‐‑–—]"}
    pattern = r"\s+".join("".join(marks.get(c, re.escape(c)) for c in word) for word in wanted.split())
    found = re.search(pattern, text)
    return found.group(0) if found else None


_PARAPHRASE = re.compile(r"^\s*(?:paraphras(?:ed|ing|e)|summariz(?:ed|ing|e)|summaris(?:ed|ing|e)|in other words|restat(?:ed|ing|e)d?|gist)\b", re.IGNORECASE)


def quote(connection: sqlite3.Connection, workspace: WorkspaceInfo, evidence_id: str, words: str) -> dict[str, Any]:
    """The words as an excerpt of a saved source (EV-012.3), word for word. The same words of the same source are one excerpt."""
    if _PARAPHRASE.search(words or ""):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A quote must be exact words copied from the source, never a paraphrase or summary.", details=(" ".join(words.split())[:240],),
                         recovery=f"Copy the exact words from {evidence_id} using research.read instead of paraphrasing.")
    record = get(connection, workspace, evidence_id, with_text=True)
    base, exact = record["evidence_id"], locate(record["text"], words)
    if exact is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"These words are not in {base}, so they prove nothing.", details=(" ".join(words.split())[:240],),
                         recovery=f"Copy the sentence exactly as research.read shows it (research.read {{evidence: \"{base}\", find: \"...\"}}), without \"...\" in it.")
    most = CODE_QUOTE_CHARS if record["type"] == "CODE" else PAGE_QUOTE_CHARS
    if len(exact) > most:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"A quote is one or two sentences, or one function of code (at most {most} characters here).")
    for known in record["excerpts"]:
        if known["text"] == exact:
            return {"ref": f"{known['id']}@{record['revision']}", "text": exact, "evidence_id": base, "revision": record["revision"], "excerpt_id": known["id"]}
    ordinal = connection.execute("SELECT COALESCE(MAX(ordinal), 0) + 1 FROM research_excerpt WHERE evidence_id=? AND revision=?",
                                 (base, record["revision"])).fetchone()[0]
    excerpt_id = f"{base}.{ordinal}"
    connection.execute("INSERT INTO research_excerpt (id, evidence_id, revision, ordinal, locator_json, text, sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (excerpt_id, base, record["revision"], ordinal, canonical_json(_where(record, exact)), exact, _sha256(exact)))
    return {"ref": f"{excerpt_id}@{record['revision']}", "text": exact, "evidence_id": base, "revision": record["revision"], "excerpt_id": excerpt_id}


def _where(record: dict[str, Any], exact: str) -> dict[str, Any]:
    at = record["text"].find(exact)
    lines = record["source"].get("lines")
    if record["type"] != "CODE" or not isinstance(lines, list) or len(lines) != 2:
        return {"offset": at, "length": len(exact)}
    first = lines[0] + record["text"][:at].count("\n")
    return {"lines": [first, first + exact.rstrip("\n").count("\n")]}


# ------------------------------------------------------------------------------------------------------- read


def get(connection: sqlite3.Connection, workspace: WorkspaceInfo, evidence_id: str, revision: int | None = None, *,
        verify: bool = True, with_text: bool = False) -> dict[str, Any]:
    """One evidence revision (the latest when ``revision`` is None), with its excerpts, and whether a newer one exists.

    ``verify`` re-checks the stored capture against its hash; ``with_text`` includes the captured text."""
    base_id = evidence_id.split(".")[0]
    latest = connection.execute("SELECT MAX(revision) FROM research_evidence_revision WHERE evidence_id=?",
                                (base_id,)).fetchone()[0]
    if latest is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such evidence.", details=(evidence_id,))
    wanted = latest if revision is None else revision
    row = connection.execute("SELECT * FROM research_evidence_revision WHERE evidence_id=? AND revision=?",
                             (base_id, wanted)).fetchone()
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such evidence revision.", details=(f"{base_id} revision {wanted}",))
    excerpts = [{"id": r["id"], "locator": json.loads(r["locator_json"]), "text": r["text"], "sha256": r["sha256"]}
                for r in connection.execute("SELECT * FROM research_excerpt WHERE evidence_id=? AND revision=? "
                                            "ORDER BY ordinal", (base_id, wanted))]
    record: dict[str, Any] = {
        "evidence_id": base_id, "revision": wanted, "type": row["type"], "session_id": row["session_id"],
        "source": json.loads(row["source_json"]), "content_sha256": row["content_sha256"], "byte_size": row["byte_size"],
        "uncommitted": bool(row["uncommitted"]), "captured_by": row["captured_by"], "captured_at": row["captured_at"],
        "excerpts": excerpts, "succession": "CURRENT" if wanted == latest else "SUPERSEDED",
        "superseded_by": None if wanted == latest else wanted + 1,
    }
    if row["type"] == "BROWSER":
        seen = connection.execute("SELECT json_extract(detail_json, '$.public') FROM research_session_event WHERE session_id=? AND event='public_check' AND "
                                  "json_extract(detail_json, '$.evidence')=? ORDER BY id DESC LIMIT 1", (row["session_id"], f"{base_id}@{wanted}")).fetchone()
        if seen is not None and not seen[0]:
            record["source"]["needs_login"] = True  # others cannot check it: the page does not say it without signing in
    if verify or with_text:
        text = read_blob(workspace, row["content_sha256"])
        for excerpt in excerpts:
            if excerpt["text"] not in text or _sha256(excerpt["text"]) != excerpt["sha256"]:
                raise DridhError(ErrorCode.STATE_CORRUPT, "An excerpt no longer matches its capture.", details=(excerpt["id"],))
        if with_text:
            record["text"] = text
    return record


def list_evidence(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str | None = None) -> list[dict[str, Any]]:
    """Every evidence revision (optionally only those captured in one session), oldest first."""
    query = "SELECT evidence_id, revision FROM research_evidence_revision"
    args: tuple[Any, ...] = ()
    if session_id is not None:
        query += " WHERE session_id=?"
        args = (session_id,)
    rows = connection.execute(query + " ORDER BY captured_at, evidence_id, revision", args).fetchall()
    return [get(connection, workspace, r["evidence_id"], r["revision"], verify=False) for r in rows]


# -------------------------------------------------------------------------------------------------- freshness


def _code_freshness(record: dict[str, Any], roots: dict[str, Path]) -> tuple[str, str]:
    source = record["source"]
    root = roots.get(source["repository"])
    if root is None:
        return "UNCHECKED", f"repository {source['repository']} is not available here"
    if source.get("kind") == "commit":  # a commit never changes: it is fresh while it exists
        from dridh.research.gitbind import _git

        exists = _git(root, "cat-file", "-e", f"{source['commit']}^{{commit}}").returncode == 0
        return ("FRESH", "the commit exists") if exists else ("STALE", "the commit is no longer in the repository")
    try:
        current = read_code(source["repository"], root, source["path"])
        text = line_range(current, *source["lines"])
    except DridhError as exc:
        return "STALE", f"the source can no longer be read: {exc.message}"
    if _sha256(text) == record["content_sha256"]:
        return "FRESH", "the lines are unchanged"
    return "STALE", "the captured lines have changed"


def changed_since(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> list[str]:
    """The files whose quoted lines are different now, or gone: the person reads that beside the report before they decide. Records nothing."""
    from dridh.workspace import repositories

    roots = {item.name: item.root for item in repositories.repositories(workspace)}
    changed: list[str] = []
    for row in connection.execute(
            "SELECT DISTINCT l.evidence_id, l.revision FROM research_finding_evidence l JOIN research_evidence_revision r ON r.evidence_id=l.evidence_id AND r.revision=l.revision "
            "WHERE l.session_id=? AND r.type='CODE' AND NOT EXISTS (SELECT 1 FROM research_finding_withdrawal w WHERE w.session_id=l.session_id AND w.finding_id=l.finding_id)", (session_id,)):
        record = get(connection, workspace, row["evidence_id"], row["revision"], verify=False)
        name = str(record["source"].get("path") or record["source"].get("commit") or row["evidence_id"])
        if name not in changed and _code_freshness(record, roots)[0] == "STALE":
            changed.append(name)
    return changed


def verify_store(connection: sqlite3.Connection, workspace: WorkspaceInfo) -> dict[str, Any]:
    """`dridh integrity`: every capture still matches its content hash, and every excerpt is in its capture."""
    problems: list[str] = []
    pruned = {r[0] for r in connection.execute("SELECT content_sha256 FROM research_capture_pruned")}
    checked = 0
    for row in connection.execute("SELECT evidence_id, revision, content_sha256 FROM research_evidence_revision"):
        if row["content_sha256"] in pruned:
            continue
        checked += 1
        try:
            get(connection, workspace, row["evidence_id"], row["revision"], verify=True)
        except DridhError as exc:
            problems.append(f"{row['evidence_id']} revision {row['revision']}: {exc.message}")
    return {"ok": not problems, "captures_checked": checked, "problems": problems}
