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

HOOK_OPERATIONS = frozenset({"hook.context", "hook.tool_call", "hook.session_event", "hook.research_event",
                             "hook.research_reconcile", "hook.research_model",
                             "hook.mcp_check", "hook.mcp_capture", "hook.brief_answer"})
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
        return ("Research: not available here (" + (capabilities.get("reason") or "the installed Dridh has no Researcher agent")
                + "). Do not offer it; say this reason.")
    web = capabilities.get("web") or {}
    if web.get("available"):
        providers = ", ".join(str(p.get("name")) for p in web.get("providers") or []) or "its own search"
        search = f"web search through {providers}"
    else:
        search = "no web search: " + (web.get("reason") or "none is configured")
    return ("Research: available (" + search + "). Pages and the person's browser (OpenCode Browse) are read by the "
            "Researcher inside a research session, after the brief is agreed; the Coordinator never browses.")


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
        if session.get("continue_requested"):
            lines.append(f"{session['session_id']}: the person asked to continue; hand it to the Researcher now "
                         "(the same session, never a new one).")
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
        if request.operation in ("hook.research_event", "hook.research_reconcile"):
            return _research_hook(request, payload, session_id)
        if request.operation == "hook.research_model":
            return _research_model(request, payload, session_id)
        if request.operation in ("hook.mcp_check", "hook.mcp_capture"):
            return _mcp(request, payload, agent, session_id)
        if request.operation == "hook.brief_answer":
            return _brief_answer(request, payload, agent)
    except DridhError as exc:
        if exc.code is ErrorCode.VALIDATION_FAILED:
            raise
        return {"recorded": False, "text": "", "reason": exc.code.value}
    except Exception as exc:  # noqa: BLE001 - a hook must never disturb the OpenCode session
        return {"recorded": False, "text": "", "reason": type(exc).__name__}
    raise DridhError(ErrorCode.VALIDATION_FAILED, "Unknown hook operation.")


def _brief_answer(request: Any, payload: dict[str, Any], agent: str) -> dict[str, Any]:
    """The person answered a research brief question in the conversation (OpenCode's `question` tool, which only the
    person can answer): record it as their decision, source CHAT. Only Dridh's own question for a waiting revision counts."""
    from dridh.research import brief
    from dridh.state.store import StateStore

    if agent not in ("dridh/coordinator", "dridh/researcher"):
        return {"recorded": []}
    info = _workspace(request)
    if info is None:
        return {"recorded": []}
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return {"recorded": brief.answer(connection, payload.get("questions"), payload.get("answers"))}


def _mcp(request: Any, payload: dict[str, Any], agent: str, session_id: str | None) -> dict[str, Any]:
    """MCP tools for the Researcher (research/mcp.py): the check before a call answers allowed or not with the reason
    (a refusal here must reach the plugin, which then refuses the call); the capture after it records the result."""
    from dridh.research import mcp
    from dridh.state.store import StateStore

    if agent != "dridh/researcher" or not session_id:
        return {"allowed": True, "reason": "not the Researcher"} if request.operation == "hook.mcp_check" else {"captured": False}
    info = _workspace(request)
    if info is None:
        return {"allowed": False, "reason": "No Dridh workspace here."} if request.operation == "hook.mcp_check" else {"captured": False}
    tool = _name(payload.get("tool"), "tool")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        if request.operation == "hook.mcp_check":
            try:
                return mcp.check(connection, info, opencode_session=session_id, tool=tool, arguments=payload.get("arguments"), about_to_run=True)
            except DridhError as refused:
                return {"allowed": False, "reason": refused.message, "details": list(refused.details), "recovery": refused.recovery}
        record = mcp.capture(connection, info, opencode_session=session_id, tool=tool, arguments=payload.get("arguments"),
                             output=str(payload.get("output") or ""), actor=f"agent:{agent}")
    if record is None:
        return {"captured": False}
    return {"captured": True, "evidence_id": record["evidence_id"], "revision": record["revision"], "type": record["type"]}


def _idle(value: object) -> dict[str, Any] | None:
    """A ``time.idle`` observation as the plugin reports it: value, unset or unavailable (RESEARCH.md §3.2)."""
    if not isinstance(value, dict) or value.get("state") not in ("value", "unset", "unavailable"):
        return {"state": "unavailable"}
    if value["state"] == "value":
        number = value.get("value")
        return {"state": "value", "value": number} if isinstance(number, int) and not isinstance(number, bool) else {"state": "unavailable"}
    return {"state": value["state"]}


def _turn(value: object) -> dict[str, Any]:
    """OpenCode's record of the conversation's latest execution: when it began and ended, and how. Times and one word only."""
    given = value if isinstance(value, dict) else {}
    out: dict[str, Any] = {key: given[key] for key in ("busy", "idle") if isinstance(given.get(key), int) and not isinstance(given.get(key), bool)}
    if given.get("outcome") in ("succeeded", "failed", "interrupted"):
        out["outcome"] = given["outcome"]
    return out


def _research_model(request: Any, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    """The Researcher's model is checked before each model call; the plugin blocks the call unless ``allowed``."""
    from dridh.research import disclosure
    from dridh.state.store import StateStore

    if session_id is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "session_id is required.")
    model = payload.get("model")
    if not isinstance(model, str) or "/" not in model:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "model must be provider/model.")
    info = _workspace(request)
    if info is None:
        return {"allowed": True, "reason": "no workspace"}
    from dridh.research import executions, sessions

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        seen = disclosure.observe_model(connection, info, session_id, model)
        if not seen["allowed"]:
            return seen
        # the budget is checked before each model call too, not only before the next research operation: a session
        # past a limit (or with a tokens or cost limit it cannot check) pauses, and its model calls are stopped
        bound = executions.bound_session(connection, session_id)
        refused = bound and sessions.check_before_model_call(connection, bound, "opencode:model.request")
        return {**seen, "allowed": False, "message": refused} if refused else seen


def _step_figures(data: dict[str, Any]) -> dict[str, Any]:
    """Only the numbers of a model step (its tokens and cost), never anything else it carries: what the budget needs."""
    def number(value: Any) -> int | float | None:
        return value if isinstance(value, int | float) and not isinstance(value, bool) else None

    tokens = data.get("tokens") if isinstance(data.get("tokens"), dict) else {}
    cache = tokens.get("cache") if isinstance(tokens.get("cache"), dict) else {}
    figures = {key: number(tokens.get(key)) for key in ("input", "output", "reasoning")}
    figures["cache"] = {key: number(cache.get(key)) for key in ("read", "write")}
    return {"tokens": figures, "cost": number(data.get("cost"))}


def _research_hook(request: Any, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
    """Execution events and reconciliation reads of OpenCode sessions bound to research sessions (§3.2)."""
    from dridh.research import executions
    from dridh.state.store import StateStore

    if session_id is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "session_id is required.")
    info = _workspace(request)
    if info is None:
        return {"recorded": False, "reason": "no workspace"}
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        # Turn events go to executions.on_event even before the conversation is bound: a turn starts before its first
        # research call binds it, and that start is held until then. Everything else needs the binding.
        unbound = executions.bound_session(connection, session_id) is None
        if unbound and (request.operation == "hook.research_reconcile" or payload.get("type") == "tool.abort"):
            return {"recorded": False, "reason": "not bound to a research session"}
        if request.operation == "hook.research_reconcile":
            busy = payload.get("busy")
            return {"recorded": True, **executions.reconcile(
                connection, opencode_session_id=session_id, idle=_idle(payload.get("idle")),
                busy=busy if isinstance(busy, int) and not isinstance(busy, bool) else None, turn=_turn(payload.get("turn")))}
        event = _name(payload.get("type"), "type")
        if event == "tool.abort":  # the abort signal of a dridh_research call: its operation was rolled back
            research_session = _name(payload.get("research_session"), "research_session")
            executions.on_tool_abort(connection, research_session, session_id)
            return {"recorded": True, "conclusion": "paused: interrupted"}
        seq, continuous = payload.get("seq"), payload.get("continuous_from")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "seq must be the event's durable sequence number.")
        if continuous is not None and (not isinstance(continuous, int) or isinstance(continuous, bool)):
            raise DridhError(ErrorCode.VALIDATION_FAILED, "continuous_from must be a sequence number.")
        source = payload.get("source", "live")
        if source not in ("live", "replay"):
            raise DridhError(ErrorCode.VALIDATION_FAILED, "source must be live or replay.")
        data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
        safe = {"reason": data.get("reason")} if event.endswith("interrupted") else (
            {"error": {"type": str((data.get("error") or {}).get("type", ""))[:80],
                       "message": str((data.get("error") or {}).get("message", ""))[:500]}} if event.endswith("failed") else
            _step_figures(data) if event == executions.STEP_ENDED else {})
        return {"recorded": True, **executions.on_event(
            connection, opencode_session_id=session_id, type_=event, seq=seq, event_id=_name(payload.get("event_id"), "event_id"),
            continuous_from=continuous, source=source, data=safe,
            totals=_step_figures(payload["totals"]) if isinstance(payload.get("totals"), dict) else None,
            turn=_turn(payload.get("turn")))}
