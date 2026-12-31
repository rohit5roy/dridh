"""Bridge operations behind the OpenCode plugin's hooks.

The plugin calls these from OpenCode hooks, never from the agent-facing ``dridh.bridge`` tool (they are not in its
allow-list), and only for Dridh agents (``dridh/...``): ordinary OpenCode sessions never reach Dridh state.

- ``hook.context``: a compact summary of the workspace's feature, stage, next human step and blockers, added to a Dridh
  agent's model request so it starts from Dridh's state instead of guessing.
- ``hook.tool_call``: metadata of one tool call made by a Dridh agent (tool, agent, session, status, duration, the keys
  and SHA-256 of the input, never the input itself), recorded in the ``tool_invocation`` audit table.
- ``hook.session_event``: one session event of a Dridh session (execution started/succeeded/failed/interrupted, idle,
  compaction), recorded the same way for correlation and status telemetry.

All three are best-effort: a workspace without Dridh, an old schema or a locked database yields an empty answer, never an
error that could disturb the OpenCode session.
"""

from __future__ import annotations

import re
import time
from types import SimpleNamespace
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

HOOK_OPERATIONS = frozenset({"hook.context", "hook.tool_call", "hook.session_event", "hook.model", "hook.research_next", "hook.research_began",
                             "hook.research_ended", "hook.mcp_check", "hook.mcp_capture", "hook.mcp_failed"})
MAX_CONTEXT_CHARS = 1400
SETUP_QUESTION = "Set up Dridh here: is this a new codebase or an existing repository?"
SETUP_CONTEXT = (
    "Dridh is not set up in this project yet. Unless workspace.init already succeeded in this conversation, set it up "
    f"yourself before anything else: ask the person once, with the question tool, \"{SETUP_QUESTION}\" (options: New codebase, "
    "Existing repository, Not now). On their answer call workspace.init with mode new or existing; never guess the mode and "
    "never send them to /dridh or dridh init for this. For an existing repository, then index the code (code_reacher.index) "
    "and say it can take a few minutes. If they say not now, answer what they asked and do not ask again in this session."
)
_NAME = re.compile(r"^[A-Za-z0-9_.:/-]{1,120}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


def is_dridh_agent(agent: object) -> bool:
    return isinstance(agent, str) and agent.startswith("dridh/")


def _name(value: object, field: str) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{field} must be a short identifier.")
    return value


def _workspace(request: Any):  # type: ignore[no-untyped-def]
    from dridh.workspace.layout import open_workspace, workspace_exists
    from dridh.workspace.paths import validate_workspace_root

    root = validate_workspace_root(request.workspace_root)
    return open_workspace(root) if workspace_exists(root) else None


def research_line(capabilities: dict[str, Any] | None) -> str:
    """What this installation can research and how it searches, in one line (from research.capabilities, read-only,
    no network): so the Coordinator never has to guess, or claim research is unavailable when it is not."""
    if not capabilities:
        return ""
    if not capabilities.get("available"):
        return ("Research: not available here (" + (capabilities.get("reason") or "the installed Dridh has no agents for research")
                + "). Do not offer it; say this reason.")
    web = capabilities.get("web") or {}
    if web.get("available"):
        providers = ", ".join(str(p.get("name")) for p in web.get("providers") or []) or "its own search"
        search = f"web search through {providers}"
    else:
        search = "no web search: " + (web.get("reason") or "none is configured")
    return ("Research: available (" + search + "). Pages and the person's browser (OpenCode Browse) are read by the "
            "agents of a research, which Dridh starts itself; the Coordinator never browses.")


def context_text(state: dict[str, Any], capabilities: dict[str, Any] | None = None) -> str:
    """The compact context block a Dridh agent sees at the top of its request."""

    lines: list[str] = []
    feature = state.get("feature")
    if not feature:
        lines.append("Dridh workspace: no feature yet. Nothing starts by itself: if the person describes something to build, "
                     "ask 'Start a feature for this?' and only then create it (coordinator.create_feature). Questions are just questions.")
    else:
        lines.append(f"Dridh workspace ({state.get('mode') or 'unknown'} codebase). Feature '{feature['slug']}': stage "
                     f"{feature['stage']} ({feature.get('stage_label') or feature['stage']}), status {feature['status']}.")
        action = state.get("human_action")
        if action:
            lines.append(f"Next human step: {action['text']}")
        blockers = [b for b in feature.get("blockers") or [] if b != "The feature is complete."]
        if blockers:
            lines.append("Blockers: " + "; ".join(blockers[:3]))
        found = state.get("discovery")
        if found:
            lines.append(f"Discovery: {found['answered']} of {found['total']} topics answered"
                         + (f"; next topic: {found['next']}." if found.get("next") else "; generate the use cases next." if found.get("ready_to_generate") else "."))
    problems = (state.get("health") or {}).get("problems") or []
    if problems:
        lines.append("Dridh health: " + " | ".join(p[:110] for p in problems[:3]) + ". Mention this to the person once, briefly.")
    line = research_line(capabilities)
    if line:
        lines.append(line)
    for session in (state.get("research") or {}).get("sessions") or []:
        if session["state"] not in ("APPROVED", "CLOSED"):
            lines.append(f"{session['session_id']} ({session['title'][:60]}): {session['says']}.")
    lines.append("Dridh's state is authoritative: read it with coordinator.get_context before acting. Approvals, checklist "
                 "ticks, starting execution and completing a feature are human-only; never claim them.")
    return "\n".join(lines)[:MAX_CONTEXT_CHARS]


def _record(request: Any, *, operation: str, agent: str, session_id: str | None, ok: bool, error_code: str | None,
            payload: dict[str, Any], duration_ms: int) -> bool:
    info = _workspace(request)
    if info is None:
        return False
    from dridh.state.invocations import InvocationRepository
    from dridh.state.store import StateStore

    caller = SimpleNamespace(source="hook", agent=agent, session_id=session_id)
    started = time.monotonic() - max(0, duration_ms) / 1000
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        InvocationRepository(connection, info.workspace_id).record(
            request_id=request.request_id, operation=operation, caller=caller, payload=payload, ok=ok,
            error_code=error_code, started=started)
    return True


def dispatch_hook(request: Any) -> dict[str, Any]:
    payload = request.payload or {}
    agent = payload.get("agent")
    if not is_dridh_agent(agent):
        return {"recorded": False, "text": "", "reason": "not a Dridh agent"}
    agent = _name(agent, "agent")
    session_id = payload.get("session_id")
    session_id = _name(session_id, "session_id") if session_id is not None else None
    try:
        if request.operation == "hook.context":
            info = _workspace(request)
            if info is None:
                return {"text": SETUP_CONTEXT}
            from dridh.ui.state import workspace_state

            try:
                from dridh.research import sessions

                capabilities = sessions.capabilities(info)
            except Exception:  # noqa: BLE001 - the context is never lost because research could not be read
                capabilities = None
            return {"text": context_text(workspace_state(info), capabilities)}
        if request.operation == "hook.tool_call":
            tool = _name(payload.get("tool"), "tool")
            status = payload.get("status")
            if status not in ("completed", "error"):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "status must be completed or error.")
            keys = payload.get("input_keys") or []
            digest = payload.get("input_sha256")
            if not isinstance(keys, list) or len(keys) > 50 or not all(isinstance(k, str) and len(k) <= 80 for k in keys):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "input_keys must be a short list of names.")
            if digest is not None and (not isinstance(digest, str) or not _SHA.match(digest)):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "input_sha256 must be a SHA-256 hex digest.")
            duration = payload.get("duration_ms") or 0
            # For Dridh's own tools, the operation the agent asked for (e.g. code_reacher.lookup), so searches can be counted.
            dridh_operation = payload.get("operation")
            if dridh_operation is not None and (not isinstance(dridh_operation, str) or not re.fullmatch(r"[a-z_]+(\.[a-z_]+)?", dridh_operation)):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "operation must be a Dridh operation name.")
            name = f"opencode.tool:{tool}:{dridh_operation}" if dridh_operation else f"opencode.tool:{tool}"
            refused = payload.get("refused") is True  # stopped before it ran, e.g. grep before a Code Reacher search
            recorded = _record(request, operation=name, agent=agent, session_id=session_id,
                               ok=status == "completed", error_code=None if status == "completed" else "TOOL_REFUSED" if refused else "TOOL_ERROR",
                               payload={"input_keys": sorted(keys), "input_sha256": digest},
                               duration_ms=int(duration) if isinstance(duration, int | float) else 0)
            return {"recorded": recorded}
        if request.operation == "hook.session_event":
            event = _name(payload.get("type"), "type")
            if not event.startswith("session."):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "Only session events are recorded.")
            failed = event in ("session.execution.failed", "session.compaction.failed")
            recorded = _record(request, operation=f"opencode.event:{event}", agent=agent, session_id=session_id,
                               ok=not failed, error_code="SESSION_FAILED" if failed else None, payload={}, duration_ms=0)
            return {"recorded": recorded}
        if request.operation in ("hook.research_next", "hook.research_began", "hook.research_ended"):
            return _research(request, payload, session_id)
        if request.operation == "hook.model":
            return _model(request, payload, agent, session_id)
        if request.operation in ("hook.mcp_check", "hook.mcp_capture", "hook.mcp_failed"):
            return _mcp(request, payload, agent, session_id)
    except DridhError as exc:
        if exc.code is ErrorCode.VALIDATION_FAILED:
            raise
        return {"recorded": False, "text": "", "reason": exc.code.value}
    except Exception as exc:  # noqa: BLE001 - a hook must never disturb the OpenCode session
        return {"recorded": False, "text": "", "reason": type(exc).__name__}
    raise DridhError(ErrorCode.VALIDATION_FAILED, "Unknown hook operation.")


def _mcp(request: Any, payload: dict[str, Any], agent: str, session_id: str | None) -> dict[str, Any]:
    """MCP tools for the agents of research (research/mcp.py): the check before a call answers allowed or not with the reason (a refusal here
    must reach the plugin, which then refuses the call); the capture after it saves the result; a browser call that failed is repaired."""
    from dridh.research import board, flow, mcp, ready
    from dridh.research.operations import WORKERS
    from dridh.state.store import StateStore

    checking = request.operation == "hook.mcp_check"
    if agent not in WORKERS or not session_id:
        return {"allowed": True, "reason": "not an agent of research"} if checking else {"captured": False}
    info = _workspace(request)
    if info is None:
        return {"allowed": False, "reason": "No Dridh workspace here."} if checking else {"captured": False}
    tool = _name(payload.get("tool"), "tool")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        if checking:
            try:
                return mcp.check(connection, info, opencode_session=session_id, tool=tool, arguments=payload.get("arguments"), about_to_run=True)
            except DridhError as refused:
                return {"allowed": False, "reason": refused.message, "details": list(refused.details), "recovery": refused.recovery}
        task = flow.of_conversation(connection, session_id)
        if request.operation == "hook.mcp_failed":
            if task is None or not mcp.of_browser(info, tool):
                return {"reconnect": False}
            return ready.browser_failed(connection, task["session_id"], str(payload.get("error") or "it did not answer"))
        record = mcp.capture(connection, info, opencode_session=session_id, tool=tool, arguments=payload.get("arguments"),
                             output=str(payload.get("output") or ""), actor=f"agent:{agent}")
        if record is not None and task is not None and task["role"] in flow.LOOKING and not record.get("unchanged"):
            for question, words in board.fits(connection, task["session_id"], str(payload.get("output") or ""), task["question"]).items():
                board.tell(connection, task["session_id"], question=question, source=record["evidence_id"], words=words, said_by="Dridh")
    if record is None:
        return {"captured": False}
    return {"captured": True, "evidence_id": record["evidence_id"], "revision": record["revision"], "type": record["type"]}


def _model(request: Any, payload: dict[str, Any], agent: str, session_id: str | None) -> dict[str, Any]:
    """Before every single model request of an agent with a model of its own: is it the one the person chose? The plugin blocks the request
    unless ``allowed``, before anything is sent."""
    from dridh.observability import model_choice
    from dridh.research import flow
    from dridh.research.operations import WORKERS
    from dridh.state.store import StateStore

    model = payload.get("model")
    if not isinstance(model, str) or "/" not in model:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "model must be provider/model.")
    info = _workspace(request)
    if info is None:
        return {"allowed": True}
    expected: str | None
    with StateStore(info.state_db, info.workspace_id) as store:
        task = flow.of_conversation(store.read(), session_id)
    if task is not None:
        expected = task["model"] or None
        if task["state"] == "CANCELLED":  # a finished one may still say that it is done; every operation is refused to it
            return {"allowed": False, "message": "This task of the research has ended."}
    elif agent in WORKERS and not (agent == "dridh/reviewer" and payload.get("feature") is True):
        return {"allowed": False, "message": "Dridh starts the agents of a research itself. Ask for research in the chat."}
    else:
        expected = model_choice.expected(info, agent)
    if task is not None and expected is None:  # the plan runs on the chat's own model: say which one it was
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            connection.execute("UPDATE research_task SET model=? WHERE id=? AND model=''", (model, task["id"]))
    if expected is None or expected == model:
        return {"allowed": True}
    return {"allowed": False, "expected": expected,
            "message": f"{agent.removeprefix('dridh/')} was about to use {model}, but you chose {expected}. Dridh stopped the request; nothing was sent."}


def _figures(value: Any) -> dict[str, float]:
    """Only numbers of a conversation (its tokens and cost), never anything else it carries."""
    given = value if isinstance(value, dict) else {}
    return {key: float(given[key]) for key in ("tokens", "cost_usd", "cache_read_tokens")
            if isinstance(given.get(key), int | float) and not isinstance(given.get(key), bool) and given[key] >= 0}


def _research(request: Any, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    """The plugin's side of a research: which agents to start now, the conversation it opened for each, and when a turn ended."""
    from dridh.research import coverage, dossier, flow, view
    from dridh.state import stamp
    from dridh.state.store import StateStore

    info = _workspace(request)
    if info is None:
        return {"start": [], "interrupt": [], "working": 0, "waiting": 0}
    with StateStore(info.state_db, info.workspace_id) as store:
        if request.operation == "hook.research_next":
            going = [r[0] for r in store.read().execute("SELECT id FROM research_session WHERE state='RUNNING'")]
            for research in going:
                coverage.prepare(store, info, research, max_seconds=5.0)
            # Asked every few seconds while agents work: it counts as a change only when it was one, or asking would lead to asking again.
            with store.transaction(audit=True) as connection:
                before = view.stamp(connection)
                busy = [{"chat": str(b.get("chat")), "why": str(b.get("why")), "minutes": b["minutes"] if isinstance(b.get("minutes"), int) else 0} for b in payload.get("busy") or [] if isinstance(b, dict)]
                found = flow.next_tasks(connection, info, _name(payload.get("owner"), "owner"), busy)
                changed = view.stamp(connection) != before
            if changed:
                stamp.write(info.root, store.read())
            if not found.get("start"):
                for research in going:
                    dossier.keep_up(info, store.read(), research)
            return found
        if session_id is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "session_id is required.")
        with store.transaction() as connection:
            if request.operation == "hook.research_began":
                task = payload.get("task")
                if not isinstance(task, int) or isinstance(task, bool):
                    raise DridhError(ErrorCode.VALIDATION_FAILED, "task must be a number.")
                flow.began(connection, task, session_id)
                if previous := _figures(payload.get("previous_totals")):
                    flow.count(connection, flow.task(connection, task), previous)
                return {"recorded": True}
            outcome = payload.get("outcome")
            if outcome not in ("succeeded", "failed", "interrupted"):
                raise DridhError(ErrorCode.VALIDATION_FAILED, "outcome must be succeeded, failed or interrupted.")
            item = flow.of_conversation(connection, session_id)
            if item is None:
                return {"recorded": False}
            flow.count(connection, item, _figures(payload.get("totals")))
            reply = flow.ended(connection, session_id, outcome, str(payload.get("detail") or "")[:1000])
    dossier.write(info, item["session_id"])
    return {"recorded": True, "ended": True, **reply}
