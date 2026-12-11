"""What an interface needs to show, in one read-only call per screen.

``workspace_state`` feeds the sidebar, the status line and notifications; ``document_view`` the document reviewer;
``lot_view`` execution review. Every value comes from Dridh's own state (SQLite, session files, Git); nothing is
written, and nothing here approves, ticks or starts anything: those stay human CLI acts the interface invokes.
"""

from __future__ import annotations

import json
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
    items = [{"item": c["item"], "checked": bool(c["checked"]), "checked_by": c["checked_by"]} for c in review["checklist"]]
    return {"id": review_id, "status": review["status"], "revision_id": review["revision_id"], "items": items,
            "ticked": sum(1 for c in items if c["checked"]), "total": len(items),
            "approved_by": next((a["reviewer"] for a in review["approvals"] if a["decision"] == "APPROVED"), None)}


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
            "jev": designer.get("jev_checkpoint"), "approve": ["designer", "approve", designer["session_id"]],
        }
    planner = _payload(PlannerService(info), feature.get("planner_session_id"))
    if planner:
        generated = planner.get("generated") or {}
        stages["plan"] = {
            "label": "Plan", "session_id": planner["session_id"], "status": planner["status"],
            "document": generated.get("central_plan"), "sha256": None,
            "review": _review(info, (planner.get("review") or {}).get("review_id")),
            "concerns": [*(planner.get("indexer") or {}).get("blockers", []), *(planner.get("testing") or {}).get("blockers", [])],
            "jev": planner.get("jev_checkpoint"), "approve": ["planner", "approve", planner["session_id"]],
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
            out.append({"id": run["id"], "status": run["status"], "pause_reason": run.get("pause_reason"), "lots": lots_shown,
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
            return {"kind": "checklist", "text": f"Tick {left} checklist item{'s' if left != 1 else ''}, then approve the {doc['label'].lower()}.",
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
                        "text": f"Approve or reject {count} deviation{'s' if count != 1 else ''} from the approved use cases: "
                                f"dridh ledger approve {check['awaiting_approval'][0]} --reviewer <name>."}
            if not check["ready"]:
                return {"kind": "delivery_blocked", "text": check["blockers"][0]}
        if active is None:
            return {"kind": "execute", "text": "Start the execution run."}
        waiting = next((lot for lot in active["lots"] if lot["status"] == "AWAITING_REVIEW"), None)
        if waiting:
            return {"kind": "lot", "text": f"Review checkpoint lot {waiting['ordinal']} ({waiting['kind'].lower()}).",
                    "run_id": active["id"], "lot": waiting["ordinal"]}
        return {"kind": "wait", "text": "Execution is running."}
    if stage == "DELIVERY_REVIEW":
        return {"kind": "complete", "text": "Complete the feature."}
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
    steps.append({"id": "feature", "label": "Start your first feature", "done": False})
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
    from dridh.code_reacher.indexer import index_freshness

    if not info.state_db.exists():
        return {"vectors_stale": False, "code_changed": False, "fingerprint": None}
    with StateStore(info.state_db, info.workspace_id) as store:
        vectors = vector_freshness(store.read(), info.workspace_id)
    freshness = index_freshness(info)
    return {"vectors_stale": bool(vectors["stale"]), "code_changed": freshness["changed"], "fingerprint": freshness.get("fingerprint"),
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


def workspace_state(info: WorkspaceInfo, feature_ref: str | None = None) -> dict[str, Any]:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    lifecycle = FeatureLifecycle(info)
    features = lifecycle.list_features()
    health = _health_summary(info)
    ready = bool(health and health["discovery_ready"])
    why_not = None if ready else "Index the code first." if info.mode == "existing" else "Dridh is not ready yet: see the health checks."
    if not features:
        setup = _setup(info)
        current = next((step for step in setup["steps"] if step["state"] == "current"), None)
        action = ({"kind": "index", "text": "Index the code: /dridh-index."} if current and current["id"] == "index"
                  else {"kind": "create", "text": "Select Dridh/Coordinator (Shift+Tab) and describe a feature."})
        return {"workspace": str(info.project_root), "mode": info.mode, "feature": None, "features": [],
                "setup": setup, "human_action": action, "code_index": _code_index(info), "metrics": _metrics_summary(info), "models": _models_headline(info),
                "repositories": _repositories_summary(info), "automation": _automation_summary(info), "jev": _jev_summary(info),
                "health": health, "activity": activity(info), "discovery": None, "trigger": trigger(info, None, None, ready, why_not),
                "research": research_summary(info)}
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
    return {
        "workspace": str(info.project_root), "mode": info.mode,
        "feature": {"slug": feature["slug"], "name": feature["name"], "stage": feature["stage"], "stage_label": STAGE_LABELS.get(feature["stage"]),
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
    }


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


def document_view(info: WorkspaceInfo, stage_key: str, feature_ref: str | None = None) -> dict[str, Any]:
    """One reviewable document: its text, outline, validation, concerns, Jev and checklist."""
    from dridh.document_contracts.validator import validate_file

    state, doc, path = stage_document(info, stage_key, feature_ref)
    text = path.read_text(encoding="utf-8")[:MAX_DOCUMENT_CHARS]
    try:
        result = validate_file(path)
        validation = {"ok": result.ok, "errors": result.errors[:50], "warnings": result.warnings[:50]}
    except Exception as exc:  # noqa: BLE001 - a viewer shows what it can
        validation = {"ok": None, "errors": [f"Could not validate: {type(exc).__name__}"], "warnings": []}
    from dridh.ui.mermaid import render_markdown

    display, drawn, kept = render_markdown(text)
    return {"feature": state["feature"], "stage_key": stage_key, "display": display, "diagrams": {"drawn": drawn, "source_only": kept}, "label": doc["label"], "path": doc["document"], "sha256": doc.get("sha256"),
            "session_id": doc["session_id"], "status": doc["status"], "text": text, "sections": _sections(text), "validation": validation,
            "concerns": doc.get("concerns") or [], "jev": doc.get("jev"), "review": doc.get("review"), "approve": doc["approve"]}


def lot_view(info: WorkspaceInfo, run_id: str, ordinal: int) -> dict[str, Any]:
    """A checkpoint lot: each story's latest attempt, its evidence and its diff."""
    from dridh.state.runs import RunRepository

    with StateStore(info.state_db, info.workspace_id) as store:
        repo = RunRepository(store.read(), info.workspace_id)
        run = repo.get_run(run_id)
        lot = next((x for x in repo.lots(run_id) if x["ordinal"] == ordinal), None)
        if lot is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Run {run_id} has no lot {ordinal}.")
        stories = []
        owners = story_repositories(store.read(), info.workspace_id)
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
            stories.append({
                "story_id": story_id, "repository": repository, "attempts": len(attempts), "status": (last or {}).get("status"), "kind": (last or {}).get("kind"),
                "commit": commit, "summary": evidence.get("summary"), "changed_files": evidence.get("changed_files") or [],
                "tests": {"command": tests.get("command"), "exit_code": tests.get("exit_code"),
                          "tail": str(tests.get("output") or tests.get("stdout") or "")[-1500:]},
                "new_mocks": evidence.get("new_mocks") or [], "findings": evidence.get("findings") or [],
                "jev": evidence.get("jev"), "diff": diff,
            })
    return {"run": {"id": run["id"], "status": run["status"], "pause_reason": run.get("pause_reason")},
            "lot": {"ordinal": lot["ordinal"], "kind": lot["kind"], "status": lot["status"]}, "stories": stories}


def dump(document: Any) -> str:
    return json.dumps(document, indent=2, sort_keys=True, default=str)

