"""The research operations, reached through the ``dridh_research`` tool.

Dridh checks every call itself, whatever the OpenCode profile says: the agent must be allowed for the operation (operations.py), and an agent
that works on a research can only touch its own task: which research and which question it is comes from its conversation (flow.py), not from
what it says. What uses the network (searching, reading a page, asking Jev) runs with no database open, so agents that work at the same time never
wait for each other; what only reads never takes the database's lock, and what has to be weighed is weighed before it is taken. The dossier file is
written again by the plugin's regular call (hooks.py) and at the end of every step. Decisions are not operations: only the person makes them, on a form.
"""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.guidance import SWITCH_TO_COORDINATOR
from dridh.common.protocol import RESEARCH_READS
from dridh.research import board, comparison, coverage, evidence, findings, flow, limits, operations, plan, ready, report, review, search, sessions, structure, trust, web_evidence
from dridh.research import dossier as dossiers
from dridh.research import question as questions
from dridh.workspace.layout import WorkspaceInfo

COORDINATOR = "dridh/coordinator"
RESEARCH_OPERATIONS = operations.RESEARCH_OPERATIONS
# Read-only code lookups an agent of research may use (through dridh_code); everything else is refused to it.
ROLE_OF = {"research.plan": ("plan",), "research.review": ("review",), "research.second": ("second",), "research.sort": ("second",), "research.report.read": ("review-report",),
           "research.report.review": ("review-report",), "research.report.context": ("write",), "research.report.write": ("write",)}
ENDS = frozenset({"research.done", "research.plan", "research.review", "research.report.write", "research.report.review", "research.second"})  # a step ends with these
ANSWER_AT_MOST, NOTE_AT_MOST = 12_000, 4_000  # characters an agent may write; more is sent back to it, never cut
AT_MOST = 24_000  # characters of a page in one answer


SEARCH_PAUSE = 2.0  # seconds between two searches: engines take a quick series for a robot

def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def _caller(request: Any) -> tuple[str, str | None]:
    caller = request.caller
    if caller is None or caller.source != "plugin" or not caller.agent:
        raise _error("Research operations are available only to Dridh agents in OpenCode.", code=ErrorCode.AUTHORIZATION_DENIED,
                     recovery="Research is started in the chat. " + SWITCH_TO_COORDINATOR)
    allowed = operations.ALLOWED[request.operation]
    if caller.agent not in allowed:
        raise _error(f"{request.operation} is not available to {caller.agent}.", f"allowed: {', '.join(sorted(allowed))}", code=ErrorCode.AUTHORIZATION_DENIED,
                     recovery=None if caller.agent == COORDINATOR else SWITCH_TO_COORDINATOR)
    return caller.agent, caller.session_id


def dispatch_research(request: Any, workspace: WorkspaceInfo) -> dict[str, Any]:
    from dridh.state.store import StateStore, append_ledger

    agent, chat = _caller(request)
    operation, payload = request.operation, dict(request.payload or {})
    messages = [str(m) for m in payload.pop("person_messages", None) or [] if str(m).strip()]
    if operation == "research.report.write":
        with StateStore(workspace.state_db, workspace.workspace_id) as store, store.reading() as connection:
            writing = _task(connection, operation, agent, chat)
            payload = report.whole(connection, workspace, writing, payload)
        if isinstance(payload.get("synthesis"), dict):
            report.keep_draft(workspace, writing, payload["synthesis"])
    try:
        payload = operations.without_blanks(payload, operations.OPERATIONS[operation]["schema"])
        operations.check(operation, payload)
    except DridhError as refused:
        with contextlib.suppress(Exception), StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
            append_ledger(connection, "RESEARCH_PAYLOAD_REFUSED", f"agent:{agent}", {"operation": operation, "problems": [d.split(":")[0] for d in refused.details][:12]})
        if operation == "research.report.write":
            refused.recovery = report.ONLY_CHANGES
        raise
    if operation == "research.capabilities":
        return _capabilities(workspace, agent)
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        if agent == COORDINATOR or operation == "research.handoff.context":
            with store.reading() if operation in ("research.status", "research.dossier", "research.handoff.context") else store.transaction() as connection:
                result = _from_the_chat(connection, workspace, operation, payload, messages, chat, f"agent:{agent}")
            session_id = str(result.get("session_id") or payload.get("session_id") or "")
        else:
            with store.reading() as connection:
                task = _task(connection, operation, agent, chat)
            try:
                result = _work(store, workspace, operation, payload, task, f"agent:{agent}")
            except DridhError:
                raise
            except Exception as wrong:  # a fault in Dridh: the person sees it, and the agent is not left to try the same again and again
                with store.transaction() as connection:
                    sessions._event(connection, task["session_id"], "stuck", "dridh", detail={"why": f"{operation}: {type(wrong).__name__}: {wrong}"[:300], "task": task["id"]})
                raise _error("This is a fault in Dridh, not in what you sent. The person is told.", type(wrong).__name__, code=ErrorCode.INTERNAL_ERROR,
                             recovery="Sending the same again changes nothing. Go on without it, or end your turn.") from wrong
            session_id = task["session_id"]
    if session_id and (operation in ENDS or agent == COORDINATOR and operation not in ("research.status", "research.dossier")):
        dossiers.write(workspace, session_id)
    return result


def _task(connection: sqlite3.Connection, operation: str, agent: str, chat: str | None) -> dict[str, Any]:
    """The task this conversation was started for. It must still be the agent's, and be of the kind the operation is for."""
    task = flow.of_conversation(connection, chat)
    if task is None or flow.AGENTS[task["role"]] != agent:
        raise _error("This conversation works on no research.", code=ErrorCode.INVALID_TRANSITION, recovery="Dridh starts the agents of a research itself. End your turn.")
    if task["state"] != "RUNNING":
        raise _error("This task has ended.", code=ErrorCode.INVALID_TRANSITION, recovery="End your turn: say nothing more.")
    if operation in ROLE_OF and task["role"] not in ROLE_OF[operation]:
        raise _error(f"{operation} is not for this task ({task['role']}).", code=ErrorCode.INVALID_TRANSITION)
    return task


def _capabilities(workspace: WorkspaceInfo, agent: str) -> dict[str, Any]:
    from dridh.research import mcp

    if agent == COORDINATOR:  # what it needs to start one; how to plan it is the Researcher's
        return {**sessions.capabilities(workspace), "asked_of_the_person": {kind: {p.key: p.asks for p in questions.parts_of([kind])} for kind in questions.KINDS},
                "mcp_servers": [s["name"] for s in mcp.servers(workspace.project_root)], "browse": mcp.browse_capability(workspace.project_root)}

    return {**sessions.capabilities(workspace), "must_find_out": questions.ASPECTS, "criteria": comparison.TEMPLATES,
            "mcp_servers": [{"name": s["name"], "browser": s["browser"]} for s in mcp.servers(workspace.project_root)], "browse": mcp.browse_capability(workspace.project_root)}


# ------------------------------------------------------------------------------------------------- the chat


def _from_the_chat(connection: sqlite3.Connection, workspace: WorkspaceInfo, operation: str, payload: dict[str, Any], messages: list[str], chat: str | None,
                   actor: str) -> dict[str, Any]:
    from dridh.research import handoff, view

    if operation == "research.start":
        return sessions.start(connection, workspace, messages=messages, question=payload.get("question") or "", given_kinds=payload["kinds"], parts=payload.get("parts"),
                              suggestions=payload.get("suggestions"), actor=actor, chat=chat, new=payload.get("new") is True)
    if operation == "research.answer":
        if questions.said(payload["words"], messages) is None:
            raise _error("These are not the person's words.", recovery="Copy what they wrote in the chat exactly.")
        return sessions.answer(connection, payload["session_id"], payload["part"], payload["words"], said_in="chat", actor=actor)
    if operation == "research.status":
        listed = view.summaries(connection, workspace)
        return {"researches": [r for r in listed if payload.get("session_id") in (None, r["session_id"])]}
    if operation == "research.dossier":
        if not payload.get("session_id"):
            raise _error("Which research? Give its session_id (research.status lists them).")
        return dossiers.read(connection, workspace, payload["session_id"], payload.get("question"), payload.get("page") or 1)
    if operation == "research.handoff.link":
        return handoff.link(connection, feature=payload["feature"], session_id=payload["session_id"], actor=actor)
    if operation == "research.handoff.context":
        return handoff.context(connection, payload["feature"])
    raise _error("Unknown research operation.", operation)


# ------------------------------------------------------------------------------------------------- the agents of a research


def _target_question(task: dict[str, Any], payload: dict[str, Any]) -> str:
    """Resolve the question a finding/note targets: locked for single-question tasks, selectable among assigned questions for doc-level challenge tasks."""
    raw = str(task.get("question") or "")
    if "+" not in raw:
        return raw
    allowed = [q for q in raw.split("+") if q]
    given = str(payload.get("question") or "").strip()
    if not given:
        return allowed[0] if allowed else ""
    if given not in allowed:
        raise _error(f"This document-level task only covers {', '.join(allowed)}.", given)
    return given


def _work(store: Any, workspace: WorkspaceInfo, operation: str, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    outside = {"research.candidate": _candidate, "research.search": _search, "research.open": _open, "research.official": _official, "research.finding": _finding, "research.plan": _plan,
               "research.review": _review}.get(operation)
    if operation == "research.code.calls":
        from dridh.code_reacher.indexer import ensure_index

        ensure_index(workspace)
    if outside is not None:
        result = outside(store, workspace, payload, task, actor)
    elif operation in RESEARCH_READS:
        with store.reading() as connection:
            result = _inside(connection, workspace, operation, payload, task, actor)
    else:
        if operation in ("research.done", "research.wrong"):
            for qid in [q for q in str(task["question"]).split("+") if q]:
                coverage.prepare(store, workspace, task["session_id"], qid)
        if operation == "research.report.write":
            with store.reading() as connection:
                report.records(connection, workspace, task["session_id"])  # kept: under the lock only what changed since is read again
        with store.transaction() as connection:
            result = _inside(connection, workspace, operation, payload, task, actor)
    if task["role"] in flow.LOOKING and operation != "research.done" and "+" not in str(task["question"]):
        heard = []
        if board.has_tips(store.read(), task["session_id"], task["question"]):
            with store.transaction() as connection:
                heard = board.tips(connection, task["session_id"], task["question"])
        if heard:
            result = {**result, "tips": heard, "about_tips": "These saved pages may answer your question too (research.read). Check them; a tip is not proof."}
    return result


def _inside(connection: sqlite3.Connection, workspace: WorkspaceInfo, operation: str, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    from dridh.research import calculator, codebase
    from dridh.workspace import repositories

    session_id, question = task["session_id"], task["question"]
    if operation == "research.dossier":
        return dossiers.read(connection, workspace, session_id, payload.get("question"), payload.get("page") or 1)
    if operation == "research.read":
        return _read(connection, workspace, payload["evidence"], payload.get("find"), payload.get("page") or 1)
    if operation == "research.sort":
        if task["told"] not in flow.SORTS:
            raise _error("There is nothing to sort.", recovery="Send your answers with research.second.")
        placed = comparison.sort(connection, workspace, session_id, task["id"], choose=task["told"] == flow.SORT, marks=payload.get("marks"), best=payload.get("best"))
        if placed["done"]:
            flow.done(connection, task["id"], "", actor)
        return placed
    if operation == "research.second":
        return review.second(connection, task, payload["answers"])
    if operation == "research.report.read":
        return report.read(connection, workspace, session_id)
    if operation == "research.report.review":
        return review.record_report(connection, task, payload)
    if operation == "research.report.context":
        return report.context(connection, workspace, session_id, payload.get("page"))
    if operation == "research.report.write":
        return report.write(connection, workspace, task, payload["synthesis"], actor)
    evidence.require_running(connection, session_id)
    if operation == "research.done":
        return _done(connection, workspace, payload, task, actor)
    if operation == "research.owner":
        return _owner(connection, workspace, payload)
    if operation in ("research.code", "research.code.calls", "research.code.history"):
        repository = repositories.get(workspace, payload.get("repository"))
        where = {"session_id": session_id, "repository": repository.name, "root": repository.root, "actor": actor}
        if operation == "research.code":
            lines = payload.get("lines")
            saved = evidence.capture_code(connection, workspace, path=payload["path"], lines=tuple(lines) if lines else None, excerpts=[], **where)
            return {"evidence": saved["evidence_id"], "place": dossiers.title_of(saved), "text": evidence.read_blob(workspace, saved["content_sha256"])[:AT_MOST]}
        if operation == "research.code.calls":
            return codebase.call_paths(connection, workspace, symbol=payload["symbol"], direction=payload.get("direction", "callers"), depth=payload.get("depth", 2), **where)
        return codebase.history(connection, workspace, path=payload.get("path"), text=payload.get("text"), change=payload.get("change"), limit=payload.get("limit", 10), **where)
    if operation == "research.withdraw":
        used = [c["name"] for c in comparison.candidates(connection, session_id) if c["finding"] == payload["finding"]]
        cells = [f"{c['option']}: {c['criterion']}" for c in comparison.cells(connection, session_id).values() if c["finding"] == payload["finding"]]
        gone = findings.withdraw_finding(connection, session_id=session_id, finding_id=payload["finding"], reason=payload["reason"], actor=actor)
        return {**gone, **({"open_again": [*used, *cells], "next": "These rested on it and are open again: decide or fill them anew, with another finding."} if used or cells else {})}
    if operation == "research.disagree":
        sides = [[evidence.quote(connection, workspace, q["source"], q["words"])["ref"] for q in side] for side in payload["sides"]]
        return findings.record_contradiction(connection, workspace, session_id=session_id, description=payload["description"], sides=sides, actor=actor)
    if operation == "research.wrong":
        return _wrong(connection, workspace, payload, session_id)
    if operation == "research.note":
        _fits("The note", payload["text"], NOTE_AT_MOST)
        sessions.note(connection, session_id, payload["kind"], payload["text"], actor, question=_target_question(task, payload), source=payload.get("source") or "")
        return {"noted": True}
    if operation == "research.tip":
        return board.tip_from_agent(connection, session_id, payload["question"], payload["source"], payload["words"], f"the Investigator of {question}")
    if operation == "research.question":
        return {"added": plan.add_question(connection, session_id, payload, found_by=question, actor=actor)["id"]}
    if operation == "research.decide":
        return comparison.decide(connection, session_id, name=payload["name"], stage=payload["stage"], why=payload["why"], finding=payload.get("finding") or "",
                                 misses=payload.get("misses") or "", meets=payload.get("meets") or "")
    if operation == "research.cell":
        return comparison.record_cell(connection, session_id, **{k: payload[k] for k in payload})
    if operation == "research.calculate":
        return calculator.record_calculation(connection, workspace, session_id=session_id, record=payload, actor=actor)
    if operation == "research.tag":
        return structure.tag(connection, session_id, payload["finding"], payload["tags"], actor)
    if operation == "research.link":
        return structure.link(connection, session_id, payload["from"], payload["to"], payload["relation"], actor)
    if operation in ("research.estimate", "research.phases", "research.events", "research.positions", "research.walkthrough"):
        name = operation.split(".")[1]
        return getattr(structure, name)(connection, session_id, dict(payload[name]), actor)
    raise _error("Unknown research operation.", operation)


def _read(connection: sqlite3.Connection, workspace: WorkspaceInfo, evidence_id: str, find: str | None, page: int) -> dict[str, Any]:
    saved = evidence.get(connection, workspace, evidence_id, with_text=True)
    head = {"evidence": saved["evidence_id"], "title": dossiers.title_of(saved), "address": dossiers.address_of(saved), "saved": saved["captured_at"][:10]}
    if find:
        return {**head, "found": places(saved["text"], find) or "These words are not in it."}
    parts = dossiers.pages(saved["text"])
    if not 1 <= page <= len(parts):
        raise _error(f"There is no page {page}: this source has {len(parts)}.")
    return {**head, "page": page, "pages": len(parts), "text": parts[page - 1]}


def places(text: str, find: str) -> list[str]:
    """The parts of a saved page around the words that are looked for; without the exact words, the paragraph that has most of them."""
    out, low, start = [], text.casefold(), 0
    wanted = " ".join(find.split()).casefold()
    while wanted and len(out) < 6 and (at := low.find(wanted, start)) >= 0:
        out.append(text[max(0, at - 300):at + len(wanted) + 500].strip())
        start = at + len(wanted) + 500
    if out:
        return out
    paragraph, share = board.best_paragraph(text, find)
    return [paragraph] if share >= 0.5 else []


def _fits(what: str, text: str, at_most: int) -> None:
    if (length := len(questions.flat(text))) > at_most:
        raise _error(f"{what} is too long to keep: {length:,} characters, at most {at_most:,}. Nothing was cut and nothing was recorded.",
                     recovery="Say it shorter and send it again. Details belong in the findings; the report draws on those too.")


def _done(connection: sqlite3.Connection, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    if payload.get("waits_for"):
        service = payload["waits_for"]
        known = ready.latest(connection, task["session_id"]).get(service)
        if known is None or known["ok"]:
            raise _error(f"{ready.NAMES[service]} worked when it was last used.", recovery="Try it once more, or go another way.")
        return {**ready.wait_for(connection, task, service, known["detail"]), "next": "The question waits and is taken up again. End your turn."}
    _fits("The answer", payload["answer"], ANSWER_AT_MOST)
    _fits("What is missing", payload.get("missing") or "", NOTE_AT_MOST)
    if note := questions.own_notes(payload["answer"]):
        raise _error("The answer goes into the dossier as it is; this reads like a note to yourself.", note)
    if (words := questions.about_the_work(payload["answer"])) and not sessions.happened(connection, task["session_id"], "not_an_answer", task["id"]):
        sessions._event(connection, task["session_id"], "not_an_answer", "dridh", detail={"task": task["id"]})  # said once: these are only words to look at again
        return {"done": False, "next": f"The person reads this answer under the question, and \"{words}\" tells about the work. Answer the question itself, all of it as it is known "
                                       "now, and call research.done again."}
    if (score := questions.own_score(payload["answer"])) and task["question"] and "+" not in task["question"] and plan.rounds(connection, task["session_id"]) and plan.find(connection, task["session_id"], task["question"])["kind"] in questions.COMPARES \
            and not sessions.happened(connection, task["session_id"], "own_score", task["id"]):
        sessions._event(connection, task["session_id"], "own_score", "dridh", detail={"task": task["id"]})
        return {"done": False, "next": f"\"{score}\": Dridh calculates the scores from the values and shows them; another number beside them contradicts it. Leave scores out of the answer and call research.done again."}
    if few := limits.searched_enough(connection, workspace, task):
        return {"done": False, "missing": few, "next": f"Search in {limits.searches(connection, task['session_id'])} different ways for each of these before you say that it cannot be found. Go on in this same try."}
    missing = coverage.checks(connection, workspace, task["session_id"], task["question"])["missing"] if task["role"] == "investigate" and task["question"] and "+" not in task["question"] else []
    if plan.rounds(connection, task["session_id"]):
        missing = [m for m in missing if not m.endswith(coverage.LOOKED_AT)]  # that is the Reviewer's part: whoever collected the names is done
    if (mine := flow.share_of(task)) and missing:  # only its own options count here
        left = {name for share in comparison.shares(connection, task["session_id"], plan.find(connection, task["session_id"], task["question"])["aspect"]) for name in share}
        missing = [f"Not settled yet: {', '.join(name for name in mine if name in left)}"] if left & set(mine) else []
    if missing and not sessions.happened(connection, task["session_id"], "not_yet", task["id"]):
        sessions._event(connection, task["session_id"], "not_yet", "dridh", detail={"task": task["id"]})
        return {"done": False, "missing": missing, "next": "This is not enough yet. Go on in this same try. If there is really nowhere new to look, call research.done again."}
    if payload.get("missing"):
        sessions.note(connection, task["session_id"], "lead", sessions.MISSING + payload["missing"], actor, question=_target_question(task, payload), task=task["id"])
    flow.done(connection, task["id"], questions.flat(payload["answer"]), actor)
    return {"done": True, "next": "Your try is recorded. End your turn."}


def _owner(connection: sqlite3.Connection, workspace: WorkspaceInfo, payload: dict[str, Any]) -> dict[str, Any]:
    quoted = evidence.quote(connection, workspace, payload["source"], payload["words"])
    saved = evidence.get(connection, workspace, quoted["evidence_id"], verify=False)
    owner, address = questions.flat(payload["owner"]), dossiers.address_of(saved)
    if owner.casefold() not in " ".join(quoted["text"].split()).casefold():
        raise _error("The owner's name must stand in the words you quote.", owner)
    if not address:
        raise _error("The owner of a site is quoted from a page of that site.")
    trust.learn(connection, trust.site_of(address), [{"fact": "owner", "value": owner, "basis": "its own legal page", "detail": quoted["ref"]}])
    return {"site": trust.site_of(address), "owner": owner}


def _wrong(connection: sqlite3.Connection, workspace: WorkspaceInfo, payload: dict[str, Any], session_id: str) -> dict[str, Any]:
    """A site's record goes down only when a finding that is well proven, by another site, says the opposite."""
    saved, better = evidence.get(connection, workspace, payload["source"], verify=False), findings.get_finding(connection, session_id, payload["by"])
    address, weighed = dossiers.address_of(saved), coverage.weigh(connection, workspace, better)
    site = trust.site_of(address) if address else ""
    if not site or weighed["proof"] == "weak" or site in {s["site"] for s in weighed["sources"]}:
        raise _error("Only a finding that is well proven by another site can show that this one was wrong.", payload["by"])
    trust.judged(connection, site, -1, questions.flat(payload["why"]), f"{session_id}:{payload['by']}")
    return {"site": site, "record": trust.record(connection, site)}


# ------------------------------------------------------------------------------------------------- what uses the network


@contextlib.contextmanager
def _in_turn(workspace: WorkspaceInfo, name: str, pause: float = 0) -> Any:
    """One at a time over all processes: several Investigators asking a search engine at once would be refused as a robot."""
    import fcntl

    path = Path(workspace.root) / "state" / f"{name}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            time.sleep(max(0.0, pause - max(0.0, time.time() - path.stat().st_mtime)) if path.stat().st_size else 0)
            yield
            if pause:
                handle.write(".")
                handle.flush()
                os.utime(path)
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _search(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    from dridh.research import searxng_local

    session_id = task["session_id"]
    _allowed(store, session_id, "web")
    with store.reading() as connection:
        payload = limits.search(connection, workspace, task, payload)
    with _in_turn(workspace, "search", pause=SEARCH_PAUSE):
        with store.reading() as connection:
            same = board.same_search(connection, session_id, payload["query"])
        if same:
            with store.transaction() as connection:
                limits.searched(connection, task, payload)
            return {**same, "note": "This search was done already; these are its results."}
        found = failed = None
        cooldown_path = workspace.root / ".opencode" / "dridh" / "state" / "search-engines.json"
        cooldown = search.load_cooldown(cooldown_path)
        for again in (False, True):
            try:
                providers, why = sessions.search_providers(workspace)
                if not providers:
                    raise _error("Web search does not work here.", why, code=ErrorCode.DEPENDENCY_UNAVAILABLE)
                resolved = [searxng_local.resolve(p) for p in providers]
                primary_key = resolved[0].base_url or resolved[0].name
                skip = search.cooling(cooldown, primary_key) if resolved[0].kind == "searxng" else set()
                extra = {"disabled_engines": skip} if skip else {}
                found = search.run(resolved, fallback=sessions.research_config(workspace).search.fallback, query=payload["query"],
                                   limit=payload.get("limit", 10), filters=payload.get("filters"), **extra)
                if skip and not found["results"]:  # nothing left to ask: ask all engines again
                    found = search.run(resolved, fallback=sessions.research_config(workspace).search.fallback, query=payload["query"],
                                       limit=payload.get("limit", 10), filters=payload.get("filters"))
                if found["diagnostics"]["engines_unresponsive"]:
                    search.cool(cooldown, primary_key, found["diagnostics"]["engines_unresponsive"])
                search.save_cooldown(cooldown_path, cooldown)
                if found["results"] or not found["diagnostics"]["engines_unresponsive"]:
                    break
            except DridhError as error:
                failed = error
            if not again:
                with contextlib.suppress(Exception):
                    if providers and searxng_local.is_managed(providers[0]):
                        searxng_local.stop()  # it is started afresh for the second attempt
    if found is None:
        with store.transaction() as connection:  # kept also though the call is refused
            ready.record(connection, session_id, "search", False, failed.message if failed else "no answer", did="the browser is used to search, when the plan has it")
        raise _error("Web search does not work now, also after Dridh started it again.", *(failed.details if failed else ()), code=ErrorCode.DEPENDENCY_UNAVAILABLE,
                     recovery="Search in the browser instead when the plan has one, or go on with what you have. If you cannot: research.done with waits_for \"search\".")
    with store.transaction() as connection:
        silent = sorted({str(e[0] if isinstance(e, list | tuple) else e) for e in found["diagnostics"]["engines_unresponsive"]})
        before, weak = ready.latest(connection, session_id).get("search", {}), ", ".join(silent)
        if not before.get("ok") or (len(silent) > 1 and before.get("detail") != f"works, but these engines refuse now: {weak}"):
            ready.record(connection, session_id, "search", True, f"works, but these engines refuse now: {weak}" if len(silent) > 1 else f"{found['provider']} answers",
                         did=f"fewer engines answer ({weak} refuse now), so less is found" if len(silent) > 1 else "")
        saved = search.save(connection, session_id, found, actor)
        limits.searched(connection, task, payload)
        return {**saved, "note": f"Some engines refuse now ({weak}). Search less often and more exactly; for a site that matters, search on the site itself, in the browser when the plan has it."} if len(silent) > 1 else saved


def _allowed(store: Any, session_id: str, kind: str) -> None:
    with store.reading() as connection:
        evidence.require_running(connection, session_id)
        kinds = {s["kind"] for s in (plan.current(connection, session_id) or {}).get("sources") or []}
    if kind not in kinds:
        raise _error(f"The plan does not use {questions.SOURCES[kind]}.", code=ErrorCode.AUTHORIZATION_DENIED, recovery=f"The plan has: {', '.join(sorted(kinds))}.")


def _result(connection: sqlite3.Connection, session_id: str, name: str) -> str:
    """The address of a search result, so that no agent has to copy it."""
    search_id, rank = name.split("#")
    row = connection.execute("SELECT results_json FROM research_discovery WHERE session_id=? AND id=?", (session_id, search_id)).fetchone()
    found = {str(r["rank"]): r["url"] for r in json.loads(row[0])} if row else {}
    if rank not in found:
        raise _error(f"There is no result {name}.", f"{search_id} has: {', '.join(found) or 'no results'}")
    return str(found[rank])


def _open(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    session_id = task["session_id"]
    _allowed(store, session_id, "web")
    url = payload.get("url") or (f"https://github.com/{payload['github']}" if payload.get("github") else "")
    if payload.get("result"):
        with store.reading() as connection:
            url = _result(connection, session_id, payload["result"])
        payload = {**payload, "found_in": payload["result"].split("#")[0]}
    if not url:
        raise _error("Name a search result (result), a page (url) or a repository (github).")
    with store.reading() as connection:
        reached = limits.opening(connection, workspace, task, url, from_result=bool(payload.get("result")))
        known = None if payload.get("github") else board.saved_page(connection, session_id, url)
        look_up = trust.to_look_up(connection, url)
    config = sessions.research_config(workspace)
    if known is None:
        page = web_evidence.read_repository(payload["github"], config.web.github_token_env) if payload.get("github") else web_evidence.read_page(config, url, look_up=look_up)
        with store.reading() as connection:
            fits = board.fits(connection, session_id, page.text, task["question"])
        with store.transaction() as connection:
            saved = web_evidence.save(connection, workspace, session_id=session_id, page=page, actor=actor, found_in=payload.get("found_in"))
            for question, words in fits.items() if not saved.get("unchanged") else ():
                board.tell(connection, session_id, question=question, source=saved["evidence_id"], words=words, said_by="Dridh")
        known = saved["evidence_id"]
    if reached:
        with store.transaction() as connection:
            limits.opened(connection, task, url, reached)
    with store.reading() as connection:
        saved = evidence.get(connection, workspace, known, with_text=True)
        own = trust.own_place(connection, session_id, str(saved["source"].get("final_url") or saved["source"].get("url") or ""))
        judged = {about: trust.judge(connection, saved, about, own) for about in ("product", "quality")}
        answer = _read(connection, workspace, known, payload.get("find"), 1)
        if reached:
            answer["pages_left"] = limits.pages_left(connection, task, url, reached)
    return {**answer, "published": saved["source"].get("published") or "not stated", "author": saved["source"].get("author") or "not stated",
            "trust": {"for what a product does or costs": f"{judged['product']['level']}: {judged['product']['why']}", "for how good something is": f"{judged['quality']['level']}: {judged['quality']['why']}"},
            "next": "Write what matters down now (research.finding), with the exact words. Then go on."}


def _official(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    from dridh.research.web_capture import proxy_from_config

    _allowed(store, task["session_id"], "web")
    found = trust.official(payload["product"], payload.get("package") or "", proxy=proxy_from_config(sessions.research_config(workspace)))
    with store.transaction() as connection:
        for item in found:
            learned = [{"fact": "official", "value": payload["product"], "basis": item["basis"]}]
            if item.get("owner"):
                learned.append({"fact": "owner", "value": item["owner"], "basis": "directory", "detail": "Wikidata; can be out of date"})
            trust.learn(connection, trust.site_of(item["url"]), learned)
    return {"product": payload["product"], "official": [{"url": i["url"], "says": i["basis"]} for i in found]
            or "Neither Wikidata nor the package registry knows it. Its own repository or package page may name the official site."}


def _finding(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    _open_to_all(store, workspace, [q["source"] for q in payload.get("quotes") or []], payload.get("quotes") or [])
    target_q = _target_question(task, payload)
    payload.pop("question", None)
    asked = {k: payload.pop(k) for k in ("need", "option", "contradicts") if k in payload}
    fields = {**{k: v for k, v in payload.items() if k != "quotes"}, "quotes": payload.get("quotes") or []}
    scoped_task = {**task, "question": target_q}
    coverage.prepare(store, workspace, task["session_id"], target_q)
    with store.transaction() as connection:
        need = limits.finding(connection, workspace, scoped_task, {**asked, "claim": payload.get("claim")}, contested=str(payload.get("classification")).upper() == "CONTESTED")
        kept = findings.record_finding(connection, workspace, session_id=task["session_id"], question=target_q, actor=actor, **fields)
        if need:
            sessions._event(connection, task["session_id"], "serves", actor, detail={"question": target_q, "finding": kept["finding_id"], "need": need})
    with store.reading() as connection:
        weighed = coverage.weigh(connection, workspace, kept)
        left = coverage.checks(connection, workspace, task["session_id"], target_q)
        unmet = _unmet_needs(connection, task["session_id"], target_q)
    return {"finding": kept["finding_id"], "proof": weighed["proof"], **({"kept_as": kept["kept_as"]} if kept.get("kept_as") else {}), **({"needs": weighed["missing"]} if weighed["missing"] else {}),
            "sources": [f"{s['level']}: {s['why']}" for s in weighed["sources"]],
            **({"unmet_needs": unmet} if unmet is not None else {}),
            "your_question_still_needs": left["missing"] or "nothing a script can see; check \"done when\" yourself"}


def _unmet_needs(connection: sqlite3.Connection, session_id: str, qid: str) -> list[str] | None:
    """Short list of question needs that still have no linked finding, so cheaper investigators wrap up promptly."""
    if not qid or "+" in qid:
        return None
    item = plan.find(connection, session_id, qid)
    needs = item.get("needs") or [] if isinstance(item, dict) else []
    if not needs:
        return None
    met = set(coverage.serves(connection, session_id, qid).values())
    out: list[str] = []
    for i, entry in enumerate(needs, 1):
        nid = str(entry.get("id") or f"N{i}") if isinstance(entry, dict) else f"N{i}"
        text = str(entry.get("text") or "") if isinstance(entry, dict) else str(entry)
        if nid not in met:
            out.append(f"{nid}: {text[:80]}")
    return out


def _candidate(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    """A new option. With the funnel Dridh opens its own page first; whether it does what the person asks for is judged by that, not by its name."""
    session_id, name, url = task["session_id"], questions.flat(payload["name"]), questions.flat(payload.get("url") or "")
    given = {"name": name, "line": payload.get("line") or "", "found_in": payload.get("found_in") or "", "actor": actor}
    with store.reading() as connection:
        funnel, new = plan.funnel(connection, session_id), not any(c["key"] == comparison.key_of(name) for c in comparison.candidates(connection, session_id))
        if funnel and new and not url and not comparison.is_ours(name):  # a search showed it already
            url = _page_of(name, given["line"], [r for d in search.discoveries(connection, session_id) for r in d["results"]])
        page = board.saved_page(connection, session_id, url) if url else None
        if funnel and new:
            given["found_in"] = limits.seen_in(connection, task, given["found_in"])
            limits.candidate(connection, task, given["found_in"])
    note = ""
    if funnel and new and page is None and not comparison.is_ours(name):
        from dridh.common.bridge import leave_to_own_process

        leave_to_own_process()
        url, found, note = _own_page(workspace, name, given["line"], url)
        if found is not None:
            with store.transaction() as connection:
                page = web_evidence.save(connection, workspace, session_id=session_id, page=found, actor=actor)["evidence_id"]
    with store.transaction() as connection:
        added = comparison.add_candidate(connection, session_id, url=url, **given)
        if funnel and added["new"]:
            comparison.seen_at_the_door(connection, session_id, name, page or "", note)
            added["so_far"] = comparison.how_it_goes(connection, session_id)
    return added


def _page_of(name: str, line: str, results: list[dict[str, Any]]) -> str:
    """The result that is the option's own page: its address has the name, and what the result says fits what the option is said to be. The name alone is not enough: a job queue
    and a burger restaurant can share one."""
    about = board._words(line) - board._words(name)
    ranked = []
    for r in results:
        repository = trust.repository_of(r["url"])
        if trust._carries(r["url"], name) or (repository and comparison.key_of(repository.split("/")[1]) == comparison.key_of(name.split("(")[0])):
            if (both := len(about & board._words(f"{r.get('title') or ''} {r.get('snippet') or ''}"))) >= min(2, len(about)):
                ranked.append((both, bool(repository), r["url"]))
    return max(ranked)[2] if ranked else ""


def _own_page(workspace: WorkspaceInfo, name: str, line: str, url: str) -> tuple[str, Any, str]:
    """(address, the page, why there is none). Without an address, one search for the name with what it is said to be."""
    from dridh.research import searxng_local

    config = sessions.research_config(workspace)
    if not url:
        with contextlib.suppress(Exception):
            providers, _ = sessions.search_providers(workspace)
            with _in_turn(workspace, "search", pause=SEARCH_PAUSE):
                found = search.run([searxng_local.resolve(p) for p in providers], fallback=config.search.fallback, query=" ".join([name, *line.split()[:6]]), limit=limits.RESULTS)
            url = _page_of(name, line, found["results"])
            if not url and found["results"]:
                return "", None, "a search for it found no page of its own"
        if not url:
            return "", None, "no page was given, and the search does not answer now"
    try:
        return url, web_evidence.read_page(config, url, look_up=False), ""
    except DridhError as error:  # many sites refuse programs: that says nothing about the option
        return url, None, f"its page could not be opened ({error.message})"


def _open_to_all(store: Any, workspace: WorkspaceInfo, sources: list[str], quotes: list[dict[str, Any]]) -> None:
    """A page quoted from the person's browser is opened once without their sign-in: words that are not there are marked as visible after login."""
    from dridh.common.bridge import leave_to_own_process

    todo = []
    with store.reading() as connection:
        for quote in quotes:
            with contextlib.suppress(DridhError):
                saved = evidence.get(connection, workspace, quote["source"], verify=False)
                address, key = dossiers.address_of(saved), f"{saved['evidence_id']}@{saved['revision']}"
                if saved["type"] == "BROWSER" and address.startswith("http") and connection.execute(
                        "SELECT 1 FROM research_session_event WHERE session_id=? AND event='public_check' AND json_extract(detail_json, '$.evidence')=?",
                        (saved["session_id"], key)).fetchone() is None:
                    todo.append((saved["session_id"], key, address, quote["words"]))
    if todo:
        leave_to_own_process()
    for session_id, key, address, words in todo:
        try:
            public = evidence.locate(web_evidence.read_page(sessions.research_config(workspace), address, look_up=False).text, words) is not None
        except DridhError:
            public = False
        with store.transaction() as connection:
            sessions._event(connection, session_id, "public_check", "dridh", detail={"evidence": key, "public": public})


def _plan(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    """Keep the plan, and check for real that what it needs works, so the person sees both on "Start this research"."""
    session_id = task["session_id"]
    with store.reading() as connection:
        payload = plan.changed(connection, session_id, payload)
    kinds = {str(s.get("kind")) for s in payload.get("sources") or []}
    with store.transaction() as connection:
        if "browser" in kinds and "browser" not in ready.latest(connection, session_id):
            raise _error("Try the browser before you plan with it.", recovery="Open any public page with the browser tool once (navigate, then a snapshot), then send the plan again. "
                                                                               "If it fails, send the plan all the same: Dridh tells the person what to do.")
        recorded = plan.record(connection, session_id, payload, actor)
        if recorded.get("not_planned"):
            return {"plan": None, "not_planned": recorded["not_planned"], "next": "Nothing is wrong with these questions, but the person's request has these parts too, and no question points "
                    "at them. Read them (research.dossier, every page) and send the whole plan again. First let a question that already looks there serve them too (`serves` takes several). What says how the "
                    "report or the work must be, or is concluded from other answers (a verdict, a roadmap), goes to for_report; what they only tell about themselves too, as background. For what nobody would look into otherwise, add a question (aspect "
                    f"`{questions.ASKED}` when no other fits): the plan has {recorded['questions']}, and 10 to {plan.NORMAL} are normal for a request with so many parts. The person sees what is still left out."}
    checked = ready.check(workspace, kinds)
    from dridh.research import ranks

    if "web" in kinds:
        ranks.refresh_in_background()
    with store.transaction() as connection:
        for service, seen in checked.items():
            ready.record(connection, session_id, service, seen["ok"], seen["detail"], did=seen["did"])
        flow.done(connection, task["id"], "", actor)
        sessions.move(connection, session_id, "READY", actor, allowed=("PLANNING",))
    return {"plan": recorded["revision"], "next": "The plan goes to the person now. End your turn."}


def _review(store: Any, workspace: WorkspaceInfo, payload: dict[str, Any], task: dict[str, Any], actor: str) -> dict[str, Any]:
    with store.transaction() as connection:
        recorded = review.record(connection, workspace, task, payload)
        if recorded["left"]:
            return {"done": False, "left": recorded["left"], "next": "Your verdicts are saved; do not send them again. Still left is what `left` names: claims to judge, a few in each "
                    "call, and with the last ones `concerns` (or an empty list) and `against`. What you sent of those two now is not kept."}
        claims = review.quotes_of(connection, workspace, recorded["ask_jev"])
    jev = review.judge(workspace, claims) if claims else {"answers": {}, "by": "", "detail": ""}
    with store.transaction() as connection:
        return review.after_jev(connection, task, claims, jev)
