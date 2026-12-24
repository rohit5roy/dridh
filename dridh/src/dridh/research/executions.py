"""Connecting OpenCode's execution events to research sessions (RESEARCH.md §3.2).

**Principle:** only a terminal event that can be unambiguously paired with its execution establishes that execution's
outcome. Timestamps, session summaries and uncorrelated tool calls are not substitutes.

* **Correlation.** A research session is bound to the OpenCode session its Researcher runs in (learned from the bridge
  request). Events for unbound OpenCode sessions are ignored.
* **The active execution** is identified by its ``session.execution.started`` event (ID and per-session sequence
  number). Its ``time.idle`` observation at the first research operation is recorded for pairing operations.
* **Pairing a terminal event** (``succeeded``, ``failed``, ``interrupted``) with the active execution needs all of:
  its sequence number is after the start; the event history between them is continuous (the plugin reports
  ``continuous_from``: the lowest sequence number since which its cursor for that session saw every durable event,
  live or replayed); no other ``started`` and no earlier terminal in between; the execution not already paired.
  OpenCode's event stream is volatile (a busy moment cuts a subscriber off), so there is a second proof of the same
  thing: OpenCode's own ``time.busy``, the start of the conversation's latest execution. Read after the start and again
  after the end, the same value means that no other execution came between them. With it, OpenCode's recorded ``outcome``
  also settles an execution whose terminal event itself was missed.
* **Pairing an operation** compares the ``time.idle`` observation (``value``, ``unset`` or ``unavailable``) with the one
  recorded at the execution's first operation: equal values or both unset mean the same execution; anything else
  settles the recorded execution (paired terminal, else ``unknown``) and, unless that was a paired success, refuses the
  operation, which then writes nothing.
* **Idempotent, first reason wins.** Transitions happen only from OPEN; a duplicate sequence number is ignored; the one
  refinement is ``outcome_unknown`` → the reason of a correctly paired recovered terminal for that same execution.
* Every signal is logged with its source and what was concluded.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime
from typing import Any

from dridh.common.errors import ErrorCode
from dridh.research import sessions
from dridh.state.store import canonical_json, utc_now

TERMINALS = {"session.execution.succeeded": "succeeded", "session.execution.failed": "failed",
             "session.execution.interrupted": "interrupted"}
STARTED = "session.execution.started"
STEP_ENDED = "session.step.ended"  # one model step, with the tokens and cost OpenCode reports for it
HELD = "held: not bound yet"
ACTOR = "dridh:executions"


def _log(connection: sqlite3.Connection, *, session_id: str | None, opencode_session_id: str, type_: str, source: str,
         conclusion: str, seq: int | None = None, event_id: str | None = None, continuous_from: int | None = None,
         detail: dict[str, Any] | None = None) -> None:
    connection.execute("INSERT INTO research_signal (session_id, opencode_session_id, seq, event_id, type, source, "
                       "continuous_from, detail_json, conclusion, received_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, opencode_session_id, seq, event_id, type_, source, continuous_from,
                        canonical_json(detail or {}), conclusion, utc_now()))


def bound_session(connection: sqlite3.Connection, opencode_session_id: str) -> str | None:
    row = connection.execute("SELECT session_id FROM research_binding WHERE opencode_session_id=? ORDER BY id DESC LIMIT 1",
                             (opencode_session_id,)).fetchone()
    return None if row is None else row[0]


def bind(connection: sqlite3.Connection, session_id: str, opencode_session_id: str, agent: str) -> None:
    if bound_session(connection, opencode_session_id) != session_id:
        connection.execute("INSERT INTO research_binding (session_id, opencode_session_id, agent, bound_at) VALUES (?, ?, ?, ?)",
                           (session_id, opencode_session_id, agent, utc_now()))


def _active(connection: sqlite3.Connection, session_id: str, opencode_session_id: str) -> sqlite3.Row | None:
    return connection.execute("SELECT * FROM research_execution WHERE session_id=? AND opencode_session_id=? AND active=1 "
                              "ORDER BY id DESC LIMIT 1", (session_id, opencode_session_id)).fetchone()


def _seen(connection: sqlite3.Connection, opencode_session_id: str, seq: int) -> bool:
    return connection.execute("SELECT 1 FROM research_signal WHERE opencode_session_id=? AND seq=? AND conclusion NOT LIKE "
                              "'ignored:%' AND source IN ('live','replay')", (opencode_session_id, seq)).fetchone() is not None


def _settle(connection: sqlite3.Connection, execution: sqlite3.Row, outcome: str, *, source: str,
            detail: str | None = None, paired_seq: int | None = None) -> None:
    """Record an execution's outcome and apply it to the session (only from OPEN; first reason wins)."""
    connection.execute("UPDATE research_execution SET outcome=?, outcome_detail=?, outcome_source=?, paired_seq=?, active=0, "
                       "settled_at=? WHERE id=?", (outcome, detail, source, paired_seq, utc_now(), execution["id"]))
    session_id = execution["session_id"]
    if outcome == "succeeded":
        return
    reason = {"unknown": "outcome_unknown", "failed": "failed", "interrupted": "interrupted"}[outcome]
    sessions.pause(connection, session_id, reason, ACTOR, detail=detail, execution_id=execution["id"])


def _between(connection: sqlite3.Connection, opencode_session_id: str, low: int, high: int) -> list[sqlite3.Row]:
    return connection.execute("SELECT type, seq FROM research_signal WHERE opencode_session_id=? AND seq>? AND seq<? AND "
                              "source IN ('live','replay') AND conclusion NOT LIKE 'ignored:%'",
                              (opencode_session_id, low, high)).fetchall()


def on_event(connection: sqlite3.Connection, *, opencode_session_id: str, type_: str, seq: int, event_id: str,
             continuous_from: int | None, source: str = "live", data: dict[str, Any] | None = None,
             totals: dict[str, Any] | None = None, turn: dict[str, Any] | None = None) -> dict[str, Any]:
    """Apply one execution event forwarded by the plugin. Call inside a write transaction. ``totals`` is the
    conversation's whole usage as OpenCode keeps it, read after the event: it settles what missed events held."""
    turn = turn or {}
    if type_ == STARTED and turn.get("busy") is not None:
        data = {**(data or {}), "busy": turn["busy"]}  # kept with the start: which execution this one is
    session_id = bound_session(connection, opencode_session_id)
    fresh = session_id is not None and not _seen(connection, opencode_session_id, seq)
    lost = fresh and _lost_since_last(connection, opencode_session_id, continuous_from)
    result = _apply_event(connection, opencode_session_id=opencode_session_id, type_=type_, seq=seq, event_id=event_id,
                          continuous_from=continuous_from, source=source, data=data, totals=None if lost else totals,
                          turn=turn)
    if session_id is not None and fresh:
        _settle_usage(connection, session_id, opencode_session_id, totals, lost=lost)
    return result


GAP, SETTLED = "usage.gap", "usage.settled"  # signals: what became of a possible loss, per conversation


def _settle_usage(connection: sqlite3.Connection, session_id: str, opencode_session_id: str, totals: dict[str, Any] | None,
                  *, lost: bool) -> None:
    """After a possible loss, count what was missed from OpenCode's own total of the conversation; only when there is no
    usable total is the usage recorded as possibly incomplete."""
    last = _last_settling(connection, opencode_session_id)
    if not lost and last is None:
        return
    counted, whole = _counted(connection, opencode_session_id), _whole(totals)
    # a total below what was reported is not the whole conversation: it proves nothing
    if whole is None or whole[0] < counted[0] or whole[1] < counted[1] - 1e-6:
        if lost:
            sessions.record_usage_gap(connection, session_id)
            _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_=GAP, source="read",
                 conclusion="a lost event may have been a model step")
        return
    missed = [max(0.0, w - c) for w, c in zip(whole, counted, strict=True)]
    if last == SETTLED and not lost and missed[0] < 1 and missed[1] < 1e-6:
        return
    sessions.record_usage_settled(connection, session_id, tokens=missed[0], cost=missed[1], cache_read=missed[2])
    _log_settled(connection, session_id, opencode_session_id, missed, "counted from the conversation's total")
    if _open_gaps(connection, session_id):  # another conversation of this research still has one
        sessions.record_usage_gap(connection, session_id)


def _last_settling(connection: sqlite3.Connection, opencode_session_id: str) -> str | None:
    row = connection.execute("SELECT type FROM research_signal WHERE opencode_session_id=? AND type IN (?, ?) ORDER BY id DESC LIMIT 1",
                             (opencode_session_id, GAP, SETTLED)).fetchone()
    return None if row is None else row["type"]


def _log_settled(connection: sqlite3.Connection, session_id: str, opencode_session_id: str, figures: list[float], conclusion: str) -> None:
    _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_=SETTLED, source="read",
         detail=dict(zip(("tokens", "cost", "cache_read"), figures, strict=True)), conclusion=conclusion)


def _whole(totals: dict[str, Any] | None) -> list[float] | None:
    """The conversation's total as (tokens, cost, cache reads), or None when it is not all there."""
    tokens, cache_read, cost = step_usage(totals or {})
    return None if tokens is None or not tokens[1] or cost is None else [tokens[0], cost, cache_read or 0.0]


def _counted(connection: sqlite3.Connection, opencode_session_id: str) -> list[float]:
    """What is accounted for in this conversation: every step seen once, and what was settled from an earlier total."""
    steps: dict[int, dict[str, Any]] = {}
    out = [0.0, 0.0, 0.0]
    for row in connection.execute("SELECT seq, type, detail_json FROM research_signal WHERE opencode_session_id=? AND type IN (?, ?) ORDER BY id",
                                  (opencode_session_id, STEP_ENDED, SETTLED)):
        detail = json.loads(row["detail_json"] or "{}")
        if row["type"] == SETTLED:
            out = [a + float(detail.get(k) or 0) for a, k in zip(out, ("tokens", "cost", "cache_read"), strict=True)]
        elif detail or row["seq"] not in steps:  # a step adopted at the binding is logged again, without its figures
            steps[row["seq"]] = detail
    for detail in steps.values():
        tokens, cache_read, cost = step_usage(detail)
        out = [out[0] + (tokens[0] if tokens else 0), out[1] + (cost or 0), out[2] + (cache_read or 0)]
    return out


def _twice(connection: sqlite3.Connection, opencode_session_id: str, totals: dict[str, Any] | None, step: list[float]) -> list[float]:
    """How much of this step an earlier total held already (it was read after the step ended, before its event came)."""
    whole = _whole(totals) if _last_settling(connection, opencode_session_id) == SETTLED else None
    if whole is None:
        return [0.0, 0.0, 0.0]
    counted = _counted(connection, opencode_session_id)
    return [min(s, max(0.0, c + s - w)) for s, c, w in zip(step, counted, whole, strict=True)]


def _open_gaps(connection: sqlite3.Connection, session_id: str) -> bool:
    return connection.execute("SELECT 1 FROM research_signal s WHERE session_id=? AND type=? AND id=(SELECT MAX(id) FROM "
                              "research_signal t WHERE t.opencode_session_id=s.opencode_session_id AND t.type IN (?, ?))",
                              (session_id, GAP, GAP, SETTLED)).fetchone() is not None


def _apply_event(connection: sqlite3.Connection, *, opencode_session_id: str, type_: str, seq: int, event_id: str,
                 continuous_from: int | None, source: str, data: dict[str, Any] | None,
                 totals: dict[str, Any] | None, turn: dict[str, Any]) -> dict[str, Any]:
    data = data or {}
    session_id = bound_session(connection, opencode_session_id)
    if session_id is None:
        # the turn starts (and its first model steps end) before its first research call binds it: held, and adopted
        # when the binding comes
        if type_ == STARTED or type_ in TERMINALS or type_ == STEP_ENDED:
            if not _seen(connection, opencode_session_id, seq):
                _log(connection, session_id=None, opencode_session_id=opencode_session_id, type_=type_, source=source,
                     seq=seq, event_id=event_id, continuous_from=continuous_from, detail=data, conclusion=HELD)
        return {"applied": False, "conclusion": "not bound to a research session"}

    def done(conclusion: str, **extra: Any) -> dict[str, Any]:
        _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_=type_, source=source,
             seq=seq, event_id=event_id, continuous_from=continuous_from, detail=data, conclusion=conclusion)
        return {"applied": not conclusion.startswith("ignored:"), "conclusion": conclusion, **extra}

    if _seen(connection, opencode_session_id, seq):
        return {"applied": False, "conclusion": "ignored: already applied"}
    if type_ == STEP_ENDED:
        tokens, cache_read, cost = step_usage(data)
        twice = _twice(connection, opencode_session_id, totals, [tokens[0] if tokens else 0.0, cost or 0.0, cache_read or 0.0])
        if any(twice):
            _log_settled(connection, session_id, opencode_session_id, [-figure for figure in twice], "already in the conversation's total")
        sessions.record_step_usage(connection, session_id, tokens and (tokens[0] - twice[0], tokens[1]), None if cost is None else cost - twice[1],
                                   cache_read=None if cache_read is None else cache_read - twice[2])
        return done("usage recorded" if tokens is not None and tokens[1] and cost is not None else "usage recorded in part")
    if type_ == STARTED:
        previous = _active(connection, session_id, opencode_session_id)
        if previous is not None and previous["outcome"] is None and previous["started_seq"] is not None:
            _settle(connection, previous, "unknown", source=source, detail="a new execution started before its end was seen")
        elif previous is not None and previous["started_seq"] is None:  # operations seen before the start arrived
            connection.execute("UPDATE research_execution SET started_event_id=?, started_seq=? WHERE id=?",
                               (event_id, seq, previous["id"]))
            return done("start recorded for the running execution")
        connection.execute("INSERT INTO research_execution (session_id, opencode_session_id, started_event_id, started_seq, "
                           "created_at) VALUES (?, ?, ?, ?, ?)", (session_id, opencode_session_id, event_id, seq, utc_now()))
        return done("execution started")
    if type_ not in TERMINALS:
        return done("ignored: not an execution event")
    outcome = TERMINALS[type_]
    detail = (data.get("reason") if outcome == "interrupted" else
              (data.get("error") or {}).get("message") if outcome == "failed" else None)
    candidates = connection.execute("SELECT * FROM research_execution WHERE session_id=? AND opencode_session_id=? AND "
                                    "started_seq IS NOT NULL AND started_seq < ? ORDER BY started_seq DESC LIMIT 1",
                                    (session_id, opencode_session_id, seq)).fetchall()
    if not candidates:
        return done("ignored: no execution started before it")
    execution = candidates[0]
    if execution["paired_seq"] is not None:
        return done("ignored: that execution is already paired")
    continuous = (continuous_from is not None and continuous_from <= execution["started_seq"]) or _same_turn(connection, execution, turn)
    interleaved = [r for r in _between(connection, opencode_session_id, execution["started_seq"], seq)
                   if r["type"] == STARTED or r["type"] in TERMINALS]
    if not continuous or interleaved:
        why = "the event history has a gap" if not continuous else "another execution event lies in between"
        if execution["active"] and execution["outcome"] is None:
            _settle(connection, execution, "unknown", source=source, detail=f"terminal event not paired: {why}")
        return done(f"ignored: not paired ({why})")
    if execution["active"] or execution["outcome"] is None:
        _settle(connection, execution, outcome, source=source, detail=detail, paired_seq=seq)
        return done(f"paired: {outcome}")
    if execution["outcome"] == "unknown":  # the one refinement: a recovered terminal for that same execution
        connection.execute("UPDATE research_execution SET outcome=?, outcome_detail=?, outcome_source=?, paired_seq=?, "
                           "settled_at=? WHERE id=?", (outcome, detail, source, seq, utc_now(), execution["id"]))
        reason = {"succeeded": "awaiting_resume", "failed": "failed", "interrupted": "interrupted"}[outcome]
        refined = sessions.refine(connection, session_id, execution["id"], reason, ACTOR, detail)
        return done(f"refined: {outcome}" + ("" if refined else " (history only; the session has moved on)"))
    return done("ignored: that execution already has an outcome")


def _same_turn(connection: sqlite3.Connection, execution: sqlite3.Row, turn: dict[str, Any]) -> bool:
    """Whether the conversation's latest execution, by OpenCode's own record, still is this one."""
    if turn.get("busy") is None or execution["started_seq"] is None:
        return False
    kept = [json.loads(r[0] or "{}").get("busy") for r in connection.execute(
        "SELECT detail_json FROM research_signal WHERE opencode_session_id=? AND type=? AND seq=?",
        (execution["opencode_session_id"], STARTED, execution["started_seq"]))]
    return turn["busy"] in [busy for busy in kept if busy is not None]


def step_usage(data: dict[str, Any]) -> tuple[tuple[float, bool] | None, float | None, float | None]:
    """The counted tokens, the cache reads and the cost (USD) of one model step, as OpenCode reports them.

    Counted tokens are input + output + reasoning + cache write: what the model actually processed anew. Cache reads
    are reported separately (they are cheap and, with most of a long context cached, they would otherwise use up the
    budget several times over while little research happened) and are never added to the total. The completeness rule
    is unchanged: a step is complete only when all five parts were reported, so a missing part is never taken for 0.
    None stands for what is missing or not a plain non-negative number."""
    def number(value: Any) -> float | None:
        return float(value) if isinstance(value, int | float) and not isinstance(value, bool) and 0 <= value < 1e12 else None

    raw = data.get("tokens") if isinstance(data.get("tokens"), dict) else None
    tokens = cache_read = None
    if raw is not None:
        cache = raw.get("cache") if isinstance(raw.get("cache"), dict) else {}
        counted = [number(raw.get(k)) for k in ("input", "output", "reasoning")] + [number(cache.get("write"))]
        every = [*counted, number(cache.get("read"))]
        given = [p for p in counted if p is not None]
        cache_read = number(cache.get("read"))
        tokens = (sum(given), all(p is not None for p in every)) if given else None
    return tokens, cache_read, number(data.get("cost"))


def _lost_since_last(connection: sqlite3.Connection, opencode_session_id: str, continuous_from: int | None) -> bool:
    """Whether events of this conversation may have been lost since the last one Dridh saw: the plugin saw every event
    only from ``continuous_from``, which is past the next number after the last one recorded."""
    last = connection.execute("SELECT MAX(seq) FROM research_signal WHERE opencode_session_id=? AND source IN ('live','replay')",
                              (opencode_session_id,)).fetchone()[0]
    return last is not None and (continuous_from is None or continuous_from > last + 1)


def on_tool_abort(connection: sqlite3.Connection, session_id: str, opencode_session_id: str | None) -> None:
    """The abort signal of a dridh_research call: the operation was rolled back by its caller; pause as interrupted."""
    _log(connection, session_id=session_id, opencode_session_id=opencode_session_id or "", type_="tool.abort",
         source="tool", conclusion="paused: interrupted")
    sessions.pause(connection, session_id, "interrupted", ACTOR, detail="the research call was aborted")


def _held_start(connection: sqlite3.Connection, opencode_session_id: str) -> tuple[str, int] | None:
    """The start of the turn now running in this conversation, if it arrived before the binding: the latest held
    ``started`` with no held terminal after it (a turn that already ended is not this one)."""
    rows = connection.execute("SELECT event_id, seq, type FROM research_signal WHERE opencode_session_id=? AND session_id IS NULL "
                              "AND conclusion=? AND seq IS NOT NULL ORDER BY seq DESC", (opencode_session_id, HELD)).fetchall()
    for event_id, seq, type_ in rows:
        if type_ in TERMINALS:
            return None
        if type_ == STARTED:
            return (event_id, seq)
    return None


def _held_steps(connection: sqlite3.Connection, opencode_session_id: str, started_seq: int | None) -> list[sqlite3.Row]:
    """The model steps held before the binding that belong to the turn now running: after its held start, or, with no
    start seen, after the last held end of a turn."""
    rows = connection.execute("SELECT event_id, seq, type, detail_json FROM research_signal WHERE opencode_session_id=? AND "
                              "session_id IS NULL AND conclusion=? AND seq IS NOT NULL ORDER BY seq", (opencode_session_id, HELD)).fetchall()
    floor = started_seq if started_seq is not None else max((r["seq"] for r in rows if r["type"] in TERMINALS), default=-1)
    return [r for r in rows if r["type"] == STEP_ENDED and r["seq"] > floor]


def _same(first_state: str | None, first_value: int | None, state: str, value: int | None) -> bool | None:
    """True: the same execution; False: it ended; None: cannot be established (unavailable)."""
    if first_state == "unavailable" or state == "unavailable":
        return None
    if first_state == "value" and state == "value":
        return first_value == value
    if first_state == "unset" and state == "unset":
        return True
    return False


def on_operation(connection: sqlite3.Connection, *, session_id: str, opencode_session_id: str, agent: str,
                 idle: dict[str, Any] | None) -> None:
    """Pair a research operation with the session's active execution, before the operation runs.

    Raises (and the caller writes nothing) when the recorded execution had ended without a paired success."""
    was_bound = bound_session(connection, opencode_session_id) is not None
    bind(connection, session_id, opencode_session_id, agent)
    observation = idle or {"state": "unavailable"}
    state, value = observation.get("state"), observation.get("value")
    if state not in ("value", "unset", "unavailable") or (state == "value" and not isinstance(value, int)):
        state, value = "unavailable", None
    execution = _active(connection, session_id, opencode_session_id)
    if execution is None:
        # only at the binding: what was held before it belongs to this turn (later turns are bound from their start)
        started = None if was_bound else _held_start(connection, opencode_session_id)
        now = utc_now()
        connection.execute("INSERT INTO research_execution (session_id, opencode_session_id, started_event_id, started_seq, "
                           "idle_first_state, idle_first_value, created_at, first_operation_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (session_id, opencode_session_id, started[0] if started else None,
                            started[1] if started else None, state, value, now, now))
        if started:
            _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_=STARTED,
                 source="operation", seq=started[1], event_id=started[0], conclusion="held start adopted at binding")
        if not was_bound:
            for held in _held_steps(connection, opencode_session_id, started[1] if started else None):
                tokens, cache_read, cost = step_usage(json.loads(held["detail_json"]))
                sessions.record_step_usage(connection, session_id, tokens, cost, cache_read=cache_read)
                _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_=STEP_ENDED,
                     source="operation", seq=held["seq"], event_id=held["event_id"], conclusion="held usage adopted at binding")
        return
    if execution["first_operation_at"] is None:  # the turn's start arrived first; research time counts from here
        connection.execute("UPDATE research_execution SET first_operation_at=? WHERE id=?", (utc_now(), execution["id"]))
    if execution["idle_first_state"] is None:
        connection.execute("UPDATE research_execution SET idle_first_state=?, idle_first_value=? WHERE id=?",
                           (state, value, execution["id"]))
        return
    same = _same(execution["idle_first_state"], execution["idle_first_value"], state, value)
    if same:
        return
    why = "the conversation's idle time is unavailable" if same is None else "the recorded execution has ended"
    _settle(connection, execution, "unknown", source="operation", detail=why)
    _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_="operation", source="operation",
         conclusion=f"settled unknown: {why}", detail={"idle": observation})
    from dridh.state.store import RecordedRefusal

    raise RecordedRefusal(ErrorCode.INVALID_TRANSITION, "The Researcher's earlier turn ended without a recorded outcome, so "
                     "the session is paused and this operation was refused.", details=(why,),
                     recovery="The person resumes it from the research card in their chat (/dridh-research), or with the panel's Resume; nothing was written.")


def reconcile(connection: sqlite3.Connection, *, opencode_session_id: str, idle: dict[str, Any] | None,
              busy: int | None = None, now: datetime | None = None, turn_limit_minutes: int | None = None,
              turn: dict[str, Any] | None = None) -> dict[str, Any]:
    """After plugin setup, a re-subscription or a gap, once any replay has been applied: decide what an activity read
    can prove. OpenCode's recorded outcome counts when it belongs to this execution. Only ``idle`` unchanged keeps the execution running (within the turn time limit); everything else that is
    not a paired terminal event settles it as ``unknown``."""
    session_id = bound_session(connection, opencode_session_id)
    if session_id is None:
        return {"conclusion": "not bound"}
    execution = _active(connection, session_id, opencode_session_id)
    if execution is None or execution["outcome"] is not None:
        _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_="reconcile", source="read",
             conclusion="nothing to reconcile")
        return {"conclusion": "nothing to reconcile"}
    turn = turn or {}
    if turn.get("outcome") in TERMINALS.values() and turn.get("idle") is not None and _same_turn(connection, execution, turn) \
            and turn["idle"] >= turn["busy"]:
        _settle(connection, execution, turn["outcome"], source="read", detail=None if turn["outcome"] == "succeeded" else "its end was read from OpenCode")
        _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_="reconcile", source="read",
             conclusion=f"settled {turn['outcome']}: OpenCode's record of this execution", detail=turn)
        return {"conclusion": f"settled: {turn['outcome']}"}
    observation = idle or {"state": "unavailable"}
    same = _same(execution["idle_first_state"], execution["idle_first_value"], observation.get("state", "unavailable"),
                 observation.get("value"))
    limit = turn_limit_minutes or sessions.research_config_budget(connection, session_id)["max_turn_minutes"]
    age = ((now or datetime.now(UTC)) - datetime.fromisoformat(execution["created_at"])).total_seconds() / 60
    if execution["idle_first_state"] is None:
        conclusion = "not established: no recorded values"
    elif same is True and (busy is None or execution["busy_first"] is None or busy == execution["busy_first"]):
        if age <= limit:
            _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_="reconcile",
                 source="read", conclusion="still running: idle unchanged", detail={"idle": observation})
            return {"conclusion": "still running"}
        conclusion = "not established: no terminal event within the turn time limit"
    elif same is None:
        conclusion = "not established: idle unavailable"
    else:
        conclusion = ("not established: idle changed, and OpenCode's latest outcome may belong to a later turn")
    _settle(connection, execution, "unknown", source="read", detail=conclusion)
    _log(connection, session_id=session_id, opencode_session_id=opencode_session_id, type_="reconcile", source="read",
         conclusion=f"settled unknown: {conclusion}", detail={"idle": observation, "busy": busy})
    return {"conclusion": conclusion}


def history(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [dict(r) for r in connection.execute("SELECT id, opencode_session_id, started_seq, outcome, outcome_detail, "
                                                "outcome_source, active, created_at, settled_at FROM research_execution "
                                                "WHERE session_id=? ORDER BY id", (session_id,))]
