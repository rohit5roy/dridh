"""What a research question must say before it is researched, and what each kind of research has to find out.

The person's own message is the question: Dridh takes it from OpenCode, keeps it word for word, and never lets an agent change it. A part
of it counts as said only when an agent can point at the person's own words for it. What is missing is asked, one part at a time.

One list per kind, used by the agent (what to look for), the form (what is asked) and the check (what is missing), so they cannot
differ. ``ASPECTS`` is the finish line of a kind: its plan has a question for each of them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

KINDS: dict[str, str] = {
    "market": "Market research", "competitive": "Competitive analysis", "technology": "Technology assessment",
    "feasibility": "Feasibility study", "comparison": "Comparison", "build_vs_buy": "Build versus buy",
    "codebase": "Codebase investigation", "problem": "Problem investigation",
}
# The order in which several kinds help each other: what one finds, the next one uses.
ORDER = tuple(KINDS)
SOURCES = {"web": "public web pages", "code": "this project's code", "browser": "your browser", "mcp": "a connected tool"}
COMPARES = ("comparison", "build_vs_buy")
WIDE = (*COMPARES, "competitive")  # every candidate is looked for before any is chosen
WIDE_DONE = "Every name that can be found is listed, with its link and one line about it; two different searches in a row bring no new name. What each can do is the next question."


ASKED = "asked"  # the aspect of what the person asks beyond the usual ones (how to move over, what can go wrong), and of a question that came up later: no list of options, no must-haves, no cells


def has_needs(question: dict[str, Any]) -> bool:
    """Whether a question's own needs say what is missing. In a comparison the options, the must-haves and the criteria do."""
    return not ((question["kind"] in COMPARES and question["aspect"] in ("wide", "must", "deep")) or (question["kind"] in WIDE and question["aspect"] == "wide"))


@dataclass(frozen=True)
class Part:
    key: str
    asks: str
    optional: bool = False


COMMON = (
    Part("decide", "What will you decide or do with the answer?"),
    Part("limits", "What must the answer respect (place, money, rules, technology)?"),
    Part("known", "What do you know or have you tried already?", optional=True),
)
_COMPARE = (Part("needs", "What must it be able to do?"), Part("rules_out", "What rules an option out?"),
            Part("options", "Which options are you considering already?", optional=True),
            Part("scale", "How big is it (users, volume, years)?"), Part("matters", "What matters most to you?"))
PARTS: dict[str, tuple[Part, ...]] = {
    "comparison": _COMPARE,
    "build_vs_buy": _COMPARE,
    "codebase": (Part("area", "Which part or behaviour of the code?"), Part("change", "Do you want to understand it or change it, and if so, how?")),
    "problem": (Part("symptom", "What happens, and what should happen?"), Part("since", "Since when, and how often?"),
                Part("before", "What changed before it began?", optional=True), Part("seen", "How can it be seen or repeated?")),
    "technology": (Part("use", "What would it be used for?"), Part("fits", "What must it work with?"), Part("runs", "Who will run it?")),
    "feasibility": (Part("works", "What would \"it works\" look like?"), Part("by_when", "By when?"), Part("means", "With whom and what?")),
    "market": (Part("product", "For which product or service?"), Part("place", "In which place?"), Part("customers", "For which customers?"),
               Part("period", "For which period?")),
    "competitive": (Part("yours", "Which product of yours is it about?"), Part("against", "Against whom, if you know?", optional=True),
                    Part("place", "In which place?"), Part("better", "What do you want to be better at?")),
}
# What each kind has to find out, in the order an investigation takes. A plan has a question for each.
ASPECTS: dict[str, dict[str, str]] = {
    "comparison": {"wide": "every option there is", "must": "which options meet every must-have", "deep": "each criterion for the options that are left"},
    "build_vs_buy": {"wide": "every option there is, building it ourselves among them", "must": "which options meet every must-have",
                     "deep": "each criterion for the options that are left"},
    "codebase": {"entry": "where it starts", "flow": "the path through the code from start to end", "tests": "what the tests say it does",
                 "docs": "where code and documentation differ", "change": "where to change it, and what else that touches"},
    "problem": {"symptom": "exactly what happens, and when", "causes": "every possible cause", "proof": "what speaks for and against each cause",
                "fix": "how to fix it", "check": "how to see that the fix worked"},
    "technology": {"claims": "what it says it does", "tests": "what independent users and tests say", "fit": "how it fits what is there",
                   "limits": "its limits and its licence", "upkeep": "who maintains it, and how actively", "others": "the alternatives"},
    "feasibility": {"conditions": "what must be true for it to work, and whether it is", "effort": "effort and dependencies", "risks": "what can go wrong",
                    "test": "the smallest test that would settle what is open"},
    "market": {"define": "what the market is", "size": "its size, from original studies", "second": "its size, calculated a second way",
               "growth": "how it grows", "buyers": "who buys and why", "demand": "signs of demand"},
    "competitive": {"wide": "every competitor there is", "groups": "how they group", "profile": "what each main one does, costs and is criticised for",
                    "gaps": "what no one does well"},
}


def _error(message: str, *details: str, recovery: str | None = None) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details, recovery=recovery)


def kinds_of(given: list[Any]) -> list[str]:
    """The kinds in the order they help each other."""
    asked = [str(kind).strip().lower().replace("-", "_").replace(" ", "_") for kind in given]
    unknown = [kind for kind in asked if kind not in KINDS]
    if unknown or not asked:
        raise _error("Say which kind of research this is.", *(f"unknown: {kind}" for kind in unknown), f"one or more of {', '.join(KINDS)}")
    if "build_vs_buy" in asked and "comparison" in asked:  # build versus buy compares everything there is, and building it: both together would do each step twice
        asked.remove("comparison")
    return [kind for kind in ORDER if kind in asked]


def parts_of(kinds: list[str]) -> list[Part]:
    """What the question must say, each part once also when two kinds ask it."""
    out: dict[str, Part] = {}
    for part in (*COMMON[:1], *(p for kind in kinds for p in PARTS[kind]), *COMMON[1:]):
        out.setdefault(part.key, part)
    return list(out.values())


def short(text: str, at_most: int) -> str:
    """One line of at most this length; what is left out is seen."""
    line = flat(text)
    return line if len(line) <= at_most else line[:at_most - 4].rstrip() + " […]"


def flat(text: str) -> str:
    return " ".join(str(text).replace('\\"', '"').split())  # some models escape their quotation marks twice


_NOTES = re.compile(r"\b(?:PLACEHOLDER|TODO|TBD|FIXME|XXX)\b|(?i:\blorem ipsum\b|\bplaceholder (?:note|text)\b|\b(?:delete|remove) this (?:\w+ )?(?:line|sentence|note|paragraph)\b)|"
                    r"\bWait,? (?:I|no|this)\b|\bI(?:'ll| will| must| need to| should) (?:not |now |clean|write|fix|add|remove|rewrite|send|correct)|\blet me (?:clean|fix|rewrite|correct)\b")


_ABOUT_WORK = re.compile(r"\b(?:stale )?reviewer(?:'s)? (?:note|concern|point|comment|request)s?\b|\b(?:addressed|resolved|fixed) (?:the|both|all|these|those) (?:\w+ ){0,3}(?:issue|point|concern|mismatch|note|request)"
                         r"|\b(?:my|the) (?:\w+[ -]){0,3}assigned (?:[\w-]+ )?options?\b|\b(?:current )?dossier (?:state|now|already)\b|\bin this (?:pass|try)\b", re.IGNORECASE)


_INSIDE = re.compile(r"\bQ\d+[- ](?:F\d+|F\?|dossier|findings?|must-haves?|list|review|claims?|cells?|scores?|evidence|section|results?|pass(?:ed|ers)?)\b"
                     r"|\[Q\d+(?:\s*,\s*Q\d+)*\]|\[Q\d+-F\?\]"
                     r"|\b(?:build_vs_buy|comparison|codebase|problem|technology|feasibility|market|competitive)\."
                     r"(?:long_list|options|compare|matrix|scores|sensitivity|cost|positions|conditions|risks|phasing|phases|timeline|overview|architecture|flow|sequence|change_points|surprises|what_happens|cause_chain|why|where|hypotheses|fix|confirm_fix|what_it_is|fit|limitations|adoption|alternatives|verdict|what_it_takes|assumptions|next_step|segments|size|demand|landscape|directory|capabilities|gaps)\b"
                     r"|\b(?:the|this|these|our|recorded) (?:research )?(?:dossier|records)\b|\brecorded (?:scores?|cells?|evidence|findings?)\b|\b(?:comparison|research) cells?\b"
                     r"|\breviewer(?:'s)? (?:note|concern|point|comment|request|flag)\w*\b|\b(?:is|are) not missing\b|\bnow uses? the same\b|\bto claim\b.{0,20}\bmatch(?:es)?\b", re.IGNORECASE)

_VALID_CITE = re.compile(r"\[(?:Q\d+-F\d+|(?:CAL|EST)-\d{3,})(?:\s*,\s*(?:Q\d+-F\d+|(?:CAL|EST)-\d{3,}))*\]")


def from_inside(text: str) -> str:
    """Words that only those who worked on the research understand ("the Q2 dossier", "a reviewer note"); empty when there are none."""
    found = _INSIDE.search(_VALID_CITE.sub(" ", re.sub(r"`[^`]*`|\"[^\"]*\"|“[^”]*”", " ", str(text))))
    return found.group(0) if found else ""


def plain_reason(text: str, must: dict[str, str] | None = None) -> str:
    """A reason an Investigator wrote for the records, as a reader sees it: without the numbers of findings, addresses and checks. ``must``: the
    must-haves by their short names (M1), which are said in words."""
    text = re.sub(r"\bM\d+\s*(?:-|\u2013|to|through)\s*M\d+\b", "the must-haves", str(text))
    text = re.sub(r"\bM\d+(?:(?:,\s*|\s*/\s*|\s+and\s+)M\d+)+\b", "several must-haves", re.sub(r"\(misses M\d+\)", "", text))
    text = re.sub(r"\bM\d+\b(?:\s*\([^()]*\))?", lambda m: f"\u201c{must[m.group(0).split('(')[0].strip()]}\u201d" if must and m.group(0).split("(")[0].strip() in must else "a must-have", text)
    out = re.sub(r"\((?:[^()]*\b(?:Q\d+-F\d+|CAL-\d+|EV-\d+|https?://)[^()]*)\)", "", text)
    out = re.sub(r"\b(?:per|see|from|at) https?://\S+|https?://\S+|\bQ\d+-F\d+\b|\b(?:EV|CAL)-\d+(?:\.\d+)?\b", "", out)
    out = re.sub(r"\b(?:all )?Q\d+ must-haves", "all must-haves", out)
    return re.sub(r"\s+([,.;:)])", r"\1", flat(out)).replace("()", "").strip()


def about_the_work(text: str) -> str:
    """Where an answer tells what the agent did, or what the Reviewer said, instead of answering; empty when it does not."""
    found = _ABOUT_WORK.search(re.sub(r"`[^`]*`|\"[^\"]*\"|“[^”]*”", " ", str(text)))
    return found.group(0) if found else ""


_SCORE = re.compile(r"\b(?:weighted|total|overall)\s+(?:score|total|points?)\b|\bscores?\s+(?:of\s+)?\d|\b\d+(?:[.,]\d+)?\s*/\s*(?:5|10|100)\b(?!\s*/)", re.IGNORECASE)


def own_score(text: str) -> str:
    """A score an agent gives an option itself; empty when there is none."""
    found = _SCORE.search(str(text))
    return found.group(0) if found else ""


def own_notes(text: str) -> str:
    """What reads like an agent's note to itself, outside of quoted words and code; empty when there is none."""
    found = _NOTES.search(re.sub(r"`[^`]*`|\"[^\"]*\"|“[^”]*”", " ", str(text)))
    return found.group(0) if found else ""


def _loose(text: str) -> str:
    return flat(re.sub(r"[\"'“”‘’`*_]", "", text)).casefold()


def said(words: str, texts: list[str]) -> str | None:
    """The text of the person that has these words in it, or None: capital letters, quote marks and spaces do not matter."""
    wanted = _loose(words)
    return next((text for text in texts if wanted and wanted in _loose(text)), None)


def said_in_pieces(words: str, texts: list[str]) -> bool:
    """Whether these are their words, also when an agent put several of their sentences or lines together."""
    if said(words, texts) is not None:
        return True
    pieces = [p for p in re.split(r"\n+|(?<=[.;:!?])\s+|\s*…\s*", str(words)) if re.search(r"\w", p)]
    return len(pieces) > 1 and all(said(p.rstrip(".;:"), texts) is not None for p in pieces)


def sections(text: str) -> list[tuple[str, str]]:
    """The parts of a long request that has headings: (heading, what stands under it). Empty for a request without at least five of them."""
    return _headings(text) if len(re.findall(r"^#{1,4}\s+\S", text, re.MULTILINE)) >= 5 else []


def _headings(text: str) -> list[tuple[str, str]]:
    heads = list(re.finditer(r"^#{1,4}\s+(.+?)\s*$", text, re.MULTILINE))
    ends = [h.start() for h in heads[1:]] + [len(text)]
    return [(flat(h.group(1)), text[h.end():end].strip()) for h, end in zip(heads, ends, strict=True) if text[h.end():end].strip("- \n")]


def served(question: dict[str, Any]) -> list[str]:
    """All the person's words a question answers to: it may serve several parts of a long request."""
    return [question["serves"], *(question.get("also_serves") or [])]


def _name(heading: str) -> str:
    heading = re.sub(r"^#+\s*", "", heading)  # copied with its marks
    return _loose(re.sub(r"^(?:\d[\d.]*|[A-Z][.)])\s+", "", heading))


def section(text: str, heading: str) -> str:
    """A part of a long request with everything under it, also its smaller headings; empty when there is no such heading."""
    heads = list(re.finditer(r"^(#{1,4})\s+(.+?)\s*$", text, re.MULTILINE))
    heading = re.sub(r"^#+\s*", "", heading)
    at = next((n for n, h in enumerate(heads) if _loose(h.group(2)) == _loose(heading)), None)
    at = next((n for n, h in enumerate(heads) if _name(flat(h.group(2))) == _name(heading)), None) if at is None else at
    if at is None:
        return ""
    end = next((h.start() for h in heads[at + 1:] if len(h.group(1)) <= len(heads[at].group(1))), len(text))
    return text[heads[at].start():end].strip()


def uncovered(text: str, planned: list[dict[str, Any]], for_report: list[dict[str, str]] | None = None) -> list[str]:
    """The headings of a long request that neither a question points at (by the words it serves, or by naming the heading) nor the report takes over. A heading that is
    named itself stands for the smaller ones under it."""
    named = [part["part"] for part in for_report or []] + [words for q in planned for words in served(q)]
    levels = [len(m) for m in re.findall(r"^(#{1,4})\s+\S", text, re.MULTILINE)]
    title = "#" * min(levels, default=0) + " " if levels and levels.count(min(levels)) == 1 else None  # the title of the whole request stands only for itself
    under = {_loose(h) for name in named if (whole := section(text, name)) for h, _ in _headings(whole)[:1 if title and whole.startswith(title) else None]}
    out = []
    for heading, body in sections(text):
        here, name = _loose(f"{heading} {body}"), _name(heading)
        if _loose(heading) not in under and not any(any(_loose(re.sub(r"^#+\s*", "", words)) in here for words in served(q)) or name in _loose(f"{q['text']} {q['done_when']}") for q in planned):
            out.append(heading)
    return out


_OF_THE_REPORT = re.compile(r"\b(?:this|our|your|the\s+(?:final|finished|whole))\s+(?:report|dossier)\b|^(?:does|do|is|has|are)\s+(?:the|this)\s+(?:report|dossier|research)\b|\bthis\s+research\b|"
                            r"\b(?:is|does)\s+the\s+research\s+(?:use|include|contain|follow|meet|under)|^(?:does|do|is|are|has|how\s+is)\s+(?:every|each)\s+(?:\w+\s+)?(?:finding|conclusion)s?\b", re.IGNORECASE)


def about_the_report(text: str) -> str:
    """Where a question asks about the research itself instead of about the world; empty when it does not. No source could answer it."""
    found = _OF_THE_REPORT.search(text)
    return found.group(0) if found else ""


def excerpt(text: str, serves: str | list[str], limit: int = 6000) -> str:
    """A long request for one who works on one question: how it begins, and the parts that question serves. A short one stays whole."""
    if len(text) <= limit:
        return text
    wanted = [serves] if isinstance(serves, str) else serves
    parts = [f"{heading}\n{body}" for heading, body in sections(text) if any(_loose(words) in _loose(f"{heading} {body}") for words in wanted)]
    parts = parts[:1] if len(wanted) == 1 else parts
    each = (limit - 1500) // max(1, len(parts))
    return f"{text[:1500].rstrip()}\n[…]\n{'\n\n'.join(p[:each] for p in parts)}".rstrip() + "\n[…]"


def missing(kinds: list[str], have: set[str]) -> list[Part]:
    return [part for part in parts_of(kinds) if part.key not in have and not part.optional]


def aspects_missing(kinds: list[str], planned: list[dict[str, Any]]) -> list[str]:
    """What the plan leaves out: ``market: its size, calculated a second way``."""
    have = {(str(q.get("kind")), str(q.get("aspect"))) for q in planned} | {tuple(str(a).split(":", 1)) for q in planned for a in q.get("also") or []}
    return [f"{kind}: {aspect} ({text})" for kind in kinds for aspect, text in ASPECTS[kind].items() if (kind, aspect) not in have]
