"""How a research goes on in rounds, so that it gets settled instead of digging: for research planned with these rules (``plan.rounds``).

1. Every question is looked into once. The options of a comparison come first, because others build on them.
2. The Reviewer looks at up to five questions together, once. What only has to be said correctly is corrected in one step.
3. A second try only for what the Reviewer says the decision needs. Then the question is settled as it stands: proven, partly answered, or unable to find.
4. The Reviewer looks at the whole and names at most three facts the answer rests on; an Investigator looks for what speaks against each. Then the report is written.

Every step can happen only so often, so a research always ends.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from dridh.research import flow, plan, sessions
from dridh.research import question as questions

TRIES, GROUP, AGAINST, DOC_FIX_ROUNDS = 2, 5, 3, flow.DOC_FIX_ROUNDS  # tries of a question; questions in one review; facts tested at the end; doc-level fix rounds
STEPS = ("wide", "must", "deep")
SECOND, WORDING, LISTED = "second_try", "only_wording", "list_complete"


def of(item: dict[str, Any]) -> list[str]:
    """The questions a task is about: a review or doc-level fix can have several."""
    return [q for q in str(item["question"]).split("+") if q]


def is_list(question: dict[str, Any]) -> bool:
    """Collecting the options and checking the must-haves: scripts say when that is done, and the Reviewer sees its result with the finalists."""
    return question["kind"] in questions.WIDE and question["aspect"] == "wide" or question["kind"] in questions.COMPARES and question["aspect"] == "must"


def _before(question: dict[str, Any], all_of_them: dict[str, dict[str, Any]]) -> set[str]:
    """What has to be looked into first: what the plan says, and the steps of a comparison, whatever the plan says."""
    first = set(question["after"])
    if question["kind"] in questions.WIDE:
        at = STEPS.index(question["aspect"]) if question["aspect"] in STEPS else len(STEPS) if question["kind"] == "competitive" and question["aspect"] != questions.ASKED else 0
        first |= {q["id"] for q in all_of_them.values() if q["kind"] == question["kind"] and q["aspect"] in STEPS[:at]}
    return {q for q in first if q in all_of_them and q != question["id"]}


def _said(connection: sqlite3.Connection, session_id: str, event: str) -> dict[str, int]:
    """Question: the last review that said this of it."""
    return {d["question"]: d["task"] for r in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event=? ORDER BY id", (session_id, event))
            if (d := json.loads(r[0])).get("question")}


def standing(connection: sqlite3.Connection, workspace: Any, session_id: str) -> dict[str, dict[str, Any]]:
    """Each question with its state (``proven``, ``partly``, ``unable``, ``open``) and, while it is open, what comes ``next``: look, correct or review."""
    from dridh.research import coverage

    out: dict[str, dict[str, Any]] = {}
    final = sessions.write_up_asked(connection, session_id)
    reviews = [t for t in flow.tasks(connection, session_id, role="review") if t["state"] in ("DONE", "FAILED")]
    active = {q for t in flow._open(connection, session_id) for q in of(t) if t["role"] in flow.LOOKING}
    second, wording = _said(connection, session_id, SECOND), _said(connection, session_id, WORDING)
    for item in plan.questions_of(connection, session_id):
        qid = item["id"]
        checks, wants = coverage.checks(connection, workspace, session_id, qid), flow.concerns(connection, session_id, qid)
        # Every ended investigate agent (including corrections and exhausted failed tasks) counts toward the strict 2-agent cap per question.
        done = [t for t in flow.tasks(connection, session_id, role="investigate", question=qid) if t["state"] in ("DONE", "FAILED")]
        used, last = len(done), max((t["id"] for t in done), default=0)
        judged = bool(done) and any(qid in of(r) and r["id"] > done[0]["id"] for r in reviews)
        listing, needed = is_list(item), any(c["task_id"] == second.get(qid) for c in wants)
        if final:
            step = ""
        elif not used:
            step = "look"
        elif needed and second[qid] > last and used < TRIES:
            step = "look"
        elif wants and wording.get(qid, 0) > last and used < TRIES and not any(t["told"].startswith(flow.CORRECT) for t in done):
            step = "correct"
        elif listing and not checks["ok"] and used < TRIES:
            step = "look"
        elif not listing and not judged and item.get("added_by") != plan.FOR_REPORT:
            step = "review"
        else:
            step = ""
        # Never mark a question settled while an Investigator/Challenge task for it is still running or queued (D57).
        state = "open" if (step or qid in active) else "proven" if checks["ok"] and not needed else "partly" if checks["solid"] else "unable"
        out[qid] = {**item, "state": state, "next": step, "tries": used, "reviewed": judged, "checks_ok": checks["ok"], "findings": checks["findings"],
                    "missing": [*checks["missing"], *(f"{c['what']} ({c['why']})" for c in wants)]}
    return out


def _solved(connection: sqlite3.Connection, session_id: str) -> None:
    """What the Reviewer wanted is done when an Investigator or doc-level fix worked on it since and wrote it down."""
    second = _said(connection, session_id, SECOND)
    challenges = flow.tasks(connection, session_id, role="challenge", state="DONE")
    for concern in flow.concerns(connection, session_id):
        since = [t for t in flow.tasks(connection, session_id, role="investigate", question=concern["place"], state="DONE") if t["id"] > concern["task_id"]]
        doc_fixes = [t for t in challenges if t["id"] > concern["task_id"] and concern["place"] in of(t)]
        if doc_fixes:
            connection.execute("UPDATE research_concern SET solved_by=? WHERE id=?", (doc_fixes[-1]["id"], concern["id"]))
            continue
        if not since:
            continue
        looked_up = concern["task_id"] == second.get(concern["place"])
        new = connection.execute("SELECT 1 FROM research_finding WHERE session_id=? AND question=? AND recorded_at>=?", (session_id, concern["place"], since[0]["started_at"])).fetchone()
        if new or not looked_up:
            connection.execute("UPDATE research_concern SET solved_by=? WHERE id=?", (since[-1]["id"], concern["id"]))


def advance(connection: sqlite3.Connection, workspace: Any, session_id: str) -> None:
    _solved(connection, session_id)
    now = standing(connection, workspace, session_id)
    for qid, item in now.items():  # once complete, a name that someone comes across later is added and opens nothing again
        if item["aspect"] == "wide" and is_list(item) and item["tries"] and item["checks_ok"] and qid not in _said(connection, session_id, LISTED):
            sessions._event(connection, session_id, LISTED, "dridh", detail={"question": qid, "task": 0})
    if flow.agent_cap_reached(connection, session_id):
        if not connection.execute("SELECT 1 FROM research_session_event WHERE session_id=? AND event='agent_cap_reached'", (session_id,)).fetchone():
            sessions._event(connection, session_id, "agent_cap_reached", "dridh", detail={"used": flow.agents_used(connection, session_id), "limit": flow.max_agents(connection, session_id)})
        if not flow._open(connection, session_id):
            flow._write_up(connection, workspace, session_id)
        return
    waiting = flow._open(connection, session_id)
    flow._door(connection, session_id, waiting, now)
    sorting = flow._sorting(connection, session_id, waiting, now)
    waiting = flow._open(connection, session_id)
    busy = {q for t in waiting for q in of(t)}
    for qid, item in now.items():
        if qid in busy or item["next"] not in ("look", "correct") or (sorting and item["kind"] in questions.WIDE and item["aspect"] not in ("wide", questions.ASKED)):
            continue
        if any(now[q]["tries"] == 0 or (is_list(now[q]) and now[q]["state"] == "open") or (q in busy and is_list(now[q])) for q in _before(item, now)):
            continue
        if item["next"] == "correct":
            flow.add(connection, session_id, "investigate", question=qid, attempt=item["tries"] + 1, told=flow.CORRECT + "\n".join(item["missing"]), size="strong")
        else:
            flow._look(connection, session_id, item)
    _review_together(connection, session_id, now, busy)
    if any(item["state"] == "open" for item in now.values()) or flow._open(connection, session_id):
        return
    _finish(connection, workspace, session_id)


def _review_together(connection: sqlite3.Connection, session_id: str, now: dict[str, dict[str, Any]], busy: set[str]) -> None:
    ready = [q for q, item in now.items() if item["next"] == "review" and q not in busy]
    active_looking = [t for t in flow._open(connection, session_id) if t["role"] in flow.LOOKING]
    more = any(item["next"] == "look" for item in now.values()) or bool(active_looking)
    only_tail_retries = bool(active_looking) and all(t["attempt"] >= TRIES for t in active_looking) and not any(item["next"] == "look" for item in now.values())
    while ready and (len(ready) >= GROUP or not more or only_tail_retries):
        group, ready = ready[:GROUP], ready[GROUP:]
        musts = [q for q, item in now.items() if item["aspect"] == "must" and is_list(item) and not item["reviewed"] and any(now[g]["aspect"] == "deep" and now[g]["kind"] == item["kind"] for g in group)]
        flow.add(connection, session_id, "review", question="+".join([*musts, *group]))


CHALLENGE_CHUNK = 3  # questions per parallel challenge agent so one giant session never bottlenecks the round


def _finish(connection: sqlite3.Connection, workspace: Any, session_id: str) -> None:
    """Every question is settled: the Reviewer looks at the whole, then at most 2 parallel doc-level fix/counter-evidence rounds -> report."""
    if not sessions.write_up_asked(connection, session_id):
        wholes = [t for t in flow.tasks(connection, session_id, role="review", question="") if t["state"] in ("DONE", "FAILED")]
        fixes = [t for t in flow.tasks(connection, session_id, role="challenge") if t["state"] in ("DONE", "FAILED")]
        rounds_done = len({t["attempt"] for t in fixes})
        if not wholes:
            flow.add(connection, session_id, "review")
            return
        last_whole = wholes[-1]
        if last_whole["state"] == "DONE":
            ran_after = any(f["id"] > last_whole["id"] for f in fixes)
            if ran_after:
                had_concerns = bool(connection.execute("SELECT 1 FROM research_concern WHERE session_id=? AND task_id=?", (session_id, last_whole["id"])).fetchone())
                if had_concerns and rounds_done < DOC_FIX_ROUNDS and len(wholes) < DOC_FIX_ROUNDS:
                    flow.add(connection, session_id, "review")
                    return
            elif rounds_done < DOC_FIX_ROUNDS:
                whole_concerns = [c for c in flow.concerns(connection, session_id) if c["task_id"] == last_whole["id"]]
                named = [] if fixes else [json.loads(r[0]) for r in connection.execute(
                    "SELECT detail_json FROM research_session_event WHERE session_id=? AND event='against' AND json_extract(detail_json, '$.task')=?",
                    (session_id, last_whole["id"]))][:AGAINST]
                if whole_concerns or named:
                    targets = list(dict.fromkeys([*(c["place"] for c in whole_concerns), *(item["question"] for item in named)]))
                    attempt_no = rounds_done + 1
                    for i in range(0, len(targets), CHALLENGE_CHUNK):
                        chunk = targets[i:i + CHALLENGE_CHUNK]
                        chunk_set = set(chunk)
                        lines = [*(f"- Fix ({c['place']}): {c['what']} ({c['why']})" for c in whole_concerns if c["place"] in chunk_set),
                                 *(f"- What speaks against {item['question']}: {item['what']}" for item in named if item["question"] in chunk_set)]
                        flow.add(connection, session_id, "challenge", question="+".join(chunk), attempt=attempt_no, told="\n".join(lines))
                    return
    flow._write_up(connection, workspace, session_id)
