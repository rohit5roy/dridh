"""What Dridh is doing right now, and where discovery stands: the panels' answer to "is Dridh active?".

Read-only views over what Dridh already records: the plugin's hooks write one row per Dridh agent tool call and per
session event to ``tool_invocation``, and the Ideator keeps its topic answers in its session file.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from dridh.common.errors import DridhError
from dridh.state.store import StateStore
from dridh.workspace.layout import WorkspaceInfo

STALE_SECONDS = 900  # an execution that began longer ago than this with no end recorded is treated as over

OPERATION_LABELS = {
    "research.capabilities": "Checking what research can do here",
    "research.start": "Opening a research session",
    "research.status": "Reading the research status",
    "research.pause": "Pausing research at its budget",
    "research.plan": "Planning the research",
    "research.capture_code": "Capturing code as evidence",
    "research.code.call_paths": "Capturing a call path as evidence",
    "research.git.history": "Searching Git history",
    "research.search": "Searching the web",
    "research.capture": "Capturing a web page as evidence",
    "research.evidence.get": "Reading captured evidence",
    "research.evidence.view": "Reading the evidence map",
    "research.finding.record": "Recording a finding",
    "research.finding.withdraw": "Withdrawing a finding",
    "research.contradiction.record": "Recording a contradiction",
    "research.calculate": "Calculating",
    "research.comparison.define": "Proposing a comparison",
    "research.comparison.map": "Mapping the evidence for the comparison",
    "research.comparison.score": "Scoring the comparison",
    "research.handoff.link": "Linking research to a feature",
    "research.handoff.context": "Reading accepted research findings",
    "research.validate": "Checking the research",
    "research.generate": "Writing the Research Dossier",
    "research.review.respond": "Answering Jev's review",
    "research.brief": "Proposing the research brief",
    "research.checkpoint": "Posting a progress note",
    "research.excerpt": "Quoting a captured page",
    "research.finding.tag": "Tagging a finding",
    "research.finding.link": "Linking findings",
    "research.estimate": "Recording an estimate",
    "research.source.tier": "Rating a source",
    "research.phases": "Recording phases",
    "research.events": "Recording dated events",
    "research.positions": "Placing options on two axes",
    "research.walkthrough": "Recording a walk-through",
    "research.report.context": "Reading the dossier for the report",
    "research.report.write": "Writing the report",
    "runtime.health": "Checking that Dridh is ready",
    "runtime.ping": "Checking that Dridh is reachable",
    "runtime.info": "Reading Dridh's version",
    "workspace.init": "Setting up the workspace",
    "workspace.status": "Reading the workspace",
    "approval.pending": "Reading what waits for you",
    "approval.secret": "Setting the form handler's secret",
    "approval.record": "Recording your decision",
    "approval.card": "Preparing a card for the chat",
    "approval.key": "Saving your evaluator's key",
    "approval.job": "Reading how your chosen action went",
    "coordinator.create_feature": "Creating the feature",
    "coordinator.status": "Reading the feature's status",
    "coordinator.sync": "Updating the feature's stage",
    "coordinator.transition": "Moving the feature to its next stage",
    "coordinator.get_context": "Reading Dridh's state",
    "coordinator.query": "Looking up stories and runs",
    "coordinator.validate": "Validating a document",
    "coordinator.list_reviews": "Reading the reviews",
    "coordinator.review_checklist": "Reading a review checklist",
    "ideator.start": "Ideator: starting discovery",
    "ideator.answer": "Ideator: recording your answer",
    "ideator.status": "Ideator: checking discovery progress",
    "ideator.generate": "Ideator: writing the use cases",
    "ideator.parity": "Ideator: checking its notes",
    "ideator.gate": "Ideator: checking the approval",
    "designer.start": "Designer: starting the design",
    "designer.answer": "Designer: recording an answer",
    "designer.status": "Designer: checking progress",
    "designer.generate": "Designer: writing the technical design",
    "designer.parity": "Designer: checking its notes",
    "designer.gate": "Designer: checking the approval",
    "planner.start": "Planner: starting the plan",
    "planner.clarify": "Planner: recording a clarification",
    "planner.status": "Planner: checking progress",
    "planner.generate": "Planner: writing the plan",
    "planner.sync": "Planner: refreshing the plan",
    "planner.gate": "Planner: checking the approval",
    "code_reacher.lookup": "Searching the code",
    "code_reacher.symbol": "Looking up a symbol",
    "code_reacher.dependencies": "Tracing callers and callees",
    "code_reacher.index_status": "Checking the code index",
    "code_reacher.index": "Indexing the code",
    "code_reacher.code_for": "Finding the code for a story",
    "code_reacher.owners": "Finding what a file implements",
    "jev.decide": "Asking Jev for advice",
    "jev.status": "Checking Jev",
    "jev.check": "Testing Jev with sample text",
    "jev.select": "Switching Jev's evaluator",
}
TOOL_LABELS = {"dridh_jev_decide": "Asking Jev for advice", "dridh_code": "Searching the code", "execute": "Working on your request", "question": "Asking you a question",
               "subagent": "Handing work to another agent", "read": "Reading files", "write": "Writing files", "edit": "Changing files", "grep": "Searching files", "glob": "Searching files"}

TOPIC_LABELS = {
    "problem": "The problem", "why_for_whom": "Why, and for whom", "solution": "The solution", "scope": "What is in scope",
    "out_of_scope": "What is out of scope", "actors": "Who is involved", "journey": "The journey", "success_flow": "The main flow",
    "alternate_flow": "Alternative flows", "failure_handling": "When things fail", "boundary_cases": "Boundary cases",
    "business_rules": "Business rules", "priority": "Priority", "assumptions": "Assumptions",
}


def _age(timestamp: str) -> int:
    try:
        then = datetime.fromisoformat(timestamp)
    except ValueError:
        return 10**9
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return max(0, int((datetime.now(UTC) - then).total_seconds()))


def label_for(operation: str) -> str:
    """``opencode.tool:dridh_bridge:ideator.answer`` -> "Ideator: recording your answer"."""
    parts = operation.split(":")
    if len(parts) >= 3 and parts[2] in OPERATION_LABELS:
        return OPERATION_LABELS[parts[2]]
    if len(parts) >= 2 and parts[1] in TOOL_LABELS:
        return TOOL_LABELS[parts[1]]
    return f"Using {parts[1]}" if len(parts) >= 2 else "Working"


def activity(info: WorkspaceInfo) -> dict[str, Any]:
    """``working`` while a Dridh agent's execution has started and not ended; else ``idle`` with the last thing it did."""
    try:
        with StateStore(info.state_db, info.workspace_id) as store:
            rows = store.read().execute(
                "SELECT operation, caller_agent, status, created_at FROM tool_invocation WHERE workspace_id=? AND operation LIKE 'opencode.%' "
                "ORDER BY created_at DESC, rowid DESC LIMIT 40", (info.workspace_id,)).fetchall()
    except Exception:  # noqa: BLE001 - an activity line must never break the panel
        return {"state": "unknown"}
    if not rows:
        return {"state": "none"}
    last_tool = next((r for r in rows if r[0].startswith("opencode.tool:") and r[2] == "OK"), None)
    last_event = next((r for r in rows if r[0].startswith("opencode.event:")), None)
    working = bool(last_event and last_event[0] == "opencode.event:session.execution.started" and _age(last_event[3]) < STALE_SECONDS)
    newest = rows[0]
    shown = last_tool if last_tool is not None and (working or last_event is None or last_tool[3] >= last_event[3]) else None
    return {"state": "working" if working else "idle",
            "agent": (last_event or newest)[1],
            "label": label_for(shown[0]) if shown else None,
            "seconds_ago": _age(newest[3]), "at": newest[3]}


def discovery(info: WorkspaceInfo, feature: dict[str, Any]) -> dict[str, Any] | None:
    """The Ideator's topics: answered, unresolved, the next one, and when the use cases get written."""
    from dridh.ideator.service import TOPICS, IdeatorService

    session_id = feature.get("ideator_session_id")
    if not session_id:
        return None
    service = IdeatorService(info)
    try:
        payload = service._load(session_id)  # noqa: SLF001 - read-only view over the session file
    except DridhError:
        return None
    if payload.get("generated"):
        return None  # the use cases are written; discovery is over even if some topics were never asked
    missing = service._missing_topics(payload)  # noqa: SLF001
    unresolved = {item["topic"] for item in payload["questions"] if item.get("unresolved")}
    topics = [{"topic": topic, "label": TOPIC_LABELS.get(topic, topic),
               "state": "unresolved" if topic in unresolved else "answered" if topic not in missing else "next" if topic == missing[0] else "todo"}
              for topic in TOPICS]
    return {"session_id": session_id, "status": payload.get("status"), "answered": len(TOPICS) - len(missing), "total": len(TOPICS),
            "unresolved": len(unresolved), "next": missing[0] if missing else None, "next_label": TOPIC_LABELS.get(missing[0]) if missing else None,
            "ready_to_generate": not missing and not payload.get("generated"), "topics": topics,
            "rule": "The use cases are written once every topic is answered or marked unresolved."}


def trigger(info: WorkspaceInfo, feature: dict[str, Any] | None, found: dict[str, Any] | None, ready: bool, why_not: str | None) -> dict[str, Any]:
    """When does discovery (the Ideator) start, and can it start now? ``start`` drives the panels' button."""
    if feature is None:
        text = ("Discovery (the Ideator) starts when a feature is started. Tell the Coordinator what you want to build, or press Start a feature. "
                "Questions you ask in the meantime stay questions: nothing starts by itself.")
        return {"text": text, "start": {"available": ready, "kind": "feature", "feature": None, "blocked": None if ready else why_not}}
    if found is not None:
        if found["ready_to_generate"]:
            text = "Every topic is answered. The Coordinator writes the use cases next."
        elif found["next"]:
            text = f"Discovery is running: {found['answered']} of {found['total']} topics answered. Next topic: {found['next_label']}. {found['rule']}"
        else:
            text = f"Discovery is {str(found['status']).lower()}."
        return {"text": text, "start": {"available": False, "kind": None, "feature": feature["slug"], "blocked": None}}
    if feature.get("ideator_session_id"):
        return {"text": "", "start": {"available": False, "kind": None, "feature": feature["slug"], "blocked": None}}
    if feature["stage"] in ("INITIALISED", "CODEBASE_INDEXING"):
        text = ("The feature exists but discovery has not started. It starts with the Coordinator's first question"
                + (" once the code is indexed." if not ready else ". Press Start discovery to begin now."))
        return {"text": text, "start": {"available": ready, "kind": "discovery", "feature": feature["slug"], "blocked": None if ready else why_not}}
    return {"text": "", "start": {"available": False, "kind": None, "feature": feature["slug"], "blocked": None}}
