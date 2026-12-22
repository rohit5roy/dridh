"""The decisions waiting for the person, and recording their answer from the chat.

The same decision service as the CLI (``dridh.approvals.decisions``): a decision is one object at one
revision with its hash, the answers allowed, and what happens next. Two bridge operations expose it:

* ``approval.pending`` (read-only): the Coordinator may read it to point at the right button; no other
  agent may. It changes nothing.
* ``approval.record``: records the answer of a chat form. Only the server plugin's form-reply handler
  calls it, as itself (source ``plugin-form``, ``agent`` None) and with a secret generated when the
  plugin starts and given to its bridge process only; the ``dridh.bridge`` and ``dridh.research`` tools
  refuse the operation by name, and they can never set or override the caller they are given. The
  answer, the revision and the hash are read from the settled form by the handler, never from a tool payload.

An outdated decision (the object moved) and a replayed one (already recorded) are refused.
"""

from __future__ import annotations

import hmac
import os
import sqlite3
from pathlib import Path
from typing import Any

from dridh.approvals import chat_cards
from dridh.approvals.decisions import Answer, Decision
from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo

PENDING, RECORD, SECRET, CARD = "approval.pending", "approval.record", "approval.secret", "approval.card"
APPROVAL_OPERATIONS = frozenset({PENDING, RECORD, SECRET, CARD})

# The form handler's secret, given by the plugin at startup over stdin (the bridge protocol), never in the
# environment or on a command line, so it is not in `ps` or /proc/environ. The bridge runs one process per call
# (the plugin spawns it per request), so it is kept in a file only the person can read, under their state folder,
# and every approval.record compares against it. It guards the supported tools against agents: a hostile process
# on the same machine can do anything a person can, and this does not claim otherwise.
_FORM_SECRET: str | None = None


def form_secret_path() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "dridh" / "form-secret"


def set_form_secret(secret: str) -> None:
    """Store the handler's secret: once per bridge process (a second call is refused), and in the person's state
    file (0600, atomically) so the next call's process can check it. The plugin gives a new one at each start."""
    global _FORM_SECRET
    if _FORM_SECRET is not None:
        raise _error("The form handler's secret is already set for this process.", code=ErrorCode.AUTHORIZATION_DENIED)
    if not secret or len(secret) < 32:
        raise _error("The form handler's secret is too short.", code=ErrorCode.VALIDATION_FAILED)
    path = form_secret_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(secret)
    os.replace(temporary, path)
    _FORM_SECRET = secret

# The answers of each kind, as buttons (the form's multiselect options).
YES_NO = (Answer("yes", "Yes, go ahead"), Answer("no", "No, leave it"))
DOSSIER = (Answer("approve", "Approve the dossier"), Answer("request-changes", "Request changes"), Answer("reject", "Reject it"))
PLAN = (Answer("start", "Start research with this plan"), Answer("weights", "Use equal weights"),
        Answer("change", "Change the plan"))
SHOW_PLAN = Answer("show-plan", "Show the full plan")
SHOW_SECTION, SHOW_SOURCES = Answer("next-section", "Show next section"), Answer("show-sources", "Show sources")
# Answers that show something and decide nothing: the plugin answers them with a card, and approval.record refuses them.
SHOWS = frozenset({"show-plan", "next-section", "show-sources"})


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def _check_caller(operation: str, agent: str | None, source: str | None = None) -> None:
    """Who may call each one: pending is the plugin's, also readable by the Coordinator; record is the plugin's
    alone (the form handler calls it as itself: source plugin, no agent - what the tools never send, since they
    always carry the agent of the session they run in). An agent is always refused for record."""
    if operation in (PENDING, CARD):
        if agent not in (None, "dridh/coordinator"):
            raise _error(f"{PENDING} is not available to {agent}.", code=ErrorCode.AUTHORIZATION_DENIED)
        return
    if operation == SECRET:  # the plugin itself, at startup: no agent
        if agent is not None:
            raise _error(f"{SECRET} is not available to {agent}.", code=ErrorCode.AUTHORIZATION_DENIED)
        return
    if agent is not None:
        raise _error(f"{RECORD} is not available to any agent: the person answers the form, and the server records it.",
                     str(agent), code=ErrorCode.AUTHORIZATION_DENIED,
                     recovery="Ask the person to answer the decision form in their chat.")
    if source != "plugin-form":  # the form handler's own source: the tools always send "plugin"
        raise _error(f"{RECORD} is recorded by the server plugin's form handler only.", str(source), code=ErrorCode.AUTHORIZATION_DENIED)


def card(info: WorkspaceInfo, which: str, subject: str = "", index: int = 0) -> dict[str, Any]:
    """A read-only card for the chat (the status, or what waits), short lines and no table. Every number and name in it is
    read from Dridh's records here; the plugin only shows the text."""
    from dridh.ui.state import workspace_state

    waiting = pending(info)["decisions"]
    where = {"research.plan": "the plan", "research.dossier": "the dossier", "research.budget": "a paused limit"}
    lines_waiting = [f"- {item['subject']}: {where.get(item['kind'], item['title'].lower())} ({item['title'].lower()})" for item in waiting]
    if which == "decisions":
        if not waiting:
            return {"title": "Nothing is waiting for you", "text": "Nothing needs your decision right now.", "count": 0}
        return {"title": f"{len(waiting)} waiting for you",
                "items": [{"subject": item["subject"], "kind": item["kind"], "what": where.get(item["kind"], item["title"].lower())} for item in waiting],
                "text": "What waits for your decision:\n\n" + "\n".join(lines_waiting)
                + "\n\nEach has its own form in the chat where the work started: answer it there.",
                "count": len(waiting)}
    if which in ("plan", "dossier-section", "dossier-sources"):
        return _detail_card(info, which, subject, index)
    if which != "status":
        raise _error("Unknown card.", which, recovery="Ask for the status or the decisions.")
    state = workspace_state(info)
    sessions = (state.get("research") or {}).get("sessions") or []
    lines = [f"- {item['session_id']}: {str(item.get('state') or '').lower().replace('_', ' ')}"
             + (f", dossier {str(item['dossier'].get('status') or '').lower().replace('_', ' ')}" if item.get("dossier") else "")
             for item in sessions]
    nxt = (f"Next: answer {waiting[0]['subject']}'s form ({waiting[0]['title'].lower()})." if waiting
           else "Next: nothing needs you.")
    return {"title": "Dridh status",
            "text": f"Research sessions: {len(sessions)}\n\n" + "\n".join(lines or ["- none yet"])
            + f"\n\nWaiting for you: {len(waiting)}\n\n{nxt}",
            "count": len(waiting)}


def _detail_card(info: WorkspaceInfo, which: str, subject: str, index: int) -> dict[str, Any]:
    """The longer card a form opens: the whole plan, a section of the dossier in review, or its sources."""
    from dridh.ui.state import workspace_state

    session = next((item for item in (workspace_state(info).get("research") or {}).get("sessions") or []
                    if item["session_id"] == subject), None)
    if session is None:
        raise _error("There is no such research session.", subject, recovery="Ask for the decisions card.")
    if which == "plan":
        summary, full = chat_cards.plan_texts(session, _comparison_text(info, session))
        return {"title": f"The full plan for {subject}", "text": full}
    from dridh.research import dossier
    from dridh.state.store import StateStore

    revision = (session.get("dossier") or {}).get("revision")
    if not revision:
        raise _error("There is no dossier in review for this session.", subject)
    with StateStore(info.state_db, info.workspace_id) as store:
        body = dossier.dossier_json(store.read(), subject, int(revision))
    return chat_cards.sources_card(body) if which == "dossier-sources" else chat_cards.section_card(body, index)


def _comparison_text(info: WorkspaceInfo, session: dict[str, Any]) -> str:
    """The options, criteria and weights of the plan's comparison, as the person confirms them; empty when it has none."""
    if not session.get("comparison"):
        return ""
    try:
        from dridh.research import comparison, sessions
        from dridh.state.store import StateStore

        with StateStore(info.state_db, info.workspace_id) as store:
            definition = (sessions.current_plan(store.read(), session["session_id"]) or {}).get("comparison") or {}
        return comparison.summary_text(definition) if definition else ""
    except Exception:  # noqa: BLE001 - the card shows the rest of the plan
        return ""


def _store(info: WorkspaceInfo) -> sqlite3.Connection:
    from dridh.state.store import StateStore

    return StateStore(info.state_db, info.workspace_id).read()


def _bound(decision: Decision, agent: str | None) -> dict[str, Any]:
    return {"kind": decision.kind, "subject": decision.subject, "title": decision.title, "question": decision.title,
            "revision": decision.revision, "sha256": decision.sha256,
            "answers": [{"value": answer.value, "label": answer.label} for answer in decision.answers],
            "continues": decision.extra.get("continues"), "fields": list(decision.extra.get("fields") or []),
            "detail": decision.detail, "limit": decision.extra.get("limit"), "asked_by": agent}


def pending(info: WorkspaceInfo, agent: str | None = None) -> dict[str, Any]:
    """Every decision waiting for the person, read-only: the research plan, a comparison, a dossier, a budget
    pause, and the documents in review. Each names its object, revision and hash, so a reply can be bound to it."""
    from dridh.ui.state import workspace_state

    state = workspace_state(info)
    decisions: list[Decision] = []
    for session in (state.get("research") or {}).get("sessions") or []:
        if session.get("state") == "BRIEFING" and session.get("brief"):
            brief = session["brief"]
            summary, full = chat_cards.plan_texts(session, _comparison_text(info, session))
            decisions.append(Decision("research.plan", session["session_id"], "The research plan is waiting for you", detail=summary,
                                      revision=brief.get("revision"), sha256=brief.get("sha256"),
                                      answers=PLAN + ((SHOW_PLAN,) if len(full) > len(summary) else ()),
                                      extra={"continues": f"Continue {session['session_id']}."}))
        if session.get("dossier") and session["dossier"].get("status") == "IN_REVIEW":
            dossier = session["dossier"]
            decisions.append(Decision("research.dossier", session["session_id"], "The research dossier is waiting for your decision",
                                      detail=chat_cards.dossier_summary(session),
                                      revision=dossier.get("revision"), sha256=dossier.get("markdown_sha256"),
                                      answers=(DOSSIER[0], SHOW_SECTION, SHOW_SOURCES, *DOSSIER[1:]),
                                      extra={"continues": f"Carry on after {session['session_id']}'s decision."}))
        if session.get("state") == "PAUSED" and session.get("pause_reason") == "budget":
            shown = session.get("budget_shown") or {}
            current = int(float((session.get("budget") or {}).get("total_tokens", {}).get("limit") or shown.get("limit") or 0))
            decisions.append(Decision("research.budget", session["session_id"],
                                      f"{session['session_id']} paused at a limit: raise it and continue, or leave it paused",
                                      detail=chat_cards.paused_text(session),
                                      answers=(Answer("raise", "Raise the limit and continue"), Answer("no", "Leave it paused")),
                                      extra={"continues": f"Continue {session['session_id']}.", "fields": ["limit"],
                                             "limit": {"current": current, "suggested": current * 2}}))
    for key, document in (state.get("documents") or {}).items():
        review, summary = document.get("review") or {}, document.get("status")
        if review.get("status") == "OPEN" and summary not in ("APPROVED",):
            decisions.append(Decision(f"document.{key}", str(document.get("document")), f"The {key.replace('_', ' ')} is waiting for you",
                                      revision=review.get("revision"), sha256=document.get("sha256"), answers=YES_NO,
                                      extra={"continues": f"Carry on after the {key.replace('_', ' ')} approval."}))
    from dridh.approvals import decisions as service

    name = service.remembered()
    return {"decisions": [_bound(decision, agent) for decision in decisions],
            # the form asks for the name only when there is none yet (a string field), never a key
            "reviewer": name or "", "reviewer_known": bool(name)}


def current(info: WorkspaceInfo, kind: str, subject: str) -> dict[str, Any] | None:
    """The pending decision as it is now (for the outdated check): its revision and hash, or None if gone."""
    return next((item for item in pending(info)["decisions"] if item["kind"] == kind and item["subject"] == subject), None)


def record(info: WorkspaceInfo, payload: dict[str, Any], caller: Any) -> dict[str, Any]:
    """Record one form's answer, through the same domain functions as the CLI.

    Refused: an agent caller; an answer for a decision that is gone or moved (outdated); the same form twice
    (replayed); an answer the decision does not allow."""
    agent = getattr(caller, "agent", None)
    _check_caller(RECORD, agent, getattr(caller, "source", None))
    # The handler's secret, generated when the plugin starts and given to this bridge process only: a tool call
    # cannot know it, even if it claims the handler's source.
    given = str(payload.get("form_secret") or "")
    try:
        stored = _FORM_SECRET or form_secret_path().read_text(encoding="utf-8").strip()
    except OSError:
        stored = ""
    if not stored or not hmac.compare_digest(given, stored):
        raise _error(f"{RECORD} needs the form handler's secret.", code=ErrorCode.AUTHORIZATION_DENIED,
                     recovery="Answer the decision form in the chat; agents cannot record decisions.")
    kind, subject = str(payload.get("kind") or ""), str(payload.get("subject") or "")
    revision, sha256 = payload.get("revision"), payload.get("sha256")
    answer, reviewer = str(payload.get("answer") or ""), str(payload.get("reviewer") or "").strip()
    if not reviewer:
        raise _error("A decision needs the person's name (asked once, then remembered).")
    if answer in SHOWS:
        raise _error("That answer shows something and decides nothing.", answer, recovery="Choose one of the decisions.")
    if answer == "change-name":  # no decision: the person gave another name; keep it, the card is posted again with it
        from dridh.approvals import decisions as service

        service.remember(reviewer)
        return {"recorded": False, "renamed": True, "reviewer": reviewer}
    from dridh.state.store import StateStore

    form_id = str(payload.get("form_id") or "").strip()
    if not form_id:
        raise _error("The form's id is required: it is what makes a second answer impossible.")
    with StateStore(info.state_db, info.workspace_id) as store:  # first: a replay is refused whatever the object is now
        if store.read().execute("SELECT 1 FROM approval_form_use WHERE form_id=?", (form_id,)).fetchone():
            raise _error("This form was already answered (a replayed form).", form_id, code=ErrorCode.INVALID_TRANSITION,
                         recovery="Ask for a fresh card: Dridh posts the current decision again.")
    now = current(info, kind, subject)
    if now is None:
        raise _error("That decision is no longer waiting: it was decided or the work moved on.", kind, subject,
                     code=ErrorCode.INVALID_TRANSITION, recovery="Open the chat again: Dridh posts the current card.")
    if str(now.get("revision") or "") != str(revision if revision is not None else "") or str(now.get("sha256") or "") != str(sha256 or ""):
        raise _error("The object changed since this form was posted, so nothing was recorded.", kind, subject,
                     code=ErrorCode.INVALID_TRANSITION, recovery="Dridh posts a fresh card with the new revision.")
    if answer not in {item["value"] for item in now["answers"]}:
        raise _error("The answer is not one this decision allows.", answer, ", ".join(item["value"] for item in now["answers"]))
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        if connection.execute("SELECT 1 FROM approval_form_use WHERE form_id=?", (form_id,)).fetchone():
            raise _error("This form was already answered (a replayed form).", form_id, code=ErrorCode.INVALID_TRANSITION,
                         recovery="Ask for a fresh card: Dridh posts the current decision again.")
        from dridh.approvals.human_approval import form_handler_scope

        with form_handler_scope():  # the person's own answer: the agent marker of the bridge does not apply, the channel is CHAT
            result = _apply(connection, info, kind, subject, answer, reviewer, now,
                            fields={"limit": payload.get("limit"), "reason": payload.get("reason")})
        connection.execute("INSERT INTO approval_form_use (form_id, workspace_id, kind, subject, answer, reviewer, recorded_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)", (form_id, info.workspace_id, kind, subject, answer, reviewer,
                                                            __import__("dridh.state.store", fromlist=["utc_now"]).utc_now()))
    from dridh.approvals import decisions as service

    try:
        service.remember(reviewer)  # asked once: the next form fills the name in (the person can still change it)
    except Exception:  # noqa: BLE001 - the decision is recorded; a settings file that cannot be written loses only the convenience
        pass
    return {"recorded": True, "kind": kind, "subject": subject, "answer": answer, "reviewer": reviewer, **result}


def _already(connection: sqlite3.Connection, subject: str, kind: str) -> bool:
    """Whether the same decision was already recorded (a replayed form)."""
    row = connection.execute("SELECT 1 FROM human_decision WHERE subject_kind=? AND subject_id=? AND decision_type IN "
                             "('RESEARCH_DECISION','HUMAN_APPROVAL','PLANNER_APPROVAL','LOT_REVIEW_APPROVAL') ORDER BY rowid DESC LIMIT 1",
                             (kind, subject)).fetchone()
    return row is not None


def _apply(connection: sqlite3.Connection, info: WorkspaceInfo, kind: str, subject: str, answer: str, reviewer: str,
           now: dict[str, Any], fields: dict[str, Any] | None = None) -> dict[str, Any]:
    """The one recording per kind, through the domain's own functions (the same the CLI calls)."""
    if _already(connection, subject, kind) and kind.startswith("document."):
        raise _error("This decision was already recorded (a replayed form).", kind, subject, code=ErrorCode.INVALID_TRANSITION)
    if kind == "research.plan":
        from dridh.research import brief

        question = brief.ask(connection, subject)
        if question is None:
            raise _error("The plan is no longer waiting.", subject)
        label = {"start": "Start research", "weights": "Use equal weights", "change": "Change the plan"}[answer]
        recorded = brief.answer(connection, question["questions"], [[label]], actor=f"human:{reviewer}")
        return {"recorded_brief": recorded}
    if kind == "research.dossier":
        from dridh.research import dossier

        decision = {"approve": "APPROVED", "request-changes": "CHANGES_REQUESTED", "reject": "REJECTED"}[answer]
        result = dossier.decide(connection, info, session_id=subject, decision=decision, reviewer=reviewer,
                                reason=str((fields or {}).get("reason") or ""), expected_revision=int(now["revision"]), expected_sha256=str(now["sha256"]))
        return {"dossier": result}
    if kind == "research.budget":
        from dridh.research import sessions

        if answer == "no":
            return {"left": "paused"}
        try:
            given = int(str((fields or {}).get("limit") or ""))
        except ValueError:
            given = 0
        if given <= 0:
            raise _error("Give the new token limit in the form's number field (limit).", code=ErrorCode.VALIDATION_FAILED)
        sessions.extend_budget(connection, subject, {"max_total_tokens": given}, reviewer)
        return {"research": sessions.continue_session(connection, subject, reviewer)}

    raise _error("That kind of decision is not recorded from the chat yet.", kind, code=ErrorCode.VALIDATION_FAILED)
