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
DOSSIER = (Answer("approve", "Approve the dossier"), Answer("request-changes", "Request changes"), Answer("reject", "Reject it"))
PLAN = (Answer("start", "Start research with this plan"), Answer("weights", "Use equal weights"),
        Answer("change", "Change the plan"))
CANCEL_RESEARCH = Answer("cancel", "Cancel research (nothing is gathered)")
SHOW_PLAN = Answer("show-plan", "Show the full plan")
COMPARISON = (Answer("confirm", "Compare them this way"), Answer("request-changes", "Change how they are compared"))
SHOW_SECTION, SHOW_SOURCES = Answer("next-section", "Show next section"), Answer("show-sources", "Show sources")
# Answers that show something and decide nothing: the plugin answers them with a card, and approval.record refuses them.
SHOW_REPORT, READ_REPORT = Answer("write-report", "Write the readable report"), Answer("read-report", "Read the report")
SHOWS = frozenset({"show-plan", "next-section", "show-sources", "write-report", "read-report"})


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
    where = {"research.plan": "the plan", "research.dossier": "the dossier", "research.budget": "a paused limit",
             "research.comparison": "how the options are compared"}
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
    if which in ("plan", "dossier-section", "dossier-sources", "report-text"):
        return _detail_card(info, which, subject, index)
    if which != "status":
        raise _error("Unknown card.", which, recovery="Ask for the status or the decisions.")
    state = workspace_state(info)
    sessions = (state.get("research") or {}).get("sessions") or []
    lines = [f"- {item['session_id']}: {str(item.get('state') or '').lower().replace('_', ' ')}"
             + (f", dossier {str(item['dossier'].get('status') or '').lower().replace('_', ' ')}" if item.get("dossier") else "")
             for item in sessions]
    doing = state.get("now") or {}
    nxt = (f"Next: answer {waiting[0]['subject']}'s form ({waiting[0]['title'].lower()})." if waiting
           else "Next: nothing needs you.")
    if doing.get("kind") == "working":
        since = f", for {_minutes(doing['since'])}" if doing.get("since") else ""
        lines_now = f"Now: {doing['text']}{since}\n\n"
    else:
        lines_now = ""
    return {"title": "Dridh status",
            "text": lines_now + f"Research sessions: {len(sessions)}\n\n" + "\n".join(lines or ["- none yet"])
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
            lines.append(f"- {item['session_id']}: {str(item.get('state') or '').lower().replace('_', ' ')}"
                         + (f", {item['overview']}" if item.get("overview") else "")
                         + (f". Report: {item['report']['path']}" if (item.get("report") or {}).get("path") else "")
                         + (f". Waiting for you: {wait['title'].lower()}" if wait else ""))
        return {"title": f"Research ({len(rows)})", "text": "\n".join(lines) if lines else "No research sessions yet."}
    docs = state.get("documents") or {}
    lines = []
    for key, document in docs.items():
        name = key.replace("_", " ")
        status = str(document.get("status") or "not started").lower().replace("_", " ")
        pending_one = next((d for d in waiting if d["kind"] == f"document.{key}"), None)
        lines.append(f"- {name}: {status}" + (" — waiting for you" if pending_one else ""))
    return {"title": f"Documents ({len(docs)})", "text": "\n".join(lines) if lines else "No documents yet."}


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
    if which == "report-text":
        path = str((session.get("report") or {}).get("path") or "")
        try:
            text = (info.project_root / path).read_text(encoding="utf-8") if path else ""
        except OSError as exc:
            raise _error("The report's file could not be read.", path) from exc
        if not text:
            raise _error("The report is not written yet.", subject)
        parts = chat_cards.report_parts(text)
        return {"title": f"The report for {subject}", "parts": parts, "path": path,
                "text": "\n\n".join(f"{part['title']}\n\n{part['text']}" for part in parts)}
    with StateStore(info.state_db, info.workspace_id) as store:
        body = dossier.dossier_json(store.read(), subject, int(revision))
    return chat_cards.sources_card(body) if which == "dossier-sources" else chat_cards.section_card(body, index)


# The limit names a session's budget shows, and the one `extend_budget` raises; the form asks for a whole number except for cost.
_LIMIT_FIELDS = {"total_tokens": ("max_total_tokens", "token", False), "model_cost_usd": ("max_model_cost_usd", "cost in USD", True),
                 "duration_minutes": ("max_duration_minutes", "time in minutes", False), "captures": ("max_captures", "capture", False),
                 "captured_bytes": ("max_captured_bytes", "captured bytes", False), "operations": ("max_operations", "operation", False)}


MOST_AT_ONCE = 10  # how many times higher a form may set a limit in one go


def _paused_limit(session: dict[str, Any]) -> dict[str, Any]:
    """Which limit the session stopped at: its raise-able name, a word for it, where it is now, and a higher one to suggest."""
    shown = session.get("budget_shown") or {}
    name = str(shown.get("name") or "total_tokens")
    field, word, decimal = _LIMIT_FIELDS.get(name, ("max_total_tokens", "token", False))
    current = float(shown.get("limit") or (session.get("budget") or {}).get(name, {}).get("limit") or 0)
    suggested = round(current * 2, 2) if decimal else int(current * 2)
    return {"name": field, "label": word, "current": current if decimal else int(current), "suggested": suggested, "decimal": decimal}


def _answered(brief: dict[str, Any]) -> bool:
    decision = brief.get("decision") or {}
    return bool(decision) and decision.get("revision") == brief.get("revision")


def _dossier_body(info: WorkspaceInfo, session: dict[str, Any]) -> dict[str, Any]:
    """The dossier revision in review, as written (empty when it cannot be read: the summary then has the counts only)."""
    try:
        from dridh.research import dossier
        from dridh.state.store import StateStore

        with StateStore(info.state_db, info.workspace_id) as store:
            return dossier.dossier_json(store.read(), session["session_id"], int(session["dossier"]["revision"]))
    except Exception:  # noqa: BLE001
        return {}


def _comparison_text(info: WorkspaceInfo, session: dict[str, Any]) -> str:
    """The options, criteria and weights proposed with the plan, as the person confirms them; empty when it has none."""
    definition = (session.get("brief") or {}).get("comparison")
    if not definition:
        return ""
    try:
        from dridh.research import comparison

        return comparison.summary_text(definition)
    except Exception:  # noqa: BLE001 - the card shows the rest of the plan
        return ""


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
            "detail": decision.detail, "limit": decision.extra.get("limit"), "checklist": decision.extra.get("checklist"),
            "review_id": decision.extra.get("review_id"), "report": decision.extra.get("report"),
            # an action: the command line each answer runs (read here, never taken from a reply), what each answer still
            # needs (a follow-up form), and whether it is offered on request (/dridh-actions) rather than waiting
            "argv": decision.extra.get("argv"), "then": decision.extra.get("then"), "long": decision.extra.get("long"),
            "inputs": decision.extra.get("inputs"), "offer": bool(decision.extra.get("offer")),
            "suggested_reason": decision.extra.get("suggested_reason"),  # what to ask for, filled in for the person to send or change
            "about": decision.extra.get("about"),  # what it is about, in the person's words (a document's session id says nothing)
            "asked_by": agent}


def report_writer_ended(info: WorkspaceInfo, session_id: str, writer: str) -> None:
    """The plugin saw a Report Writer's turn end: it no longer keeps another one from starting."""
    from dridh.research import report
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        report.release(connection, session_id, writer)


def pending(info: WorkspaceInfo, agent: str | None = None, *, offers: bool = False) -> dict[str, Any]:
    """Every decision waiting for the person, read-only: the research plan, a comparison, a dossier, a budget
    pause, and the documents in review. Each names its object, revision and hash, so a reply can be bound to it."""
    from dridh.ui.state import workspace_state

    state = workspace_state(info)
    decisions: list[Decision] = []
    for session in (state.get("research") or {}).get("sessions") or []:
        # a plan the person asked to change waits for the Researcher's next revision, not for them
        if session.get("state") == "BRIEFING" and session.get("brief") and not _answered(session["brief"]):
            brief = session["brief"]
            summary, full = chat_cards.plan_texts(session, _comparison_text(info, session))
            decisions.append(Decision("research.plan", session["session_id"], "The research plan is waiting for you", detail=summary,
                                      revision=brief.get("revision"), sha256=brief.get("sha256"),
                                      answers=(PLAN[0], *((PLAN[1],) if brief.get("comparison") else ()), PLAN[2],  # equal weights only where there are weights
                                               *((SHOW_PLAN,) if len(full) > len(summary) else ()), CANCEL_RESEARCH),
                                      extra={"continues": f"Continue {session['session_id']}."}))
        compared = _comparison_waiting(info, session)
        if compared is not None:
            decisions.append(compared)
        if session.get("dossier") and session["dossier"].get("status") == "IN_REVIEW":
            dossier = session["dossier"]
            written = bool((session.get("report") or {}).get("exists"))
            # the readable report comes before the decision: Approve is offered once it exists
            body = _dossier_body(info, session)
            # a source that changed blocks approval (dossier.refuse_stale_approval): say so and do not offer what would be refused
            blocked, ask = chat_cards.stale_text(dossier, body)
            decisions.append(Decision("research.dossier", session["session_id"], "The research dossier is waiting for your decision",
                                      detail="\n\n".join(part for part in (blocked, chat_cards.dossier_summary(session, body, written, bool(blocked))) if part),
                                      revision=dossier.get("revision"), sha256=dossier.get("markdown_sha256"),
                                      answers=(((READ_REPORT,) if written else (SHOW_REPORT,)) + ((DOSSIER[0],) if written and not blocked else ())
                                               + (SHOW_SECTION, SHOW_SOURCES, *DOSSIER[1:])),
                                      extra={"suggested_reason": ask, "continues": f"Carry on after {session['session_id']}'s decision.", "report": session.get("report")}))
        if session.get("state") == "PAUSED" and session.get("pause_reason") == "budget":
            shown = session.get("budget_shown") or {}
            reached = shown.get("cause") == "limit reached"
            limit = _paused_limit(session)
            # a limit is raised only where a limit is what stopped it (or is near); a figure that could not be counted, or a
            # limit raised since, only needs the person to go on
            by = f"{limit['suggested']:,}"
            answers = (*(() if reached else (Answer("continue", "Continue where it stopped"),)),
                       *((Answer("raise-to", f"Raise the {limit['label']} limit to {by} and continue"), Answer("raise", "Choose another limit"))
                         if shown and shown.get("cause") != "could not be counted" else ()),
                       Answer("no", "Leave it paused"))
            title = "stopped at a limit: raise it and continue, or leave it paused" if reached else "is paused: continue, or leave it paused"
            decisions.append(Decision("research.budget", session["session_id"], f"{session['session_id']} {title}",
                                      detail=chat_cards.paused_text(session), answers=answers,
                                      extra={"continues": f"Continue {session['session_id']}.", "fields": ["limit"], "limit": limit}))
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


def _comparison_waiting(info: WorkspaceInfo, session: dict[str, Any]) -> Decision | None:
    """A comparison the Researcher proposed after the plan was agreed: nothing is scored until the person confirms it. One
    proposed with the plan is confirmed by agreeing the plan, and has no form of its own."""
    if session.get("state") != "OPEN" or not any(item.get("kind") == "comparison" for item in session.get("needs_you") or []):
        return None
    from dridh.research import comparison
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store:
        connection = store.read()
        definition, revision, digest = comparison.current(connection, session["session_id"])
        if comparison.change_asked(connection, session["session_id"], revision):
            return None  # the Researcher is changing it: the next one gets its own form
    return Decision("research.comparison", session["session_id"], "Confirm how the options are compared",
                    detail=comparison.summary_text(definition), revision=revision, sha256=digest, answers=COMPARISON,
                    extra={"continues": f"Continue {session['session_id']}.", "about": "the comparison"})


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
        proposed = (brief.current(connection, subject) or {}).get("comparison")
        if answer == "weights" and proposed:  # agree with the comparison's weights shared equally: one decision
            agreed = brief.agree_with_equal_weights(connection, subject, actor=f"human:{reviewer}", source="CHAT",
                                                    expected_revision=int(now["revision"]))
            return {"agreed": True, "weights": "equal", "research": agreed}
        wanted = " ".join(str((fields or {}).get("reason") or "").split())
        if answer == "change" and wanted and wanted not in (brief.START, brief.CANCEL):  # what to change, in their words
            changed = brief.decide(connection, subject, "CHANGES_ASKED", actor=f"human:{reviewer}", source="CHAT",
                                   expected_revision=int(now["revision"]), note=wanted[:2000])
            return {"changes_asked": True, "note": wanted[:2000], "research": changed}
        label = {"start": "Start research", "weights": "Change the brief", "change": "Change the brief", "cancel": "Cancel research"}[answer]
        recorded = brief.answer(connection, question["questions"], [[label]], actor=f"human:{reviewer}")
        return {"recorded_brief": recorded}
    if kind == "research.comparison":
        from dridh.research import comparison

        if answer == "confirm":
            return {"comparison": comparison.confirm(connection, subject, expected_revision=int(now["revision"]),
                                                     expected_sha256=str(now["sha256"]), reviewer=reviewer)}
        return {"comparison": comparison.ask_for_change(connection, subject, expected_revision=int(now["revision"]), reviewer=reviewer,
                                                        note=str((fields or {}).get("reason") or ""))}
    if kind == "research.dossier":
        from dridh.research import dossier

        if answer == "approve":
            from dridh.research import report

            if report.latest(connection, subject, int(now["revision"])) is None:
                raise _error("The readable report is not written yet, so there is nothing to approve.", subject,
                             recovery="Wait for the Report Writer (the form shows Approve when the report exists), or choose "
                                      "'Write the readable report' on the form.", code=ErrorCode.APPROVAL_REQUIRED)
        decision = {"approve": "APPROVED", "request-changes": "CHANGES_REQUESTED", "reject": "REJECTED"}[answer]
        result = dossier.decide(connection, info, session_id=subject, decision=decision, reviewer=reviewer,
                                reason=str((fields or {}).get("reason") or ""), expected_revision=int(now["revision"]), expected_sha256=str(now["sha256"]))
        return {"dossier": result}
    if kind == "research.budget":
        from dridh.research import sessions

        if answer == "no":
            return {"left": "paused"}
        if answer == "continue":
            return {"research": sessions.continue_session(connection, subject, reviewer)}
        limit = (now.get("limit") or {}) if isinstance(now.get("limit"), dict) else {}
        name = str(limit.get("name") or "max_total_tokens")
        try:
            given = float(limit.get("suggested") or 0) if answer == "raise-to" else float(str((fields or {}).get("limit") or ""))
        except ValueError:
            given = 0.0
        if given <= 0:
            raise _error(f"Give the new {limit.get('label') or 'token'} limit in the form's number field.", code=ErrorCode.VALIDATION_FAILED)
        if given <= float(limit.get("current") or 0):
            raise _error(f"The new {limit.get('label') or 'token'} limit must be higher than now ({limit.get('current')}).",
                         code=ErrorCode.VALIDATION_FAILED, recovery=f"Try {limit.get('suggested')}.")
        # a limit only goes up, so a slip of the hand (a digit too many) could never be taken back
        most = float(limit.get("current") or 0) * MOST_AT_ONCE
        if most and given > most:
            raise _error(f"{given:,.10g} is more than {MOST_AT_ONCE} times the limit now ({limit.get('current'):,}), and a limit cannot be lowered again. "
                         "Nothing was changed.", code=ErrorCode.VALIDATION_FAILED, recovery=f"Give at most {most:,.10g}.")
        value: int | float = given if limit.get("decimal") else int(given)
        sessions.extend_budget(connection, subject, {name: value}, reviewer)
        return {"research": sessions.continue_session(connection, subject, reviewer)}

    raise _error("That kind of decision is not recorded from the chat yet.", kind, code=ErrorCode.VALIDATION_FAILED)
