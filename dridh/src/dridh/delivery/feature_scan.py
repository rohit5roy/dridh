"""The feature-wide engineering scan, after every story is integrated.

Stories run in parallel worktrees and never see each other's unmerged code, so the per-story
checks cannot catch a dependency that breaks only once two stories meet, or two stories that
wrote the same helper. This scan reads the whole integrated feature diff once and reports what
it finds, with the same rules and thresholds as the story checks.

Each finding has a stable ID (``ENG-...``) so a person can accept an exception for exactly it
(``dridh quality accept``). A blocking finding without an unexpired exception blocks delivery;
everything else is a warning in the delivery review.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from dridh.code_reacher.duplicates import _MIN_TOKENS, near_duplicates, similarity, tokens
from dridh.engineering import EngineeringRules, edge_findings
from dridh.engineering.checks import Edge
from dridh.executor.engineering_checks import added_ranges, component_for, finding_id, parse_source, resolve_target


def _entity_spans(root: Path, changed: list[str], ranges: dict[str, list[tuple[int, int]]]) -> list[tuple[str, Any, str]]:
    """The entities of the feature's own added code: an untouched entity of a changed file is not new."""
    spans = []
    for relative in changed:
        path = root / relative
        if not path.is_file():
            continue
        model = parse_source(path)
        if model is None:
            continue
        lines = path.read_text(errors="replace").splitlines(keepends=True)
        for entity in model.entities:
            if entity.entity_type == "module":
                continue
            if ranges and not any(entity.start_line <= high and low <= entity.end_line for low, high in ranges.get(relative, [])):
                continue
            body = "".join(lines[entity.start_line - 1:entity.end_line])
            if len(tokens(body)) >= _MIN_TOKENS:
                spans.append((relative, entity, body))
    return spans


def scan_feature(*, connection: sqlite3.Connection, workspace_id: str, project_root: Path, root: Path,
                 changed: list[str], rules: EngineeringRules, file_components: list[list[str]], standards: dict[str, Any],
                 accepted: dict[str, dict[str, Any]] | None = None, diff_text: str = "") -> dict[str, Any]:
    """Architecture edges and near-identical code over the whole feature diff. Returns findings (each with its
    stable ID and any exception covering it), and the counts delivery reports."""
    accepted = accepted or {}
    findings: list[dict[str, Any]] = []

    def add(check: str, rule: str, message: str, path: str = "", lines: tuple[int, int] | None = None,
            evidence: str = "", blocking: bool = True, stable: str = "") -> None:
        # The ID comes from what the finding is about (the match), not from line numbers that move.
        identifier = finding_id(check, rule, stable or message)
        exception = accepted.get(identifier)
        findings.append({"id": identifier, "check": check, "rule": rule, "message": message, "path": path,
                         "lines": list(lines) if lines else None, "evidence": evidence,
                         "blocking": blocking and exception is None, "weight": "enforced" if blocking else "measured",
                         **({"exception": exception} if exception else {})})

    # 1. Architecture, over every changed file.
    if rules.layers or rules.contexts or rules.allowed or rules.forbidden:
        run = connection.execute("SELECT id FROM code_index_run WHERE workspace_id=? AND status='SUCCEEDED' "
                                 "ORDER BY completed_at DESC LIMIT 1", (workspace_id,)).fetchone()
        names: dict[str, str] = {}
        files: list[str] = []
        if run is not None:
            files = [r[0] for r in connection.execute("SELECT path FROM code_file WHERE index_run_id=?", (run[0],))]
            for path, qualified in connection.execute("SELECT f.path, e.qualified_name FROM code_entity e "
                                                      "JOIN code_file f ON f.id=e.file_id WHERE f.index_run_id=?", (run[0],)):
                names.setdefault(qualified, path)
        edges: list[Edge] = []
        unresolved: list[str] = []
        for relative in changed:
            path = root / relative
            if not path.is_file():
                continue
            model = parse_source(path)
            if model is None:
                continue
            source_component = component_for(relative, file_components, "", [])
            for relation in model.relations:
                target_path = resolve_target(relation.target_name, names, files)
                if target_path is None:
                    if relation.relation_type in ("IMPORTS", "EXTENDS"):
                        unresolved.append(f"{relative}:{relation.line} {relation.relation_type} {relation.target_name}")
                    continue
                edges.append(Edge(source_component, component_for(target_path, file_components, "", []), relative,
                                  target_path, relation.relation_type, relation.line, relation.target_name))
        found = edge_findings(rules, list(dict.fromkeys(edges)))
        for item in found:
            add("architecture", item.rule, item.message, item.path, evidence=item.evidence, blocking=item.blocking,
                stable=item.key or f"{item.rule}|{item.path}|{item.evidence}")
        for item in sorted(set(unresolved))[:20]:
            add("architecture", "design", f"The dependency could not be resolved: {item}", blocking=False)

    # 2. Duplicates across the feature (and against the code it did not change).
    blocking = float(standards.get("duplicate_blocking", 0.95))
    warning = float(standards.get("duplicate_warning", 0.9))
    spans = _entity_spans(root, changed, added_ranges(diff_text) if diff_text else {})
    run = connection.execute("SELECT id FROM code_index_run WHERE workspace_id=? AND status='SUCCEEDED' "
                             "ORDER BY completed_at DESC LIMIT 1", (workspace_id,)).fetchone()
    root_row = connection.execute("SELECT value FROM meta WHERE key='code_index_root'").fetchone()
    indexed = Path(root_row[0]) if root_row and Path(root_row[0]).is_dir() else project_root
    for relative, entity, body in spans:
        if run is not None:
            for match in near_duplicates(connection, workspace_id, project_root, indexed, relative, body,
                                         threshold=warning, exclude_types=("module",)):
                if match["path"] == relative and (match.get("qualified_name") == entity.qualified_name
                                                  or match["lines"][0] == entity.start_line):
                    continue  # its own earlier version, from the index: an edit is not a copy of itself
                score = float(match["similarity"])
                add("duplicate", "DRY", f"Near-identical code: {score} like {match.get('qualified_name') or match['path']} "
                                        f"at {match['path']}:{match['lines'][0]}", relative,
                    (entity.start_line, entity.end_line), evidence=str(match)[:400], blocking=score >= blocking,
                    stable=f"{relative}:{entity.qualified_name}->{match['path']}:{match.get('qualified_name') or ''}")
    for first in range(len(spans)):
        for second in range(first + 1, len(spans)):
            one, two = spans[first], spans[second]
            if one[0] == two[0] and one[1].start_line == two[1].start_line:
                continue
            score = similarity(tokens(one[2]), tokens(two[2]))
            if score < warning:
                continue
            match = {"path": two[0], "lines": [two[1].start_line, two[1].end_line], "qualified_name": two[1].name,
                     "similarity": round(score, 3)}
            add("duplicate", "DRY", f"Near-identical code: {round(score, 3)} like {two[1].name} at {two[0]}:{two[1].start_line}",
                one[0], (one[1].start_line, one[1].end_line), evidence=str(match)[:400], blocking=score >= blocking,
                stable=f"{one[0]}:{one[1].qualified_name}<->{two[0]}:{two[1].qualified_name}")

    return {"findings": findings,
            "blocking": sum(1 for f in findings if f["blocking"]),
            "warnings": sum(1 for f in findings if not f["blocking"]),
            "files": len(changed), "entities": len(spans)}
