"""The Research Dossier (RESEARCH.md §4, §8, §9).

Canonical JSON built from the session's records plus the Researcher's narrative sections; Markdown generated from it
deterministically (the same JSON always gives byte-identical Markdown). Both are written to
``docs/dridh/research/NNN-TITLE/001-RESEARCH-DOSSIER.{md,json}`` and the Markdown is registered in the document
repository as the canonical document type ``research_dossier``: every generated revision is a document revision with
its hash.

* A dossier is generated only from an OPEN session whose mechanical validation passes; the session then moves to
  IN_REVIEW. A paused session never produces a dossier.
* Decisions are human-only (``dridh research approve | reject | request-changes``), recorded as RESEARCH_DECISION on
  subject RESEARCH_DOSSIER, bound to the exact revision and its hash. An approved revision never changes.
  Request-changes reopens the session; the next dossier is a new revision needing its own decision.
* A revision is **stale** when evidence it cites is STALE, or SUPERSEDED by a revision with different content.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import dridh
from dridh.common.errors import DridhError, ErrorCode
from dridh.research import calculator, evidence, findings, sessions
from dridh.state.documents import DocumentRepository
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.documents_layout import DOCS_ROOT
from dridh.workspace.layout import WorkspaceInfo

STANDARDS_VERSION = "research-1.0"
DOCUMENT_TYPE = "research_dossier"
DOSSIER_NAME = "001-RESEARCH-DOSSIER"
SCHEMA = "dridh.research.dossier/1"
COMMON_SECTIONS = ("brief", "method", "analysis", "conclusions")
MODE_SECTIONS = {
    "codebase": ("code_locations",),
    "problem": ("symptoms", "hypotheses", "observations", "verified_cause"),
    "build_vs_buy": ("scorecard",),
    "comparison": ("scorecard", "sensitivity"),
    "technology": ("compatibility", "limitations", "maintenance"),
    "feasibility": ("effort", "dependencies", "cost_assumptions", "risks"),
    "market": ("segments", "demand_indicators", "growth_assumptions"),
    "competitive": ("segments", "competitors"),
}
VALIDATION_NOTE = ("Mechanical validation proves what Dridh can check: every cited evidence ID exists at its revision, "
                   "each capture still matches its hash, every quoted excerpt is in its capture, calculations reproduce, "
                   "and required parts are present. It does not prove a source is true or that an excerpt fully "
                   "supports the claim built on it; that is the reviewer's judgement (Jev may advise; it never decides).")


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED) -> DridhError:
    return DridhError(code, message, details=details)


def folder_path(folder: str) -> str:
    return f"{DOCS_ROOT}/research/{folder}"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# ----------------------------------------------------------------------------------------------- the JSON


def _evidence_register(connection: sqlite3.Connection, workspace: WorkspaceInfo, cited: set[tuple[str, int]],
                       session_id: str) -> list[dict[str, Any]]:
    register = []
    for evidence_id, revision in sorted(cited):
        record = evidence.get(connection, workspace, evidence_id, revision, verify=True)
        register.append({
            "evidence_id": evidence_id, "revision": revision, "type": record["type"], "source": record["source"],
            "content_sha256": record["content_sha256"], "captured_at": record["captured_at"],
            "captured_in": record["session_id"], "reused": record["session_id"] != session_id,
            "uncommitted": record["uncommitted"], "succession": record["succession"],
            "freshness": record["freshness"]["state"],
            "excerpts": [{"id": e["id"], "locator": e["locator"], "text": e["text"]} for e in record["excerpts"]],
        })
    return register


def build(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, sections: dict[str, Any],
          *, model: dict[str, Any] | None = None) -> dict[str, Any]:
    """The canonical dossier JSON (sorted keys, stable order). ``sections`` are the Researcher's narrative parts."""
    row = sessions.get(connection, session_id)
    plan = sessions.current_plan(connection, session_id)
    found = findings.list_findings(connection, session_id)
    contradictions = findings.list_contradictions(connection, session_id)
    calc_ids = sorted({n["calculation"] for f in found for n in f["numbers"] if n.get("calculation")})
    calculations = [calculator.get_calculation(connection, session_id, c) for c in calc_ids]
    cited = {(e["evidence_id"], e["revision"]) for f in found for e in f["evidence"]}
    register = _evidence_register(connection, workspace, cited, session_id)
    limitations = findings._texts(sections.get("limitations"))
    for item in register:
        if item["uncommitted"]:
            limitations.append(f"{item['evidence_id']}@{item['revision']} is uncommitted code (not in any commit).")
        if item["freshness"] == "STALE":
            limitations.append(f"{item['evidence_id']}@{item['revision']} has changed since it was captured.")
    for finding in found:
        limitations += [f"{finding['finding_id']}: {text}" for text in finding["limitations"]]
        if finding["classification"] == "UNVERIFIED":
            limitations.append(f"{finding['finding_id']} is unverified: {finding['why_unverified']}")
    validation = findings.validate(connection, workspace, session_id)
    from dridh.research import comparison, search

    sections = dict(sections)
    card = comparison.latest_scorecard(connection, session_id)
    if card is not None:
        sections["scorecard"] = card
        sections.setdefault("sensitivity", [
            f"{s['criterion']} {s['weight_change']} points: leader {s['leader']}{' (changes)' if s['leader_changes'] else ''}"
            for s in card.get("sensitivity", [])])
    found_by = search.discoveries(connection, session_id)
    if found_by:
        sections["discovery"] = [f"{d['discovery_id']}: \"{d['query']}\" via {d['provider']} on {d['searched_at'][:19]}"
                                 f"{' (fallback)' if d['fallback_used'] else ''}: {len(d['results'])} results" for d in found_by]
    if any(e["type"] == "WEB" and e["source"].get("via_proxy") for e in register):
        limitations.append("Some web pages were captured through the configured proxy; the proxy resolved their names.")
    if any(e["source"].get("authenticated") for e in register):
        limitations.append("GitHub metadata was read with the configured token (authenticated access).")
    return {
        "schema": SCHEMA,
        "standards_version": STANDARDS_VERSION,
        "session": {"id": session_id, "question": row["question"], "mode": row["mode"], "folder": row["folder"]},
        "plan": plan,
        "sections": {key: sections.get(key) for key in sorted(set(sections) - {"limitations"})},
        "findings": found,
        "withdrawn_findings": [{"finding_id": f["finding_id"], "claim": f["claim"], **f["withdrawn"]}
                               for f in findings.list_findings(connection, session_id, withdrawn=True)],
        "contradictions": contradictions,
        "calculations": calculations,
        "evidence": register,
        "limitations": limitations,
        "validation": {"mechanical": {k: validation[k] for k in ("ok", "problems", "warnings")}, "note": VALIDATION_NOTE},
        "reproducibility": {
            "dridh_version": dridh.__version__, "research_standards": STANDARDS_VERSION, "researcher_model": model or {},
            "plan_revision": plan["revision"] if plan else None,
            "evidence": [{"id": f"{e['evidence_id']}@{e['revision']}", "content_sha256": e["content_sha256"]} for e in register],
            "calculation_engine": calculator.ENGINE_VERSION, "validated_at": validation["validated_at"],
        },
    }


def _check_sections(mode: str, sections: dict[str, Any]) -> list[str]:
    missing = [key for key in (*COMMON_SECTIONS, *MODE_SECTIONS.get(mode, ())) if not sections.get(key)]
    return [f"the {key.replace('_', ' ')} section is missing" for key in missing]


# ------------------------------------------------------------------------------------------- the Markdown


def _cell(text: Any) -> str:
    return str(text).replace("|", "\\|").replace("\n", " ")


def _researcher(model: dict[str, Any]) -> str:
    """The Researcher's model as disclosed: the stored disclosure lists recipients; older records named it directly."""
    item = next((r for r in model.get("recipients") or [] if r.get("role") == "dridh/researcher"), model)
    return f"{item.get('model') or 'unknown'} via {item.get('provider') or 'unknown'}" + (
        f" ({item['label']})" if item.get("label") else "")


def _item(item: Any) -> str:
    """One list item in words: a code location as `path` lines a-b: description, other records as key: value pairs."""
    if not isinstance(item, dict):
        return str(item)
    if item.get("path"):
        lines = item.get("lines")
        span = f" lines {lines[0]}-{lines[1]}" if isinstance(lines, list) and len(lines) == 2 else ""
        return f"`{item['path']}`{span}" + (f": {item['description']}" if item.get("description") else "")
    return "; ".join(f"{key}: {item[key]}" for key in sorted(item))


def _block(value: Any) -> list[str]:
    if isinstance(value, dict) and value.get("engine_version", "").startswith("dridh-scorecard"):
        from dridh.research.comparison import scorecard_markdown

        return scorecard_markdown(value)
    if isinstance(value, list):
        return [f"- {_item(item)}" for item in value] or ["- (none)"]
    if isinstance(value, dict):
        return [f"- **{key}:** {value[key]}" for key in sorted(value)]
    return [str(value)]


MODE_NAMES = {"codebase": "Codebase investigation", "problem": "Problem investigation", "comparison": "Comparison",
              "technology": "Technology assessment", "feasibility": "Feasibility study", "build_vs_buy": "Build versus buy",
              "market": "Market research", "competitive": "Competitive analysis"}
CONFIDENCE = {"VERIFIED": "Verified: the captured source says this",
              "CORROBORATED": "Corroborated: independent sources agree",
              "INFERRED": "Inferred: a conclusion drawn from the evidence",
              "CONTESTED": "Contested: the sources disagree",
              "UNVERIFIED": "Not verified: the evidence is not enough"}
SHORT_CONFIDENCE = {"VERIFIED": "Verified", "CORROBORATED": "Corroborated", "INFERRED": "Inferred",
                    "CONTESTED": "Contested", "UNVERIFIED": "Not verified"}
_LANG = {".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "js", ".jsx": "jsx", ".go": "go", ".java": "java",
         ".rb": "ruby", ".rs": "rust", ".kt": "kotlin", ".cs": "csharp", ".sql": "sql", ".yaml": "yaml", ".yml": "yaml",
         ".json": "json", ".md": "markdown", ".sh": "bash"}
RESOLVING = ("VERIFIED", "CORROBORATED", "INFERRED")


def _span(lines: Any) -> str:
    return f"lines {lines[0]}–{lines[1]}" if isinstance(lines, list) and len(lines) == 2 and lines[0] != lines[1] else (
        f"line {lines[0]}" if isinstance(lines, list) and lines else "")


def _excerpt_of(dossier: dict[str, Any], ref: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """The evidence item and the excerpt a reference (``EV-001.2@1``) names."""
    excerpt_id, _, revision = ref.partition("@")
    evidence_id = excerpt_id.rsplit(".", 1)[0]
    item = next((e for e in dossier["evidence"] if e["evidence_id"] == evidence_id and str(e["revision"]) == (revision or "1")), None)
    excerpt = next((x for x in (item or {}).get("excerpts", []) if x["id"] == excerpt_id), None)
    return item, excerpt


def _where(item: dict[str, Any] | None, excerpt: dict[str, Any] | None) -> str:
    """Where a piece of evidence comes from, in words: a file and its lines, a commit, or a web page."""
    if item is None:
        return "an evidence record not in this dossier"
    source = item["source"]
    if item["type"] == "CODE" and source.get("kind") == "commit":
        return f"commit {str(source.get('commit'))[:7]} in {source.get('repository')}"
    if item["type"] == "CODE":
        lines = (excerpt or {}).get("locator", {}).get("lines") or source.get("lines")
        return f"`{source.get('path')}` {_span(lines)}".strip() + (" (uncommitted)" if item.get("uncommitted") else "")
    title = source.get("title") or source.get("final_url") or source.get("url", "")
    return f"{title} ({source.get('registered_domain') or 'web page'})"


def _quoted(item: dict[str, Any] | None, excerpt: dict[str, Any] | None) -> list[str]:
    """The cited words themselves: code in a fenced block, web text as a quotation."""
    if item is None or excerpt is None:
        return []
    text = excerpt["text"].rstrip("\n")
    rows = text.split("\n")
    if len(rows) > 25:
        rows = [*rows[:25], "…"]
    if item["type"] == "CODE":
        language = _LANG.get(Path(str(item["source"].get("path", ""))).suffix.lower(), "")
        return [f"```{language}", *rows, "```"]
    return [f"> {row}" if row else ">" for row in rows]


def _number(dossier: dict[str, Any], number: dict[str, Any]) -> str:
    if number.get("calculation"):
        calc = next((c for c in dossier["calculations"] if c["calculation_id"] == number["calculation"]), None)
        what = f"calculated below ({calc['metric']})" if calc and calc.get("metric") else "calculated below"
    else:
        what = f"read in {_where(*_excerpt_of(dossier, number['observation']))}"
    return f"{number['value']} {number['unit']}, {what}"


def render(dossier: dict[str, Any]) -> str:
    """Deterministic Markdown from the canonical JSON, written to be read: the answer first, the findings in plain words
    with the code or text they rest on, and the identifiers and hashes only in the appendices at the end."""
    session, sections = dossier["session"], dossier["sections"]
    reproducibility = dossier["reproducibility"]
    found = dossier["findings"]
    lines = [f"# {session['question']} — Research Dossier", "",
             f"> **Research Standards:** {dossier['standards_version']}  ",
             f"> **Kind of research:** {MODE_NAMES.get(session['mode'], session['mode'])}  ",
             f"> **Research session:** {session['id']}  ",
             f"> **Last updated:** {str(reproducibility['validated_at'])[:10]}  ",
             "> **Status:** for the person's review; the decision is recorded by Dridh, not in this file", ""]

    def section(title: str, body: list[str]) -> None:
        lines.extend([f"## {title}", "", *body, ""])

    # 1. The answer first.
    section("Summary", _block(sections.get("brief", "")))
    section("Recommendation", [*_block(sections.get("conclusions", "")), "",
                               "_This is judgement, kept apart from the findings below._"])

    # 2. What the research established, at a glance.
    if found:
        table = ["| # | Finding | Confidence | Based on |", "|---|---|---|---|"]
        for f in found:
            where = "; ".join(dict.fromkeys(_where(*_excerpt_of(dossier, e["ref"])) for e in f["evidence"])) or "no captured source"
            table.append(f"| {f['finding_id']} | {_cell(f['claim'])} | {SHORT_CONFIDENCE.get(f['classification'], f['classification'])} | {_cell(where)} |")
        section("What we found", table)
    else:
        section("What we found", ["No findings were recorded."])
    unresolved = [f for f in found if f["classification"] in ("CONTESTED", "UNVERIFIED")]
    if unresolved:
        section("Needs your attention", [f"- **{f['finding_id']}** ({SHORT_CONFIDENCE[f['classification']].lower()}): "
                                         f"{f['claim']}" + (f" Why: {f['why_unverified']}" if f.get("why_unverified") else "")
                                         for f in unresolved])

    # 3. Each finding with what it rests on.
    body: list[str] = []
    for f in found:
        body += [f"### {f['finding_id']}: {f['claim']}", "", f"**Confidence:** {CONFIDENCE.get(f['classification'], f['classification'])}", ""]
        for cited in f["evidence"]:
            item, excerpt = _excerpt_of(dossier, cited["ref"])
            body += [f"From {_where(item, excerpt)}:", "", *_quoted(item, excerpt), ""]
        if f.get("reasoning"):
            body += [f"**Why:** {f['reasoning']}", ""]
        if f.get("independence"):
            body += [f"**Independent sources:** {f['independence']['qualified_by']['reason']}", ""]
        if f.get("numbers"):
            body += ["**Numbers:**", *[f"- {_number(dossier, n)}" for n in f["numbers"]], ""]
        if f.get("assumptions"):
            body += ["**Assumes:**", *[f"- {a}" for a in f["assumptions"]], ""]
    if body:
        section("Findings in detail", body)

    # 4. The questions and how they were answered.
    plan = dossier.get("plan") or {}
    questions = plan.get("questions", [])
    if questions:
        rows = ["| Question | Answer |", "|---|---|"]
        for q in questions:
            by = [f["finding_id"] for f in found if f.get("question") == q and f["classification"] in RESOLVING]
            rows.append(f"| {_cell(q)} | {'Answered by ' + ', '.join(by) if by else 'Still open'} |")
        section("Questions investigated", rows)
    section("Analysis", _block(sections.get("analysis", "")))
    for key, title in (("code_locations", "Where in the code"), ("symptoms", "Symptoms"), ("hypotheses", "Hypotheses"),
                       ("observations", "Observations"), ("experiments", "Experiments"), ("verified_cause", "Verified cause"),
                       ("scorecard", "Scorecard"), ("sensitivity", "Sensitivity"), ("compatibility", "Compatibility"),
                       ("maintenance", "Maintenance"), ("effort", "Effort"), ("dependencies", "Dependencies"),
                       ("cost_assumptions", "Cost assumptions"), ("risks", "Risks"), ("segments", "Segments"),
                       ("demand_indicators", "Demand indicators"), ("growth_assumptions", "Growth assumptions"),
                       ("competitors", "Competitors"), ("discovery", "How sources were found")):
        if sections.get(key):
            section(title, _block(sections[key]))
    if dossier["calculations"]:
        calc = []
        for record in dossier["calculations"]:
            calc += [f"**{record.get('metric') or record['calculation_id']}:** `{record['formula']}` = "
                     f"{record['output']['value']} {record['output']['unit']}"
                     + (" (uses assumptions)" if record["uses_assumption"] else "")
                     + (" (conservative bounds)" if record.get("conservative_bounds") else ""), ""]
            for i in record["inputs"]:
                origin = (f"from {_where(*_excerpt_of(dossier, i['evidence_ref']))}" if i.get("evidence_ref")
                          else f"assumed: {i.get('rationale', '')}")
                calc.append(f"- {i['name']} = {i['used']['value']} {i['used']['unit']}, {origin}")
            calc.append("")
        section("Calculations", [*calc, "_Dridh computed these exactly from the inputs shown; nothing was estimated._"])
    if dossier["contradictions"]:
        section("Where sources disagree", [f"- {c['description']} ({' versus '.join(', '.join(side) for side in c['sides'])})"
                                           for c in dossier["contradictions"]])
    section("Limitations and unknowns", _block(dossier["limitations"]) if dossier["limitations"] else ["None recorded."])
    section("How this research was done", [*_block(sections.get("method", "")), "",
                                           f"_What the checks prove:_ {dossier['validation']['note']}"])

    # 5. Appendices: identifiers, hashes and provenance, for checking and reproducing.
    rows = ["| Evidence | Source | Captured | State |", "|---|---|---|---|"]
    for item in dossier["evidence"]:
        source = item["source"]
        if item["type"] == "CODE" and source.get("kind") != "commit":
            origin = f"{source.get('repository')}: {_where(item, None)} at commit {str(source.get('commit') or 'none')[:7]}"
        elif item["type"] == "CODE":
            origin = _where(item, None)
        else:
            origin = (f"{source.get('final_url') or source.get('url', '')} ({source.get('registered_domain')}, owner "
                      f"{source.get('owner') or 'unknown'}{', via proxy' if source.get('via_proxy') else ''}"
                      f"{', published ' + str(source['published']) if source.get('published') else ''})")
        state = ", ".join(s for s in (item["succession"].lower(), item["freshness"].lower(),
                                      "uncommitted" if item["uncommitted"] else "", "reused" if item["reused"] else "") if s)
        rows.append(f"| {item['evidence_id']} | {_cell(origin)} | {item['captured_at'][:16].replace('T', ' ')} | {state} |")
    section("Appendix A: Evidence register", rows)
    if found:
        graph = ["```mermaid", "graph LR"]
        for f in found:
            node = f["finding_id"].replace("-", "")
            graph.append(f'  {node}["{f["finding_id"]} {SHORT_CONFIDENCE.get(f["classification"], "")}"]')
            for eid, rev in sorted({(e["evidence_id"], e["revision"]) for e in f["evidence"]}):  # one edge per capture
                item = next((x for x in dossier["evidence"] if x["evidence_id"] == eid and x["revision"] == rev), None)
                label = str(item["source"].get("path") or eid) if item else eid
                graph.append(f'  {node} --> {eid.replace("-", "")}_{rev}["{label}"]')
        section("Appendix B: Evidence map", [*graph, "```"])
    if dossier.get("withdrawn_findings"):
        section("Appendix C: Withdrawn findings", [f"- **{w['finding_id']}:** {w['claim']} _Withdrawn because:_ {w['reason']}"
                                                   for w in dossier["withdrawn_findings"]])
    model = reproducibility["researcher_model"]
    section("Appendix D: Reproducibility", [
        f"- Dridh {reproducibility['dridh_version']}, Research Standards {reproducibility['research_standards']}, "
        f"calculation engine {reproducibility['calculation_engine']}",
        f"- Researcher model: {_researcher(model)}",
        f"- Plan revision {reproducibility['plan_revision']}, validated {str(reproducibility['validated_at'])[:19]}",
        "- Content hashes (SHA-256) of the captured evidence:",
        *[f"  - {e['id']}: `{e['content_sha256']}`" for e in reproducibility["evidence"]],
    ])
    return "\n".join(lines).rstrip() + "\n"


# -------------------------------------------------------------------------------------------- generation


def _recheck_cited(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> None:
    from dridh.workspace import repositories

    cited = sorted({e["evidence_id"] for f in findings.list_findings(connection, session_id) for e in f["evidence"]})
    if cited:
        roots = {r.name: r.root for r in repositories.repositories(workspace)}
        evidence.check_freshness(connection, workspace, roots, cited)


def generate(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, sections: dict[str, Any],
             actor: str, model: dict[str, Any] | None = None) -> dict[str, Any]:
    """`research.generate`: build, check, write and register a new dossier revision; the session goes IN_REVIEW."""
    row = sessions.get(connection, session_id)
    if row["state"] != "OPEN":
        raise _error("A dossier is generated only from an open session.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    _recheck_cited(connection, workspace, session_id)  # freshness is re-checked now, also for evidence reused from earlier sessions
    dossier = build(connection, workspace, session_id, sections, model=model or json.loads(row["model_json"] or "{}"))
    problems = [p["message"] for p in dossier["validation"]["mechanical"]["problems"]] + _check_sections(row["mode"], sections)
    if problems:
        raise _error("The dossier cannot be generated until mechanical validation passes.", *problems)
    body = canonical_json(dossier)
    markdown = render(dossier)
    folder = folder_path(row["folder"])
    relative = f"{folder}/{DOSSIER_NAME}.md"
    root = Path(workspace.project_root)
    _atomic_write(root / folder / f"{DOSSIER_NAME}.json", json.dumps(dossier, indent=2, sort_keys=True, ensure_ascii=False) + "\n")
    _atomic_write(root / relative, markdown)
    revision_record, _ = DocumentRepository(connection, workspace.workspace_id).record_revision(
        relative_path=relative, document_type=DOCUMENT_TYPE, content=markdown, standards_version=STANDARDS_VERSION,
        source_path=relative)
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_dossier WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
    digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    connection.execute("INSERT INTO research_dossier (session_id, revision, document_revision_id, relative_path, markdown_sha256, "
                       "json_sha256, dossier_json, plan_revision, generated_by, generated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, revision, revision_record.id, relative, digest,
                        hashlib.sha256(body.encode("utf-8")).hexdigest(), body,
                        dossier["reproducibility"]["plan_revision"], actor, utc_now()))
    connection.execute("UPDATE research_session SET state='IN_REVIEW', updated_at=? WHERE id=?", (utc_now(), session_id))
    sessions._event(connection, session_id, "dossier_generated", actor, from_state="OPEN", to_state="IN_REVIEW",
                    detail={"revision": revision, "sha256": digest})
    append_ledger(connection, "RESEARCH_DOSSIER_GENERATED", actor,
                  {"session_id": session_id, "revision": revision, "markdown_sha256": digest})
    return latest_dossier(connection, session_id) or {}


# ------------------------------------------------------------------------------------------ status, stale


def _decision(connection: sqlite3.Connection, session_id: str, document_revision_id: str) -> sqlite3.Row | None:
    return connection.execute("SELECT * FROM human_decision WHERE decision_type='RESEARCH_DECISION' AND subject_kind="
                              "'RESEARCH_DOSSIER' AND subject_id=? AND revision_id=? ORDER BY created_at DESC, rowid DESC "
                              "LIMIT 1", (session_id, document_revision_id)).fetchone()


def stale_reasons(connection: sqlite3.Connection, dossier: dict[str, Any]) -> list[str]:
    """Evidence the revision cites that is STALE, or SUPERSEDED by a revision with different content (§5.2)."""
    reasons = []
    for item in dossier.get("evidence", []):
        latest = connection.execute("SELECT MAX(revision) FROM research_evidence_revision WHERE evidence_id=?",
                                    (item["evidence_id"],)).fetchone()[0]
        if latest and latest > item["revision"]:
            newer = connection.execute("SELECT content_sha256 FROM research_evidence_revision WHERE evidence_id=? AND "
                                       "revision=?", (item["evidence_id"], latest)).fetchone()[0]
            if newer != item["content_sha256"]:
                reasons.append(f"{item['evidence_id']}@{item['revision']} is superseded by revision {latest}")
        fresh = connection.execute("SELECT freshness FROM research_freshness_check WHERE evidence_id=? AND revision=? "
                                   "ORDER BY id DESC LIMIT 1", (item["evidence_id"], item["revision"])).fetchone()
        if fresh is not None and fresh[0] == "STALE":
            reasons.append(f"{item['evidence_id']}@{item['revision']} has changed since it was captured")
    return reasons


def dossier_revisions(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    out = []
    for row in connection.execute("SELECT * FROM research_dossier WHERE session_id=? ORDER BY revision", (session_id,)):
        decided = _decision(connection, session_id, row["document_revision_id"])
        status = {"APPROVED": "APPROVED", "REJECTED": "REJECTED", "CHANGES_REQUESTED": "CHANGES_REQUESTED"}.get(
            decided["decision"] if decided else "", "IN_REVIEW")
        body = json.loads(row["dossier_json"])
        stale = stale_reasons(connection, body)
        out.append({"revision": row["revision"], "path": row["relative_path"], "status": status,
                    "markdown_sha256": row["markdown_sha256"], "json_sha256": row["json_sha256"],
                    "document_revision_id": row["document_revision_id"], "generated_at": row["generated_at"],
                    "stale": bool(stale), "stale_reasons": stale,
                    "decision": None if decided is None else {"decision": decided["decision"], "by": decided["actor_name"],
                                                              "at": decided["created_at"], "reason": decided["reason"]}})
    return out


def dossier_json(connection: sqlite3.Connection, session_id: str, revision: int) -> dict[str, Any]:
    row = connection.execute("SELECT dossier_json FROM research_dossier WHERE session_id=? AND revision=?",
                             (session_id, revision)).fetchone()
    if row is None:
        raise _error("No such dossier revision.", f"{session_id} revision {revision}")
    return json.loads(row[0])


def latest_dossier(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    revisions = dossier_revisions(connection, session_id)
    return revisions[-1] if revisions else None


def refuse_stale_approval(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> None:
    """A dossier whose cited evidence is stale cannot be approved: freshness is checked again now, and a stale dossier
    can only be sent back for changes (the Researcher re-captures and regenerates) or rejected. Call in a write
    transaction; the freshness check is recorded."""
    _recheck_cited(connection, workspace, session_id)
    current = latest_dossier(connection, session_id)
    if current is not None and current["stale"]:
        from dridh.state.store import RecordedRefusal

        raise RecordedRefusal(ErrorCode.INVALID_TRANSITION,  # the freshness check stays recorded; no decision is
                              "Approval is blocked while cited evidence is stale. Request changes so the Researcher "
                              "re-captures the evidence and regenerates the dossier, or reject it.",
                              details=tuple(current["stale_reasons"]),
                              recovery="Request changes or reject the dossier; approve the regenerated revision.")


def confirmation_text(session_id: str, dossier: dict[str, Any], decision: str) -> str:
    verb = {"APPROVED": "approve", "REJECTED": "reject", "CHANGES_REQUESTED": "request changes"}[decision]
    return f"{verb} {session_id} revision {dossier['revision']} {dossier['markdown_sha256'][:12]}"


def decide(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, decision: str, reviewer: str,
           reason: str = "", expected_revision: int | None = None, expected_sha256: str | None = None,
           source: str | None = None) -> dict[str, Any]:
    """Record a person's decision on the dossier revision in review (§9). The caller has taken the typed confirmation,
    which names the session, the revision and its hash; ``expected_*`` are what that confirmation named."""
    from dridh.approvals.human_approval import record_human_decision, refuse_agent_session

    refuse_agent_session()
    if decision not in ("APPROVED", "REJECTED", "CHANGES_REQUESTED"):
        raise _error("Unknown decision.", decision)
    row = sessions.get(connection, session_id)
    dossier = latest_dossier(connection, session_id)
    if dossier is None or row["state"] != "IN_REVIEW" or dossier["status"] != "IN_REVIEW":
        raise _error("There is no dossier revision in review for this session.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    if (expected_revision is not None and expected_revision != dossier["revision"]) or (
            expected_sha256 is not None and not dossier["markdown_sha256"].startswith(expected_sha256)):
        raise _error("The confirmation names another dossier revision; nothing was recorded.",
                     f"in review: revision {dossier['revision']} {dossier['markdown_sha256'][:12]}",
                     code=ErrorCode.APPROVAL_REQUIRED)
    path = Path(workspace.project_root) / dossier["path"]
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != dossier["markdown_sha256"]:
        raise _error("The dossier file was changed outside Dridh, so it cannot be decided on.", dossier["path"],
                     code=ErrorCode.APPROVAL_REQUIRED)
    if decision != "APPROVED" and not reason.strip():
        raise _error("Rejecting or requesting changes needs a reason.")
    if decision == "APPROVED":
        refuse_stale_approval(connection, workspace, session_id)
    decision_id = record_human_decision(
        connection, workspace.workspace_id, decision_type="RESEARCH_DECISION", reviewer=reviewer, decision=decision,
        subject_kind="RESEARCH_DOSSIER", subject_id=session_id, revision_id=dossier["document_revision_id"],
        content_sha256=dossier["markdown_sha256"], reason=reason.strip(), source=source)
    to = {"APPROVED": "APPROVED", "REJECTED": "REJECTED", "CHANGES_REQUESTED": "OPEN"}[decision]
    connection.execute("UPDATE research_session SET state=?, updated_at=? WHERE id=?", (to, utc_now(), session_id))
    sessions._event(connection, session_id, decision.lower(), f"human:{reviewer}", from_state="IN_REVIEW", to_state=to,
                    detail={"revision": dossier["revision"], "decision_id": decision_id})
    return {"decision_id": decision_id, **(latest_dossier(connection, session_id) or {}), "session_state": to}
