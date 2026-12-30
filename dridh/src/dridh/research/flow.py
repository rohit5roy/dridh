"""Who works next: decided here from the records, never by an agent that may forget to go on.

Each piece of work is a task: one agent, one conversation of its own, one question. The plugin asks for the next tasks (``next_tasks``),
starts an agent for each, and says when its turn ended (``ended``). An agent ends its own task with ``research.done``.

Three tries for a question. A try ends when the Investigator says it is done, or gives up. The scripts (coverage.py) and the Reviewer look at
it; what they find goes into the next try. After the third the question is left as it stands: partly answered, or "unable to find". So a
research always ends. What is not the agent's fault (the model provider, the browser, a crash) never uses up a try.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import sqlite3
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import plan, sessions
from dridh.research import question as questions
from dridh.state.store import append_ledger, utc_now

TRIES = 3
SORT_STARTS = 3
MAX_RESTARTS = 3  # restarts of one task after provider/runtime failure before it fails cleanly
MAX_EMPTY_RETRIES = 3  # retries of a non-investigator task that ends without a result
DOC_FIX_ROUNDS = 2  # at most two document-level fix rounds after the whole-document review
SORT = "Sort the options"  # what the Reviewer is told when there are too many to look into each (comparison.py)
DOOR = "Look at the new options"  # what it is told while names are still collected: which of them do what the person asks for
SORTS = (SORT, DOOR)
CORRECT, CORRECTIONS = "Correct only this: ", 2  # what an Investigator is told when nothing has to be looked up; how often within one try
NO_RESULT = "ended without a result"
BUSY_SECONDS = 180  # after a provider said that there are too many requests, fewer agents work at the same time for this long
ROOM = 300_000_000  # bytes that must be free on the disk before another agent starts
REFUSED_MINUTES = 15  # a model that only refuses for this long: the person is asked for another one
SILENT_SECONDS = 90  # a running task nobody has spoken for this long lost its OpenCode: it is started again
AGENTS = {"plan": "dridh/researcher", "investigate": "dridh/investigator", "review": "dridh/reviewer", "write": "dridh/reporter",
          "review-report": "dridh/reviewer", "second": "dridh/reviewer",
          "challenge": "dridh/investigator"}
LOOKING = ("investigate", "challenge")  # the tasks that search and write findings
SETTLED = ("proven", "partly", "unable")


def tries_of(connection: sqlite3.Connection, session_id: str) -> int:
    """How often a question is looked into, by the rules its research was planned with."""
    from dridh.research import rounds

    return rounds.TRIES if plan.rounds(connection, session_id) else TRIES


def max_agents_for(question_count: int, *, has_comparison: bool = False) -> int:
    """Hard ceiling on total agent tasks for one research, computed from the plan size."""
    per_question = question_count * 2 + max(1, -(-question_count // 5))
    overhead = 15 if has_comparison else 10
    return max(12, per_question + overhead)


def max_agents(connection: sqlite3.Connection, session_id: str) -> int:
    """Maximum total agent tasks allowed for this research."""
    qs = plan.questions_of(connection, session_id)
    has_comparison = any(q["kind"] in questions.WIDE for q in qs)
    return max_agents_for(len(qs), has_comparison=has_comparison)


def agents_used(connection: sqlite3.Connection, session_id: str) -> int:
    """Count of non-cancelled agent tasks scheduled or run in this research."""
    return int(connection.execute("SELECT COUNT(*) FROM research_task WHERE session_id=? AND state<>'CANCELLED'", (session_id,)).fetchone()[0])


def agent_cap_reached(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether this research has reached its hard total agent cap (leaving room to write the report)."""
    if not plan.rounds(connection, session_id):
        return False
    # Reserve 2 slots for writing + reviewing the report if not written yet.
    return agents_used(connection, session_id) >= max(1, max_agents(connection, session_id) - 2)


def _size(role: str, attempt: int, tries: int) -> str:
    """The model a task runs on: the plan is written before the person chose models, so it uses the chat's own."""
    if role == "plan":
        return "chat"
    return "small" if role in LOOKING and (attempt < tries or role == "challenge") else "strong"


def add(connection: sqlite3.Connection, session_id: str, role: str, *, question: str = "", attempt: int = 1, told: str = "", size: str = "") -> int:
    cursor = connection.execute("INSERT INTO research_task (session_id, role, question, attempt, size, told, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                                (session_id, role, question, attempt, size or _size(role, attempt, tries_of(connection, session_id)), told, utc_now()))
    return int(cursor.lastrowid or 0)


def task(connection: sqlite3.Connection, task_id: int) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM research_task WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such research task.", details=(str(task_id),))
    return dict(row)


def of_conversation(connection: sqlite3.Connection, opencode_session: str | None) -> dict[str, Any] | None:
    """The task an OpenCode conversation works on: Dridh started it, so the agent never has to say which research it is."""
    row = connection.execute("SELECT * FROM research_task WHERE opencode_session_id=? ORDER BY id DESC LIMIT 1", (opencode_session or "",)).fetchone()
    return None if row is None else dict(row)


def tasks(connection: sqlite3.Connection, session_id: str, **where: Any) -> list[dict[str, Any]]:
    named = "".join(f" AND {key}=?" for key in where)  # names from this code only
    return [dict(r) for r in connection.execute(f"SELECT * FROM research_task WHERE session_id=?{named} ORDER BY id", (session_id, *where.values()))]  # noqa: S608


def _open(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [t for t in tasks(connection, session_id) if t["state"] in ("READY", "RUNNING")]


def release(connection: sqlite3.Connection, session_id: str, why: str) -> None:
    """The person stopped it: what runs is cancelled (the plugin interrupts it) and comes back as the same try when it goes on."""
    for item in _open(connection, session_id):
        connection.execute("UPDATE research_task SET state='CANCELLED', result=?, ended_at=? WHERE id=?", (why, utc_now(), item["id"]))


# ------------------------------------------------------------------------------------------------ the state of each question


def tries(connection: sqlite3.Connection, session_id: str, question: str) -> int:
    """The tries of a question that ended. A cancelled or failed task is not one."""
    return len({t["attempt"] for t in tasks(connection, session_id, role="investigate", question=question, state="DONE")})  # several may share one try


def concerns(connection: sqlite3.Connection, session_id: str, place: str | None = None) -> list[dict[str, Any]]:
    """What the Reviewer still wants solved."""
    rows = [dict(r) for r in connection.execute("SELECT * FROM research_concern WHERE session_id=? AND solved_by IS NULL ORDER BY id", (session_id,))]
    return rows if place is None else [r for r in rows if r["place"] == place]


def _reviewed(connection: sqlite3.Connection, session_id: str, question: str) -> bool:
    """Whether the Reviewer looked at the question after its last try."""
    if any(t["question"] == question and t["role"] == "second" and t["told"] not in SORTS for t in _open(connection, session_id)):
        return False  # the second opinion is still to come
    last = max((t["id"] for t in tasks(connection, session_id, role="investigate", question=question, state="DONE")), default=0)
    for task in tasks(connection, session_id, role="challenge", question=question, state="DONE"):
        if connection.execute("SELECT 1 FROM research_finding f LEFT JOIN research_finding_withdrawal w ON w.session_id=f.session_id AND w.finding_id=f.id WHERE f.session_id=? "
                              "AND f.question=? AND (f.recorded_at>=? OR w.withdrawn_at>=?)", (session_id, question, task["started_at"], task["started_at"])).fetchone():
            last = max(last, task["id"])  # looking for what speaks against it changed something
    return any(t["id"] > last for t in tasks(connection, session_id, role="review", question=question, state="DONE"))


def _only_wording(connection: sqlite3.Connection, session_id: str, question: str) -> bool:
    """Whether the last review found nothing to look up, only something to say correctly. That is corrected in the same try, at most twice in each."""
    done = tasks(connection, session_id, question=question, state="DONE")
    reviews = [t["id"] for t in done if t["role"] == "review"]
    looked = [t for t in done if t["role"] == "investigate"]
    if not reviews or not looked or not sessions.happened(connection, session_id, "only_wording", reviews[-1]):
        return False
    return sum(t["told"].startswith(CORRECT) and t["attempt"] == looked[-1]["attempt"] for t in looked) < CORRECTIONS


def _challenged(connection: sqlite3.Connection, session_id: str, question: str) -> bool:
    """Whether someone looked for the one thing the Reviewer named that would prove the answer wrong. Once for each question."""
    return bool(tasks(connection, session_id, role="challenge", question=question, state="DONE"))


def _against(connection: sqlite3.Connection, session_id: str, question: str) -> str:
    row = connection.execute("SELECT json_extract(detail_json, '$.what') FROM research_session_event WHERE session_id=? AND event='against' AND "
                             "json_extract(detail_json, '$.question')=? ORDER BY id DESC LIMIT 1", (session_id, question)).fetchone()
    return str(row[0]) if row else ""


def standing(connection: sqlite3.Connection, workspace: Any, session_id: str) -> dict[str, dict[str, Any]]:
    """Each question: ``proven``, ``partly`` or ``unable`` (both after the last try), or ``open``, with what is missing."""
    from dridh.research import coverage, rounds

    if plan.rounds(connection, session_id):
        return rounds.standing(connection, workspace, session_id)
    out = {}
    final, by_funnel = sessions.write_up_asked(connection, session_id), plan.funnel(connection, session_id)
    active = {t["question"] for t in _open(connection, session_id) if t["role"] in LOOKING and t["question"]}
    for item in plan.questions_of(connection, session_id):
        qid = item["id"]
        checks = coverage.checks(connection, workspace, session_id, qid)
        used, wants = tries(connection, session_id, qid), concerns(connection, session_id, qid)
        looked_at = _reviewed(connection, session_id, qid)
        if qid in active:
            state = "open"
        elif checks["ok"] and looked_at and not wants:
            names_only = item.get("added_by") == plan.FOR_REPORT or by_funnel and item["kind"] in questions.WIDE and item["aspect"] == "wide"  # the Reviewer adds a name that is missing; nothing else can be wrong with a list
            state = "proven" if final or names_only or _challenged(connection, session_id, qid) else "open"
        elif final or (used >= TRIES and (looked_at or not checks["ok"]) and not (checks["ok"] and wants and _only_wording(connection, session_id, qid))):
            state = "partly" if checks["solid"] else "unable"
        else:
            state = "open"
        out[qid] = {**item, "state": state, "tries": used, "reviewed": looked_at, "checks_ok": checks["ok"], "findings": checks["findings"],
                    "missing": [*checks["missing"], *(f"{c['what']} ({c['why']})" for c in wants)]}
    return out


# ------------------------------------------------------------------------------------------------ what comes next


def _answered(item: dict[str, Any]) -> bool:
    """It has an answer that passed: what builds on it may start, while someone still looks for what speaks against it."""
    return bool(item["checks_ok"] and item["reviewed"] and not item["missing"])


def _plan_failed(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether planning already failed since this research last entered PLANNING."""
    row = connection.execute(
        "SELECT event FROM research_session_event WHERE session_id=? "
        "AND (to_state='PLANNING' OR (event='task_failed' AND json_extract(detail_json, '$.role')='plan')) "
        "ORDER BY id DESC LIMIT 1",
        (session_id,),
    ).fetchone()
    return row is not None and row["event"] == "task_failed"


def advance(connection: sqlite3.Connection, workspace: Any, session_id: str) -> None:
    """Add the tasks that can be done now. Called after every change; adding nothing is normal."""
    session = sessions.get(connection, session_id)
    if session["state"] == "PLANNING" and not _open(connection, session_id) and not _plan_failed(connection, session_id):
        add(connection, session_id, "plan", told=_last_wish(connection, session_id, "plan_change"))
    if session["state"] != "RUNNING":
        return
    if plan.rounds(connection, session_id):
        from dridh.research import rounds

        rounds.advance(connection, workspace, session_id)
        return
    waiting = _open(connection, session_id)
    now = standing(connection, workspace, session_id)
    _door(connection, session_id, waiting, now)
    sorting = _sorting(connection, session_id, waiting, now)
    waiting = _open(connection, session_id)
    busy = {t["question"] for t in waiting if t["role"] in (*LOOKING, "review", "second")}
    for qid, item in now.items():
        if sorting and item["kind"] in questions.WIDE and item["aspect"] not in ("wide", questions.ASKED):
            continue  # it is about the options: which ones is being decided
        if qid in busy or item["state"] != "open" or any(now[q]["state"] == "open" and not _answered(now[q]) for q in item["after"] if q in now):
            continue
        if _answered(item):
            add(connection, session_id, "challenge", question=qid, attempt=max(1, min(item["tries"], TRIES - 1)), told=_against(connection, session_id, qid))
        elif item["checks_ok"] and not item["reviewed"]:
            add(connection, session_id, "review", question=qid, attempt=max(1, item["tries"]))
        else:
            _look(connection, session_id, item)
    if any(item["state"] == "open" for item in now.values()) or _open(connection, session_id):
        return
    _finish(connection, workspace, session_id)


def _door(connection: sqlite3.Connection, session_id: str, waiting: list[dict[str, Any]], now: dict[str, dict[str, Any]]) -> None:
    """New names are looked at in small groups while they are still collected, so that wrong ones neither cost work nor keep the search going."""
    from dridh.research import comparison

    wide = [q for q in now.values() if q["kind"] in questions.WIDE and q["aspect"] == "wide"]
    unseen = comparison.not_seen(connection, session_id) if wide else []
    if not unseen or any(t["told"] in SORTS for t in waiting):
        return
    collecting = any(t["role"] in LOOKING and t["question"] in {q["id"] for q in wide} for t in waiting)
    if len(unseen) >= comparison.GROUP or not collecting:
        add(connection, session_id, "second", question=wide[-1]["id"], told=DOOR)


def _sorting(connection: sqlite3.Connection, session_id: str, waiting: list[dict[str, Any]], now: dict[str, dict[str, Any]]) -> bool:
    """Whether the options are being sorted. It begins when the list is complete and too long to look into every one; checks of them all that nobody began are dropped."""
    from dridh.research import comparison

    if any(t["told"] == DOOR for t in waiting):
        return False
    going = any(t["told"] == SORT for t in waiting)
    about = [q for q in now.values() if q["kind"] in questions.WIDE]
    wide = [q for q in about if q["aspect"] == "wide"]
    complete = all(q["state"] != "open" or _answered(q) for q in wide) if wide else any(q["tries"] for q in about)  # one question may do both
    if not going and not (about and complete and comparison.to_sort(connection, session_id)):
        return False
    dropped: list[dict[str, Any]] = []
    for item in waiting:
        if item["state"] == "READY" and item["role"] == "investigate" and item["told"].startswith((SHARE, UNDECIDED)):
            connection.execute("UPDATE research_task SET state='CANCELLED', result='the options are sorted first', ended_at=? WHERE id=?", (utc_now(), item["id"]))
            dropped.append({"task": item["id"], "question": item["question"], "options": share_of(item)})
    if dropped:
        sessions._event(connection, session_id, "options_dropped", "dridh", detail={"cancelled": dropped, "why": "the options are sorted first"})
    if not going:
        add(connection, session_id, "second", question=(wide or about)[-1]["id"], told=SORT)
    return True


UNDECIDED = "In or out"  # how coverage.py begins when options are left to decide
SHARE = "Your options: "  # the first line of what an Investigator is told when a step is shared out
CHOOSE = "Every option is in or out. Choose the short list now"


def _look(connection: sqlite3.Connection, session_id: str, item: dict[str, Any]) -> None:
    """The next try of a question. Under rounds rules, one try is strictly one agent handling every option."""
    from dridh.research import comparison

    qid, attempt, missing = item["id"], item["tries"] + 1, item["missing"]
    in_rounds = plan.rounds(connection, session_id)
    if not in_rounds and item["checks_ok"] and item["reviewed"] and missing and _only_wording(connection, session_id, qid):
        add(connection, session_id, "investigate", question=qid, attempt=item["tries"], told=CORRECT + "\n".join(missing), size="strong")
        return
    if item["kind"] in questions.COMPARES and item["aspect"] in ("must", "deep"):
        if in_rounds:
            # Strict rule: one agent per question per try, handling all options together (no parallel shares, no uncounted extra tasks).
            if item["aspect"] == "must":
                left = [c["name"] for c in comparison.candidates(connection, session_id) if c["stage"] == "new"]
                if not left and plan.funnel(connection, session_id) and comparison.few_enough(connection, session_id):
                    return  # no more are left than there may be finalists
                if left:
                    rest = [m for m in missing if not m.startswith((UNDECIDED, "A value, or"))]
                    add(connection, session_id, "investigate", question=qid, attempt=attempt, told="\n".join([SHARE + "; ".join(left), *rest]))
                    return
                if any(m.startswith("The short list") for m in missing):
                    add(connection, session_id, "investigate", question=qid, attempt=attempt,
                        told=f"{CHOOSE}: the few (two to {comparison.rules(connection, session_id)[2]}) that fit the person's case best, with research.decide and stage "
                             "\"short\", each with why it and not the next one. Compare all that are in. Nothing else is left to do in this question.")
                    return
            else:
                have, asked_criteria = comparison.cells(connection, session_id), comparison.criteria(connection, session_id)
                left = [o["name"] for o in comparison.short_list(connection, session_id) if any((o["key"], i) not in have for i, _ in comparison.asked_of(o, asked_criteria))]
                if left:
                    rest = [m for m in missing if not m.startswith((UNDECIDED, "A value, or"))]
                    add(connection, session_id, "investigate", question=qid, attempt=attempt, told="\n".join([SHARE + "; ".join(left), *rest]))
                    return
            add(connection, session_id, "investigate", question=qid, attempt=attempt, told="\n".join(missing))
            return
        shares = comparison.shares(connection, session_id, item["aspect"])
        looked = " ".join(t["told"] for t in tasks(connection, session_id, role="investigate", question=qid, state="DONE"))
        if item["tries"] and shares and item["aspect"] == "must" and not any(name in looked for share in shares for name in share):
            attempt = item["tries"]  # options that nobody had yet: they cost no further try
        if len(shares) > 1 or (shares and attempt == item["tries"]):
            rest = [m for m in missing if not m.startswith((UNDECIDED, "A value, or"))]
            for number, names in enumerate(shares):
                add(connection, session_id, "investigate", question=qid, attempt=attempt, told="\n".join([SHARE + "; ".join(names), *(rest if number == 0 else [])]))
            return
        if item["aspect"] == "must" and not shares and plan.funnel(connection, session_id) and comparison.few_enough(connection, session_id):
            return  # no more are left than there may be finalists
        chosen = [t for t in tasks(connection, session_id, role="investigate", question=qid) if t["told"].startswith(CHOOSE)]
        if item["aspect"] == "must" and not shares and item["tries"] and len(missing) == 1 and missing[0].startswith("The short list") and not chosen:
            add(connection, session_id, "investigate", question=qid, attempt=item["tries"], told=f"{CHOOSE}: the few (two to {comparison.rules(connection, session_id)[2]}) that fit the person's case best, with research.decide and stage "
                "\"short\", each with why it and not the next one. Compare all that are in, whoever checked them. Nothing else is left to do in this question.",
                size="strong" if plan.funnel(connection, session_id) else "")
            return
    add(connection, session_id, "investigate", question=qid, attempt=attempt, told="\n".join(missing))


def share_of(item: dict[str, Any]) -> list[str]:
    """The options this Investigator has, when the step was shared out."""
    first = item["told"].partition("\n")[0]
    return first[len(SHARE):].split("; ") if first.startswith(SHARE) else []


def _finish(connection: sqlite3.Connection, workspace: Any, session_id: str) -> None:
    """Every question is settled: the Reviewer looks at the whole, then the report is written and reviewed."""
    for_report = {q["id"] for q in plan.questions_of(connection, session_id) if q.get("added_by") == plan.FOR_REPORT}  # a few facts for one sentence: the whole was looked at already
    last_of_whole = max((t["id"] for t in tasks(connection, session_id, role="investigate", state="DONE") if t["question"] not in for_report), default=0)
    whole = [t for t in tasks(connection, session_id, role="review", question="", state="DONE") if t["id"] > last_of_whole]
    if not whole and not sessions.write_up_asked(connection, session_id):
        add(connection, session_id, "review")
        return
    _write_up(connection, workspace, session_id)


def _write_up(connection: sqlite3.Connection, workspace: Any, session_id: str) -> None:
    """The report is written, reviewed, and written again at most as many times as tries_of (2 for rounds, 3 for legacy)."""
    from dridh.research import report

    last_try = max((t["id"] for t in tasks(connection, session_id, role="investigate", state="DONE")), default=0)
    written = report.latest(connection, session_id)
    since = _changes_since(connection, session_id)
    max_writes = tries_of(connection, session_id)
    in_rounds = plan.rounds(connection, session_id)
    writes = [t for t in tasks(connection, session_id, role="write") if t["state"] in ("DONE", "FAILED") and t["id"] > since]
    reviews = [t for t in tasks(connection, session_id, role="review-report") if t["state"] in ("DONE", "FAILED") and t["id"] > since]
    if written is not None and len(writes) >= max_writes and reviews and max(t["id"] for t in reviews) > max(t["id"] for t in writes):
        sessions.move(connection, session_id, "REVIEW", "dridh", allowed=("RUNNING",))
        return
    if not writes or written is None or (max(t["id"] for t in writes) < last_try and (not in_rounds or len(writes) < max_writes)):
        if len(writes) >= max_writes and written is not None:
            sessions.move(connection, session_id, "REVIEW", "dridh", allowed=("RUNNING",))
            return
        if len(writes) >= max_writes and written is None:
            sessions._event(connection, session_id, "stuck", "dridh", detail={"why": f"report write failed after {len(writes)} attempts"})
            return
        solve = [f"{c['what']} ({c['why']})" for c in concerns(connection, session_id, "report")] if writes else []  # facts were looked for in between
        add(connection, session_id, "write", attempt=len(writes) + 1, told="\n".join(solve) or _last_wish(connection, session_id, "report_change"))
    elif not reviews or max(t["id"] for t in reviews) < max(t["id"] for t in writes):
        add(connection, session_id, "review-report", attempt=len(writes), told=writes[-1]["told"] if len(writes) > 1 else "")
    elif concerns(connection, session_id, "report") and len(writes) < max_writes:
        add(connection, session_id, "write", attempt=len(writes) + 1,
            told="\n".join(f"{c['what']} ({c['why']})" for c in concerns(connection, session_id, "report")))
    else:
        sessions.move(connection, session_id, "REVIEW", "dridh", allowed=("RUNNING",))


def _changes_since(connection: sqlite3.Connection, session_id: str) -> int:
    """The last task before the person asked for changes: rounds of the report are counted from there."""
    row = connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='changes_asked' ORDER BY id DESC LIMIT 1",
                             (session_id,)).fetchone()
    return int(json.loads(row[0])["after_task"]) if row else 0


def _last_wish(connection: sqlite3.Connection, session_id: str, about: str) -> str:
    """What the person last asked to be different in the plan, or in the report: each agent hears only what is meant for it."""
    said = connection.execute("SELECT words FROM research_words WHERE session_id=? AND part=? ORDER BY id DESC LIMIT 1", (session_id, about)).fetchone()
    return f"The person asked for this change: {said[0]}" if said else ""


# ------------------------------------------------------------------------------------------------ the plugin's side


def next_tasks(connection: sqlite3.Connection, workspace: Any, owner: str, busy: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """The tasks to start now, claimed for this OpenCode, and the conversations to interrupt. Two OpenCode windows never both start one."""
    now = datetime.now(UTC)
    from dridh.approvals import research as forms
    from dridh.observability import model_choice

    moved = []
    for refused in busy or []:
        item = of_conversation(connection, refused["chat"])
        if item is not None and item["state"] == "RUNNING" and item["size"] != "chat":
            chosen = _model(connection, item["session_id"], item["size"])
            if chosen and item["model"] and chosen != item["model"]:  # the person chose another one meanwhile: it goes on with that
                connection.execute("UPDATE research_task SET state='READY', owner='', result='', not_before=NULL WHERE id=?", (item["id"],))
                moved.append(refused["chat"])
                continue
            if refused.get("minutes", 0) >= REFUSED_MINUTES:
                _ask_for_another(connection, workspace, item, refused["why"])
        if item is not None and item["state"] == "RUNNING" and provider_busy(connection, item["session_id"], 60) != refused["why"]:
            sessions._event(connection, item["session_id"], "busy", "dridh", detail={"task": item["id"], "why": refused["why"][:300], "model": item["model"]})
    # Too many requests: one agent fewer for each that was refused in the last minutes, never fewer than one. One refusal does not stop the others.
    chosen_now = {m for r in connection.execute("SELECT models_json FROM research_session WHERE state IN ('PLANNING','RUNNING')") for m in json.loads(r[0]).values()}
    said = connection.execute("SELECT DISTINCT json_extract(detail_json, '$.task'), json_extract(detail_json, '$.model') FROM research_session_event WHERE event='busy' AND created_at>?",
                              ((now - timedelta(seconds=BUSY_SECONDS)).isoformat(),)).fetchall()
    refused_now = len({task for task, model in said if not model or not chosen_now or model in chosen_now})  # what a model said that is no longer used slows nobody down
    limit = 0 if no_room(workspace) else max(1, sessions.research_config(workspace).parallel - refused_now)
    offered = {m["id"] for m in model_choice.available(workspace.project_root)}
    connection.execute("UPDATE research_task SET seen_at=? WHERE state='RUNNING' AND owner=?", (utc_now(), owner))
    start, gone, reclaimed = [], False, {}
    for session in connection.execute("SELECT id FROM research_session WHERE state IN ('PLANNING','RUNNING') ORDER BY number").fetchall():
        for item in tasks(connection, session["id"], state="RUNNING"):  # its OpenCode went away: the same try begins again
            if _older(item["seen_at"] or item["started_at"], now, SILENT_SECONDS):
                if item["opencode_session_id"]:
                    reclaimed[item["id"]] = item["opencode_session_id"]
                connection.execute("UPDATE research_task SET state='READY', owner='', result='' WHERE id=?", (item["id"],))
        connection.execute("SAVEPOINT one_research")
        try:
            advance(connection, workspace, session["id"])
        except Exception as wrong:  # noqa: BLE001 - a fault in one research is said there, and never stops the others
            connection.execute("ROLLBACK TO one_research")
            if not provider_busy(connection, session["id"], 60, "stuck"):
                sessions._event(connection, session["id"], "stuck", "dridh", detail={"why": f"{type(wrong).__name__}: {wrong}"[:300]})
        connection.execute("RELEASE one_research")
        room = limit - connection.execute("SELECT COUNT(*) FROM research_task WHERE state='RUNNING'").fetchone()[0]
        # One question never takes every agent while others wait: what it has more waits behind theirs.
        first, last, taken = [], [], Counter(t["question"] for t in tasks(connection, session["id"], state="RUNNING") if t["question"])
        early = {q["id"] for q in plan.questions_of(connection, session["id"]) if q["kind"] in questions.WIDE and q["aspect"] in ("wide", "must")}
        for item in sorted(tasks(connection, session["id"], state="READY"), key=lambda t: _turn(t, early)):
            if item["not_before"] and item["not_before"] > utc_now():
                continue
            taken[item["question"]] += 1
            (last if item["question"] and taken[item["question"]] >= max(2, limit) else first).append(item)
        for item in (*first, *last):
            if room <= 0:
                break
            model = _model(connection, session["id"], item["size"])
            if model and offered and model not in offered:
                gone = True
                continue  # it is no longer there: the person is asked which one to use (approvals/research.py); Dridh never swaps it
            connection.execute("UPDATE research_task SET state='RUNNING', owner=?, model=?, starts=starts+1, started_at=?, seen_at=?, opencode_session_id=NULL "
                               "WHERE id=?", (owner, model, utc_now(), utc_now(), item["id"]))
            start.append({"task": item["id"], "session_id": session["id"], "agent": AGENTS[item["role"]], "model": model, "title": _title(session["id"], item),
                          "prompt": prompt(connection, workspace, session["id"], item), "chat": sessions.get(connection, session["id"])["chat"],
                          **({"previous_chat": reclaimed[item["id"]]} if item["id"] in reclaimed else {})})
            room -= 1
    stop = moved + [r[0] for r in connection.execute("SELECT opencode_session_id FROM research_task WHERE state='CANCELLED' AND owner=? AND opencode_session_id IS NOT NULL "
                                             "AND ended_at>?", (owner, (now - timedelta(seconds=120)).isoformat()))]
    working = connection.execute("SELECT COUNT(*) FROM research_task WHERE state='RUNNING'").fetchone()[0]
    later = connection.execute("SELECT COUNT(*) FROM research_task t JOIN research_session s ON s.id=t.session_id WHERE t.state='READY' AND s.state IN "
                               "('PLANNING','RUNNING')").fetchone()[0]
    going = [{"chat": r[0], "starts": r[1], "agent": AGENTS[r[2]]} for r in connection.execute("SELECT opencode_session_id, starts, role FROM research_task WHERE state='RUNNING' AND owner=? "
                                                                       "AND opencode_session_id IS NOT NULL", (owner,))]
    return {"start": start, "interrupt": stop, "running": going, "working": working, "waiting": later, "progress": _progress(connection, workspace, owner),
            "asks": gone or forms.asks_for_models(workspace)}  # a form waits although no agent ended: the plugin posts it now


def _turn(item: dict[str, Any], early: set[str]) -> tuple[int, int]:
    """Small things that others wait for come first: a correction, and sorting. Then what was found is judged before more is looked for: a problem is seen early."""
    if item["told"].startswith((CORRECT, *SORTS)):
        return 0, item["id"]
    if item["role"] == "investigate" and item["question"] in early:  # the options first: other questions build on them
        return 2, item["id"]
    return {"investigate": 3, "challenge": 2}.get(item["role"], 1), item["id"]


def _ask_for_another(connection: sqlite3.Connection, workspace: Any, item: dict[str, Any], why: str) -> None:
    """A model that only refuses for a long time: the person may choose another one. Asked once an hour; Dridh never swaps it, and goes on trying."""
    from dridh.approvals import research as forms

    since = (datetime.now(UTC) - timedelta(minutes=60)).isoformat()
    if connection.execute("SELECT 1 FROM research_session_event WHERE event='model_refuses' AND created_at>? AND json_extract(detail_json, '$.model')=?", (since, item["model"])).fetchone():
        return
    sessions._event(connection, item["session_id"], "model_refuses", "dridh", detail={"model": item["model"], "size": item["size"], "why": why[:200]})
    forms.ask_for_models(workspace, [item["size"]])


def no_room(workspace: Any) -> str:
    """What to tell the person when the disk is almost full: OpenCode cannot save then, and its agents would stop without a word."""
    for place in (Path(workspace.root), Path.home()):
        with contextlib.suppress(OSError):
            if shutil.disk_usage(place).free < ROOM:
                return "waits: the disk is almost full. Make some room; it goes on by itself"
    return ""


def _reopened_open(connection: sqlite3.Connection, session_id: str, open_ids: set[str]) -> list[str]:
    """Open questions that were reopened by a Reviewer, with their concern count (D25)."""
    latest: dict[str, int] = {}
    for row in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='reopened' ORDER BY id", (session_id,)):
        detail = json.loads(row[0])
        qid = str(detail.get("question") or "")
        if qid in open_ids:
            latest[qid] = int(detail.get("concerns") or 0)
    return [f"{qid} reopened: {n} concern{'s' if n != 1 else ''}" for qid, n in latest.items() if n]


def _progress(connection: sqlite3.Connection, workspace: Any, owner: str) -> list[dict[str, str]]:
    """One line for the person's chat about each research this OpenCode works on. It changes only when a step is done, so the chat gets no stream of news;
    who works on what right now is in the status line and the panels."""
    out = []
    for row in connection.execute("SELECT id, chat, state FROM research_session WHERE state IN ('PLANNING','RUNNING') AND chat IS NOT NULL ORDER BY number").fetchall():
        mine = tasks(connection, row["id"], state="RUNNING")
        if full := no_room(workspace):
            out.append({"chat": row["chat"], "line": f"Dridh · {row['id']} · {full}"})
            continue
        if not any(t["owner"] == owner for t in mine):
            continue
        if fault := provider_busy(connection, row["id"], 600, "stuck"):
            out.append({"chat": row["chat"], "line": f"Dridh · {row['id']} · a fault in Dridh: {fault[:160]}. The research goes on without that step. Please report this line on Dridh's GitHub page"})
            continue
        if row["state"] == "PLANNING":
            said = "the plan is being written"
        else:
            now = list(standing(connection, workspace, row["id"]).values())
            settled = sum(q["state"] != "open" for q in now)
            writing = {"write": "the report is being written", "review-report": "the Reviewer reads the report"}
            said = next((writing[t["role"]] for t in mine if t["role"] in writing), "") or f"{sum(q['tries'] > 0 for q in now)} of {len(now)} questions looked into, {settled} settled"
            open_ids = {q["id"] for q in now if q["state"] == "open"}
            if reopened := _reopened_open(connection, row["id"], open_ids):
                said += f" ({'; '.join(reopened[:3])})"
            if plan.rounds(connection, row["id"]):
                said += f" · agents: {agents_used(connection, row['id'])} of {max_agents(connection, row['id'])} used"
        out.append({"chat": row["chat"], "line": f"Dridh · {row['id']} · {said}"})
    return out


def provider_busy(connection: sqlite3.Connection, session_id: str, seconds: int = 120, event: str = "busy") -> str:
    """What the provider said when it refused a moment ago (or, for `stuck`, what went wrong in Dridh); empty when nothing was."""
    row = connection.execute("SELECT json_extract(detail_json, '$.why') FROM research_session_event WHERE session_id=? AND event=? AND created_at>? ORDER BY id DESC LIMIT 1",
                             (session_id, event, (datetime.now(UTC) - timedelta(seconds=seconds)).isoformat())).fetchone()
    return str(row[0]) if row else ""


def _older(moment: str | None, now: datetime, seconds: int) -> bool:
    return bool(moment) and now - datetime.fromisoformat(str(moment).replace("Z", "+00:00")) > timedelta(seconds=seconds)


def _model(connection: sqlite3.Connection, session_id: str, size: str) -> str:
    return "" if size == "chat" else str(json.loads(sessions.get(connection, session_id)["models_json"]).get(size) or "")


def _title(session_id: str, item: dict[str, Any]) -> str:
    place = item["question"].replace("+", " and ") or "the whole"
    what = {"plan": "plan", "investigate": f"{item['question']}, correction" if item["told"].startswith(CORRECT) else f"{item['question']}, try {item['attempt']}", "review": f"review of {place}",
            "write": "report", "review-report": "review of the report", "second": f"sorting the options of {item['question']}" if item["told"] in SORTS else f"second opinion on {item['question']}",
            "challenge": f"what speaks against {place}" if "+" not in item["question"] else f"what speaks against {place} (round {item['attempt']})"}[item["role"]]
    return f"{session_id}: {what}"


def prompt(connection: sqlite3.Connection, workspace: Any, session_id: str, item: dict[str, Any]) -> str:
    """What the agent is told first. Everything else is in the dossier; it is never retold in another agent's words."""
    role, told = item["role"], item["told"].strip()
    if role == "review" and item["question"] and plan.rounds(connection, session_id):
        return _several(connection, session_id, item["question"].split("+"))
    kinds = sessions.kinds(connection, session_id)
    needed = "\n".join(f"- {kind}: " + "; ".join(f"{aspect} ({what})" for aspect, what in questions.ASPECTS[kind].items()) for kind in kinds)
    text = {"plan": f"Write the plan for research {session_id}. Call research.dossier first: it has the person's question in their own words.\n"
                    f"What the plan must find out: each kind with its aspects. One question may find out several (`also`). What the person asks beyond these is a question with the aspect `{questions.ASKED}`:\n{needed}",
            "review": "" if role != "review" else (f"Review question {item['question']} of research {session_id}. Call research.dossier {{question: \"{item['question']}\"}} first." + _new_claims(connection, session_id, item["question"])
                       if item["question"] else f"Every question of research {session_id} is settled. Review the whole of it. Call research.dossier first."
                       + (_last_look(connection, session_id) if plan.rounds(connection, session_id) else "")),
            "write": f"Write the report of research {session_id}. Call research.report.context first.",
            "review-report": f"Review the report of research {session_id}. Call research.report.read first, before anything else."}.get(role, "")
    if told == DOOR:
        missing = (" If a well-known name is missing that this person could end up choosing, add it (research.candidate, with its link)." if plan.rounds(connection, session_id) else "")
        return (f"Research {session_id} collects options, and new names came in. For each, say whether it does what the person asks for. Call research.sort without anything: it gives you the names, "
                "each with what its own page says, and what counts as an option. Check the level against the plan's sentence on what counts as an option: if the plan names approaches or ways of doing it, "
                "a single product or provider is 0; if the plan names products or providers, an approach or way is 0. They cannot replace one another. Judge by that page, not by the name; look nothing else up."
                + missing + " End your turn when all are placed.")
    if told == SORT:
        return (f"Research {session_id} found many options, too many to look into each. Call research.sort without anything: it tells you what the person asked for, gives you the options a page at "
                "a time, and says what to do. You judge by name and description only, and look nothing up.")
    if role == "second":
        return _second(connection, workspace, session_id, json.loads(told))
    if role == "challenge" and plan.rounds(connection, session_id):
        qids = [q for q in str(item["question"]).split("+") if q]
        if len(qids) == 1:
            question = plan.find(connection, session_id, qids[0])
            head = f"Research {session_id}, question {question['id']}: {question['text']}\nDocument-level check (round {item['attempt']} of {DOC_FIX_ROUNDS})."
            read_hint = f"Call research.dossier {{question: \"{question['id']}\"}} first."
        else:
            q_lines = "\n".join(f"- {q}: {plan.find(connection, session_id, q)['text']}" for q in qids)
            head = f"Research {session_id}, document-level fixes and checks (round {item['attempt']} of {DOC_FIX_ROUNDS}) across {', '.join(qids)}:\n{q_lines}"
            read_hint = "Call research.dossier {question} for each question above first. Pass `question` in research.finding and research.note for the specific question you update."
        return (f"{head}\nHandle all of these points together in this single run (what speaks against the answers and any concerns from the whole-document review):\n{told}\n"
                f"{read_hint} You have two searches per question/point, in a place nobody looked yet. Record what you find (research.finding with contradicts true for counter-evidence; "
                "research.disagree when sources contradict; research.withdraw what was wrong). Record clean factual claims only — never put edit instructions ('must be reworded', 'Q14 should ...') or internal IDs (Q5, CAL-051, EV-001) inside a finding's claim; withdraw superseded findings instead. If counter-evidence is not there, say where you looked (research.note, dead_end). "
                "`.git` and `.opencode/dridh` are closed; the history is in research.code.history. Then call research.done with a summary of the answers as they stand now.")
    if role == "challenge":
        question = plan.find(connection, session_id, item["question"])
        return (f"Research {session_id}, question {question['id']}: {question['text']}\nIt seems to be answered. Your task is the opposite: find what would prove the answer wrong. The "
                f"Reviewer names this: {told or 'the strongest case against it'}\nCall research.dossier {{question: \"{question['id']}\"}} first. Look for it in earnest, in a place nobody "
                "looked yet. If you find it, record it (research.finding; research.disagree when sources contradict; research.withdraw what was wrong). If it is not there, "
                "note where you looked (research.note, dead_end). `.git` and `.opencode/dridh` are not part of the project and are closed: the history is in "
                "research.code.history. In a small project, once its files are read there is nowhere else to look. Then call research.done with the answer as it stands now.")
    if role == "investigate" and told.startswith(CORRECT):
        question = plan.find(connection, session_id, item["question"])
        return (f"Research {session_id}, question {question['id']}: {question['text']}\nThe evidence is enough and nothing has to be looked up. The Reviewer found that something is not said "
                f"correctly:\n{told[len(CORRECT):]}\n\nCall research.dossier {{question: \"{question['id']}\"}} first. Correct exactly these points and leave everything else as it is. When a finding itself says it "
                "wrongly, record it anew from the same saved source (research.read, research.finding) and withdraw the wrong one. Then call research.done with the whole answer as it is now: "
                "it takes the place of the one before, and says nothing about the correction.")
    if role == "investigate":
        question = plan.find(connection, session_id, item["question"])
        text = (f"Research {session_id}, question {question['id']}: {question['text']}\nDone when: {question['done_when']}\n"
                f"This is try {item['attempt']} of {tries_of(connection, session_id)}. Call research.dossier {{question: \"{question['id']}\"}} first: it has what is known and what was tried.")
    if told and role == "review-report":
        return (f"{text}\n\nIt was written again because of this:\n{told}\n\nSay for each whether it is solved now (a concern again if not). Raise something new only when the person would "
                "otherwise decide wrongly or cannot read it: this is not the place for further wishes.")
    if role == "investigate":
        text += ("\nThe answer you give at the end is what the person reads under the question. It takes the place of the one before: say the whole answer again as it is now. What you changed, "
                 "and what the Reviewer said, does not belong there.") if item["attempt"] > 1 else ""
    if share_of(item):
        if plan.rounds(connection, session_id):
            from dridh.research import comparison

            aspect = plan.find(connection, session_id, item["question"])["aspect"]
            at_most = comparison.rules(connection, session_id)[2]
            if aspect == "must":
                text += (f"\n\n{told}\n\nYou are the single Investigator for this try: handle every option listed above. For each option, check the must-haves one after the other (research.decide). "
                         f"Once every option is in or out, if more than {at_most} are in, choose the short list (two to {at_most}) with research.decide stage \"short\" in this same try. "
                         "This step is about the must-haves only: no cells, no scores.")
            else:
                text += (f"\n\n{told}\n\nYou are the single Investigator for this try: fill every cell for all finalists listed above.\n"
                         f"The values each criterion takes, exactly as written:\n{comparison.answers_of(connection, session_id)}\nWhat its sources do not say has no value: send `why`, and no value. "
                         "Dridh calculates the scores: write none in your answer.")
            return text
        text += (f"\n\n{told}\n\nThe other options are with others who work at the same time; leave those to them. For the must-haves: decide each of yours in or out "
                 "(the short list is chosen when all are done). For the details: fill every cell of yours.")
        return text
    if told:
        text += "\n\n" + ("What is still missing:\n" if role == "investigate" else "To solve:\n" if item["attempt"] > 1 else "") + told
    return text


def _several(connection: sqlite3.Connection, session_id: str, ids: list[str]) -> str:
    """One review of several questions: each is judged once, so that they get settled."""
    from dridh.research import review

    lines = []
    for qid in ids:
        fresh = review.not_judged(connection, session_id, qid)
        lines.append(f"- {qid}: {plan.find(connection, session_id, qid)['text']} " + (f"Judge {', '.join(fresh)}." if fresh else "Nothing was found; is that important for the decision?"))
    return (f"Review these questions of research {session_id} together. Each is reviewed only this once:\n" + "\n".join(lines) + "\nCall research.dossier {question} for each first. Judge every claim named above. Then "
            "one research.review with your concerns (`place` names the question). Ask for `evidence` only where the person would decide differently with it: that costs the second and last try. A gap that "
            "changes nothing stays a gap; the report says so. Leave `against` out: that comes at the end, for the whole.")


def _last_look(connection: sqlite3.Connection, session_id: str) -> str:
    from dridh.research import review, rounds

    fresh = [f for q in plan.questions_of(connection, session_id) for f in review.not_judged(connection, session_id, q["id"])]
    return ((f"\nNew since the reviews, so judge these: {', '.join(fresh)}." if fresh else "") + f"\nIn `against`, name the one to {rounds.AGAINST} facts the whole answer rests on, each with its question and the "
            f"one thing that, if found, would prove it wrong. Collect ALL document-level concerns together: a single Investigator handles all concerns and counter-evidence in at most {DOC_FIX_ROUNDS} document-level fix rounds.")


def _new_claims(connection: sqlite3.Connection, session_id: str, question: str) -> str:
    """A later review is about what is new; what was judged stands."""
    from dridh.research import review

    asked = plan.find(connection, session_id, question)
    if asked["aspect"] == "wide" and asked["kind"] in questions.WIDE:
        return ("\nThis one asks only for the names. A script counts the searches, and what each name can do is proven in the next question, so neither is a concern here. Judge one thing: "
                "is a well-known name missing that the person could end up choosing? If so, add it yourself (research.candidate, with its link) and raise no concern for it.")

    few = ("\nThe short list is short on purpose: the options that are in but not on it met the must-haves and fit less well, and are not looked at closely. That they are not in the details is no "
           "concern. Only when one of them clearly fits the person's case better than one on the list, name both and say why.") if asked["aspect"] in ("must", "deep") and asked["kind"] in questions.COMPARES else ""
    fresh, all_of_them = review.not_judged(connection, session_id, question), review.to_judge(connection, session_id, question)
    if len(fresh) == len(all_of_them):
        return few + (f"\nJudge these claims; the answer rests on them: {', '.join(fresh)}." if asked["aspect"] == "must" and few else "")
    return few + (f"\nNew since the last review: {', '.join(fresh) or 'no claim, only the answer'}. Judge these. The others were judged already: give a verdict on one again only when what is new changes it.")


def _second(connection: sqlite3.Connection, workspace: Any, session_id: str, finding_ids: list[str]) -> str:
    from dridh.research import findings, review

    claims = review.quotes_of(connection, workspace, [findings.get_finding(connection, session_id, f) for f in finding_ids])
    return "\n\n".join([
        "Give a second opinion on these claims. Judge only what stands below; look at nothing else. For each: how likely (0 to 1) is it that the quoted words, "
        "read in their place in the source, prove the claim? Then call research.second {answers: [{finding, probability}]} once and end your turn.",
        *(f"{c['finding_id']}: {c['claim']}\n" + review.shown(c["quotes"]) + (f"\nReasoning given: {c['reasoning']}" if c["reasoning"] else "")
          for c in claims)])


def began(connection: sqlite3.Connection, task_id: int, opencode_session: str) -> None:
    """The conversation Dridh opened for the task."""
    connection.execute("UPDATE research_task SET opencode_session_id=?, seen_at=? WHERE id=? AND state='RUNNING'", (opencode_session, utc_now(), task_id))


def done(connection: sqlite3.Connection, task_id: int, result: str, actor: str) -> None:
    """The agent finished its task (``research.done``, a plan, a review or a report)."""
    item = task(connection, task_id)
    if item["state"] != "RUNNING":
        return
    connection.execute("UPDATE research_task SET state='DONE', result=?, ended_at=? WHERE id=?", (result, utc_now(), task_id))
    append_ledger(connection, "RESEARCH_TASK_DONE", actor, {"session_id": item["session_id"], "task": task_id, "role": item["role"], "question": item["question"]})


def count(connection: sqlite3.Connection, item: dict[str, Any], totals: dict[str, float]) -> None:
    """What the conversation has used so far; only what is new since the last count is added. Shown, never a limit."""
    for kind, total in totals.items():
        known = connection.execute("SELECT COALESCE(SUM(amount), 0) FROM research_usage WHERE task_id=? AND kind=?", (item["id"], kind)).fetchone()[0]
        base = known if item["starts"] <= 1 else 0  # a second conversation of the same task counts from zero
        if total > base:
            connection.execute("INSERT INTO research_usage (session_id, task_id, kind, amount, recorded_at) VALUES (?, ?, ?, ?, ?)",
                               (item["session_id"], item["id"], kind, total - base, utc_now()))


def _fail_task(connection: sqlite3.Connection, item: dict[str, Any], why: str) -> dict[str, Any]:
    """End a task cleanly as FAILED once its hard retry limit is reached, and notify the person."""
    reason = f"Failed after {item['starts']} starts: {why[:800]}"
    connection.execute("UPDATE research_task SET state='FAILED', owner='', result=?, ended_at=? WHERE id=?", (reason, utc_now(), item["id"]))
    sessions._event(connection, item["session_id"], "task_failed", "dridh", detail={"task": item["id"], "role": item["role"], "question": item["question"], "starts": item["starts"], "why": why[:300]})
    append_ledger(connection, "RESEARCH_TASK_FAILED", "dridh", {"session_id": item["session_id"], "task": item["id"], "role": item["role"], "question": item["question"], "starts": item["starts"]})
    return {"waits": 0, "failed": True}


def ended(connection: sqlite3.Connection, opencode_session: str, outcome: str, detail: str) -> dict[str, Any]:
    """The turn of a conversation ended. A task that is still running then was not finished by its agent: it is asked to go on once or
    twice; if it still ends nothing, the try is over. A failed turn is not its fault: it begins again up to MAX_RESTARTS times."""
    item = of_conversation(connection, opencode_session)
    if item is None or item["state"] != "RUNNING":
        return {"go_on": None}
    if outcome != "succeeded":
        return {"go_on": None, **put_back(connection, item, detail or outcome)}
    nudged = connection.execute("SELECT COUNT(*) FROM research_session_event WHERE session_id=? AND event='nudged' AND json_extract(detail_json, '$.task')=?",
                                (item["session_id"], item["id"])).fetchone()[0]
    if nudged < 2:
        sessions._event(connection, item["session_id"], "nudged", "dridh", detail={"task": item["id"]})
        return {"go_on": {"plan": "The plan is not recorded yet. Record it with research.plan.",
                          "challenge": "Go on looking for what speaks against the answer. When you found it, or there is nowhere new to look, call research.done.",
                          "investigate": "Go on with your question. When it is answered, or there is nowhere new to look, call research.done.",
                          "review": "The review is not recorded yet. Record it with research.review.",
                          "write": "The report is not written yet. Send it with research.report.write.",
                          "review-report": "The review is not recorded yet. Record it with research.report.review.",
                          "second": "The options are not sorted yet. Go on with research.sort." if item["told"] in SORTS else "Your answers are not recorded yet. Send them with research.second."}[item["role"]]}
    if item["told"] == DOOR and item["starts"] >= SORT_STARTS:  # what it did not place counts as an option: later steps look closer
        from dridh.research import comparison

        sessions._event(connection, item["session_id"], "sorted", "dridh", detail={"task": item["id"], "marks": {c["key"]: 1 for c in comparison.not_seen(connection, item["session_id"])}})
        done(connection, item["id"], "", "dridh")
        return {"go_on": None}
    if item["told"] == SORT and item["starts"] >= SORT_STARTS:  # it does not come to an end: the marks it gave decide
        from dridh.research import comparison

        comparison.finish_sort(connection, item["session_id"], item["id"])
        done(connection, item["id"], "", "dridh")
        return {"go_on": None}
    if item["role"] in LOOKING:
        done(connection, item["id"], "It ended its turn without saying what is missing.", "dridh")
        return {"go_on": None}
    if item["starts"] >= MAX_EMPTY_RETRIES:
        return {"go_on": None, **_fail_task(connection, item, NO_RESULT)}
    connection.execute("UPDATE research_task SET state='READY', owner='', result=?, not_before=? WHERE id=?",
                       (NO_RESULT, (datetime.now(UTC) + timedelta(seconds=min(900, 30 * item["starts"]))).isoformat(), item["id"]))
    return {"go_on": None}


def put_back(connection: sqlite3.Connection, item: dict[str, Any], why: str) -> dict[str, Any]:
    """Something outside the agent failed: the same try begins again, a little later each time, up to MAX_RESTARTS times."""
    if item["starts"] >= MAX_RESTARTS:
        return _fail_task(connection, item, why)
    wait = min(900, 20 * 2 ** max(0, item["starts"] - 1))
    connection.execute("UPDATE research_task SET state='READY', owner='', result=?, not_before=? WHERE id=?",
                       (why[:1000], (datetime.now(UTC) + timedelta(seconds=wait)).isoformat(), item["id"]))
    sessions._event(connection, item["session_id"], "waits", "dridh", detail={"task": item["id"], "why": why[:500], "seconds": wait})
    return {"waits": wait}


def plan_done(connection: sqlite3.Connection, session_id: str) -> None:
    for item in tasks(connection, session_id, role="plan"):
        if item["state"] == "RUNNING":
            done(connection, item["id"], "", "dridh")
