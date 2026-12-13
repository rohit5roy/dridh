"""What Code Reacher knows about a span of code: the entities defined in it, what they call (its call graph), and
near-identical code elsewhere in the index (duplicate detection). Research uses it to decide relationships between
pieces of evidence (RESEARCH.md §5.4): a test that calls a symbol ``tests_symbol``; near-identical code ``copied_from``.

Duplicate detection compares normalised token sequences (comments, docstrings and layout removed; names and literals
kept), so
reformatted or re-commented copies are found and merely similar code is not. It only disqualifies independence; it
never establishes it.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from pathlib import Path
from typing import Any

THRESHOLD = 0.9  # token similarity at or above which two spans are the same code
_COMMENTS = re.compile(r'"""[\s\S]*?"""|\'\'\'[\s\S]*?\'\'\'|#[^\n]*|//[^\n]*|/\*.*?\*/', re.S)  # docstrings count as comments
_TOKENS = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+(?:\.\d+)?|\S")
_MIN_TOKENS = 12  # shorter spans are too generic to call copies


def tokens(text: str) -> list[str]:
    return _TOKENS.findall(_COMMENTS.sub(" ", text))


def similarity(a: list[str], b: list[str]) -> float:
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b, autojunk=False).ratio()


def _run(connection: sqlite3.Connection, workspace_id: str, project_root: Path, root: Path) -> str | None:
    """The latest successful index run of the repository at ``root``; runs record their path relative to the project."""
    rows = connection.execute("SELECT id, repository_path FROM code_index_run WHERE workspace_id=? AND status='SUCCEEDED' "
                              "ORDER BY completed_at DESC", (workspace_id,)).fetchall()
    target = Path(root).resolve()
    for run_id, repository_path in rows:
        path = Path(repository_path)
        if (path if path.is_absolute() else Path(project_root) / path).resolve() == target:
            return run_id
    return None


def code_graph(connection: sqlite3.Connection, workspace_id: str, project_root: Path, root: Path, path: str, start: int,
               end: int) -> dict[str, Any]:
    """The entities defined in ``path`` lines ``start``–``end`` and what they call, from the latest index of the
    repository at ``root``. ``indexed`` is false when there is no index for it (the caller then falls back)."""
    run_id = _run(connection, workspace_id, project_root, root)
    if run_id is None:
        return {"indexed": False, "defines": [], "calls": []}
    file_row = connection.execute("SELECT id FROM code_file WHERE index_run_id=? AND path=?", (run_id, path)).fetchone()
    if file_row is None:
        return {"indexed": True, "defines": [], "calls": []}
    entities = connection.execute("SELECT id, qualified_name FROM code_entity WHERE file_id=? AND start_line<=? AND end_line>=?",
                                  (file_row[0], end, start)).fetchall()
    calls: set[str] = set()
    for entity_id, _name in entities:
        for target, name in connection.execute(
                "SELECT t.qualified_name, r.target_name FROM code_relation r LEFT JOIN code_entity t ON t.id = r.target_entity_id "
                "WHERE r.source_entity_id=? AND r.relation_type='CALLS'", (entity_id,)):
            calls.add(target or name)
    return {"indexed": True, "defines": sorted(name for _id, name in entities), "calls": sorted(c for c in calls if c)}


def near_duplicates(connection: sqlite3.Connection, workspace_id: str, project_root: Path, root: Path, path: str, text: str,
                    *, threshold: float = THRESHOLD, limit: int = 10, exclude_same_file: bool = True,
                    exclude_types: tuple[str, ...] = ()) -> list[dict[str, Any]]:
    """Indexed entities whose code is near-identical to ``text`` (a span of ``path``).

    ``exclude_same_file`` is on for research (a copy in the same file is not a second source). The Executor's
    duplicate check turns it off: a helper copied twice into one file is exactly what it must find."""
    run_id = _run(connection, workspace_id, project_root, root)
    wanted = tokens(text)
    if run_id is None or len(wanted) < _MIN_TOKENS:
        return []
    span = text.count("\n") + 1
    found = []
    cache: dict[str, list[str]] = {}
    for file_path, qualified, first, last in connection.execute(
            "SELECT f.path, e.qualified_name, e.start_line, e.end_line FROM code_entity e JOIN code_file f ON f.id = e.file_id "
            "WHERE f.index_run_id=? AND (? OR f.path<>?) AND (e.end_line - e.start_line + 1) BETWEEN ? AND ?"
            + (f" AND e.entity_type NOT IN ({', '.join('?' for _ in exclude_types)})" if exclude_types else ""),
            (run_id, 0 if exclude_same_file else 1, path, max(1, int(span * 0.6)), int(span * 1.6) + 1, *exclude_types)):
        if file_path not in cache:
            try:
                cache[file_path] = (Path(root) / file_path).read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
            except OSError:
                cache[file_path] = []
        candidate = "".join(cache[file_path][first - 1:last])
        score = similarity(wanted, tokens(candidate))
        if score >= threshold:
            found.append({"path": file_path, "lines": [first, last], "qualified_name": qualified, "similarity": round(score, 3)})
    found.sort(key=lambda d: (-d["similarity"], d["path"], d["lines"][0]))
    return found[:limit]
