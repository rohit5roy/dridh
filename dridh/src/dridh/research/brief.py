"""The research brief (RESEARCH-GAPS.md item 18): what the Researcher will research, agreed by the person before any
evidence is gathered.

* A new session starts in ``BRIEFING`` (unless the project set ``research.brief: auto``). The Researcher records a
  brief with ``research.brief``: the question as it understands it, a short title, the sub-questions (Dridh numbers
  them Q1, Q2, ...), scope, sources, deliverables, method, assumptions and the budget it expects.
* Nothing that gathers or records evidence runs until the person agrees: ``require_open`` refuses it while the session
  is ``BRIEFING`` (sessions.py). The person agrees, asks for changes (with a note the Researcher reads) or cancels, in
  either panel or with ``dridh research agree|change|cancel``. Agreeing is one action, recorded with who and when; it is
  not a confirmation, because it decides nothing irreversible.
* During the research the brief can change: the person asks (``change`` while open) or the Researcher proposes one at
  a checkpoint. Each change is a new revision, shown in both panels; the research continues.
* Each revision also becomes the plan revision the rest of research uses, so findings name a brief question by its ID.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import append_ledger, canonical_json, utc_now

SOURCE_KINDS = ("code", "web", "mcp", "browser", "provided")
MAX_QUESTIONS = 12
ENV_OVERRIDE = "DRIDH_RESEARCH_BRIEF"  # wait | auto: overrides research.brief (automation and tests)


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def mode(workspace: Any) -> str:
    """``wait`` (the person agrees before evidence is gathered; the default) or ``auto``."""
    forced = os.environ.get(ENV_OVERRIDE, "").strip().lower()
    if forced in ("wait", "auto"):
        return forced
    try:
        from dridh.research.sessions import research_config

        return research_config(workspace).brief
    except Exception:  # noqa: BLE001 - an unreadable config keeps the safe default
        return "wait"


def _strings(value: Any, field: str, *, required: bool = False, limit: int = 20) -> list[str]:
    if value is None:
        if required:
            raise _error(f"The brief needs {field}.")
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise _error(f"The brief's {field} is a list of sentences.")
    cleaned = [v.strip() for v in value if v.strip()]
    if required and not cleaned:
        raise _error(f"The brief needs {field}.")
    return cleaned[:limit]


def check(brief: dict[str, Any]) -> dict[str, Any]:
    """The brief in its stored form: every part present and in shape, questions numbered by Dridh."""
    restated = str(brief.get("restated") or "").strip()
    title = str(brief.get("title") or "").strip()
    if not restated:
        raise _error("The brief restates the question in one or two sentences (restated).")
    if not title or len(title) > 80:
        raise _error("The brief has a short title of at most 80 characters (title).")
    raw_questions = brief.get("questions")
    if not isinstance(raw_questions, list) or not raw_questions:
        raise _error("The brief lists the sub-questions it will answer (questions).")
    questions = []
    for item in raw_questions[:MAX_QUESTIONS]:
        text = item.get("text") if isinstance(item, dict) else item
        if not isinstance(text, str) or not text.strip():
            raise _error("Each sub-question is a sentence.")
        text = re.sub(r"^\s*(?:Q\d+\s*[:.)\-]\s*)+", "", text).strip()  # Dridh numbers them; a number written in is dropped
        questions.append({"id": f"Q{len(questions) + 1}", "text": text})
    if len(raw_questions) > MAX_QUESTIONS:
        raise _error(f"A brief has at most {MAX_QUESTIONS} sub-questions; split the research or merge some.")
    sources = []
    for item in brief.get("sources") or []:
        if not isinstance(item, dict) or item.get("kind") not in SOURCE_KINDS or not str(item.get("why") or "").strip():
            raise _error("Each source names its kind and why it is used.", f"kinds: {', '.join(SOURCE_KINDS)}",
                         'for example {"kind": "web", "why": "vendor documentation for pricing"}')
        entry = {"kind": item["kind"], "why": str(item["why"]).strip()}
        if item.get("name"):
            entry["name"] = str(item["name"]).strip()
        if item.get("page_actions") is True:
            if item["kind"] != "browser":
                raise _error("Page actions belong to the browser: page_actions is only for a source of kind browser.")
            entry["page_actions"] = True
        sources.append(entry)
    if not sources:
        raise _error("The brief says where the evidence will come from (sources).")
    scope = brief.get("scope") or {}
    if not isinstance(scope, dict):
        raise _error('The brief\'s scope is {"in": [...], "out": [...]}.')
    budget = brief.get("budget") or {}
    if not isinstance(budget, dict) or not all(isinstance(v, int | float) and v > 0 for v in budget.values()):
        raise _error("The brief's expected budget gives positive numbers (for example {\"max_duration_minutes\": 30}).")
    stored_comparison: dict[str, Any] = {}
    if brief.get("comparison") is not None:  # the options, criteria and suggested weights, proposed with the brief
        from dridh.research import comparison as comparison_module

        stored_comparison = {"comparison": comparison_module._check_definition(brief["comparison"], require_build=False)}
    return {
        **stored_comparison,
        "title": title, "restated": restated, "questions": questions,
        "scope": {"in": _strings(scope.get("in"), "scope.in"), "out": _strings(scope.get("out"), "scope.out")},
        "sources": sources,
        "deliverables": _strings(brief.get("deliverables"), "the deliverables it will produce (deliverables)", required=True),
        "method": str(brief.get("method") or "").strip() or _missing("how it will research (method)"),
        "assumptions": _strings(brief.get("assumptions"), "assumptions"),
        "budget": {str(k): v for k, v in budget.items()},
        "clarifications": [c for c in (brief.get("clarifications") or []) if isinstance(c, dict)][:3],
    }


def _missing(what: str) -> str:
    raise _error(f"The brief needs {what}.")


def current(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The latest brief with its revision, hash and the person's latest decision on it (None before the first)."""
    row = connection.execute("SELECT * FROM research_brief WHERE session_id=? ORDER BY revision DESC LIMIT 1",
                             (session_id,)).fetchone()
    if row is None:
        return None
    decision = connection.execute("SELECT * FROM research_brief_decision WHERE session_id=? ORDER BY id DESC LIMIT 1",
                                  (session_id,)).fetchone()
    return {"revision": row["revision"], "sha256": row["brief_sha256"], "recorded_at": row["recorded_at"],
            **json.loads(row["brief_json"]),
            "decision": None if decision is None else {
                "decision": decision["decision"], "revision": decision["revision"], "note": decision["note"],
                "decided_by": decision["decided_by"], "source": decision["source"], "decided_at": decision["decided_at"]}}


def question_ids(connection: sqlite3.Connection, session_id: str) -> dict[str, str]:
    """ID → text of the current brief's questions (empty before a brief)."""
    brief = current(connection, session_id)
    return {q["id"]: q["text"] for q in (brief or {}).get("questions", [])}


def record(connection: sqlite3.Connection, workspace: Any, session_id: str, brief: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.brief``: a new brief revision. While BRIEFING it waits for the person (or is agreed at once under
    ``research.brief: auto``); while OPEN it is a change of course, shown to the person, and the research continues."""
    from dridh.research import sessions

    row = sessions.get(connection, session_id)
    if row["state"] not in ("BRIEFING", "OPEN"):
        raise _error("The brief can change only before or during the research.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    stored = check(brief)
    if stored.get("comparison"):  # a build-versus-buy brief compares building in house too
        from dridh.research import comparison as comparison_module

        comparison_module._check_definition(stored["comparison"], require_build=row["mode"] == "build_vs_buy")
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_brief WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
    body = canonical_json(stored)
    digest = hashlib.sha256(body.encode()).hexdigest()
    connection.execute("INSERT INTO research_brief (session_id, revision, brief_json, brief_sha256, recorded_by, recorded_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (session_id, revision, body, digest, actor, utc_now()))
    plan = sessions.current_plan(connection, session_id) or {}
    carried = {k: v for k, v in plan.items() if k not in ("revision", "plan_sha256", "questions", "method", "question_ids")}
    sessions.record_plan(connection, session_id, {
        **carried, "questions": [q["text"] for q in stored["questions"]], "question_ids": [q["id"] for q in stored["questions"]],
        "method": stored["method"], "scope": stored["scope"], "sources": stored["sources"],
        "deliverables": stored["deliverables"], "title": stored["title"], "brief_revision": revision,
        **({"comparison": stored["comparison"]} if stored.get("comparison") else {})}, actor)
    sessions._event(connection, session_id, "brief", actor, detail={"revision": revision, "sha256": digest})
    append_ledger(connection, "RESEARCH_BRIEF_RECORDED", actor, {"session_id": session_id, "revision": revision, "sha256": digest})
    result = {"session_id": session_id, "revision": revision, "sha256": digest, "questions": stored["questions"],
              "state": row["state"]}
    never_agreed = connection.execute("SELECT 1 FROM research_brief_decision WHERE session_id=? AND decision='AGREED'",
                                      (session_id,)).fetchone() is None
    if mode(workspace) == "auto" and never_agreed:
        decide(connection, session_id, "AGREED", actor="dridh:auto", source="AUTO", expected_revision=revision,
               note="research.brief: auto")
        result["state"] = "OPEN"
        result["next"] = "The project agrees briefs automatically (research.brief: auto): research can start."
    elif row["state"] == "BRIEFING":
        # one plan, one question: the agents are given no question of their own to put (two gave one plan two answers)
        result["next"] = ("Show the person this brief in the conversation in a few lines and stop. Dridh asks them itself, with a "
                          "form in the chat; nobody asks it again with the question tool. Research starts when they choose it there.")
    else:
        result["next"] = ("The brief changed during the research. Say so in one line, with what changed, and continue; "
                          "the person sees the new revision in the panel and can step in.")
    return result


def decide(connection: sqlite3.Connection, session_id: str, decision: str, *, actor: str, source: str,
           expected_revision: int | None = None, note: str | None = None) -> dict[str, Any]:
    """The person's decision on the latest brief: AGREED (BRIEFING → OPEN), CHANGES_ASKED (the Researcher revises it;
    the session keeps its state) or CANCELLED (the session closes). Bound to the revision the person saw."""
    from dridh.research import sessions

    if decision not in ("AGREED", "CHANGES_ASKED", "CANCELLED"):
        raise _error("Unknown brief decision.", decision)
    row = sessions.get(connection, session_id)
    brief = current(connection, session_id)
    if decision == "CANCELLED" and brief is None:
        sessions.close(connection, session_id, actor)
        return sessions.status(connection, session_id)
    if brief is None:
        raise _error("There is no brief yet: the Researcher has not proposed one.", session_id, code=ErrorCode.INVALID_TRANSITION,
                     recovery="Ask the Researcher in the conversation to propose the research brief.")
    if expected_revision is not None and expected_revision != brief["revision"]:
        raise _error("The brief changed since it was shown: read the new revision first.",
                     f"shown revision {expected_revision}, current revision {brief['revision']}", code=ErrorCode.INVALID_TRANSITION)
    if decision == "AGREED" and row["state"] != "BRIEFING" and not (source == "AUTO" and row["state"] == "OPEN"):
        raise _error("Only a brief waiting for agreement can be agreed.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    if decision == "CHANGES_ASKED" and not (note or "").strip():
        raise _error("Say what to change in the brief.")
    if decision == "CHANGES_ASKED" and row["state"] not in ("BRIEFING", "OPEN", "PAUSED"):
        raise _error("The brief can change only before or during the research.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    connection.execute("INSERT INTO research_brief_decision (session_id, revision, brief_sha256, decision, note, decided_by, "
                       "source, decided_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, brief["revision"], brief["sha256"], decision, (note or "").strip() or None, actor,
                        source, utc_now()))
    append_ledger(connection, "RESEARCH_BRIEF_" + decision, actor,
                  {"session_id": session_id, "revision": brief["revision"], "sha256": brief["sha256"], "source": source})
    if decision == "AGREED":
        confirm_proposed_comparison(connection, session_id, actor)  # one decision: the brief and the comparison proposed with it
    if decision == "AGREED" and row["state"] == "BRIEFING":
        connection.execute("UPDATE research_session SET state='OPEN', updated_at=? WHERE id=?", (utc_now(), session_id))
        sessions._event(connection, session_id, "brief_agreed", actor, from_state="BRIEFING", to_state="OPEN",
                        detail={"revision": brief["revision"]})
    elif decision == "CANCELLED":
        sessions.close(connection, session_id, actor)
    else:
        sessions._event(connection, session_id, "brief_changes_asked", actor, detail={"revision": brief["revision"], "note": note})
    return sessions.status(connection, session_id)


def confirm_proposed_comparison(connection: sqlite3.Connection, session_id: str, actor: str) -> bool:
    """Agreeing a brief that proposes a comparison also confirms that comparison (its options, criteria and weights, as shown
    with the brief), so the person decides once. The confirmation is bound to the plan revision and the comparison's hash,
    and records who agreed: the person, or ``dridh:auto`` when the project set ``research.brief: auto``. A comparison
    defined later, apart from a brief, still needs its own confirmation."""
    from dridh.research import comparison, sessions

    plan = sessions.current_plan(connection, session_id) or {}
    if not plan.get("comparison") or not current(connection, session_id) or not (current(connection, session_id) or {}).get("comparison"):
        return False
    if comparison.confirmation(connection, session_id) is not None:
        return False
    digest = comparison.comparison_hash(plan["comparison"])
    connection.execute("INSERT INTO research_confirmation (session_id, plan_revision, comparison_sha256, confirmed_by, confirmed_at) "
                       "VALUES (?, ?, ?, ?, ?)", (session_id, plan["revision"], digest, actor, utc_now()))
    append_ledger(connection, "RESEARCH_COMPARISON_CONFIRMED", actor,
                  {"session_id": session_id, "plan_revision": plan["revision"], "comparison_sha256": digest, "with": "the brief"})
    return True


def equal_weights(comparison: dict[str, Any]) -> dict[str, str]:
    """100 shared equally between the criteria, to the cent, summing to exactly 100."""
    from decimal import Decimal

    ids = [c["id"] for c in comparison["criteria"]]
    share = (Decimal(100) / len(ids)).quantize(Decimal("0.01"))
    weights = {i: share for i in ids}
    weights[ids[-1]] += Decimal(100) - sum(weights.values())
    return {i: format(w.normalize(), "f") for i, w in weights.items()}


def agree_with_equal_weights(connection: sqlite3.Connection, session_id: str, *, actor: str, source: str,
                             expected_revision: int | None = None) -> dict[str, Any]:
    """The person accepts the brief's comparison with the weights shared equally instead of the suggested ones: a new plan
    revision carries them, and agreeing then confirms exactly that."""
    from dridh.research import comparison, sessions

    brief = current(connection, session_id)
    if brief is None or not brief.get("comparison"):
        raise _error("This brief proposes no comparison, so there are no weights to share.", session_id)
    if expected_revision is not None and expected_revision != brief["revision"]:
        raise _error("The brief changed since it was shown: read the new revision first.", code=ErrorCode.INVALID_TRANSITION)
    equal = {**brief["comparison"], "weights": equal_weights(brief["comparison"])}
    plan = sessions.current_plan(connection, session_id) or {}
    base = {k: v for k, v in plan.items() if k not in ("revision", "plan_sha256")}
    sessions.record_plan(connection, session_id, {**base, "comparison": comparison._check_definition(equal, require_build=False)}, actor)
    return decide(connection, session_id, "AGREED", actor=actor, source=source, expected_revision=brief["revision"], note="equal weights")


def checkpoint(connection: sqlite3.Connection, session_id: str, note: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.checkpoint``: the Researcher's progress note (found so far, what is left, any proposed change of
    course), recorded so both panels show it; the research continues."""
    found = str(note.get("found") or "").strip()
    left = str(note.get("left") or "").strip()
    if not found or not left:
        raise _error("A checkpoint says what was found so far (found) and what is left (left).")
    detail = {"found": found[:1500], "left": left[:1000], "proposal": str(note.get("proposal") or "").strip()[:1000] or None,
              "question": str(note.get("question") or "").strip() or None}
    from dridh.research import sessions

    sessions._event(connection, session_id, "checkpoint", actor, detail=detail)
    append_ledger(connection, "RESEARCH_CHECKPOINT", actor, {"session_id": session_id, "question": detail["question"]})
    return {"session_id": session_id, "recorded": True,
            "next": "Post the same note in the conversation in two or three lines and continue, unless you proposed a "
                    "change of course: then record it with research.brief and say so."}


def latest_checkpoint(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT detail_json, created_at FROM research_session_event WHERE session_id=? AND event='checkpoint' "
                             "ORDER BY id DESC LIMIT 1", (session_id,)).fetchone()
    return None if row is None else {**json.loads(row[0]), "at": row[1]}


# ---------------------------------------------------------------------------------------------- the brief in the chat

START, CHANGE, CANCEL = "Start research", "Change the brief", "Cancel research"


def waiting(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The brief revision that waits for the person: proposed, in BRIEFING, not yet answered."""
    from dridh.research import sessions

    brief = current(connection, session_id)
    if brief is None or sessions.get(connection, session_id)["state"] != "BRIEFING":
        return None
    answered = brief["decision"] and brief["decision"]["revision"] == brief["revision"]
    return None if answered else brief


def ask(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The question to put to the person in the conversation, exactly: three buttons, and a typed
    answer for a change. No agent is given it: Dridh asks with its own form. It is what an answer is matched against."""
    brief = waiting(connection, session_id)
    if brief is None:
        return None
    count = len(brief.get("questions") or [])
    return {"questions": [{
        "header": "Research brief",
        "question": f"{session_id}, brief revision {brief['revision']}: {brief.get('title') or brief.get('restated')} "
                    f"({count} sub-question{'s' if count != 1 else ''}).\n\n{_brief_text(brief)}\n\nStart the research with this brief?",
        "options": [{"label": START, "description": "Agree the brief: the Researcher starts gathering evidence."},
                    {"label": CHANGE, "description": "Say what to change; the Researcher proposes a revised brief."},
                    {"label": CANCEL, "description": "Close the session; nothing is gathered."}],
        "multiple": False}]}


def _page_actions(source: dict[str, Any]) -> str:
    from dridh.research.browser_actions import MAY

    return f" (it may {MAY})" if source.get("page_actions") else ""


def _brief_text(brief: dict[str, Any]) -> str:
    """The brief itself, as the person reads it before agreeing: what it answers, the sub-questions, where the
    evidence comes from, what it produces, what is out of scope and how it will work. Bounded, never truncated
    silently: a long list says how many more there are."""
    def listed(values: Any, label: str, limit: int) -> list[str]:
        items = [str(value) for value in values or []]
        shown = [f"- {label}{item}" for item in items[:limit]]
        if len(items) > limit:
            shown.append(f"- … and {len(items) - limit} more")
        return shown

    questions = brief.get("questions") or []
    sources = [f"- {s.get('kind')}{' (' + str(s.get('name')) + ')' if s.get('name') else ''}: {s.get('why', '')}{_page_actions(s)}" for s in brief.get("sources") or []]
    lines = [f"What it will answer: {brief.get('restated') or brief.get('title')}", "", f"Sub-questions ({len(questions)}):"]
    lines += [f"{number}. {q.get('text')}" for number, q in enumerate(questions[:12], start=1)]
    if len(questions) > 12:
        lines.append(f"… and {len(questions) - 12} more")
    if sources:
        lines += ["", "Where the evidence comes from:", *sources[:8], *( [f"- … and {len(sources) - 8} more"] if len(sources) > 8 else [])]
    lines += ["", "What it produces:", *listed(brief.get("deliverables"), "", 8)]
    scope = brief.get("scope") or {}
    if scope.get("out"):
        lines += ["", "Out of scope:", *listed(scope["out"], "", 6)]
    if brief.get("method"):
        lines += ["", f"How: {str(brief['method'])[:400]}"]
    if brief.get("comparison"):
        from dridh.research import comparison as comparison_module

        lines += ["", "Comparison to confirm with it:", *comparison_module.summary_text(brief["comparison"]).split("\n")]
    if brief.get("budget"):
        lines += ["", "Expected limits: " + ", ".join(f"{key.replace('max_', '').replace('_', ' ')} {value}" for key, value in sorted(brief["budget"].items()))]
    return "\n".join(lines)


def _session_state(connection: sqlite3.Connection, session_id: str) -> str:
    row = connection.execute("SELECT state FROM research_session WHERE id=?", (session_id,)).fetchone()
    return str(row[0]) if row else "UNKNOWN"


def _why_not(state: str, label: str) -> str:
    """Why an answer to a plan question was not recorded, in words the agent relays and acts on."""
    if state == "BRIEFING":
        return ("it was not Dridh's question for the plan waiting now (reworded, or an earlier revision); the plan waits "
                "for the person as a form in the chat: do not ask it yourself")
    if label == CANCEL:
        return (f"the person chose Cancel research, but the research had already started ({state}); do not continue it, "
                "and tell them they can stop or close it from /dridh-actions")
    return f"the plan was already decided earlier (the session is {state}); nothing changed, do not ask again"


def answer(connection: sqlite3.Connection, questions: Any, answers: Any, *, actor: str = "human:person") -> list[dict[str, Any]]:
    """The person's answers to brief questions asked in the conversation, as OpenCode's `question` tool returned them.
    Only a question whose text is exactly the one Dridh asks for that session's waiting revision counts; anything else is
    ignored. A typed answer (not one of the buttons) asks for that change."""
    recorded = []
    for index, question in enumerate(questions if isinstance(questions, list) else []):
        text = str((question or {}).get("question") or "") if isinstance(question, dict) else ""
        found = re.match(r"(RS-\d{3,}), brief revision (\d+):", text)
        if not found:
            continue
        session_id, revision = found.group(1), int(found.group(2))
        given = answers[index] if isinstance(answers, list) and index < len(answers) else []
        chosen = [str(a).strip() for a in (given if isinstance(given, list) else [given]) if str(a).strip()]
        try:
            expected = ask(connection, session_id)
        except DridhError:
            continue
        if expected is None or expected["questions"][0]["question"] != text:
            # Not recorded: say why, so the agent never guesses (and never asks the same question again)
            state = _session_state(connection, session_id)
            recorded.append({"session_id": session_id, "revision": revision, "decision": "NOT_RECORDED", "state": state,
                             "answer": chosen[0] if chosen else "", "note": _why_not(state, chosen[0] if chosen else "")})
            continue
        if not chosen:
            continue
        label = chosen[0]
        decision, note = {START: ("AGREED", None), CANCEL: ("CANCELLED", None)}.get(label, ("CHANGES_ASKED", None))
        if decision == "CHANGES_ASKED":
            note = "The person chose to change the brief and has not said how yet: ask them." if label == CHANGE else label
        status = decide(connection, session_id, decision, actor=actor, source="CHAT", expected_revision=revision, note=note)
        recorded.append({"session_id": session_id, "revision": revision, "decision": decision, "note": note,
                         "state": status["state"]})
    return recorded
