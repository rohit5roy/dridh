"""The readable research report (RESEARCH-REPORT-FORMATS.md): written by the report agent from one dossier revision,
checked and composed by Dridh.

* The dossier stays the record. The report adds no facts: the report agent (``dridh/reporter``) sees only the dossier
  JSON at one revision (``research.report.context``) and returns a structured synthesis (``research.report.write``).
* Dridh checks the synthesis before it is kept: every reference ([F-001], [CAL-002], [EST-001]) exists in that dossier
  revision; an unverified or contested finding is cited only under "What we could not confirm"; a sentence that rests
  only on inferred findings is worded as a conclusion, not a fact; every number in a sentence matches a number in what
  that sentence cites; every deliverable the brief promised is there.
* Dridh then composes the report deterministically, in the shape of its kind of research: the answer first, what to
  do, key numbers, the kind's own parts (with tables and Mermaid charts built only from recorded data), the requested
  deliverables, what could not be confirmed, and the question as asked. The same synthesis always gives the same file.
* The decision binds both: the confirmation names the dossier and the report hash (dossier.py).
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import sqlite3
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

REPORT_NAME = "002-RESEARCH-REPORT"
REPORTS_FOLDER = "reports"  # every report revision, as written
SENSITIVITY = 10  # points a weight moves in the sensitivity check (comparison.SENSITIVITY_POINTS)
REF = re.compile(r"\[((?:F|CAL|EST)-\d{3,})(?:\s*,\s*((?:F|CAL|EST)-\d{3,}))*\]")
REF_TOKEN = re.compile(r"(?:F|CAL|EST)-\d{3,}")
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
TIER_NAMES = {"owner": "The owner's own documentation", "standard": "Standards and regulators", "third_party": "Third-party data",
              "community": "Community and forums", "code": "Code", "person": "Provided by a person", None: "Other sources"}

# The parts of each kind of research, in order: (id, title, who writes it). "agent" parts are paragraphs the report
# agent writes; "auto" parts are drawn by Dridh from recorded data and appear only when there is data for them.
FORMATS: dict[str, list[tuple[str, str, str]]] = {
    "build_vs_buy": [("options", "The options", "agent"), ("compare", "How we compared", "auto"), ("matrix", "Option against criteria", "auto"),
                     ("scores", "Scores", "auto"), ("sensitivity", "How sensitive the lead is", "auto"), ("cost", "Cost", "auto"),
                     ("positions", "Positioning", "auto"), ("conditions", "Blockers and conditions", "agent"),
                     ("risks", "Risks", "agent"), ("phasing", "Phasing", "agent"), ("phases", "Phases", "auto"), ("timeline", "Timeline", "auto")],
    "comparison": [("options", "The options", "agent"), ("compare", "How we compared", "auto"), ("matrix", "Option against criteria", "auto"),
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
    "competitive": [("landscape", "Landscape", "agent"), ("positions", "Positioning", "auto"), ("capabilities", "Who does what", "agent"),
                    ("timeline", "Timeline", "auto"), ("gaps", "Gaps", "agent")],
}
KIND_NAMES = {"codebase": "Codebase investigation", "problem": "Problem investigation", "comparison": "Comparison",
              "technology": "Technology assessment", "feasibility": "Feasibility study", "build_vs_buy": "Build versus buy",
              "market": "Market research", "competitive": "Competitive analysis"}


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details[:20], recovery=recovery)


# ------------------------------------------------------------------------------------------------- reading


def _dossier_row(connection: sqlite3.Connection, session_id: str, revision: int | None = None) -> sqlite3.Row:
    query = "SELECT * FROM research_dossier WHERE session_id=?" + (" AND revision=?" if revision else "") + " ORDER BY revision DESC LIMIT 1"
    row = connection.execute(query, (session_id, revision) if revision else (session_id,)).fetchone()
    if row is None:
        raise _error("There is no dossier yet: the report is written from a generated dossier.", session_id,
                     code=ErrorCode.INVALID_TRANSITION)
    return row


FOOTNOTE_MARKS = re.compile(r"(?:\[\^((?:F|CAL|EST)-\d{3,})\])+")
FOOTNOTE_LINE = re.compile(r"^\[\^((?:F|CAL|EST)-\d{3,})\]:\s*(?:\1,\s*)?(.*)$")


def for_readers(markdown: str) -> str:
    """The report for readers that do not draw Markdown footnotes (both panels): each run of marks becomes one bracket,
    [F-001, F-002], and the footnotes become a Notes list. The report file itself keeps its footnotes."""
    body, notes = [], []
    for line in markdown.splitlines():
        found = FOOTNOTE_LINE.match(line)
        if found:
            notes.append(f"- **{found.group(1)}**: {found.group(2)}")
        else:
            body.append(FOOTNOTE_MARKS.sub(lambda m: " [" + ", ".join(re.findall(r"\[\^([^\]]+)\]", m.group(0))) + "]", line)
                        .replace("  [", " ["))
    while body and body[-1].strip() in ("", "---"):
        body.pop()
    return "\n".join(body + (["", "## Notes", "", *notes] if notes else [])) + "\n"


def promised_deliverables(dossier: dict[str, Any]) -> list[dict[str, str]]:
    """What the agreed brief promised, numbered D1, D2, ... in its order: the report names them by id."""
    return [{"id": f"D{n}", "text": str(text)} for n, text in enumerate((dossier.get("plan") or {}).get("deliverables") or [], start=1)]


def deliverable_id(dossier: dict[str, Any], given: Any) -> str | None:
    """The id a deliverable's `for` names: the id itself, or the promised text in full (spacing and case aside)."""
    said = " ".join(str(given or "").split()).casefold()
    for item in promised_deliverables(dossier):
        if said in (item["id"].casefold(), " ".join(item["text"].split()).casefold()):
            return item["id"]
    return None


PAGE_CHARS = 30_000  # what one tool answer carries whole: the report agent reads a long dossier in pages of this size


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
    """The dossier in pages for `research.report.context`: each page's content is at most PAGE_CHARS, small keys are packed
    together, and each page says what it holds. Nothing is left out, and in order the pages are the dossier."""
    out: list[dict[str, Any]] = []
    packed: dict[str, Any] = {}

    def flush() -> None:
        nonlocal packed
        if packed:
            out.append({"what": "the dossier's " + ", ".join(packed), "content": packed})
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


def _check_reportable(connection: sqlite3.Connection, session_id: str) -> str:
    """The session's state, when a report can be read or written for it; otherwise a refusal that names the next step."""
    from dridh.research import sessions

    state = sessions.get(connection, session_id)["state"]
    if state in ("IN_REVIEW", "APPROVED"):
        return state
    nxt = {"OPEN": "the Researcher is still working: wait for it to generate the dossier (research.generate), then the report is written",
           "BRIEFING": "the plan is not agreed yet: the person answers the plan form in their chat first",
           "PAUSED": "research is paused: the person raises the limit or resumes it from the decision form in their chat",
           "REJECTED": "the dossier was rejected: a new dossier revision is generated first, then reviewed",
           "CHANGES_REQUESTED": "changes were requested: generate a new dossier revision first",
           "CLOSED": "the session is closed: no report is written for it"}.get(state, "the dossier must be in review or approved")
    raise _error(f"A report is written for a dossier in review or approved, and {session_id} is {state}.", nxt,
                 code=ErrorCode.INVALID_TRANSITION, recovery=f"Next step: {nxt}.")


WRITER_MINUTES = 15  # a Report Writer that asked for nothing for this long is taken to have stopped


def writing(connection: sqlite3.Connection, session_id: str, dossier_revision: int) -> dict[str, Any] | None:
    """The Report Writer at work on this dossier revision, if there is one: ``{writer, since}``."""
    row = connection.execute("SELECT event, detail_json, created_at FROM research_session_event WHERE session_id=? AND event IN "
                             "('report_started','report_stopped','report_written') ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
    if row is None or row["event"] != "report_started":
        return None
    detail = json.loads(row["detail_json"])
    age = (datetime.fromisoformat(utc_now()) - datetime.fromisoformat(row["created_at"])).total_seconds()
    if detail.get("dossier_revision") != dossier_revision or age > WRITER_MINUTES * 60:
        return None
    return {"writer": detail.get("writer"), "since": row["created_at"], "seconds": age}


def claim(connection: sqlite3.Connection, session_id: str, writer: str | None) -> None:
    """One Report Writer at a time. Two of them (Dridh's, and one an agent started) wrote two different reports, and the second
    replaced the one the person was reading. The report a person approved is never written again."""
    from dridh.research import sessions

    state = _check_reportable(connection, session_id)
    revision = _dossier_row(connection, session_id)["revision"]
    if latest(connection, session_id, revision) is not None and state == "APPROVED":
        raise _error("The person approved this report, so it is not written again.", session_id, code=ErrorCode.INVALID_TRANSITION,
                     recovery="Stop here. A new report follows a new dossier revision only.")
    now = writing(connection, session_id, revision)
    if now and writer and now["writer"] != writer:
        raise _error("Another Report Writer is already writing this report.", session_id, code=ErrorCode.CONFIGURATION_CONFLICT,
                     recovery="Stop here and say nothing: the person sees the report when it is finished.")
    if writer and (now is None or now["seconds"] > 60):
        sessions._event(connection, session_id, "report_started", f"agent:{writer}", detail={"writer": writer, "dossier_revision": revision})


def release(connection: sqlite3.Connection, session_id: str, writer: str) -> None:
    """A Report Writer ended without a report: the next one may start at once."""
    from dridh.research import sessions

    row = connection.execute("SELECT MAX(revision) FROM research_dossier WHERE session_id=?", (session_id,)).fetchone()
    now = writing(connection, session_id, row[0]) if row[0] else None
    if now and now["writer"] == writer:
        sessions._event(connection, session_id, "report_stopped", "dridh", detail={"writer": writer})


def context(connection: sqlite3.Connection, session_id: str, page: int | None = None) -> dict[str, Any]:
    """``research.report.context``: everything the report agent may use, and nothing else: the dossier JSON of the latest
    revision, the parts its kind of research needs, and the rules Dridh checks. The short parts come first and the
    dossier last: a client that shortens a long tool answer keeps what the writer must follow."""
    from dridh.research import coverage
    from dridh.research import structure as structures

    state = _check_reportable(connection, session_id)
    row = _dossier_row(connection, session_id)
    dossier = json.loads(row["dossier_json"])
    paged = pages(dossier)
    if page is not None:
        if not isinstance(page, int) or not 1 <= page <= len(paged):
            raise _error(f"There is no page {page}: the dossier has {len(paged)} pages.", code=ErrorCode.VALIDATION_FAILED,
                         recovery=f"Ask for a page from 1 to {len(paged)} (research.report.context {{session_id, page}}).")
        return {"session_id": session_id, "dossier_revision": row["revision"], "page": page, "pages": len(paged),
                "what": paged[page - 1]["what"], "content": paged[page - 1]["content"]}
    mode = dossier["session"]["mode"]
    snapshot = dossier.get("structure") or structures.snapshot(connection, session_id)
    optional = OPTIONAL_PARTS.get(mode, set())
    parts = []
    for pid, title, who in FORMATS.get(mode, []):
        part = {"id": pid, "title": title, "written_by": who, "required": pid not in optional}
        if who == "auto":
            part["has_data"] = any(str(line).strip() for line in _auto(pid, dossier, snapshot))
        parts.append(part)
    return {
        "session_id": session_id, "dossier_revision": row["revision"], "kind": mode,
        "parts": parts,
        "coverage": [{k: v for k, v in r.items() if k in ("id", "text", "state", "findings", "why")}
                     for r in coverage.of_records(dossier, snapshot)],
        "deliverables_promised": promised_deliverables(dossier),
        "rules": [
            "Use only what this dossier records. Add no facts.",
            "Cite every factual sentence with the findings, calculations or estimates it rests on: [F-001], [F-001, F-003], [CAL-002], [EST-001].",
            "Words carry the confidence: what a verified or corroborated finding says is stated as what the source says; a sentence "
            "resting only on inferred findings is worded as a conclusion (\"this suggests\", \"we conclude\", \"likely\").",
            "Unverified and contested findings appear only in open_points, never as statements elsewhere.",
            "Every number in a sentence must match a number recorded for what that sentence cites (a finding's numbers, a "
            "calculation's result, an estimate's scenarios), in the same currency or % and the same period: \"2000 USD a month "
            "[CAL-001]\" only if CAL-001's result is 2000 USD/month. A calculation's inputs are not its result: cite the finding "
            "they came from.",
            "Key numbers name a recorded number by ref (and metric when it has one); Dridh shows the record's value and unit.",
            "Every part with required: true appears. Write each agent part; when one cannot be written, or an auto part has no "
            "data (has_data: false), give it state not_applicable or not_available and why. A part only partly covered: "
            "state partial, why, and its paragraphs.",
            "coverage is how well Dridh reads each question as answered from the records. You may report a question as less "
            "answered (partial with missing; unanswered or blocked with why) in synthesis.coverage, never better. Every "
            "question not answered needs a coverage entry or an open point with its question id. While one is not answered, "
            "answer.sure is medium or low.",
            "Labels (the title, who, when, a key number's label) cite nothing; a number in the title repeats one the report "
            "supports. Fields not in the shape are refused.",
            "Write one deliverable for each promised deliverable: its `for` is the deliverable's id (D1, D2, ...). One that the dossier "
            "cannot support goes in open_points instead, with `deliverable` set to its id and `why` saying what is missing. Mark your "
            "own design proposals as proposals.",
            "Write for a reader deciding something, in plain words, short paragraphs. Lead with the answer.",
        ],
        "shape": {
            "title": "short title", "answer": {"text": "2-3 sentences", "sure": "high|medium|low", "why_sure": "one reason",
                                               "would_change": "what would change the answer"},
            "actions": [{"text": "what to do", "who": "optional", "when": "optional"}],
            "key_numbers": [{"label": "...", "value": "...", "unit": "...", "ref": "F-001 | CAL-001 | EST-001", "metric": "optional"}],
            "parts": {**{pid: {"paragraphs": ["... [F-001]"]} for pid, _, who in FORMATS.get(mode, []) if who == "agent"},
                      "<any part with nothing to show>": {"state": "not_applicable | not_available", "why": "..."}},
            "options": [{"id": "option id", "verdict": "fits|fits_with_conditions|does_not_fit|unknown", "facts": "... [F-002]"}],
            "risks": [{"text": "... [F-004]", "likelihood": "low|medium|high", "reduce": "..."}],
            "deliverables": [{"for": "D1", "title": "...", "body": "markdown ... [F-001]", "proposal": False}],
            "open_points": [{"text": "... [F-009]", "why": "...", "who": "who could settle it", "deliverable": "D3, only when it could not be produced",
                             "question": "Q2, when it is about a question not fully answered"}],
            "coverage": [{"question": "Q2", "state": "partial | unanswered | blocked", "missing": "for partial: what is not answered",
                          "why": "for unanswered or blocked: why"}],
        },
        "dossier_state": {"session": state, "dossier_status": row["status"] if "status" in row.keys() else state, "revision": row["revision"],
                          "report": (latest(connection, session_id, row["revision"]) or {}).get("path")},
        "pages": len(paged),
        "dossier_toc": [{"page": n, "what": item["what"], "chars": _json_size(item["content"])} for n, item in enumerate(paged, start=1)],
        "next": f"Read every page of the dossier with research.report.context {{session_id, page}}, from 1 to {len(paged)}, then write.",
    }


def latest(connection: sqlite3.Connection, session_id: str, dossier_revision: int | None = None) -> dict[str, Any] | None:
    """The latest report (for a dossier revision, if given), with its path and hash."""
    query = "SELECT * FROM research_report WHERE session_id=?" + (" AND dossier_revision=?" if dossier_revision else "") + \
        " ORDER BY revision DESC LIMIT 1"
    row = connection.execute(query, (session_id, dossier_revision) if dossier_revision else (session_id,)).fetchone()
    if row is None:
        return None
    return {"revision": row["revision"], "dossier_revision": row["dossier_revision"], "path": row["relative_path"],
            "markdown_sha256": row["markdown_sha256"], "generated_at": row["generated_at"], "written_by": row["written_by"]}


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
                  "codebase": {"sequence"}, "problem": {"timeline", "sequence"},
                  "technology": {"phases", "timeline", "positions"}, "feasibility": {"positions", "phases"},
                  "market": {"timeline", "positions"}, "competitive": {"timeline"}}
AUTO_NEEDS = {"compare": "a confirmed comparison", "matrix": "a confirmed comparison", "scores": "a scored comparison",
              "sensitivity": "a scored comparison", "cost": "a current estimate (research.estimate)",
              "architecture": "two or more components tagged on findings", "cause_chain": "findings linked by causes",
              "timeline": "dated events (research.events)", "phases": "phases (research.phases)",
              "positions": "positions (research.positions)", "sequence": "a walk-through (research.walkthrough)"}
SHAPE = {
    "answer": {"text": FACT, "sure": "enum", "why_sure": FACT, "would_change": JUDGEMENT},
    "actions": {"text": JUDGEMENT, "who": FREE, "when": FREE},
    "key_numbers": {"label": LABEL, "value": "number", "unit": "number", "ref": "number", "metric": "number"},
    "options": {"id": LABEL, "verdict": "enum", "facts": FACT},
    "risks": {"text": FACT, "likelihood": "enum", "reduce": JUDGEMENT},
    "deliverables": {"for": "id", "title": LABEL, "body": FACT, "proposal": "flag"},
    "open_points": {"text": OPEN, "why": OPEN, "who": FREE, "deliverable": "id", "question": "id"},
    "coverage": {"question": "id", "state": "enum", "missing": OPEN, "why": OPEN},
}
TOP = {"dossier_revision", "title", "answer", "actions", "key_numbers", "parts", "options", "risks", "deliverables",
       "open_points", "coverage"}
CURRENCY_SIGNS = {"$": "USD", "€": "EUR", "£": "GBP", "₹": "INR"}
PERIODS = {"month": "month", "months": "month", "monthly": "month", "mo": "month", "year": "year", "years": "year",
           "yearly": "year", "annual": "year", "annually": "year", "yr": "year", "week": "week", "weekly": "week",
           "day": "day", "daily": "day", "hour": "hour", "hourly": "hour", "hr": "hour"}
PERIOD_AFTER = re.compile(r"^[^\d]{0,30}?\b(?:(?:a|an|per|each|every|/)\s*(month|year|week|day|hour|yr|mo|hr)\b|"
                          r"(monthly|yearly|annually|annual|weekly|daily|hourly))", re.IGNORECASE)


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])|\n+", text) if s.strip()]


def _blank(text: str) -> str:
    """References and question ids blanked out, keeping every other character where it was."""
    blank = lambda m: " " * len(m.group(0))  # noqa: E731
    return REF_TOKEN.sub(blank, re.sub(r"\bQ\d+\b", blank, text))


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
    result, an estimate's scenarios, each with its unit and metric. A calculation's inputs are not its result, so they
    are not among them. Unless ``typed_only``, the plain numbers a finding's claim states (years, versions, counts)
    count too, without a unit."""
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    calculations = {c["calculation_id"]: c for c in dossier.get("calculations") or []}
    estimates = {e["estimate_id"]: e for e in structure.get("estimates") or []}
    out: list[dict[str, Any]] = []

    def add(ref: str, value: Any, unit: str | None, metric: str | None, label: str | None = None) -> None:
        for number in _values(value):
            out.append({"ref": ref, "value": number, "shown": str(value), "unit": unit, "metric": metric, "label": label})

    for ref in refs:
        if ref in findings:
            finding = findings[ref]
            for number in finding.get("numbers") or []:
                add(ref, number.get("value"), number.get("unit"), None)
                if number.get("calculation") in calculations:
                    calc = calculations[number["calculation"]]
                    add(ref, calc["output"]["value"], calc["output"].get("unit"), calc.get("metric"))
            if not typed_only:
                for value, _ in _numbers(finding["claim"]):
                    out.append({"ref": ref, "value": value, "shown": f"{value.normalize():f}", "unit": None, "metric": None,
                                "label": None, "plain": True})
        elif ref in calculations:
            calc = calculations[ref]
            add(ref, calc["output"]["value"], calc["output"].get("unit"), calc.get("metric"))
        elif ref in estimates:
            estimate = estimates[ref]
            for name, scenario in estimate["scenarios"].items():
                add(ref, scenario["output"]["value"], estimate.get("unit") or scenario["output"].get("unit"), estimate.get("metric"), name)
    return out


def _close(value: Decimal, tolerance: Decimal, recorded: Decimal) -> bool:
    return abs(value - recorded) <= max(tolerance, abs(recorded) * Decimal("0.005"))


def _fits(said: dict[str, Any], record: dict[str, Any]) -> bool:
    """The unit and period said beside a number agree with the record's."""
    if record.get("plain"):
        return said["unit"] is None  # a claim's own words carry no unit Dridh can check: only a bare number matches them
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
        if not same:
            problems.append(f"{where}: {said['value'].normalize():f} is not a number in {', '.join(refs)}")
        elif not any(_fits(said, r) for r in same):
            first = next((r for r in same if not r.get("plain")), same[0])
            recorded = f"{first['shown']} {first['unit']}" if first.get("unit") else f"{first['shown']}, with no unit"
            problems.append(f"{where}: \"{said['text']}\"{' per ' + said['period'] if said['period'] else ''} does not match "
                            f"{first['ref']}, which records {recorded}")
        else:
            supported.append(said["value"])
    return problems


def _check_prose(where: str, kind: str, text: str, dossier: dict[str, Any], structure: dict[str, Any], known: set[str],
                 supported: list[Decimal]) -> list[str]:
    """A fact must cite what it rests on, never an unconfirmed finding, and words an inference as one; a judgement may
    cite (never an unconfirmed finding); an open point may cite anything known. Every number must match its record."""
    problems: list[str] = []
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    # An inference is worded as one where it is made: the first such sentence of a paragraph says so, and one sentence
    # beside a table covers its rows. Repeating "likely" in every sentence and cell only hides what is really uncertain.
    plain = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("|"))
    covered = any(h in plain.lower() for h in HEDGES)
    worded: set[int] = set()  # paragraphs where an inference is already worded as one
    if kind == FACT and text.strip() and not REF_TOKEN.search(text):
        problems.append(f"{where}: cite what it rests on, such as [F-001]; a statement without a source belongs in open_points")
    for number, sentence in ((n, s) for n, block in enumerate(re.split(r"\n\s*\n", text)) for s in _sentences(block)):
        refs = REF_TOKEN.findall(sentence)
        for ref in refs:
            if ref not in known:
                problems.append(f"{where}: {ref} is not in dossier revision {dossier.get('_revision', '')}".rstrip())
        cited = [findings[r] for r in refs if r in findings]
        if kind in (FACT, JUDGEMENT):
            weak = [f["finding_id"] for f in cited if f["classification"] in ("UNVERIFIED", "CONTESTED")]
            if weak:
                problems.append(f"{where}: {', '.join(weak)} is {findings[weak[0]]['classification'].lower()}: "
                                "cite it only under open_points")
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
    for name in ("actions", "key_numbers", "options", "risks", "deliverables", "open_points", "coverage"):
        value = synthesis.get(name)
        if value is None:
            continue
        if not isinstance(value, list):
            problems.append(f"{name}: a list")
            continue
        for index, entry in enumerate(value):
            policy = SHAPE[name]
            if name == "deliverables" and isinstance(entry, dict) and entry.get("proposal"):
                policy = {**policy, "body": JUDGEMENT}  # a proposal is the research's own design, its facts still cited
            item(f"{name}[{index}]", entry, policy)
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


def _check_parts(mode: str, dossier: dict[str, Any], structure: dict[str, Any], parts: dict[str, Any]) -> list[str]:
    """Every part of the report's kind appears: written, drawn from records, or said why it is empty. Only the extra views
    in OPTIONAL_PARTS may be left out when there is nothing to draw."""
    problems = []
    formats = {pid: (title, who) for pid, title, who in FORMATS.get(mode, [])}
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
        elif not drawn and not state and pid not in OPTIONAL_PARTS.get(mode, set()):
            problems.append(f"parts.{pid}: {title!r} needs {AUTO_NEEDS.get(pid, 'records')} and there are none; record them, "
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
        if not any(_close(v, t, record["value"]) for v, t in values):
            continue
        currency, period = _unit_parts(record.get("unit"))
        if said["unit"] and said["unit"] != currency and str(number.get("unit")).strip() != str(record.get("unit")).strip():
            continue
        if said["period"] and period and said["period"] != period:
            continue
        if metric and metric != " ".join(str(record.get("metric") or "").split()).casefold():  # a named metric must be the record's
            continue
        return record
    return None


def check(dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any]) -> list[str]:
    """Every way the synthesis breaks the rules, each naming where."""
    from dridh.research import coverage

    problems: list[str] = []
    mode = dossier["session"]["mode"]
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
        if kind in (LABEL, FREE):
            if REF_TOKEN.search(text):
                problems.append(f"{where}: a label cites nothing; put references in the sentences")
            if kind == LABEL:
                labels.append((where, text))
            continue
        problems += _check_prose(where, kind, text, dossier, structure, known, supported)
    for index, number in enumerate(synthesis.get("key_numbers") or []):
        if not isinstance(number, dict):
            continue
        ref = str(number.get("ref", ""))
        if ref not in known:
            problems.append(f"key_numbers[{index}].ref: {ref or 'missing'} is not in this dossier revision")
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
    problems += _check_parts(mode, dossier, structure, synthesis.get("parts") if isinstance(synthesis.get("parts"), dict) else {})
    promised = promised_deliverables(dossier)
    for index, item in enumerate(synthesis.get("deliverables") or []):
        if isinstance(item, dict) and deliverable_id(dossier, item.get("for")) is None:
            ids = ", ".join(d["id"] for d in promised) or "none"
            problems.append(f"deliverables[{index}].for: {str(item.get('for', ''))[:80]!r} is not a promised deliverable; use its id ({ids})")
    points = [p for p in synthesis.get("open_points") or [] if isinstance(p, dict)]
    written = {deliverable_id(dossier, d.get("for")) for d in synthesis.get("deliverables") or [] if isinstance(d, dict)}
    explained = {str(p.get("deliverable")) for p in points if p.get("deliverable") and str(p.get("why", "")).strip()}
    for index, point in enumerate(points):
        if point.get("deliverable") and point["deliverable"] not in {d["id"] for d in promised}:
            problems.append(f"open_points[{index}].deliverable: {point['deliverable']} is not a promised deliverable")
    for item in promised:
        if item["id"] not in written and item["id"] not in explained:
            problems.append(f"deliverables: the brief promised {item['id']}, \"{item['text']}\": write it (for: \"{item['id']}\"), or add an "
                            f"open point with deliverable: \"{item['id']}\" and why it could not be produced")
    for index, option in enumerate(synthesis.get("options") or []):
        if isinstance(option, dict) and option.get("verdict") not in VERDICTS:
            problems.append(f"options[{index}].verdict: one of {', '.join(VERDICTS)}")
    for index, risk in enumerate(synthesis.get("risks") or []):
        if isinstance(risk, dict) and risk.get("likelihood") is not None and risk.get("likelihood") not in ("low", "medium", "high"):
            problems.append(f"risks[{index}].likelihood: low, medium or high")
    # Coverage: Dridh's reading of the records, lowered (never raised) by the writer; every question not answered is
    # addressed, and the answer is not "high" while one is not.
    said = [c for c in synthesis.get("coverage") or [] if isinstance(c, dict)]
    final, coverage_problems = coverage.declared(coverage.of_records(dossier, structure), said)
    problems += coverage_problems
    ids = {row["id"] for row in final}
    for index, point in enumerate(points):
        if point.get("question") and point["question"] not in ids:
            problems.append(f"open_points[{index}].question: {point['question']} is not an agreed question ({', '.join(sorted(ids)) or 'none'})")
    addressed = {str(c.get("question")) for c in said} | {str(p.get("question")) for p in points if p.get("question")}
    for row in final:
        if row["state"] != "ANSWERED" and row["id"] not in addressed:
            problems.append(f"coverage: {row['id']} is {coverage.WORDS[row['state']].lower()} in the records"
                            + (f" ({row['why']})" if row["why"] else "") + f"; add an open point with question: \"{row['id']}\" "
                            "saying what is unresolved" + ("" if row["state"] == "CONTRADICTED" else
                                                           f", or a coverage entry for {row['id']} (partial with missing, or unanswered/blocked with why)"))
    open_questions = [row["id"] for row in final if row["state"] != "ANSWERED"]
    if answer.get("sure") == "high" and open_questions:
        problems.append(f"answer.sure: high, but {', '.join(open_questions)} {'is' if len(open_questions) == 1 else 'are'} not "
                        "fully answered; say medium or low")
    return problems


# ------------------------------------------------------------------------------------------------- composing


def _cites(text: str) -> str:
    """[F-001, CAL-002] → [^F-001][^CAL-002]: Markdown footnotes."""
    return REF.sub(lambda m: "".join(f"[^{r}]" for r in REF_TOKEN.findall(m.group(0))), text)


def _cell(text: Any) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def _bar(low: float, high: float, scale: float, width: int = 20) -> str:
    """A text range bar: solid up to the low end, shaded to the high end."""
    if scale <= 0:
        return ""
    lo, hi = round(width * low / scale), round(width * high / scale)
    return "█" * lo + "▒" * max(0, hi - lo) + "·" * max(0, width - hi)


def _mermaid_label(text: str, limit: int = 60) -> str:
    text = re.sub(r"[\"\[\]{}()<>|]", "", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def _auto(part: str, dossier: dict[str, Any], structure: dict[str, Any]) -> list[str]:
    """A part drawn by Dridh from recorded data; empty when there is nothing recorded for it."""
    sections = dossier.get("sections") or {}
    card = sections.get("scorecard") if isinstance(sections.get("scorecard"), dict) else None
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    if part == "compare" and card:
        comparison = (dossier.get("plan") or {}).get("comparison") or {}
        weights = comparison.get("weights") or {}
        criteria = {c["id"]: c for c in comparison.get("criteria") or []}
        lines = ["The person confirmed these criteria and weights; Dridh computed every score from them.", "",
                 "| Criterion | What it means | Weight |", "|---|---|---|"]
        for cid, weight in weights.items():
            lines.append(f"| {_cell(cid)} | {_cell((criteria.get(cid) or {}).get('definition', ''))} | {weight} |")
        if weights:
            lines += ["", "```mermaid", "xychart-beta", '    title "Weights"',
                      "    x-axis [" + ", ".join(f'"{_mermaid_label(str(c), 20)}"' for c in weights) + "]",
                      '    y-axis "Weight" 0 --> 100',
                      "    bar [" + ", ".join(str(w) for w in weights.values()) + "]", "```"]
        return lines
    if part == "matrix" and card:
        options = [o["id"] if isinstance(o, dict) else str(o) for o in card.get("options") or []]
        symbols = {"SUPPORTED": "✓", "ASSUMPTION": "~", "MISSING": "?"}
        lines = ["✓ supported by evidence · ~ an assumption · ? missing", "", "| Criterion | " + " | ".join(_cell(o) for o in options) + " |",
                 "|---|" + "---|" * len(options)]
        for row in card.get("criteria") or []:
            if row.get("unscored"):
                lines.append(f"| {_cell(row['criterion'])} | " + " | ".join("?" for _ in options) + " |")
                continue
            scores = row.get("scores") or {}
            lines.append(f"| {_cell(row['criterion'])} | " + " | ".join(
                symbols.get((scores.get(o) or {}).get("state"), "?") for o in options) + " |")
        return lines
    if part == "scores" and card:
        results = card.get("results") or []
        scale = float(card.get("scored_weight") or 100)
        lines = [f"Out of {card.get('scored_weight')}. A range is how far the score could move with the missing cells "
                 "(█ certain, ▒ could be), not a statistical interval.", "", "| Option | Score | |", "|---|---|---|"]
        for r in sorted(results, key=lambda x: -float(x["total"][0])):
            lo, hi = float(r["total"][0]), float(r["total"][1])
            lead = " (leader)" if r["option"] == card.get("leader") else ""
            lines.append(f"| {_cell(r['option'])}{lead} | {r['total'][0]}–{r['total'][1]} | `{_bar(lo, hi, scale)}` |")
        flips = [f"{s['criterion']} {s['weight_change']}" for s in card.get("sensitivity", []) if s.get("leader_changes")]
        lines += ["", "The leader changes when these weights move by 10 points: " + ", ".join(flips) + "." if flips
                  else "The leader holds when any single weight moves by 10 points."]
        if card.get("lead_depends_on_assumptions"):
            lines.append("The lead depends on assumptions.")
        ranked = sorted(results, key=lambda x: -float(x["total"][0]))
        if len(ranked) > 1:
            lines += ["", "```mermaid", "xychart-beta", f'    title "Score ranges (out of {card.get("scored_weight")})"',
                      "    x-axis [" + ", ".join(f'"{_mermaid_label(str(r["option"]), 20)}"' for r in ranked) + "]",
                      f'    y-axis "Score" 0 --> {_num(scale)}',
                      "    bar [" + ", ".join(_num(float(r["total"][1])) for r in ranked) + "]",
                      "    bar [" + ", ".join(_num(float(r["total"][0])) for r in ranked) + "]", "```", "",
                      "Each option has two bars: the taller is the highest its score could reach if every missing cell went "
                      "its way, the shorter is the score that is certain."]
        return lines
    if part == "sensitivity" and card and card.get("sensitivity"):
        rows = card["sensitivity"]
        if not all("lead" in r for r in rows):
            return []
        criteria = list(dict.fromkeys(r["criterion"] for r in rows))
        lead = {(r["criterion"], r["weight_change"]): float(r["lead"]) for r in rows}
        down = [lead.get((c, f"-{SENSITIVITY}"), 0.0) for c in criteria]
        up = [lead.get((c, str(SENSITIVITY)), 0.0) for c in criteria]
        low, high = min([0.0, *down, *up]), max([0.0, *down, *up])
        lines = [f"How far {card.get('leader')} stays ahead of the next option when one weight moves {SENSITIVITY} points down "
                 "or up, the others absorbing the difference. Below zero, another option would lead.", "",
                 "```mermaid", "xychart-beta horizontal", f'    title "Lead of {_mermaid_label(str(card.get("leader")), 20)} (points)"',
                 "    x-axis [" + ", ".join(f'"{_mermaid_label(c, 20)}"' for c in criteria) + "]",
                 f'    y-axis "Lead" {_num(low)} --> {_num(high)}',
                 "    bar [" + ", ".join(_num(v) for v in down) + "]", "    bar [" + ", ".join(_num(v) for v in up) + "]", "```", "",
                 f"Each criterion has two bars: the first is the lead with its weight {SENSITIVITY} points lower, "
                 f"the second with it {SENSITIVITY} points higher.", "",
                 "| Criterion | Weight −10 | Weight +10 |", "|---|---|---|"]
        lines += [f"| {_cell(c)} | {_num(d)} | {_num(u)} |" for c, d, u in zip(criteria, down, up, strict=True)]
        return lines
    if part == "cost":
        current = [e for e in structure.get("estimates") or [] if e.get("current")]
        if not current:
            return []
        lines = ["| Estimate | Low | Mid | High |", "|---|---|---|---|"]
        for e in current:
            cell = {k: f"{_whole(v['output']['value'])} {v['output']['unit']} [^{v['calculation']}]" for k, v in e["scenarios"].items()}
            lines.append(f"| {_cell(e['metric'])} [^{e['estimate_id']}] | {cell.get('low', '–')} | {cell.get('mid', '–')} | {cell.get('high', '–')} |")
        mids = [(e["metric"], e["scenarios"].get("mid") or next(iter(e["scenarios"].values()))) for e in current]
        try:
            values = [float(str(m[1]["output"]["value"]).split("..")[0]) for m in mids]
            units = {m[1]["output"]["unit"] for m in mids}
            if len(units) == 1 and len(values) > 1:
                lines += ["", "```mermaid", "xychart-beta", f'    title "Mid estimates ({next(iter(units))})"',
                          "    x-axis [" + ", ".join(f'"{_mermaid_label(m[0], 24)}"' for m in mids) + "]",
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
            lines += ["", "Superseded estimates (kept in the dossier): " + "; ".join(
                f"{e['estimate_id']} {e['metric']}" for e in superseded) + "."]
        return lines
    if part == "cause_chain":
        causes = [link for link in structure.get("links") or [] if link["relation"] == "causes"]
        if not causes:
            return []
        lines = ["```mermaid", "flowchart LR"]
        for fid in sorted({link["from"] for link in causes} | {link["to"] for link in causes}):
            claim = findings.get(fid, {}).get("claim", fid)
            lines.append(f'    {fid.replace("-", "")}["{fid}: {_mermaid_label(claim)}"]')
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
        lines += ["```", "", f"| Option | {_cell(x['name'])} | {_cell(y['name'])} | Because |", "|---|---|---|---|"]
        lines += [f"| {_cell(i['name'])} | {i['x']:.2f} | {i['y']:.2f} | {_marks(i['findings'])} |" for i in data["items"]]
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
    if one or not re.fullmatch(r"[a-z]{4,}", unit) or unit.endswith("s") or unit in _NO_PLURAL:
        return unit
    return "people" if unit == "person" else unit[:-1] + "ies" if re.search(r"[^aeiou]y$", unit) else unit + "s"


def measure(value: Any, unit: Any) -> str:
    """A recorded value with its unit, in words: "54 customers", "9,126 USD a month", "1.53" (a ratio has no unit), "12%"."""
    shown = " to ".join(_figure(v) for v in value) if isinstance(value, list) else _figure(value)
    unit = str(unit or "").strip()
    if unit in ("", "1"):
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
    return "".join(f"[^{r}]" for r in refs)


def compose(dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any], *, revision: int,
            dossier_revision: int, generated_at: str) -> str:
    """The report's Markdown: deterministic for a given dossier, structure and synthesis."""
    session = dossier["session"]
    mode = session["mode"]
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    calculations = {c["calculation_id"]: c for c in dossier.get("calculations") or []}
    estimates = {e["estimate_id"]: e for e in structure.get("estimates") or []}
    register = {(e["evidence_id"], e["revision"]): e for e in dossier.get("evidence") or []}
    excerpts = {x["id"]: (e, x["text"]) for e in dossier.get("evidence") or [] for x in e.get("excerpts") or []}
    answer = synthesis["answer"]
    lines = [f"# {synthesis['title']}", "",
             f"*{KIND_NAMES.get(mode, mode)} · Research {session['id']} · report revision {revision}, from dossier revision "
             f"{dossier_revision} · {generated_at[:10]}. The dossier beside this report is the record it rests on.*", "",
             *(["> **Private evidence:** some sources are pages from your signed-in browser, marked under Sources. Check them "
                "before you share this report.", ""] if any((e.get("source") or {}).get("private") for e in dossier.get("evidence") or []
                                                           if any(ev["evidence_id"] == e["evidence_id"] for f in dossier["findings"]
                                                                  for ev in f["evidence"])) else []),
             "## The answer", "", f"> {_cites(answer['text'])}", ">",
             f"> **How sure:** {answer['sure']}. {_cites(str(answer.get('why_sure', '')))}"]
    if str(answer.get("would_change", "")).strip():
        lines.append(f"> **What would change it:** {_cites(str(answer['would_change']))}")
    lines += ["", "## What to do", ""]
    for index, action in enumerate(synthesis.get("actions") or [], start=1):
        extra = ", ".join(x for x in (action.get("who"), action.get("when")) if x)
        lines.append(f"{index}. {_cites(str(action['text']))}" + (f" *({extra})*" if extra else ""))
    if synthesis.get("key_numbers"):
        # Shown from the record, not as the writer typed it: the value and unit a calculation, estimate or finding holds.
        lines += ["", "## Key numbers", "", "| | |", "|---|---|"]
        for number in synthesis["key_numbers"]:
            record = key_record(dossier, structure, number) or {"shown": number.get("value"), "unit": number.get("unit")}
            shown = measure(record["shown"], record.get("unit"))
            lines.append(f"| {_cell(number.get('label'))} | {_cell(shown)} [^{number['ref']}] |")
    parts = synthesis.get("parts") or {}
    for pid, title, who in FORMATS.get(mode, []):
        body: list[str] = []
        part = parts.get(pid) or {}
        state, why = part.get("state"), _cites(str(part.get("why") or "").strip())
        if state in ("not_applicable", "not_available"):  # an empty part says why, so it is never silently missing
            lines += ["", f"## {title}", "", f"*{PART_STATE_WORDS[state]}: {why}*"]
            continue
        if who == "auto":
            body = _auto(pid, dossier, structure)
        else:
            body = [x for p in (parts.get(pid) or {}).get("paragraphs") or [] for x in (_cites(str(p)), "")]
            if pid == "options" and synthesis.get("options"):
                body += ["", "| Option | Verdict | Why |", "|---|---|---|"] + [
                    f"| {_cell(o.get('id'))} | {VERDICTS.get(o.get('verdict'), '')} | {_cites(_cell(o.get('facts', '')))} |"
                    for o in synthesis["options"]]
            if pid == "risks" and synthesis.get("risks"):
                body += ["", "| Risk | Likelihood | What reduces it |", "|---|---|---|"] + [
                    f"| {_cites(_cell(r.get('text')))} | {_cell(r.get('likelihood', ''))} | {_cites(_cell(r.get('reduce', '')))} |"
                    for r in synthesis["risks"]]
        if state == "partial" and any(line.strip() for line in body):
            body = [f"*{PART_STATE_WORDS[state]}: {why}*", "", *body]
        if any(line.strip() for line in body):
            # Lines as written: a table's rows and a chart's lines stay together; a blank line only where the body has one.
            lines += ["", f"## {title}", ""]
            for line in (x for x in body if x is not None):
                if not (line == "" and lines[-1] == ""):
                    lines.append(line)
            while lines and lines[-1] == "":
                lines.pop()
    for item in synthesis.get("deliverables") or []:
        lines += ["", f"## {item.get('title') or item.get('for')}", ""]
        promised = {d["id"]: d["text"] for d in promised_deliverables(dossier)}.get(deliverable_id(dossier, item.get("for")) or "")
        if promised:
            lines += [f"*Promised in the brief: {promised}*", ""]
        if item.get("proposal"):
            lines += ["*A proposal by the research, not a finding: the facts it rests on are cited.*", ""]
        lines.append(_cites(str(item.get("body", ""))))
    if synthesis.get("open_points"):
        lines += ["", "## What we could not confirm", ""]
        for point in synthesis["open_points"]:
            who = f" Who could settle it: {point['who']}." if point.get("who") else ""
            missing = {d["id"]: d["text"] for d in promised_deliverables(dossier)}.get(str(point.get("deliverable") or ""))
            lead = f"Not produced: {missing}. " if missing else ""
            about = f"{point['question']}: " if point.get("question") else ""
            lines.append(f"- {about}{lead}{_cites(str(point.get('text', '')))} {_cites(str(point.get('why', '')).strip())}{who}".rstrip())
    # What we were asked, and how well each question is answered: Dridh's reading of the records, lowered (never raised)
    # by what the writer said was missing or out of reach.
    from dridh.research import coverage

    rows, _ = coverage.declared(coverage.of_records(dossier, structure), [c for c in synthesis.get("coverage") or [] if isinstance(c, dict)])
    lines += ["", "## What we were asked", "", f"> {session['question']}"]
    if rows:
        lines += ["", "| | Question | How well it is answered | Findings | What is missing |", "|---|---|---|---|---|"]
        for row in rows:
            missing = "; ".join(str(x).strip().rstrip(".;") for x in (row.get("missing"), row.get("said_why"), row["why"]) if x)
            lines.append(f"| **{row['id']}** | {_cell(row['text'])} | {coverage.WORDS[row['state']]} | "
                         f"{_cites(_cell('[' + ', '.join(row['findings']) + ']')) if row['findings'] else '–'} | {_cites(_cell(missing)) or '–'} |")
    tiers = structure.get("tiers") or {}
    cited = sorted({(e["evidence_id"], e["revision"]) for f in dossier["findings"] for e in f["evidence"]})
    if cited:
        lines += ["", "## Sources", ""]
        grouped: dict[Any, list[str]] = {}
        for key in cited:
            entry = register.get(key)
            if entry is None:
                continue
            source = entry.get("source") or {}
            title = source.get("title") or source.get("path") or source.get("url") or entry["evidence_id"]
            where = source.get("publisher") or source.get("registered_domain") or source.get("repository") or ""
            url = source.get("final_url") or source.get("url")
            label = f"[{title}]({url})" if url else f"`{title}`"
            private = " · **private: from your signed-in browser**" if source.get("private") else ""
            listed = grouped.setdefault(tiers.get(entry["evidence_id"]) or ("code" if entry["type"] == "CODE" else None), [])
            line = f"- {entry['evidence_id']}: {label}{f' ({where})' if where else ''}{private}"
            if line not in listed:  # a page read twice is one source
                listed.append(line)
        for tier_name in ("owner", "standard", "third_party", "community", "code", "person", None):
            if grouped.get(tier_name):
                lines += [f"**{TIER_NAMES[tier_name]}**", "", *grouped[tier_name], ""]
        while lines and lines[-1] == "":
            lines.pop()
    used = sorted(set(REF_TOKEN.findall("\n".join(lines))))
    if used:
        lines += ["", "---", ""]
        for ref in used:
            if ref in findings:
                f = findings[ref]
                quotes = []
                for e in f["evidence"][:2]:
                    source, text = excerpts.get(e["ref"].split("@")[0], (None, None))
                    if text:
                        title = ((source or {}).get("source") or {}).get("title") or ((source or {}).get("source") or {}).get("path") or ""
                        quotes.append(f"“{_quote(text)}”{f' ({title})' if title else ''}")
                lines.append(f"[^{ref}]: {ref}, {CLASS_WORDS.get(f['classification'], '')}: {f['claim']}"
                             + (f" {' '.join(quotes)}" if quotes else ""))
            elif ref in calculations:
                c = calculations[ref]
                lines.append(f"[^{ref}]: {ref}, calculated by Dridh: {c.get('metric')} = {measure(c['output']['value'], c['output']['unit'])} "
                             f"({c.get('formula')}){' · uses assumptions' if c.get('uses_assumption') else ''}")
            elif ref in estimates:
                e = estimates[ref]
                lines.append(f"[^{ref}]: {ref}, an estimate of {e['metric']}: " + ", ".join(
                    f"{k} {measure(e['scenarios'][k]['output']['value'], e['unit'])}" for k in ("low", "mid", "high") if k in e["scenarios"]))
    return "\n".join(lines).rstrip() + "\n"


# ------------------------------------------------------------------------------------------------- writing


def write(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, synthesis: dict[str, Any],
          actor: str) -> dict[str, Any]:
    """``research.report.write``: check the synthesis against the dossier revision it names, compose the report, write
    it beside the dossier and record it. A synthesis that breaks a rule is refused with every problem named."""
    from dridh.research import dossier as dossiers
    from dridh.research import sessions, structure

    _check_reportable(connection, session_id)  # a dossier in review, or approved: a report may follow a decision too
    revision = synthesis.get("dossier_revision")
    row = _dossier_row(connection, session_id)
    if revision != row["revision"]:
        raise _error("The report must be written from the latest dossier revision.",
                     f"named {revision}, latest {row['revision']}", code=ErrorCode.INVALID_TRANSITION)
    dossier = json.loads(row["dossier_json"])
    snapshot = dossier.get("structure") or structure.snapshot(connection, session_id)
    dossier["_revision"] = row["revision"]
    problems = check(dossier, snapshot, synthesis)
    if problems:
        raise _error("The report does not follow the rules yet.", *problems,
                     recovery="Fix each named place and send the whole synthesis again (research.report.write).")
    report_revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_report WHERE session_id=?",
                                         (session_id,)).fetchone()[0]
    generated_at = utc_now()
    markdown = compose(dossier, snapshot, synthesis, revision=report_revision, dossier_revision=row["revision"],
                       generated_at=generated_at)
    folder = Path(row["relative_path"]).parent
    # each revision is its own file, recorded and never changed; beside the dossier, a copy of the latest for whoever
    # opens the folder (not a record: it is replaced by the next report and says when it is out of date)
    relative = str(folder / REPORTS_FOLDER / f"{REPORT_NAME}-revision-{report_revision}.md")
    dossiers._atomic_write(Path(workspace.project_root) / relative, markdown)
    dossiers._atomic_write(Path(workspace.project_root) / folder / f"{REPORT_NAME}.md", markdown)
    digest = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    stored = {k: v for k, v in synthesis.items() if k != "_revision"}
    connection.execute("INSERT INTO research_report (session_id, revision, dossier_revision, dossier_json_sha256, synthesis_json, "
                       "relative_path, markdown_sha256, written_by, generated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, report_revision, row["revision"], row["json_sha256"], canonical_json(stored), relative,
                        digest, actor, generated_at))
    sessions._event(connection, session_id, "report_written", actor, detail={"revision": report_revision, "dossier_revision": row["revision"]})
    append_ledger(connection, "RESEARCH_REPORT_WRITTEN", actor, {"session_id": session_id, "revision": report_revision,
                                                                 "dossier_revision": row["revision"], "markdown_sha256": digest})
    return {"session_id": session_id, "revision": report_revision, "dossier_revision": row["revision"], "path": relative,
            "markdown_sha256": digest, "next": "The report is ready for the person, beside the dossier. Say so in one line."}


STALE_MARK = "> **Stale:** "


def stale_line(report_revision: int, written_for: int, dossier_revision: int) -> str:
    return (f"{STALE_MARK}report revision {report_revision} was written from dossier revision {written_for}; the dossier is now at "
            f"revision {dossier_revision}. A new report replaces this one; until then, read the dossier.")


def mark_stale(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, dossier_revision: int) -> bool:
    """When a newer dossier revision is generated, the copy of the latest report beside it (written for an older one)
    says so on its first line: whoever opens the folder sees it, in any reader. The recorded report revisions in
    ``reports/`` are never changed, so each stays readable and matches its recorded hash; whether a report is out of
    date is a fact of the record (its dossier revision is older), which the panels' reader shows itself."""
    from dridh.research import dossier as dossiers

    previous = latest(connection, session_id)
    if previous is None or previous["dossier_revision"] >= dossier_revision:
        return False
    path = Path(workspace.project_root) / Path(previous["path"]).parent / f"{REPORT_NAME}.md"
    if Path(previous["path"]).parent.name == REPORTS_FOLDER:
        path = Path(workspace.project_root) / Path(previous["path"]).parent.parent / f"{REPORT_NAME}.md"
    recorded = {row[0] for row in connection.execute("SELECT relative_path FROM research_report WHERE session_id=?", (session_id,))}
    if not path.is_file() or str(path.relative_to(workspace.project_root)) in recorded:
        return False  # a recorded file (a report written before revisions had their own files) is never changed
    text = path.read_text(encoding="utf-8")
    if text.startswith(STALE_MARK):
        text = text.split("\n", 2)[2] if text.count("\n") >= 2 else ""
    dossiers._atomic_write(path, stale_line(previous["revision"], previous["dossier_revision"], dossier_revision) + "\n\n" + text)
    return True


def verify_file(workspace: WorkspaceInfo, report: dict[str, Any]) -> bool:
    path = Path(workspace.project_root) / report["path"]
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == report["markdown_sha256"]
