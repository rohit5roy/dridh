"""Research operations reached through the restricted ``dridh_research`` tool (RESEARCH.md §7, §8.2).

Dridh checks every call a second time, independently of the OpenCode agent profile:

* the caller must be a Dridh plugin request from an agent allowed for that operation (below);
* every operation on a session first pairs the call with the Researcher's current execution (§3.2) and checks the
  session is open and within budget (§11); a refusal writes nothing but its own record;
* the model disclosure is checked: when the model or provider changed since it was disclosed, the call is refused
  and the new disclosure returned, so it is shown before the new model receives anything;
* stop, resume, close, decisions and confirmations are not operations at all: they are human commands.
"""

from __future__ import annotations

import json
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.guidance import SWITCH_TO_COORDINATOR
from dridh.workspace.layout import WorkspaceInfo

RESEARCHER = "dridh/researcher"
COORDINATOR = "dridh/coordinator"
REPORTER = "dridh/reporter"
ALLOWED: dict[str, frozenset[str]] = {
    "research.capabilities": frozenset({RESEARCHER, COORDINATOR}),
    "research.start": frozenset({RESEARCHER, COORDINATOR}),
    "research.status": frozenset({RESEARCHER, COORDINATOR}),
    "research.pause": frozenset({RESEARCHER}),
    "research.plan": frozenset({RESEARCHER}),
    "research.brief": frozenset({RESEARCHER}),
    "research.checkpoint": frozenset({RESEARCHER}),
    "research.excerpt": frozenset({RESEARCHER}),
    "research.finding.tag": frozenset({RESEARCHER}),
    "research.finding.link": frozenset({RESEARCHER}),
    "research.estimate": frozenset({RESEARCHER}),
    "research.source.tier": frozenset({RESEARCHER}),
    "research.phases": frozenset({RESEARCHER}),
    "research.events": frozenset({RESEARCHER}),
    "research.positions": frozenset({RESEARCHER}),
    "research.walkthrough": frozenset({RESEARCHER}),
    "research.report.context": frozenset({REPORTER}),
    "research.report.write": frozenset({REPORTER}),
    "research.capture_code": frozenset({RESEARCHER}),
    "research.code.call_paths": frozenset({RESEARCHER}),
    "research.git.history": frozenset({RESEARCHER}),
    "research.search": frozenset({RESEARCHER}),
    "research.capture": frozenset({RESEARCHER}),
    "research.evidence.get": frozenset({RESEARCHER, COORDINATOR}),
    "research.finding.record": frozenset({RESEARCHER}),
    "research.finding.withdraw": frozenset({RESEARCHER}),
    "research.contradiction.record": frozenset({RESEARCHER}),
    "research.calculate": frozenset({RESEARCHER}),
    "research.comparison.define": frozenset({RESEARCHER}),
    "research.comparison.map": frozenset({RESEARCHER}),
    "research.comparison.score": frozenset({RESEARCHER, COORDINATOR}),
    "research.evidence.view": frozenset({RESEARCHER, COORDINATOR}),
    "research.handoff.link": frozenset({COORDINATOR}),
    "research.handoff.context": frozenset({COORDINATOR, "dridh/ideator", "dridh/technical-designer"}),
    "research.validate": frozenset({RESEARCHER, COORDINATOR}),
    "research.generate": frozenset({RESEARCHER, COORDINATOR}),
    "research.review.respond": frozenset({RESEARCHER}),  # a person asks for a review with `dridh research review`
}
RESEARCH_OPERATIONS = frozenset(ALLOWED)
# Operations that change a session and therefore pass the execution, open-session and budget checks first.
SESSION_WRITES = frozenset({"research.plan", "research.checkpoint", "research.excerpt", "research.finding.tag", "research.finding.link",
                            "research.estimate", "research.source.tier", "research.phases", "research.events", "research.positions",
                            "research.walkthrough", "research.capture_code", "research.code.call_paths", "research.git.history", "research.search", "research.capture",
                            "research.finding.record", "research.finding.withdraw", "research.contradiction.record",
                            "research.calculate", "research.comparison.define", "research.comparison.map", "research.comparison.score",
                            "research.generate", "research.pause"})
# Read-only Code Reacher operations the Researcher may use (through dridh_code); everything else is refused to it.
RESEARCHER_CODE_READS = frozenset({"code_reacher.lookup", "code_reacher.symbol", "code_reacher.dependencies",
                                   "code_reacher.code_for", "code_reacher.owners", "code_reacher.index_status"})


def refuse_researcher_elsewhere(operation: str, agent: str | None) -> None:
    """The Researcher reaches nothing but research operations and read-only code lookups, whichever tool it uses."""
    if agent == RESEARCHER and operation not in RESEARCH_OPERATIONS and operation not in RESEARCHER_CODE_READS \
            and not operation.startswith(("runtime.", "hook.")):
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "The Researcher can use only research operations.",
                         details=(operation,), recovery="Use the dridh_research tool for research operations.")


def _caller(request: Any) -> tuple[str, str | None]:
    caller = request.caller
    if caller is None or caller.source != "plugin" or not caller.agent:
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "Research operations are available only to Dridh agents in OpenCode.",
                         recovery="Research is started by the Coordinator or the Researcher; people use `dridh research`. " + SWITCH_TO_COORDINATOR)
    allowed = ALLOWED[request.operation]
    if caller.agent not in allowed:
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"{request.operation} is not available to {caller.agent}.",
                         details=(f"allowed: {', '.join(sorted(allowed))}",),
                         recovery=(SWITCH_TO_COORDINATOR if caller.agent != COORDINATOR and not caller.agent.startswith("dridh/") else
                                   "Ask the Coordinator to propose research to the person." if caller.agent != COORDINATOR else None))
    return caller.agent, caller.session_id


def _session_id(payload: dict[str, Any]) -> str:
    value = payload.get("session_id")
    if not isinstance(value, str) or not value.startswith("RS-"):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "session_id (RS-NNN) is required.")
    return value


def _check_disclosure(connection: Any, workspace: WorkspaceInfo, session_id: str, agent: str) -> None:
    """A model or provider change is disclosed again before it receives anything."""
    from dridh.research import disclosure, sessions
    from dridh.state.store import RecordedRefusal, canonical_json

    row = sessions.get(connection, session_id)
    stored = json.loads(row["model_json"] or "{}")
    current = disclosure.disclosure(workspace, stored.get("observed_model"))  # the model OpenCode actually calls, once seen
    if stored.get("fingerprint") == current["fingerprint"]:
        return
    connection.execute("UPDATE research_session SET model_json=?, updated_at=updated_at WHERE id=?",
                       (canonical_json(current), session_id))
    sessions._event(connection, session_id, "disclosed", f"agent:{agent}", detail={"disclosure": current})
    raise RecordedRefusal(ErrorCode.INVALID_TRANSITION,
                          "The model or provider that receives this research changed. Show the person this disclosure, "
                          "then repeat the call.", details=(json.dumps(current["recipients"]),),
                          recovery="Tell the person which model and provider will receive the research data now.")


class _DryRun(Exception):  # noqa: N818 - control flow: everything was checked and computed; roll it all back
    def __init__(self, result: dict[str, Any]) -> None:
        super().__init__("dry run")
        self.result = result


def _record_refusal(workspace: WorkspaceInfo, operation: str, agent: str, error: DridhError) -> None:
    """Count a refused payload in the ledger (operation and the fields named), so the next change is measured."""
    from dridh.state.store import StateStore, append_ledger

    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
            append_ledger(connection, "RESEARCH_PAYLOAD_REFUSED", f"agent:{agent}",
                          {"operation": operation, "problems": [d.split(":")[0] for d in error.details][:12]})
    except Exception:  # noqa: BLE001,S110 - counting must never hide the refusal itself
        pass


def dispatch_research(request: Any, workspace: WorkspaceInfo) -> dict[str, Any]:
    """Run a research operation. A generated dossier is then reviewed by Jev when its advisory review applies, after the
    operation's transaction has closed (the Jev calls take time and must not hold the database), and the concerns come
    back in the same result for the Researcher. The review never fails the call that generated the dossier."""
    result = _dispatch_research(request, workspace)
    if request.operation == "research.generate" and isinstance(result, dict):
        from dridh.research import review

        outcome = review.after_generate(workspace, str((request.payload or {}).get("session_id", "")))
        if outcome is not None:
            result = {**result, "review": outcome}
    return result


def _dispatch_research(request: Any, workspace: WorkspaceInfo) -> dict[str, Any]:
    from dridh.research import calculator, disclosure, dossier, evidence, executions, findings, operations, sessions
    from dridh.state.store import StateStore, canonical_json
    from dridh.workspace import repositories

    agent, opencode_session = _caller(request)
    operation, payload = request.operation, dict(request.payload or {})
    observation = payload.pop("observation", None)
    caller_model = payload.pop("caller_model", None)  # set by the plugin from OpenCode's model.request, never by a model
    actor = f"agent:{agent}"
    try:
        operations.check(operation, payload)
    except DridhError as refused:
        _record_refusal(workspace, operation, agent, refused)
        raise
    dry = payload.pop("dry_run", None) is True and operation in operations.DRY_RUN_OPERATIONS
    if operation == "research.capabilities":
        from dridh.research import mcp

        return {**sessions.capabilities(workspace), "disclosure": disclosure.disclosure(workspace),
                "operations": operations.reference(), "mcp_servers": mcp.servers(workspace.project_root),
                "browse": mcp.browse_capability(workspace.project_root)}

    def _handle(connection: Any) -> dict[str, Any] | None:
        if operation == "research.start":
            shown = disclosure.disclosure(workspace, disclosure.started_model(agent, caller_model))
            result = sessions.start(connection, workspace, question=str(payload.get("question", "")),
                                    mode=str(payload.get("mode", "")), actor=actor, new=payload.get("new") is True,
                                    model=shown, sources=[str(x) for x in payload.get("sources") or []])
            if result.get("created"):
                sessions._event(connection, result["session_id"], "disclosed", actor, detail={"disclosure": shown})
                if agent == RESEARCHER and opencode_session:
                    executions.bind(connection, result["session_id"], opencode_session, agent)
                budget = sessions.research_config_budget(connection, result["session_id"])
                result["announce"] = (f"Research {result['session_id']} started: \"{payload.get('question')}\" · mode "
                                      f"{payload.get('mode', 'codebase')} · budget {budget['max_operations']} operations, "
                                      f"{budget['max_duration_minutes']} min · {'web search' if shown['web']['available'] else 'no web'}"
                                      f" · {shown['recipients'][0]['model']} ({shown['recipients'][0]['label']})")
            return {**result, "disclosure": shown}
        if operation == "research.evidence.get":
            ref = str(payload.get("evidence_id", ""))
            revision = payload.get("revision")
            return evidence.get(connection, workspace, ref, int(revision) if revision else None, with_text=True)
        if operation == "research.handoff.context":
            from dridh.research import handoff

            return handoff.context(connection, str(payload.get("feature", "")))
        if operation == "research.status" and not payload.get("session_id"):
            # Existing state first (§3.1): every research session of this project, so the Coordinator can offer one back
            # instead of starting a duplicate.
            return {"sessions": [{k: r[k] for k in ("session_id", "question", "mode", "state", "pause_reason", "shown_as", "step")}
                                 for r in sessions.list_sessions(connection, workspace)],
                    "next": "Offer a matching session back (resume it, or review its dossier); start another only for a "
                            "genuinely different question."}
        session_id = _session_id(payload)
        if operation == "research.handoff.link":
            from dridh.research import handoff

            return handoff.link(connection, feature=str(payload.get("feature", "")), session_id=session_id, actor=actor)
        if operation == "research.evidence.view":
            from dridh.research import handoff

            return handoff.evidence_view(connection, workspace, session_id)
        if operation == "research.status":
            # A Researcher handed an open session reads it first. From here its conversation is that session's, so its next
            # call may be the browser: nothing it would have to write comes before that.
            if agent == RESEARCHER and opencode_session and not dry and executions.bound_session(connection, opencode_session) is None \
                    and sessions.get(connection, session_id)["state"] == "OPEN":
                executions.on_operation(connection, session_id=session_id, opencode_session_id=opencode_session,
                                        agent=agent, idle=observation if isinstance(observation, dict) else None)
            return sessions.status(connection, session_id, workspace)
        if operation == "research.review.respond":
            from dridh.research import review

            return review.respond(connection, session_id, list(payload.get("responses") or []), actor, payload.get("review_id"))
        if operation == "research.validate":
            roots = {r.name: r.root for r in repositories.repositories(workspace)}
            evidence.check_freshness(connection, workspace, roots)
            return findings.validate(connection, workspace, session_id)
        if operation == "research.brief":  # before and during the research; Dridh checks the state itself
            from dridh.research import brief

            if agent == RESEARCHER and opencode_session:
                executions.on_operation(connection, session_id=session_id, opencode_session_id=opencode_session,
                                        agent=agent, idle=observation if isinstance(observation, dict) else None)
            _check_disclosure(connection, workspace, session_id, agent)
            return brief.record(connection, workspace, session_id, dict(payload.get("brief") or {}), actor)
        if operation in SESSION_WRITES:
            if agent == RESEARCHER and opencode_session:
                executions.on_operation(connection, session_id=session_id, opencode_session_id=opencode_session,
                                        agent=agent, idle=observation if isinstance(observation, dict) else None)
            _check_disclosure(connection, workspace, session_id, agent)
            if operation == "research.pause":
                unanswered = payload.get("unanswered") or []
                return sessions.agent_pause(connection, session_id, actor, [str(q) for q in unanswered][:50])
            sessions.require_open(connection, session_id, actor)
        if operation == "research.plan":
            return sessions.record_plan(connection, session_id, dict(payload.get("plan") or {}), actor)
        if operation in ("research.report.context", "research.report.write"):
            from dridh.research import report

            report.claim(connection, session_id, opencode_session)
            if operation == "research.report.context":
                return report.context(connection, session_id, page=payload.get("page"))
            return report.write(connection, workspace, session_id, dict(payload.get("synthesis") or {}), actor)
        if operation in ("research.phases", "research.events", "research.positions", "research.walkthrough"):
            from dridh.research import structure

            kind = operation.split(".", 1)[1]
            return getattr(structure, kind)(connection, session_id, dict(payload.get(kind) or {}), actor)
        if operation in ("research.finding.tag", "research.finding.link", "research.estimate", "research.source.tier"):
            from dridh.research import structure

            if operation == "research.finding.tag":
                return structure.tag(connection, session_id, str(payload.get("finding_id", "")), list(payload.get("tags") or []), actor)
            if operation == "research.finding.link":
                return structure.link(connection, session_id, str(payload.get("from", "")), str(payload.get("to", "")),
                                      str(payload.get("relation", "")), actor)
            if operation == "research.estimate":
                return structure.estimate(connection, session_id, dict(payload.get("estimate") or {}), actor)
            return structure.tier(connection, session_id, str(payload.get("evidence_id", "")), str(payload.get("tier", "")), actor)
        if operation == "research.excerpt":
            from dridh.research import mcp

            return mcp.add_excerpts(connection, workspace, session_id=session_id, evidence_id=str(payload.get("evidence_id", "")),
                                    excerpts=[str(x) for x in payload.get("excerpts") or []], actor=actor)
        if operation == "research.checkpoint":
            from dridh.research import brief

            return brief.checkpoint(connection, session_id, dict(payload), actor)
        if operation == "research.capture_code":
            repository = repositories.get(workspace, payload.get("repository"))
            lines = payload.get("lines")
            return evidence.capture_code(connection, workspace, session_id=session_id, repository=repository.name,
                                         root=repository.root, path=str(payload.get("path", "")),
                                         lines=tuple(lines) if isinstance(lines, list) and len(lines) == 2 else None,
                                         excerpts=[tuple(e) for e in payload.get("excerpts") or []], actor=actor)
        if operation == "research.code.call_paths":
            from dridh.research import codebase

            repository = repositories.get(workspace, payload.get("repository"))
            return codebase.call_paths(connection, workspace, session_id=session_id, symbol=str(payload.get("symbol", "")),
                                       direction=str(payload.get("direction", "callers")), depth=int(payload.get("depth", 2)),
                                       repository=repository.name, root=repository.root, actor=actor)
        if operation == "research.git.history":
            from dridh.research import codebase

            repository = repositories.get(workspace, payload.get("repository"))
            return codebase.history(connection, workspace, session_id=session_id, repository=repository.name,
                                    root=repository.root, path=payload.get("path"), text=payload.get("text"),
                                    change=payload.get("change"), limit=int(payload.get("limit", 10)), actor=actor)
        if operation == "research.finding.record":
            fields = {k: payload.get(k) for k in ("claim", "classification", "claim_kind", "reasoning", "why_unverified",
                                                  "contradiction_id", "limitations", "assumptions", "numbers", "question", "support", "scope")
                      if payload.get(k) is not None}
            return findings.record_finding(connection, workspace, session_id=session_id,
                                           evidence=[str(e) for e in payload.get("evidence") or []], actor=actor,
                                           **{"claim": "", "classification": "", **fields})
        if operation == "research.finding.withdraw":
            return findings.withdraw_finding(connection, session_id=session_id, finding_id=str(payload.get("finding_id", "")),
                                             reason=str(payload.get("reason", "")), actor=actor)
        if operation == "research.contradiction.record":
            return findings.record_contradiction(connection, workspace, session_id=session_id,
                                                 description=str(payload.get("description", "")),
                                                 sides=[list(side) for side in payload.get("sides") or []], actor=actor)
        if operation == "research.calculate":
            return calculator.record_calculation(connection, workspace, session_id=session_id,
                                                 record=dict(payload.get("record") or {}), actor=actor)
        if operation == "research.generate":
            roots = {r.name: r.root for r in repositories.repositories(workspace)}
            evidence.check_freshness(connection, workspace, roots)
            row = sessions.get(connection, session_id)
            return dossier.generate(connection, workspace, session_id=session_id, sections=dict(payload.get("sections") or {}),
                                    actor=actor, model=json.loads(row["model_json"] or "{}"))
        if operation in ("research.search", "research.capture", "research.comparison.define", "research.comparison.map",
                         "research.comparison.score"):
            from dridh.research import web_ops

            return web_ops.dispatch(connection, workspace, operation, session_id, payload, actor)
    try:
        with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
            result = _handle(connection)
            if result is not None and dry:
                raise _DryRun(result)
    except _DryRun as done:
        return {"dry_run": True, "recorded": False, "would_record": done.result,
                "next": "Nothing was recorded. Send the same payload without dry_run to record it."}
    if result is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Unknown research operation.", details=(operation, canonical_json({})))
    return result
