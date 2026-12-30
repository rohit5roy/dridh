"""The shape of every research operation's payload, and who may use it, in one place.

One schema per operation drives the ``dridh_research`` tool definition each agent sees (``tool_schema``, exported to the plugin by build_assets) and
Dridh's own check before an operation runs (``check``): a refusal names each field to change and shows a valid example of the whole payload. An agent
that Dridh started for a research never names it: its conversation says which one it is.
"""

from __future__ import annotations

import json
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research.question import KINDS, SOURCES
from dridh.research.schema import ABOUT, FINDING_RELATIONS, FINDING_TAG_KINDS

TEXT = {"type": "string", "minLength": 1}
STRINGS = {"type": "array", "items": {"type": "string"}}
SESSION = {"type": "string", "pattern": "^RS-[0-9]{3,}$", "description": "The research, RS-NNN."}
QUESTION = {"type": "string", "pattern": "^Q[0-9]+$", "description": "A question of the plan: Q1, Q2, ..."}
EVIDENCE = {"type": "string", "pattern": "^EV-[0-9]{3,}(\\.[0-9]+)?$", "description": "A saved source, EV-NNN."}
FINDING = {"type": "string", "pattern": "^Q[0-9]+-F[0-9]+$", "description": "A finding, Q1-F1."}
FINDINGS = {"type": "array", "items": FINDING}
CAL = {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
AXIS = {"type": "object", "required": ["name", "low", "high"], "properties": {"name": TEXT, "low": TEXT, "high": TEXT}}
QUOTES = {"type": "array", "items": {"type": "object", "required": ["source", "words"], "additionalProperties": False, "properties": {
    "source": EVIDENCE, "words": {**TEXT, "description": "The exact words on the page or in the code: one or two sentences, or one whole function; copied, not shortened."}}}}
NUMBER = {"type": "object", "required": ["value", "unit"], "additionalProperties": False, "properties": {
    "value": {"type": ["string", "number"], "description": "A number or a range such as \"10..20\"."},
    "unit": {"type": "string", "description": "Its unit, for example USD/month, ms, request."},
    "observation": {"type": "integer", "minimum": 1, "description": "Which of this finding's quotes states it: 1 is the first."},
    "calculation": {**CAL, "description": "Or a calculation from research.calculate."}}}
CALC_INPUT = {"type": "object", "required": ["name", "value", "unit"], "properties": {
    "name": {"type": "string", "pattern": "^[a-z_][a-z0-9_]*$", "description": "The name used in the formula."}, "value": {"type": ["string", "number"]},
    "unit": {"type": "string"}, "finding": {**FINDING, "description": "The finding that states this value."},
    "assumption": {"type": "boolean", "description": "true when the value is assumed; then give a rationale."}, "rationale": {"type": "string"}}}
CRITERION = {"type": "object", "required": ["id", "weight", "why"], "properties": {
    "id": TEXT, "name": {"type": "string", "description": "What counts, in plain words."}, "weight": {"type": ["string", "number"], "description": "All weights together make 100."},
    "why": {**TEXT, "description": "Why it has this weight."}, "based_on": {"type": "string", "description": "The person's own words it follows from, copied; or \"judgement\"."},
    "template": {"type": "string", "description": "A ready-made criterion (research.capabilities lists them)."}, "kind": {"enum": ["numeric", "categorical"]},
    "direction": {"enum": ["higher", "lower"], "description": "Whether higher or lower is better."}, "definition": {"type": "string"},
    "evidence": {"type": "string", "description": "What counts as evidence for it."}, "unit": {"type": "string"}, "bounds": {"type": "string"},
    "mapping": {"type": "object", "additionalProperties": True, "description": "For categorical: each possible answer to a score from 0 to 1."}}}
PLANNED = {"type": "object", "required": ["text", "aspect", "done_when", "serves"], "properties": {
    "text": TEXT, "kind": {"enum": list(KINDS), "description": "Which kind of research it belongs to; needed when there are several."},
    "aspect": {**TEXT, "description": "What of its kind it finds out (research.capabilities lists them), or asked: anything else the person asks, such as how to move over."},
    "also": {"type": "array", "items": TEXT, "description": "Other aspects the same look answers: \"tests\", or \"problem:causes\" for one of another kind."},
    "done_when": {**TEXT, "description": "What is known when it is answered, so that anyone can check it."},
    "needs": {"type": "array", "maxItems": 8, "items": TEXT, "description": "What has to be known to answer it, each one fact that a single source can prove; two ways or two prices are two needs. "
              "Not for the options, the must-haves and the details of a comparison."},
    "serves": {"type": ["string", "array"], "items": TEXT, "description": "The person's own words it answers to, copied exactly; several when it answers several parts of the request."},
    "after": {"type": "array", "items": QUESTION, "description": "Questions that must be answered first."}}}
FOR_REPORT = {"type": "array", "items": {"type": "object", "required": ["part"], "additionalProperties": False, "properties": {
    "part": {**TEXT, "description": "The heading (or the sentence) of the person's request, copied exactly. A heading stands for the smaller ones under it."},
    "as": {"enum": ["content", "rule", "background"], "description": "content: the report has to say it, drawn from the other answers (a list of deliverables, a verdict, a roadmap); never a part that asks for facts somebody has to look up. rule: how the work or the report must be. background: what they tell about themselves; it asks for nothing."}}},
    "description": "Parts of the request that nobody has to look for: what the report must contain, conclusions from the other answers, rules. The Report Writer gets their text."}
CONCERN = {"type": "object", "required": ["what", "why"], "additionalProperties": False, "properties": {
    "place": {"type": "string", "description": "The question (Q2); for the report leave it out."}, "what": {**TEXT, "description": "Exactly what has to change."},
    "why": {**TEXT, "description": "Why it matters for the person's question."},
    "needs": {"enum": ["wording", "evidence"], "description": "wording: the saved sources have it, and the answer or a finding only has to say it correctly. evidence: something has to be looked up."}}}

CHAT, PLANS, LOOKS, REVIEWS, WRITES = ("coordinator",), ("researcher",), ("investigator",), ("reviewer",), ("reporter",)


def _op(who: tuple[str, ...], summary: str, properties: dict[str, Any], required: list[str], example: dict[str, Any]) -> dict[str, Any]:
    return {"who": who, "summary": summary, "example": example,
            "schema": {"type": "object", "properties": properties, "required": required, "additionalProperties": False}}


OPERATIONS: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------------------------------ the chat
    "research.start": _op(
        CHAT, "The person asks for research. Dridh keeps their own message as the question; you only point at it, and at their words for what the question must say.",
        {"question": {"type": "string", "description": "Leave it out: Dridh takes their latest message, whole. Only when they asked in an earlier one: its first sentence, copied exactly."},
         "kinds": {"type": "array", "minItems": 1, "items": {"enum": list(KINDS)}, "description": "The kinds of research it needs; several are possible."},
         "parts": {"type": "object", "additionalProperties": TEXT, "description": "Part name to the person's own words that say it, copied exactly: one stretch of their text, not a summary. Leave out what they did not say; never fill it in."},
         "suggestions": {"type": "object", "additionalProperties": {"type": "array", "maxItems": 4, "items": TEXT},
                         "description": "For each part they did not say: 2 to 4 short answers that would fit their case. Dridh shows them when it asks."},
         "new": {"type": "boolean", "description": "true only for a question that no open research has."}},
        ["kinds"],
        {"kinds": ["comparison"], "parts": {"needs": "must run in our own data centre"},
         "suggestions": {"decide": ["Which one to use from now on", "Whether to keep what we have"], "scale": ["Under 1,000 jobs a day", "Over 100,000 jobs a day"]}}),
    "research.answer": _op(CHAT, "The person answered in the chat, not on the form, what Dridh asked about their question. Copy their words.",
                           {"session_id": SESSION, "part": TEXT, "words": TEXT}, ["session_id", "part", "words"],
                           {"session_id": "RS-001", "part": "scale", "words": "about 50,000 jobs a day"}),
    "research.status": _op(CHAT, "Where a research stands; without session_id, all of them.", {"session_id": SESSION}, [], {"session_id": "RS-001"}),
    "research.handoff.link": _op(CHAT, "A feature uses this approved research.", {"session_id": SESSION, "feature": TEXT}, ["session_id", "feature"],
                                 {"session_id": "RS-001", "feature": "order-retries"}),
    "research.handoff.context": _op((*CHAT, "ideator", "technical-designer"), "The findings the person accepted for a feature.", {"feature": TEXT}, ["feature"], {"feature": "order-retries"}),
    # ------------------------------------------------------------------------------------------ everyone who works on it
    "research.dossier": _op((*CHAT, *PLANS, *LOOKS, *REVIEWS), "The dossier: the person's question, the plan, and everything found so far. With question, only that part.",
                            {"session_id": SESSION, "question": QUESTION, "page": {"type": "integer", "minimum": 1}}, [], {"question": "Q2"}),
    "research.read": _op((*LOOKS, *REVIEWS), "Read a saved source again, a page at a time; with find, the places that have these words.",
                         {"evidence": EVIDENCE, "find": {"type": "string"}, "page": {"type": "integer", "minimum": 1}}, ["evidence"], {"evidence": "EV-003", "find": "delivered twice"}),
    # ------------------------------------------------------------------------------------------ the plan
    "research.capabilities": _op((*CHAT, *PLANS), "What can be researched here: kinds with what each must find out, sources, ready-made criteria.", {}, [], {}),
    "research.plan": _op(
        PLANS, "Record the plan. The person sees it before anything starts.",
        {"title": {**TEXT, "description": "At most 80 characters."}, "questions": {"type": "array", "minItems": 1, "maxItems": 60, "items": PLANNED, "description": "10 to 15 are normal, 25 the most."},
         "for_report": FOR_REPORT, "why_so_many": {"type": "string", "description": "Only for more than 15 questions: what would be missing with fewer."},
         "change": {"type": "object", "additionalProperties": True, "description": "Only when the person asked for a change of a plan that is there: nothing but what changes. questions: new ones, or {id, and the fields that change}; remove: ids; "
                                                     "or any other field of the plan. Everything you leave out stays as it is."},
         "sources": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["kind", "why"], "properties": {
             "kind": {"enum": list(SOURCES)}, "name": {"type": "string", "description": "For mcp: the server."}, "why": TEXT,
             "page_actions": {"type": "boolean", "description": "Only for browser: the pages need a click to show everything, or a search box."}}}},
         "options_are": {"type": "string", "description": "Comparisons and competitors: one sentence on what counts as an option here, and what does not. Options replace one another (one is recommended in the end), so never several layers or parts at once. Also not what plainly misses a must-have (a hosted service, when it must run here). Names that do not fit are dropped by it."},
         "must_haves": {"type": "array", "items": TEXT, "description": "Comparisons: what every option must meet, from the person's words. The one that rules out most comes first: who misses it is not looked at further."},
         "criteria": {"type": "array", "items": CRITERION, "description": "Comparisons: what the options are compared by."}, "assumptions": STRINGS},
        [],
        {"title": "Can a job be delivered twice?", "questions": [{"text": "Where does our code send a job?", "aspect": "entry", "done_when": "We know the file and the function", "needs": ["the function that sends a job"], "serves": "send the same job twice"}],
         "sources": [{"kind": "code", "why": "the queue is in this repository"}]}),
    # ------------------------------------------------------------------------------------------ investigating
    "research.search": _op(
        LOOKS, "Search the web: the five best results, which are places to look, never evidence. For more, search in other words. At least three words, made from what you need to know.",
        {"query": TEXT, "need": {"type": "string", "description": "What it is for: N1, M1 or a criterion."}, "limit": {"type": "integer", "minimum": 1, "maximum": 20}, "filters": {"type": "object", "additionalProperties": False, "properties": {
            "language": {"type": "string"}, "categories": {"type": ["string", "array"]}, "time_range": {"enum": ["day", "month", "year"]}, "pageno": {"type": ["integer", "string"]}}}},
        ["query"], {"query": "job queue at least once delivery duplicates", "need": "N1"}),
    "research.open": _op(LOOKS, "Read a public web page: a search result, the page of an option, or or, for an option you check, a further page of it. Dridh saves it and says how far its site can be trusted. github: a repository's facts.",
                         {"url": {"type": "string", "pattern": "^https?://[^/\\s]+"}, "github": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"},
                          "result": {"type": "string", "pattern": "^D-[0-9]{3,}#[0-9]+$", "description": "A result of a search, instead of url: D-001#3 is its third."},
                          "found_in": {"type": "string", "pattern": "^D-[0-9]{3,}$"}, "find": {"type": "string", "description": "Show the places that have these words."}},
                         [], {"result": "D-001#3", "find": "at least once"}),
    "research.official": _op(LOOKS, "Find a product's official places by a second source (Wikidata, its package registry), so its own pages count as first-hand.",
                             {"product": TEXT, "package": {"type": "string", "pattern": "^(npm|pypi|maven|cargo|go|nuget)/.+$"}}, ["product"], {"product": "Example Queue", "package": "npm/example-queue"}),
    "research.owner": _op(LOOKS, "Record who is behind a site, from its own legal, about or imprint page.",
                          {"source": EVIDENCE, "words": TEXT, "owner": {**TEXT, "description": "The owner's name as it stands in the words."}}, ["source", "words", "owner"],
                          {"source": "EV-007", "words": "This site is operated by Example Labs GmbH", "owner": "Example Labs GmbH"}),
    "research.code": _op(LOOKS, "Save lines of code you will quote.",
                         {"path": TEXT, "lines": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2, "maxItems": 2}, "repository": {"type": "string"}},
                         ["path"], {"path": "orders/queue.py", "lines": [1, 40]}),
    "research.code.calls": _op(LOOKS, "Save a function and who calls it, or what it calls.",
                               {"symbol": TEXT, "direction": {"enum": ["callers", "callees", "both"]}, "depth": {"type": "integer", "minimum": 1, "maximum": 4}, "repository": {"type": "string"}},
                               ["symbol"], {"symbol": "deliver", "direction": "callers", "depth": 2}),
    "research.code.history": _op(LOOKS, "Find and save commits by file, message or a changed string; without any of them, the latest ones.",
                                 {"path": {"type": "string"}, "text": {"type": "string"}, "change": {"type": "string"}, "limit": {"type": "integer", "minimum": 1, "maximum": 50},
                                  "repository": {"type": "string"}}, [], {"path": "orders/queue.py", "limit": 10}),
    "research.finding": _op(
        LOOKS, "Write one row of the evidence table, at once when you find it. Dridh refuses a claim whose words are not in the source.",
        {"claim": {**TEXT, "description": "One plain sentence: what is so."}, "proves": {**TEXT, "description": "What follows from it for the question."},
         "about": {"enum": list(ABOUT), "description": "product: what something does or costs; quality: how good it is; opinion: what users think; code; rule: a law or standard; market: a figure."},
         "classification": {"enum": ["VERIFIED", "CORROBORATED", "INFERRED", "CONTESTED", "UNVERIFIED"],
                            "description": "VERIFIED: a source says it. CORROBORATED: two independent ones do. INFERRED: your conclusion. CONTESTED: sources disagree. UNVERIFIED: not enough."},
         "quotes": QUOTES, "claim_kind": {"enum": ["BEHAVIOUR", "INTENT", "FACT", "ABSENCE"]}, "notes": {"type": "string"}, "reasoning": {"type": "string", "description": "INFERRED: how it follows."},
         "why_unverified": {"type": "string"}, "contradiction_id": {"type": "string", "pattern": "^C-[0-9]{3,}$"}, "limitations": STRINGS, "assumptions": STRINGS,
         "need": {"type": "string", "description": "What of the question it answers: N1, N2 ...; for a must-have M1; for a detail the criterion."},
         "option": {"type": "string", "description": "In a comparison: the option it is about."},
         "question": {**QUESTION, "description": "Only in a multi-question document-level fix run: which question this finding belongs to."},
         "contradicts": {"type": "boolean", "description": "true when it speaks against what is recorded; that is always taken."},
         "numbers": {"type": "array", "items": NUMBER, "description": "Every quantity in the claim."}, "scope": {"type": "string", "description": "ABSENCE: where was searched."}},
        ["claim", "proves", "about", "classification"],
        {"claim": "The queue delivers a job at least once.", "proves": "Duplicates are possible by design", "about": "product", "classification": "VERIFIED",
         "quotes": [{"source": "EV-003", "words": "Jobs are delivered at least once."}]}),
    "research.withdraw": _op(LOOKS, "Take a finding back, with the reason.", {"finding": FINDING, "reason": TEXT}, ["finding", "reason"], {"finding": "Q1-F2", "reason": "The page is about an old version"}),
    "research.disagree": _op(LOOKS, "Sources disagree: record both sides with their words, then a CONTESTED finding, and look for what settles it.",
                             {"description": TEXT, "sides": {"type": "array", "minItems": 2, "items": {**QUOTES, "minItems": 1}}}, ["description", "sides"],
                             {"description": "One page says once, the other at least once", "sides": [[{"source": "EV-001", "words": "exactly once"}], [{"source": "EV-003", "words": "at least once"}]]}),
    "research.wrong": _op(LOOKS, "A source was proved wrong by a better one: its site's record goes down.",
                          {"source": EVIDENCE, "by": FINDING, "why": TEXT}, ["source", "by", "why"], {"source": "EV-001", "by": "Q1-F3", "why": "The owner's documentation says the opposite"}),
    "research.note": _op(LOOKS, "Keep a lead to check next, a place where you looked and found nothing, or a remark.",
                         {"kind": {"enum": ["lead", "dead_end", "remark"]}, "text": TEXT, "source": {"type": "string", "pattern": "^(EV|D)-[0-9]{3,}$"},
                          "question": {**QUESTION, "description": "Only in a multi-question document-level fix run: which question this note belongs to."}}, ["kind", "text"],
                         {"kind": "dead_end", "text": "The changelog says nothing about duplicates"}),
    "research.tip": _op(LOOKS, "Tell the Investigator of another question about a page that may answer it.", {"question": QUESTION, "source": EVIDENCE, "words": TEXT},
                        ["question", "source", "words"], {"question": "Q3", "source": "EV-003", "words": "Each job has an id that can be checked"}),
    "research.question": _op(LOOKS, "Add a question that has to be answered too. The person is not asked again.",
                             {"text": TEXT, "done_when": TEXT, "serves": {**TEXT, "description": "The person's own words it answers to, copied exactly."}, "aspect": {"type": "string"}, "kind": {"enum": list(KINDS)},
                              "after": {"type": "array", "items": QUESTION}, "needs": {"type": "array", "maxItems": 8, "items": TEXT}}, ["text", "done_when", "serves"],
                             {"text": "Does the retry use the same id?", "done_when": "We know from the code", "serves": "send the same job twice"}),
    "research.candidate": _op((*LOOKS, *REVIEWS), "Add an option (or a competitor) that you found: something that does what the person asks for, not every name on a page. There is no limit.",
                              {"name": TEXT, "url": {"type": "string"}, "line": {"type": "string", "description": "What it is and does, in one line: with many options, the best are chosen by this line."}, "found_in": {"type": "string", "description": "Where you saw it: the search (D-002) or the page (EV-007). At most five from one place."}}, ["name"],
                              {"name": "Example Queue", "url": "https://example.com", "line": "A hosted job queue", "found_in": "D-002"}),
    "research.sort": _op(REVIEWS, "Sort many options by name and description, so that only the best are looked into. Without anything: the next page of them.",
                         {"marks": {"type": "object", "additionalProperties": {"type": "integer", "minimum": 0, "maximum": 10},
                                    "description": "Number of the option to how well it fits: 0 is something else altogether, 10 fits best."},
                          "best": {"type": "array", "items": {"type": "integer", "minimum": 1}, "description": "When all are marked: the numbers of the best, best first."}}, [],
                         {"marks": {"1": 8, "2": 0}}),
    "research.decide": _op(LOOKS, "An option meets a must-have, is out because it misses one, or is on the short list, with the reason and the finding that proves it. Who is out is not looked at further.",
                           {"name": TEXT, "stage": {"enum": ["meets", "out", "in", "short"]}, "meets": {"type": "string", "pattern": "^M[0-9]+$", "description": "With stage meets: the must-have it meets, in the order of the plan."}, "why": TEXT, "finding": FINDING,
                            "misses": {"type": "string", "pattern": "^M[0-9]+$", "description": "When it is out: the must-have it misses (M1, M2, ...)."}}, ["name", "stage", "why", "finding"],
                           {"name": "Example Queue", "stage": "out", "why": "It cannot run in our own data centre", "finding": "Q2-F1", "misses": "M1"}),
    "research.cell": _op(LOOKS, "One cell of the comparison: a value with the finding that proves it, or why there is none.",
                         {"option": TEXT, "criterion": {**TEXT, "description": "A criterion of the plan, or since, maintainers or users: how established the option is, in a few words."}, "value": {"type": ["string", "number"]}, "unit": {"type": "string"}, "finding": FINDING, "calculation": CAL, "why": {"type": "string"}},
                         ["option", "criterion"], {"option": "Example Queue", "criterion": "cost", "value": "1200", "unit": "USD", "finding": "Q3-F2"}),
    "research.calculate": _op(LOOKS, "Dridh computes a number from inputs and a formula; never supply the result.",
                              {"metric": TEXT, "formula": TEXT, "unit": TEXT, "inputs": {"type": "array", "minItems": 1, "items": CALC_INPUT}, "assumptions": STRINGS},
                              ["metric", "formula", "unit", "inputs"],
                              {"metric": "Cost over 3 years", "formula": "months * price", "unit": "USD",
                               "inputs": [{"name": "months", "value": "36", "unit": "month", "assumption": True, "rationale": "three years"}, {"name": "price", "value": "40", "unit": "USD/month", "finding": "Q3-F1"}]}),
    "research.done": _op(
        LOOKS, "Your question is answered, or there is nowhere new to look: say the answer so far and what is missing. This ends your try.",
        {"answer": {**TEXT, "description": "The answer so far, in one to three plain sentences; or that there is none."}, "missing": {"type": "string"},
         "waits_for": {"enum": ["search", "browser"], "description": "Only when this service does not work and you cannot go on without it: the question waits and this is not a try."}},
        ["answer"], {"answer": "Yes. A retry sends the job again and nothing remembers the first time.", "missing": ""}),
    # ------------------------------------------------------------------------------------------ what charts are drawn from
    "research.tag": _op(LOOKS, "Say what a finding is about, so the report can group and draw it.",
                        {"finding": FINDING, "tags": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["kind", "value"], "properties": {
                            "kind": {"enum": list(FINDING_TAG_KINDS)}, "value": TEXT}}}}, ["finding", "tags"], {"finding": "Q1-F2", "tags": [{"kind": "component", "value": "worker"}]}),
    "research.link": _op(LOOKS, "Relate two findings (draws the chain of causes).", {"from": FINDING, "to": FINDING, "relation": {"enum": list(FINDING_RELATIONS)}},
                         ["from", "to", "relation"], {"from": "Q1-F1", "to": "Q1-F2", "relation": "causes"}),
    "research.estimate": _op(
        LOOKS, "One estimate with named scenarios (low, mid, high), each a calculation in the same unit; supersede an older one.",
        {"estimate": {"type": "object", "required": ["metric", "unit", "scenarios"], "properties": {
            "metric": TEXT, "unit": TEXT, "scenarios": {"type": "object", "properties": {
                "low": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}, "mid": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"},
                "high": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}}},
            "supersedes": {"type": "string", "pattern": "^EST-[0-9]{3,}$"}, "reason": {"type": "string"},
            "parts": {"type": "object", "description": "What the mid value is made of: part name → CAL-NNN in the same unit (stacked cost).",
                      "additionalProperties": CAL},
            "years": {"type": "array", "description": "The value per year (cumulative cost line).",
                      "items": {"type": "object", "required": ["label", "calculation"], "properties": {"label": TEXT, "calculation": CAL}}}}}},
        ["estimate"],
        {"estimate": {"metric": "Three-year cost, build", "unit": "USD",
                                              "scenarios": {"low": "CAL-004", "mid": "CAL-005", "high": "CAL-006"}}}),
    "research.phases": _op(
        LOOKS, "The phases of a plan or roadmap, with dates or days and what each follows: a Gantt chart and a dependency diagram. "
        "Phases a source states cite their findings; phases the research proposes set proposal: true.",
        {"phases": {"type": "object", "required": ["phases"], "properties": {
            "title": {"type": "string"}, "proposal": {"type": "boolean"},
            "phases": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["name"], "properties": {
                "id": {"type": "string"}, "name": TEXT, "start": DATE, "end": DATE, "days": {"type": "integer", "minimum": 1},
                "after": {"type": "array", "items": {"type": "string"}}, "findings": FINDINGS}}}}}},
        ["phases"],
        {"phases": {"title": "Rollout", "proposal": True, "phases": [
            {"id": "P1", "name": "Pilot", "days": 20}, {"id": "P2", "name": "Rollout", "days": 40, "after": ["P1"]}]}}),
    "research.events": _op(
        LOOKS, "Dated events for a timeline; each cites a finding whose claim states the year.",
        {"events": {"type": "object", "required": ["events"], "properties": {
            "title": {"type": "string"},
            "events": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["date", "text", "findings"], "properties": {
                "date": {"type": "string", "pattern": "^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?$"}, "text": TEXT, "findings": FINDINGS}}}}}},
        ["events"],
        {"events": {"events": [{"date": "2024-03", "text": "Version 2 released", "findings": ["Q1-F2"]},
                                                       {"date": "2025-01", "text": "Version 1 retired", "findings": ["Q1-F5"]}]}}),
    "research.positions": _op(
        LOOKS, "Place items on two named axes (0 to 1), each placement citing its findings: a quadrant chart.",
        {"positions": {"type": "object", "required": ["x", "y", "items"], "properties": {
            "title": {"type": "string"}, "x": AXIS, "y": AXIS,
            "quadrants": {"type": "array", "maxItems": 4, "items": {"type": "string"},
                          "description": "Labels for the top right, top left, bottom left and bottom right quadrants."},
            "items": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["name", "x", "y", "findings"], "properties": {
                "name": TEXT, "x": {"type": "number", "minimum": 0, "maximum": 1}, "y": {"type": "number", "minimum": 0, "maximum": 1},
                "findings": FINDINGS}}}}}},
        ["positions"],
        {"positions": {"x": {"name": "Effort", "low": "little", "high": "a lot"},
                                               "y": {"name": "Impact", "low": "small", "high": "large"},
                                               "items": [{"name": "Option A", "x": 0.2, "y": 0.8, "findings": ["Q1-F1"]},
                                                         {"name": "Option B", "x": 0.7, "y": 0.4, "findings": ["Q1-F3"]}]}}),
    "research.walkthrough": _op(
        LOOKS, "Who calls whom, step by step, each step citing its findings: a sequence diagram.",
        {"walkthrough": {"type": "object", "required": ["steps"], "properties": {
            "title": {"type": "string"},
            "steps": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["from", "to", "text", "findings"], "properties": {
                "from": TEXT, "to": TEXT, "text": TEXT, "findings": FINDINGS}}}}}},
        ["walkthrough"],
        {"walkthrough": {"steps": [
            {"from": "Webhook", "to": "refund()", "text": "posts the refund", "findings": ["Q1-F2"]},
            {"from": "Queue worker", "to": "refund()", "text": "retries on timeout", "findings": ["Q1-F4"]}]}}),
    # ------------------------------------------------------------------------------------------ reviewing and writing
    "research.review": _op(
        REVIEWS, "Your verdict on a question: for every claim whether its words prove it, what has to be solved, and what would prove the answer wrong.",
        {"claims": {"type": "array", "items": {"type": "object", "required": ["finding", "proven", "why"], "additionalProperties": False, "properties": {
            "finding": FINDING, "proven": {"type": "boolean"}, "why": {**TEXT, "description": "From the words on the page."}}}},
         "concerns": {"type": "array", "items": CONCERN}, "against": {"type": ["string", "array"], "maxItems": 3, "items": {"type": "object", "required": ["question", "what"], "properties": {"question": QUESTION, "what": TEXT}},
                     "description": "Only when you review the whole: the one to three facts the answer rests on, each with the one thing that, if found, would prove it wrong. An Investigator looks for it."},
         "questions": {"type": "array", "items": {"type": "object", "required": ["text", "done_when", "serves"], "properties": PLANNED["properties"]},
                       "description": "Questions nobody asked but that the person's question needs."}},
        [], {"claims": [{"finding": "Q1-F1", "proven": True, "why": "The line sends the job again without looking"}], "concerns": []}),
    "research.second": _op(REVIEWS, "Your second opinion on the claims you were given: how likely the words prove each.",
                           {"answers": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["finding", "probability"], "additionalProperties": False, "properties": {
                               "finding": FINDING, "probability": {"type": "number", "minimum": 0, "maximum": 1}}}}}, ["answers"], {"answers": [{"finding": "Q1-F1", "probability": 0.95}]}),
    "research.report.read": _op(REVIEWS, "The report as the person will read it.", {}, [], {}),
    "research.report.review": _op(
        REVIEWS, "What a newcomer understands from the report alone, and what has to change in it.",
        {"understood": {"type": "object", "required": ["asked", "why", "found", "do"], "properties": {k: TEXT for k in ("asked", "why", "found", "do")},
                        "description": "In your own words, from the report alone; \"not clear\" when it does not say."}, "concerns": {"type": "array", "items": CONCERN},
         "asked": {"type": "array", "items": {"type": "object", "required": ["part", "done"], "properties": {"part": TEXT, "done": {"type": "boolean"}, "missing": {"type": "string"}}},
                   "description": "Only when there is asked_of_the_report: for each part whether the report has it or keeps to it; missing says what is not there."}},
        ["understood"], {"understood": {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id first"}, "concerns": []}),
    "research.report.context": _op(WRITES, "What the report is written from: the rules and the shape; with page, that page of the records.",
                                   {"page": {"type": "integer", "minimum": 1}}, [], {"page": 1}),
    "research.report.write": _op(
        WRITES, "The report's text; Dridh checks it against the records and puts the report together.",
        {"synthesis": {"type": "object",
                                              "required": ["title", "answer", "questions", "actions"], "properties": {
            "title": TEXT,
            "answer": {"type": "object", "required": ["text", "sure", "why_sure"], "properties": {
                "text": TEXT, "sure": {"enum": ["high", "medium", "low"]}, "why_sure": TEXT, "would_change": {"type": "string"}}},
            "actions": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["text"], "properties": {
                "text": TEXT, "who": {"type": "string"}, "when": {"type": "string"}}}},
            "key_numbers": {"type": "array", "items": {"type": "object", "required": ["label", "value", "ref"], "properties": {
                "label": TEXT, "value": {"type": ["string", "number"]}, "unit": {"type": "string"},
                "ref": {"type": "string", "pattern": "^(Q[0-9]+-F|CAL-|EST-)[0-9]+$"},
                "metric": {"type": "string", "description": "The recorded metric, when the record has one."}}}},
            "parts": {"type": "object", "additionalProperties": True, "description": "By part id: {paragraphs: [...]} for the parts written_by agent; for any "
                                                       "part with nothing to show, {state: not_applicable|not_available, why}; a "
                                                       "part only partly covered adds state: partial and why."},
            "options": {"type": "array", "items": {"type": "object", "required": ["id", "verdict", "facts"], "properties": {
                "id": {"type": "string"}, "verdict": {"enum": ["fits", "fits_with_conditions", "does_not_fit", "unknown"]},
                "facts": {"type": "string"}}}},
            "risks": {"type": "array", "items": {"type": "object", "required": ["text"], "properties": {
                "text": TEXT, "likelihood": {"enum": ["low", "medium", "high"]}, "reduce": {"type": "string"}}}},
            "questions": {"type": "array", "items": {"type": "object", "required": ["question", "text"], "properties": {"question": QUESTION, "text": TEXT}}},
            "asked": {"type": "array", "items": {"type": "object", "required": ["part", "text"], "properties": {"part": TEXT, "text": TEXT}},
                      "description": "Only when there is asked_of_the_report: one entry for each content, with everything the person's words ask for."},
            "together": {"type": "object", "required": ["text"], "properties": {"text": TEXT, "disagree": {"type": "string"}}},
            "words": {"type": "array", "items": {"type": "object", "required": ["word", "means"], "properties": {"word": TEXT, "means": TEXT}}},
            "open_points": {"type": "array", "items": {"type": "object", "required": ["text", "why"], "properties": {
                "question": QUESTION, "text": TEXT, "why": TEXT, "who": {"type": "string"}}}}}}},
        ["synthesis"],
        {"synthesis": {"title": "Can a job be delivered twice?",
                       "answer": {"text": "Yes: a retry sends the job again [Q1-F1].", "sure": "high", "why_sure": "The code shows it directly [Q1-F1]."},
                       "questions": [{"question": "Q1", "text": "The retry sends the job again and nothing checks it [Q1-F1]."}],
                       "actions": [{"text": "Check the job's id before sending it."}]}}),
}

RESEARCH_OPERATIONS = frozenset(OPERATIONS)
ALLOWED: dict[str, frozenset[str]] = {op: frozenset(f"dridh/{name}" for name in spec["who"]) for op, spec in OPERATIONS.items()}
INJECTED = ("person_messages",)  # added by the plugin from OpenCode, never by the model; not part of a schema


# ------------------------------------------------------------------------------------------------- checking


def _type_ok(value: Any, expected: str | list[str]) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    checks = {"string": lambda v: isinstance(v, str), "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool), "boolean": lambda v: isinstance(v, bool),
              "array": lambda v: isinstance(v, list), "object": lambda v: isinstance(v, dict), "null": lambda v: v is None}
    return any(checks[name](value) for name in names)


def without_blanks(payload: Any, schema: dict[str, Any]) -> Any:
    """Models fill lists they do not need with an item that says nothing. In an optional list that is no mistake: it is left out."""
    if not isinstance(payload, dict):
        return payload
    out = {}
    for name, value in payload.items():
        wanted = schema.get("properties", {}).get(name, {})
        if name not in schema.get("required", []) and isinstance(value, list) and wanted.get("items", {}).get("type") == "object":
            value = [item for item in value if not isinstance(item, dict) or any(v not in ("", None, [], {}) and str(v).strip() for v in item.values())]
        out[name] = value
    return out


def problems(value: Any, schema: dict[str, Any], path: str = "payload") -> list[str]:
    """Every way ``value`` differs from ``schema`` (the subset of JSON Schema used above), each naming its path."""
    import re

    out: list[str] = []
    if "enum" in schema and value not in schema["enum"]:
        return [f"{path}: {json.dumps(value)[:60]} is not one of {', '.join(map(str, schema['enum']))}"]
    if "type" in schema and not _type_ok(value, schema["type"]):
        expected = schema["type"] if isinstance(schema["type"], str) else " or ".join(schema["type"])
        return [f"{path}: expected {expected}, got {type(value).__name__}"]
    if isinstance(value, str):
        if len(value.strip()) < schema.get("minLength", 0):
            out.append(f"{path}: must not be empty")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            hint = schema.get("description") or f"the form {schema['pattern']}"
            out.append(f"{path}: {json.dumps(value)[:60]} is not {hint[0].lower() + hint[1:]}")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            out.append(f"{path}: must be at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            out.append(f"{path}: must be at most {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            out.append(f"{path}: needs at least {schema['minItems']} item{'s' if schema['minItems'] != 1 else ''}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            out.append(f"{path}: has more than {schema['maxItems']} items")
        if "items" in schema:
            for index, item in enumerate(value[:200]):
                out.extend(problems(item, schema["items"], f"{path}[{index}]"))
    if isinstance(value, dict):
        properties = schema.get("properties") or {}
        for name in schema.get("required") or []:
            if name not in value or value[name] is None:
                out.append(f"{path}.{name}: is required")
        if schema.get("additionalProperties") is False:
            for name in value:
                if name not in properties:
                    close = [p for p in properties if p.replace("_", "") == name.replace("_", "").lower() or name in p or p in name]
                    out.append(f"{path}.{name}: is not a field of this operation"
                               + (f" (did you mean {close[0]}?)" if close else f" (fields: {', '.join(properties) or 'none'})"))
        for name, sub in properties.items():
            if name in value and value[name] is not None:
                out.extend(problems(value[name], sub, f"{path}.{name}"))
    return out


def check(operation: str, payload: dict[str, Any]) -> None:
    """Refuse a payload that does not fit the operation's schema, naming every field to change and showing a valid
    example of the whole payload. Fields the plugin adds itself are ignored."""
    spec = OPERATIONS.get(operation)
    if spec is None:
        return
    known = spec["schema"].get("properties", {})
    for name in ("session_id", "question"):  # Dridh knows both from the conversation; said anyway, they are no reason to refuse
        if name not in known:
            payload.pop(name, None)
    found = problems({k: v for k, v in payload.items() if k not in INJECTED}, spec["schema"])
    if found:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{operation}: the payload does not fit ({len(found)} "
                         f"problem{'s' if len(found) != 1 else ''}).", details=tuple(found[:12]),
                         recovery=f"Fix the fields named above. A valid payload looks like: {json.dumps(spec['example'])}")


def tool_schema(agent: str | None = None) -> dict[str, Any]:
    """The dridh_research tool's input schema: the operation, and a payload whose shape depends on it (``anyOf``, one branch per operation with
    fields, each titled with its operation so the model can match them; operations with no fields omit ``payload`` so grammar compilers never see
    an empty ``properties: {}`` branch inside ``anyOf``). With ``agent``, only what that agent may do."""
    mine = {op: spec for op, spec in sorted(OPERATIONS.items()) if agent is None or agent in ALLOWED[op]}
    branches = [{"title": op, "description": spec["summary"], **spec["schema"]} for op, spec in mine.items() if spec["schema"].get("properties")]
    payload_schema: dict[str, Any] = {"description": "The operation's fields. Use the branch titled with your operation; omit payload for operations with no fields."}
    if branches:
        payload_schema["anyOf"] = branches
    else:
        payload_schema["type"] = "object"
    return {"type": "object", "additionalProperties": False, "required": ["operation"], "properties": {
        "operation": {"type": "string", "enum": list(mine), "description": "One research operation."},
        "payload": payload_schema,
    }}


def reference(agent: str | None = None) -> str:
    """One line per operation with its required and optional fields, for the tool's description."""
    lines = []
    for op, spec in sorted(OPERATIONS.items()):
        if agent is not None and agent not in ALLOWED[op]:
            continue
        required = spec["schema"].get("required") or []
        optional = [name for name in spec["schema"]["properties"] if name not in required]
        lines.append(f"{op} {{{', '.join(required)}{(' | ' + ', '.join(optional)) if optional else ''}}}: {spec['summary']}")
    return "\n".join(lines)


def agents() -> list[str]:
    return sorted({agent for allowed in ALLOWED.values() for agent in allowed})


WORKERS = frozenset({"dridh/researcher", "dridh/investigator", "dridh/reviewer", "dridh/reporter"})
CODE_READS = frozenset({"code_reacher.lookup", "code_reacher.symbol", "code_reacher.dependencies", "code_reacher.code_for", "code_reacher.owners", "code_reacher.index_status"})


def refuse_elsewhere(operation: str, agent: str | None) -> None:
    """The agents of research reach nothing but research operations and read-only code lookups, whichever tool they use. Asked for every request, so it
    loads nothing more."""
    if agent in WORKERS and operation not in RESEARCH_OPERATIONS and operation not in CODE_READS and not operation.startswith(("runtime.", "hook.")):
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "This agent can use only research operations.", details=(operation,), recovery="Use the dridh_research tool.")
