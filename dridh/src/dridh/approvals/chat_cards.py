"""The text a decision form shows in the chat, written from Dridh's own records (never from a model's words).

OpenCode's app shows a form field's description in place of its title, as paragraphs and bullets, one screen of it. So each
decision carries a short readable summary of what is being decided, and a longer card the person can open from the form:
"Show the full plan", "Show next section", "Show sources". Every number and name here is read from the records.
"""

from __future__ import annotations

import json
from typing import Any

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
    budget_line = ", ".join(f"{_short(value)} {name.replace('max_', '').replace('_', ' ')}" for name, value in budget.items())
    if not budget_line:  # the brief names none: the limits the session will run under
        limits = session.get("budget") or {}
        names = {"total_tokens": "tokens", "model_cost_usd": "USD", "duration_minutes": "min"}
        budget_line = ", ".join(f"{_short(limits[key]['limit'])} {label}" for key, label in names.items() if (limits.get(key) or {}).get("limit"))
    head = [f"**{brief.get('restated') or session.get('question') or brief.get('title') or session['session_id']}**"]
    short = [*head]
    full = [*head]
    # The app shows about five short paragraphs of a form's text before it cuts it, so the summary is one line per fact:
    # the questions, the scope, the sources, the budget. The full plan has everything.
    if questions:
        short.append("Questions: " + "; ".join(questions[:2]) + (f" (+{len(questions) - 2} more)" if len(questions) > 2 else ""))
        full.append("Questions:\n" + _bullets(questions, 99))
    ins, outs = [str(v) for v in scope.get("in") or []], [str(v) for v in scope.get("out") or []]
    if ins or outs:
        short.append("Scope: " + "; ".join(part for part in (("in " + ", ".join(ins[:3])) if ins else "", ("out " + ", ".join(outs[:3])) if outs else "") if part))
    for label, values in (("In scope", ins), ("Out of scope", outs)):
        if values:
            full.append(f"{label}:\n" + _bullets(values, 99))
    if sources:
        short.append("Sources: " + "; ".join(sources[:2]) + (f" (+{len(sources) - 2} more)" if len(sources) > 2 else ""))
        full.append("Sources:\n" + _bullets(sources, 99))
    if brief.get("deliverables"):
        full.append("It will produce:\n" + _bullets([str(d) for d in brief["deliverables"]], 99))
    if brief.get("method"):
        full.append(f"Method: {brief['method']}")
    if brief.get("assumptions"):
        full.append("Assumptions:\n" + _bullets([str(a) for a in brief["assumptions"]], 99))
    if budget_line:
        short.append(f"Budget: {budget_line}")
        full.append(f"Budget: {budget_line}")
    if comparison_text:
        first = comparison_text.split("\n")[0]
        short.append(first[:160])
        full.append("Comparison:\n" + comparison_text)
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
        lines.append(f"{label.capitalize()}: {_number(shown.get('used'))} of {_number(shown.get('limit'))} ({shown.get('reason', 'limit reached')})")
    elif session.get("pause_detail"):
        lines.append(str(session["pause_detail"]))
    overview = str(session.get("overview") or "")
    progress = next((part.strip() for part in overview.split("·") if "question" in part), "")
    if progress:
        lines.append(f"Progress: {progress}")
    else:
        counts = session.get("counts") or {}
        lines.append(f"Progress: {counts.get('questions', 0) - counts.get('open_questions', 0)} of {_n(counts.get('questions', 0), 'question')} answered"
                     if counts.get("questions") else "Progress: no questions recorded yet")
    return "\n\n".join(lines)


def dossier_summary(session: dict[str, Any]) -> str:
    """What the dossier in review says about itself, from Dridh's counts: findings, how they were checked, validation, progress."""
    counts = session.get("counts") or {}
    review = session.get("review") or {}
    dossier = session.get("dossier") or {}
    lines = [f"**{session['session_id']}: {session.get('question') or 'research'}**"]
    lines.append(f"Revision {dossier.get('revision')}, {_n(counts.get('findings', 0), 'finding')} ({counts.get('verified', 0)} verified, "
                 f"{counts.get('corroborated', 0)} corroborated, {counts.get('contested', 0)} contested)")
    if counts.get("validation"):
        lines.append(f"Validation: {counts['validation']}")
    answered = counts.get("questions", 0) - counts.get("open_questions", 0)
    if counts.get("questions"):
        lines.append(f"{answered} of {_n(counts['questions'], 'question')} answered")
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


def sources_card(body: dict[str, Any]) -> dict[str, Any]:
    """The evidence the findings rest on: what was captured, where from, and what the findings cite."""
    lines = []
    for item in body.get("evidence") or []:
        source = item.get("source") or {}
        where = source.get("url") or source.get("path") or source.get("name") or json.dumps(source, sort_keys=True)[:80]
        lines.append(f"{item.get('evidence_id', '?')} ({str(item.get('type', '')).lower()}): {where}")
    return {"title": f"Sources ({len(lines)})", "text": "\n".join(f"- {line}" for line in lines) or "No sources were captured."}
