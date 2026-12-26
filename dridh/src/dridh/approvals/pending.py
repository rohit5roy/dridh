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

import hashlib
import hmac
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from dridh.approvals import chat_cards
from dridh.approvals.decisions import Answer, Decision
from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo

PENDING, RECORD, SECRET, CARD, KEY, JOB = ("approval.pending", "approval.record", "approval.secret", "approval.card", "approval.key",
                                          "approval.job")
APPROVAL_OPERATIONS = frozenset({PENDING, RECORD, SECRET, CARD, KEY, JOB})

# The form handler's secret, given by the plugin at startup over stdin (the bridge protocol), never in the
# environment or on a command line, so it is not in `ps` or /proc/environ. The bridge runs one process per call
# (the plugin spawns it per request), so its hash is kept in a file only the person can read, under their state folder,
# and every approval.record checks against it. Each running OpenCode registers its own. It guards the supported tools against agents: a hostile process
# on the same machine can do anything a person can, and this does not claim otherwise.
_FORM_SECRET: str | None = None


def form_secret_path() -> Path:
    """Where Dridh before 0.20 kept the one secret of whichever OpenCode started last. Still read, so an OpenCode that
    was running while Dridh was updated can go on recording."""
    return _state_folder() / "form-secret"


def form_secrets_dir() -> Path:
    return _state_folder() / "form-secrets"


def _state_folder() -> Path:
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "dridh"


SECRET_DAYS = 30  # an OpenCode that used its secret within this time is still running, as far as Dridh can tell


def _secret_file(secret: str) -> Path:
    return form_secrets_dir() / hashlib.sha256(secret.encode()).hexdigest()


def form_secret_known(given: str) -> bool:
    """Whether this is the secret of an OpenCode that registered it. Each running OpenCode (the terminal, the desktop app,
    another project) has its own, so none takes another's away. Only a hash is kept on disk."""
    if len(given) < 32:
        return False
    if _FORM_SECRET is not None and hmac.compare_digest(given, _FORM_SECRET):
        return True
    try:
        os.utime(_secret_file(given))  # in use: not removed as old
        return True
    except OSError:
        pass
    try:
        earlier = form_secret_path().read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return bool(earlier) and hmac.compare_digest(given, earlier)


def set_form_secret(secret: str) -> None:
    """Register the handler's secret: once per bridge process (a second call is refused), and as a hash in the person's
    state folder (0600) so the next call's process can check it. The plugin gives a new one at each start."""
    global _FORM_SECRET
    if _FORM_SECRET is not None:
        raise _error("The form handler's secret is already set for this process.", code=ErrorCode.AUTHORIZATION_DENIED)
    if not secret or len(secret) < 32:
        raise _error("The form handler's secret is too short.", code=ErrorCode.VALIDATION_FAILED)
    path = _secret_file(secret)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600))
    os.utime(path)
    for old in path.parent.iterdir():
        try:
            if time.time() - old.stat().st_mtime > SECRET_DAYS * 86_400:
                old.unlink()
        except OSError:
            continue  # another OpenCode is removing it too
    _FORM_SECRET = secret

# The answers of each kind, as buttons (the form's multiselect options).
YES_NO = (Answer("yes", "Yes, go ahead"), Answer("no", "No, leave it"))
# Answers that show something and decide nothing: the plugin answers them with a card, and approval.record refuses them.
SHOWS = frozenset({"read-report"})


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def _check_caller(operation: str, agent: str | None, source: str | None = None) -> None:
    """Who may call each one: pending is the plugin's, also readable by the Coordinator; record is the plugin's
    alone (the form handler calls it as itself: source plugin, no agent - what the tools never send, since they
    always carry the agent of the session they run in). An agent is always refused for record."""
    if operation in (PENDING, CARD, JOB):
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
        raise _error(f"{RECORD} is recorded by the server plugin's form handler only." if operation == RECORD
                     else f"{operation} is done by the server plugin's own handler only.", str(source), code=ErrorCode.AUTHORIZATION_DENIED)


def card(info: WorkspaceInfo, which: str, subject: str = "", index: int = 0) -> dict[str, Any]:
    """A read-only card for the chat (the status, or what waits), short lines and no table. Every number and name in it is
    read from Dridh's records here; the plugin only shows the text."""
    from dridh.ui.state import workspace_state

    waiting = pending(info)["decisions"]
    where = {"research.question": "your answer", "research.start": "the plan", "research.report": "the report", "models.pick": "which model to use"}
    lines_waiting = [f"- {item['subject']}: {where.get(item['kind'], item['title'].lower())} ({item['title'].lower()})" for item in waiting]
    if which == "decisions":
        if not waiting:
            return {"title": "Nothing is waiting for you", "text": "Nothing needs your decision right now.", "count": 0}
        return {"title": f"{len(waiting)} waiting for you",
                "items": [{"subject": item["subject"], "kind": item["kind"], "what": where.get(item["kind"], item["title"].lower())} for item in waiting],
                "text": "What waits for your decision:\n\n" + "\n".join(lines_waiting)
                + "\n\nEach has its own form in the chat where the work started: answer it there.",
                "count": len(waiting)}
    if which in ("research", "docs"):
        return _list_card(info, which, waiting)
    if which == "report-text":
        return _report_card(info, subject)
    if which != "status":
        raise _error("Unknown card.", which, recovery="Ask for the status or the decisions.")
    state = workspace_state(info)
    sessions = (state.get("research") or {}).get("sessions") or []
    lines = [f"- {item['session_id']}: {item['says']}" for item in sessions]
    doing = state.get("now") or {}
    nxt = (f"Next: answer {waiting[0]['subject']}'s form ({waiting[0]['title'].lower()})." if waiting
           else "Next: nothing needs you.")
    if doing.get("kind") == "working":
        since = f", for {_minutes(doing['since'])}" if doing.get("since") else ""
        lines_now = f"Now: {doing['text']}{since}\n\n"
    else:
        lines_now = ""
    return {"title": "Dridh status",
            "text": lines_now + f"Research: {len(sessions)}\n\n" + "\n".join(lines or ["- none yet"])
            + f"\n\nWaiting for you: {len(waiting)}\n\n{nxt}",
            "count": len(waiting)}


def _minutes(since: str) -> str:
    from dridh.ui.activity import _age

    minutes = _age(since) // 60
    return "less than a minute" if minutes < 1 else f"{minutes} minute{'' if minutes == 1 else 's'}"


def _list_card(info: WorkspaceInfo, which: str, waiting: list[dict[str, Any]]) -> dict[str, Any]:
    """`/dridh-research`: each research session, its state and what it waits for. `/dridh-docs`: each document and whether it
    waits for the person. Plain lines from Dridh's records; keys and settings are never on a card."""
    from dridh.ui.state import workspace_state

    state = workspace_state(info)
    if which == "research":
        rows = (state.get("research") or {}).get("sessions") or []
        lines = []
        for item in rows:
            wait = next((d for d in waiting if d["subject"] == item["session_id"]), None)
            lines.append(f"- {item['session_id']} {item['title']}: {item['says']}" + (f", {item['settled']} of {item['questions']} questions settled" if item["questions"] else "")
                         + f". Dossier: {item['dossier']['path']}" + (f". Report: {item['report']['path']}" if item["report"] else "")
                         + (f". Waiting for you: {wait['title'].lower()}" if wait else ""))
        return {"title": f"Research ({len(rows)})", "text": "\n".join(lines) if lines else "No research yet."}
    docs = state.get("documents") or {}
    lines = []
    for key, document in docs.items():
        name = key.replace("_", " ")
        status = str(document.get("status") or "not started").lower().replace("_", " ")
        pending_one = next((d for d in waiting if d["kind"] == f"document.{key}"), None)
        lines.append(f"- {name}: {status}" + (" — waiting for you" if pending_one else ""))
    return {"title": f"Documents ({len(docs)})", "text": "\n".join(lines) if lines else "No documents yet."}


def _report_card(info: WorkspaceInfo, subject: str) -> dict[str, Any]:
    """The whole report, part by part, opened from its form."""
    from dridh.research import report
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        written = report.latest(store.read(), subject)
    if written is None:
        raise _error("The report is not written yet.", subject)
    try:
        text = (info.project_root / written["path"]).read_text(encoding="utf-8")
    except OSError as exc:
        raise _error("The report's file could not be read.", written["path"]) from exc
    parts = chat_cards.report_parts(text)
    return {"title": f"The report for {subject}", "parts": parts, "path": written["path"], "text": "\n\n".join(f"{part['title']}\n\n{part['text']}" for part in parts)}


def store_key(info: WorkspaceInfo, payload: dict[str, Any], caller: Any) -> dict[str, Any]:
    """`approval.key`: the evaluator's key, as OpenCode holds it (its integration key screen), saved where Dridh reads keys: the
    person's own settings file, readable only by them. Only the server plugin may ask, with its secret: an agent never. The
    key is read from the request and never returned, logged or put in a message."""
    agent = getattr(caller, "agent", None)
    _check_caller(KEY, agent, getattr(caller, "source", None))
    if not form_secret_known(str(payload.get("form_secret") or "")):
        raise _error(f"{KEY} needs the server plugin's secret.", code=ErrorCode.AUTHORIZATION_DENIED)
    from dridh.jev import providers

    if payload.get("clear") is True:  # disconnected on OpenCode's key screen: forget the copy it handed over, nothing else
        return {"cleared": providers.clear_opencode_keys()}
    key = str(payload.get("key") or "").strip()
    if not key:
        raise _error("No key was given.")

    name = str(payload.get("provider") or "").strip()
    if not name:
        listed = (providers.status(info) or {}).get("providers") or []
        name = str((listed[0] or {}).get("name") or "") if listed else ""
    if not name:
        raise _error("No evaluator is chosen yet, so there is nothing to give a key to.", recovery="Choose an evaluator first (the Jev card).")
    try:
        providers.set_key(name, key, from_opencode=True)
    except ValueError:
        raise _error("That is not a usable key.") from None  # never the key, nor the validator's echo of it
    return {"stored": True, "provider": name, "key": "saved (not shown)"}


def _store(info: WorkspaceInfo) -> sqlite3.Connection:
    from dridh.state.store import StateStore

    return StateStore(info.state_db, info.workspace_id).read()


def _bound(decision: Decision, agent: str | None) -> dict[str, Any]:
    return {"kind": decision.kind, "subject": decision.subject, "title": decision.title, "question": decision.title,
            "revision": decision.revision, "sha256": decision.sha256,
            "answers": [{"value": answer.value, "label": answer.label} for answer in decision.answers],
            "continues": decision.extra.get("continues"), "fields": list(decision.extra.get("fields") or []),
            "detail": decision.detail, "checklist": decision.extra.get("checklist"),
            "review_id": decision.extra.get("review_id"), "report": decision.extra.get("report"),
            # an action: the command line each answer runs (read here, never taken from a reply), what each answer still
            # needs (a follow-up form), and whether it is offered on request (/dridh-actions) rather than waiting
            "argv": decision.extra.get("argv"), "then": decision.extra.get("then"), "long": decision.extra.get("long"),
            "inputs": decision.extra.get("inputs"), "offer": bool(decision.extra.get("offer")),
            "suggested_reason": decision.extra.get("suggested_reason"),  # what to ask for, filled in for the person to send or change
            "use": decision.extra.get("use"),  # the two models a research would start with
            "about": decision.extra.get("about"),  # what it is about, in the person's words (a document's session id says nothing)
            "asked_by": agent}


def pending(info: WorkspaceInfo, agent: str | None = None, *, offers: bool = False) -> dict[str, Any]:
    """Every decision waiting for the person, read-only: what research asks, and the documents in review. Each names its object, revision and
    hash, so a reply can be bound to it."""
    from dridh.ui.state import workspace_state

    state = workspace_state(info)
    from dridh.approvals import research as research_decisions

    decisions: list[Decision] = research_decisions.waiting(info)
    from dridh.approvals import documents as document_decisions

    decisions.extend(document_decisions.decisions(state.get("documents") or {}, info, str((state.get("feature") or {}).get("name") or "")))
    from dridh.approvals import actions

    decisions.extend(actions.waiting(info, state))
    if offers:  # what the person may choose at any time: listed by /dridh-actions, posted only when chosen
        for offer in actions.offers(info, state):
            decisions.append(Decision(offer.kind, offer.subject, offer.title, detail=offer.detail, revision=offer.revision,
                                      sha256=offer.sha256, answers=offer.answers, extra={**offer.extra, "offer": True}))
    from dridh.approvals import decisions as service

    name = service.remembered()
    return {"decisions": [_bound(decision, agent) for decision in decisions],
            # the form asks for the name only when there is none yet (a string field), never a key
            "reviewer": name or "", "reviewer_known": bool(name)}


def current(info: WorkspaceInfo, kind: str, subject: str) -> dict[str, Any] | None:
    """The pending decision as it is now (for the outdated check): its revision and hash, or None if gone."""
    return next((item for item in pending(info, offers=True)["decisions"] if item["kind"] == kind and item["subject"] == subject), None)


def _job_title(title: str, label: str) -> str:
    """The result card's title: the decision and the answer chosen, without the value it had (the card says the new one)."""
    import re

    label = re.sub(r" \(now [^)]*\)$", "", label)
    if " · " not in label and len(label) > 1 and label[1].islower():
        label = label[0].lower() + label[1:]
    return f"{title}: {label}"


def check_form_handler(payload: dict[str, Any], caller: Any) -> None:
    """Only the plugin's form handler records: its source, no agent, and its secret."""
    agent = getattr(caller, "agent", None)
    _check_caller(RECORD, agent, getattr(caller, "source", None))
    # The handler's secret, generated when the plugin starts and given to this bridge process only: a tool call
    # cannot know it, even if it claims the handler's source.
    if not form_secret_known(str(payload.get("form_secret") or "")):
        raise _error(f"{RECORD} needs the form handler's secret.", code=ErrorCode.AUTHORIZATION_DENIED,
                     recovery="Answer the decision form in the chat; agents cannot record decisions.")


def record(info: WorkspaceInfo, payload: dict[str, Any], caller: Any) -> dict[str, Any]:
    """Record one form's answer, through the same domain functions as the CLI.

    Refused: an agent caller; an answer for a decision that is gone or moved (outdated); the same form twice
    (replayed); an answer the decision does not allow."""
    check_form_handler(payload, caller)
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
    from dridh.approvals import actions

    if kind in actions.kinds():  # an action: "not now" records the answer only; anything else is queued and run once
        from dridh.state.store import utc_now

        if answer != actions.NOT_NOW:
            argv, then, _long = actions.command_for(now, answer, payload.get("values") or {}, reviewer)
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            connection.execute("INSERT INTO approval_form_use (form_id, workspace_id, kind, subject, answer, reviewer, recorded_at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?)", (form_id, info.workspace_id, kind, subject, answer, reviewer, utc_now()))
        from dridh.approvals import decisions as remembered_service

        try:
            remembered_service.remember(reviewer)
        except Exception:  # noqa: BLE001
            pass
        if answer == actions.NOT_NOW:
            return {"recorded": True, "kind": kind, "subject": subject, "answer": answer, "reviewer": reviewer, "nothing": True}
        from dridh.approvals import jobs

        label = next((item["label"] for item in now["answers"] if item["value"] == answer), answer)
        queued = jobs.queue(info, form_id=form_id, kind=kind, subject=subject, answer=answer, argv=argv, then=then,
                            reviewer=reviewer, title=_job_title(now["title"], label))
        return {"recorded": True, "kind": kind, "subject": subject, "answer": answer, "reviewer": reviewer, **queued}
    if kind == "research.start" and answer == "recheck":  # it takes seconds and asks outside services: never with the database open
        from dridh.approvals import research as research_decisions

        research_decisions.recheck(info, subject)
    if kind.startswith("document."):  # the services open their own transactions: apply first, then keep the form's id
        from dridh.approvals import documents as document_decisions
        from dridh.approvals.human_approval import form_handler_scope
        from dridh.state.store import utc_now

        with form_handler_scope():
            result = document_decisions.apply(info, kind, subject, answer, reviewer, now,
                                              {"reason": payload.get("reason"), "ticked": payload.get("ticked"), "values": payload.get("values")})
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            connection.execute("INSERT INTO approval_form_use (form_id, workspace_id, kind, subject, answer, reviewer, recorded_at) "
                               "VALUES (?, ?, ?, ?, ?, ?, ?)", (form_id, info.workspace_id, kind, subject, answer, reviewer, utc_now()))
        from dridh.approvals import decisions as remembered_service

        try:
            remembered_service.remember(reviewer)
        except Exception:  # noqa: BLE001
            pass
        return {"recorded": answer not in ("tick-checklist", "comment") or bool(result.get("approved")), "kind": kind, "subject": subject, "answer": answer, "reviewer": reviewer, **result}
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        if connection.execute("SELECT 1 FROM approval_form_use WHERE form_id=?", (form_id,)).fetchone():
            raise _error("This form was already answered (a replayed form).", form_id, code=ErrorCode.INVALID_TRANSITION,
                         recovery="Ask for a fresh card: Dridh posts the current decision again.")
        from dridh.approvals.human_approval import form_handler_scope

        with form_handler_scope():  # the person's own answer: the agent marker of the bridge does not apply, the channel is CHAT
            result = _apply(connection, info, kind, subject, answer, reviewer, now,
                            fields={"values": payload.get("values") or {}})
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
    from dridh.approvals import research as research_decisions

    if kind in research_decisions.KINDS:
        return research_decisions.apply(connection, info, kind, subject, answer, reviewer, now, dict((fields or {}).get("values") or {}))
    raise _error("That kind of decision is not recorded from the chat yet.", kind, code=ErrorCode.VALIDATION_FAILED)
