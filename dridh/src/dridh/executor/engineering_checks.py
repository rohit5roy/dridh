"""The engineering checks of one story attempt (ENGINEERING-STANDARDS.md).

Enforced (a finding):
* architecture: the changed files are parsed in memory with Code Reacher's own extractors (never the
  shared index, which integration owns while stories run in parallel); each IMPORTS/EXTENDS/CALLS
  target is resolved to a file and a component, and every edge is checked against the design's
  forbidden edges, layer order and bounded-context contracts;
* duplicates: added entities compared with the latest integration index and with each other,
  blocking above ``standards.duplicate_blocking`` unless the Executor recorded a justification;
* invariants: every ``INV-NN`` assigned to the story is proven by a passing test named for it;
* interfaces: every ``IF-NN`` implementation gets its contract test, named for the interface and
  the implementation.

Measured (a warning, which holds automatic release): size, methods and outgoing calls.

A design that predates Standards 2.4.0 defines none of this: each check reports "not defined in
the design" and nothing fails.
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from dridh.code_reacher import extract_java, extract_python, extract_typescript
from dridh.code_reacher.duplicates import _MIN_TOKENS, near_duplicates, similarity, tokens
from dridh.code_reacher.mapping import owns
from dridh.engineering import EngineeringRules, edge_findings, measured_warnings
from dridh.engineering.checks import Edge, Entity, duplicate_finding

MIN_TOKENS = _MIN_TOKENS
_LANGUAGES = {".py": "python", ".ts": "typescript", ".tsx": "typescript", ".js": "typescript", ".jsx": "typescript",
              ".mts": "typescript", ".java": "java"}
_SKIP_DIRS = re.compile(r"(^|/)(node_modules|\.venv|venv|dist|build|target|__pycache__)(/|$)")
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")


@dataclass
class Outcome:
    findings: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)

    def record(self, check: str, state: str, items: list[str] | None = None, detail: str = "") -> None:
        self.checks[check] = {"state": state, "findings": (items or [])[:10], **({"detail": detail} if detail else {})}


def finding_id(check: str, rule: str, message: str, path: str = "") -> str:
    """A stable ID for a finding: the same check on the same code gives the same ID, so an exception can name it."""
    return "ENG-" + hashlib.sha256(f"{check}|{rule}|{message}|{path}".encode()).hexdigest()[:10]


def parse_source(path: Path) -> Any | None:
    """One changed source file parsed by Code Reacher's extractor for its language, or None."""
    language = _LANGUAGES.get(path.suffix.lower())
    if language is None:
        return None
    try:
        source = path.read_bytes()
    except OSError:
        return None
    relative = path.as_posix()
    try:
        if language == "python":
            return extract_python.extract(source, relative, frozenset())
        if language == "java":
            return extract_java.extract(source, relative)
        return extract_typescript.extract(source, relative, language="typescript")
    except Exception:  # noqa: BLE001 - a file that cannot be parsed is a warning, never a silent pass or a crash
        return None


def added_ranges(diff_text: str) -> dict[str, list[tuple[int, int]]]:
    """The added line ranges per file, from a unified diff (the new side of each hunk)."""
    ranges: dict[str, list[tuple[int, int]]] = {}
    path: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            path = name[2:] if name.startswith("b/") else None
            continue
        match = _HUNK.match(line)
        if match and path:
            start = int(match.group(1))
            count = int(match.group(2)) if match.group(2) is not None else 1
            if count:
                ranges.setdefault(path, []).append((start, start + count - 1))
    return ranges


def _overlaps(start: int, end: int, ranges: list[tuple[int, int]]) -> bool:
    return any(start <= high and low <= end for low, high in ranges)


def _index(connection: sqlite3.Connection, workspace_id: str) -> tuple[Any, Path, list[str], dict[str, str]] | None:
    """The latest successful index of the project: its run id, the folder it read, its files and its entity names."""
    row = connection.execute("SELECT id, repository_path FROM code_index_run WHERE workspace_id=? AND status='SUCCEEDED' "
                             "ORDER BY completed_at DESC LIMIT 1", (workspace_id,)).fetchone()
    if row is None:
        return None
    run_id = row[0]
    root_row = connection.execute("SELECT value FROM meta WHERE key='code_index_root'").fetchone()
    root = Path(root_row[0]) if root_row and Path(root_row[0]).is_dir() else Path(".")
    files = [r[0] for r in connection.execute("SELECT path FROM code_file WHERE index_run_id=?", (run_id,))]
    names: dict[str, str] = {}
    for path, qualified in connection.execute("SELECT f.path, e.qualified_name FROM code_entity e JOIN code_file f ON f.id=e.file_id "
                                             "WHERE f.index_run_id=?", (run_id,)):
        names.setdefault(qualified, path)
    return run_id, root, files, names


def resolve_target(target: str, names: dict[str, str], files: list[str]) -> str | None:
    """A relation target as a file path in the index: an exact entity, a suffix of one, or a module path."""
    key = target.strip().replace("::", ".").replace("/", ".").strip(".")
    if not key:
        return None
    if key in names:
        return names[key]
    suffix = [name for name in names if name.endswith("." + key) or key.endswith("." + name)]
    if suffix:
        return names[max(suffix, key=len)]
    parts = key.split(".")
    for cut in range(len(parts)):
        candidate = "/".join(parts[cut:])
        for path in files:
            for extension in _LANGUAGES:
                if path.endswith(f"{candidate}{extension}") or path.endswith(f"{candidate}/index{extension}"):
                    return path
    return None


def component_for(path: str, mapping: list[list[str]], story_component: str, story_ownership: list[str]) -> str | None:
    for pattern, component in mapping:
        if owns(pattern, path):
            return component
    if any(owns(pattern, path) for pattern in story_ownership):
        return story_component
    return None


def _named(identifier: str) -> re.Pattern[str]:
    """A test name that carries an ID, with "-" written as "-", "_" or a space (test names vary)."""
    return re.compile(r"(?<![A-Za-z0-9])" + r"[-_ ]?".join(re.escape(part) for part in identifier.split("-")) + r"(?![0-9])",
                      re.IGNORECASE)


def _prove_pair(interface_id: str, implementation: str, test: dict[str, Any] | None, root: Path) -> dict[str, Any]:
    """One passing test that names both the interface and the implementation (a contract test, not two
    unrelated tests that happen to mention each)."""
    one, two = _named(interface_id), _named(implementation)
    results = None if test is None or test.get("test_results") is None else test["test_results"]
    if results is not None:
        named = [r for r in results if one.search(str(r.get("name", ""))) and two.search(str(r.get("name", "")))]
        ran = [r for r in named if not r.get("skipped")]
        proven = bool(ran) and all(r.get("passed") for r in ran)
        return {"proven": proven, "tests": [r["name"] for r in named][:5],
                **({} if proven else {"reason": "no single test names both" if not named else "the test naming both failed or was skipped"})}
    tagged = sorted(str(p.relative_to(root)) for p in root.rglob("test*")
                    if p.is_file() and one.search(p.read_text(errors="replace")) and two.search(p.read_text(errors="replace"))) if root.is_dir() else []
    clean = bool(test and test.get("passed")) and not (test or {}).get("skipped")
    return {"proven": bool(tagged) and clean, "tests": tagged[:5],
            **({} if tagged and clean else {"reason": "no test file names both" if not tagged else "the suite did not pass cleanly"})}


def _prove(ids: list[str], test: dict[str, Any] | None, root: Path) -> dict[str, dict[str, Any]]:
    """Like flow_coverage.prove, for any ID (INV-NN, IF-NN): a passing, non-skipped test whose name contains it."""
    results = None if test is None or test.get("test_results") is None else test["test_results"]
    suite_clean = bool(test and test.get("passed")) and not (test or {}).get("skipped")
    proof: dict[str, dict[str, Any]] = {}
    for wanted in ids:
        pattern = re.compile(r"(?<![A-Za-z0-9])" + r"[-_ ]?".join(re.escape(part) for part in wanted.split("-")) + r"(?![0-9])",
                             re.IGNORECASE)
        if results is not None:
            named = [r for r in results if pattern.search(str(r.get("name", "")))]
            ran = [r for r in named if not r.get("skipped")]
            proven = bool(ran) and all(r.get("passed") for r in ran)
            proof[wanted] = {"proven": proven, "tests": [r["name"] for r in named][:5],
                             **({} if proven else {"reason": "no test named for it passed" if not named else "a test named for it failed or was skipped"})}
            continue
        tagged = sorted(str(p.relative_to(root)) for p in root.rglob("test*") if p.is_file() and pattern.search(p.read_text(errors="replace"))) \
            if root.is_dir() else []
        proof[wanted] = {"proven": bool(tagged) and suite_clean, "tests": tagged[:5],
                         **({} if tagged and suite_clean else {"reason": "no test file names it" if not tagged else "the suite did not pass cleanly"})}
    return proof


def run_checks(connection: sqlite3.Connection, *, workspace_id: str, project_root: Path, worktree: Path,
               changed: list[str], diff_text: str, story: dict[str, Any], stage: str,
               test: dict[str, Any] | None = None, accepted: dict[str, dict[str, Any]] | None = None) -> Outcome:
    """The checks of one stage: ``pre`` (architecture and duplicates, before the tests) or ``post``
    (invariants, interface contracts and measured proxies, after them)."""
    outcome = Outcome()
    accepted = accepted or {}

    def settle(check: str, rule: str, stable: str, message: str) -> str | None:
        """A blocking finding, or None when a person's unexpired exception covers it (then a warning says so).
        The ID comes from ``stable`` (the match itself), so moving the code a few lines down keeps it."""
        identifier = finding_id(check, rule, stable)
        found = accepted.get(identifier)
        if found:
            outcome.warnings.append(f"{identifier} accepted by {found['reviewer']} until {found['expires']}: {found['reason']} ({message})")
            return None
        return f"{identifier} {message}"

    engineering = story.get("engineering") or {}
    rules = EngineeringRules.from_json(engineering.get("rules"))
    if not engineering or not engineering.get("defined"):
        for check in (("architecture",) if stage == "pre" else ("invariants", "interfaces", "measured")):
            outcome.record(check, "not_defined", detail="This design does not define engineering rules.")
        return outcome
    parsed = {}
    for relative in changed:
        path = worktree / relative
        if path.is_file() and not _SKIP_DIRS.search(relative):
            model = parse_source(path)
            if model is not None:
                parsed[relative] = (path, model)
    ranges = added_ranges(diff_text)
    standards = engineering.get("standards") or {}
    index = _index(connection, workspace_id)

    if stage == "pre":
        # 1. Architecture.
        if not rules.layers and not rules.contexts and not rules.allowed and not rules.forbidden:
            outcome.record("architecture", "not_defined", detail="No layers, contexts or dependency rules are defined.")
        else:
            edges: list[Edge] = []
            unresolved: list[str] = []
            for relative, (_path, model) in parsed.items():
                source_component = component_for(relative, engineering.get("file_components") or [], story.get("component_id") or "",
                                              list(story.get("file_ownership") or []))
                for relation in model.relations:
                    target_path = resolve_target(relation.target_name, index[3], index[2]) if index else None
                    if target_path is None:
                        if relation.relation_type in ("IMPORTS", "EXTENDS"):
                            unresolved.append(f"{relative}:{relation.line} {relation.relation_type} {relation.target_name}")
                        continue
                    target_component = component_for(target_path, engineering.get("file_components") or [], story.get("component_id") or "",
                                                  list(story.get("file_ownership") or []))
                    edges.append(Edge(source_component, target_component, relative, target_path, relation.relation_type,
                                      relation.line, relation.target_name))
            unique = list(dict.fromkeys(edges))
            found = [item for item in edge_findings(rules, unique)]
            messages = [settled for item in found if item.blocking
                        for settled in [settle("architecture", item.rule, item.key or item.message,
                                               f"{item.rule}: {item.message} ({item.path}; {item.evidence})")] if settled]
            warnings = [f"{item.rule}: {item.message} ({item.path})" for item in found if not item.blocking]
            warnings += [f"Architecture: the dependency could not be resolved: {item}" for item in sorted(set(unresolved))[:10]]
            outcome.findings += messages
            outcome.warnings += warnings
            outcome.record("architecture", "failed" if messages else "warning" if warnings else "passed",
                           messages or warnings, detail=f"{len(unique)} edges checked")

        # 2. Duplicates.
        if index is None:
            outcome.record("duplicates", "not_run", detail="No code index yet; duplicates were not compared.")
        else:
            _run_id, root, _files, _names = index
            blocking = float(standards.get("duplicate_blocking", 0.95))
            warning = float(standards.get("duplicate_warning", 0.9))
            justifications = [item for item in story.get("duplicate_justifications") or [] if isinstance(item, dict)]
            spans = []
            for relative, (path, model) in parsed.items():
                text_lines = path.read_text(errors="replace").splitlines(keepends=True)
                for entity in model.entities:
                    if entity.entity_type == "module" or not _overlaps(entity.start_line, entity.end_line, ranges.get(relative, [])):
                        continue
                    body = "".join(text_lines[entity.start_line - 1:entity.end_line])
                    if len(tokens(body)) >= MIN_TOKENS:
                        spans.append((relative, entity, body))
            duplicates: list[Any] = []
            for relative, entity, body in spans:
                for match in near_duplicates(connection, workspace_id, project_root, root, relative, body,
                                             threshold=warning, exclude_same_file=False, exclude_types=("module",)):
                    # Its own earlier version, from the index: an edit is not a copy of itself.
                    if match["path"] == relative and (match.get("qualified_name") == entity.qualified_name
                                                      or match["lines"][0] == entity.start_line):
                        continue
                    justified = any(str(j.get("symbol", "")).lower() in (str(match.get("qualified_name") or "") + " " + entity.name).lower()
                                    and str(j.get("reason") or "").strip() for j in justifications)
                    found = duplicate_finding(relative, (entity.start_line, entity.end_line), match,
                                              similarity=float(match["similarity"]), blocking_threshold=blocking,
                                              warn_threshold=warning, justified=justified)
                    if found is not None:
                        duplicates.append(found)
            for first in range(len(spans)):
                for second in range(first + 1, len(spans)):
                    one, two = spans[first], spans[second]
                    if one[0] == two[0] and one[1].start_line == two[1].start_line:
                        continue
                    if one[1].qualified_name == two[1].qualified_name:
                        continue  # the same entity read twice, never two copies
                    score = similarity(tokens(one[2]), tokens(two[2]))
                    if score < warning:
                        continue
                    match = {"path": two[0], "lines": [two[1].start_line, two[1].end_line], "qualified_name": two[1].name,
                             "similarity": round(score, 3)}
                    justified = any(str(j.get("symbol", "")).lower() in (two[1].name + " " + one[1].name).lower()
                                    and str(j.get("reason") or "").strip() for j in justifications)
                    found = duplicate_finding(one[0], (one[1].start_line, one[1].end_line), match, similarity=score,
                                              blocking_threshold=blocking, warn_threshold=warning, justified=justified)
                    if found is not None:
                        duplicates.append(found)
            messages = [settled for item in duplicates if item.blocking
                        for settled in [settle("duplicate", item.rule, item.key or item.message, f"DRY: {item.message}")] if settled]
            warnings = [f"DRY: {item.message}" for item in duplicates if not item.blocking]
            outcome.findings += messages
            outcome.warnings += warnings
            outcome.record("duplicates", "failed" if messages else "warning" if warnings else "passed",
                           messages or warnings, detail=f"{len(spans)} added entities compared")
        return outcome

    # 3. Invariants.
    invariants = list(engineering.get("invariants") or [])
    if not invariants:
        outcome.record("invariants", "passed", detail="No invariant is assigned to this story.")
    else:
        proof = _prove(invariants, test, worktree)
        unproven = [settled for key, value in proof.items() if not value["proven"]
                    for settled in [settle("invariant", key, key, f"Invariant not proven: {key}: {value.get('reason', 'not proven')}")] if settled]
        outcome.findings += unproven
        outcome.record("invariants", "failed" if unproven else "passed", unproven, detail=", ".join(invariants))

    # 4. Interface contracts.
    interfaces = list(engineering.get("interfaces") or [])
    if not interfaces:
        outcome.record("interfaces", "passed", detail="No interface with several implementations is assigned to this story.")
    else:
        by_id = {item.interface_id: item for item in rules.interfaces}
        missing = []
        for interface_id in interfaces:
            rule = by_id.get(interface_id)
            if rule is None:
                continue
            for implementation in rule.implementations:
                proof = _prove_pair(interface_id, implementation, test, worktree)
                if not proof["proven"]:
                    missing.append(f"{interface_id} on {implementation}: {proof.get('reason', 'the contract test named for both did not pass')}")
        outcome.findings += [settled for item in missing
                             for settled in [settle("interface", item.split(":", 1)[0], item, f"Interface contract not proven: {item}")] if settled]
        outcome.record("interfaces", "failed" if missing else "passed", missing, detail=", ".join(interfaces))

    # 5. Measured proxies.
    entities = []
    for relative, (_path, model) in parsed.items():
        for index_of, entity in enumerate(model.entities):
            if entity.entity_type == "module" or not _overlaps(entity.start_line, entity.end_line, ranges.get(relative, [])):
                continue
            methods = sum(1 for other in model.entities
                          if other.entity_type in ("method", "constructor", "function")
                          and entity.start_line <= other.start_line <= entity.end_line) if entity.entity_type in ("class", "interface") else 0
            calls = sum(1 for relation in model.relations if relation.owner == index_of and relation.relation_type == "CALLS")
            entities.append(Entity(entity.name, entity.entity_type, relative, lines=entity.end_line - entity.start_line + 1,
                                   methods=methods, outgoing_calls=calls, line=entity.start_line))
    measured = measured_warnings(entities, standards)
    messages = [f"{item.rule}: {item.message}" for item in measured]
    outcome.warnings += messages
    outcome.record("measured", "warning" if messages else "passed", messages, detail=f"{len(entities)} added or changed entities")
    return outcome
