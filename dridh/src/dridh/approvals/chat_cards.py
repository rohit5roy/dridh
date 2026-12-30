"""The text a decision form shows in the chat, written from Dridh's own records (never from a model's words).

OpenCode's app shows a form field's description in place of its title, as paragraphs and bullets, one screen of it. So each
decision carries a short readable summary of what is being decided, and a longer card the person can open from the form:
"Show all of it", "Read the report". Every number and name here is read from the records.
"""

from __future__ import annotations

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


def _number(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:,.0f}" if number == int(number) else f"{number:,.2f}"


def start_text(view: dict[str, Any], plan: dict[str, Any], models: list[str], services: list[str]) -> str:
    """What "Start this research" shows: the person's question, the plan with the line that ends each question, the weights, what is ready, and
    who receives the research."""
    from dridh.research.browser_actions import MAY
    from dridh.research.question import SOURCES

    # The first screen of a small terminal has room for five rows: what it is about, what is looked into, what does not work, and the two models.
    trouble = [line for line in services if not line.startswith("\u2705")]
    if plan.get("left_out"):
        trouble = [*trouble, f"\u26a0\ufe0f {_n(len(plan['left_out']), 'part')} of your request not covered: \u201cShow all of it\u201d."]
    looks = " ".join(f"{n}. {q['text']}" for n, q in enumerate(plan["questions"], start=1))
    first = [f"**{_cut(plan['title'], 60)}**", f"Looks into {_n(len(plan['questions']), 'question')}: {_cut(looks, max(56, 124 - 68 * len(trouble)))}", *trouble, *models]
    parts = [HARD_BREAK.join(first), f"Kind: {', '.join(view['kinds'])}", HARD_BREAK.join(line for line in services if line.startswith("\u2705")),
             "Questions:\n" + "\n".join(f"- {q['id']} {q['text']} Done when: {q['done_when']}" + (f" We need: {'; '.join(n['text'] for n in q['needs'])}." if q.get("needs") else "") for q in plan["questions"]),
             f"You asked: \u201c{_cut(view['question'], 400)}\u201d"]
    if plan.get("options_are"):
        parts.append(f"What counts as an option: {plan['options_are']}")
    if plan["must_haves"]:
        parts.append("Every option must have:\n" + _bullets([m["text"] for m in plan["must_haves"]], 99))
    if plan["criteria"]:
        parts.append("What counts, and why:\n" + "\n".join(f"- {c['name']}: {_number(c['weight'])}. {c['why']}" for c in plan["criteria"]))
    if any(p["as"] != "background" for p in plan.get("for_report") or []):
        parts.append("Goes straight into the report, nobody has to look for it:\n" + _bullets([p["part"] for p in plan["for_report"] if p["as"] != "background"], 99))
    if plan.get("why_so_many"):
        parts.append(f"Why more than 15 questions: {plan['why_so_many']}")
    if plan.get("left_out"):
        parts.append("No question covers these parts of your request (\u201cChange the plan\u201d adds them):\n" + _bullets(plan["left_out"], 99))
    parts.append("Where it looks:\n" + "\n".join(f"- {SOURCES[s['kind']]}{' ' + s['name'] if s.get('name') else ''}: {s.get('why', '')}" for s in plan["sources"]))
    if any(s.get("page_actions") for s in plan["sources"]):
        parts.append(f"In your browser it may {MAY}. Nothing else is pressed or typed.")
    if view.get("agents_max"):
        parts.append(f"Agent limit: at most {view['agents_max']} agents in all (at most 2 tries per question, 1 agent per try, at most 2 document-level fix rounds).")
    if plan["assumptions"]:
        parts.append("Assumed:\n" + _bullets(plan["assumptions"], 99))
    if any(s["kind"] == "web" for s in plan["sources"]):
        parts.append("To judge sites, only their names (or a product's or package's) go to Wikidata, deps.dev and rdap.org. Your question never does.")
    return "\n\n".join(p for p in parts if p)


def report_text(view: dict[str, Any], markdown: str, concerns: list[str], changed: list[str]) -> str:
    """The report in short, for the person who decides on it, with what the Reviewer still doubts."""
    first = next((part for part in report_parts(markdown) if part["title"] == "In short"), None)
    # The first screen has room for about five rows: the title, what is wrong with it, and the start of the answer. "Show all of it" has the rest.
    answer = first["text"] if first else ""
    warn = ([f"\u26a0\ufe0f The Reviewer still has {_n(len(concerns), 'concern')}: \u201cShow all of it\u201d."] if concerns else []) + (
        [f"\u26a0\ufe0f {_n(len(changed), 'file')} changed since it was read."] if changed else [])
    short = _cut(answer, max(60, 190 - 68 * len(warn)))
    parts = [HARD_BREAK.join([f"**{_cut(view['title'], 60)}**", *warn, *([short] if short else [])]), answer if short.endswith("\u2026") else ""]
    if concerns:
        parts.append("The Reviewer still has a concern:\n" + _bullets(concerns, 99))
    if changed:
        parts.append("Changed since it was read, so check it again (\u201cLook into something again\u201d):\n" + _bullets(changed, 6))
    parts.append(f"{view['settled']} of {_n(view['questions'], 'question')} settled. The whole report: {view['report']['path']}")
    return "\n\n".join(p for p in parts if p)


def _cut(text: str, limit: int) -> str:
    """At most `limit` characters, ending at a whole word."""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    kept = text[: limit - 1]
    whole = kept.rsplit(" ", 1)[0]
    return (whole if len(whole) > limit * 0.6 else kept).rstrip(" ,;:(-") + "…"


NOT_IN_CHAT = ("What we were asked, and why", "Sources, and how far to trust them", "Models and cost")  # the record behind the report: in its file, with every note
MARKS = re.compile(r"\s*(?:\[\^\d+\])+")


def report_parts(markdown: str) -> list[dict[str, str]]:
    """The report's parts for reading in the chat, each with its title, as plain text: no citation marks, a table's rows as
    lines, and without the sources and the notes. A form shows Markdown as it is written, a page at a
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
            continue  # the title: the form has it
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
