"""The text a decision form shows in the chat, written from Dridh's own records (never from a model's words).

OpenCode's app shows a form field's description in place of its title, as paragraphs and bullets, one screen of it. So each
decision carries a short readable summary of what is being decided, and a longer card the person can open from the form:
"Show the full plan", "Show next section", "Show sources". Every number and name here is read from the records.
"""

from __future__ import annotations

import json
import re
from typing import Any

HARD_BREAK = "  \n"  # a line break inside a paragraph (a single newline is joined by the app)
SUMMARY_CHARS = 900  # a form's summary: what fits a phone screen with the choices under it


def _bullets(items: list[str], limit: int = 4) -> str:
    shown = [f"- {item}" for item in items[:limit]]
    if len(items) > limit:
        shown.append(f"- and {len(items) - limit} more")
    return "\n".join(shown)


def _n(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _short(value: Any) -> str:
    """4,000,000 as 4M, 120 as 120 (the summary is one screen)."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number >= 1_000_000 and number % 100_000 == 0:
        return f"{number / 1_000_000:g}M"
    if number >= 10_000 and number % 1_000 == 0:
        return f"{number / 1_000:g}k"
    return _number(number)


def _number(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.0f}" if number == int(number) else f"{number:,.2f}"


def plan_texts(session: dict[str, Any], comparison_text: str = "") -> tuple[str, str]:
    """(summary, full) for the plan being approved: the question, the sub-questions, what is in and out of scope, the
    sources, the budget and, for a comparison, its options and weights. The summary is cut to fit one screen; the full
    text is everything."""
    brief = session.get("brief") or {}
    questions = [str(q.get("text") if isinstance(q, dict) else q) for q in brief.get("questions") or []]
    scope = brief.get("scope") or {}
    sources = [f"{s.get('kind', 'source')}: {s.get('why', '')}".strip(": ") if isinstance(s, dict) else str(s) for s in brief.get("sources") or []]
    budget = brief.get("budget") or {}
    said = {"duration_minutes": "minutes", "model_cost_usd": "USD", "total_tokens": "tokens"}
    budget_line = ", ".join(f"{_short(value)} {said.get(name.replace('max_', ''), name.replace('max_', '').replace('_', ' '))}" for name, value in budget.items())
    limits = session.get("budget") or {}
    stop = (limits.get("duration_minutes") or {}).get("limit")
    if budget_line and stop:  # what the Researcher expects to use is no limit: say where Dridh really stops it
        budget_line = f"about {budget_line} (it pauses at {_short(stop)} min)"
    if not budget_line:  # the brief names none: the limits the session will run under
        names = {"total_tokens": "tokens", "model_cost_usd": "USD", "duration_minutes": "min"}
        budget_line = ", ".join(f"{_short(limits[key]['limit'])} {label}" for key, label in names.items() if (limits.get(key) or {}).get("limit"))
    head = [f"**{brief.get('restated') or session.get('question') or brief.get('title') or session['session_id']}**"]
    short = [_cut(str(brief.get("restated") or session.get("question") or brief.get("title") or session["session_id"]), 130)]
    full = [*head]
    # The app shows about five short paragraphs of a form's text before it cuts it, so the summary is one line per fact:
    # the questions, the scope, the comparison, the budget. The full plan has everything. It is sized for a terminal
    # of 24 rows, where a form does not scroll: the choices under it must stay on screen.
    if questions:
        short.append(_bullets([_cut(q, 64) for q in questions], 2 if len(questions) > 3 else 3))  # right under the heading: a label would cost a line of the screen
        full.append("Questions:\n" + _bullets(questions, 99))
    ins, outs = [str(v) for v in scope.get("in") or []], [str(v) for v in scope.get("out") or []]
    scope_lines = [f"{label}: {', '.join(values[:3])}" for label, values in (("In scope", ins), ("Out of scope", outs)) if values]
    facts: list[str] = []  # one line each, one paragraph: the choices stay on screen under them
    if any(isinstance(s, dict) and s.get("page_actions") for s in brief.get("sources") or []):  # first: it is what they allow
        from dridh.research.browser_actions import MAY

        facts.append(f"In your browser it may {MAY}.")
        full.append(f"In your browser it may {MAY}. Nothing else is pressed or typed.")
    if scope_lines:
        facts.append(_cut("; ".join(scope_lines), 66))
    for label, values in (("In scope", ins), ("Out of scope", outs)):
        if values:
            full.append(f"{label}:\n" + _bullets(values, 99))
    comparison = brief.get("comparison") or {}
    if comparison:
        options = ", ".join(str(o.get("label") or o.get("id")) for o in comparison.get("options") or [])
        weights = comparison.get("weights") or {}
        names = {c.get("id"): str(c.get("label") or c.get("definition") or c.get("id")) for c in comparison.get("criteria") or []}
        weighed = ", ".join(f"{_cut(names.get(c.get('id'), c.get('id')), 22)} {_number(weights[c.get('id')])}" for c in comparison.get("criteria") or [] if c.get("id") in weights)
        facts += [_cut(f"Compares: {options}", 66), _cut(f"Weights (suggested): {weighed}", 132)]
        if comparison_text:
            full.append("Comparison:\n" + comparison_text)
    if budget_line:
        facts.append(f"Budget: {budget_line}")
        full.append(f"Budget: {budget_line}")
    if sources:
        full.append("Sources:\n" + _bullets(sources, 99))
    if brief.get("deliverables"):
        full.append("It will produce:\n" + _bullets([str(d) for d in brief["deliverables"]], 99))
    if brief.get("method"):
        full.append(f"Method: {brief['method']}")
    if brief.get("assumptions"):
        full.append("Assumptions:\n" + _bullets([str(a) for a in brief["assumptions"]], 99))
    if facts:
        short.append(HARD_BREAK.join(facts))
    summary = "\n\n".join(short)
    if len(summary) > SUMMARY_CHARS:
        summary = summary[: SUMMARY_CHARS - 1].rsplit("\n", 1)[0] + "\n…"
    return summary, "\n\n".join(full)


def paused_text(session: dict[str, Any]) -> str:
    """Which limit stopped the work, used of allowed, and how far it got."""
    shown = session.get("budget_shown") or {}
    lines = []
    if shown:
        label = str(shown.get("label") or shown.get("name") or "limit")
        label = "Cost in USD" if label == "USD" else label.capitalize()
        figure = f"{_number(shown.get('used'))} of {_number(shown.get('limit'))}"
        if shown.get("cause") == "could not be counted":
            lines.append("No limit was reached. Dridh lost count of what the model used, so it stopped rather than guess.")
            lines.append(f"{label}: at least {figure}")
        else:
            lines.append(f"{label}: {figure} ({shown.get('reason', 'limit reached')})")
    elif session.get("pause_detail"):
        lines.append(str(session["pause_detail"]))
    if ((session.get("budget") or {}).get("model_cost_usd") or {}).get("unpriced"):
        from dridh.research.view import UNPRICED

        lines.append(f"{UNPRICED} The cost limit cannot stop this research; check your provider's usage page.")
    overview = str(session.get("overview") or "")
    progress = next((part.strip() for part in overview.split("·") if "question" in part), "")
    if progress:
        lines.append(f"Progress: {progress}")
    else:
        counts = session.get("counts") or {}
        lines.append(f"Progress: {counts.get('questions', 0) - counts.get('open_questions', 0)} of {_n(counts.get('questions', 0), 'question')} answered"
                     if counts.get("questions") else "Progress: no questions recorded yet")
    return "\n\n".join(lines)


_RANK = {"VERIFIED": 0, "CORROBORATED": 1, "INFERRED": 2, "CONTESTED": 3, "UNVERIFIED": 4}


def _cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending at a whole word."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    kept = text[: limit - 1]
    whole = kept.rsplit(" ", 1)[0]
    return (whole if len(whole) > limit * 0.6 else kept).rstrip(" ,;:(-") + "…"


def stale_text(dossier: dict[str, Any], body: dict[str, Any]) -> tuple[str, str]:
    """(why this version cannot be approved and what to choose, the change to ask for), or two empty texts when it can be.
    The sources are named as the person knows them, from the dossier's own evidence."""
    reasons = [str(reason) for reason in dossier.get("stale_reasons") or []]
    if not dossier.get("stale"):
        return "", ""
    names = {}
    for item in body.get("evidence") or []:
        source = item.get("source") or {}
        names[str(item.get("evidence_id"))] = str(source.get("title") or source.get("url") or source.get("path") or item.get("evidence_id"))
    ids = list(dict.fromkeys(reason.split("@")[0].split(" ")[0] for reason in reasons))
    what = "; ".join(_cut(names.get(one, one), 60) for one in ids[:2]) + (f"; and {len(ids) - 2} more" if len(ids) > 2 else "")
    count = "One source has" if len(ids) == 1 else f"{len(ids)} sources have" if ids else "A source has"
    return (f"**This version can't be approved:** {count} changed since it was read{f' ({what})' if what else ''}. "
            "Choose Request changes: a new version that you can approve follows.",
            f"Read the changed {'source' if len(ids) == 1 else 'sources'} again and update the findings{f': {what}' if what else ''}.")


def dossier_summary(session: dict[str, Any], body: dict[str, Any] | None = None, report_written: bool | None = None,
                    blocked: bool = False) -> str:
    """What the dossier in review says, in the order a decision needs it: the answer, the top findings with the sources they
    cite, then the counts (how they were checked, validation, progress), from Dridh's own records."""
    counts = session.get("counts") or {}
    review = session.get("review") or {}
    dossier = session.get("dossier") or {}
    body = body or {}
    sections = body.get("sections") or {}
    lines = []
    conclusion = sections.get("conclusions") or sections.get("recommendation")
    answer = " ".join(str(c).strip() if str(c).strip().endswith((".", "!", "?")) else f"{str(c).strip()}." for c in conclusion[:2]) if isinstance(conclusion, list) else str(conclusion or "")
    lines.append(f"**Answer:** {_cut(answer, 260)}" if answer else "Answer: the dossier writes no conclusion yet.")
    if report_written is not None:  # right after the answer: the app cuts a long form, and this decides whether Approve is there
        written = session.get("report") or {}
        # the counts belong here too: a form with many choices has no room for the findings under it
        checked_of = f". {_n(counts['findings'], 'finding')}, {counts.get('verified', 0)} verified." if counts.get("findings") else ""
        lines.append(f"Readable report: written (revision {written.get('revision')}){checked_of}" if report_written
                     else "Readable report: not ready yet." + ("" if blocked else " Approve appears when it is ready."))
    findings = sorted((f for f in body.get("findings") or [] if not f.get("withdrawn")),
                      key=lambda f: (_RANK.get(str(f.get("classification")), 9), str(f.get("finding_id"))))
    if findings:
        shown = []
        for finding in findings[:3]:
            sources = ", ".join(sorted({str(e.get("evidence_id")) for e in finding.get("evidence") or []})) or "no source"
            shown.append(f"{_cut(finding.get('claim', ''), 110)} ({finding.get('finding_id')}; {sources})")
        lines.append("Top findings:\n" + _bullets(shown, 3) + (f"\n- and {len(findings) - 3} more" if len(findings) > 3 else ""))
    checked = (f"Revision {dossier.get('revision')}: {_n(counts.get('findings', 0), 'finding')}, {counts.get('verified', 0)} verified, "
               f"{counts.get('corroborated', 0)} corroborated, {counts.get('contested', 0)} contested")
    if counts.get("validation"):
        checked += f"; validation {counts['validation']}"
    lines.append(checked)
    if counts.get("questions"):
        lines.append(f"{counts['questions'] - counts.get('open_questions', 0)} of {_n(counts['questions'], 'question')} answered")
    lines.append(f"Asked: {session.get('question') or session['session_id']}")  # last: the person asked it; the answer is what they decide on
    if review.get("headline"):
        lines.append(f"Jev's review (advice only): {review['headline']}")
    return "\n\n".join(lines)


SECTION_TITLES = {"brief": "The question", "method": "Method", "analysis": "Analysis", "conclusions": "Conclusions",
                  "recommendation": "Recommendation", "code_locations": "Code locations", "limitations": "Limitations"}


def section_card(body: dict[str, Any], index: int) -> dict[str, Any]:
    """Section number `index` (from 0) of the dossier, in its own order, and whether another follows."""
    written = body.get("sections") or {}
    order = [name for name in SECTION_TITLES if name in written]  # the dossier's reading order, then anything else
    sections = [(name, written[name]) for name in [*order, *(n for n in written if n not in order)]]
    if not sections:
        return {"title": "No sections", "text": "This dossier has no written sections.", "more": False}
    index = max(0, min(index, len(sections) - 1))
    name, value = sections[index]
    text = "\n".join(f"- {item}" for item in value) if isinstance(value, list) else str(value)
    title = SECTION_TITLES.get(name, name.replace("_", " ").capitalize())
    return {"title": f"{title} ({index + 1} of {len(sections)})", "text": text, "more": index + 1 < len(sections), "index": index}


NOT_IN_CHAT = ("What we were asked", "Sources")  # the record behind the report: in its file, with every note
MARKS = re.compile(r"\s*(?:\[\^[A-Z]+-\d+\])+")


def report_parts(markdown: str) -> list[dict[str, str]]:
    """The report's parts for reading in the chat, each with its title, as plain text: no citation marks, a table's rows as
    lines, and without the coverage table, the sources and the notes. A form shows Markdown as it is written, a page at a
    time, so a whole report would be a hundred pages."""
    parts: list[dict[str, Any]] = []
    header: list[str] | None = None
    drawing = False
    for line in markdown.splitlines():
        if line.startswith("```"):
            drawing = not drawing
            if drawing and parts:
                parts[-1]["lines"].append("(A chart: see it in the report's file.)")
            continue
        if drawing:
            continue
        if line.strip() == "---":
            break
        if line.startswith("## "):
            parts.append({"title": line[3:].strip(), "lines": []})
            header = None
            continue
        if not parts:
            continue  # the title and the line about revisions: the form has both
        line = re.sub(r"^> ?", "", MARKS.sub("", line))
        if line.startswith("|"):
            cells = [cell.strip().replace("\\|", "|") for cell in re.split(r"(?<!\\)\|", line.strip().strip("|"))]
            if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells):
                continue
            if header is None:
                header = cells
                continue
            named = [f"{name}: {cell}" if name else cell for name, cell in zip(header[1:], cells[1:], strict=False) if cell]
            parts[-1]["lines"].append(f"- {cells[0]}: " + "; ".join(named) if named else f"- {cells[0]}")
            continue
        header = None
        line = re.sub(r"^#{1,6} +", "", line)
        parts[-1]["lines"].append(re.sub(r"(?<![\w*])\*(?!\*)([^*\n]+)\*(?![\w*])", r"\1", line))
    return [{"title": part["title"], "text": "\n".join(part["lines"]).strip()} for part in parts
            if part["title"] not in NOT_IN_CHAT and "\n".join(part["lines"]).strip()]


def sources_card(body: dict[str, Any]) -> dict[str, Any]:
    """The evidence the findings rest on: what was captured, where from, and what the findings cite."""
    lines = []
    for item in body.get("evidence") or []:
        source = item.get("source") or {}
        where = source.get("url") or source.get("path") or source.get("name") or json.dumps(source, sort_keys=True)[:80]
        lines.append(f"{item.get('evidence_id', '?')} ({str(item.get('type', '')).lower()}): {where}")
    return {"title": f"Sources ({len(lines)})", "text": "\n".join(f"- {line}" for line in lines) or "No sources were captured."}
