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
* The decision binds both: the typed confirmation names the dossier and the report hash (dossier.py).
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

REPORT_NAME = "002-RESEARCH-REPORT"
SENSITIVITY = 10  # points a weight moves in the sensitivity check (comparison.SENSITIVITY_POINTS)
REF = re.compile(r"\[((?:F|CAL|EST)-\d{3,})(?:\s*,\s*((?:F|CAL|EST)-\d{3,}))*\]")
REF_TOKEN = re.compile(r"(?:F|CAL|EST)-\d{3,}")
NUMBER = re.compile(r"(?<![\w.])[$€£]?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?\s*(%|k|K|M|bn|B)?(?![\w])")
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


def context(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    """``research.report.context``: everything the report agent may use, and nothing else: the dossier JSON of the latest
    revision, the parts its kind of research needs, and the rules Dridh checks. The short parts come first and the
    dossier last: a client that shortens a long tool answer keeps what the writer must follow."""
    row = _dossier_row(connection, session_id)
    dossier = json.loads(row["dossier_json"])
    mode = dossier["session"]["mode"]
    return {
        "session_id": session_id, "dossier_revision": row["revision"], "kind": mode,
        "parts": [{"id": pid, "title": title, "written_by": who} for pid, title, who in FORMATS.get(mode, [])],
        "deliverables_promised": promised_deliverables(dossier),
        "rules": [
            "Use only what this dossier records. Add no facts.",
            "Cite every factual sentence with the findings, calculations or estimates it rests on: [F-001], [F-001, F-003], [CAL-002], [EST-001].",
            "Words carry the confidence: what a verified or corroborated finding says is stated as what the source says; a sentence "
            "resting only on inferred findings is worded as a conclusion (\"this suggests\", \"we conclude\", \"likely\").",
            "Unverified and contested findings appear only in open_points, never as statements elsewhere.",
            "Every number in a sentence must match a number in what that sentence cites.",
            "Write one deliverable for each promised deliverable: its `for` is the deliverable's id (D1, D2, ...). One that the dossier "
            "cannot support goes in open_points instead, with `deliverable` set to its id and `why` saying what is missing. Mark your "
            "own design proposals as proposals.",
            "Write for a reader deciding something, in plain words, short paragraphs. Lead with the answer.",
        ],
        "shape": {
            "title": "short title", "answer": {"text": "2-3 sentences", "sure": "high|medium|low", "why_sure": "one reason",
                                               "would_change": "what would change the answer"},
            "actions": [{"text": "what to do", "who": "optional", "when": "optional"}],
            "key_numbers": [{"label": "...", "value": "...", "unit": "...", "ref": "F-001 | CAL-001 | EST-001"}],
            "parts": {pid: {"paragraphs": ["... [F-001]"]} for pid, _, who in FORMATS.get(mode, []) if who == "agent"},
            "options": [{"id": "option id", "verdict": "fits|fits_with_conditions|does_not_fit|unknown", "facts": "... [F-002]"}],
            "risks": [{"text": "... [F-004]", "likelihood": "low|medium|high", "reduce": "..."}],
            "deliverables": [{"for": "D1", "title": "...", "body": "markdown ... [F-001]", "proposal": False}],
            "open_points": [{"text": "... [F-009]", "why": "...", "who": "who could settle it", "deliverable": "D3, only when it could not be produced"}],
        },
        "dossier": dossier,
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


def _texts(synthesis: dict[str, Any]) -> list[tuple[str, str]]:
    """(where, text) for every piece of prose the synthesis holds, except open points (checked separately)."""
    out = [("answer", str((synthesis.get("answer") or {}).get("text", "")))]
    for pid, part in (synthesis.get("parts") or {}).items():
        for index, paragraph in enumerate((part or {}).get("paragraphs") or []):
            out.append((f"parts.{pid}[{index}]", str(paragraph)))
    for index, option in enumerate(synthesis.get("options") or []):
        out.append((f"options[{index}]", str(option.get("facts", ""))))
    for index, risk in enumerate(synthesis.get("risks") or []):
        out.append((f"risks[{index}]", str(risk.get("text", ""))))
        if str(risk.get("reduce", "")).strip():
            out.append((f"risks[{index}].reduce", str(risk["reduce"])))
    for index, item in enumerate(synthesis.get("deliverables") or []):
        out.append((f"deliverables[{index}]", str(item.get("body", ""))))
    return out


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+(?=[A-Z\[])|\n+", text) if s.strip()]


def _numbers(text: str) -> list[tuple[Decimal, Decimal]]:
    """(value, tolerance) for every number written in ``text``: 1.8M is 1,800,000 within 50,000 (half its last digit)."""
    clean = REF_TOKEN.sub(" ", re.sub(r"\bQ\d+\b", " ", text))
    out = []
    for match in NUMBER.finditer(clean):
        whole, fraction, suffix = match.group(1).replace(",", ""), match.group(2) or "", match.group(3) or ""
        try:
            value = Decimal(whole + fraction)
        except InvalidOperation:
            continue
        scale = {"k": 1000, "K": 1000, "M": 1_000_000, "bn": 1_000_000_000, "B": 1_000_000_000}.get(suffix, 1)
        decimals = len(fraction) - 1 if fraction else 0
        out.append((value * scale, Decimal("0.5") * Decimal(10) ** (-decimals) * scale))
    return out


def _source_numbers(dossier: dict[str, Any], structure: dict[str, Any], refs: list[str]) -> list[Decimal]:
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    calculations = {c["calculation_id"]: c for c in dossier.get("calculations") or []}
    estimates = {e["estimate_id"]: e for e in structure.get("estimates") or []}
    texts: list[str] = []
    for ref in refs:
        if ref in findings:
            finding = findings[ref]
            texts.append(finding["claim"])
            texts += [str(n.get("value")) for n in finding.get("numbers") or []]
            for number in finding.get("numbers") or []:
                if number.get("calculation") in calculations:
                    texts.append(str(calculations[number["calculation"]]["output"]["value"]))
        elif ref in calculations:
            calc = calculations[ref]
            texts.append(str(calc["output"]["value"]))
            texts += [str(i.get("value")) for i in calc.get("inputs") or []]
        elif ref in estimates:
            texts += [str(s["output"]["value"]) for s in estimates[ref]["scenarios"].values()]
    values = []
    for text in texts:
        for value, _ in _numbers(text):
            values.append(value)
        try:
            values.append(Decimal(str(text).split("..")[0]))
            if ".." in str(text):
                values.append(Decimal(str(text).split("..")[1]))
        except (InvalidOperation, IndexError):
            pass
    return values


def check(dossier: dict[str, Any], structure: dict[str, Any], synthesis: dict[str, Any]) -> list[str]:
    """Every way the synthesis breaks the rules, each naming where."""
    problems: list[str] = []
    findings = {f["finding_id"]: f for f in dossier["findings"]}
    known = set(findings) | {c["calculation_id"] for c in dossier.get("calculations") or []} | \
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
    for where, text in _texts(synthesis):
        for sentence in _sentences(text):
            refs = REF_TOKEN.findall(sentence)
            for ref in refs:
                if ref not in known:
                    problems.append(f"{where}: {ref} is not in dossier revision {dossier.get('_revision', '')}".rstrip())
            cited = [findings[r] for r in refs if r in findings]
            weak = [f["finding_id"] for f in cited if f["classification"] in ("UNVERIFIED", "CONTESTED")]
            if weak:
                problems.append(f"{where}: {', '.join(weak)} is {findings[weak[0]]['classification'].lower()}: "
                                "cite it only under open_points")
            if cited and all(f["classification"] == "INFERRED" for f in cited) and \
                    not any(h in sentence.lower() for h in HEDGES):
                problems.append(f"{where}: \"{sentence[:80]}\" rests only on inferred findings: word it as a conclusion "
                                "(this suggests, we conclude, likely)")
            written = _numbers(sentence)
            if written and not refs:
                problems.append(f"{where}: \"{sentence[:80]}\" states a number without citing where it comes from")
            elif written:
                sources = _source_numbers(dossier, structure, refs)
                for value, tolerance in written:
                    if not any(abs(value - s) <= max(tolerance, abs(s) * Decimal("0.005")) for s in sources):
                        problems.append(f"{where}: {value.normalize():f} is not a number in {', '.join(refs)}")
    for index, point in enumerate(synthesis.get("open_points") or []):
        for ref in REF_TOKEN.findall(f"{point.get('text', '')} {point.get('why', '')}"):
            if ref not in known:
                problems.append(f"open_points[{index}]: {ref} is not in this dossier revision")
    for index, number in enumerate(synthesis.get("key_numbers") or []):
        ref = str(number.get("ref", ""))
        if ref not in known:
            problems.append(f"key_numbers[{index}].ref: {ref or 'missing'} is not in this dossier revision")
        elif _numbers(str(number.get("value", ""))) and not any(
                abs(v - s) <= max(t, abs(s) * Decimal("0.005")) for v, t in _numbers(str(number.get("value", "")))
                for s in _source_numbers(dossier, structure, [ref])):
            problems.append(f"key_numbers[{index}]: {number.get('value')} is not a number in {ref}")
    promised = promised_deliverables(dossier)
    for index, item in enumerate(synthesis.get("deliverables") or []):
        if deliverable_id(dossier, item.get("for")) is None:
            known = ", ".join(d["id"] for d in promised) or "none"
            problems.append(f"deliverables[{index}].for: {str(item.get('for', ''))[:80]!r} is not a promised deliverable; use its id ({known})")
    written = {deliverable_id(dossier, d.get("for")) for d in synthesis.get("deliverables") or []}
    explained = {str(p.get("deliverable")) for p in synthesis.get("open_points") or [] if p.get("deliverable") and str(p.get("why", "")).strip()}
    for index, point in enumerate(synthesis.get("open_points") or []):
        if point.get("deliverable") and point["deliverable"] not in {d["id"] for d in promised}:
            problems.append(f"open_points[{index}].deliverable: {point['deliverable']} is not a promised deliverable")
    for item in promised:
        if item["id"] not in written and item["id"] not in explained:
            problems.append(f"deliverables: the brief promised {item['id']}, \"{item['text']}\": write it (for: \"{item['id']}\"), or add an "
                            f"open point with deliverable: \"{item['id']}\" and why it could not be produced")
    for index, option in enumerate(synthesis.get("options") or []):
        if option.get("verdict") not in VERDICTS:
            problems.append(f"options[{index}].verdict: one of {', '.join(VERDICTS)}")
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
             "## The answer", "", f"> {_cites(answer['text'])}", ">",
             f"> **How sure:** {answer['sure']}. {_cites(str(answer.get('why_sure', '')))}"]
    if str(answer.get("would_change", "")).strip():
        lines.append(f"> **What would change it:** {_cites(str(answer['would_change']))}")
    lines += ["", "## What to do", ""]
    for index, action in enumerate(synthesis.get("actions") or [], start=1):
        extra = ", ".join(x for x in (action.get("who"), action.get("when")) if x)
        lines.append(f"{index}. {_cites(str(action['text']))}" + (f" *({extra})*" if extra else ""))
    if synthesis.get("key_numbers"):
        lines += ["", "## Key numbers", "", "| | |", "|---|---|"]
        for number in synthesis["key_numbers"]:
            lines.append(f"| {_cell(number.get('label'))} | {_cell(number.get('value'))} {_cell(number.get('unit', ''))} [^{number['ref']}] |")
    parts = synthesis.get("parts") or {}
    for pid, title, who in FORMATS.get(mode, []):
        body: list[str] = []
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
            lines.append(f"- {lead}{_cites(str(point.get('text', '')))} {_cites(str(point.get('why', '')).strip())}{who}".rstrip())
    brief = dossier.get("plan") or {}
    lines += ["", "## What we were asked", "", f"> {session['question']}", ""]
    ids = brief.get("question_ids") or [f"Q{i}" for i in range(1, len(brief.get("questions") or []) + 1)]
    for qid, text in zip(ids, brief.get("questions") or [], strict=False):
        answered = [f["finding_id"] for f in dossier["findings"] if f.get("question") in (qid, text)
                    and f["classification"] in ("VERIFIED", "CORROBORATED", "INFERRED")]
        lines.append(f"- **{qid}** {text}: " + (f"answered ({', '.join(answered)})" if answered else "not answered"))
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
            grouped.setdefault(tiers.get(entry["evidence_id"]) or ("code" if entry["type"] == "CODE" else None), []).append(
                f"- {entry['evidence_id']}: {label}{f' ({where})' if where else ''}")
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
                        quotes.append(f"“{' '.join(text.split())[:180]}”{f' ({title})' if title else ''}")
                lines.append(f"[^{ref}]: {ref}, {CLASS_WORDS.get(f['classification'], '')}: {f['claim']}"
                             + (f" {' '.join(quotes)}" if quotes else ""))
            elif ref in calculations:
                c = calculations[ref]
                lines.append(f"[^{ref}]: {ref}, calculated by Dridh: {c.get('metric')} = {c['output']['value']} {c['output']['unit']} "
                             f"({c.get('formula')}){' · uses assumptions' if c.get('uses_assumption') else ''}")
            elif ref in estimates:
                e = estimates[ref]
                lines.append(f"[^{ref}]: {ref}, an estimate of {e['metric']} ({e['unit']}): " + ", ".join(
                    f"{k} {e['scenarios'][k]['output']['value']}" for k in ("low", "mid", "high") if k in e["scenarios"]))
    return "\n".join(lines).rstrip() + "\n"


# ------------------------------------------------------------------------------------------------- writing


def write(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str, synthesis: dict[str, Any],
          actor: str) -> dict[str, Any]:
    """``research.report.write``: check the synthesis against the dossier revision it names, compose the report, write
    it beside the dossier and record it. A synthesis that breaks a rule is refused with every problem named."""
    from dridh.research import dossier as dossiers
    from dridh.research import sessions, structure

    if sessions.get(connection, session_id)["state"] != "IN_REVIEW":
        raise _error("A report is written for a dossier in review.", session_id, code=ErrorCode.INVALID_TRANSITION)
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
    relative = str(folder / f"{REPORT_NAME}.md")
    dossiers._atomic_write(Path(workspace.project_root) / relative, markdown)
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


def verify_file(workspace: WorkspaceInfo, report: dict[str, Any]) -> bool:
    path = Path(workspace.project_root) / report["path"]
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == report["markdown_sha256"]
