"""The plan of a research: its questions, each with the line that says when it is answered, and how options will be compared.

The Researcher writes it; the person sees it once, on the form "Start this research", and can have it changed there. After that nothing waits
for them until the report. An Investigator may add a question it came across; that never asks the person again.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from decimal import Decimal, InvalidOperation
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import question as questions
from dridh.research import sessions
from dridh.state.store import append_ledger, canonical_json, utc_now

BASES = ("words", "judgement")  # where a weight comes from; a finding (Q1-F2) is the third way


def _error(message: str, *details: str, recovery: str | None = None) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details, recovery=recovery)


def current(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM research_plan WHERE session_id=? ORDER BY revision DESC LIMIT 1", (session_id,)).fetchone()
    return None if row is None else {**json.loads(row["plan_json"]), "revision": row["revision"], "sha256": row["plan_sha256"]}


def questions_of(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return list((current(connection, session_id) or {}).get("questions") or [])


FUNNEL, ROUNDS = 2, 3  # the rules a plan was made under; a research that began before keeps the ones it was planned with
RULES = ROUNDS  # what a new plan is made under
NORMAL, MOST = 15, 25  # questions of a plan: more than the first need a reason, more than the second are refused


def funnel(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether this research goes by the funnel: every finding serves a need, options are looked at before they count, and few pages are read behind a result."""
    row = connection.execute("SELECT json_extract(plan_json, '$.rules') FROM research_plan WHERE session_id=? ORDER BY revision DESC LIMIT 1", (session_id,)).fetchone()
    return bool(row and (row[0] or 0) >= FUNNEL)


def rounds(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether this research goes in rounds (rounds.py): every question once, a review of several together, and a second try only for what the decision needs."""
    row = connection.execute("SELECT json_extract(plan_json, '$.rules') FROM research_plan WHERE session_id=? ORDER BY revision DESC LIMIT 1", (session_id,)).fetchone()
    return bool(row and (row[0] or 0) >= ROUNDS)


def find(connection: sqlite3.Connection, session_id: str, question_id: str) -> dict[str, Any]:
    for item in questions_of(connection, session_id):
        if item["id"] == question_id:
            return item
    raise _error("No such question.", question_id, "questions: " + ", ".join(q["id"] for q in questions_of(connection, session_id)))


def _save(connection: sqlite3.Connection, session_id: str, body: dict[str, Any], actor: str) -> dict[str, Any]:
    body = {k: v for k, v in body.items() if k not in ("revision", "sha256")}
    text = canonical_json(body)
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_plan WHERE session_id=?", (session_id,)).fetchone()[0]
    connection.execute("INSERT INTO research_plan (session_id, revision, plan_json, plan_sha256, recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (session_id, revision, text, hashlib.sha256(text.encode()).hexdigest(), actor, utc_now()))
    append_ledger(connection, "RESEARCH_PLAN_RECORDED", actor, {"session_id": session_id, "revision": revision})
    return current(connection, session_id) or {}


def record(connection: sqlite3.Connection, session_id: str, given: dict[str, Any], actor: str) -> dict[str, Any]:
    """`research.plan`: every problem is named at once, so one correction is enough."""
    problems: list[str] = []
    kinds = sessions.kinds(connection, session_id)
    theirs = sessions.everything_said(connection, session_id)
    title = questions.flat(given.get("title") or "")
    if not title or len(title) > 80:
        problems.append("title: a short title of at most 80 characters")
    asked_for = _for_report(given.get("for_report") or [], theirs, sessions.original(connection, session_id), problems)
    if (many := len(given.get("questions") or [])) > MOST:
        problems.append(f"questions: {many}, and at most {MOST}. Join those that one look answers (a question may serve several parts of the request), and move what the report must contain, rules for "
                        "the work and conclusions from other answers to for_report")
    elif many > NORMAL and not questions.flat(given.get("why_so_many") or ""):
        problems.append(f"questions: {many}; 10 to {NORMAL} are normal. Join those that one look answers, or say in why_so_many what would be missing with fewer")
    planned = []
    for index, item in enumerate(given.get("questions") or [], start=1):
        made = _question(item, f"Q{index}", len(given["questions"]), kinds, theirs, problems)
        planned.append(made)
        if not questions.has_needs(made):
            made["needs"] = []
        elif not made["needs"]:
            problems.append(f"Q{index}.needs: what has to be known for it, each a fact of its own, for example \"the price a year for 50 users\"")
    if not planned:
        problems.append("questions: at least one")
    for kind in kinds:
        for aspect in ("wide", "must", "deep") if kind in questions.COMPARES else ("wide",) if kind in questions.WIDE else ():
            if len(same := [q["id"] for q in planned if (q["kind"], q["aspect"]) == (kind, aspect)]) > 1:
                problems.append(f"{', '.join(same)}: make them one question. Each would look at every option again ({kind}: {aspect})")
    problems += [f"questions: none finds out {what}" for what in questions.aspects_missing(kinds, planned)]
    sources = [dict(s) for s in given.get("sources") or [] if isinstance(s, dict)]
    if not sources:
        problems.append("sources: where to look (web, code, browser, mcp)")
    for source in sources:
        if source.get("kind") not in questions.SOURCES:
            problems.append(f"sources: {source.get('kind')!r} is not one of {', '.join(questions.SOURCES)}")
        if source.get("kind") == "mcp" and not source.get("name"):
            problems.append("sources: an mcp source has the server's name")
    compares = any(kind in questions.COMPARES for kind in kinds)
    must = []
    for i, raw_item in enumerate(given.get("must_haves") or [], start=1):
        raw_text = str(raw_item.get("text") if isinstance(raw_item, dict) else raw_item or "")
        text = questions.flat(raw_text)
        if _is_request_label(raw_text, text, theirs):
            problems.append(f"must_haves[{i}]: {text!r} is a label copied from the request, not a condition an option meets or misses. Rewrite it as a checkable condition (for example, 'Runs on our own server').")
        must.append({"id": f"M{i}", "text": text})
    criteria = _criteria(given.get("criteria") or [], theirs, problems) if compares else []
    if compares and not criteria:
        problems.append("criteria: what the options are compared by, each with its weight and why it has that weight")
    chooses = any(kind in questions.WIDE for kind in kinds)
    options_are = questions.flat(given.get("options_are") or "")
    if chooses and not options_are:
        problems.append("options_are: one sentence that says what counts as an option here and what does not, from the person's words, for example \"A job queue that a Python service can use; no "
                        "payment service, no article about queues\"")
    assumed = [questions.flat(a) for a in given.get("assumptions") or [] if questions.flat(a)]
    unknown = [part.asks for part in questions.parts_of(kinds) if not sessions.words(connection, session_id).get(part.key, {"known": True})["known"]]
    if len(assumed) < len(unknown):
        problems.append(f"assumptions: the person did not know this, so state what you assume for each: {' '.join(unknown)}")
    if problems:
        raise _error("The plan is not complete yet.", *problems[:20], recovery="Correct every point and send the whole plan again.")
    left_out = questions.uncovered(sessions.original(connection, session_id), [*planned, *({"serves": c["based_on"], "text": c["name"], "done_when": c["definition"]} for c in criteria), *({"serves": m["text"], "text": m["text"], "done_when": ""} for m in must)], asked_for)
    going = connection.execute("SELECT MAX(id) FROM research_task WHERE session_id=? AND role='plan'", (session_id,)).fetchone()[0] or 0
    said = connection.execute("SELECT COUNT(*) FROM research_session_event WHERE session_id=? AND event='not_planned' AND json_extract(detail_json, '$.task')=?", (session_id, going)).fetchone()[0]
    if left_out and said < 2:  # said twice; what is left out then is shown to the person
        sessions._event(connection, session_id, "not_planned", "dridh", detail={"task": going, "parts": left_out})
        return {"not_planned": left_out, "questions": len(planned)}
    return _save(connection, session_id, {**({"left_out": left_out} if left_out else {}), "title": title, "questions": planned, "sources": sources, "must_haves": must, "criteria": criteria,
                                          "assumptions": assumed, "rules": RULES, **({"for_report": asked_for} if asked_for else {}),
                                          **({"why_so_many": questions.flat(given["why_so_many"])} if many > NORMAL else {}), **({"options_are": options_are} if chooses else {})}, actor)


def _is_request_label(raw: str, flat_text: str, theirs: list[str]) -> bool:
    """True when a must-have looks like a label line copied from the request (for example ``**Founder/team:** Solo founder``) rather than a checkable condition."""
    stripped = str(raw or "").strip()
    if re.match(r"^(?:[-*]\s*)?\*\*[^*\n]{1,60}:\*\*\s+\S", stripped):
        return True
    if re.match(r"^[A-Za-z][A-Za-z0-9 /&()-]{1,40}:\s+\S", flat_text):
        return questions.said(flat_text, theirs) is not None
    return False


def _for_report(given: list[Any], theirs: list[str], original: str, problems: list[str]) -> list[dict[str, str]]:
    """What the person asks of the report itself: nobody looks for it, the Report Writer gets their words for it and the Reviewer checks it."""
    out = []
    for index, item in enumerate(given, start=1):
        part, how = (questions.flat(item.get("part") or ""), str(item.get("as") or "content")) if isinstance(item, dict) else (questions.flat(item), "content")
        if questions.said(part, theirs) is None:
            problems.append(f"for_report[{index}].part: the heading or the sentence of the person that asks for it, copied exactly")
        if how not in ("content", "rule", "background"):
            problems.append(f"for_report[{index}].as: content (the report says it), rule (how the work or the report must be) or background (what they tell about themselves)")
        out.append({"part": re.sub(r"^#+\s*", "", part), "as": how})
    # A sentence from a section that is on the list says the same once more.
    whole = {item["part"]: questions.flat(questions.section(original, item["part"])) for item in out if item["as"] != "background"}
    return [item for n, item in enumerate(out) if item["part"] not in [o["part"] for o in out[:n]] and not any(item["part"] != name and item["part"] in text for name, text in whole.items())]


def asked_of_report(connection: sqlite3.Connection, session_id: str) -> list[dict[str, str]]:
    """Each part the report has to contain or keep to, with the person's whole text for it."""
    original = sessions.original(connection, session_id)
    return [{**part, "their_words": questions.section(original, part["part"]) or part["part"]} for part in (current(connection, session_id) or {}).get("for_report") or [] if part["as"] != "background"]


def changed(connection: sqlite3.Connection, session_id: str, given: dict[str, Any]) -> dict[str, Any]:
    """The whole plan, when only what changes was sent (``change``): everything else stays word for word."""
    before = current(connection, session_id)
    if "change" not in given:
        return given
    change = dict(given["change"] or {})
    if before is None:
        raise _error("There is no plan to change yet.", recovery="Send the whole plan.")
    kept = {q["id"]: {**{k: q[k] for k in ("id", "text", "kind", "aspect", "done_when", "after")}, "also": q.get("also") or [], "serves": questions.served(q), "needs": [n["text"] for n in q["needs"]]}
            for q in before["questions"]}
    known, gone, new = set(kept), {str(q) for q in change.pop("remove", None) or []}, []
    for item in change.pop("questions", None) or []:
        if str(item.get("id") or "") in kept:
            kept[item["id"]].update(item)
        else:
            new.append({k: v for k, v in item.items() if k != "id"})
    if wrong := gone - known:
        raise _error("No such question.", *sorted(wrong))
    left = [q for q in kept.values() if q["id"] not in gone]
    number = {q["id"]: f"Q{n}" for n, q in enumerate(left, start=1)}
    left = [{**{k: v for k, v in q.items() if k != "id"}, "after": [number[a] for a in q["after"] if a in number]} for q in left]
    same = {k: before[k] for k in ("title", "sources", "must_haves", "criteria", "assumptions", "for_report", "options_are", "why_so_many") if before.get(k)}
    many = {"why_so_many": "the person asked for it"} if NORMAL < len(left) + len(new) <= MOST else {}
    return {**many, **same, **change, "questions": [*left, *new]}


def _question(item: Any, qid: str, count: int, kinds: list[str], theirs: list[str], problems: list[str], *, later: bool = False) -> dict[str, Any]:
    item = item if isinstance(item, dict) else {}
    text, done = (questions.flat(item.get(key) or "") for key in ("text", "done_when"))
    pointed = item.get("serves") or ""
    serves, *more = [questions.flat(words) for words in pointed if questions.flat(words)] or [""] if isinstance(pointed, list) else [questions.flat(pointed)]
    kind, aspect = str(item.get("kind") or (kinds[0] if len(kinds) == 1 else "")), str(item.get("aspect") or "")
    if aspect == "wide" and kind in questions.WIDE:  # Dridh's own finish line: what an option can do is asked in the next question, not of every name
        done = questions.WIDE_DONE
    if not text:
        problems.append(f"{qid}.text: the question")
    if not done:
        problems.append(f"{qid}.done_when: what is known when it is answered, for example \"the yearly price of each option for 50 users\"")
    if kind not in kinds:
        problems.append(f"{qid}.kind: one of {', '.join(kinds)}")
    elif aspect not in questions.ASPECTS[kind] and aspect != questions.ASKED:
        problems.append(f"{qid}.aspect: one of {', '.join(questions.ASPECTS[kind])}, or {questions.ASKED} for anything else the person asks")
    if any(questions.said(words, theirs) is None for words in (serves, *more)):
        problems.append(f"{qid}.serves: the person's own words this question answers to, copied exactly")
    if not later and (about := questions.about_the_report(text)):
        problems.append(f"{qid}.text: \"{about}\" asks about the research itself, and no source can answer that. Put the part of the request under for_report")
    after = [str(q) for q in item.get("after") or []]
    allowed = {f"Q{n}" for n in range(1, count + 1)} - {qid}
    if any(q not in allowed for q in after):
        problems.append(f"{qid}.after: other questions of this plan (Q1, Q2, ...)")
    also = []
    for named in item.get("also") or []:
        other = str(named) if ":" in str(named) else f"{kind}:{named}"
        of, what = other.split(":", 1)
        if of not in kinds or what not in questions.ASPECTS[of]:
            problems.append(f"{qid}.also: {named} is no aspect of {', '.join(kinds)}")
        elif (of in questions.WIDE or kind in questions.WIDE) and {what, aspect} & {"wide", "must", "deep"}:
            problems.append(f"{qid}.also: finding the options, the must-haves and the details are questions of their own")
        else:
            also.append(other)
    needs = [{"id": f"N{n}", "text": questions.flat(need)} for n, need in enumerate([x for x in item.get("needs") or [] if questions.flat(x)], start=1)]
    return {"id": qid, "needs": needs, "text": text, "kind": kind, "aspect": aspect, "done_when": done, "serves": serves, **({"also_serves": more} if more else {}), "after": after, **({"also": also} if also else {})}


def _criteria(given: list[Any], theirs: list[str], problems: list[str]) -> list[dict[str, Any]]:
    from dridh.research import comparison

    out, total = [], Decimal(0)
    for index, item in enumerate(given, start=1):
        where = f"criteria[{index}]"
        criterion = comparison.with_template(dict(item) if isinstance(item, dict) else {})
        criterion["id"] = str(criterion.get("id") or f"K{index}")
        criterion["name"] = questions.flat(criterion.get("name") or criterion["id"])
        criterion["definition"] = questions.flat(criterion.get("definition") or criterion["name"])
        if criterion.get("kind") == "categorical":
            criterion.setdefault("direction", "higher")  # its answers have their own scores
        try:
            comparison.check_criterion(criterion)
        except DridhError as wrong:
            problems.append(f"{where}: {wrong.message} {'; '.join(wrong.details)}")
        try:
            weight = Decimal(str(criterion.get("weight")))
        except InvalidOperation:
            weight = Decimal(-1)
        if weight < 0:
            problems.append(f"{where}.weight: a number, and all weights together make 100")
        total += max(weight, Decimal(0))
        if not questions.flat(criterion.get("why") or ""):
            problems.append(f"{where}.why: why it has this weight")
        basis = str(criterion.get("based_on") or "judgement")
        if basis != "judgement" and questions.said(basis, theirs) is None:
            problems.append(f"{where}.based_on: the person's own words for it, copied exactly, or \"judgement\"")
        out.append({**criterion, "weight": str(weight), "based_on": basis})
    if out and total != 100:
        problems.append(f"criteria: the weights make {total}, not 100")
    if len({c["id"] for c in out}) != len(out):
        problems.append("criteria: each has an id of its own")
    return out


def add_question(connection: sqlite3.Connection, session_id: str, item: dict[str, Any], *, found_by: str, actor: str) -> dict[str, Any]:
    """A question an Investigator or the Reviewer came across. It must serve the person's own words. A question that was itself added
    cannot add another, so a research always ends."""
    plan = current(connection, session_id) or {}
    parent = next((q for q in plan.get("questions") or [] if q["id"] == found_by), None)
    if parent is not None and parent.get("added_by"):
        raise _error("A question that was added during the research does not add another.", found_by,
                     recovery="Record what you know under your own question, and note the rest as a lead.")
    text = questions.flat(item.get("text") or "")
    if any(q["text"].casefold() == text.casefold() for q in plan["questions"]):
        raise _error("This question is in the plan already.", text)
    if rounds(connection, session_id) and actor == "agent:dridh/investigator" and connection.execute("SELECT 1 FROM research_task WHERE session_id=? AND role='review' AND question=''", (session_id,)).fetchone():
        raise _error("The research is at its end: every question is settled, and no new one is added.", recovery="If it speaks against an answer, record it as a finding of your own question. Otherwise note it as a "
                     "lead (research.note); the report says what stayed open.")
    if len(plan["questions"]) >= MOST and rounds(connection, session_id) and actor != "agent:dridh/reviewer" and not actor.startswith("human:"):
        raise _error(f"The research has {MOST} questions already, the most there can be.", recovery="Record what you know under your own question, and note the rest as a lead.")
    problems: list[str] = []
    qid = f"Q{len(plan['questions']) + 1}"
    base = parent or plan["questions"][0]
    of_options = base["kind"] in questions.WIDE and base["aspect"] in ("wide", "must", "deep")
    added = _question({"kind": base["kind"], "aspect": questions.ASKED if of_options else base["aspect"], **item}, qid, len(plan["questions"]) + 1, sessions.kinds(connection, session_id),
                      sessions.everything_said(connection, session_id), problems, later=True)
    if problems:
        raise _error("The question is not complete.", *problems)
    _save(connection, session_id, {**plan, "questions": [*plan["questions"], {**added, "added_by": found_by or "Reviewer"}]}, actor)
    return added


FOR_REPORT = "report"  # who added a question that only finds facts the report lacks: the report uses them, and does not list the question


def facts_for_report(connection: sqlite3.Connection, session_id: str, missing: list[str]) -> str:
    """The Reviewer of the report misses facts that nobody recorded: one Investigator looks for all of them, then the report is written again."""
    added = add_question(connection, session_id, {"text": "For the report: " + " ".join(questions.flat(m).rstrip(".") + "." for m in missing), "needs": missing, "done_when": "Each is recorded with its source",
                                                  "serves": sessions.original(connection, session_id)[:200]}, found_by="", actor="agent:dridh/reviewer")
    body = current(connection, session_id) or {}
    _save(connection, session_id, {**body, "questions": [{**q, "added_by": FOR_REPORT} if q["id"] == added["id"] else q for q in body["questions"]]}, "agent:dridh/reviewer")
    return str(added["id"])


# ------------------------------------------------------------------------------------------------ the person starts it


def begin(connection: sqlite3.Connection, session_id: str, *, revision: int, small: str, strong: str, actor: str) -> None:
    """The person chose "Start this research", with the two models."""
    from dridh.research import flow

    plan = current(connection, session_id)
    if plan is None or plan["revision"] != revision:
        raise DridhError(ErrorCode.INVALID_TRANSITION, "The plan changed since it was shown; nothing was started.")
    sessions.move(connection, session_id, "RUNNING", actor, allowed=("READY",))
    connection.execute("UPDATE research_session SET models_json=? WHERE id=?", (canonical_json({"small": small, "strong": strong}), session_id))
    sessions._event(connection, session_id, "begun", actor, detail={"plan": revision, "small": small, "strong": strong})
    flow.plan_done(connection, session_id)


def started(connection: sqlite3.Connection, session_id: str) -> bool:
    return connection.execute("SELECT 1 FROM research_session_event WHERE session_id=? AND event='begun'", (session_id,)).fetchone() is not None


def ask_for_change(connection: sqlite3.Connection, session_id: str, wanted: str, actor: str) -> None:
    """The person wants another plan: their words go to the Researcher, which writes it again."""
    from dridh.research import flow

    if not wanted.strip():
        raise _error("Say what should change.")
    sessions.move(connection, session_id, "PLANNING", actor, allowed=("READY",))
    sessions._say(connection, session_id, "plan_change", questions.flat(wanted), "form")
    flow.add(connection, session_id, "plan", told=f"The person wants the plan changed. They wrote: {questions.flat(wanted)}")
