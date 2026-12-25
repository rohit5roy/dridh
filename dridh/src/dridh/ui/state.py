"""What an interface needs to show, in one read-only call per screen.

``workspace_state`` feeds the sidebar, the status line and notifications; ``document_view`` the document reviewer;
``lot_view`` execution review. Every value comes from Dridh's own state (SQLite, session files, Git); nothing is
written, and nothing here approves, ticks or starts anything: those stay human CLI acts the interface invokes.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.lifecycle import STAGES
from dridh.state.store import StateStore
from dridh.ui.activity import activity, discovery, trigger
from dridh.workspace.layout import WorkspaceInfo

STAGE_LABELS = {
    "INITIALISED": "Feature created",
    "CODEBASE_INDEXING": "Codebase indexing",
    "IDEATION": "Use Case discovery",
    "USE_CASE_REVIEW": "Use Case review",
    "TECHNICAL_DISCOVERY": "Technical design",
    "TDD_REVIEW": "Design review",
    "PLANNING": "Planning",
    "PLAN_VALIDATION": "Plan review",
    "EXECUTION": "Execution",
    "DELIVERY_REVIEW": "Delivery review",
    "COMPLETED": "Completed",
}
MAX_DOCUMENT_CHARS = 400_000
MAX_DIFF_CHARS = 60_000


def _payload(service: Any, session_id: str | None) -> dict[str, Any] | None:
    if not session_id:
        return None
    try:
        return service._load(session_id)  # noqa: SLF001 - read-only view over the stage's own session file
    except DridhError:
        return None


def _review(info: WorkspaceInfo, review_id: str | None) -> dict[str, Any] | None:
    if not review_id:
        return None
    from dridh.state.reviews import ReviewRepository

    try:
        with StateStore(info.state_db, info.workspace_id) as store:
            review = ReviewRepository(store.read(), info.workspace_id).get_review(review_id)
    except DridhError:
        return None
    from dridh.state.reviews import DRIDH_CHECKS

    items = [{"item": c["item"], "checked": bool(c["checked"]), "checked_by": c["checked_by"]} for c in review["checklist"] if c["checked_by"] != DRIDH_CHECKS]
    return {"id": review_id, "status": review["status"], "revision_id": review["revision_id"], "items": items,
            "ticked": sum(1 for c in items if c["checked"]), "total": len(items), "checked_by_dridh": len(review["checklist"]) - len(items),
            "approved_by": next((a["reviewer"] for a in review["approvals"] if a["decision"] == "APPROVED"), None)}


def _alive(pid: Any) -> bool:
    import os

    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _stage_documents(info: WorkspaceInfo, feature: dict[str, Any]) -> dict[str, Any]:
    """The three reviewable documents, each with its session, review, concerns and Jev checkpoint."""
    from dridh.designer.service import DesignerService
    from dridh.ideator.service import IdeatorService
    from dridh.planner.service import PlannerService

    stages: dict[str, Any] = {}
    ideator = _payload(IdeatorService(info), feature.get("ideator_session_id"))
    if ideator:
        stages["use_cases"] = {
            "label": "Use Cases", "session_id": ideator["session_id"], "status": ideator["status"],
            "document": (ideator.get("generated") or {}).get("path"), "sha256": (ideator.get("generated") or {}).get("sha256"),
            "review": _review(info, ideator.get("review_id")), "concerns": list((ideator.get("handoff") or {}).get("concerns") or []),
            "removed": list((ideator.get("generated") or {}).get("removed") or []),
            "jev": ideator.get("jev_checkpoint"), "approve": ["ideator", "approve", ideator["session_id"]],
        }
    designer = _payload(DesignerService(info), feature.get("designer_session_id"))
    if designer:
        generated = designer.get("generated") or {}
        stages["design"] = {
            "label": "Technical design", "session_id": designer["session_id"], "status": designer["status"],
            "document": generated.get("path"), "sha256": generated.get("sha256"),
            "review": _review(info, designer.get("review_id")),
            "concerns": list((designer.get("handoff") or {}).get("concerns") or []) + list((designer.get("handoff") or {}).get("open_blockers") or []),
            "conflicts": list((designer.get("handoff") or {}).get("conflicts") or []),
            "checking": _alive(designer.get("checking")),
            "jev": designer.get("jev_checkpoint"), "approve": ["designer", "approve", designer["session_id"]],
        }
    planner = _payload(PlannerService(info), feature.get("planner_session_id"))
    if planner:
        generated = planner.get("generated") or {}
        stages["plan"] = {
            "label": "Plan", "session_id": planner["session_id"], "status": "APPROVED" if planner.get("approval") else planner["status"],
            "document": generated.get("central_plan"), "sha256": None,
            "review": _review(info, (planner.get("review") or {}).get("review_id")),
            "concerns": [*(planner.get("indexer") or {}).get("blockers", []), *(planner.get("testing") or {}).get("blockers", [])],
            "jev": planner.get("jev_checkpoint"), "approve": ["planner", "approve", planner["session_id"]],
            "story_titles": [str(item.get("title") or "") for item in (planner.get("indexer") or {}).get("stories") or []],
            "stories": generated.get("story_count"), "test_phases": generated.get("test_phase_count"),
        }
    return stages


def _mark_stale(info: WorkspaceInfo, stages: dict[str, Any]) -> None:
    """An approved document whose file no longer matches the approved SHA-256 is stale (edited outside its stage)."""
    import hashlib

    for doc in stages.values():
        if not doc.get("sha256") or not doc.get("document"):
            continue
        path = info.project_root / doc["document"]
        try:
            current = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            current = None
        doc["stale"] = current != doc["sha256"]


def _runs(info: WorkspaceInfo, feature_id: str) -> list[dict[str, Any]]:
    from dridh.state.runs import RunRepository

    with StateStore(info.state_db, info.workspace_id) as store:
        repo = RunRepository(store.read(), info.workspace_id)
        runs = repo.runs(feature_id)
        out = []
        for run in runs[-3:]:
            lots = repo.lots(run["id"])
            lots_shown = [{"ordinal": lot["ordinal"], "kind": lot["kind"], "status": lot["status"], "story_ids": lot["story_ids"]} for lot in lots]
            planned = {story for lot in lots for story in lot["story_ids"]} | {a["story_id"] for a in repo.attempts(run["id"])}
            passed = {a["story_id"] for a in repo.attempts(run["id"]) if a["status"] == "PASSED"}
            total = store.read().execute("SELECT COUNT(*) FROM story WHERE workspace_id=?", (info.workspace_id,)).fetchone()[0]
            out.append({"built": {"done": len(passed), "total": max(total, len(planned))}, "since": run.get("created_at"),
                        "id": run["id"], "status": run["status"], "pause_reason": run.get("pause_reason"), "lots": lots_shown,
                        **run_view(run["status"], run.get("pause_reason"), lots_shown)})
    return out


def run_view(status: str, reason: str | None, lots: list[dict[str, Any]]) -> dict[str, Any]:
    """An execution run as both panels show it, as research sessions are: a short badge, one plain sentence, what to do
    next, and only the controls its state allows (Pause while it runs; Resume and Stop while paused; none once ended)."""
    from dridh.executor.controller import PAUSED_BY_YOU

    waiting = next((lot for lot in lots if lot["status"] == "AWAITING_REVIEW"), None)
    if status == "RUNNING":
        return {"badge": "Running", "explanation": "Executor agents are working in their story worktrees.",
                "next": "Pause stops them within seconds and keeps their work; Resume continues.", "controls": ["pause", "stop"]}
    if status == "PAUSED" and str(reason or "").startswith(PAUSED_BY_YOU.split(".")[0]):
        return {"badge": "Paused", "explanation": "Paused by you. The agents at work were stopped; their worktrees are kept.",
                "next": "Resume continues where it stopped, or stop the run for good.", "controls": ["resume", "stop"]}
    if status == "PAUSED" and waiting:
        return {"badge": "Waiting for you", "explanation": reason,
                "next": f"Review lot {waiting['ordinal']}, then resume the run.", "controls": ["resume", "stop"]}
    if status == "PAUSED":
        return {"badge": "Paused", "explanation": reason, "next": "Do what it asks, then resume the run.", "controls": ["resume", "stop"]}
    return {"badge": {"COMPLETED": "Completed", "STOPPED": "Stopped", "FAILED": "Failed"}.get(status, status.title()),
            "explanation": "Stopped by you; its story branches and history are kept." if status == "STOPPED" else None,
            "next": None, "controls": []}


def automation_control(info: WorkspaceInfo, feature_id: str, mode: str) -> dict[str, Any] | None:
    """Whether post-approval automation may act for this feature, with its controls (Pause, Resume, Stop for good)."""
    if mode != "post_approval":
        return None
    from dridh.automation.supervisor import AutomationSupervisor

    state = AutomationSupervisor(info).feature_control(feature_id)
    return {"ACTIVE": {"state": state, "badge": "Automation on", "explanation": "Dridh carries on by itself after each approval.",
                       "controls": ["pause", "stop"]},
            "PAUSED": {"state": state, "badge": "Automation paused", "explanation": "Paused by you: no new automatic work starts; "
                       "running work finishes its current step.", "controls": ["resume", "stop"]},
            "STOPPED": {"state": state, "badge": "Automation stopped", "explanation": "Stopped for good for this feature; "
                        "continue it by hand.", "controls": []}}[state]


def _human_action(feature: dict[str, Any], stages: dict[str, Any], runs: list[dict[str, Any]],
                  info: WorkspaceInfo | None = None) -> dict[str, Any] | None:
    stage = feature["stage"]
    for key in ("use_cases", "design"):
        doc = stages.get(key)
        if doc and doc.get("stale"):
            owner = "Ideator" if key == "use_cases" else "Designer"
            return {"kind": "stale", "stage_key": key,
                    "text": f"The {doc['label'].lower()} file changed after approval. Ask the Coordinator to have the {owner} regenerate it, then review again."}
    by_stage = {"USE_CASE_REVIEW": "use_cases", "TDD_REVIEW": "design", "PLAN_VALIDATION": "plan"}
    if stage in by_stage and by_stage[stage] in stages:
        doc = stages[by_stage[stage]]
        review = doc.get("review")
        if review is None:
            return {"kind": "open_review", "text": f"Open the {doc['label'].lower()} review.", "stage_key": by_stage[stage]}
        if review["status"] == "APPROVED":
            return {"kind": "advance", "text": f"The {doc['label'].lower()} is approved. Move the feature on.", "stage_key": by_stage[stage]}
        left = review["total"] - review["ticked"]
        if left:
            return {"kind": "checklist", "text": f"Check the {doc['label'].lower()} and approve: {left} question{'s' if left != 1 else ''} for you.",
                    "stage_key": by_stage[stage]}
        return {"kind": "approve", "text": f"Approve the {doc['label'].lower()}.", "stage_key": by_stage[stage]}
    if stage == "EXECUTION":
        active = next((r for r in reversed(runs) if r["status"] in ("RUNNING", "PAUSED")), None)
        if active is None and runs and info is not None:
            # The stories ran. What still stands between the feature and delivery review is decided by a script.
            from dridh.coordinator.delivery_check import delivery_readiness

            check = delivery_readiness(info)
            if check["awaiting_approval"]:
                count = len(check["awaiting_approval"])
                return {"kind": "deviations", "ledger_ids": check["awaiting_approval"],
                        "text": f"Decide {count} deviation{'s' if count != 1 else ''} from the approved use cases: the form is in the chat."}
            if not check["ready"]:
                return {"kind": "delivery_blocked", "text": check["blockers"][0]}
            if runs[-1]["status"] == "COMPLETED":  # nothing is left to build: it is put together, then the feature moves on
                program = _program(info, feature)
                if program and not program["passed"]:
                    return {"kind": "combine", "run_id": program["run_id"], "text": "Put the stories together and test them as one program."}
                return {"kind": "advance", "text": "Every story is built and tested. Move the feature on.", "stage_key": "execution"}
        if active is None:
            return {"kind": "execute", "text": "Start the execution run."}
        waiting = next((lot for lot in active["lots"] if lot["status"] == "AWAITING_REVIEW"), None)
        if waiting:
            return {"kind": "lot", "text": f"Review checkpoint lot {waiting['ordinal']} ({waiting['kind'].lower()}).",
                    "run_id": active["id"], "lot": waiting["ordinal"]}
        return {"kind": "wait", "text": "Execution is running."}
    if stage == "DELIVERY_REVIEW":
        program = _program(info, feature) if info is not None else None
        there = not program or not program["passed"] or program["handed_over"]
        return {"kind": "complete", "text": "Complete the feature." if there else "It is built and tested. Put the program in your folder."}
    return None


def _program(info: WorkspaceInfo, feature: dict[str, Any]) -> dict[str, Any] | None:
    """The finished program of the newest completed run: tested together, on which branch, and in the person's folder or not."""
    from dridh.executor.combine import view

    try:
        return view(info, feature["id"])
    except DridhError:
        return None


def _setup(info: WorkspaceInfo) -> dict[str, Any]:
    """The first-run steps, until the first feature exists: set up, index (existing codebases only), start a feature."""
    steps = [{"id": "workspace", "label": f"Set up this project ({'existing' if info.mode == 'existing' else 'new'} codebase)", "done": True}]
    index: dict[str, Any] | None = None
    if info.mode == "existing":
        from dridh.code_reacher.search import CodeSearch

        status = CodeSearch(info).status(check_changes=False)  # the change check runs once, in _code_index
        index = {"indexed": bool(status.get("indexed")), "files": (status.get("files") or {}).get("total", 0)}
        count = index["files"]
        label = f"Index the code ({count} file{'' if count == 1 else 's'})" if index["indexed"] else "Index the code"
        steps.append({"id": "index", "label": label, "done": index["indexed"]})
    steps.append({"id": "feature", "label": "Start a feature, or research a question first", "done": False})
    current = next(i for i, step in enumerate(steps) if not step["done"])
    for i, step in enumerate(steps):
        step["state"] = "done" if step.pop("done") else "current" if i == current else "todo"
    return {"step": current + 1, "total": len(steps), "steps": steps, "index": index}


def _code_index(info: WorkspaceInfo) -> dict[str, Any]:
    """What the panel needs to keep the code index current on its own:

    * ``vectors_stale``: the vectors were made by another search model or text format (after an upgrade);
    * ``code_changed``: files changed since they were indexed, by anyone but Dridh's own delivery (which indexes what it
      merges); ``fingerprint`` changes with every save, so the panel waits until it holds still before re-indexing.

    Never loads the model or reads a source file: a couple of indexed lookups and a ``stat`` walk."""
    from dridh.code_reacher.embeddings import vector_freshness
    from dridh.code_reacher.indexer import FINGERPRINT_CACHE_SECONDS, index_freshness

    if not info.state_db.exists():
        return {"vectors_stale": False, "code_changed": False, "fingerprint": None}
    with StateStore(info.state_db, info.workspace_id) as store:
        vectors = vector_freshness(store.read(), info.workspace_id)
    freshness = index_freshness(info, cache_seconds=FINGERPRINT_CACHE_SECONDS)
    return {"vectors_stale": bool(vectors["stale"]), "code_changed": freshness["changed"], "fingerprint": freshness.get("fingerprint"),
            "fingerprint_at": freshness.get("fingerprint_at"), "quiet_seconds": freshness.get("quiet_seconds"),
            # the vectors come from the hashing fallback: semantic search ranks by shared words only, and the panel says so
            "search_degraded": bool(vectors["degraded"])}


def _metrics_summary(info: WorkspaceInfo) -> str:
    """One line for the overview: stories done, repairs, agent runs, tokens and cost. Cheap enough for every refresh
    (two counts and the usage log); the full report is `dridh observe` or the panel's Metrics tab."""
    from dridh.observability.tables import summary
    from dridh.observability.usage import read_usage, summarise

    try:
        with StateStore(info.state_db, info.workspace_id) as store:
            connection = store.read()
            stories = {r[0]: r[1] for r in connection.execute("SELECT status, COUNT(*) FROM story WHERE workspace_id=? GROUP BY status", (info.workspace_id,))}
            repairs = connection.execute("SELECT COUNT(*) FROM story_attempt WHERE workspace_id=? AND kind='REPAIR'", (info.workspace_id,)).fetchone()[0]
        usage = summarise(read_usage(info.project_root))
    except Exception:  # noqa: BLE001 - a summary line must never break the panel
        return ""
    return summary({"execution": {"stories": stories, "repairs": repairs}, "usage": usage})


def _models_headline(info: WorkspaceInfo) -> str:
    """``Models: <model> (all 17 agents)``: which model the agents use, from configuration; the Metrics tab has each."""
    try:
        from dridh.observability.models import agent_models, headline

        return headline(agent_models(info.project_root))
    except Exception:  # noqa: BLE001 - a summary line must never break the panel
        return ""


def _coverage_summary(info: WorkspaceInfo) -> str:
    """One line for the overview once stories exist: flows proven or explained, and what still needs attention."""
    try:
        with StateStore(info.state_db, info.workspace_id) as store:
            if store.read().execute("SELECT 1 FROM story WHERE workspace_id=? LIMIT 1", (info.workspace_id,)).fetchone() is None:
                return ""
        from dridh.coordinator.coverage import coverage

        return coverage(info)["summary"]
    except Exception:  # noqa: BLE001 - a summary line must never break the panel
        return ""


def workspace_state(info: WorkspaceInfo, feature_ref: str | None = None, mcp_live: Any = None) -> dict[str, Any]:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    lifecycle = FeatureLifecycle(info)
    features = lifecycle.list_features()
    health = _health_summary(info)
    ready = bool(health and health["discovery_ready"])
    why_not = None if ready else "Index the code first." if info.mode == "existing" else "Dridh is not ready yet: see the health checks."
    # One status calculation for both paths: the setup state (no feature yet) shows the same row as later ones.
    # (Not named `status`: the feature path uses that name for the lifecycle status.)
    status_row = _guarded(lambda: status_view(info, mcp_live))
    # The plugin wrote this when an update replaced its own code under the running one: it has not loaded the new one yet.
    reload_needed = (info.root / "state" / "panel-reload-needed").is_file()
    # Who is deciding, remembered once in the person's own settings (the panels show "Deciding as <name>").
    from dridh.approvals import decisions

    person = _guarded(lambda: {"name": decisions.remembered() or ""})
    if not features:
        setup = _setup(info)
        current = next((step for step in setup["steps"] if step["state"] == "current"), None)
        action = ({"kind": "index", "text": "Index the code: /dridh-index."} if current and current["id"] == "index"
                  else {"kind": "create", "text": "Select Dridh/Coordinator (Shift+Tab), then describe a feature or ask for research."})
        return _with_now(info, {"workspace": str(info.project_root), "mode": info.mode, "feature": None, "features": [],
                "setup": setup, "human_action": action, "code_index": _code_index(info), "metrics": _metrics_summary(info), "models": _models_headline(info),
                "repositories": _repositories_summary(info), "automation": _automation_summary(info), "jev": _jev_summary(info),
                "health": health, "activity": activity(info), "discovery": None, "trigger": trigger(info, None, None, ready, why_not),
                "research": research_summary(info), "status": status_row, "reload_needed": reload_needed, "person": person})
    active = [f for f in features if f["stage"] != "COMPLETED"]
    chosen = next((f for f in features if f["slug"] == feature_ref), None) if feature_ref else (active or features)[-1]
    if chosen is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown feature '{feature_ref}'.")
    status = lifecycle.status(chosen["slug"])
    feature = {**chosen, **status["feature"]}
    stages = _stage_documents(info, feature)
    _mark_stale(info, stages)
    runs = _runs(info, feature["id"])
    current = STAGES.index(feature["stage"])
    automation = _automation_summary(info)
    found = discovery(info, feature)
    timeline = [{"stage": s, "label": STAGE_LABELS.get(s, s),
                 "state": "done" if i < current or feature["stage"] == "COMPLETED" else "current" if i == current else "todo"}
                for i, s in enumerate(STAGES) if not (s == "CODEBASE_INDEXING" and feature.get("mode") != "existing")]
    return _with_now(info, {
        "workspace": str(info.project_root), "mode": info.mode,
        "feature": {"id": feature["id"], "slug": feature["slug"], "name": feature["name"], "stage": feature["stage"], "stage_label": STAGE_LABELS.get(feature["stage"]),
                    "status": feature["status"], "blocked_reason": feature.get("blocked_reason"), "blockers": status.get("blockers") or []},
        "features": [{"slug": f["slug"], "stage": f["stage"]} for f in features],
        "timeline": timeline, "documents": stages, "runs": runs,
        "human_action": _human_action(feature, stages, runs, info) or _automation_action(automation),
        "code_index": _code_index(info),
        "metrics": _metrics_summary(info),
        "models": _models_headline(info),
        "coverage": _coverage_summary(info),
        "repositories": _repositories_summary(info),
        "delivery": _delivery_summary(info, runs),
        "automation": automation,
        "automation_control": _guarded(lambda: automation_control(info, feature["id"], automation.get("mode", "manual"))),
        "jev": _jev_summary(info),
        "health": health,
        "activity": activity(info),
        "discovery": found,
        "trigger": trigger(info, feature, found, ready, why_not),
        "research": research_summary(info),
        "engineering": _guarded(lambda: _engineering_summary(info)),
        "status": status_row,
        "reload_needed": reload_needed,
        "person": person,
    })


def _with_now(info: WorkspaceInfo, state: dict[str, Any]) -> dict[str, Any]:
    """The state with its one line (``now``), made here once so that no two panels ever say different things."""
    from dridh.ui.now import now

    return {**state, "now": _guarded(lambda: now(info.root, state))}


def _guarded(work: Any) -> Any:
    """A part of the panel state that cannot be read is left out, never the whole state."""
    try:
        return work()
    except Exception:  # noqa: BLE001
        return None


def research_summary(info: WorkspaceInfo) -> dict[str, Any]:
    """Research sessions for the panels (RESEARCH.md §8.4): the same status payload `dridh research status` gives, for
    every session that is not closed, plus the most recently closed one. What needs the person comes first: dossiers
    waiting for a decision, then paused sessions, then open ones, then decided ones; newest first within each. Never
    fails the whole state."""
    from dridh.research import sessions, view
    from dridh.state.store import StateStore

    try:
        with StateStore(info.state_db, info.workspace_id) as store:
            connection = store.read()
            every = sessions.list_sessions(connection, info)
            for item in every:  # what waits for the person, with the one action that answers it (same in both panels)
                waiting = False
                try:
                    from dridh.research import comparison

                    waiting = "comparison" in (sessions.current_plan(connection, item["session_id"]) or {}) and \
                        comparison.confirmation(connection, item["session_id"]) is None
                except Exception:  # noqa: BLE001 - shown by validation instead
                    waiting = False
                item["needs_you"] = view._needs_you(item, waiting)
                item["next_action"] = item["needs_you"][0]["action"] if item["needs_you"] else None
            stamp = view.stamp(connection)
    except Exception:  # noqa: BLE001 - a research problem must not hide the rest of the panel
        return {"sessions": [], "closed": None, "error": "research status unavailable"}
    live = [s for s in every if s["state"] != "CLOSED"]
    closed = [s for s in every if s["state"] == "CLOSED"]
    order = {"BRIEFING": 0, "IN_REVIEW": 0, "PAUSED": 1, "OPEN": 2}
    live = sorted(reversed(live), key=lambda s: order.get(s["state"], 3))  # stable: newest first within a group
    return {"sessions": live, "closed": closed[-1] if closed else None, "stamp": stamp}


def _automation_action(automation: dict[str, Any]) -> dict[str, Any] | None:
    """When the lifecycle asks nothing of the person, an open automation notification still does."""
    if not automation.get("open"):
        return None
    first = automation["notifications"][0]
    more = automation["open"] - 1
    return {"kind": "automation", "text": f"{first['title']}{f' (and {more} more)' if more else ''}: dridh automation notifications."}


def _health_summary(info: WorkspaceInfo) -> dict[str, Any] | None:
    """The quick health report (local state only) for the panel's status card and its toast."""
    try:
        from dridh.health import health

        return health(info)
    except Exception:  # noqa: BLE001 - a status card must never break the panel
        return None


def _jev_summary(info: WorkspaceInfo) -> dict[str, Any] | None:
    """Which evaluator answers Jev's questions and whether the person should be asked to choose another."""
    try:
        from dridh.jev import providers

        state = providers.status(info)
    except Exception:  # noqa: BLE001 - a settings problem must not stop the panel from showing the feature
        return None
    return {key: state[key] for key in ("providers", "active", "model", "configured", "needs_choice", "covered_by_fallback", "reason")}


def _automation_summary(info: WorkspaceInfo) -> dict[str, Any]:
    """The automation mode, whether it may act, the open notifications and the recent HUMAN / DRIDH-AUTO decisions."""
    try:
        from dridh.approvals.history import recent_decisions
        from dridh.automation.qualification import usable
        from dridh.automation.settings import automation_config
        from dridh.notifications.inbox import inbox
        from dridh.state.store import StateStore

        mode = automation_config(info).mode
        qualified, why = usable(info) if mode == "post_approval" else (False, "Manual mode: every step waits for you.")
        notes = inbox(info, limit=20)
        with StateStore(info.state_db, info.workspace_id) as store:
            decisions = recent_decisions(store.read(), info.workspace_id)
    except (DridhError, sqlite3.Error, OSError):
        return {"mode": "manual", "qualified": False, "summary": "Automation status is unavailable.", "notifications": [], "open": 0,
                "decisions": []}
    summary = ("Manual mode: every step waits for you." if mode == "manual" else
               "Post-approval automation is active." if qualified else f"Post-approval automation is waiting: {why}")
    return {"mode": mode, "qualified": qualified, "summary": summary, "open": len(notes), "decisions": decisions,
            "notifications": [{"id": n["id"], "severity": n["severity"], "kind": n["kind"], "title": n["title"], "message": n["message"],
                               "created_at": n["created_at"]} for n in notes[:5]]}


def _delivery_summary(info: WorkspaceInfo, runs: list[dict[str, Any]]) -> dict[str, Any] | None:
    """For the latest run: whether delivery and merging are on, and how many of its PRs are open or merged."""
    from dridh.config.dridh_yaml import load_config

    try:
        config = load_config(info.root / "dridh.yaml").delivery
    except (OSError, ValueError):
        return None
    if not config.enabled or not runs:
        return None
    run_id = runs[-1]["id"]
    with StateStore(info.state_db, info.workspace_id) as store:
        rows = store.read().execute("SELECT story_id, state FROM pull_request WHERE workspace_id=? AND id LIKE ?",
                                    (info.workspace_id, f"pr-{run_id[:8]}-%")).fetchall()
        merged = {r[0] for r in store.read().execute(
            "SELECT story_id FROM story_gate WHERE workspace_id=? AND gate='REMOTE_MERGED' AND status='PASS'", (info.workspace_id,))}
    stories = {row["story_id"] for row in rows}
    return {"run_id": run_id, "merge_enabled": config.merge, "merge_method": config.merge_method,
            "pull_requests": len(stories), "merged": len(stories & merged), "to_merge": len(stories - merged)}


def _repositories_summary(info: WorkspaceInfo) -> list[dict[str, Any]]:
    """The repositories when the project lists others (empty otherwise), with whether each is on this machine."""
    from dridh.workspace import repositories as repos

    if not repos.is_multi_repository(info):
        return []
    return [{"name": item["name"], "anchor": item["anchor"], "state": item["state"], "base_branch": item["base_branch"]}
            for item in repos.describe(info)["repositories"]]


def story_repositories(connection: Any, workspace_id: str) -> dict[str, str]:
    """story ID -> repository name, from each story's component in the approved design (empty for one repository)."""
    from dridh.planner.service import component_repository

    found: dict[str, str] = {}
    for row in connection.execute(
            "SELECT s.story_id, c.definition_text FROM story s JOIN component c ON c.workspace_id=s.workspace_id AND c.component_id=s.component_id "
            "WHERE s.workspace_id=? ORDER BY c.rowid", (workspace_id,)):
        repository = component_repository(row["definition_text"]).get("repository")
        if repository:
            found[row["story_id"]] = repository
    return found


def _sections(markdown: str) -> list[dict[str, Any]]:
    out = []
    for number, line in enumerate(markdown.splitlines(), start=1):
        match = re.match(r"^(#{1,3})\s+(.*)$", line)
        if match:
            out.append({"level": len(match.group(1)), "title": match.group(2).strip(), "line": number})
    return out


def stage_document(info: WorkspaceInfo, stage_key: str, feature_ref: str | None = None) -> tuple[dict[str, Any], dict[str, Any], Any]:
    """(workspace state, the stage's document summary, its path) for the feature: the one way the views find a document."""
    state = workspace_state(info, feature_ref)
    doc = (state.get("documents") or {}).get(stage_key)
    if not doc or not doc.get("document"):
        raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, f"No {stage_key} document has been generated yet.")
    path = (info.project_root / doc["document"]).resolve()
    if info.project_root.resolve() not in path.parents:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The document is outside the project.")
    return state, doc, path


def document_view(info: WorkspaceInfo, stage_key: str, feature_ref: str | None = None, width: int | None = None) -> dict[str, Any]:
    """One reviewable document: its text, outline, validation, concerns, Jev and checklist. ``width``: the columns a diagram may take."""
    from dridh.document_contracts.validator import validate_file

    state, doc, path = stage_document(info, stage_key, feature_ref)
    text = path.read_text(encoding="utf-8")[:MAX_DOCUMENT_CHARS]
    try:
        result = validate_file(path)
        validation = {"ok": result.ok, "errors": result.errors[:50], "warnings": result.warnings[:50]}
    except Exception as exc:  # noqa: BLE001 - a viewer shows what it can
        validation = {"ok": None, "errors": [f"Could not validate: {type(exc).__name__}"], "warnings": []}
    from dridh.ui.mermaid import render_markdown

    display, drawn, kept = render_markdown(text, width)
    return {"feature": state["feature"], "stage_key": stage_key, "display": display, "diagrams": {"drawn": drawn, "source_only": kept}, "label": doc["label"], "path": doc["document"], "sha256": doc.get("sha256"),
            "session_id": doc["session_id"], "status": doc["status"], "text": text, "sections": _sections(text), "validation": validation,
            "concerns": doc.get("concerns") or [], "jev": doc.get("jev"), "review": doc.get("review"), "approve": doc["approve"]}


def why_failed(evidence: dict[str, Any]) -> list[str]:
    """Why an attempt failed, whatever kind of failure it was: a card must never say only "failed"."""
    agent = evidence.get("agent_error") or {}
    return [str(item) for key in ("findings", "worktree_error", "environment_error", "contract") for item in evidence.get(key) or []] + \
        [str(value) for value in (evidence.get("blocked"), agent.get("message"), evidence.get("crash"), evidence.get("interrupted")) if value]


def lot_view(info: WorkspaceInfo, run_id: str, ordinal: int) -> dict[str, Any]:
    """A checkpoint lot: each story's latest attempt, its evidence and its diff."""
    from dridh.executor.story_runner import describe_tests
    from dridh.state.runs import RunRepository

    with StateStore(info.state_db, info.workspace_id) as store:
        repo = RunRepository(store.read(), info.workspace_id)
        run = repo.get_run(run_id)
        lot = next((x for x in repo.lots(run_id) if x["ordinal"] == ordinal), None)
        if lot is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Run {run_id} has no lot {ordinal}.")
        stories = []
        owners = story_repositories(store.read(), info.workspace_id)
        from dridh.engineering import exceptions as _exceptions

        accepted = _exceptions.accepted_map(store.read(), info.workspace_id)  # the exceptions in force, shown on each finding
        try:
            from dridh.planner.service import PlannerService

            planned_stories = PlannerService(info).planned_stories(run["planner_session_id"])
        except DridhError:
            planned_stories = []
        for story_id in lot["story_ids"]:
            attempts = repo.attempts(run_id, story_id)
            last = attempts[-1] if attempts else None
            evidence = (last or {}).get("evidence") or {}
            commit = (last or {}).get("commit_sha")
            diff = ""
            repository = owners.get(story_id)
            if commit and re.fullmatch(r"[0-9a-f]{7,64}", commit):
                from dridh.workspace.repositories import get as get_repository

                try:
                    folder = get_repository(info, repository).root
                except DridhError:
                    folder = info.project_root
                shown = subprocess.run(["git", "show", "--stat", "--patch", "--format=%s%n", commit], cwd=folder,  # noqa: S603, S607
                                       capture_output=True, text=True, timeout=30, check=False)
                diff = shown.stdout[:MAX_DIFF_CHARS]
            tests = evidence.get("tests") or {}
            planned = next((item for item in planned_stories if item["story_id"] == story_id), None) if planned_stories else None
            stories.append({
                "story_id": story_id, "title": (planned or {}).get("title"), "repository": repository, "attempts": len(attempts), "status": (last or {}).get("status"), "kind": (last or {}).get("kind"),
                "commit": commit, "summary": evidence.get("summary"), "changed_files": evidence.get("changed_files") or [],
                "tests": {"command": tests.get("command"), "exit_code": tests.get("exit_code"),
                          "tail": str(tests.get("output") or tests.get("stdout") or "")[-1500:]},
                "new_mocks": evidence.get("new_mocks") or [], "findings": why_failed(evidence) if (last or {}).get("status") == "FAILED" else [],
                "said": describe_tests(tests) if tests else "", "warnings": evidence.get("warnings") or [],
                "deferred": evidence.get("deferred_to_other_stories") or [], "merge_resolved": evidence.get("merge_resolved") or [],
                "jev": evidence.get("jev"), "diff": diff,
                "engineering": _engineering_card(evidence.get("engineering") or {}, accepted),
                "reuse": (planned or {}).get("reuse"),
                "engineering_rules": _engineering_rules_view(planned or {}),
            })
    return {"run": {"id": run["id"], "status": run["status"], "pause_reason": run.get("pause_reason")},
            "lot": {"ordinal": lot["ordinal"], "kind": lot["kind"], "status": lot["status"]}, "stories": stories}


ENGINEERING_CHECKS = (("architecture", "enforced"), ("duplicates", "enforced"), ("invariants", "enforced"),
                      ("interfaces", "enforced"), ("measured", "measured"))
ENGINEERING_STATES = {"passed": "passed", "failed": "failed", "warning": "warning", "not_defined": "not defined in the design",
                      "not_run": "not run yet"}


def _exception_line(exception: dict[str, Any]) -> str:
    """An accepted exception in words, or that it expired (the finding fails again)."""
    if exception.get("expired"):
        return f"exception expired on {exception.get('expires')}: {exception.get('reason')}"
    return f"accepted by {exception.get('reviewer')} until {exception.get('expires')}: {exception.get('reason')}"


def _engineering_card(checks: dict[str, Any], accepted: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The story card's engineering section, grouped as enforced, measured and reviewed, each check one line.
    Every list is complete here; the panels show at most three findings and count the rest. A finding with an
    unexpired exception shows it; an expired one shows that it expired (the finding fails again)."""
    accepted = accepted or {}
    groups: dict[str, list[dict[str, Any]]] = {"enforced": [], "measured": [], "reviewed": []}
    for check, group in ENGINEERING_CHECKS:
        value = checks.get(check) or {"state": "not_run"}
        state = str(value.get("state") or "not_run")
        findings = [str(item) for item in value.get("findings") or []]
        taken = [{"id": identifier, "line": _exception_line(accepted[identifier])}
                 for item in findings for identifier in re.findall(r"^(ENG-[0-9a-f]{10})", item) if identifier in accepted]
        groups[group].append({"check": check, "state": state, "label": ENGINEERING_STATES.get(state, state),
                              "reason": (findings[0] if findings else value.get("detail") or ""), "findings": findings,
                              "accepted": taken})
    groups["reviewed"] = [{"check": "design", "state": "advisory", "label": "advised by a person and Jev",
                           "reason": "Naming, open/closed design, possible semantic duplication and whether the domain model is right stay with the person.",
                           "findings": []}]
    counts = {group: " · ".join(f"{sum(1 for c in items if c['state'] == state)} {ENGINEERING_STATES.get(state, state)}"
                               for state in ("failed", "warning", "passed") if any(c["state"] == state for c in items))
              for group, items in groups.items()}
    counts = {group: text for group, text in counts.items() if text}
    return {"defined": bool(checks), "groups": groups, "counts": counts}


STATUS_SYMBOLS = {"ok": "●", "attention": "▲", "off": "○", "unknown": "?"}
STATUS_WORDS = {"ok": "ok", "attention": "check", "off": "off", "unknown": "?"}
STATUS_RULE = ("off: optional and not used · attention: something a feature needs is missing · "
               "unknown: not checked yet")


WORKSPACE_ACTIONS = {"too_old": ("Rebuild the workspace", ["workspace", "recreate"]), "corrupt_descriptor": ("Rebuild the workspace", ["workspace", "recreate"]),
                     "corrupt_database": ("Rebuild the workspace", ["workspace", "recreate"]), "root_mismatch": ("Move the workspace here", ["workspace", "relocate"]),
                     # No button: updating Dridh is not something a panel runs (it replaces the program that runs the panel), so
                     # the reason says how, in words that fit every way Dridh is installed.
                     "too_new": None}
UPDATE_STEPS = ("Update Dridh: “Update Dridh now” in /dridh-actions (or reinstall it the way you installed it), then reopen OpenCode. "
                "This workspace is not changed in the meantime.")


def workspace_problem_view(project_root: Any, error: Any = None) -> dict[str, Any]:
    """What a panel shows when the workspace cannot be opened: the verdict of ``dridh workspace diagnose`` as the Workspace item,
    with the command that fixes it (run with your confirmation). Reads only."""
    from pathlib import Path

    from dridh.workspace import repair

    found = repair.diagnose(Path(project_root))
    chosen = WORKSPACE_ACTIONS.get(found["verdict"])
    reason = f"{found['verdict']}: {found['why']}"
    if found["verdict"] == "too_new":
        reason += f" {UPDATE_STEPS}"
    elif chosen is None:
        reason += " Run `dridh workspace diagnose` in a terminal for details."
    item = {"id": "workspace", "label": "Workspace", "state": "attention", "word": STATUS_WORDS["attention"], "reason": reason,
            "action": {"label": chosen[0], "command": chosen[1]} if chosen else None, "checked_at": None}
    refusal = {"code": error.code.value, "message": error.message, "recovery": error.recovery} if error is not None else None
    return {"feature": None, "workspace_problem": {**found, "error": refusal},
            "status": {"items": [item], "summary": f"Workspace {STATUS_SYMBOLS['attention']}", "wide": f"Workspace {STATUS_SYMBOLS['attention']} check",
                       "symbols": STATUS_SYMBOLS, "words": STATUS_WORDS, "rule": STATUS_RULE, "legend": []}}


def status_view(info: WorkspaceInfo, mcp_live: Any = None) -> dict[str, Any]:
    """One compact status for both panels: Jev, Search, Browse, Docker and Workspace, each with a state, a one-line
    reason and the action that fixes it where one exists. No network call: it reads the health checks, the search
    configuration, Dridh's SearXNG state and OpenCode's MCP servers as they are.

    The state rule, applied to every item: **off** means optional and not used (nothing is broken by it);
    **attention** means something a feature needs is missing; **unknown** means it was not checked yet. Nothing is
    ever shown as ok without having been checked."""
    from dridh.health import health
    from dridh.jev import providers
    from dridh.research import mcp, searxng_local, sessions

    checks = {check["id"]: check for check in health(info)["checks"]}
    items: list[dict[str, Any]] = []

    def item(key: str, label: str, state: str, reason: str, action: dict[str, Any] | None = None,
             checked_at: str | None = None, details: list[dict[str, str]] | None = None) -> None:
        items.append({"id": key, "label": label, "state": state, "word": STATUS_WORDS[state], "reason": reason,
                      "action": action, "checked_at": checked_at, **({"details": details} if details else {})})

    # Jev: optional (reviews work without it, on the fixed fallback), so an unused one is off, never broken.
    jev = providers.status(info)
    first = (jev.get("providers") or [{}])[0]
    with StateStore(info.state_db, info.workspace_id) as store:
        row = store.read().execute("SELECT checked_at FROM jev_provider_health WHERE workspace_id=? AND provider=? "
                                   "ORDER BY checked_at DESC LIMIT 1", (info.workspace_id, first.get("name"))).fetchone()
    checked = row[0] if row else None
    name = f"{first.get('name')} · {first.get('model')}"
    if not jev.get("configured"):
        item("jev", "Jev", "off", "Not chosen yet: Set up Jev to use OpenCode's free model (no key needed).",
             {"label": "Set up Jev", "command": ["jev", "setup"]})
    elif first.get("key") == "missing":
        item("jev", "Jev", "attention", f"{name}: this model needs a key and none was found ({first.get('key_hint')}).",
             {"label": "Set the key", "command": ["jev", "key", str(first.get("name"))]}, checked)
    elif first.get("key") == "needs_key" or first.get("last_error") == "KEY_REFUSED":
        item("jev", "Jev", "attention", f"{name}: {first.get('key_label')}. The service refused the request; "
             "save the right key with Set key…, or choose a free model.",
             {"label": "Set the key", "command": ["jev", "key", str(first.get("name"))]}, checked)
    elif first.get("unreachable"):
        item("jev", "Jev", "attention", f"{name} did not answer its last checks.",
             {"label": "Test Jev", "command": ["jev", "check"]}, checked)
    elif first.get("last") == "HEALTHY":
        item("jev", "Jev", "ok", f"{name} answered last time.", {"label": "Test Jev", "command": ["jev", "check"]}, checked)
    else:
        item("jev", "Jev", "unknown", f"{name} is configured but was not checked yet.",
             {"label": "Test Jev", "command": ["jev", "check"]}, checked)

    # Search: what web research needs. Dridh's SearXNG is prepared, or still missing what the first search needs.
    listed, why = sessions.search_providers(info)
    config = sessions.research_config(info)
    deliberately_off = os.environ.get("DRIDH_SEARXNG", "").strip().lower() in ("off", "0", "false", "no")
    if not listed:
        # A choice is "off" (this process turned it off, or the project did); only a missing setup is "attention".
        item("search", "Search", "off" if deliberately_off or not config.search.dridh_searxng else "attention",
             f"No search provider: {why}.", {"label": "Prepare search", "command": ["searxng", "first-run"]})
    elif searxng_local.is_managed(listed[0]):
        try:
            state = searxng_local.status()
        except Exception:  # noqa: BLE001 - an unreadable state is unknown, never ok
            item("search", "Search", "unknown", "Dridh's SearXNG state could not be read.",
                 {"label": "Prepare search", "command": ["searxng", "first-run"]})
        else:
            item("search", "Search", "ok" if state["prepared"] else "attention",
                 ("Dridh's SearXNG is running." if state["running"] else
                  "Dridh's SearXNG is prepared and stopped: it starts on the first search." if state["prepared"] else
                  f"Dridh's SearXNG is not prepared: the first web search prepares it ({state['how'] or 'no Docker or native install yet'})."),
                 {"label": "Prepare search", "command": ["searxng", "first-run"]})
    else:
        item("search", "Search", "ok", f"Web search through {listed[0].name} ({listed[0].kind}).")

    # Browse: optional. Its connection lives in OpenCode's runtime, which this read-only view never reaches: the panels read
    # OpenCode's live MCP status (McpServer[]) and hand it in (``mcp_live``). Only the Browse server decides this row; every
    # other MCP server is listed on its own line with its own state and never changes it.
    configured = {s["name"]: s for s in mcp.servers(info.project_root)}
    live = mcp.live_states(mcp_live)
    live_known = isinstance(mcp_live, list)
    browse_names = [n for n, s in configured.items() if s.get("browser")]
    for name in live:  # a server OpenCode reports that Dridh's config reading did not find (a plugin's, a remote one)
        if name not in configured and name.lower() == mcp.BROWSE_NAME:
            browse_names.append(name)
    others = []
    for name in sorted(set(configured) | set(live)):
        if name in browse_names:
            continue
        entry = live.get(name)
        state = entry["state"] if entry else ("disabled" if name in configured and not configured[name].get("enabled") else "unknown")
        others.append({"name": name, "state": state, "error": (entry or {}).get("error", ""),
                       "note": f"{name}: {state}" + (f" — {entry['error']}" if entry and entry.get("error") else "")})
    other_note = f" {len(others)} other MCP server(s) are listed in the details." if others else ""
    browse_state = None
    if browse_names:
        name = browse_names[0]
        entry = live.get(name)
        if entry:
            browse_state = entry["state"]
        elif name in configured and not configured[name].get("enabled"):
            browse_state = "disabled"
        else:
            browse_state = "pending"  # configured, but OpenCode has not said (or is still connecting)
    if browse_state == "connected":
        item("browse", "Browse", "ok", f"Browse ({browse_names[0]}) is connected in OpenCode. The Researcher uses it only in research, "
             "after the brief is agreed." + other_note, details=others)
    elif browse_state in ("failed", "needs_auth"):
        why = live[browse_names[0]]["error"] or ("it needs you to sign in" if browse_state == "needs_auth" else "it failed to start")
        item("browse", "Browse", "attention", f"Browse ({browse_names[0]}) is {browse_state.replace('_', ' ')}: {why}. Open OpenCode's MCP "
             "list, fix the server (is the Browse extension installed and its browser open?) and reconnect it." + other_note,
             details=others)
    elif browse_state == "disabled":
        item("browse", "Browse", "off", f"Browse ({browse_names[0]}) is switched off in OpenCode." + other_note, details=others)
    elif browse_state == "pending":
        item("browse", "Browse", "unknown", f"Browse ({browse_names[0]}) is configured; " +
             ("it is still connecting." if live_known and browse_names[0] in live else "OpenCode has not reported whether it is connected.") +
             other_note, details=others)
    else:
        item("browse", "Browse", "off", "OpenCode Browse is not configured; the Researcher still reads public pages itself." + other_note,
             details=others)

    # Docker: optional too (Dridh's SearXNG can run natively). Its health check, when it ran, is the evidence.
    docker = checks.get("docker")
    if docker is not None:
        state = {"ok": "ok", "warn": "attention", "fail": "attention", "info": "off"}.get(docker["state"], "unknown")
        item("docker", "Docker", state, docker["detail"] + (f" {docker['fix']}" if docker.get("fix") else ""))
    else:
        usable = searxng_local.docker_usable()
        item("docker", "Docker", "ok" if usable else "off",
             "Docker is running: Dridh's SearXNG can run in it, and the container test environments can." if usable else
             "Docker is not running: Dridh's SearXNG runs natively instead, or web search waits for it.")

    # The workspace is never optional: ok, or what is missing.
    workspace_check = checks.get("workspace")
    if workspace_check is not None:
        state = {"ok": "ok", "warn": "attention", "fail": "attention", "info": "attention"}.get(workspace_check["state"], "unknown")
        item("workspace", "Workspace", state,
             workspace_check["detail"] + (f" {workspace_check['fix']}" if workspace_check.get("fix") else ""))

    summary = "   ".join(f"{entry['label']} {STATUS_SYMBOLS[entry['state']]}" for entry in items)
    wide = "   ".join(f"{entry['label']} {STATUS_SYMBOLS[entry['state']]} {entry['word']}" for entry in items)
    return {"items": items, "summary": summary, "wide": wide, "symbols": STATUS_SYMBOLS, "words": STATUS_WORDS,
            "rule": STATUS_RULE, "legend": [{"state": state, "symbol": STATUS_SYMBOLS[state], "word": STATUS_WORDS[state],
                                            "meaning": meaning} for state, meaning in (
                ("ok", "checked, and working"), ("attention", "something a feature needs is missing"),
                ("off", "optional, and not used"), ("unknown", "not checked yet"))]}


def _engineering_rules_view(planned: dict[str, Any]) -> dict[str, Any]:
    """The rules a story is checked against, read-only: its layer and context, the edges that touch it, and the
    thresholds in force with where each comes from (dridh.yaml or the design's override)."""
    engineering = planned.get("engineering") or {}
    if not engineering.get("defined"):
        return {"defined": False}
    rules = engineering.get("rules") or {}
    overrides = set((rules.get("standards") or {}).keys())
    thresholds = {key: {"value": value, "source": "design" if key in overrides else "dridh.yaml"}
                  for key, value in (engineering.get("standards") or {}).items()}
    return {"defined": True, "layer": engineering.get("layer"), "context": engineering.get("context"),
            "allowed": [{"rule": e.get("rule_id"), "from": e.get("source"), "to": e.get("target")} for e in rules.get("allowed") or []],
            "forbidden": [{"rule": e.get("rule_id"), "from": e.get("source"), "to": e.get("target")} for e in rules.get("forbidden") or []],
            "thresholds": thresholds}


def _engineering_summary(info: WorkspaceInfo) -> dict[str, Any] | None:
    """The engineering rules in force (thresholds and where each comes from, the design's architecture rules) and
    the latest feature-wide findings. None when the project has no engineering data at all."""
    import json

    from dridh.config.dridh_yaml import load_config
    from dridh.document_contracts.registry import load_contract_bundle
    from dridh.engineering import EngineeringRules, parse_rules

    try:
        config = load_config(info.root / "dridh.yaml")
    except (OSError, ValueError):
        return None
    rules = EngineeringRules()
    with StateStore(info.state_db, info.workspace_id) as store:
        revision = store.read().execute(
            "SELECT r.id FROM document_revision r JOIN document d ON d.id=r.document_id WHERE d.workspace_id=? AND "
            "d.document_type='tdd' ORDER BY r.created_at DESC LIMIT 1", (info.workspace_id,)).fetchone()
        if revision is not None:
            try:
                from dridh.state.documents import DocumentRepository

                rules = parse_rules(DocumentRepository(store.read(), info.workspace_id).stored_content(revision[0]) or "")
            except Exception:  # noqa: BLE001 - the view never fails because a design could not be read
                rules = EngineeringRules()
        gate = store.read().execute("SELECT evidence_json FROM story_gate WHERE workspace_id=? AND gate='FEATURE_ENGINEERING' "
                                    "ORDER BY recorded_at DESC LIMIT 1", (info.workspace_id,)).fetchone()
        # Each story's latest attempt, as the card shows it, plus its reuse decision from the plan.
        latest: dict[str, str] = {}
        run = store.read().execute("SELECT id, planner_session_id FROM execution_run WHERE workspace_id=? "
                                   "ORDER BY created_at DESC LIMIT 1", (info.workspace_id,)).fetchone()
        if run is not None:
            for attempt in store.read().execute("SELECT story_id, evidence_json FROM story_attempt WHERE workspace_id=? AND run_id=? "
                                                "ORDER BY attempt_no", (info.workspace_id, run["id"])):
                latest[attempt["story_id"]] = attempt["evidence_json"]
        reuse: dict[str, Any] = {}
        if run is not None:
            try:
                from dridh.planner.service import PlannerService

                reuse = {item["story_id"]: item.get("reuse") for item in PlannerService(info).planned_stories(run["planner_session_id"])}
            except Exception:  # noqa: BLE001 - the reuse line is extra; a plan that cannot be read never hides the card
                reuse = {}
    from dridh.engineering import exceptions as _exceptions

    with StateStore(info.state_db, info.workspace_id) as store:
        accepted = _exceptions.accepted_map(store.read(), info.workspace_id)
    stories = [{"story_id": story_id, "engineering": _engineering_card((json.loads(raw or "{}")).get("engineering") or {}, accepted),
                "reuse": reuse.get(story_id)} for story_id, raw in sorted(latest.items())]
    base = config.standards
    thresholds = {**base.thresholds(), "duplicate_blocking": base.duplicate_blocking,
                  "duplicate_warning": base.duplicate_warning, "style": base.style}
    sources = {key: ("design" if key in rules.standards else "dridh.yaml") for key in thresholds}
    for key, value in rules.standards.items():
        if key in thresholds:
            try:
                thresholds[key] = str(value) if key == "style" else float(value)
            except ValueError:
                sources[key] = "dridh.yaml"
    delivery = json.loads(gate[0]) if gate else None
    if delivery is not None:  # an accepted exception is shown on the finding it covers
        delivery = {**delivery, "findings": [{**item, "exception": accepted.get(str(item.get("id")))}
                                             for item in delivery.get("findings") or []]}
    if not rules.defined and delivery is None and not any(sources[key] == "design" for key in sources):
        return None
    return {"defined": rules.defined, "standards_version": load_contract_bundle().version,
            "thresholds": {key: {"value": value, "source": sources[key]} for key, value in sorted(thresholds.items())},
            "architecture": {"layers": [{"id": layer.layer_id, "order": layer.order, "name": layer.name} for layer in rules.layers],
                             "allowed": [{"rule": e.rule_id, "from": e.source, "to": e.target, "contract": e.contract} for e in rules.allowed],
                             "forbidden": [{"rule": e.rule_id, "from": e.source, "to": e.target} for e in rules.forbidden],
                             "contexts": [{"id": c.context_id, "name": c.name, "contract": c.contract} for c in rules.contexts]},
            "delivery": None if delivery is None else {"findings": delivery.get("findings") or [],
                                                       "blocking": delivery.get("blocking", 0), "warnings": delivery.get("warnings", 0)},
            "stories": stories}


def dump(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, default=str)

