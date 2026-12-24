"""Research sessions (RESEARCH.md §3, §3.2, §8.4, §11).

One stored state with a reason; everything the panels show is derived from it:

=========  ==================  =====================================================================
OPEN       —                   active (running while a Researcher turn is in progress)
PAUSED     budget              a limit was reached (§11)
PAUSED     stopped             the person stopped it
PAUSED     interrupted         OpenCode interrupted the turn (user, shutdown, superseded, inactivity)
PAUSED     failed              the turn failed (the error is kept, redacted)
PAUSED     outcome_unknown     an execution event was missed and could not be recovered
PAUSED     awaiting_resume     a recovered successful turn; waiting for the person to resume
CLOSED     —                   ended by the person, read-only
=========  ==================  =====================================================================

A transition happens only from OPEN, and the first reason wins: later signals are logged but never replace it, with
one exception, ``outcome_unknown`` refined by a correctly paired recovered terminal event (executions.py). Stop,
resume and close are human-only; the Researcher's only lifecycle operation is pausing itself at a budget limit.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.config.dridh_yaml import ResearchConfig
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

FIRST_RELEASE_MODES = ("codebase", "problem")
WEB_MODES = ("build_vs_buy",)  # R8: needs a configured search provider
GENERAL_MODES = ("comparison", "technology", "feasibility")  # R9
MARKET_MODES = ("market", "competitive")  # R9, web
ALL_MODES = (*FIRST_RELEASE_MODES, *WEB_MODES, *GENERAL_MODES, *MARKET_MODES)
SOURCES = ("web", "code", "provided")  # where a session's evidence comes from: public web pages, this code, the person
IMPLIED_SOURCES = {"codebase": ("code",), "problem": ("code",), "build_vs_buy": ("web",), "market": ("web",),
                   "competitive": ("web",)}  # comparison, technology and feasibility say theirs
WEB_SETUP = ("Start Docker (Dridh then runs its own SearXNG for web search), or choose “Prepare it without Docker” in /dridh-actions; or "
             "add a web search provider under research.search in dridh.yaml (SearXNG, Brave, Tavily or Exa: a name, its "
             "kind and the environment variable holding its key). Then start again. Or research what this codebase or "
             "information you provide can establish.")
REASON_TEXT = {
    "budget": "Paused: a budget limit was reached",
    "stopped": "Stopped by you",
    "interrupted": "Interrupted",
    "failed": "The Researcher's turn failed",
    "outcome_unknown": "Turn outcome unknown: an event was missed and could not be recovered",
    "awaiting_resume": "Recovered successful turn; waiting for you to resume",
}
# The Researcher's own research.pause is stored with reason "budget" too; only Dridh writes its detail, always starting
# "Unanswered: ". A limit Dridh measured has the exceeded limits as its detail instead.
RESEARCHER_PAUSED = "Paused by the Researcher: a budget limit is near"
# One advice for every budget pause (the decision is the person's, on the form in their chat, never a terminal command).
BUDGET_ADVICE = "Raise the limit from the form in your chat (it appears by itself; /dridh-decisions lists what waits) or with Raise budget… in the panel"
RESEARCHER_PAUSED_NEXT = ("Read what is still unanswered, then " + BUDGET_ADVICE[0].lower() + BUDGET_ADVICE[1:]
                          + ", or narrow the question, and resume.")
UNANSWERED = "Unanswered: "


def paused_by_researcher(reason: str | None, detail: str | None) -> bool:
    return reason == "budget" and str(detail or "").startswith(UNANSWERED)


# What the panels show for a paused session (from the UX review: a whole sentence inside a small badge, and internal
# terms such as "terminal event not paired"): a short badge, one plain sentence, and the technical detail behind Details.
BADGE = {"budget": "Paused", "stopped": "Stopped", "interrupted": "Interrupted", "failed": "Needs attention",
         "outcome_unknown": "Needs attention", "awaiting_resume": "Paused"}
EXPLANATION = {
    "budget": "A budget limit was reached.",
    "stopped": "Stopped by you.",
    "interrupted": "The Researcher's turn was interrupted before it finished.",
    "failed": "The Researcher's turn failed. Everything it recorded before is kept.",
    "outcome_unknown": "Dridh could not confirm how the Researcher's last turn ended, so it paused rather than guess.",
    "awaiting_resume": "The Researcher's last turn finished. It waits for you to resume.",
}
RESEARCHER_PAUSED_EXPLANATION = "The Researcher paused near a budget limit and listed what is still unanswered."


def number(value: Any) -> str:
    """A budget figure as a person reads it: 400,000 (never 400000.0), 1.25, 0."""
    figure = float(value or 0)
    return f"{figure:,.0f}" if figure == int(figure) else f"{figure:,.2f}"


NEXT_STEP = {
    "budget": BUDGET_ADVICE + ", or narrow the question, then resume. dridh.yaml only sets limits for new sessions.",
    "stopped": "Resume when you want it to continue, or close it.",
    "interrupted": "Resume to continue where it stopped.",
    "failed": "Read the error, then resume to try again.",
    "outcome_unknown": "Check the conversation, then resume; nothing recorded before the pause is lost.",
    "awaiting_resume": "Resume to continue.",
}


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED,
           recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def _slug(text: str) -> str:
    words = re.sub(r"[^A-Za-z0-9]+", " ", text).strip().upper().split()
    return "-".join(words[:6])[:48] or "RESEARCH"


def research_config(workspace: WorkspaceInfo) -> ResearchConfig:
    from dridh.config.dridh_yaml import load_config

    path = workspace.root / "dridh.yaml"
    return load_config(path).research if path.is_file() else ResearchConfig()


# ------------------------------------------------------------------------------------------------ capabilities


def researcher_installed() -> tuple[bool, str]:
    """Capability detection from what is installed (§3.1): an OpenCode configuration that Dridh installed but that has
    no Researcher agent (an install from before research) can research nothing. Without a Dridh installation (the CLI
    or tests on their own) nothing is installed to check."""
    try:
        from dridh.install.installer import resolve_layout

        layout = resolve_layout()
    except Exception:  # noqa: BLE001 - no resolvable configuration: nothing installed to check
        return True, ""
    if not layout.manifest.is_file():
        return True, ""
    if (layout.agents_dir / "researcher.md").is_file() or (layout.agents_dir / "dridh" / "researcher.md").is_file():
        return True, ""
    return False, "the installed Dridh has no Researcher agent; run `dridh install` (or `dridh upgrade`) to add it"


def search_providers(workspace: WorkspaceInfo) -> tuple[list[Any], str]:
    """The search providers in effect, and why there are none when there are none. A provider listed in dridh.yaml
    always wins; with none listed, Dridh's own SearXNG (research.search.dridh_searxng, on by default) when it can run here."""
    from dridh.research import searxng_local

    config = research_config(workspace)
    if config.search.providers:
        return list(config.search.providers), ""
    if not config.search.dridh_searxng:
        return [], "research.search.dridh_searxng is false in dridh.yaml and no search provider is listed"
    ok, why = searxng_local.available()
    return ([searxng_local.provider()], "") if ok else ([], why)


def capabilities(workspace: WorkspaceInfo) -> dict[str, Any]:
    """What this installation can research and how it is configured (§3.1). Read-only, no network."""
    config = research_config(workspace)
    search, no_web = search_providers(workspace)
    web = bool(search)
    installed, missing = researcher_installed()
    modes = []
    for mode in ALL_MODES:
        if not installed:
            available, why = False, missing
        elif mode in FIRST_RELEASE_MODES or mode in GENERAL_MODES:
            available, why = True, ""
        elif mode in WEB_MODES or mode in MARKET_MODES:
            available, why = web, "" if web else f"needs a web search provider: {no_web}"
        else:
            available, why = True, ""
        modes.append({"mode": mode, "available": available, "reason": why})
    return {
        "available": installed, "reason": missing,
        "modes": modes,
        "web": {"available": web, "reason": no_web,
                "providers": [{"name": p.name, "kind": p.kind, "dridh_runs_it": p.base_url == "dridh://searxng"} for p in search],
                "fallback": config.search.fallback,
                "proxy": bool(config.web.proxy.url)},
        "budget": config.budget.model_dump(),
        "leaves_the_machine": ("research queries go to the configured search provider" if web
                               else "nothing goes to a search provider; the Researcher's model receives the captured evidence"),
    }


def _require_mode(workspace: WorkspaceInfo, mode: str) -> None:
    found = next((m for m in capabilities(workspace)["modes"] if m["mode"] == mode), None)
    if found is None:
        raise _error("Unknown research mode.", mode, f"one of {', '.join(ALL_MODES)}")
    if not found["available"]:
        raise _error("This research mode is not available here.", mode, found["reason"])


# ----------------------------------------------------------------------------------------------- the session


def get(connection: sqlite3.Connection, session_id: str) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM research_session WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise _error("No such research session.", session_id)
    return row


def existing_research(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    """Every research session that is not closed: open, paused, in review, approved or rejected."""
    return [{"session_id": r["id"], "question": r["question"], "mode": r["mode"], "state": r["state"],
             "pause_reason": r["pause_reason"]}
            for r in connection.execute("SELECT * FROM research_session WHERE state <> 'CLOSED' ORDER BY number")]


def open_sessions(connection: sqlite3.Connection) -> list[dict[str, Any]]:
    return [{"session_id": r["id"], "question": r["question"], "mode": r["mode"], "state": r["state"],
             "pause_reason": r["pause_reason"]}
            for r in connection.execute("SELECT * FROM research_session WHERE state IN ('OPEN','PAUSED') ORDER BY number")]


def _event(connection: sqlite3.Connection, session_id: str, event: str, actor: str, *, from_state: str | None = None,
           to_state: str | None = None, reason: str | None = None, detail: dict[str, Any] | None = None) -> None:
    connection.execute("INSERT INTO research_session_event (session_id, event, from_state, to_state, reason, actor, "
                       "detail_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, event, from_state, to_state, reason, actor, canonical_json(detail or {}), utc_now()))


def start(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, question: str, mode: str, actor: str,
          new: bool = False, model: dict[str, Any] | None = None, sources: list[str] | None = None) -> dict[str, Any]:
    """`research.start`: lists open sessions and creates another only when told it is new (§8.2).

    ``sources`` says where the evidence will come from (``web``, ``code``, ``provided``). Research that needs the web
    is refused before a session opens when no search provider is configured: such a session could cite nothing."""
    if not question.strip():
        raise _error("A research session needs a question.")
    _require_mode(workspace, mode)
    sources = _sources(workspace, mode, sources)
    existing = existing_research(connection)
    if existing and not new:  # existing state first (§3.1): research in progress, in review or decided is offered back
        return {"created": False, "open_sessions": existing,
                "next": "Continue one of these (resume it, or review its dossier); start again with new=true only for "
                        "a different question."}
    number = connection.execute("SELECT COALESCE(MAX(number), 0) + 1 FROM research_session").fetchone()[0]
    session_id = f"RS-{number:03d}"
    folder = f"{number:03d}-{_slug(question)}"
    budget = research_config(workspace).budget.model_dump()
    now = utc_now()
    from dridh.research import brief as _brief

    first_state = "BRIEFING" if _brief.mode(workspace) == "wait" else "OPEN"
    connection.execute("INSERT INTO research_session (id, workspace_id, number, question, mode, folder, state, "
                       "budget_json, model_json, created_by, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, workspace.workspace_id, number, question.strip(), mode, folder, first_state,
                        canonical_json(budget), canonical_json(model or {}), actor, now, now))
    _event(connection, session_id, "opened", actor, to_state=first_state, detail={"mode": mode, "sources": sources})
    append_ledger(connection, "RESEARCH_SESSION_OPENED", actor, {"session_id": session_id, "mode": mode})
    result = {"created": True, "session_id": session_id, "folder": folder, "open_sessions": existing, "sources": sources,
              "state": first_state}
    if first_state == "BRIEFING":
        result["next"] = ("Propose the research brief with research.brief (restated question, title, sub-questions, scope, "
                          "sources, deliverables, method, assumptions, budget), show it to the person and wait: nothing "
                          "that gathers evidence runs until they choose Start research.")
    if mode in GENERAL_MODES and not sources:
        result["note"] = ("Where the evidence comes from was not said. Without a web search provider this session can cite "
                          "only this codebase and what you provide. " + WEB_SETUP.split(". Or ")[0] + " for public web sources.")
    return result


def _sources(workspace: WorkspaceInfo, mode: str, sources: list[str] | None) -> list[str]:
    """The sources a session will use: the mode's own, or those stated (for comparison, technology, feasibility).
    Web sources without a configured search provider are refused with how to configure one."""
    stated = [str(s).strip().lower() for s in (sources or []) if str(s).strip()]
    unknown = [s for s in stated if s not in SOURCES]
    if unknown:
        raise _error("Unknown evidence source.", f"got {', '.join(unknown)}; use {', '.join(SOURCES)}")
    chosen = list(dict.fromkeys(stated or IMPLIED_SOURCES.get(mode, ())))
    if "web" in chosen and not search_providers(workspace)[0]:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE,
                         "This research needs public web sources, and no web search provider is configured, so the "
                         "Researcher could not find or capture any. No session was opened.",
                         details=(f"mode: {mode}", "sources: " + ", ".join(chosen)), recovery=WEB_SETUP)
    return chosen


def _transition(connection: sqlite3.Connection, session_id: str, *, to: str, reason: str | None, actor: str,
                detail: str | None = None, execution_id: int | None = None, allowed_from: tuple[str, ...]) -> bool:
    row = get(connection, session_id)
    if row["state"] not in allowed_from:
        _event(connection, session_id, "ignored", actor, from_state=row["state"], to_state=to, reason=reason,
               detail={"why": f"no transition from {row['state']}", "detail": detail})
        return False
    clean = None if detail is None else str(redact(detail))[:2000]
    connection.execute("UPDATE research_session SET state=?, pause_reason=?, pause_detail=?, paused_execution_id=?, "
                       "updated_at=?, closed_at=CASE WHEN ?='CLOSED' THEN ? ELSE closed_at END WHERE id=?",
                       (to, reason if to == "PAUSED" else None, clean if to == "PAUSED" else None,
                        execution_id if to == "PAUSED" else None, utc_now(), to, utc_now(), session_id))
    _event(connection, session_id, {"PAUSED": "paused", "OPEN": "resumed", "CLOSED": "closed"}.get(to, to.lower()),
           actor, from_state=row["state"], to_state=to, reason=reason, detail={"detail": clean} if clean else None)
    append_ledger(connection, "RESEARCH_SESSION_" + {"PAUSED": "PAUSED", "OPEN": "RESUMED", "CLOSED": "CLOSED"}.get(to, to),
                  actor, {"session_id": session_id, "reason": reason})
    return True


def pause(connection: sqlite3.Connection, session_id: str, reason: str, actor: str, *, detail: str | None = None,
          execution_id: int | None = None) -> bool:
    """OPEN → PAUSED with a reason. Idempotent: from any other state it is logged and changes nothing."""
    return _transition(connection, session_id, to="PAUSED", reason=reason, actor=actor, detail=detail,
                       execution_id=execution_id, allowed_from=("OPEN",))


def refine(connection: sqlite3.Connection, session_id: str, execution_id: int, reason: str, actor: str,
           detail: str | None = None) -> bool:
    """The one refinement (§3.2): outcome_unknown, for that same execution, becomes the recovered terminal's reason."""
    row = get(connection, session_id)
    if row["state"] != "PAUSED" or row["pause_reason"] != "outcome_unknown" or row["paused_execution_id"] != execution_id:
        return False
    connection.execute("UPDATE research_session SET pause_reason=?, pause_detail=?, updated_at=? WHERE id=?",
                       (reason, None if detail is None else str(redact(detail))[:2000], utc_now(), session_id))
    _event(connection, session_id, "refined", actor, from_state="PAUSED", to_state="PAUSED", reason=reason,
           detail={"from": "outcome_unknown", "execution_id": execution_id})
    return True


def agent_pause(connection: sqlite3.Connection, session_id: str, actor: str, unanswered: list[str]) -> dict[str, Any]:
    """`research.pause`: the Researcher pauses itself when a budget limit is near, saying what remains unanswered."""
    paused = pause(connection, session_id, "budget", actor, detail=UNANSWERED + "; ".join(unanswered)[:1800])
    return status(connection, session_id) | {"paused": paused}


def stop(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    """Human-only: PAUSED with reason ``stopped``, in one transaction, before anything asks OpenCode to interrupt."""
    if not pause(connection, session_id, "stopped", actor):
        raise _error("Only an open session can be stopped.", f"{session_id} is {get(connection, session_id)['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    return status(connection, session_id)


def resume(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    """Human-only: a paused session (whatever the reason) reopens where it stopped; the active execution is cleared.
    An already-open session is a no-op, not an error: "continue" is idempotent, and the person may run it twice."""
    row = get(connection, session_id)
    if row["state"] == "OPEN":
        return {**status(connection, session_id), "resumed": False, "detail": "It is already open; nothing changed."}
    if row["state"] != "PAUSED":
        raise _error("Only a paused or open session can be resumed.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    budget = json.loads(row["budget_json"] or "{}")
    used = usage(connection, session_id)
    # A limit actually reached, not an incomplete total: resuming with the figure as it stands is allowed for that
    # (what was accepted is never taken as zero), while reopening a session already over a limit would only pause
    # again on its next call.
    over = [f"{BUDGET_LABELS.get(name, name)} {number(used[name])} of {number(budget[limit])}"
            for name, limit in _LIMITS if budget.get(limit) and used[name] >= budget[limit]]
    if over:
        raise _error("The session is still over a budget limit, so it was not reopened.", *over,
                     code=ErrorCode.BUDGET_EXCEEDED,
                     recovery=BUDGET_ADVICE + ", then resume.")
    connection.execute("UPDATE research_execution SET active=0 WHERE session_id=? AND active=1", (session_id,))
    # resuming goes on with the tokens and cost as they stand: what was incomplete so far no longer pauses it, while
    # anything incomplete afterwards does again
    for name, state in completeness(connection, session_id).items():
        if state["unsettled"]:
            record_usage(connection, session_id, _MODEL_METRICS[name], 0, USAGE_ACCEPTED)
    _transition(connection, session_id, to="OPEN", reason=None, actor=actor, allowed_from=("PAUSED",))
    return {**status(connection, session_id), "resumed": True}


def extend_budget(connection: sqlite3.Connection, session_id: str, updates: dict[str, Any], actor: str) -> dict[str, Any]:
    """Human-only: raise an existing session's limits (never lower them). A session's budget is a snapshot taken when
    it was created; raising dridh.yaml does not change it, so this is how a paused session continues. The change is
    recorded as an event and in the ledger, with what each limit was raised from and to."""
    row = get(connection, session_id)
    if row["state"] == "CLOSED":
        raise _error("The session is closed; its budget cannot change.", session_id, code=ErrorCode.INVALID_TRANSITION)
    current = json.loads(row["budget_json"] or "{}")
    fields = {"max_total_tokens", "max_model_cost_usd", "max_duration_minutes", "max_turn_minutes", "max_captures",
              "max_captured_bytes", "max_operations"}
    unknown = sorted(set(updates) - fields)
    if unknown:
        raise _error("Unknown budget limit.", *unknown, ", ".join(sorted(fields)))
    changed = {}
    for name, value in updates.items():
        if value is None:
            continue
        old = current.get(name)
        if old is not None and float(value) <= float(old):
            raise _error("A budget can only be raised, never lowered.", f"{name}: {old} -> {value}")
        current[name] = value
        changed[name] = {"from": old, "to": value}
    if not changed:
        return {**status(connection, session_id), "changed": {}}
    connection.execute("UPDATE research_session SET budget_json=?, updated_at=? WHERE id=?",
                       (canonical_json(current), utc_now(), session_id))
    _event(connection, session_id, "budget", actor, detail={"changed": changed})
    append_ledger(connection, "RESEARCH_BUDGET_RAISED", actor, {"session_id": session_id, "changed": changed})
    return {**status(connection, session_id), "changed": changed}


def continue_requested(connection: sqlite3.Connection, session_id: str) -> bool:
    """Whether the person asked to continue this session since it last opened or paused (the Coordinator hands it to
    the Researcher then). Cleared by the next resume or pause."""
    last = connection.execute("SELECT event FROM research_session_event WHERE session_id=? AND event IN "
                              "('continue_requested','resumed','paused','opened') ORDER BY id DESC LIMIT 1",
                              (session_id,)).fetchone()
    return bool(last and last["event"] == "continue_requested")


def continue_session(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    """Human-only: `dridh research continue RS-N`. Resumes it if it is paused and within its budget (an open one is
    left open), then records the person's request so the Coordinator hands the same session to the Researcher. It
    never opens a new session."""
    row = get(connection, session_id)
    resumed = False
    if row["state"] == "PAUSED":
        resume(connection, session_id, actor)  # refuses, with BUDGET_EXCEEDED, while a limit is still reached
        resumed = True
    elif row["state"] != "OPEN":
        raise _error("Only an open or paused session can be continued.", f"{session_id} is {row['state']}",
                     code=ErrorCode.INVALID_TRANSITION)
    _event(connection, session_id, "continue_requested", actor)
    append_ledger(connection, "RESEARCH_CONTINUE_REQUESTED", actor, {"session_id": session_id, "resumed": resumed})
    return {**status(connection, session_id), "resumed": resumed, "continue_requested": True}


def close(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    """Human-only: ends a session for good; read-only afterwards, never resumable."""
    row = get(connection, session_id)
    if row["state"] == "CLOSED":
        raise _error("The session is already closed.", session_id, code=ErrorCode.INVALID_TRANSITION)
    connection.execute("UPDATE research_execution SET active=0 WHERE session_id=? AND active=1", (session_id,))
    _transition(connection, session_id, to="CLOSED", reason=None, actor=actor,
                allowed_from=("BRIEFING", "OPEN", "PAUSED", "IN_REVIEW", "APPROVED", "REJECTED"))
    return status(connection, session_id)


# --------------------------------------------------------------------------------------------------- plans


def record_plan(connection: sqlite3.Connection, session_id: str, plan: dict[str, Any], actor: str) -> dict[str, Any]:
    """`research.plan`: a new plan revision (mode-specific parts are checked by the dossier contract)."""
    questions = plan.get("questions")
    if not isinstance(questions, list) or not questions or not all(isinstance(q, str) and q.strip() for q in questions):
        raise _error("A plan lists its research questions.")
    if not str(plan.get("method", "")).strip():
        raise _error("A plan states its method.")
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_plan WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
    plan = {**plan, "questions": [re.sub(r"^\s*(?:Q\d+\s*[:.)\-]\s*)+", "", q).strip() for q in questions]}  # no "Q1: Q2:"
    body = canonical_json(plan)
    digest = hashlib.sha256(body.encode()).hexdigest()
    connection.execute("INSERT INTO research_plan (session_id, revision, plan_json, plan_sha256, recorded_by, recorded_at) "
                       "VALUES (?, ?, ?, ?, ?, ?)", (session_id, revision, body, digest, actor, utc_now()))
    return {"session_id": session_id, "revision": revision, "plan_sha256": digest}


def current_plan(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM research_plan WHERE session_id=? ORDER BY revision DESC LIMIT 1",
                             (session_id,)).fetchone()
    return None if row is None else {"revision": row["revision"], "plan_sha256": row["plan_sha256"],
                                     **json.loads(row["plan_json"])}


# ------------------------------------------------------------------------------------------------- budgets


def _open_spans(connection: sqlite3.Connection, session_id: str, now: datetime) -> list[tuple[datetime, datetime]]:
    """When the session was OPEN: from each opening or resume to the next pause or close."""
    spans, opened = [], None
    for row in connection.execute("SELECT event, created_at FROM research_session_event WHERE session_id=? ORDER BY id",
                                  (session_id,)):
        at = datetime.fromisoformat(row["created_at"])
        if row["event"] in ("opened", "resumed"):
            opened = at
        elif row["event"] in ("paused", "closed") and opened is not None:
            spans.append((opened, at))
            opened = None
    if opened is not None:
        spans.append((opened, now))
    return spans


def _research_seconds(connection: sqlite3.Connection, session_id: str, now: datetime) -> float:
    """Time the Researcher spent working: each of its turns, from its first research operation to its end, while the
    session was OPEN. Time the session waits (for the person, or with nothing running) is not research time. A turn
    with no recorded end counts up to the turn time limit, so a lost end never runs the budget down by itself; a turn
    that ended counts in full, however long it ran. A turn with no research operation yet counts nothing."""
    budget = json.loads(get(connection, session_id)["budget_json"])
    turn_limit = float(budget.get("max_turn_minutes") or 30) * 60
    open_spans = _open_spans(connection, session_id, now)
    total = 0.0
    for row in connection.execute("SELECT first_operation_at, settled_at FROM research_execution WHERE session_id=? "
                                  "AND first_operation_at IS NOT NULL ORDER BY id", (session_id,)):
        start = datetime.fromisoformat(row["first_operation_at"])
        end = (datetime.fromisoformat(row["settled_at"]) if row["settled_at"]
               else min(now, start + timedelta(seconds=turn_limit)))
        for low, high in open_spans:
            overlap = (min(end, high) - max(start, low)).total_seconds()
            if overlap > 0:
                total += overlap
    return total


# How each model step's usage was recorded (research_usage.detail): a step that reported a figure in full, in part, or
# not at all; a possible loss of usage events; and the person resuming with the figure as it stands.
STEP_COMPLETE = "model step"
STEP_PARTIAL = "model step: partial"
STEP_MISSING = "model step: not reported"
USAGE_GAP = "usage events may have been lost"
USAGE_SETTLED = "settled from the conversation's own total"  # what the missed events held, read from OpenCode afterwards
USAGE_ACCEPTED = "accepted as it stands by the person on resume"
_MODEL_METRICS = {"total_tokens": "tokens", "model_cost_usd": "cost_usd"}
COMPLETENESS_TEXT = {"partial": "some model steps reported only part of it",
                     "unavailable": "not reported by the model provider",
                     "gap": "usage events may have been lost"}


def record_step_usage(connection: sqlite3.Connection, session_id: str, tokens: tuple[float, bool] | None,
                      cost: float | None, *, cache_read: float | None = None) -> None:
    """One model step's usage. ``tokens`` is (the counted parts reported, whether every part was); a figure not
    reported is recorded as missing (amount 0, never counted as zero use: completeness says so). Cache reads are kept
    apart and never counted against the token budget; they are shown beside it."""
    if cache_read is not None:
        record_usage(connection, session_id, "cache_read_tokens", cache_read, STEP_COMPLETE)
    if tokens is None:
        record_usage(connection, session_id, "tokens", 0, STEP_MISSING)
    else:
        record_usage(connection, session_id, "tokens", tokens[0], STEP_COMPLETE if tokens[1] else STEP_PARTIAL)
    record_usage(connection, session_id, "cost_usd", 0 if cost is None else cost,
                 STEP_MISSING if cost is None else STEP_COMPLETE)


def record_usage_gap(connection: sqlite3.Connection, session_id: str) -> None:
    for kind in _MODEL_METRICS.values():
        record_usage(connection, session_id, kind, 0, USAGE_GAP)


def record_usage_settled(connection: sqlite3.Connection, session_id: str, *, tokens: float, cost: float, cache_read: float) -> None:
    """OpenCode's total for the conversation accounts for what was missed: the difference is counted, and the gap is closed."""
    for kind, amount in (("tokens", tokens), ("cost_usd", cost), ("cache_read_tokens", cache_read)):
        record_usage(connection, session_id, kind, max(0.0, amount), USAGE_SETTLED)


def completeness(connection: sqlite3.Connection, session_id: str) -> dict[str, dict[str, Any]]:
    """Whether the tokens and cost totals account for all of the Researcher's model use: ``complete``; ``partial``
    (some steps reported a figure in part or not at all); ``unavailable`` (the Researcher ran but no step reported
    it); ``gap`` (usage events may have been lost). ``unsettled`` counts what is incomplete since the person last
    resumed with the figure as it stands: with a limit set, that pauses the session (a figure that cannot be
    established never passes as within budget)."""
    out = {}
    # turns that ran research and ended: their steps' usage has had time to arrive (it can trail the first operation)
    ran = connection.execute("SELECT count(*), MAX(settled_at) FROM research_execution WHERE session_id=? AND "
                             "first_operation_at IS NOT NULL AND settled_at IS NOT NULL", (session_id,)).fetchone()
    for name, kind in _MODEL_METRICS.items():
        rows = connection.execute("SELECT id, detail, recorded_at FROM research_usage WHERE session_id=? AND kind=? ORDER BY id",
                                  (session_id, kind)).fetchall()
        settled_id = max((r["id"] for r in rows if r["detail"] == USAGE_SETTLED), default=0)
        rows = [r for r in rows if r["detail"] != USAGE_GAP or r["id"] > settled_id]  # a gap settled since is no gap
        count = {detail: sum(1 for r in rows if r["detail"] == detail)
                 for detail in (STEP_COMPLETE, STEP_PARTIAL, STEP_MISSING, USAGE_GAP)}
        steps = count[STEP_COMPLETE] + count[STEP_PARTIAL] + count[STEP_MISSING]
        accepted = [r for r in rows if r["detail"] == USAGE_ACCEPTED]
        after_id = accepted[-1]["id"] if accepted else 0
        after_at = accepted[-1]["recorded_at"] if accepted else ""
        unsettled = sum(1 for r in rows if r["id"] > after_id and r["detail"] in (STEP_PARTIAL, STEP_MISSING, USAGE_GAP))
        if count[USAGE_GAP]:
            state = "gap"
        elif steps == 0:
            state = "unavailable" if ran[0] else "complete"  # a turn ran and ended with no step reported: unknown
            if ran[0] and (ran[1] or "") > after_at:
                unsettled += 1
        elif count[STEP_MISSING] == steps:
            state = "unavailable"
        elif count[STEP_PARTIAL] or count[STEP_MISSING]:
            state = "partial"
        else:
            state = "complete"
        out[name] = {"state": state, "steps": steps, "unsettled": unsettled}
    return out


def cost_unpriced(used: dict[str, float], whole: dict[str, dict[str, Any]]) -> bool:
    """The model worked and every step came with a cost of 0: a subscription or a free model. The cost limit then measures
    nothing, which is said wherever that limit is shown."""
    return bool(whole["model_cost_usd"]["steps"]) and used["total_tokens"] > 0 and used["model_cost_usd"] <= 0


def usage(connection: sqlite3.Connection, session_id: str, *, now: datetime | None = None) -> dict[str, float]:
    """What was used. Tokens and cost are the sums reported; whether they are the whole of it is ``completeness``."""
    sums = {kind: amount for kind, amount in connection.execute(
        "SELECT kind, COALESCE(SUM(amount), 0) FROM research_usage WHERE session_id=? GROUP BY kind", (session_id,))}
    captures, captured = connection.execute(
        "SELECT count(*), COALESCE(SUM(byte_size), 0) FROM research_evidence_revision WHERE session_id=?",
        (session_id,)).fetchone()
    return {"total_tokens": sums.get("tokens", 0), "cache_read_tokens": sums.get("cache_read_tokens", 0),
            "model_cost_usd": round(sums.get("cost_usd", 0), 6),
            "duration_minutes": round(_research_seconds(connection, session_id, now or datetime.now(UTC)) / 60, 2),
            "captures": captures, "captured_bytes": captured, "operations": sums.get("operation", 0)}


_LIMITS = (("total_tokens", "max_total_tokens"), ("model_cost_usd", "max_model_cost_usd"),
           ("duration_minutes", "max_duration_minutes"), ("captures", "max_captures"),
           ("captured_bytes", "max_captured_bytes"), ("operations", "max_operations"))


def exceeded(connection: sqlite3.Connection, session_id: str, *, now: datetime | None = None) -> list[str]:
    """The limits reached, and the limits that cannot be checked: with a tokens or cost limit set, a total that does not
    account for all the model use (see ``completeness``) is never taken as within the limit."""
    budget = json.loads(get(connection, session_id)["budget_json"])
    used = usage(connection, session_id, now=now)
    whole = completeness(connection, session_id)
    out = []
    for name, cause in _limits_hit(budget, used, whole):
        label, limit = BUDGET_LABELS.get(name, name), budget[dict(_LIMITS)[name]]
        out.append(f"{label} {number(used[name])} of {number(limit)}" if cause == REACHED else
                   f"{label} cannot be established ({COMPLETENESS_TEXT[whole[name]['state']]}); at least {number(used[name])} of {number(limit)}")
    return out


REACHED, UNCOUNTED = "limit reached", "could not be counted"


def _limits_hit(budget: dict[str, Any], used: dict[str, float], whole: dict[str, dict[str, Any]]) -> list[tuple[str, str]]:
    """What stops the session: each limit really reached, and each figure that could not be counted."""
    out = []
    for name, limit in _LIMITS:
        if limit not in budget:
            continue
        if used[name] >= budget[limit]:
            out.append((name, REACHED))
        elif name in whole and whole[name]["unsettled"]:
            out.append((name, UNCOUNTED))
    return out


def check_before_model_call(connection: sqlite3.Connection, session_id: str, actor: str) -> str | None:
    """Before each of the Researcher's model calls: an open session past a limit (or with a limit it cannot check)
    pauses, and a session paused at its budget refuses the call. Returns why the call is refused, or None."""
    row = get(connection, session_id)
    if row["state"] == "OPEN":
        over = exceeded(connection, session_id)
        if over:
            pause(connection, session_id, "budget", actor, detail="; ".join(over))
            row = get(connection, session_id)
    if row["state"] == "PAUSED" and row["pause_reason"] == "budget" and not paused_by_researcher(row["pause_reason"], row["pause_detail"]):
        return (f"Research {session_id} is paused at its budget ({row['pause_detail']}), so its model calls are stopped. "
                + BUDGET_ADVICE + ", or have the person resume it.")
    return None


def record_usage(connection: sqlite3.Connection, session_id: str, kind: str, amount: float, detail: str = "") -> None:
    connection.execute("INSERT INTO research_usage (session_id, kind, amount, detail, recorded_at) VALUES (?, ?, ?, ?, ?)",
                       (session_id, kind, amount, detail, utc_now()))


def require_open(connection: sqlite3.Connection, session_id: str, actor: str, *, count_operation: bool = True) -> None:
    """Before every research operation: the session is OPEN and within budget. At a limit it pauses (``budget``) and
    the operation is refused; it never continues silently. Every refusal changes nothing else."""
    row = get(connection, session_id)
    if row["state"] == "BRIEFING":
        raise _error("The research brief is not agreed yet, so nothing that gathers or records evidence runs.",
                     f"{session_id} is waiting for the person's agreement", code=ErrorCode.INVALID_TRANSITION)
    if row["state"] != "OPEN":
        text = (RESEARCHER_PAUSED if paused_by_researcher(row["pause_reason"], row["pause_detail"])
                else REASON_TEXT.get(row["pause_reason"], row["pause_reason"]))
        reason = f" ({text})" if row["pause_reason"] else ""
        raise _error("This research session is not open, so research operations are refused.",
                     f"{session_id} is {row['state']}{reason}", code=ErrorCode.INVALID_TRANSITION)
    over = exceeded(connection, session_id)
    if over:
        pause(connection, session_id, "budget", actor, detail="; ".join(over))
        from dridh.state.store import RecordedRefusal

        raise RecordedRefusal(ErrorCode.INVALID_TRANSITION, "The research session reached a budget limit and is paused.",
                              details=over,
                              recovery=BUDGET_ADVICE + ", then resume.")
    if count_operation:
        record_usage(connection, session_id, "operation", 1)


# --------------------------------------------------------------------------------------------------- status


def _step(connection: sqlite3.Connection, row: sqlite3.Row, counts: dict[str, int], dossier: dict[str, Any] | None) -> str:
    if row["state"] in ("APPROVED", "REJECTED"):
        return "decided"
    if row["state"] == "CLOSED":
        return "closed"
    if row["state"] == "BRIEFING":
        return "waiting for your agreement" if connection.execute(
            "SELECT 1 FROM research_brief WHERE session_id=?", (row["id"],)).fetchone() else "proposing the brief"
    if row["state"] == "IN_REVIEW" or (dossier and dossier.get("status") == "IN_REVIEW"):
        return "in review"
    if current_plan(connection, row["id"]) is None:
        return "planning"
    if counts["findings"] == 0:
        return "capturing"
    return "recording findings"


def status(connection: sqlite3.Connection, session_id: str, workspace: WorkspaceInfo | None = None) -> dict[str, Any]:
    """The one status payload both panels show (§8.4)."""
    row = get(connection, session_id)
    counts = {
        "captures": connection.execute("SELECT count(*) FROM research_evidence_revision WHERE session_id=?",
                                       (session_id,)).fetchone()[0],
        "findings": connection.execute("SELECT count(*) FROM research_finding WHERE session_id=?"
                                       " AND NOT EXISTS (SELECT 1 FROM research_finding_withdrawal w WHERE w.session_id=research_finding.session_id AND w.finding_id=research_finding.id)", (session_id,)).fetchone()[0],
    }
    plan = current_plan(connection, session_id)
    # A question is resolved only by evidence-backed findings: VERIFIED, CORROBORATED or INFERRED. An UNVERIFIED or
    # CONTESTED finding, or a withdrawn one, leaves its question outstanding.
    answered = {r[0] for r in connection.execute(
        "SELECT DISTINCT question FROM research_finding f WHERE session_id=? AND question IS NOT NULL "
        "AND classification IN ('VERIFIED', 'CORROBORATED', 'INFERRED') AND NOT EXISTS (SELECT 1 FROM research_finding_withdrawal w WHERE w.session_id=f.session_id AND w.finding_id=f.id)", (session_id,))}
    ids = (plan or {}).get("question_ids") or []
    open_questions = [q for i, q in enumerate((plan or {}).get("questions", []))
                      if q not in answered and (i >= len(ids) or ids[i] not in answered)]
    counts["open_questions"] = len(open_questions)
    running = connection.execute("SELECT id FROM research_execution WHERE session_id=? AND active=1 AND outcome IS NULL",
                                 (session_id,)).fetchone() is not None and row["state"] == "OPEN"
    try:
        from dridh.research.dossier import latest_dossier

        dossier = latest_dossier(connection, session_id)
    except ImportError:  # pragma: no cover - before R5
        dossier = None
    for name, count in connection.execute(
            "SELECT lower(classification), count(*) FROM research_finding f WHERE session_id=? AND NOT EXISTS (SELECT 1 FROM research_finding_withdrawal w WHERE w.session_id=f.session_id AND w.finding_id=f.id) "
            "GROUP BY classification", (session_id,)):
        counts[name] = count
    for name in ("verified", "corroborated", "inferred", "contested", "unverified"):
        counts.setdefault(name, 0)
    counts["questions"] = len((plan or {}).get("questions", []))
    if dossier is not None:
        counts["validation"] = "passing"  # a dossier is generated only after mechanical validation passes
    elif counts["findings"] and workspace is not None:
        from dridh.research.findings import validate

        try:
            problems = validate(connection, workspace, session_id)["problems"]
            counts["validation"] = "passing" if not problems else f"{len(problems)} problem{'s' if len(problems) > 1 else ''}"
        except Exception:  # noqa: BLE001 - the status card never fails because a check could not run
            counts["validation"] = "not checked"
    budget = json.loads(row["budget_json"])
    used = usage(connection, session_id)
    whole = completeness(connection, session_id)
    bound = connection.execute("SELECT opencode_session_id FROM research_binding WHERE session_id=? ORDER BY id DESC LIMIT 1",
                               (session_id,)).fetchone()
    reason = row["pause_reason"]
    by_researcher = row["state"] == "PAUSED" and paused_by_researcher(reason, row["pause_detail"])
    shown = ("Closed" if row["state"] == "CLOSED" else RESEARCHER_PAUSED if by_researcher
             else REASON_TEXT.get(reason, reason) if row["state"] == "PAUSED"
             else {"IN_REVIEW": "Dossier in review", "APPROVED": "Dossier approved", "REJECTED": "Dossier rejected",
                   "BRIEFING": "Brief"}.get(
                 row["state"], "Running" if running else "Open"))
    step = _step(connection, row, counts, dossier)
    paused = row["state"] == "PAUSED"
    shown_budget = _budget_shown({name: {"used": used[name], "limit": budget.get(limit)} for name, limit in _LIMITS},
                                 running, row["state"],
                                 _limits_hit(budget, used, whole) if paused and reason == "budget" and not by_researcher else [])
    measured_limit = paused and reason == "budget" and not by_researcher
    from dridh.research import brief as _brief

    current_brief = _brief.current(connection, session_id)
    controls = {"BRIEFING": (["agree", "change", "cancel"] if current_brief else ["cancel"]),
                "OPEN": ["stop", "change", "close"], "PAUSED": ["resume", "change", "close"], "CLOSED": [],
                "IN_REVIEW": ["close"], "APPROVED": ["close"], "REJECTED": ["close"]}[row["state"]]
    return {
        "session_id": session_id, "question": row["question"], "mode": row["mode"], "folder": row["folder"],
        "state": row["state"], "pause_reason": reason, "pause_detail": row["pause_detail"], "shown_as": shown,
        "next": (RESEARCHER_PAUSED_NEXT if by_researcher else NEXT_STEP.get(reason)) if row["state"] == "PAUSED" else None,
        "running": running,
        "budget": {name: {"used": used[name], "limit": budget.get(limit),
                          **({"completeness": whole[name]["state"]} if name in whole else {}),
                          **({"unpriced": True} if name == "model_cost_usd" and cost_unpriced(used, whole) else {}),
                          # cache reads are shown beside the token total; they are never counted against it
                          **({"cache_reads": used.get("cache_read_tokens", 0)} if name == "total_tokens" else {})}
                   for name, limit in _LIMITS},
        # 75% and 90% are said before the pause at 100%, so the person can raise the limit in time
        "budget_warnings": [{"name": name, "label": BUDGET_LABELS.get(name, name), "percent": round(100 * float(used[name] or 0) / float(budget[limit])),
                             "text": f"{BUDGET_LABELS.get(name, name)}: {number(used[name])} of {number(budget[limit])} "
                                     f"({round(100 * float(used[name] or 0) / float(budget[limit]))}%)"
                                     + (" · limit reached" if float(used[name] or 0) >= float(budget[limit]) else " · near the limit")}
                            for name, limit in _LIMITS if budget.get(limit) and float(used[name] or 0) / float(budget[limit]) >= 0.75],
        "model": json.loads(row["model_json"]), "counts": counts, "open_questions": open_questions,
        "step": step, "plan_revision": plan["revision"] if plan else None,
        # what the panels show beside the state: the step only while research runs or waits, where it adds something
        # ("Dossier in review · in review" said one thing twice)
        # while it runs or waits, the step; for a dossier, its revision ("Dossier in review · revision 1", said once)
        "step_shown": step if row["state"] in ("OPEN", "PAUSED") else (f"revision {dossier['revision']}" if dossier else None),
        "summary": _summary(counts, dossier), "warnings": _warnings(counts, dossier),
        # the panels' card: a short badge, one plain sentence, the technical detail behind Details (none when the
        # budget meter already says it), and one line of what the research has established
        "badge": ("Paused" if by_researcher else BADGE.get(reason, "Paused")) if paused else ("Running" if running else shown),
        "explanation": (RESEARCHER_PAUSED_EXPLANATION if by_researcher else EXPLANATION.get(reason)) if paused else None,
        "detail": None if measured_limit else row["pause_detail"],
        "overview": _overview(counts),
        "disclosure": _disclosure_line(json.loads(row["model_json"] or "{}"), current_brief),
        "budget_shown": shown_budget,
        "dossier": dossier, "report": _report_state(connection, session_id, dossier),
        "review": _review(connection, session_id, workspace), "controls": controls,
        # the person asked to continue and the Coordinator has not handed it back yet
        "continue_requested": row["state"] in ("OPEN", "PAUSED") and continue_requested(connection, session_id),
        "brief": current_brief, "checkpoint": _brief.latest_checkpoint(connection, session_id),
        "title": (current_brief or {}).get("title"),
        "comparison": _comparison(connection, session_id),
        "conversation": bound[0] if bound else None, "created_at": row["created_at"], "closed_at": row["closed_at"],
    }


def _comparison(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The recorded comparison with its option and criterion ids, so the Researcher maps evidence to exactly these, and
    whether the person confirmed this revision (a new comparison needs confirming again). None when there is none."""
    from dridh.research import comparison

    plan = current_plan(connection, session_id)
    if not plan or "comparison" not in plan:
        return None
    defined = plan["comparison"]
    confirmed = comparison.confirmation(connection, session_id)
    return {"plan_revision": plan["revision"], "confirmed": confirmed is not None,
            "confirmed_by": (confirmed or {}).get("confirmed_by"),
            "options": [{"id": o.get("id"), "name": o.get("name")} for o in defined.get("options") or []],
            "criteria": [{"id": c.get("id"), "kind": c.get("kind"), "direction": c.get("direction"),
                          **({"answers": sorted(c.get("mapping") or {})} if c.get("kind") == "categorical" else {"unit": c.get("unit")})}
                         for c in defined.get("criteria") or []],
            "weights": defined.get("weights") or {},
            "next": None if confirmed else "Waiting for the person to confirm this comparison on the form in their chat; do not record it again."}


def _review(connection: sqlite3.Connection, session_id: str, workspace: WorkspaceInfo | None) -> dict[str, Any] | None:
    """Jev's advisory review of the latest dossier revision, as both panels show it (RESEARCH.md §5.6)."""
    from dridh.research import review

    return review.summary(connection, session_id, workspace)


BUDGET_LABELS = {"total_tokens": "tokens", "model_cost_usd": "USD", "duration_minutes": "minutes", "captures": "captures",
                 "captured_bytes": "bytes captured", "operations": "operations"}


def _summary(counts: dict[str, Any], dossier: dict[str, Any] | None) -> list[str]:
    """What the panels show about the research itself, one line each: what it has established (active findings by
    classification), mechanical validation, and the plan's questions. Validation passing means the mechanical checks
    passed (§5.6), never that the conclusions are true; a stale dossier always carries its own warning."""
    found = counts.get("findings", 0)
    line = [f"{found} finding{'' if found == 1 else 's'}", f"{counts.get('verified', 0)} verified"]
    line += [f"{counts[k]} {k}" for k in ("corroborated", "inferred") if counts.get(k)]
    lines = [" · ".join(line)]
    if counts.get("validation"):
        lines.append("Validation passing" if counts["validation"] == "passing" else f"Validation: {counts['validation']}")
    if counts.get("questions"):
        outstanding = counts.get("open_questions", 0)
        lines.append(f"{counts['questions'] - outstanding} question{'' if counts['questions'] - outstanding == 1 else 's'} "
                     f"resolved · {outstanding} outstanding")
    if dossier:
        lines.append(f"Dossier {str(dossier['status']).replace('_', ' ').lower()} · revision {dossier['revision']}")
    return lines


def _overview(counts: dict[str, Any]) -> str:
    """What the research has established, in one line for the panels' card (the reader has every detail)."""
    found = counts.get("findings", 0)
    parts = [f"{found} finding{'' if found == 1 else 's'}", f"{counts.get('verified', 0)} verified"]
    parts += [f"{counts[k]} {k}" for k in ("corroborated", "inferred") if counts.get(k)]
    if counts.get("validation"):
        parts.append("validation passing" if counts["validation"] == "passing" else f"validation: {counts['validation']}")
    if counts.get("questions"):
        parts.append(f"{counts['questions'] - counts.get('open_questions', 0)} of {counts['questions']} questions answered")
    return " · ".join(parts)


BROWSER_DISCLOSURE = ("Pages from your signed-in browser are read with your logins, sent to the Researcher's model and kept "
                      "as private evidence; the report marks them so you can check before sharing it.")


def _disclosure_line(model: dict[str, Any], brief: dict[str, Any] | None = None) -> str:
    """Who receives the research, in one line, shown before the Researcher runs (§3.1); when the brief names the
    person's browser as a source, that its signed-in pages go to the model too."""
    recipients = model.get("recipients") or []
    browser = any(s.get("kind") == "browser" for s in (brief or {}).get("sources") or [])
    if not recipients:
        return BROWSER_DISCLOSURE if browser else ""
    roles = {"jev": "Jev (advice only)", "dridh/researcher": "Researcher", "dridh/reporter": "Report Writer"}
    parts = [f"{roles.get(str(r.get('role')), str(r.get('role') or 'Model'))}: {r.get('model') or 'unknown model'} via "
             f"{r.get('provider') or 'unknown provider'} ({r.get('label')})" for r in recipients]
    return "Research goes to: " + "; ".join(parts) + (f". {BROWSER_DISCLOSURE}" if browser else "")


def _warnings(counts: dict[str, Any], dossier: dict[str, Any] | None) -> list[str]:
    """What needs the person's attention: stale evidence first, then contested and unverified findings."""
    out = []
    status = (dossier or {}).get("status")
    if dossier and dossier.get("stale") and status == "IN_REVIEW":  # only while a decision can still be blocked by it
        out.append("Evidence changed since capture. Approval is blocked: request changes so the Researcher re-captures it "
                   "and regenerates the dossier, or reject it.")
    elif dossier and dossier.get("stale") and status == "APPROVED":
        out.append("Evidence this approved dossier cites has changed since it was captured: what it concluded may no "
                   "longer hold. Start new research to check it again.")
    for kind in ("contested", "unverified"):
        if counts.get(kind):
            out.append(f"{counts[kind]} {kind} finding{'' if counts[kind] == 1 else 's'}")
    return out


def _budget_shown(budget: dict[str, dict[str, Any]], running: bool, state: str, hit: list[tuple[str, str]]) -> dict[str, Any] | None:
    """At most one budget on the card: after a budget pause, the one that stopped it (``hit``: a limit really reached
    before a figure that could not be counted); otherwise the one closest to its limit, while running or at 75% or more.
    Never for a session in review, decided or closed. Budgets are about cost and safety, never research quality;
    `dridh research status` and the reader have them all."""
    if state not in ("OPEN", "PAUSED"):
        return None
    causes = dict(hit)
    rows = sorted(((causes.get(name) == REACHED, name in causes, float(b["used"] or 0) / float(b["limit"]), name, b)
                   for name, b in budget.items() if b.get("limit")),
                  key=lambda row: (row[0], row[1], 0 if row[1] and not row[0] else row[2]), reverse=True)  # uncounted: tokens first
    if not rows:
        return None
    _, _, share, name, b = rows[0]
    cause = causes.get(name)
    if not (running or share >= 0.75 or cause):  # warned at 75%, before it pauses at 100%
        return None
    figure = f"{number(b['used'])} of {number(b['limit'])} {BUDGET_LABELS.get(name, name)}"
    return {"name": name, "label": BUDGET_LABELS.get(name, name), "used": b["used"], "limit": b["limit"], "cause": cause,
            "text": f"at least {figure} · {UNCOUNTED}" if cause == UNCOUNTED else figure + (f" · {REACHED}" if cause else ""),
            "percent": round(100 * share), "reason": cause or ("near limit" if share >= 0.75 else "running")}


def _report_state(connection: sqlite3.Connection, session_id: str, dossier: dict[str, Any] | None) -> dict[str, Any] | None:
    """Whether the readable report of the latest dossier revision is written (the Coordinator reads it before starting a Report
    Writer; the decision form offers Approve only when it is)."""
    if not dossier:
        return None
    from dridh.research import report

    written = report.latest(connection, session_id, dossier["revision"])
    writer = None if written else report.writing(connection, session_id, dossier["revision"])
    return {"exists": written is not None, "being_written": writer is not None, "writing_since": (writer or {}).get("since"),
            "dossier_revision": dossier["revision"],
            "revision": (written or {}).get("revision"), "path": (written or {}).get("path")}


def list_sessions(connection: sqlite3.Connection, workspace: WorkspaceInfo | None = None) -> list[dict[str, Any]]:
    return [status(connection, r[0], workspace) for r in connection.execute("SELECT id FROM research_session ORDER BY number")]


def research_config_budget(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    """The budget recorded with the session when it was opened."""
    return json.loads(get(connection, session_id)["budget_json"])
