"""The report for people: written by the Report Writer from the records, checked and put together by Dridh.

* The writer sees only the records (``research.report.context``) and returns a structured text (``research.report.write``). It adds no facts.
* Dridh checks it before it is kept: every reference exists; what is not proven is worded as such or stands under "What we could not find"; every
  number matches a recorded one; every question is answered or said to be open; every part of its kind is there.
* Dridh then puts the report together, always in the same order, with tables and charts drawn only from recorded data. One research has one report,
  also when it combines several kinds: a chapter for each, and "How it fits together".
* Every revision is a file of its own that never changes; the person approves one by its hash.
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import question as questions
from dridh.research import remembered
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

REPORT_NAME = "002-RESEARCH-REPORT"
REPORTS_FOLDER = "reports"  # every report revision, as written
SENSITIVITY = 10  # points a weight moves in the sensitivity check (comparison.SENSITIVITY_POINTS)
_ID = r"(?:Q\d+-F\d+|(?:CAL|EST)-\d{3,})"
REF = re.compile(rf"\[{_ID}(?:\s*,\s*{_ID})*\]")
REF_TOKEN = re.compile(_ID)
SAID = ("according to", "one source", "a single source", "reports that", "says that", "claims")  # words for what only one place says
# 1,234,567 and 12,34,567 (Indian grouping) are both read; so are 1.8M, 5 million, 12 lakh and 3 crore
NUMBER = re.compile(r"(?<![\w.])[$€£₹]?(\d{1,2}(?:,\d{2})+,\d{3}|\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?"
                    r"\s*(%|k|K|M|bn|B|[Tt]housand|[Mm]illion|[Bb]illion|[Ll]akhs?|[Ll]acs?|[Cc]rores?|[Cc]r)?(?![\w])")
SCALES = {"k": 1_000, "K": 1_000, "thousand": 1_000, "M": 1_000_000, "million": 1_000_000, "bn": 1_000_000_000, "B": 1_000_000_000,
          "billion": 1_000_000_000, "lakh": 100_000, "lac": 100_000, "crore": 10_000_000, "cr": 10_000_000}
CURRENCY_BEFORE = re.compile(r"(?:\b(INR|USD|EUR|GBP)|\b(Rs)\.?)\s*$")
HEDGES = ("suggest", "likely", "appear", "conclude", "conclusion", "infer", "probabl", "indicat", "our judgement",
          "our reading", "seems", "may ", "might", "could")
SURE = ("high", "medium", "low")
VERDICTS = {"fits": "Fits", "fits_with_conditions": "Fits with conditions", "does_not_fit": "Does not fit", "unknown": "Unknown"}
CLASS_WORDS = {"VERIFIED": "the source says this", "CORROBORATED": "independent sources agree",
               "INFERRED": "our conclusion from the evidence", "CONTESTED": "sources disagree", "UNVERIFIED": "not confirmed"}

# The parts of each kind of research, in order: (id, title, who writes it). "agent" parts are paragraphs the report
# agent writes; "auto" parts are drawn by Dridh from recorded data and appear only when there is data for them.
FORMATS: dict[str, list[tuple[str, str, str]]] = {
    "build_vs_buy": [("long_list", "From every option to the short list", "auto"), ("options", "The options", "agent"), ("compare", "What counts, and why", "auto"), ("matrix", "Option against criteria", "auto"),
                     ("scores", "Scores", "auto"), ("sensitivity", "How sensitive the lead is", "auto"), ("cost", "Cost", "auto"),
                     ("positions", "Positioning", "auto"), ("conditions", "Blockers and conditions", "agent"),
                     ("risks", "Risks", "agent"), ("phasing", "Phasing", "agent"), ("phases", "Phases", "auto"), ("timeline", "Timeline", "auto")],
    "comparison": [("long_list", "From every option to the short list", "auto"), ("options", "The options", "agent"), ("compare", "What counts, and why", "auto"), ("matrix", "Option against criteria", "auto"),
                   ("scores", "Scores", "auto"), ("sensitivity", "How sensitive the lead is", "auto"), ("cost", "Cost", "auto"),
                   ("positions", "Positioning", "auto"), ("conditions", "Blockers and conditions", "agent"),
                   ("risks", "Risks", "agent"), ("timeline", "Timeline", "auto"), ("phases", "Phases", "auto")],
    "codebase": [("overview", "Overview", "agent"), ("architecture", "Architecture", "auto"), ("flow", "How it flows", "agent"),
                 ("sequence", "Step by step", "auto"),
                 ("change_points", "Where to change things", "agent"), ("surprises", "Surprises", "agent")],
    "problem": [("what_happens", "What happens", "agent"), ("timeline", "When it happened", "auto"), ("sequence", "Step by step", "auto"),
                ("cause_chain", "Why it happens", "auto"), ("why", "The cause", "agent"),
                ("where", "Where", "agent"), ("hypotheses", "Hypotheses tested", "agent"), ("fix", "How to fix it", "agent"),
                ("confirm_fix", "How to confirm the fix", "agent")],
    "technology": [("what_it_is", "What it is", "agent"), ("fit", "Fit", "agent"), ("limitations", "Limitations", "agent"),
                   ("cost", "Cost of adoption", "auto"), ("adoption", "What adopting it takes", "agent"), ("phases", "Adoption phases", "auto"),
                   ("timeline", "History", "auto"), ("alternatives", "Alternatives", "agent"), ("positions", "Positioning", "auto")],
    "feasibility": [("verdict", "Verdict", "agent"), ("what_it_takes", "What it takes", "agent"), ("cost", "Effort and cost", "auto"),
                    ("risks", "Risks and unknowns", "agent"), ("positions", "Risk matrix", "auto"), ("phases", "Phases", "auto"),
                    ("assumptions", "Cost assumptions", "agent"), ("next_step", "The smallest next step", "agent")],
    "market": [("segments", "Segments", "agent"), ("size", "Size and growth", "agent"), ("cost", "Estimates", "auto"), ("demand", "Demand signals", "agent"),
               ("timeline", "Timeline", "auto"), ("positions", "Positioning", "auto")],
    "competitive": [("landscape", "Landscape", "agent"), ("directory", "Competitor directory", "auto"), ("positions", "Positioning", "auto"),
                    ("capabilities", "Who does what", "agent"), ("timeline", "Timeline", "auto"), ("gaps", "Gaps", "agent")],
}

def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details[:20], recovery=recovery)


# ------------------------------------------------------------------------------------------------- reading


FOOTNOTE_MARKS = re.compile(r"\[\^\d+\](?:[ \t]*\[\^\d+\])*")
FOOTNOTE_LINE = re.compile(r"^\[\^(\d+)\]:\s*(.*)$")


def for_readers(markdown: str) -> str:
    """The report for readers that do not draw Markdown footnotes (both panels): each run of marks becomes one bracket,
    [1, 2], and the footnotes become a Notes list. The report file itself keeps its footnotes."""
    body, notes = [], []
    for line in markdown.splitlines():
        found = FOOTNOTE_LINE.match(line)
        if found:
            notes.append(f"- **{found.group(1)}** {found.group(2)}")
        else:
            body.append(FOOTNOTE_MARKS.sub(lambda m: " [" + ", ".join(re.findall(r"\[\^([^\]]+)\]", m.group(0))) + "]", line)
                        .replace("  [", " ["))
    while body and body[-1].strip() in ("", "---"):
        body.pop()
    return "\n".join(body + (["", "## Notes", "", *notes] if notes else [])) + "\n"


PAGE_CHARS = 24_000  # what one tool answer carries whole: the writer reads long records in pages of this size


def _json_size(value: Any) -> int:
    return len(json.dumps(value, sort_keys=True, ensure_ascii=False))


def _split(value: Any, limit: int) -> list[Any]:
    """Pieces of `value`, each at most `limit` characters as JSON, that put back together are `value`: a list is cut between
    its items, a dict between its keys; one item or value that is still too long is cut in its own parts (a long text is
    cut into chunks marked `[part i of n]`, in order)."""
    if _json_size(value) <= limit:
        return [value]
    if isinstance(value, list):
        pieces: list[Any] = []
        group: list[Any] = []
        for item in value:
            if _json_size(item) > limit:
                if group:
                    pieces.append(group)
                    group = []
                pieces.extend([part] for part in _split(item, limit - 2))
                continue
            if group and _json_size([*group, item]) > limit:
                pieces.append(group)
                group = []
            group.append(item)
        if group:
            pieces.append(group)
        return pieces
    if isinstance(value, dict):
        pieces = []
        group_d: dict[str, Any] = {}
        for key, item in value.items():
            if _json_size({key: item}) > limit:
                anchor = {k: v for k, v in value.items() if (k == "id" or k.endswith("_id")) and k != key}  # who the part belongs to
                if group_d and set(group_d) - set(anchor):  # keys that are only the anchor ride with every part instead
                    pieces.append(group_d)
                group_d = {}
                room = limit - len(json.dumps(key)) - len(json.dumps(anchor)) - 4
                pieces.extend({**anchor, key: part} for part in _split(item, room))
                continue
            if group_d and _json_size({**group_d, key: item}) > limit:
                pieces.append(group_d)
                group_d = {}
            group_d[key] = item
        if group_d:
            pieces.append(group_d)
        return pieces
    text = str(value)
    size = max(limit - 40, 1000)
    chunks = [text[i:i + size] for i in range(0, len(text), size)]
    return [f"[part {n} of {len(chunks)}] {chunk}" for n, chunk in enumerate(chunks, start=1)]


def pages(dossier: dict[str, Any]) -> list[dict[str, Any]]:
    """The records in pages for `research.report.context`: each page's content is at most PAGE_CHARS, small keys are packed
    together, and each page says what it holds. Nothing is left out."""
    out: list[dict[str, Any]] = []
    packed: dict[str, Any] = {}

    def flush() -> None:
        nonlocal packed
        if packed:
            out.append({"what": ", ".join(packed), "content": packed})
            packed = {}

    for key, value in dossier.items():
        if _json_size({key: value}) <= PAGE_CHARS:
            if packed and _json_size({**packed, key: value}) > PAGE_CHARS:
                flush()
            packed[key] = value
            continue
        flush()
        parts = _split(value, PAGE_CHARS - len(json.dumps(key)) - 4)
        for n, part in enumerate(parts, start=1):
            what = f"{key}, part {n} of {len(parts)}"
            if isinstance(part, list) and part and isinstance(part[0], dict):
                ids = [str(item.get(next((k for k in item if k.endswith("_id") or k == "id"), ""), "")) for item in part]
                if ids and all(ids):
                    what = f"{key} {ids[0]} to {ids[-1]} ({n} of {len(parts)})"
            out.append({"what": what, "content": {key: part}})
    flush()
    return out


_records: dict[str, tuple[str, dict[str, Any], list[dict[str, Any]]]] = {}


def records(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    """Everything the report may use, as it is now: kept with each report, so a report can always be compared with what it rests on."""
    from dridh.research import sessions

    body = copy.deepcopy(_paged(connection, workspace, session_id)[0])
    body["work"]["usage"] = sessions.usage(connection, session_id)  # it grows with every turn and is no part of the pages
    return body


def _compact_source(src: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for k in ("url", "final_url", "title", "published", "repository", "path"):
        if src.get(k):
            out[k] = src[k]
    return out


def _for_writer(body: dict[str, Any]) -> dict[str, Any]:
    """Slimmed view sent via research.report.context pages: drops raw excerpt text and empty/internal fields so the writer
    reads ~10-15 pages instead of 70+, while keeping every ID, claim, number, unit, formula, input, URL, and trust label."""
    slim_findings = []
    for f in body.get("findings") or []:
        ev_ids = list(dict.fromkeys(str(e.get("evidence_id")) for e in f.get("evidence") or [] if e.get("evidence_id")))
        item: dict[str, Any] = {
            "finding_id": f["finding_id"], "question": f["question"], "claim": f["claim"],
            "classification": f["classification"], "proof": f.get("proof"), "judged": f.get("judged"),
        }
        if ev_ids:
            item["sources"] = ev_ids
        for k in ("about", "claim_kind", "proves", "numbers", "limitations", "assumptions", "needs", "why_unverified", "notes"):
            val = f.get(k)
            if val:
                item[k] = val
        slim_findings.append(item)
    slim_evidence = [
        {
            "evidence_id": e["evidence_id"],
            "type": e["type"],
            "source": _compact_source(e.get("source") or {}),
            "trust": e.get("trust"),
        }
        for e in body.get("evidence") or []
    ]
    slim_calcs = []
    for c in body.get("calculations") or []:
        slim_inputs = [
            {k: inp[k] for k in ("name", "value", "unit") if inp.get(k) is not None}
            for inp in c.get("inputs") or []
            if isinstance(inp, dict)
        ]
        sc: dict[str, Any] = {
            "calculation_id": c["calculation_id"],
            "output": c.get("output"),
        }
        if c.get("metric"):
            sc["metric"] = c["metric"]
        if c.get("formula"):
            sc["formula"] = c["formula"]
        if slim_inputs:
            sc["inputs"] = slim_inputs
        if c.get("uses_assumption"):
            sc["uses_assumption"] = True
        slim_calcs.append(sc)
    slim_questions = [
        {k: q[k] for k in ("id", "text", "kind", "aspect", "done_when", "state", "answer", "findings") if q.get(k) not in (None, "", [])}
        | ({"missing": q["missing"]} if q.get("missing") else {})
        for q in body.get("questions") or []
    ]
    out: dict[str, Any] = {}
    for k, v in body.items():
        if k == "work":
            continue
        if k == "findings":
            out[k] = slim_findings
        elif k == "evidence":
            out[k] = slim_evidence
        elif k == "calculations":
            out[k] = slim_calcs
        elif k == "questions":
            out[k] = slim_questions
        elif v not in (None, "", [], {}):
            out[k] = v
    return out


def _paged(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The records and their pages, made once for as long as nothing changed: the Report Writer reads the compact pages."""
    now = remembered.fingerprint(connection)
    kept = _records.get(session_id)
    if kept is None or kept[0] != now:
        body = _gather(connection, workspace, session_id)
        kept = (now, body, pages(_for_writer(body)))
        _records.clear()  # one research at a time is written up
        _records[session_id] = kept
    return kept[1], kept[2]


def _gather(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    from dridh.research import calculator, comparison, coverage, evidence, findings, flow, plan, ready, search, sessions, structure, trust

    session, body, shape = sessions.get(connection, session_id), plan.current(connection, session_id) or {}, structure.snapshot(connection, session_id)
    said = sessions.words(connection, session_id)
    kinds = json.loads(session["kinds_json"])
    found, register = [], {}
    for finding in findings.list_findings(connection, session_id):
        weighed = coverage.weigh(connection, workspace, finding)
        found.append({**{k: finding[k] for k in ("finding_id", "question", "claim", "proves", "about", "notes", "claim_kind", "classification", "reasoning", "why_unverified",
                                                 "limitations", "assumptions", "numbers", "evidence")},
                      "proof": weighed["proof"], "judged": weighed["judged"], "needs": weighed["missing"]})
        for item, source in zip(finding["evidence"], weighed["sources"], strict=True):
            saved = evidence.get(connection, workspace, item["evidence_id"], item["revision"], verify=True)
            entry = register.setdefault((item["evidence_id"], item["revision"]), {
                "evidence_id": item["evidence_id"], "revision": item["revision"], "type": saved["type"], "source": saved["source"], "captured_at": saved["captured_at"],
                "trust": {k: source[k] for k in ("level", "why", "site")}, "excerpts": [{"id": x["id"], "text": x["text"], "locator": x["locator"]} for x in saved["excerpts"]]})
            if [trust.LOW, trust.MEDIUM, trust.HIGH].index(source["level"]) > [trust.LOW, trust.MEDIUM, trust.HIGH].index(entry["trust"]["level"]):
                entry["trust"] = {k: source[k] for k in ("level", "why", "site")}
    standing = flow.standing(connection, workspace, session_id)
    calculations = [calculator.get_calculation(connection, session_id, r[0]) for r in connection.execute("SELECT id FROM research_calculation WHERE session_id=? ORDER BY id", (session_id,))]
    listed = comparison.candidates(connection, session_id)
    return {
        "session": {"id": session_id, "kinds": kinds, "title": body.get("title", ""), "question": said["question"]["words"],
                    "said": [{"asks": p.asks, "words": said[p.key]["words"], "known": said[p.key]["known"]} for p in questions.parts_of(kinds) if p.key in said],
                    "wishes": [r[0] for r in connection.execute("SELECT words FROM research_words WHERE session_id=? AND part='report_change' ORDER BY id", (session_id,))]},
        "questions": [{k: q[k] for k in ("id", "text", "kind", "aspect", "done_when", "state", "tries", "missing", "findings")} | {"answer": _last_answer(connection, session_id, q["id"])}
                      for q in standing.values() if q.get("added_by") != plan.FOR_REPORT],
        "findings": found, "evidence": [register[key] for key in sorted(register)], "calculations": calculations,
        "contradictions": findings.list_contradictions(connection, session_id), "assumptions": body.get("assumptions") or [],
        "comparison": {"must_haves": body.get("must_haves") or [], "criteria": body.get("criteria") or [], "candidates": listed,
                       "cells": list(comparison.cells(connection, session_id).values()), "scores": comparison.score(connection, session_id)} if listed or body.get("criteria") else {},
        "structure": shape, "looked": [n for n in sessions.notes(connection, session_id) if n["kind"] == "dead_end"],
        "work": {"searches": len(search.discoveries(connection, session_id)),
                 "usage": sessions.usage(connection, session_id), "troubles": ready.troubles(connection, session_id)},
    }


def _last_answer(connection: sqlite3.Connection, session_id: str, question: str) -> str:
    from dridh.research.dossier import answer_so_far

    return answer_so_far(connection, session_id, question)


def context(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, page: int | None = None) -> dict[str, Any]:
    """``research.report.context``: the rules and the shape first, then the records a page at a time."""
    from dridh.research import flow, plan

    body, paged = _paged(connection, workspace, session_id)
    if page is not None:
        if not isinstance(page, int) or not 1 <= page <= len(paged):
            raise _error(f"There is no page {page}: the records have {len(paged)} pages.")
        return {"session_id": session_id, "page": page, "pages": len(paged), "what": paged[page - 1]["what"], "content": paged[page - 1]["content"]}
    kinds, parts = body["session"]["kinds"], []
    for pid, _, title, who in parts_of(kinds):
        part = {"id": pid, "title": title, "written_by": "you" if who == "agent" else "Dridh", "required": not _optional(pid)}
        if who == "auto":
            part["has_data"] = any(str(line).strip() for line in _auto(pid, body, body["structure"]))
        parts.append(part)
    before = latest(connection, session_id)
    return {
        "session_id": session_id, "kinds": kinds, "question": body["session"]["question"],
        **({"solve": [f"{c['what']} ({c['why']})" for c in flow.concerns(connection, session_id, "report")]} if flow.concerns(connection, session_id, "report") else {}),
        **({"the_person_asked": body["session"]["wishes"]} if body["session"]["wishes"] else {}),
        **({"your_last_report": json.loads(before["synthesis_json"])} if before else {}),
        **({"asked_of_the_report": asked} if (asked := plan.asked_of_report(connection, session_id)) else {}),
        "questions": [{k: q[k] for k in ("id", "text", "state", "missing")} for q in body["questions"]], "parts": parts,
        "rules": [
            "Use only what the records say. Add no facts. Read every page of them first.",
            "Write for an executive reader scanning the document: plain words, short sentences, the answer first. Use clean Markdown tables inside thematic chapters whenever comparing 3 or more providers, pricing tiers, regulations, or financial scenarios. No internal numbers in the text except in the references.",
            "Every sentence that states a fact names what it rests on: [Q1-F1], [Q1-F1, Q2-F3], [CAL-002], [EST-001]. Dridh turns these into small numbers.",
            "Words carry the confidence. A finding with proof \"weak\" or judged \"doubted\" is told as what one source says (according to ..., one source says that ...). A sentence that "
            "rests only on INFERRED findings is worded as a conclusion (this suggests, likely). UNVERIFIED, CONTESTED or \"rejected\" ones stand only in open_points.",
            "Every number is one recorded for what the sentence names (in prose, a cited finding's numbers or a cited calculation's result or recorded inputs), in the same currency or % and period. Write money cleanly with commas (e.g. $50, $60,000, $3.88 billion), never raw 8-digit integers or snake-case units. Key numbers name their record by ref, and Dridh shows its output value: at most eight, those the person decides by.",
            "questions: a crisp 1-2 sentence takeaway for each question that is not \"unable\" (Dridh places these in a compact Appendix table; put deep analysis and comparison tables in the chapters). open_points: one for each question that is not \"proven\": what is missing, why, and who could know.",
            "Every part that is yours and required is written; when there is nothing to say, give state not_applicable or not_available, and why. Dridh draws its own parts from the records.",
            "Several kinds: say a thing once, in the first chapter where it belongs. together says what the chapters mean as a whole; disagree names where they do not agree.",
            "words: explain each word a newcomer would not know. Labels name no reference.",
            *(["asked_of_the_report has the person's own words for what this report must contain (content) and how it must be (rule). asked: one entry for each content, with everything those words ask for, "
               "concluded from the records with references. For any part listing 3 or more items, format your answer as scannable bulleted, numbered, or Markdown table items (one per line, e.g., `- **Item:** ... [Q1-F1]` or `1. ... [Q1-F1]`), never a single semicolon-separated paragraph. What another part says already, name that part in one sentence instead of repeating it. What the records do not settle, say so."] if asked else []),
        ],
        "shape": {
            "title": "short title", "answer": {"text": "2-3 sentences that answer the person's own question", "sure": "high|medium|low", "why_sure": "one reason", "would_change": "what would change it"},
            "questions": [{"question": "Q1", "text": "crisp 1-2 sentence takeaway for the Appendix table [Q1-F1]"}],
            "actions": [{"text": "what to do", "who": "optional", "when": "optional"}],
            "key_numbers": [{"label": "...", "value": "...", "unit": "...", "ref": "Q1-F1 | CAL-001 | EST-001", "metric": "optional"}],
            "parts": {**{pid: {"paragraphs": ["... [Q1-F1]"]} for pid, _, _, who in parts_of(kinds) if who == "agent"}, "<a part with nothing to show>": {"state": "not_applicable | not_available", "why": "..."}},
            "options": [{"id": "name of an option on the short list", "verdict": "fits|fits_with_conditions|does_not_fit|unknown", "facts": "... [Q2-F2]"}],
            "risks": [{"text": "... [Q3-F1]", "likelihood": "low|medium|high", "reduce": "..."}],
            **({"together": {"text": "... [Q1-F1]", "disagree": "optional"}} if len(kinds) > 1 else {}),
            **({"asked": [{"part": a["part"], "text": "... [Q1-F1]"} for a in asked if a["as"] == "content"]} if asked else {}),
            "open_points": [{"question": "Q2", "text": "what is missing", "why": "...", "who": "who could tell"}], "words": [{"word": "...", "means": "..."}],
        },
        "pages": len(paged), "holds": [{"page": n, "what": item["what"]} for n, item in enumerate(paged, start=1)],
        "next": (
            f"You have your_last_report: send ONLY the changed fields to research.report.write (Dridh merges them into your last report). "
            f"Check pages 1 to {len(paged)} (research.report.context {{page}}) only if you need new facts."
            if before else
            f"Read pages 1 to {len(paged)} (research.report.context {{page}}), then write (research.report.write)."
        ),
    }


def latest(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM research_report WHERE session_id=? ORDER BY revision DESC LIMIT 1", (session_id,)).fetchone()
    if row is None:
        return None
    return {"revision": row["revision"], "path": row["relative_path"], "markdown_sha256": row["markdown_sha256"], "generated_at": row["generated_at"],
            "written_by": row["written_by"], "synthesis_json": row["synthesis_json"]}


# ------------------------------------------------------------------------------------------------- checking
#
# One policy covers every field of the synthesis: each string is a fact, a judgement (a recommendation or proposal), an
# open point or a label, and is checked as such. A field the policy does not know is refused, so nothing reaches the
# report unchecked. Numbers are typed: a number in prose must match a number *recorded* for what the sentence cites
# (a finding's numbers, a calculation's result, an estimate's scenarios), in a compatible unit and period; key numbers
# are shown from the record itself.

FACT, JUDGEMENT, OPEN, LABEL, FREE = "fact", "judgement", "open point", "label", "free"
PART_STATES = ("partial", "not_applicable", "not_available")
PART_STATE_WORDS = {"partial": "Partly covered", "not_applicable": "Not applicable", "not_available": "Not available"}
# Extra views: drawn when their records exist, left out otherwise. Every other part always appears, with its state.
OPTIONAL_PARTS = {"build_vs_buy": {"sensitivity", "positions", "phases", "timeline"},
                  "comparison": {"sensitivity", "cost", "positions", "timeline", "phases"},
                  "codebase": {"architecture", "sequence"}, "problem": {"timeline", "sequence"},
                  "technology": {"phases", "timeline", "positions"}, "feasibility": {"positions", "phases"},
                  "market": {"timeline", "positions"}, "competitive": {"timeline", "directory"}}
AUTO_NEEDS = {"long_list": "candidates", "directory": "candidates", "compare": "weighted criteria", "matrix": "comparison cells", "scores": "comparison cells",
              "sensitivity": "comparison cells", "cost": "a current estimate (research.estimate)",
              "architecture": "two or more components tagged on findings", "cause_chain": "findings linked by causes",
              "timeline": "dated events (research.events)", "phases": "phases (research.phases)",
              "positions": "positions (research.positions)", "sequence": "a walk-through (research.walkthrough)"}
SHAPE = {
    "answer": {"text": FACT, "sure": "enum", "why_sure": JUDGEMENT, "would_change": JUDGEMENT},
    "actions": {"text": JUDGEMENT, "who": FREE, "when": FREE},
    "key_numbers": {"label": LABEL, "value": "number", "unit": "number", "ref": "number", "metric": "number"},
    "options": {"id": LABEL, "verdict": "enum", "facts": FACT},
    "risks": {"text": FACT, "likelihood": "enum", "reduce": JUDGEMENT},
    "questions": {"question": "id", "text": FACT},
    "together": {"text": FACT, "disagree": OPEN},
    "asked": {"part": FREE, "text": JUDGEMENT},
    "open_points": {"text": OPEN, "why": OPEN, "who": FREE, "question": "id"},
    "words": {"word": LABEL, "means": FREE},
}
TOP = {"title", "answer", "questions", "actions", "key_numbers", "parts", "options", "risks", "together", "asked", "open_points", "words"}
CURRENCY_SIGNS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}
PERIODS = {"month": "month", "months": "month", "monthly": "month", "mo": "month", "year": "year", "years": "year",
           "yearly": "year", "annual": "year", "annually": "year", "yr": "year", "week": "week", "weekly": "week",
           "day": "day", "daily": "day", "hour": "hour", "hourly": "hour", "hr": "hour"}
PERIOD_AFTER = re.compile(r"^[^\d]{0,30}?\b(?:(?:a|an|per|each|every|/)\s*(month|year|week|day|hour|yr|mo|hr)\b|"
                          r"(monthly|yearly|annually|annual|weekly|daily|hourly))", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])|\n+", text) if s.strip()]


_PLACES = re.compile(r"[\w./-]+\.\w+:\d+(?:\s?[-\u2013]\s?\d+)?(?:,\s?\d+(?:[-\u2013]\d+)?)*|\blines?\s+\d+(?:\s?(?:[-\u2013]|to|and)\s?\d+)?", re.IGNORECASE)
_LIST_ORDINAL = re.compile(r"(?m)^(\s*(?:[-*•]\s+)?(?:\*\*)?)(\d{1,3})([.)](?:\*\*)?(?=\s))")


def _blank(text: str) -> str:
    """References, question ids, and list ordinals blanked out, keeping every other character where it was."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    text = _PLACES.sub(blank, text)  # billing/fees.py:4-5, line 3: where something stands, no quantity
    text = _LIST_ORDINAL.sub(lambda m: f"{m.group(1)}{' ' * len(m.group(2))}{m.group(3)}", text)
    return re.sub(r"\bQ\d+\b", blank, REF_TOKEN.sub(blank, text))


def _numbers(text: str) -> list[tuple[Decimal, Decimal]]:
    """(value, tolerance) for every number written in ``text``: 1.8M is 1,800,000 within 50,000 (half its last digit)."""
    return [(n["value"], n["tolerance"]) for n in _written(text)]


def _written(text: str) -> list[dict[str, Any]]:
    """Every number written in ``text`` with what is said around it: its unit (a currency or %) and its period."""
    clean = _blank(text)
    out = []
    for match in NUMBER.finditer(clean):
        whole, fraction, suffix = match.group(1).replace(",", ""), match.group(2) or "", match.group(3) or ""
        try:
            value = Decimal(whole + fraction)
        except InvalidOperation:
            continue
        scale = SCALES.get(suffix) or SCALES.get(suffix.lower().rstrip("s"), 1)
        decimals = len(fraction) - 1 if fraction else 0
        after = clean[match.end():]
        named = CURRENCY_BEFORE.search(clean[:match.start()])
        unit = CURRENCY_SIGNS.get(match.group(0)[:1]) or ((named.group(1) or "INR") if named else None)
        code = re.match(r"\s*([A-Z]{3})\b", after)
        if suffix == "%" or re.match(r"\s*(?:percent|per cent)\b", after, re.IGNORECASE):
            unit = "%"
        elif code and not unit:
            unit = code.group(1)
        period = PERIOD_AFTER.match(after)
        out.append({"value": value * scale, "tolerance": Decimal("0.5") * Decimal(10) ** (-decimals) * scale,
                    "unit": unit, "period": PERIODS.get((period.group(1) or period.group(2)).lower()) if period else None,
                    "text": match.group(0).strip()})
    return out


def _unit_parts(unit: str | None) -> tuple[str | None, str | None]:
    """A recorded unit's currency (or %) and period: USD/month is (USD, month); refund/month is (None, month)."""
    if not unit:
        return None, None
    split = re.split(r"\s*(?:/|\bper\b)\s*", str(unit).strip(), maxsplit=1)
    head, tail = split[0].strip(), (split[1].strip().lower() if len(split) > 1 else "")
    currency = "%" if head.lower() in ("%", "percent") else head.upper() if re.fullmatch(r"[A-Z]{3}", head) else None
    return currency, PERIODS.get(tail) or PERIODS.get(tail.rstrip("s"))


def _values(text: Any) -> list[Decimal]:
    """The number or the two ends of a range ("10..20") a record holds."""
    out = []
    for piece in str(text).split(".."):
        found = _numbers(piece)
        if found:
            out.append(found[0][0])
    return out


def _recorded(dossier: dict[str, Any], structure: dict[str, Any], refs: list[str], *, typed_only: bool = False) -> list[dict[str, Any]]:
    """The numbers recorded for these references: a finding's numbers (and the calculations they name), a calculation's
    result, an estimate's scenarios, each with its unit and metric. When ``typed_only`` is true (for ``key_numbers``),
    a calculation's inputs are excluded so only results are shown; in prose checking, a cited calculation's recorded
    inputs are allowed too. Unless ``typed_only``, the plain numbers a finding's claim states (years, versions, counts)
    count too, without a unit."""
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    calculations = {c["calculation_id"]: c for c in dossier.get("calculations") or []}
    estimates = {e["estimate_id"]: e for e in structure.get("estimates") or []}
    out: list[dict[str, Any]] = []

    def add(ref: str, value: Any, unit: str | None, metric: str | None, label: str | None = None) -> None:
        for number in _values(value):
            out.append({"ref": ref, "value": number, "shown": str(value), "unit": unit, "metric": metric, "label": label})

    def add_calc_inputs(ref: str, calc: dict[str, Any]) -> None:
        for inp in calc.get("inputs") or []:
            if isinstance(inp, dict) and inp.get("value") is not None:
                add(ref, inp.get("value"), inp.get("unit"), calc.get("metric"), inp.get("name"))

    for ref in refs:
        if ref in findings:
            finding = findings[ref]
            for number in finding.get("numbers") or []:
                add(ref, number.get("value"), number.get("unit"), None)
                if number.get("calculation") in calculations:
                    calc = calculations[number["calculation"]]
                    add(ref, calc["output"]["value"], calc["output"].get("unit"), calc.get("metric"))
                    if not typed_only:
                        add_calc_inputs(ref, calc)
            if not typed_only:
                for written in _written(finding["claim"]):
                    value = written["value"]
                    out.append({"ref": ref, "value": value, "shown": f"{value.normalize():f}", "unit": "%" if written["unit"] == "%" else None, "metric": None,
                                "label": None, "plain": True, "beside": written["unit"]})
        elif ref in calculations:
            calc = calculations[ref]
            add(ref, calc["output"]["value"], calc["output"].get("unit"), calc.get("metric"))
            if not typed_only:
                add_calc_inputs(ref, calc)
        elif ref in estimates:
            estimate = estimates[ref]
            for name, scenario in estimate["scenarios"].items():
                add(ref, scenario["output"]["value"], estimate.get("unit") or scenario["output"].get("unit"), estimate.get("metric"), name)
    return out


def _close(value: Decimal, tolerance: Decimal, recorded: Decimal) -> bool:
    return abs(value - recorded) <= max(tolerance, abs(recorded) * Decimal("0.005"))


def _unit_same(said: str, recorded: str) -> bool:
    """Match identical units or singular/plural non-currency count nouns (e.g. 'customers' == 'customer')."""
    a, b = str(said or "").strip().casefold(), str(recorded or "").strip().casefold()
    if a == b:
        return True
    return bool(a and b and a.rstrip("s") == b.rstrip("s"))


def _find_owner_refs(dossier: dict[str, Any], structure: dict[str, Any], value: Decimal, tolerance: Decimal, *, exclude: set[str], limit: int = 3) -> list[str]:
    """Return up to `limit` calculation/estimate/finding IDs whose output or typed numbers match `value`."""
    found: list[str] = []
    for calc in dossier.get("calculations") or []:
        cid = calc["calculation_id"]
        if cid in exclude:
            continue
        if any(_close(value, tolerance, v) for v in _values(calc["output"]["value"])):
            found.append(cid)
            if len(found) >= limit:
                return found
    for est in structure.get("estimates") or []:
        eid = est["estimate_id"]
        if eid in exclude or not est.get("current"):
            continue
        for scenario in (est.get("scenarios") or {}).values():
            if any(_close(value, tolerance, v) for v in _values(scenario["output"]["value"])):
                found.append(eid)
                if len(found) >= limit:
                    return found
                break
    for f in dossier.get("findings") or []:
        fid = f["finding_id"]
        if fid in exclude or f.get("classification") in ("UNVERIFIED", "CONTESTED") or f.get("judged") == "rejected":
            continue
        for num in f.get("numbers") or []:
            if any(_close(value, tolerance, v) for v in _values(num.get("value"))):
                found.append(fid)
                if len(found) >= limit:
                    return found
                break
    return found


def _fits(said: dict[str, Any], record: dict[str, Any]) -> bool:
    """The unit and period said beside a number agree with the record's."""
    if record.get("plain"):
        return said["unit"] in (None, record["unit"])  # of a claim's own words Dridh can check a % only: else a bare number matches them
    currency, period = _unit_parts(record.get("unit"))
    if said["unit"] and said["unit"] != currency:
        return False
    return not (said["period"] and period and said["period"] != period)


def _check_numbers(where: str, sentence: str, refs: list[str], dossier: dict[str, Any], structure: dict[str, Any],
                   supported: list[Decimal]) -> list[str]:
    problems = []
    written = _written(sentence)
    if written and not refs:
        return [f"{where}: \"{sentence[:80]}\" states a number without citing where it comes from"]
    records = _recorded(dossier, structure, refs) if written else []
    for said in written:
        same = [r for r in records if _close(said["value"], said["tolerance"], r["value"])]
        if said["unit"] == "%" and any(_unit_parts(r.get("unit"))[0] is None and not r.get("beside") and abs(r["value"]) <= 1 and _close(said["value"], said["tolerance"], r["value"] * 100) for r in records):
            supported.append(said["value"])  # 0.029 in the code is 2.9%
            continue
        if not same:
            available = ", ".join(dict.fromkeys(r["shown"] for r in records[:8]))
            elsewhere = _find_owner_refs(dossier, structure, said["value"], said["tolerance"], exclude=set(refs))
            hint = ""
            if elsewhere:
                hint += f" (recorded in {', '.join(elsewhere)})"
            elif available:
                hint += f" (cited refs hold: {available})"
            problems.append(f"{where}: {said['value'].normalize():f} is not a number in {', '.join(refs)}{hint}")
        elif not any(_fits(said, r) for r in same):
            first = next((r for r in same if not r.get("plain")), same[0])
            recorded = f"{first['shown']} {first['unit']}" if first.get("unit") else f"{first['shown']}, with no unit"
            problems.append(f"{where}: \"{said['text']}\"{' per ' + said['period'] if said['period'] else ''} does not match "
                            f"{first['ref']}, which records {recorded}")
        else:
            supported.append(said["value"])
    return problems


# A number written in words is not compared with the records: a version became "zero point seven zero" when no cited finding had it.
_SPELLED = re.compile(r"\b(?:zero|one|two|three|four|five|six|seven|eight|nine|ten) point (?:zero|one|two|three|four|five|six|seven|eight|nine)\b"
                      r"|\b(?:twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)(?:-(?:one|two|three|four|five|six|seven|eight|nine))?\b|\b(?:one|two|three|four|five|six|seven|eight|nine|a) (?:hundred|thousand|million)\b",
                      re.IGNORECASE)


def _check_prose(where: str, kind: str, text: str, dossier: dict[str, Any], structure: dict[str, Any], known: set[str],
                 supported: list[Decimal]) -> list[str]:
    """A fact must cite what it rests on, never an unconfirmed finding, and words an inference as one; a judgement may
    cite (never an unconfirmed finding); an open point may cite anything known. Every number must match its record."""
    problems: list[str] = []
    if spelled := _SPELLED.search(re.sub(r"\"[^\"]*\"|\u201c[^\u201d]*\u201d", " ", text)):
        problems.append(f"{where}: \"{spelled.group(0)}\": write a number in digits and cite the finding that states it. When no finding states it, leave it out")
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    # An inference is worded as one where it is made: the first such sentence of a paragraph says so, and one sentence
    # beside a table covers its rows. Repeating "likely" in every sentence and cell only hides what is really uncertain.
    plain = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("|"))
    covered = any(h in plain.lower() for h in HEDGES)
    worded: set[int] = set()  # paragraphs where an inference is already worded as one
    # when nothing at all was proven, the report can only say so: there is nothing to cite
    provable = any(f["classification"] not in ("UNVERIFIED", "CONTESTED") and f.get("judged") != "rejected" for f in dossier["findings"])
    if kind == FACT and provable and text.strip() and not REF_TOKEN.search(text):
        problems.append(f"{where}: cite what it rests on, such as [Q1-F1]; a statement without a source belongs in open_points")
    for number, sentence in ((n, s) for n, block in enumerate(re.split(r"\n\s*\n", text)) for s in _sentences(block)):
        refs = REF_TOKEN.findall(sentence)
        for ref in refs:
            if ref not in known:
                problems.append(f"{where}: {ref} is not among the records")
        cited = [findings[r] for r in refs if r in findings]
        if kind in (FACT, JUDGEMENT):
            weak = [f["finding_id"] for f in cited if f["classification"] in ("UNVERIFIED", "CONTESTED") or f.get("judged") == "rejected"]
            if weak:
                problems.append(f"{where}: {', '.join(weak)} is not proven: cite it only under open_points")
            elif kind == FACT and cited and all(f.get("proof") == "weak" or f.get("judged") == "doubted" for f in cited) and not any(
                    h in sentence.lower() for h in (*SAID, *HEDGES)):
                problems.append(f"{where}: \"{sentence[:80]}\" rests on {', '.join(f['finding_id'] for f in cited)}, which is not fully confirmed: say so "
                                "in the sentence (according to ..., one source says that ..., likely)")
        if kind == FACT and cited and all(f["classification"] == "INFERRED" for f in cited):
            if any(h in sentence.lower() for h in HEDGES) or (covered and sentence.lstrip().startswith("|")):
                worded.add(number)
            elif number not in worded:
                worded.add(number)
                problems.append(f"{where}: \"{sentence[:80]}\" rests only on inferred findings: word it as a conclusion "
                                "(this suggests, we conclude, likely); once per paragraph is enough, and one sentence beside a table")
        problems += _check_numbers(where, sentence, [r for r in refs if r in known], dossier, structure, supported)
    return problems


def _walk(synthesis: dict[str, Any]) -> tuple[list[tuple[str, str, str]], list[str]]:
    """(where, kind, text) for every string in the synthesis, by the policy in SHAPE, and every field it does not know."""
    problems = [f"{key}: not a field of the synthesis (see the shape in research.report.context)"
                for key in synthesis if key not in TOP and not str(key).startswith("_")]
    fields: list[tuple[str, str, str]] = [("title", LABEL, str(synthesis.get("title", "")))]

    def item(where: str, value: Any, policy: dict[str, str]) -> None:
        if not isinstance(value, dict):
            problems.append(f"{where}: an object with {', '.join(policy)}")
            return
        for key, text in value.items():
            kind = policy.get(key)
            if kind is None:
                problems.append(f"{where}.{key}: not a field here ({', '.join(policy)})")
            elif kind in (FACT, JUDGEMENT, OPEN, LABEL, FREE):
                if text is not None and not isinstance(text, str):
                    problems.append(f"{where}.{key}: text")
                else:
                    fields.append((f"{where}.{key}", kind, text or ""))

    item("answer", synthesis.get("answer") or {}, SHAPE["answer"])
    if synthesis.get("together") is not None:
        item("together", synthesis["together"], SHAPE["together"])
    for name in ("questions", "actions", "key_numbers", "options", "risks", "asked", "open_points", "words"):
        value = synthesis.get(name)
        if value is None:
            continue
        if not isinstance(value, list):
            problems.append(f"{name}: a list")
            continue
        for index, entry in enumerate(value):
            item(f"{name}[{index}]", entry, SHAPE[name])
    parts = synthesis.get("parts") or {}
    if not isinstance(parts, dict):
        problems.append("parts: an object by part id")
        parts = {}
    for pid, part in parts.items():
        if not isinstance(part, dict):
            problems.append(f"parts.{pid}: an object with paragraphs, or state and why")
            continue
        for key in part:
            if key not in ("paragraphs", "state", "why"):
                problems.append(f"parts.{pid}.{key}: not a field here (paragraphs, state, why)")
        paragraphs = part.get("paragraphs") or []
        if not isinstance(paragraphs, list):
            problems.append(f"parts.{pid}.paragraphs: a list of paragraphs")
            paragraphs = []
        for index, paragraph in enumerate(paragraphs):
            fields.append((f"parts.{pid}.paragraphs[{index}]", FACT, str(paragraph)))
        if part.get("why") is not None:
            fields.append((f"parts.{pid}.why", OPEN, str(part["why"])))
    return fields, problems


def parts_of(kinds: list[str]) -> list[tuple[str, str, str, str]]:
    """(id, kind, title, who) of every part, in order: ``market.segments``. A view two kinds share is drawn once, in the
    most relevant chapter (competitive owns positioning when paired with market; comparison/build_vs_buy owns the option list)."""
    out, drawn = [], set()
    has_competitive = "competitive" in kinds
    has_long_list = any(k in ("comparison", "build_vs_buy") for k in kinds)
    for kind in kinds:
        for pid, title, who in FORMATS[kind]:
            if pid == "positions" and kind == "market" and has_competitive:
                continue
            if pid == "directory" and has_long_list:
                continue
            if who == "auto" and pid in drawn:
                continue
            drawn.add(pid)
            out.append((f"{kind}.{pid}", kind, title, who))
    return out


def _optional(pid: str) -> bool:
    kind, _, part = pid.partition(".")
    return part in OPTIONAL_PARTS.get(kind, set())


def _check_parts(kinds: list[str], dossier: dict[str, Any], structure: dict[str, Any], parts: dict[str, Any]) -> list[str]:
    """Every part of the report's kind appears: written, drawn from records, or said why it is empty. Only the extra views
    in OPTIONAL_PARTS may be left out when there is nothing to draw."""
    problems = []
    formats = {pid: (title, who) for pid, _, title, who in parts_of(kinds)}
    for pid in parts:
        if pid not in formats:
            problems.append(f"parts.{pid}: not a part of this kind of report ({', '.join(formats)})")
    for pid, (title, who) in formats.items():
        part = parts.get(pid) if isinstance(parts.get(pid), dict) else {}
        state, why = part.get("state"), str(part.get("why") or "").strip()
        paragraphs = [p for p in part.get("paragraphs") or [] if str(p).strip()] if isinstance(part.get("paragraphs"), list) else []
        if state is not None and state not in PART_STATES:
            problems.append(f"parts.{pid}.state: one of {', '.join(PART_STATES)}")
            continue
        if state and not why:
            problems.append(f"parts.{pid}.why: say why {title!r} is {PART_STATE_WORDS[state].lower()}")
            continue
        if who == "agent":
            if state in ("not_applicable", "not_available") and paragraphs:
                problems.append(f"parts.{pid}: {PART_STATE_WORDS[state].lower()}, so no paragraphs")
            elif not paragraphs and state not in ("not_applicable", "not_available"):
                problems.append(f"parts.{pid}: write {title!r} (paragraphs), or say why it is empty "
                                "(state: not_applicable or not_available, and why)")
            elif state == "partial" and not paragraphs:
                problems.append(f"parts.{pid}: partly covered, so write what is covered (paragraphs)")
            continue
        if paragraphs:
            problems.append(f"parts.{pid}: Dridh draws {title!r} from the records; give only state and why when there is nothing to draw")
            continue
        drawn = any(str(line).strip() for line in _auto(pid, dossier, structure))
        if drawn and state in ("not_applicable", "not_available"):
            problems.append(f"parts.{pid}: {title!r} has recorded data, so it cannot be {PART_STATE_WORDS[state].lower()}")
        elif not drawn and state == "partial":
            problems.append(f"parts.{pid}: there is nothing recorded to draw, so not_applicable or not_available")
        elif not drawn and not state and not _optional(pid):
            problems.append(f"parts.{pid}: {title!r} needs {AUTO_NEEDS.get(pid.partition(".")[2], 'records')} and there are none; record them, "
                            "or say why the part is empty (state: not_applicable or not_available, and why)")
    return problems


def key_record(dossier: dict[str, Any], structure: dict[str, Any], number: dict[str, Any]) -> dict[str, Any] | None:
    """The record a key number shows: the typed number of its reference with that value, unit and metric."""
    ref = str(number.get("ref", ""))
    said = {"unit": None, "period": None}
    if str(number.get("unit") or "").strip():
        said["unit"], said["period"] = _unit_parts(str(number["unit"]))
    values = _numbers(str(number.get("value", "")))
    metric = " ".join(str(number.get("metric") or "").split()).casefold()
    for record in _recorded(dossier, structure, [ref], typed_only=True):
        currency, period = _unit_parts(record.get("unit"))
        pct_match = (
            said["unit"] == "%"
            and currency is None
            and abs(record["value"]) <= 1
            and any(_close(v, t, record["value"] * 100) for v, t in values)
        )
        if not pct_match:
            if not any(_close(v, t, record["value"]) for v, t in values):
                continue
            if said["unit"] and said["unit"] != currency and not _unit_same(str(number.get("unit")), str(record.get("unit") or "")):
                continue
        if said["period"] and period and said["period"] != period:
            continue
        if metric and metric != " ".join(str(record.get("metric") or "").split()).casefold():  # a named metric must be the record's
            continue
        return record
    return None


KEY_NUMBERS = 8  # more is a table that nobody reads
SHORT = {"answer.text": 90, "answer.why_sure": 45, "answer.would_change": 45}  # words: the box that everybody reads
STYLE_ROUNDS = 3  # so often a report is sent back only because it is hard to read; what is wrong or without a source is never let through
SENTENCE, REPEATED = 40, 14  # words in one sentence; words in a row that stand in two places


_RANKED = re.compile(r"\b(?:runner[- ]up|close second|second[- ]best|second place|(?:comes|ranks|is|finishes) second|leads(?! to\b)|wins|leader|winner|highest score|just behind|narrowly)\b", re.IGNORECASE)


def _ties(dossier: dict[str, Any], fields: list[tuple[str, str, str]]) -> list[str]:
    """Options with the same score are a tie. A sentence that puts one of them before the other by points tells the person something that is not so."""
    from dridh.research import trust

    card = (dossier.get("comparison") or {}).get("scores")
    top = [card["names"][r["option"]] for r in card["results"] if r["total"] == card["results"][0]["total"]] if card else []
    if len(top) < 2:
        return []
    problems = []
    for where, kind, text in fields:
        said = [m[0] for s in _sentences(text) if any(trust.named(n, s) >= 0 for n in top) for m in _RANKED.finditer(s)] if kind not in (LABEL, FREE) else []
        if said:
            problems.append(f"{where}: \"{said[0]}\", but {' and '.join(top)} have the same score. Call it a tie, and say what else decides between them")
    return problems


def _plain(fields: list[tuple[str, str, str]]) -> list[str]:
    """What makes a report hard to read and can be counted: a long summary, long sentences, and the same words again and again."""
    problems, seen, again = [], {}, {}
    for where, kind, text in fields:
        if kind in (LABEL, FREE):
            continue
        clean = _blank(re.sub(r"`[^`]*`", "x", text))
        if (limit := SHORT.get(where)) and (count := len(clean.split())) > limit:
            problems.append(f"{where}: {count} words, at most {limit}. Say what the person has to know first; the rest belongs further down")
        for sentence in _sentences("\n".join(line for line in clean.splitlines() if not line.lstrip().startswith("|"))):
            if (count := len(sentence.split())) > SENTENCE:
                problems.append(f"{where}: a sentence of {count} words (\"{' '.join(sentence.split()[:9])} ...\"), at most {SENTENCE}. Make it two or three")
                break
        words = re.findall(r"[a-z0-9]+", clean.casefold())
        for at in range(len(words) - REPEATED + 1):
            run = " ".join(words[at:at + REPEATED])
            first = seen.setdefault(run, where)
            if first != where and where not in again:
                again[where] = f"{where}: says the same as {first} (\"{' '.join(run.split()[:9])} ...\"). Say it once, where it matters most; elsewhere a few words are enough"
    return problems + list(again.values())


def check(dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any]) -> list[str]:
    """Every way the synthesis breaks the rules, each naming where."""
    problems: list[str] = []
    kinds = dossier["session"]["kinds"]
    known = {f["finding_id"] for f in dossier["findings"]} | {c["calculation_id"] for c in dossier.get("calculations") or []} | \
        {e["estimate_id"] for e in structure.get("estimates") or [] if e.get("current")}
    answer = synthesis.get("answer") or {}
    if not str(answer.get("text", "")).strip():
        problems.append("answer.text: the answer is missing")
    if answer.get("sure") not in SURE:
        problems.append("answer.sure: high, medium or low")
    if not str(answer.get("why_sure", "")).strip():
        problems.append("answer.why_sure: say why that sure, in one reason")
    if not (synthesis.get("actions") or []):
        problems.append("actions: at least one thing to do")
    if not str(synthesis.get("title", "")).strip() or len(str(synthesis.get("title"))) > 80:
        problems.append("title: a short title of at most 80 characters")
    fields, shape_problems = _walk(synthesis)
    problems += shape_problems
    supported: list[Decimal] = []
    labels = []
    for where, kind, text in fields:
        if note := questions.own_notes(text):
            problems.append(f"{where}: \"{note}\" reads like a note to yourself. The person reads every word: write the finished text")
        if inside := questions.from_inside(text):
            problems.append(f"{where}: \"{inside}\" means nothing to someone who sees only this report. Say the thing itself, in plain words")
        if kind in (LABEL, FREE):
            if REF_TOKEN.search(text):
                problems.append(f"{where}: a label cites nothing; put references in the sentences")
            if kind == LABEL:
                labels.append((where, text))
            continue
        problems += _check_prose(where, kind, text, dossier, structure, known, supported)
    if len(synthesis.get("key_numbers") or []) > KEY_NUMBERS:
        problems.append(f"key_numbers: {len(synthesis['key_numbers'])}, at most {KEY_NUMBERS}. Keep those the person decides by; the others belong in the text")
    for index, number in enumerate(synthesis.get("key_numbers") or []):
        if not isinstance(number, dict):
            continue
        if len(str(number.get("label") or "")) > 90:
            problems.append(f"key_numbers[{index}].label: a few words (at most 90 characters); explain it in the text")
        ref = str(number.get("ref", ""))
        if ref not in known:
            problems.append(f"key_numbers[{index}].ref: {ref or 'missing'} is not among the records")
            continue
        record = key_record(dossier, structure, number)
        if record is None:
            typed = _recorded(dossier, structure, [ref], typed_only=True)
            listing = "; ".join(f"{r['shown']} {r['unit'] or ''}".strip() + (f" ({r['metric']})" if r.get("metric") else "")
                                for r in typed[:6])
            problems.append(f"key_numbers[{index}]: {number.get('value')} {number.get('unit') or ''}".rstrip()
                            + (f" ({number.get('metric')})" if number.get("metric") else "")
                            + f" is not a number {ref} records" + (f": it records {listing}" if listing else
                                                                    ": it records no typed number (cite a calculation or a finding's numbers)"))
        else:
            supported.append(record["value"])
    for where, text in labels:  # a number in the title or a key number's label repeats one the report supports
        if where == "title" or where.startswith("key_numbers"):
            for value, tolerance in _numbers(text):
                if not any(_close(value, tolerance, s) for s in supported):
                    problems.append(f"{where}: {value.normalize():f} is not a number the report supports; state it in a "
                                    "cited sentence, or leave it out")
    problems += _check_parts(kinds, dossier, structure, synthesis.get("parts") if isinstance(synthesis.get("parts"), dict) else {})
    points = [p for p in synthesis.get("open_points") or [] if isinstance(p, dict)]
    asked = {q["id"]: q for q in dossier["questions"]}
    told = {str(q.get("question")): q for q in synthesis.get("questions") or [] if isinstance(q, dict)}
    for qid in [*told, *(str(p["question"]) for p in points if p.get("question"))]:
        if qid not in asked:
            problems.append(f"{qid} is not a question of the plan ({', '.join(asked)})")
    for qid, question in asked.items():
        if question["state"] != "unable" and qid not in told:
            problems.append(f"questions: say what was found for {qid}, \"{question['text'][:80]}\"")
        if question["state"] != "proven" and not any(p.get("question") == qid for p in points):
            problems.append(f"open_points: {qid} is not fully answered ({'; '.join(question['missing'])[:200] or question['state']}): add a point with question: "
                            f"\"{qid}\", what is missing, why, and who could know")
    if len(kinds) > 1 and not str((synthesis.get("together") or {}).get("text", "")).strip():
        problems.append("together.text: what the chapters say as a whole (and, in disagree, where they do not agree)")
    stages = {str(c["name"]).casefold(): c["stage"] for c in (dossier.get("comparison") or {}).get("candidates") or []}
    if "short" in stages.values() and (others := [str(o.get("id")) for o in synthesis.get("options") or [] if isinstance(o, dict) and stages.get(str(o.get("id")).casefold(), "short") != "short"]):
        problems.append(f"options: only what was looked at closely. Dridh lists the others with their reasons in \"From every option to the short list\"; leave these out: {', '.join(others)}")
    for index, option in enumerate(synthesis.get("options") or []):
        if isinstance(option, dict) and option.get("verdict") not in VERDICTS:
            problems.append(f"options[{index}].verdict: one of {', '.join(VERDICTS)}")
    for index, risk in enumerate(synthesis.get("risks") or []):
        if isinstance(risk, dict) and risk.get("likelihood") is not None and risk.get("likelihood") not in ("low", "medium", "high"):
            problems.append(f"risks[{index}].likelihood: low, medium or high")
    left = [qid for qid, question in asked.items() if question["state"] != "proven"]
    if answer.get("sure") == "high" and left:
        problems.append(f"answer.sure: high, but {', '.join(left)} {'is' if len(left) == 1 else 'are'} not fully answered; say medium or low")
    return problems


# ------------------------------------------------------------------------------------------------- composing


def _cites(text: str) -> str:
    """[Q1-F1, CAL-002] → [^Q1-F1] [^CAL-002]; space-separated so adjacent superscripts never glue into '123'."""
    return re.sub(rf"[ \t]*({REF.pattern})", lambda m: " ".join(f"[^{r}]" for r in REF_TOKEN.findall(m.group(0))), text)


def _cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def _bar(low: float, high: float, scale: float, width: int = 20) -> str:
    """A text range bar: solid up to the low end, shaded to the high end."""
    if scale <= 0:
        return ""
    lo, hi = round(width * low / scale), round(width * high / scale)
    return "█" * lo + "▒" * max(0, hi - lo) + "·" * max(0, width - hi)


def _mermaid_label(text: str, limit: int = 60) -> str:
    text = " ".join(re.sub(r"[\"\[\]{}()<>|]", "", text).split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-—–(")
    return (cut or text[:limit].rstrip(" ,;:-—–(")) + "…"


def _short_axis_labels(labels: list[str], limit: int = 24) -> list[str]:
    """Strip shared leading/trailing boilerplate words across sibling chart labels so x-axis ticks stay distinct."""
    if len(labels) < 2:
        return [_mermaid_label(x, limit) for x in labels]
    word_lists = [str(x).split() for x in labels]
    prefix = 0
    while all(len(w) > prefix + 1 and w[prefix].casefold() == word_lists[0][prefix].casefold() for w in word_lists):
        prefix += 1
    trimmed = [w[prefix:] for w in word_lists]
    suffix = 0
    while all(len(w) > suffix + 1 and w[-(suffix + 1)].casefold() == trimmed[0][-(suffix + 1)].casefold() for w in trimmed):
        # Stop if stripping the next shared suffix word would reduce any label to a bare number without its unit (e.g. "6 months" -> "6").
        candidate = [" ".join(w[:len(w) - (suffix + 1)]) for w in trimmed]
        if any(re.fullmatch(r"\d+(?:\.\d+)?", c) for c in candidate):
            break
        suffix += 1
    cleaned = [" ".join(w[:len(w) - suffix] if suffix else w) for w in trimmed]
    if len(set(cleaned)) == len(set(labels)):
        return [_mermaid_label(x, limit) for x in cleaned]
    return [_mermaid_label(x, limit) for x in labels]


def _directory(compared: dict[str, Any]) -> list[str]:
    """Compact provider directory drawn directly from discovered candidates for Competitive analysis chapters."""
    listed = compared.get("candidates") or []
    if not listed:
        return []
    lines = [f"Discovered **{len(listed)}** relevant providers across the market:", "", "| Provider | What it does |", "|---|---|"]
    for c in listed:
        name = _cell(c.get("name") or "")
        url = str(c.get("url") or "").strip()
        label = f"[{name}]({url})" if url.startswith(("http://", "https://")) else name
        desc = _cell(c.get("line") or "—")
        lines.append(f"| {label} | {desc} |")
    return lines


def _auto(part: str, dossier: dict[str, Any], structure: dict[str, Any]) -> list[str]:
    """A part drawn by Dridh from recorded data; empty when there is nothing recorded for it."""
    part = part.partition(".")[2] or part
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    compared = dossier.get("comparison") or {}
    if part in ("long_list", "compare", "matrix", "scores", "sensitivity"):
        return _compared(part, compared)
    if part == "directory":
        return _directory(compared)
    if part == "cost":
        current = [e for e in structure.get("estimates") or [] if e.get("current")]
        if not current:
            return []
        lines = ["| Estimate | Low | Mid | High |", "|---|---|---|---|"]
        for e in current:
            cell = {k: f"{measure(v['output']['value'], v['output']['unit'])} [^{v['calculation']}]" for k, v in e["scenarios"].items()}
            lines.append(f"| {_cell(e['metric'])} [^{e['estimate_id']}] | {cell.get('low', '–')} | {cell.get('mid', '–')} | {cell.get('high', '–')} |")
        mids = [(e["metric"], e["scenarios"].get("mid") or next(iter(e["scenarios"].values()))) for e in current]
        try:
            values = [float(str(m[1]["output"]["value"]).split("..")[0]) for m in mids]
            units = {m[1]["output"]["unit"] for m in mids}
            if len(units) == 1 and len(values) > 1:
                x_labels = _short_axis_labels([m[0] for m in mids], 24)
                lines += ["", "```mermaid", "xychart-beta", f'    title "Mid estimates ({next(iter(units))})"',
                          "    x-axis [" + ", ".join(f'"{lbl}"' for lbl in x_labels) + "]",
                          "    bar [" + ", ".join(f"{v:g}" for v in values) + "]", "```"]
        except (ValueError, KeyError):
            pass
        details = (structure.get("charts") or {}).get("estimate_detail") or {}
        for e in current:
            detail = details.get(e["estimate_id"])
            if not detail:
                continue
            if detail.get("parts"):
                lines += ["", f"What {_cell(e['metric'])} [^{e['estimate_id']}] is made of:", "", "```mermaid",
                          f"pie title {_safe(e['metric'])} in {_safe(e['unit'])}"]
                lines += [f'    "{_mermaid_label(name, 30)}" : {_num(_first(part["output"]["value"]))}' for name, part in detail["parts"].items()]
                lines += ["```", "", " ".join(f"{_cell(name)} [^{part['calculation']}]." for name, part in detail["parts"].items())]
            if detail.get("years"):
                running, cumulative = 0.0, []
                for year in detail["years"]:
                    running += _first(year["output"]["value"])
                    cumulative.append(running)
                yearly = [_first(y["output"]["value"]) for y in detail["years"]]
                lines += ["", f"{_cell(e['metric'])} [^{e['estimate_id']}] year by year, and in total so far:", "", "```mermaid", "xychart-beta",
                          f'    title "{_mermaid_label(e["metric"], 40)} ({_mermaid_label(e["unit"], 16)})"',
                          "    x-axis [" + ", ".join(f'"{_mermaid_label(y["label"], 12)}"' for y in detail["years"]) + "]",
                          f'    y-axis "{_mermaid_label(e["unit"], 16)}" 0 --> {_num(max(cumulative) * 1.1 or 1)}',
                          "    bar [" + ", ".join(_num(v) for v in yearly) + "]", "    line [" + ", ".join(_num(v) for v in cumulative) + "]",
                          "```", "", "Bars: each year; line: the total so far. " + " ".join(
                              f"{_cell(y['label'])} [^{y['calculation']}]." for y in detail["years"])]
        superseded = [e for e in structure.get("estimates") or [] if not e.get("current")]
        if superseded:
            lines += ["", "Earlier estimates, replaced: " + "; ".join(
                f"{e['estimate_id']} {e['metric']}" for e in superseded) + "."]
        return lines
    if part == "cause_chain":
        causes = [link for link in structure.get("links") or [] if link["relation"] == "causes"]
        if not causes:
            return []
        lines = ["```mermaid", "flowchart LR"]
        for fid in sorted({link["from"] for link in causes} | {link["to"] for link in causes}):
            claim = findings.get(fid, {}).get("claim", fid)
            lines.append(f'    {fid.replace("-", "")}["{_mermaid_label(claim)}"]')
        for link in causes:
            lines.append(f'    {link["from"].replace("-", "")} --> {link["to"].replace("-", "")}')
        lines.append("```")
        return lines
    if part == "architecture":
        components: dict[str, list[str]] = {}
        for fid, tags in (structure.get("tags") or {}).items():
            for t in tags:
                if t["kind"] == "component":
                    components.setdefault(t["value"], []).append(fid)
        if len(components) < 2:
            return []
        edges = set()
        for link in structure.get("links") or []:
            for a in components:
                for b in components:
                    if a != b and link["from"] in components[a] and link["to"] in components[b]:
                        edges.add((a, b, link["relation"]))
        names = {c: f"C{i}" for i, c in enumerate(sorted(components), start=1)}
        lines = ["```mermaid", "flowchart LR"]
        lines += [f'    {names[c]}["{_mermaid_label(c, 40)}"]' for c in sorted(components)]
        lines += [f"    {names[a]} -- {rel} --> {names[b]}" for a, b, rel in sorted(edges)]
        lines += ["```", "", "Components as the findings name them; arrows are recorded relations between their findings."]
        return lines
    charts = structure.get("charts") or {}
    if part == "timeline" and charts.get("events"):
        data = charts["events"]
        lines = ["```mermaid", "timeline", f"    title {_safe(data.get('title') or 'Timeline')}"]
        lines += [f"    {e['date']} : {_safe(e['text'])}" for e in data["events"]]
        lines += ["```", "", *[f"- {e['date']}: {_cell(e['text'])} {_marks(e['findings'])}" for e in data["events"]]]
        return lines
    if part == "phases" and charts.get("phases"):
        data = charts["phases"]
        dated = any(p.get("start") for p in data["phases"])
        lines = ["*Proposed by the research, not a finding: the facts it rests on are cited.*", ""] if data.get("proposal") else []
        lines += ["```mermaid", "gantt", f"    title {_safe(data.get('title') or 'Phases')}", "    dateFormat YYYY-MM-DD",
                  f"    axisFormat {'%Y-%m' if dated else 'day %j'}", "    section Phases"]
        for index, phase in enumerate(data["phases"]):
            start = phase.get("start") or (f"after {' '.join(phase['after'])}" if phase.get("after") else "2000-01-01" if index == 0 or not dated else None)
            if start is None:
                start = f"after {data['phases'][index - 1]['id']}"
            length = phase["end"] if phase.get("start") and phase.get("end") else f"{phase.get('days') or 1}d"
            lines.append(f"    {_safe(phase['name'])} :{phase['id']}, {start}, {length}")
        lines += ["```"]
        if not dated:
            lines += ["", "No dates were recorded: the chart shows each phase's length in days from the start."]
        follows = [(p["id"], a) for p in data["phases"] for a in p.get("after") or []]
        if follows:
            names = {p["id"]: p["name"] for p in data["phases"]}
            lines += ["", "What each phase waits for:", "", "```mermaid", "flowchart LR"]
            lines += [f'    {p["id"]}["{_mermaid_label(p["name"], 40)}"]' for p in data["phases"]]
            lines += [f"    {a} --> {pid}" for pid, a in follows]
            lines += ["```", "", *[f"- {_cell(names[pid])} follows {_cell(names[a])}." for pid, a in follows]]
        cited = [p for p in data["phases"] if p.get("findings")]
        if cited:
            lines += ["", *[f"- {_cell(p['name'])}: {_marks(p['findings'])}" for p in cited]]
        return lines
    if part == "positions" and charts.get("positions"):
        data = charts["positions"]
        x, y = data["x"], data["y"]
        lines = [f"Where each option sits on {x['name']} (left to right: {x['low']} to {x['high']}) and {y['name']} (bottom to "
                 f"top: {y['low']} to {y['high']}). The placement is the research's judgement from the findings cited.", "",
                 "```mermaid", "quadrantChart", f"    title {_safe(data.get('title') or 'Positions')}",
                 f"    x-axis {_safe(x['low'])} --> {_safe(x['high'])}", f"    y-axis {_safe(y['low'])} --> {_safe(y['high'])}"]
        lines += [f"    quadrant-{i} {_safe(q)}" for i, q in enumerate(data.get("quadrants") or [], start=1)]
        lines += [f"    {_safe(item['name'])}: [{item['x']:.2f}, {item['y']:.2f}]" for item in data["items"]]
        lines += ["```", "", f"| Option | {_cell(x['name'])} | {_cell(y['name'])} | Basis |", "|---|---|---|---|"]
        for item in data["items"]:
            refs = [fid for fid in item.get("findings") or [] if fid in findings]
            summary = _mermaid_label(findings[refs[0]]["claim"], 95) if refs else "—"
            basis = f"{_cell(summary)} {_marks(item.get('findings') or [])}".strip() if item.get("findings") else "—"
            lines.append(f"| {_cell(item['name'])} | {item['x']:.2f} | {item['y']:.2f} | {basis} |")
        return lines
    if part == "sequence" and charts.get("walkthrough"):
        data = charts["walkthrough"]
        actors = list(dict.fromkeys(name for step in data["steps"] for name in (step["from"], step["to"])))
        ids = {name: f"A{i}" for i, name in enumerate(actors, start=1)}
        lines = ["```mermaid", "sequenceDiagram"]
        lines += [f"    participant {ids[a]} as {_safe(a)}" for a in actors]
        lines += [f"    {ids[st['from']]}->>{ids[st['to']]}: {_safe(st['text'])}" for st in data["steps"]]
        lines += ["```", "", *[f"{n}. {_cell(st['from'])} → {_cell(st['to'])}: {_cell(st['text'])} {_marks(st['findings'])}"
                               for n, st in enumerate(data["steps"], start=1)]]
        return lines
    return []


EVERY_OPTION, FEW_OPTIONS = "Every option we found", 12  # a longer list stands near the end, so that the reader comes to the point


def _every_option(compared: dict[str, Any]) -> list[str]:
    """Why each option is not on the short list; what was looked at closely is judged in one place only, under "The options"."""
    must = {m["id"]: m["text"] for m in compared.get("must_haves") or []}
    lines = ["| Option | Result | Why |", "|---|---|---|"]
    for stage, word in ((("short",), "Looked at closely"), (("in", "new"), "Possible, but fits less well"), (("out",), "Ruled out")):
        for c in compared.get("candidates") or []:
            if c["stage"] in stage:
                why = "See \u201cThe options\u201d" if stage == ("short",) else _cell(questions.plain_reason(c["why"], must))
                lines.append(f"| {_cell(c['name'])} | {word} | {why}{f' [^{c['finding']}]' if c.get('finding') else ''} |")
    rest = {stage: [_cell(c["name"]) for c in compared.get("candidates") or [] if c["stage"] == stage] for stage in ("later", "other")}
    if rest["later"]:
        lines += ["", f"**Not looked at closely ({len(rest['later'])}).** We sorted all options by name and description first, and looked into the best ones only. These may meet your must-haves too; "
                      f"nobody checked: {', '.join(rest['later'])}."]
    if rest["other"]:
        lines += ["", f"**Something else ({len(rest['other'])}).** They came up in the search, but by their description they do not do what you asked for: {', '.join(rest['other'])}."]
    return lines


def _compared(part: str, compared: dict[str, Any]) -> list[str]:
    """The parts of a comparison, from its records (comparison.py)."""
    from dridh.research import comparison

    listed, criteria, card = compared.get("candidates") or [], compared.get("criteria") or [], compared.get("scores")
    short = [c for c in listed if c["stage"] == "short"]
    names = {c["id"]: c["name"] for c in criteria}
    if part == "long_list" and listed:
        out, inside = [c for c in listed if c["stage"] == "out"], [c for c in listed if c["stage"] in ("in", "new")]
        counted = [f"{n} {word}" for n, word in ((len(out), "ruled out"), (len(inside), "possible, but a worse fit"), (len(short), "looked at closely"),
                                                       (sum(c["stage"] == "later" for c in listed), "not looked into, because others seemed to fit better"), (sum(c["stage"] == "other" for c in listed), "something else")) if n]
        lines = [f"We found {len(listed)} options: {'; '.join(counted)}" + (f" ({', '.join(_cell(c['name']) for c in short)})" if short else "") + "."]
        return lines + ["", *_every_option(compared)] if len(listed) <= FEW_OPTIONS else [*lines, "", f"Each option and why is listed near the end, under \u201c{EVERY_OPTION}\u201d."]
    if part == "compare" and criteria:
        lines = ["You saw these weights before the research started. Dridh computed every score from them.", "", "| What counts | Weight | Why this weight | Based on |", "|---|---|---|---|"]
        lines += [f"| {_cell(c['name'])} | {c['weight']} | {_cell(c['why'])} | {'Our judgement' if c['based_on'] == 'judgement' else 'Your words'} |" for c in criteria]
        lines += ["", "```mermaid", "pie showData", '    title "Weights"', *[f'    "{_mermaid_label(c["name"], 30)}" : {c["weight"]}' for c in criteria if float(c["weight"]) > 0], "```"]
        return lines
    cells = {(c["option"], c["criterion"]): c for c in compared.get("cells") or []}
    if part == "matrix" and short and cells:
        lines = ["| What counts | " + " | ".join(_cell(o["name"]) for o in short) + " |", "|---|" + "---|" * len(short)]
        for c in criteria:
            row = []
            for option in short:
                found = cells.get((option["key"], c["id"]))
                row.append("not known" if found is None else f"{_cell(measure(found['value'], found['unit']) if c['kind'] == 'numeric' else str(found['value']).replace('_', ' '))} [^{found['finding']}]"
                           if found["state"] == "SUPPORTED" else "not known")
            lines.append(f"| {_cell(c['name'])} | " + " | ".join(row) + " |")
        rows = []
        for key, name in comparison.ESTABLISHED.items():
            if key not in names and any(criterion == key for _, criterion in cells):
                said = [cells.get((o["key"], key)) for o in short]
                rows.append(f"| {name} | " + " | ".join(f"{_cell(found['value'])} [^{found['finding']}]" if found and found["state"] == "SUPPORTED" else "not known" for found in said) + " |")
        if rows:
            lines += ["", "**How established each one is.** This gives no points; it is for you to weigh.", "", "| | " + " | ".join(_cell(o["name"]) for o in short) + " |", "|---|" + "---|" * len(short), *rows]
        return lines
    if part == "scores" and card:
        shown, scale = card["names"], float(card["out_of"])
        ranked = sorted(card["results"], key=lambda r: -float(r["total"][0]))
        first = [shown[r["option"]] for r in ranked if r["total"][0] == ranked[0]["total"][0]]
        less = f" The other {_num(100 - scale)} points belong to what we could not find for any option." if scale < 100 else ""
        lines = [f"Out of {card['out_of']}.{less} A range shows how far a score could move with the values we could not find (█ certain, ▒ possible).", "", "| Option | Score | |", "|---|---|---|"]
        for r in ranked:
            low, high = (float(v) for v in r["total"])
            lines.append(f"| {_cell(shown[r['option']])}{' (first together)' if len(first) > 1 and shown[r['option']] in first else ' (leads)' if r['option'] == card['leader'] else ''} | {_num(low)}{'' if low == high else f' to {_num(high)}'} | `{_bar(low, high, scale)}` |")
        flips = [f"{names[s['criterion']]} {s['weight_change']}" for s in card["sensitivity"] if s.get("leader_changes")]
        lines += ["", f"{', '.join(first[:-1])} and {first[-1]} have the same score: the points do not decide between them." if len(first) > 1 else "Another option leads when one of these weights moves by 10 points: " + ", ".join(flips) + "." if flips else "The first place holds when any single weight moves by 10 points."]
        if len(ranked) > 1:
            lines += ["", "```mermaid", "xychart-beta", f'    title "Scores (out of {card["out_of"]})"', "    x-axis [" + ", ".join(f'"{_mermaid_label(shown[r["option"]], 20)}"' for r in ranked) + "]",
                      f'    y-axis "Score" 0 --> {_num(scale)}', "    bar [" + ", ".join(_num(float(r["total"][0])) for r in ranked) + "]", "```"]
        return lines
    totals = sorted((float(r["total"][0]) for r in card["results"]), reverse=True) if card else []
    if part == "sensitivity" and len(totals) > 1 and totals[0] == totals[1]:
        return []  # nobody leads, so there is no lead that could change
    if part == "sensitivity" and card and all("lead" in r for r in card["sensitivity"]) and card["sensitivity"]:
        lead = {(r["criterion"], r["weight_change"]): float(r["lead"]) for r in card["sensitivity"]}
        ids = list(dict.fromkeys(r["criterion"] for r in card["sensitivity"]))
        lines = [f"By how many points {card['names'][card['leader']]} stays ahead when one weight moves by {SENSITIVITY}. Below zero, another option would lead.", "",
                 f"| What counts | Weight −{SENSITIVITY} | Weight +{SENSITIVITY} |", "|---|---|---|"]
        return lines + [f"| {_cell(names[c])} | {_num(lead.get((c, f'-{SENSITIVITY}'), 0.0))} | {_num(lead.get((c, str(SENSITIVITY)), 0.0))} |" for c in ids]
    return []


def _num(value: float) -> str:
    return f"{value:.2f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


def _whole(value: Any) -> str:
    """A recorded value as written, without a trailing .0 on a whole number (2160.0 → 2160); ranges and text unchanged."""
    text = str(value)
    return re.sub(r"^(-?\d+)\.0+$", r"\1", text)


def _figure(value: Any) -> str:
    """A recorded number as a person reads it: 53.65853658 is 53.66, 9126.00 is 9,126, 0.0042137 is 0.00421."""
    try:
        number = Decimal(str(value))
    except (ArithmeticError, ValueError):
        return str(value)
    if not number.is_finite():
        return str(value)
    places = 2 if abs(number) >= 1 or number == 0 else 2 - number.adjusted()  # below 1: three figures that say something
    text = f"{round(number, places):,f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


_NO_PLURAL = {"percent", "software", "people", "data", "staff", "each"}


def _noun(unit: str, one: bool) -> str:
    """A counted thing in the plural ("54 customers"); currencies, symbols and short units stay as they are."""
    if not one and re.fullmatch(r"person (?:hour|day|week|month|year)", unit):
        return unit + "s"
    if one or not re.fullmatch(r"[a-z]{4,}", unit) or unit.endswith("s") or unit in _NO_PLURAL:
        return unit
    return "people" if unit == "person" else unit[:-1] + "ies" if re.search(r"[^aeiou]y$", unit) else unit + "s"


_RATIO_UNITS = frozenset({"ratio", "rate", "share", "fraction"})
_PERCENT_METRIC = re.compile(r"\b(?:margin|share|rate|churn|conversion|percentage|pct)\b", re.IGNORECASE)


def _as_percent_metric(label: str, metric: str, unit: Any, requested_unit: Any = None) -> bool:
    """True when a dimensionless output represents a percentage metric (margin, share, rate, churn, conversion)."""
    clean_unit = str(unit or "").strip().lower().replace("_", " ")
    if clean_unit not in ("", "1", *_RATIO_UNITS):
        return False
    return str(requested_unit or "").strip() == "%" or bool(_PERCENT_METRIC.search(f"{label} {metric}"))


def _percent_text(value: Any) -> str | None:
    items = value if isinstance(value, list) else [value]
    scaled: list[str] = []
    for item in items:
        try:
            number = Decimal(str(item))
        except (ArithmeticError, ValueError):
            return None
        if not number.is_finite() or abs(number) > 1:
            return None
        scaled.append(_figure(number * Decimal(100)))
    return (" to ".join(scaled) if isinstance(value, list) else scaled[0]) + "%"


def measure(value: Any, unit: Any, *, as_percent: bool = False) -> str:
    """A recorded value with its unit, in words: "54 customers", "9,126 USD a month", "85.58%" (for ratios in [-1, 1]), "1.53", "12%"."""
    unit = str(unit or "").strip().replace("_", " ")
    unit_lower = unit.lower()
    if (as_percent or unit_lower in _RATIO_UNITS) and unit_lower in ("", "1", *_RATIO_UNITS):
        if (pct := _percent_text(value)) is not None:
            return pct
    shown = " to ".join(_figure(v) for v in value) if isinstance(value, list) else _figure(value)
    if unit in ("year", "years") and re.fullmatch(r"(?:19|20)\d\d", str(value)):
        return str(value)  # the year 2011, not 2,011 of them
    if unit in ("", "1") or unit_lower in _RATIO_UNITS:
        return shown
    if unit == "%":
        return f"{shown}%"
    top, _, per = unit.partition("/")
    top = _noun(top.strip(), shown == "1")
    if not per:
        return f"{shown} {top}"
    per = per.strip()
    return f"{shown} {top} {'an' if per == 'hour' else 'a'} {per}" if re.fullmatch(r"[a-z]{3,}", per) else f"{shown} {top}/{per}"


def _quote(text: str, limit: int = 180) -> str:
    """A source's words for a note: the characters a web page wrote as codes, one line, never cut inside a word."""
    text = " ".join(html.unescape(text).split())
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:(-") + " …"


def _first(value: Any) -> float:
    """A calculation's value as one number: the low end of a range."""
    return float(value[0] if isinstance(value, list) else value)


def _safe(text: str) -> str:
    """Text for a Mermaid line that has no quoting: no colons, brackets or semicolons, which end or break the line."""
    return _mermaid_label(re.sub(r"[:;#]", " ", str(text)), 60)


def _marks(refs: list[str]) -> str:
    return " ".join(f"[^{r}]" for r in refs)


def _readable_url_title(url: str) -> str:
    """Turn a raw PDF/document URL into a short human-readable title when the page had no <title>."""
    from urllib.parse import unquote, urlparse

    parsed = urlparse(url)
    host = (parsed.hostname or "").removeprefix("www.")
    tail = unquote(parsed.path.rstrip("/").rsplit("/", 1)[-1])
    tail = re.sub(r"[_-]+", " ", tail).strip()
    if tail and host:
        return _mermaid_label(f"{host} — {tail}", 85)
    return host or url[:80]


def _short(entry: dict[str, Any]) -> str:
    """A source as a link with its name (never repeating a raw 100-char URL as the link text)."""
    from dridh.research.dossier import address_of, title_of

    address = address_of(entry)
    label = title_of(entry)
    if address and label.startswith(("http://", "https://")):
        label = _readable_url_title(address)
    return f"[{_cell(label)}]({address})" if address else f"`{label}`"


def _fmt_big_usd(raw: str) -> str:
    val = Decimal(raw)
    if val >= Decimal("1000000000"):
        return f"${val / Decimal('1000000000'):.2f} billion"
    if val >= Decimal("1000000"):
        return f"${val / Decimal('1000000'):.2f} million"
    return f"${val:,.0f}"


def _humanize_prose(text: str) -> str:
    """Clean machine-formatted numbers in prose without altering values: USD_billion, 9-digit raw integers, 2.50E+3."""
    if not text:
        return text
    # 1. Snake-case units: 9.87819 USD_billion -> $9.88 billion
    text = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*USD_(billion|million|thousand)\b",
        lambda m: f"${_figure(m.group(1))} {m.group(2)}",
        text,
        flags=re.IGNORECASE,
    )
    # 2. Raw unformatted USD amounts: USD 3876000000 -> $3.88 billion; USD 60000 -> $60,000; USD 5000 -> $5,000
    text = re.sub(r"\bUSD\s+(\d{4,})\b(?![.,]\d)", lambda m: _fmt_big_usd(m.group(1)), text)
    text = re.sub(r"\b(\d{7,})\s+USD\b", lambda m: _fmt_big_usd(m.group(1)), text)
    # 3. Scientific notation (e.g. 2.50E+3) -> 2,500
    text = re.sub(r"\b(\d+(?:\.\d+)?[Ee][+-]?\d+)\b", lambda m: _figure(m.group(1)), text)
    # 4. Bare 7+ digit integers in Markdown table cells (e.g. | 3876000000 | -> | 3,876,000,000 |)
    text = re.sub(r"(?<=\|\s)([1-9]\d{6,})(?=\s*\|)", lambda m: f"{int(m.group(1)):,}", text)
    return text


def _sort_asked(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Sort requested report sections numerically by leading section number (e.g., 18 -> 20 -> 22; unnumbered last)."""
    def key(item: tuple[int, dict[str, Any]]) -> tuple[int, int, int]:
        idx, entry = item
        m = re.match(r"^\s*(\d+)[.):\s]", str(entry.get("part") or ""))
        return (0, int(m.group(1)), idx) if m else (1, 0, idx)
    return [entry for _, entry in sorted(enumerate(entries), key=key)]


def _anchor(heading: str) -> str:
    slug = re.sub(r"[^\w\s-]", "", heading.casefold())
    return re.sub(r"[-\s]+", "-", slug).strip("-")


def compose(dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any], *, revision: int, generated_at: str) -> str:
    """The report's Markdown: executive-first order with TOC, thematic chapters up front, and audit/question appendix at the back."""
    from dridh.research.coverage import WORDS
    from dridh.research.question import KINDS

    session, kinds, answer = dossier["session"], dossier["session"]["kinds"], synthesis["answer"]
    header = [f"# {synthesis['title']}", "", f"*{', '.join(KINDS[k] for k in kinds)} · {session['id']} · {generated_at[:10]}*"]
    body_lines: list[str] = [
        "", "## In short", "", f"> {_humanize_prose(_cites(answer['text']))}", ">",
        f"> **How sure:** {answer['sure']}. {_humanize_prose(_cites(str(answer.get('why_sure', ''))))}",
    ]
    if str(answer.get("would_change", "")).strip():
        body_lines.append(f"> **What would change it:** {_humanize_prose(_cites(str(answer['would_change'])))}")
    actions = synthesis.get("actions") or []
    body_lines += [">", f"> **What to do:** {_humanize_prose(_cites(str(actions[0]['text'])))}"]
    if synthesis.get("key_numbers"):  # shown from the record, not as the writer typed it
        body_lines += ["", "| Key numbers | |", "|---|---|"]
        for number in synthesis["key_numbers"]:
            record = key_record(dossier, structure, number) or {"shown": number.get("value"), "unit": number.get("unit")}
            as_pct = _as_percent_metric(str(number.get("label") or ""), str(record.get("metric") or number.get("metric") or ""), record.get("unit"), number.get("unit"))
            body_lines.append(f"| {_cell(_humanize_prose(str(number.get('label') or '')))} | {_cell(measure(record['shown'], record.get('unit'), as_percent=as_pct))} [^{number['ref']}] |")
    # 1. Core thematic chapters immediately after the Executive Summary
    parts, chapter = synthesis.get("parts") or {}, ""
    for pid, kind, title, who in parts_of(kinds):
        part = parts.get(pid) or {}
        part_body = _part(pid, who, title, part, dossier, structure, synthesis)
        if not part_body:
            continue
        if len(kinds) > 1 and kind != chapter:
            body_lines += ["", f"## {KINDS[kind]}"]
            chapter = kind
        rendered = part_body if who == "auto" else [_humanize_prose(line) for line in part_body]
        body_lines += ["", f"{'###' if len(kinds) > 1 else '##'} {title}", "", *rendered]
    # 2. Cross-chapter synthesis & next actions
    together = synthesis.get("together") or {}
    if together.get("text"):
        body_lines += ["", "## How it fits together", "", _humanize_prose(_cites(str(together["text"])))]
        if together.get("disagree"):
            body_lines += ["", f"**Where the chapters do not agree:** {_humanize_prose(_cites(str(together['disagree'])))}"]
    body_lines += ["", "## What to do next", ""]
    for index, action in enumerate(actions, start=1):
        extra = ", ".join(x for x in (action.get("who"), action.get("when")) if x)
        body_lines.append(f"{index}. {_humanize_prose(_cites(str(action['text'])))}" + (f" *({extra})*" if extra else ""))
    # 3. Requested deliverables (sorted numerically), gaps, glossary
    if synthesis.get("asked"):
        body_lines += ["", "## What you asked the report to say"]
        for entry in _sort_asked(synthesis["asked"]):
            body_lines += ["", f"### {entry['part']}", "", _humanize_prose(_cites(str(entry["text"])))]
    if synthesis.get("open_points"):
        names = {q["id"]: q["text"] for q in dossier["questions"]}
        body_lines += ["", "## What we could not find, and who could tell", ""]
        for point in synthesis["open_points"]:
            about = f"**{names[point['question']]}** " if point.get("question") in names else ""
            who = f" Who could tell: {str(point['who']).rstrip('.')}." if point.get("who") else ""
            body_lines.append(f"- {about}{_humanize_prose(_cites(str(point.get('text', ''))))} {_humanize_prose(_cites(str(point.get('why', '')).strip()))}{who}")
    if synthesis.get("words"):
        body_lines += ["", "## Words explained", "", *(f"- **{w['word']}:** {w['means']}" for w in synthesis["words"])]
    # 4. Audit & traceability appendix (scope, method, compact Question Index table, options, sources, models)
    body_lines += ["", "## What we were asked, and why", "", *_asked_block(session["question"])]
    if session["said"]:
        body_lines += ["", "| | |", "|---|---|", *(f"| {_cell(s['asks'])} | {_cell(s['words']) if s['known'] else '*Not known: we state what we assume*'} |" for s in session["said"])]
    if dossier.get("assumptions"):
        body_lines += ["", "**We assumed:** " + " ".join(f"{str(a).rstrip('.')}." for a in dossier["assumptions"])]
    body_lines += ["", "## How we looked", "", *_how(dossier, synthesis)]
    body_lines += ["", "## What we found, question by question", "", "| # | Question | Status | Summary |", "|---|---|---|---|"]
    told = {q["question"]: q["text"] for q in synthesis.get("questions") or []}
    for index, question in enumerate(dossier["questions"], start=1):
        summary = _humanize_prose(_cites(told[question["id"]])) if question["id"] in told else _unable(dossier, question)
        body_lines.append(f"| {index} | {_cell(question['text'])} | {WORDS[question['state']]} | {_cell(summary)} |")
    listed = dossier.get("comparison") or {}
    if len(listed.get("candidates") or []) > FEW_OPTIONS and any(pid.endswith(".long_list") for pid, *_ in parts_of(kinds)):
        body_lines += ["", f"## {EVERY_OPTION}", "", *_every_option(listed)]
    body_lines += _sources(dossier, set(re.findall(r"\[\^([A-Z][\w-]*)\]", "\n".join(body_lines))))
    body_lines += _cost(dossier)
    h2s = [line[3:].strip() for line in body_lines if line.startswith("## ")]
    toc = ["", "## Contents", "", *(f"- [{h}](#{_anchor(h)})" for h in h2s)] if len(h2s) >= 5 else []
    lines = [*header, *toc, *body_lines]
    clean: list[str] = []
    for line in "\n".join(lines).split("\n"):
        if line or (clean and clean[-1]):
            clean.append(line)
    return _numbered("\n".join(clean).rstrip(), dossier, structure)


LONG_QUERY_CHARS, LONG_QUERY_LINES = 800, 15  # above this, summarize in report and point to verbatim dossier (D62)


def _asked_block(question_text: str) -> list[str]:
    """Keep short requests verbatim in the report; summarize huge requests and point to the verbatim dossier (D62)."""
    raw_lines = question_text.splitlines()
    if len(question_text) <= LONG_QUERY_CHARS and len(raw_lines) <= LONG_QUERY_LINES:
        return ["> " + line for line in raw_lines]
    preview: list[str] = []
    chars = 0
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if len(preview) >= 8 or chars + len(stripped) > 520:
            break
        preview.append("> " + stripped)
        chars += len(stripped)
    if not preview:
        preview = ["> " + question_text[:500].strip() + "…"]
    return [*preview, "", f"*Full original request ({len(raw_lines)} lines, {len(question_text):,} characters) is kept word for word in the research dossier (`001-RESEARCH-DOSSIER.md`).*"]


def used(dossier: dict[str, Any], synthesis: dict[str, Any]) -> int:
    """How many findings the report rests on: those its text cites, and those behind its tables."""
    compared = dossier.get("comparison") or {}
    named = set(re.findall(r"Q\d+-F\d+", json.dumps(synthesis))) | {str(x.get("finding") or "") for x in [*(compared.get("cells") or []), *(compared.get("candidates") or [])]}
    return len(named & {f["finding_id"] for f in dossier["findings"]})


def _how(dossier: dict[str, Any], synthesis: dict[str, Any]) -> list[str]:
    work, asked = dossier["work"], len(dossier["questions"])
    first = sum(f["proof"] == "first-hand" for f in dossier["findings"])
    searched = f"searched {work['searches']} time{'' if work['searches'] == 1 else 's'}, " if work["searches"] else ""
    sources = len({_short(e) for e in dossier["evidence"]})  # as many as the table lists
    lines = [f"We split the question into {asked}, {searched}read {sources} source{'' if sources == 1 else 's'} and kept "
             f"{len(dossier['findings'])} findings, {first} of them from the owner or the original itself. This report uses {used(dossier, synthesis)} of them. Every finding quotes its source word for word. A second agent, the Reviewer, "
             "and Jev each checked whether the quotes prove the claims."]
    if work["troubles"]:
        lines += ["", "What did not work on the way:", "", *(f"- {t}" for t in work["troubles"])]
    return lines


_PRIVATE_IP = re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|127\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b")


def _plain_looked(text: str) -> str:
    """Remove internal record IDs, need labels, error codes, and private IPs from dead-end notes shown to readers."""
    out = _PRIVATE_IP.sub("a private address", str(text))
    out = re.sub(r"\bAUTHORIZATION_DENIED\b", "blocked", out)
    out = re.sub(r"\bD-\d+(?:#\d+(?:/#?\d+)*)?\b", "", out)
    out = re.sub(r"\b(?:EV|CAL|EST)-\d+(?:\.\d+)?(?:@\d+)?\b|\bQ\d+-F\d+\b", "", out)
    out = re.sub(r"(?:^|(?<=[;:]))\s*N\d+\b[: ]*", " ", out)
    out = re.sub(r"\(\s*[,;:/\s]*\)", "", out)
    out = re.sub(r"\s*,\s*(?=[.);]|$)", "", out)
    out = re.sub(r"\s+([,.;:)])", r"\1", out)
    out = re.sub(r"\(\s+", "(", out)
    return " ".join(out.split()).strip(" .;,:")


def _unable(dossier: dict[str, Any], question: dict[str, Any]) -> str:
    looked = [cleaned for n in dossier.get("looked") or [] if n["question"] == question["id"] and (cleaned := _plain_looked(str(n["text"])))]
    return f"We were unable to find an answer in {question['tries']} tries." + (f" Where we looked: {'; '.join(looked)}." if looked else "")


def _part(pid: str, who: str, title: str, part: dict[str, Any], dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any]) -> list[str]:
    state, why, name = part.get("state"), _cites(str(part.get("why") or "").strip()), pid.partition(".")[2]
    if who == "auto" and _optional(pid) and state in ("not_applicable", "not_available"):  # a drawing with nothing to draw: no use to the reader
        return []
    if state in ("not_applicable", "not_available"):  # an empty part says why, so it is never silently missing
        return [f"*{PART_STATE_WORDS[state]}: {why}*"]
    if who == "auto":
        body = _auto(pid, dossier, structure)
    else:
        body = [x for p in part.get("paragraphs") or [] for x in (_cites(str(p)), "")]
        if name == "options" and synthesis.get("options"):
            body += ["", "| Option | Verdict | Why |", "|---|---|---|"] + [
                f"| {_cell(o.get('id'))} | {VERDICTS.get(o.get('verdict'), '')} | {_cites(_cell(o.get('facts', '')))} |" for o in synthesis["options"]]
        if name == "risks" and synthesis.get("risks"):
            body += ["", "| Risk | Likelihood | What reduces it |", "|---|---|---|"] + [
                f"| {_cites(_cell(r.get('text')))} | {_cell(r.get('likelihood', ''))} | {_cites(_cell(r.get('reduce', '')))} |" for r in synthesis["risks"]]
    if not any(line.strip() for line in body):
        return []
    return [f"*{PART_STATE_WORDS[state]}: {why}*", "", *body] if state == "partial" else body


def _sources(dossier: dict[str, Any], cited: set[str]) -> list[str]:
    """The sources behind what the report says; the rest of what was read is in the dossier."""
    from dridh.research import trust

    if not dossier["evidence"]:
        return []
    used = {item["ref"].split(".")[0].split("@")[0] for f in dossier["findings"] if f["finding_id"] in cited for item in f["evidence"]}
    behind = [e for e in dossier["evidence"] if e["evidence_id"] in used] or dossier["evidence"]
    lines, seen = ["", "## Sources, and how far to trust them", "", "| | Source | Why | Dated |", "|---|---|---|---|"], set()
    for level in (trust.HIGH, trust.MEDIUM, trust.LOW):
        for entry in behind:
            if entry["trust"]["level"] != level or _short(entry) in seen:
                continue
            seen.add(_short(entry))
            source = entry["source"]
            raw_why = re.sub(r"\bof Q\d+ \(wikidata\)", "(wikidata)", str(entry["trust"]["why"]))
            why = raw_why + ("; visible after login" if source.get("needs_login") and "login" not in raw_why else "")
            dated = source.get("published") or ("—" if entry["type"] != "CODE" else str(entry["captured_at"])[:10])
            lines.append(f"| {trust.MARKS[level]} | {_short(entry)} | {_cell(why)} | {_cell(dated)} |")
    if more := len({_short(e) for e in dossier["evidence"]} - seen):
        lines += ["", f"We read {more} more; they are in the dossier."]
    if any("best known sites" in entry["trust"]["why"] for entry in behind):
        from dridh.research.ranks import CREDIT

        lines += ["", f"*{CREDIT}*"]
    return lines


ROLE_WORDS = {"plan": "Plan", "investigate": "Investigators", "review": "Reviewer", "write": "Report", "review-report": "Review of the report", "second": "Second opinions, and sorting many options", "challenge": "Looking for what speaks against it"}


def _paid(cost: float) -> str:
    return f"${cost:.2f}" if cost else "none reported"  # a free model, or a provider that does not say


def _cost(dossier: dict[str, Any]) -> list[str]:
    usage = [u for u in dossier["work"]["usage"] if u["tokens"] or u["cost_usd"]]
    if not usage:
        return []
    lines = ["", "## Models and cost", "", "Up to the writing of this report.", "", "| Work | Model | Runs | Tokens | Cost |", "|---|---|---|---|---|"]
    lines += [f"| {ROLE_WORDS[u['role']]} | {_cell(u['model'])} | {u['runs']} | {u['tokens']:,} | {_paid(u['cost_usd'])} |" for u in usage]
    return [*lines, f"| **Together** | | {sum(u['runs'] for u in usage)} | {sum(u['tokens'] for u in usage):,} | {_paid(sum(u['cost_usd'] for u in usage))} |"]


_MARK = re.compile(rf"\[\^({_ID})\]")


_CTA_QUOTE = re.compile(r"\b(?:browse our|view our|explore our|learn more|get started|sign up|read more|see full|click here|full catalog|docs?\s+home)\b|^guided\s+\S+\s+and\s+\S+\s+registration$", re.IGNORECASE)


def _quote_score(words: str, title: str) -> tuple[int, int, int, int, int]:
    """Prefer substantive sentences over page headers, titles, breadcrumb bars, or nav/CTA boilerplate for report footnotes (D59)."""
    clean = " ".join(words.split())
    clean_title = " ".join(title.split())
    is_title = int(bool(clean_title) and (clean.casefold() == clean_title.casefold() or (len(clean) <= 60 and clean.casefold() in clean_title.casefold())))
    looks_nav = int((" | " in clean or " › " in clean or " / " in clean or " » " in clean) and len(clean) < 100)
    has_num = bool(re.search(r"[$€£₹]|\d", clean))
    looks_cta = int((len(clean) < 90 and not has_num and bool(_CTA_QUOTE.search(clean))) or (len(clean) < 40 and not has_num))
    has_sentence = int(bool(re.search(r"[.!?]|\d", clean)) and len(clean.split()) >= 6)
    return (1 - is_title, 1 - looks_nav, 1 - looks_cta, has_sentence, min(len(clean), 240))


def _best_evidence(finding: dict[str, Any], register: dict[tuple[str, int], dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
    """Pick the most substantive quoted excerpt for a footnote rather than blindly taking the first (D59)."""
    from dridh.research.dossier import title_of

    candidates: list[tuple[tuple[int, int, int, int, int], int, dict[str, Any], str]] = []
    for index, item in enumerate(finding["evidence"]):
        entry = register[(item["evidence_id"], item["revision"])]
        words = next((x["text"] for x in entry["excerpts"] if x["id"] == item["ref"].split("@")[0]), "")
        candidates.append((_quote_score(words, title_of(entry)), -index, entry, words))
    if not candidates:
        return []
    best = max(candidates, key=lambda c: (c[0], c[1]))
    return [(best[2], best[3])]


def _numbered(text: str, dossier: dict[str, Any], structure: dict[str, Any]) -> str:
    """References become 1, 2, 3 in the order they appear, each with a note: what it says, its exact words and where they are."""
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    calculations = {c["calculation_id"]: c for c in dossier.get("calculations") or []}
    estimates = {e["estimate_id"]: e for e in structure.get("estimates") or []}
    register = {(e["evidence_id"], e["revision"]): e for e in dossier["evidence"]}
    order: dict[str, int] = {}
    # A record that is no longer there has nothing to show: its mark is left out, and the report is not held up.
    text = _MARK.sub(lambda m: f"[^{order.setdefault(m.group(1), len(order) + 1)}]" if any(m.group(1) in known for known in (findings, calculations, estimates)) else "", text)
    if not order:
        return text + "\n"
    notes = []
    for ref, number in order.items():
        if ref in findings:
            finding = findings[ref]
            quotes = [f"“{_quote(words)}” {_short(entry)}" for entry, words in _best_evidence(finding, register)]
            sure = {"doubted": ", not fully confirmed"}.get(finding.get("judged") or "", "")
            notes.append(f"[^{number}]: {finding['claim'].rstrip('.')} ({CLASS_WORDS[finding['classification']]}{sure}). {' · '.join(quotes)}".rstrip())
        elif ref in calculations:
            c = calculations[ref]
            notes.append(f"[^{number}]: Calculated by Dridh: {c.get('metric')} = {measure(c['output']['value'], c['output']['unit'], as_percent=_as_percent_metric('', str(c.get('metric') or ''), c['output'].get('unit')))} ({c.get('formula')})"
                         + (", with assumed values" if c.get("uses_assumption") else "") + ".")
        else:
            e = estimates[ref]
            notes.append(f"[^{number}]: An estimate of {e['metric']}: " + ", ".join(
                f"{k} {measure(e['scenarios'][k]['output']['value'], e['unit'])}" for k in ("low", "mid", "high") if k in e["scenarios"]) + ".")
    return "\n".join([text, "", "---", "", *notes]) + "\n"


# ------------------------------------------------------------------------------------------------- writing


ONLY_CHANGES = ("Dridh kept the rest of your text. Send only what you change, in the same shape: {synthesis: {questions: [the ones named], options: [the ones named], parts: {the parts named}}}. "
                "A list of risks, actions, key numbers, open points or words is sent whole. "
                "A field or part sent as null is removed.")


def _draft(workspace: WorkspaceInfo, task: dict[str, Any]) -> Path:
    return Path(workspace.root) / "state" / "research" / f"{task['session_id']}-report-draft-{task['id']}.json"


def whole(connection: sqlite3.Connection, workspace: WorkspaceInfo, task: dict[str, Any], payload: dict[str, Any]) -> dict[str, Any]:
    """What the Report Writer sent, put into what Dridh has already: its last refused text, or the report it changes. So it sends only what it
    changes. A field written beside ``synthesis`` instead of in it is taken as meant."""
    from dridh.research import comparison, sessions

    if not isinstance(payload.get("synthesis", {}), dict):
        return payload
    sent = {**{k: v for k, v in payload.items() if k in TOP}, **payload.get("synthesis", {})}
    before = latest(connection, task["session_id"])
    try:
        kept = json.loads(_draft(workspace, task).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept = json.loads(before["synthesis_json"]) if before else {}
    formats = {pid for pid, *_ in parts_of(sessions.kinds(connection, task["session_id"]))}
    kept = _only_known(kept)
    stages = {str(c["name"]).casefold(): c["stage"] for c in comparison.candidates(connection, task["session_id"])}
    if "short" in stages.values() and isinstance(kept.get("options"), list):
        kept["options"] = [o for o in kept["options"] if isinstance(o, dict) and stages.get(str(o.get("id")).casefold(), "short") == "short"]
    if isinstance(kept.get("parts"), dict):
        kept["parts"] = {pid: part for pid, part in kept["parts"].items() if pid in formats}
    out = {**kept, **{k: v for k, v in sent.items() if v is not None}}
    for name in ("answer", "parts", "together"):
        if isinstance(kept.get(name), dict) and isinstance(sent.get(name), dict):
            out[name] = {k: v for k, v in {**kept[name], **sent[name]}.items() if v is not None}
    for name in [k for k, v in sent.items() if v is None]:
        out.pop(name, None)
    for name, key in (("questions", "question"), ("options", "id")):
        old, new = kept.get(name), sent.get(name)
        if isinstance(old, list) and isinstance(new, list) and all(isinstance(i, dict) and i.get(key) for i in [*old, *new]):
            changed = {str(i[key]): i for i in new}
            out[name] = [{**i, **changed.pop(str(i[key]), {})} for i in old] + list(changed.values())
    return {**{k: v for k, v in payload.items() if k not in TOP and k != "synthesis"}, "synthesis": out}


def _only_known(synthesis: Any) -> dict[str, Any]:
    """A kept text without the fields that no report has. Each was named when it was sent; kept, it would stand in the way for ever."""
    if not isinstance(synthesis, dict):
        return {}

    def fields(value: Any, known: Any) -> Any:
        return {k: v for k, v in value.items() if k in known} if isinstance(value, dict) else value

    out = {k: v for k, v in synthesis.items() if k in TOP}
    for name, value in out.items():
        if name == "parts" and isinstance(value, dict):
            out[name] = {pid: fields(part, ("paragraphs", "state", "why")) for pid, part in value.items()}
        elif name in SHAPE:
            out[name] = [fields(item, SHAPE[name]) for item in value] if isinstance(value, list) else fields(value, SHAPE[name])
    return out


def keep_draft(workspace: WorkspaceInfo, task: dict[str, Any], synthesis: dict[str, Any]) -> None:
    from dridh.research.dossier import atomic_write

    atomic_write(_draft(workspace, task), canonical_json(synthesis))


_LIST_ITEM = re.compile(r"^\s*(?:\*{0,2}\d+[.)|]\*{0,2}\s*\S|[-*•]\s+\S|\*{0,2}[A-Z][.)]\*{0,2}\s+\S)", re.MULTILINE)
_HANDWAVE = re.compile(r"\b(?:covered|addressed|answered|included|presented|discussed)\s+(?:across|throughout|in|within)\s+(?:the\s+|its\s+)?(?:other\s+|earlier\s+|various\s+)?(?:parts?|sections?|chapters?|report)\b", re.IGNORECASE)


def _requested_items(their_words: str) -> int:
    """Count numbered, bulleted, lettered, or tabular deliverable rows in a requested report section."""
    rows = len(_LIST_ITEM.findall(their_words or ""))
    table_rows = sum(1 for line in (their_words or "").splitlines() if "|" in line and not re.fullmatch(r"[\s|:-]+", line) and not re.match(r"^\s*#?\s*\|\s*Deliverable", line, re.IGNORECASE))
    return max(rows, max(0, table_rows - 1))


def _check_asked_sections(asked_specs: list[dict[str, str]], written: dict[str, str]) -> list[str]:
    """Reject one-paragraph hand-waves when a requested section lists multiple specific items (D61)."""
    problems: list[str] = []
    for spec in asked_specs:
        part, text = spec["part"], written.get(spec["part"], "")
        if not text:
            continue
        item_count = _requested_items(spec.get("their_words") or "")
        if item_count < 3:
            continue
        answered_lines = len(_LIST_ITEM.findall(text)) + sum(1 for line in text.splitlines() if "|" in line and not re.fullmatch(r"[\s|:-]+", line))
        if _HANDWAVE.search(text) and answered_lines < min(item_count, 3):
            problems.append(f"asked[{part}]: the person's request lists {item_count} specific items here; do not claim they are covered across other parts in one paragraph. Answer each item explicitly or state plainly what was not found.")
        elif answered_lines < min(item_count, 3):
            problems.append(f"asked[{part}]: the person's request lists {item_count} specific items here; format them as scannable bulleted or numbered items (one per line) instead of a single paragraph.")
    return problems


def write(connection: sqlite3.Connection, workspace: WorkspaceInfo, task: dict[str, Any], synthesis: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.report.write``: check it, put the report together, and keep it. Every problem is named at once."""
    from dridh.research import flow, plan, sessions
    from dridh.research.dossier import atomic_write, folder_path

    session_id = task["session_id"]
    body = records(connection, workspace, session_id)
    problems = check(body, body["structure"], synthesis)
    written = {" ".join(str(a.get("part") or "").split()): str(a.get("text") or "").strip() for a in synthesis.get("asked") or [] if isinstance(a, dict)}
    asked_specs = [a for a in plan.asked_of_report(connection, session_id) if a["as"] == "content"]
    asked = [a["part"] for a in asked_specs]
    if left := [part for part in asked if not written.get(part)]:
        problems.append(f"asked: the person asks the report itself for these; write each, or name the part that says it already: {'; '.join(left)}")
    if extra := [part for part in written if part not in asked]:
        problems.append(f"asked: only what is named in asked_of_the_report, with its part copied exactly; not {'; '.join(extra)}")
    problems += _check_asked_sections(asked_specs, written)
    counted = _draft(workspace, task).with_suffix(".style")
    rounds = len(counted.read_text(encoding="utf-8")) if counted.is_file() else 0
    fields = _walk(synthesis)[0]
    hard = [*_ties(body, fields), *_plain(fields)] if rounds < STYLE_ROUNDS else []
    if hard:
        atomic_write(counted, "x" * (rounds + 1))
    if problems or hard:
        raise _error("The report does not follow the rules yet." if problems else "The report is right, but hard to read.", *problems, *hard, recovery=ONLY_CHANGES)
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_report WHERE session_id=?", (session_id,)).fetchone()[0]
    generated_at, kept = utc_now(), canonical_json(body)
    markdown = compose(body, body["structure"], synthesis, revision=revision, generated_at=generated_at)
    folder = Path(folder_path(sessions.get(connection, session_id)["folder"]))
    relative = str(folder / REPORTS_FOLDER / f"{REPORT_NAME}-revision-{revision}.md")
    atomic_write(Path(workspace.project_root) / relative, markdown)
    atomic_write(Path(workspace.project_root) / folder / f"{REPORT_NAME}.md", markdown)  # the latest one, for whoever opens the folder
    digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    connection.execute("INSERT INTO research_report (session_id, revision, records_sha256, records_json, synthesis_json, relative_path, markdown_sha256, written_by, generated_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (session_id, revision, hashlib.sha256(kept.encode()).hexdigest(), kept, canonical_json(synthesis), relative, digest, actor, generated_at))
    append_ledger(connection, "RESEARCH_REPORT_WRITTEN", actor, {"session_id": session_id, "revision": revision, "markdown_sha256": digest})
    flow.done(connection, task["id"], "", actor)
    _draft(workspace, task).unlink(missing_ok=True)
    counted.unlink(missing_ok=True)
    return {"session_id": session_id, "revision": revision, "path": relative, "next": "The report is kept. The Reviewer reads it next. End your turn."}


def read(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    """``research.report.read``: the report as the person will see it."""
    report = latest(connection, session_id)
    if report is None:
        raise _error("There is no report yet.", session_id)
    from dridh.research import plan

    asked = plan.asked_of_report(connection, session_id)
    return {"session_id": session_id, "revision": report["revision"], **({"asked_of_the_report": asked} if asked else {}), "report": for_readers((Path(workspace.project_root) / report["path"]).read_text(encoding="utf-8"))}


def verify_file(workspace: WorkspaceInfo, report: dict[str, Any]) -> bool:
    path = Path(workspace.project_root) / report["path"]
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == report["markdown_sha256"]


# ------------------------------------------------------------------------------------------------- the person's decision


def decision(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM research_decision WHERE session_id=? ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
    return None if row is None else dict(row)


def decide(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, *, answer: str, revision: int, sha256: str, reviewer: str, wanted: str = "") -> dict[str, Any]:
    """The person approves the report, or asks for changes: in the text (the Report Writer), or in the facts (an Investigator looks again)."""
    from dridh.approvals.human_approval import check_reviewer, refuse_agent_session
    from dridh.research import plan, sessions
    from dridh.research.question import flat

    refuse_agent_session()
    name, report = check_reviewer(reviewer), latest(connection, session_id)
    if report is None or report["revision"] != revision or report["markdown_sha256"] != sha256:
        raise _error("The report changed since it was shown; nothing was recorded.", session_id, code=ErrorCode.INVALID_TRANSITION)
    if not verify_file(workspace, report):
        raise _error("The report's file was changed after it was written, so it is not the one that was reviewed.", report["path"], code=ErrorCode.INVALID_TRANSITION,
                     recovery="Ask for a change of the text: Dridh writes it again.")
    approved, words = answer == "approve", flat(wanted)
    if not approved and not words:
        raise _error("Say what should change.")
    connection.execute("INSERT INTO research_decision (session_id, report_revision, report_sha256, decision, wanted, decided_by, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (session_id, revision, sha256, "APPROVED" if approved else "CHANGES", words, f"human:{name}", utc_now()))
    append_ledger(connection, "RESEARCH_DECISION", f"human:{name}", {"session_id": session_id, "report_revision": revision, "decision": "APPROVED" if approved else "CHANGES"})
    if approved:
        sessions.move(connection, session_id, "APPROVED", f"human:{name}", allowed=("REVIEW",))
        return {"session_id": session_id, "decision": "APPROVED", "path": report["path"]}
    last = connection.execute("SELECT COALESCE(MAX(id), 0) FROM research_task WHERE session_id=?", (session_id,)).fetchone()[0]
    sessions._say(connection, session_id, "report_change", words, "form")
    sessions._event(connection, session_id, "changes_asked", f"human:{name}", detail={"after_task": last, "facts": answer == "facts"})
    if answer == "facts":
        plan.add_question(connection, session_id, {"text": words, "done_when": "What you asked for here is answered", "serves": words}, found_by="", actor=f"human:{name}")
    sessions.move(connection, session_id, "RUNNING", f"human:{name}", allowed=("REVIEW",))
    return {"session_id": session_id, "decision": "CHANGES", "facts": answer == "facts"}
