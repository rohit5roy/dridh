"""The shape of every research operation's payload, in one place (RESEARCH-GAPS.md item 14).

One schema per operation drives three things, so they cannot drift apart:

* the ``dridh_research`` tool definition the model sees (``tool_schema``, exported to the plugin by build_assets);
* Dridh's own check before an operation runs (``check``): a refusal names the field's path, says what was expected,
  and shows a valid example of the whole payload;
* the dry run (``dry_run: true``) of the strict operations, which checks and computes everything and records nothing.

The schemas are deliberately strict at the top level (an unknown field is refused, which catches a guessed name) and
describe the nested parts the handlers check. The handlers keep their own deeper checks; these schemas never accept
anything a handler would refuse for its shape.
"""

from __future__ import annotations

import json
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research.sessions import SOURCES as _SOURCES

SESSION = {"type": "string", "pattern": "^RS-[0-9]{3,}$", "description": "The research session, RS-NNN."}
EXCERPT_REF = {"type": "string", "pattern": "^EV-[0-9]{3,}(@[0-9]+)?(\\.[0-9]+)?$",
               "description": "Evidence Dridh issued: an excerpt EV-NNN.k (optionally EV-NNN@revision.k)."}
TEXT = {"type": "string", "minLength": 1}
CAL = {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}
DATE = {"type": "string", "pattern": "^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
FINDINGS = {"type": "array", "items": {"type": "string", "pattern": "^F-[0-9]{3,}$"}}
AXIS = {"type": "object", "required": ["name", "low", "high"], "properties": {"name": TEXT, "low": TEXT, "high": TEXT}}
STRINGS = {"type": "array", "items": {"type": "string"}}

NUMBER = {"type": "object", "required": ["value", "unit"], "additionalProperties": False, "properties": {
    "value": {"type": ["string", "number"], "description": "A number or a range such as \"10..20\"."},
    "unit": {"type": "string", "description": "Its unit, for example USD/month, ms, request."},
    "observation": {**EXCERPT_REF, "description": "An excerpt this finding cites that states the number."},
    "calculation": {"type": "string", "pattern": "^CAL-[0-9]{3,}$", "description": "Or a calculation from research.calculate."},
}}

CALC_INPUT = {"type": "object", "required": ["name", "value", "unit"], "properties": {
    "name": {"type": "string", "pattern": "^[a-z_][a-z0-9_]*$", "description": "The name used in the formula."},
    "value": {"type": ["string", "number"]},
    "unit": {"type": "string"},
    "evidence_ref": {**EXCERPT_REF, "description": "The excerpt that states this value."},
    "assumption": {"type": "boolean", "description": "true when the value is assumed; then give a rationale."},
    "rationale": {"type": "string"},
}}

CRITERION = {"type": "object", "required": ["id"], "properties": {
    "id": {"type": "string"},
    "template": {"type": "string", "description": "A ready-made criterion (see research.capabilities)."},
    "kind": {"enum": ["numeric", "categorical"]},
    "direction": {"enum": ["higher", "lower"], "description": "Whether higher or lower is better."},
    "definition": {"type": "string"},
    "evidence": {"type": "string", "description": "What counts as evidence for it."},
    "unit": {"type": "string"},
    "bounds": {"type": "string"},
    "mapping": {"type": "object", "description": "For categorical: each answer to a score from 0 to 1."},
}}


def _op(summary: str, properties: dict[str, Any], required: list[str], example: dict[str, Any], *,
        dry_run: bool = False) -> dict[str, Any]:
    props = dict(properties)
    if dry_run:
        props["dry_run"] = {"type": "boolean", "description": "Check and compute everything, record nothing."}
    return {"summary": summary, "dry_run": dry_run, "example": example,
            "schema": {"type": "object", "properties": props, "required": required, "additionalProperties": False}}


OPERATIONS: dict[str, dict[str, Any]] = {
    "research.capabilities": _op("What research is possible here: kinds, sources, budgets, templates.", {}, [], {}),
    "research.start": _op(
        "Open a session for a question. Only on the person's explicit request.",
        {"question": TEXT, "mode": {"enum": ["codebase", "problem", "build_vs_buy", "comparison", "technology", "feasibility",
                                             "market", "competitive"]},
         "sources": {"type": "array", "items": {"enum": list(_SOURCES)}}, "new": {"type": "boolean"}},
        ["question", "mode"], {"question": "Why do refunds sometimes post twice?", "mode": "problem"}),
    "research.status": _op("Where a session stands; without session_id, every session of this project.",
                           {"session_id": SESSION}, [], {"session_id": "RS-001"}),
    "research.pause": _op("Pause the session because what is left cannot be answered.",
                          {"session_id": SESSION, "unanswered": STRINGS}, ["session_id"],
                          {"session_id": "RS-001", "unanswered": ["Which version introduced the retry?"]}),
    "research.plan": _op(
        "Record the plan (a new revision).",
        {"session_id": SESSION, "plan": {"type": "object", "required": ["questions", "method"], "properties": {
            "questions": {"type": "array", "minItems": 1, "items": TEXT}, "method": TEXT,
            "source_criteria": {"type": "string"}, "exclusions": {"type": ["string", "array"]}}}},
        ["session_id", "plan"],
        {"session_id": "RS-001", "plan": {"questions": ["Where is a refund posted?", "What retries it?"],
                                          "method": "Read the refund path and its callers; check git history."}}),
    "research.brief": _op(
        "Propose the research brief (and later a change of course). The person agrees before any evidence is gathered.",
        {"session_id": SESSION, "brief": {"type": "object",
                                          "required": ["title", "restated", "questions", "sources", "deliverables", "method"],
                                          "properties": {
            "title": {"type": "string", "minLength": 1, "description": "A short title, at most 80 characters."},
            "restated": {**TEXT, "description": "The question as you understand it, in one or two sentences."},
            "questions": {"type": "array", "minItems": 1, "maxItems": 12, "items": TEXT,
                          "description": "The sub-questions; Dridh numbers them Q1, Q2, ..."},
            "scope": {"type": "object", "properties": {"in": STRINGS, "out": STRINGS}},
            "sources": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["kind", "why"], "properties": {
                "kind": {"enum": ["code", "web", "mcp", "browser", "provided"]}, "name": {"type": "string"}, "why": TEXT,
                "page_actions": {"type": "boolean", "description": "Only for kind browser: the pages need a click to show everything "
                                 "(Load more, Show replies), hide behind a cookie notice, or have a search without its own address."}}}},
            "deliverables": {"type": "array", "minItems": 1, "items": TEXT,
                             "description": "What the research will produce: a recommendation, a design, a list of corrections..."},
            "method": TEXT, "assumptions": STRINGS,
            "budget": {"type": "object", "description": "What you expect to use, e.g. {\"max_duration_minutes\": 30}."},
            "clarifications": {"type": "array", "maxItems": 3, "items": {"type": "object"},
                               "description": "Questions you asked the person and their answers."}}}},
        ["session_id", "brief"],
        {"session_id": "RS-001", "brief": {
            "title": "Why refunds post twice", "restated": "Find why some refunds are posted twice and how to stop it.",
            "questions": ["Where is a refund posted?", "What can retry it?", "How do we stop duplicates?"],
            "scope": {"in": ["the refund code and its callers"], "out": ["chargebacks"]},
            "sources": [{"kind": "code", "why": "the refund path is in this repository"}],
            "deliverables": ["the cause, with the code", "a fix"], "method": "Read the refund path, its callers and its history."}}),
    "research.checkpoint": _op(
        "A progress note at a checkpoint (each sub-question answered, half the budget): found so far, what is left.",
        {"session_id": SESSION, "found": TEXT, "left": TEXT, "proposal": {"type": "string"},
         "question": {"type": "string", "pattern": "^Q[0-9]+$"}},
        ["session_id", "found", "left"],
        {"session_id": "RS-001", "found": "Refunds are retried by the queue worker without a key (F-002).",
         "left": "How to stop duplicates (Q3).", "question": "Q2"}),
    "research.excerpt": _op(
        "Quote sentences, word for word, from an MCP or browser capture Dridh made of a tool's result, so findings can cite them.",
        {"session_id": SESSION, "evidence_id": EXCERPT_REF, "excerpts": {"type": "array", "minItems": 1, "items": TEXT}},
        ["session_id", "evidence_id", "excerpts"],
        {"session_id": "RS-001", "evidence_id": "EV-014", "excerpts": ["Agents can drive the browser through the WebDriver BiDi protocol."]}),
    "research.finding.tag": _op(
        "Say what a finding is about, so the report can group it: an option, a criterion, a component, a step, a theme.",
        {"session_id": SESSION, "finding_id": {"type": "string", "pattern": "^F-[0-9]{3,}$"},
         "tags": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["kind", "value"], "properties": {
             "kind": {"enum": ["option", "criterion", "component", "step", "theme"]}, "value": TEXT}}}},
        ["session_id", "finding_id", "tags"],
        {"session_id": "RS-001", "finding_id": "F-002", "tags": [{"kind": "component", "value": "refund worker"}]}),
    "research.finding.link": _op(
        "Relate two findings: one causes, contradicts, supports or supersedes the other (draws the cause chain).",
        {"session_id": SESSION, "from": {"type": "string", "pattern": "^F-[0-9]{3,}$"}, "to": {"type": "string", "pattern": "^F-[0-9]{3,}$"},
         "relation": {"enum": ["causes", "contradicts", "supports", "supersedes"]}},
        ["session_id", "from", "to", "relation"], {"session_id": "RS-001", "from": "F-002", "to": "F-003", "relation": "causes"}),
    "research.estimate": _op(
        "One estimate with named scenarios (low, mid, high), each a calculation in the same unit; supersede an older one.",
        {"session_id": SESSION, "estimate": {"type": "object", "required": ["metric", "unit", "scenarios"], "properties": {
            "metric": TEXT, "unit": TEXT, "scenarios": {"type": "object", "properties": {
                "low": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}, "mid": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"},
                "high": {"type": "string", "pattern": "^CAL-[0-9]{3,}$"}}},
            "supersedes": {"type": "string", "pattern": "^EST-[0-9]{3,}$"}, "reason": {"type": "string"},
            "parts": {"type": "object", "description": "What the mid value is made of: part name → CAL-NNN in the same unit (stacked cost).",
                      "additionalProperties": CAL},
            "years": {"type": "array", "description": "The value per year (cumulative cost line).",
                      "items": {"type": "object", "required": ["label", "calculation"], "properties": {"label": TEXT, "calculation": CAL}}}}}},
        ["session_id", "estimate"],
        {"session_id": "RS-001", "estimate": {"metric": "Three-year cost, build", "unit": "USD",
                                              "scenarios": {"low": "CAL-004", "mid": "CAL-005", "high": "CAL-006"}}}),
    "research.phases": _op(
        "The phases of a plan or roadmap, with dates or days and what each follows: a Gantt chart and a dependency diagram. "
        "Phases a source states cite their findings; phases the research proposes set proposal: true.",
        {"session_id": SESSION, "phases": {"type": "object", "required": ["phases"], "properties": {
            "title": {"type": "string"}, "proposal": {"type": "boolean"},
            "phases": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["name"], "properties": {
                "id": {"type": "string"}, "name": TEXT, "start": DATE, "end": DATE, "days": {"type": "integer", "minimum": 1},
                "after": {"type": "array", "items": {"type": "string"}}, "findings": FINDINGS}}}}}},
        ["session_id", "phases"],
        {"session_id": "RS-001", "phases": {"title": "Rollout", "proposal": True, "phases": [
            {"id": "P1", "name": "Pilot", "days": 20}, {"id": "P2", "name": "Rollout", "days": 40, "after": ["P1"]}]}}),
    "research.events": _op(
        "Dated events for a timeline; each cites a finding whose claim states the year.",
        {"session_id": SESSION, "events": {"type": "object", "required": ["events"], "properties": {
            "title": {"type": "string"},
            "events": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["date", "text", "findings"], "properties": {
                "date": {"type": "string", "pattern": "^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?$"}, "text": TEXT, "findings": FINDINGS}}}}}},
        ["session_id", "events"],
        {"session_id": "RS-001", "events": {"events": [{"date": "2024-03", "text": "Version 2 released", "findings": ["F-002"]},
                                                       {"date": "2025-01", "text": "Version 1 retired", "findings": ["F-005"]}]}}),
    "research.positions": _op(
        "Place items on two named axes (0 to 1), each placement citing its findings: a quadrant chart.",
        {"session_id": SESSION, "positions": {"type": "object", "required": ["x", "y", "items"], "properties": {
            "title": {"type": "string"}, "x": AXIS, "y": AXIS,
            "quadrants": {"type": "array", "maxItems": 4, "items": {"type": "string"},
                          "description": "Labels for the top right, top left, bottom left and bottom right quadrants."},
            "items": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["name", "x", "y", "findings"], "properties": {
                "name": TEXT, "x": {"type": "number", "minimum": 0, "maximum": 1}, "y": {"type": "number", "minimum": 0, "maximum": 1},
                "findings": FINDINGS}}}}}},
        ["session_id", "positions"],
        {"session_id": "RS-001", "positions": {"x": {"name": "Effort", "low": "little", "high": "a lot"},
                                               "y": {"name": "Impact", "low": "small", "high": "large"},
                                               "items": [{"name": "Option A", "x": 0.2, "y": 0.8, "findings": ["F-001"]},
                                                         {"name": "Option B", "x": 0.7, "y": 0.4, "findings": ["F-003"]}]}}),
    "research.walkthrough": _op(
        "Who calls whom, step by step, each step citing its findings: a sequence diagram.",
        {"session_id": SESSION, "walkthrough": {"type": "object", "required": ["steps"], "properties": {
            "title": {"type": "string"},
            "steps": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["from", "to", "text", "findings"], "properties": {
                "from": TEXT, "to": TEXT, "text": TEXT, "findings": FINDINGS}}}}}},
        ["session_id", "walkthrough"],
        {"session_id": "RS-001", "walkthrough": {"steps": [
            {"from": "Webhook", "to": "refund()", "text": "posts the refund", "findings": ["F-002"]},
            {"from": "Queue worker", "to": "refund()", "text": "retries on timeout", "findings": ["F-004"]}]}}),
    "research.source.tier": _op(
        "Say what kind of source a capture is, so the report groups sources: the owner's own documentation, a standard, "
        "third-party data, a community forum, code, or a person.",
        {"session_id": SESSION, "evidence_id": EXCERPT_REF,
         "tier": {"enum": ["owner", "standard", "third_party", "community", "code", "person"]}},
        ["session_id", "evidence_id", "tier"], {"session_id": "RS-001", "evidence_id": "EV-012", "tier": "owner"}),
    "research.report.context": _op(
        "The report agent's input. Without a page: the dossier's table of contents, the parts its kind needs and the rules. "
        "With page N (1 to pages): that page of the dossier at its latest revision. Read every page before writing.",
        {"session_id": SESSION, "page": {"type": "integer", "minimum": 1, "description": "A page of the dossier, from the table of contents."}},
        ["session_id"], {"session_id": "RS-001", "page": 1}),
    "research.report.write": _op(
        "The report agent's synthesis; Dridh checks it against the dossier revision and composes the report.",
        {"session_id": SESSION, "synthesis": {"type": "object",
                                              "required": ["dossier_revision", "title", "answer", "actions"], "properties": {
            "dossier_revision": {"type": "integer", "minimum": 1}, "title": TEXT,
            "answer": {"type": "object", "required": ["text", "sure", "why_sure"], "properties": {
                "text": TEXT, "sure": {"enum": ["high", "medium", "low"]}, "why_sure": TEXT, "would_change": {"type": "string"}}},
            "actions": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["text"], "properties": {
                "text": TEXT, "who": {"type": "string"}, "when": {"type": "string"}}}},
            "key_numbers": {"type": "array", "items": {"type": "object", "required": ["label", "value", "ref"], "properties": {
                "label": TEXT, "value": {"type": ["string", "number"]}, "unit": {"type": "string"},
                "ref": {"type": "string", "pattern": "^(F|CAL|EST)-[0-9]{3,}$"},
                "metric": {"type": "string", "description": "The recorded metric, when the record has one."}}}},
            "parts": {"type": "object", "description": "By part id: {paragraphs: [...]} for the parts written_by agent; for any "
                                                       "part with nothing to show, {state: not_applicable|not_available, why}; a "
                                                       "part only partly covered adds state: partial and why."},
            "options": {"type": "array", "items": {"type": "object", "required": ["id", "verdict", "facts"], "properties": {
                "id": {"type": "string"}, "verdict": {"enum": ["fits", "fits_with_conditions", "does_not_fit", "unknown"]},
                "facts": {"type": "string"}}}},
            "risks": {"type": "array", "items": {"type": "object", "required": ["text"], "properties": {
                "text": TEXT, "likelihood": {"enum": ["low", "medium", "high"]}, "reduce": {"type": "string"}}}},
            "deliverables": {"type": "array", "items": {"type": "object", "required": ["for", "title", "body"], "properties": {
                "for": {**TEXT, "description": "The promised deliverable's id (D1, D2, ...) from research.report.context, or its full text."},
                "title": TEXT, "body": TEXT, "proposal": {"type": "boolean"}}}},
            "open_points": {"type": "array", "items": {"type": "object", "required": ["text"], "properties": {
                "text": TEXT, "why": {"type": "string"}, "who": {"type": "string"},
                "deliverable": {"type": "string", "pattern": "^D[0-9]+$",
                                "description": "A promised deliverable this open point says could not be produced, and why."},
                "question": {"type": "string", "pattern": "^Q[0-9]+$",
                             "description": "An agreed question this open point is about, when it is not fully answered."}}}},
            "coverage": {"type": "array", "description": "Questions answered less well than the records show: never better.",
                         "items": {"type": "object", "required": ["question", "state"], "properties": {
                             "question": {"type": "string", "pattern": "^Q[0-9]+$"},
                             "state": {"enum": ["partial", "unanswered", "blocked"]},
                             "missing": {"type": "string", "description": "For partial: what is not answered."},
                             "why": {"type": "string", "description": "For unanswered or blocked: why."}}}}}}},
        ["session_id", "synthesis"],
        {"session_id": "RS-001", "synthesis": {
            "dossier_revision": 1, "title": "Why refunds post twice",
            "answer": {"text": "Refunds post twice because the queue worker retries them without an idempotency key [F-002].",
                       "sure": "high", "why_sure": "The code shows it directly [F-002].", "would_change": "A key added upstream."},
            "actions": [{"text": "Send an idempotency key with every refund call.", "who": "payments team"}]}}),
    "research.capture_code": _op(
        "Capture code lines you will cite; each excerpt becomes EV-NNN.k.",
        {"session_id": SESSION, "path": TEXT, "lines": {"type": "array", "items": {"type": "integer", "minimum": 1}, "minItems": 2,
                                                        "maxItems": 2},
         "excerpts": {"type": "array", "minItems": 1, "items": {"type": "array", "items": {"type": "integer", "minimum": 1},
                                                                "minItems": 2, "maxItems": 2}},
         "repository": {"type": "string"}},
        ["session_id", "path", "excerpts"],
        {"session_id": "RS-001", "path": "app/refunds.py", "lines": [10, 40], "excerpts": [[12, 18], [30, 33]]}),
    "research.code.call_paths": _op(
        "Capture a symbol and its callers or callees as evidence.",
        {"session_id": SESSION, "symbol": TEXT, "direction": {"enum": ["callers", "callees", "both"]},
         "depth": {"type": "integer", "minimum": 1, "maximum": 4}, "repository": {"type": "string"}},
        ["session_id", "symbol"], {"session_id": "RS-001", "symbol": "post_refund", "direction": "callers", "depth": 2}),
    "research.git.history": _op(
        "Find commits by file, message text or a changed string, and capture them.",
        {"session_id": SESSION, "path": {"type": "string"}, "text": {"type": "string"}, "change": {"type": "string"},
         "limit": {"type": "integer", "minimum": 1, "maximum": 50}, "repository": {"type": "string"}},
        ["session_id"], {"session_id": "RS-001", "path": "app/refunds.py", "limit": 10}),
    "research.search": _op(
        "Ask the configured search provider; returns a discovery record D-NNN (never citable).",
        {"session_id": SESSION, "query": TEXT, "limit": {"type": "integer", "minimum": 1, "maximum": 20},
         "filters": {"type": "object", "additionalProperties": False, "properties": {
             "language": {"type": "string"}, "categories": {"type": ["string", "array"]},
             "time_range": {"enum": ["day", "month", "year"]}, "safesearch": {"type": ["integer", "string"]},
             "pageno": {"type": ["integer", "string"]}}}},
        ["session_id", "query"], {"session_id": "RS-001", "query": "payment provider idempotency keys refunds"}),
    "research.capture": _op(
        "Capture a web page (excerpts must appear word for word) or a repository's metadata (github).",
        {"session_id": SESSION, "url": {"type": "string", "pattern": "^https?://"}, "excerpts": {"type": "array", "items": TEXT},
         "discovery_id": {"type": "string", "pattern": "^D-[0-9]{3,}$"},
         "github": {"type": "string", "pattern": "^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"}},
        ["session_id"],
        {"session_id": "RS-001", "url": "https://docs.example.com/refunds",
         "excerpts": ["Refunds are idempotent when an idempotency key is sent."], "discovery_id": "D-001"}),
    "research.evidence.get": _op("Read one captured excerpt back.", {"evidence_id": EXCERPT_REF,
                                                                     "revision": {"type": "integer", "minimum": 1}},
                                 ["evidence_id"], {"evidence_id": "EV-003.1"}),
    "research.finding.record": _op(
        "Record one finding, checked on write.",
        {"session_id": SESSION, "claim": TEXT,
         "classification": {"enum": ["VERIFIED", "CORROBORATED", "INFERRED", "CONTESTED", "UNVERIFIED"]},
         "evidence": {"type": "array", "items": EXCERPT_REF},
         "claim_kind": {"enum": ["BEHAVIOUR", "INTENT", "FACT", "ABSENCE"]},
         "support": {"enum": ["DIRECT", "PARTIAL", "INDIRECT", "CONTRADICTORY", "NONE"]},
         "question": {"type": "string", "description": "The brief question it answers, by its ID (Q1, Q2, ...)."},
         "reasoning": {"type": "string"}, "why_unverified": {"type": "string"}, "contradiction_id": {"type": "string"},
         "limitations": STRINGS, "assumptions": STRINGS, "numbers": {"type": "array", "items": NUMBER},
         "scope": {"type": "string", "description": "For ABSENCE: where was searched."}},
        ["session_id", "claim", "classification"],
        {"session_id": "RS-001", "claim": "post_refund retries without an idempotency key.", "classification": "VERIFIED",
         "evidence": ["EV-003.1"], "claim_kind": "BEHAVIOUR", "support": "DIRECT", "question": "Q2"},
        dry_run=True),
    "research.finding.withdraw": _op("Withdraw a finding, with the reason.",
                                     {"session_id": SESSION, "finding_id": {"type": "string", "pattern": "^F-[0-9]{3,}$"},
                                      "reason": TEXT}, ["session_id", "finding_id", "reason"],
                                     {"session_id": "RS-001", "finding_id": "F-002", "reason": "Restated as F-004."}),
    "research.contradiction.record": _op(
        "Record a contradiction: two or more sides, each citing excerpts.",
        {"session_id": SESSION, "description": TEXT,
         "sides": {"type": "array", "minItems": 2, "items": {"type": "array", "minItems": 1, "items": EXCERPT_REF}}},
        ["session_id", "description", "sides"],
        {"session_id": "RS-001", "description": "The README says refunds are idempotent; the code does not send a key.",
         "sides": [["EV-001.1"], ["EV-003.1"]]}),
    "research.calculate": _op(
        "Dridh computes a number from inputs and a formula; never supply the result.",
        {"session_id": SESSION, "record": {"type": "object", "required": ["metric", "formula", "unit", "inputs"], "properties": {
            "metric": TEXT, "formula": TEXT, "unit": TEXT, "inputs": {"type": "array", "minItems": 1, "items": CALC_INPUT},
            "assumptions": STRINGS}}},
        ["session_id", "record"],
        {"session_id": "RS-001", "record": {"metric": "Monthly sending cost", "formula": "volume * price", "unit": "USD/month",
                                            "inputs": [{"name": "volume", "value": "300000", "unit": "kemail/month",
                                                        "assumption": True, "rationale": "Volume given in the question"},
                                                       {"name": "price", "value": "0.10", "unit": "USD/kemail",
                                                        "evidence_ref": "EV-012.1"}]}},
        dry_run=True),
    "research.comparison.define": _op(
        "Propose a comparison (options, criteria, weights summing to 100, assumptions); the person confirms it.",
        {"session_id": SESSION, "comparison": {"type": "object", "required": ["options", "criteria", "weights"], "properties": {
            "options": {"type": "array", "minItems": 2, "items": {"type": "object", "required": ["id"], "properties": {
                "id": {"type": "string"}, "kind": {"type": "string", "description": "build for building in house"},
                "label": {"type": "string"}}}},
            "criteria": {"type": "array", "minItems": 1, "items": CRITERION},
            "weights": {"type": "object", "description": "One weight per criterion id; they sum to 100."},
            "assumptions": {"type": "array", "items": {"type": "object", "required": ["id", "value", "unit", "rationale"]}}}}},
        ["session_id", "comparison"],
        {"session_id": "RS-001", "comparison": {
            "options": [{"id": "build", "kind": "build", "label": "Build in house"}, {"id": "vendor_a", "kind": "buy"}],
            "criteria": [{"id": "cost", "kind": "numeric", "direction": "lower", "unit": "USD", "definition": "Three-year cost",
                          "evidence": "price pages and calculations"}, {"id": "lock_in", "template": "lock_in"}],
            "weights": {"cost": 60, "lock_in": 40}}},
        dry_run=True),
    "research.comparison.map": _op(
        "Fill the evidence map: one cell per option and criterion.",
        {"session_id": SESSION, "cells": {"type": "array", "minItems": 1, "items": {"type": "object",
                                                                                   "required": ["option", "criterion", "state"],
                                                                                   "properties": {
            "option": {"type": "string"}, "criterion": {"type": "string"}, "state": {"enum": ["SUPPORTED", "ASSUMPTION", "MISSING"]},
            "value": {"type": ["string", "number"]}, "unit": {"type": "string"},
            "findings": {"type": "array", "items": {"type": "string", "pattern": "^F-[0-9]{3,}$"}},
            "assumption": {"type": "string"}, "reason": {"type": "string"}}}}},
        ["session_id", "cells"],
        {"session_id": "RS-001", "cells": [{"option": "vendor_a", "criterion": "cost", "state": "SUPPORTED", "value": "50000",
                                            "unit": "USD", "findings": ["F-004"]},
                                           {"option": "build", "criterion": "cost", "state": "MISSING", "reason": "no estimate yet"}]},
        dry_run=True),
    "research.comparison.score": _op("Score the confirmed comparison (Dridh computes it).", {"session_id": SESSION},
                                     ["session_id"], {"session_id": "RS-001"}),
    "research.evidence.view": _op("Evidence of a session, for review.", {"session_id": SESSION}, ["session_id"],
                                  {"session_id": "RS-001"}),
    "research.handoff.link": _op("Link an approved session to a feature.", {"session_id": SESSION, "feature": TEXT},
                                 ["session_id", "feature"], {"session_id": "RS-001", "feature": "refund-retries"}),
    "research.handoff.context": _op("Accepted findings for a feature.", {"feature": TEXT}, ["feature"],
                                    {"feature": "refund-retries"}),
    "research.validate": _op("Check the session mechanically before generating.", {"session_id": SESSION}, ["session_id"],
                             {"session_id": "RS-001"}),
    "research.generate": _op(
        "Generate the dossier from the recorded work and these written sections.",
        {"session_id": SESSION, "sections": {"type": "object", "required": ["brief", "method", "analysis", "conclusions"],
                                             "description": "brief, method, analysis, conclusions, plus the kind's own sections."}},
        ["session_id", "sections"],
        {"session_id": "RS-001", "sections": {"brief": "Refunds post twice because …", "method": "…", "analysis": "…",
                                              "conclusions": ["…"]}}),
    "research.review.respond": _op(
        "Answer Jev's advisory concerns: ADDRESSED or DISAGREE, with a note.",
        {"session_id": SESSION, "review_id": {"type": ["integer", "string"]},
         "responses": {"type": "array", "minItems": 1, "items": {"type": "object", "required": ["key", "response", "note"],
                                                                 "properties": {"key": {"type": "string", "description":
                                                                                        "The concern's key, exactly as the review lists it (F-001.support)."},
                                                                                "response": {"enum": ["ADDRESSED", "DISAGREE"]},
                                                                                "note": TEXT}}}},
        ["session_id", "responses"],
        {"session_id": "RS-001", "responses": [{"key": "F-001.support", "response": "ADDRESSED", "note": "Re-captured the page."}]}),
}

DRY_RUN_OPERATIONS = frozenset(op for op, spec in OPERATIONS.items() if spec["dry_run"])
INJECTED = ("observation", "caller_model")  # added by the plugin from OpenCode, never by the model; not part of a schema


# ------------------------------------------------------------------------------------------------- checking


def _type_ok(value: Any, expected: str | list[str]) -> bool:
    names = expected if isinstance(expected, list) else [expected]
    checks = {"string": lambda v: isinstance(v, str), "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool), "boolean": lambda v: isinstance(v, bool),
              "array": lambda v: isinstance(v, list), "object": lambda v: isinstance(v, dict), "null": lambda v: v is None}
    return any(checks[name](value) for name in names)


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
    found = problems({k: v for k, v in payload.items() if k not in INJECTED}, spec["schema"])
    if found:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{operation}: the payload does not fit ({len(found)} "
                         f"problem{'s' if len(found) != 1 else ''}).", details=tuple(found[:12]),
                         recovery=f"Fix the fields named above. A valid payload looks like: {json.dumps(spec['example'])}")


def tool_schema() -> dict[str, Any]:
    """The dridh_research tool's input schema: the operation, and a payload whose shape depends on it (``anyOf``, one
    branch per operation, each titled with its operation so the model can match them)."""
    return {"type": "object", "additionalProperties": False, "required": ["operation"], "properties": {
        "operation": {"type": "string", "enum": sorted(OPERATIONS), "description": "One research operation."},
        "payload": {"description": "The operation's fields. Use the branch titled with your operation.",
                    "anyOf": [{"title": op, "description": spec["summary"], **spec["schema"]} for op, spec in sorted(OPERATIONS.items())]},
    }}


def reference() -> str:
    """One line per operation with its required and optional fields, for the tool's description and the agent's guide."""
    lines = []
    for op, spec in sorted(OPERATIONS.items()):
        schema = spec["schema"]
        required = schema.get("required") or []
        optional = [name for name in schema["properties"] if name not in required]
        lines.append(f"{op} {{{', '.join(required)}{(' | ' + ', '.join(optional)) if optional else ''}}}: {spec['summary']}")
    return "\n".join(lines)
