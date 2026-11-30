"""The feature supervisor: what moves a feature forward between and after the two human document approvals.

Runs only in ``workflow.automation.mode: post_approval`` and only with a usable, human-signed qualification. Each
``tick`` looks at every active feature and does the next safe step, each as a durable job with an idempotency key:

* after any approval, sync the feature's lifecycle (the same evidence-backed advance ``dridh feature sync`` does);
* Technical Discovery is a conversation with the person, so the supervisor notifies them it can start; it never
  answers design questions itself;
* after the Technical Design approval, start the Planner and generate the plan;
* evaluate plan readiness (``plan_readiness``: ``PLAN_EXECUTION_READY`` or a hold);
* on a current ``PLAN_EXECUTION_READY``, start exactly one execution run (``EXECUTION_STARTED`` run event);
* drive the run within its time budget; evaluate every lot awaiting release (``lot_release``: release or hold);
* pause a run that exceeds its time budget, and notify.

Jobs are processed at least once: a job whose lease expired (its supervisor died) is claimed again. Model calls are
not exactly-once; every Dridh-owned side effect is idempotent instead (job keys, system decision keys, the run-start
key, notification keys). One supervisor drives a workspace at a time (a leader lease). Pause, resume and stop are
recorded as events per feature; a stopped feature is never resumed automatically.
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import time
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo

LEADER_KEY = "supervisor-leader"
LEASE_SECONDS = 120
CONTROL_KINDS = ("FEATURE_PAUSED", "FEATURE_RESUMED", "FEATURE_STOPPED")


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(moment: datetime) -> str:
    return moment.isoformat()


class AutomationSupervisor:
    def __init__(self, workspace: WorkspaceInfo, *, owner: str | None = None) -> None:
        self.workspace = workspace
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"

    def _store(self) -> StateStore:
        return StateStore(self.workspace.state_db, self.workspace.workspace_id)

    # ---------------------------------------------------------------- leadership and jobs

    def acquire_leadership(self) -> bool:
        """One supervisor per workspace: take or renew the leader lease unless another live owner holds it."""
        now, expiry = utc_now(), _iso(_now() + timedelta(seconds=LEASE_SECONDS))
        with self._store() as store, store.transaction() as connection:
            row = connection.execute("SELECT * FROM automation_job WHERE workspace_id=? AND idempotency_key=?",
                                     (self.workspace.workspace_id, LEADER_KEY)).fetchone()
            if row is None:
                connection.execute(
                    "INSERT INTO automation_job(id,workspace_id,feature_id,kind,idempotency_key,status,lease_owner,lease_expires_at,created_at,updated_at) "
                    "VALUES(?,?,'*','SUPERVISOR',?,'RUNNING',?,?,?,?)", (str(uuid.uuid4()), self.workspace.workspace_id, LEADER_KEY, self.owner, expiry, now, now))
                return True
            if row["lease_owner"] not in (None, self.owner) and (row["lease_expires_at"] or "") > now:
                return False
            connection.execute("UPDATE automation_job SET lease_owner=?, lease_expires_at=?, status='RUNNING', updated_at=? WHERE id=?",
                               (self.owner, expiry, now, row["id"]))
            return True

    def release_leadership(self) -> None:
        with self._store() as store, store.transaction() as connection:
            connection.execute("UPDATE automation_job SET lease_owner=NULL, lease_expires_at=NULL, status='PAUSED', updated_at=? "
                               "WHERE workspace_id=? AND idempotency_key=? AND lease_owner=?", (utc_now(), self.workspace.workspace_id, LEADER_KEY, self.owner))

    def recover(self) -> list[str]:
        """Re-queue jobs whose driver died (lease expired while CLAIMED/RUNNING). At-least-once: they run again."""
        now = utc_now()
        with self._store() as store, store.transaction() as connection:
            stale = [r["id"] for r in connection.execute(
                "SELECT id FROM automation_job WHERE workspace_id=? AND kind<>'SUPERVISOR' AND status IN ('CLAIMED','RUNNING') "
                "AND lease_expires_at IS NOT NULL AND lease_expires_at<?", (self.workspace.workspace_id, now))]
            for job_id in stale:
                connection.execute("UPDATE automation_job SET status='QUEUED', lease_owner=NULL, lease_expires_at=NULL, "
                                   "last_error='recovered after the previous driver stopped', updated_at=? WHERE id=?", (now, job_id))
        return stale

    def run_job(self, kind: str, feature_id: str, key: str, action: Callable[[], Any], *, lease_seconds: int = LEASE_SECONDS,
                max_attempts: int = 3, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        """Create (once) and run one job. A SUCCEEDED job with the same key is not run again."""
        now = utc_now()
        with self._store() as store, store.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO automation_job(id,workspace_id,feature_id,kind,idempotency_key,status,max_attempts,payload,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'QUEUED',?,?,?,?)", (str(uuid.uuid4()), self.workspace.workspace_id, feature_id, kind, key, max_attempts,
                                                        json.dumps(payload or {}, default=str), now, now))
            job = dict(connection.execute("SELECT * FROM automation_job WHERE workspace_id=? AND idempotency_key=?",
                                          (self.workspace.workspace_id, key)).fetchone())
            if job["status"] in ("SUCCEEDED", "CANCELLED", "FAILED") or (
                    job["status"] in ("CLAIMED", "RUNNING") and job["lease_owner"] != self.owner and (job["lease_expires_at"] or "") > now):
                return {**job, "ran": False}
            connection.execute("UPDATE automation_job SET status='RUNNING', attempt=attempt+1, lease_owner=?, lease_expires_at=?, updated_at=? WHERE id=?",
                               (self.owner, _iso(_now() + timedelta(seconds=lease_seconds)), now, job["id"]))
        try:
            result = action()
        except DridhError as exc:
            final = job["attempt"] + 1 >= job["max_attempts"]
            self._finish(job["id"], "FAILED" if final else "QUEUED", f"{exc.code}: {exc.message}")
            if final:
                self._notify_failure(feature_id, kind, key, exc.message)
            return {**job, "ran": True, "status": "FAILED" if final else "QUEUED", "error": exc.message}
        self._finish(job["id"], "SUCCEEDED", None)
        return {**job, "ran": True, "status": "SUCCEEDED", "result": result}

    def _finish(self, job_id: str, status: str, error: str | None) -> None:
        with self._store() as store, store.transaction() as connection:
            connection.execute("UPDATE automation_job SET status=?, last_error=?, lease_owner=NULL, lease_expires_at=NULL, updated_at=? WHERE id=?",
                               (status, error, utc_now(), job_id))

    def _notify_failure(self, feature_id: str, kind: str, key: str, message: str) -> None:
        from dridh.notifications.inbox import notify

        notify(self.workspace, feature_id=feature_id, severity="ERROR", kind="AUTOMATION_FAILED", title=f"Automation stopped: {kind}",
               message=message[:500], details={"job": key}, idempotency_key=f"notify:failed:{key}")

    # ---------------------------------------------------------------- control

    def control(self, feature_id: str, kind: str, *, actor: str) -> None:
        if kind not in CONTROL_KINDS:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown control {kind}.")
        with self._store() as store, store.transaction() as connection:
            connection.execute("INSERT INTO automation_event(event_id,workspace_id,feature_id,kind,payload,created_at) VALUES(?,?,?,?,?,?)",
                               (str(uuid.uuid4()), self.workspace.workspace_id, feature_id, kind, json.dumps({"actor": actor}), utc_now()))

    def feature_control(self, feature_id: str) -> str:
        with self._store() as store:
            row = store.read().execute(
                f"SELECT kind FROM automation_event WHERE workspace_id=? AND feature_id=? AND kind IN {CONTROL_KINDS!r} "
                "ORDER BY seq DESC LIMIT 1", (self.workspace.workspace_id, feature_id)).fetchone()
        return {"FEATURE_PAUSED": "PAUSED", "FEATURE_STOPPED": "STOPPED"}.get(row["kind"] if row else "", "ACTIVE")

    # ---------------------------------------------------------------- one pass

    def tick(self) -> dict[str, Any]:
        from dridh.automation.qualification import usable
        from dridh.automation.settings import post_approval
        from dridh.coordinator.lifecycle import FeatureLifecycle

        if not post_approval(self.workspace):
            return {"mode": "manual", "actions": [], "note": "workflow.automation.mode is manual; the supervisor does nothing."}
        qualified, why = usable(self.workspace)
        if not qualified:
            from dridh.notifications.inbox import notify

            notify(self.workspace, feature_id=None, severity="ACTION_REQUIRED", kind="QUALIFICATION_REQUIRED",
                   title="post_approval is waiting for qualification", message=why, idempotency_key=f"notify:qualification:{why[:80]}")
            return {"mode": "post_approval", "actions": [], "blocked": why}
        if not self.acquire_leadership():
            return {"mode": "post_approval", "actions": [], "blocked": "Another supervisor drives this workspace."}
        recovered = self.recover()
        lifecycle = FeatureLifecycle(self.workspace)
        actions: list[dict[str, Any]] = []
        for feature in lifecycle.list_features():
            if feature.get("status") != "ACTIVE" or self.feature_control(feature["id"]) != "ACTIVE":
                continue
            try:
                actions.extend(self._advance(lifecycle, feature))
            except DridhError as exc:
                actions.append({"feature": feature["slug"], "error": exc.message})
        return {"mode": "post_approval", "recovered": recovered, "actions": actions}

    def _advance(self, lifecycle: Any, feature: dict[str, Any]) -> list[dict[str, Any]]:
        from dridh.automation import lot_release, plan_readiness
        from dridh.executor.controller import ExecutionController
        from dridh.notifications.inbox import notify
        from dridh.planner.service import PlannerService

        actions: list[dict[str, Any]] = []
        synced = lifecycle.sync(feature["slug"], actor="system:DRIDH-AUTO")
        status = synced["status"]
        stage, sessions = status["feature"]["stage"], status["sessions"]
        if synced.get("moves"):
            actions.append({"feature": feature["slug"], "action": "lifecycle", "moves": synced["moves"]})
        if stage == "TECHNICAL_DISCOVERY" and not sessions.get("designer_session_id"):
            notify(self.workspace, feature_id=feature["id"], severity="ACTION_REQUIRED", kind="DESIGN_DISCOVERY_READY",
                   title="Technical design can start", message=f"The Use Cases of {feature['name']} are approved. Continue in OpenCode: "
                   "the Coordinator starts the Technical Designer and asks only what the code and approved use cases cannot answer.",
                   idempotency_key=f"notify:design-ready:{feature['id']}")
            return actions
        planner = PlannerService(self.workspace)
        if stage in ("PLANNING", "PLAN_VALIDATION") and sessions.get("designer_session_id"):
            session = sessions.get("planner_session_id")
            if not session:
                job = self.run_job("PLANNER_START", feature["id"], f"planner-start:{feature['id']}:{sessions['designer_session_id']}",
                                   lambda: planner.start(sessions["designer_session_id"]))
                session = (job.get("result") or {}).get("session_id")
                if session:
                    lifecycle.bind_session(feature["slug"], "planner_session_id", session, actor="system:DRIDH-AUTO")
                actions.append({"feature": feature["slug"], "action": "planner_start", "status": job.get("status")})
            if session:
                job = self.run_job("PLANNER_GENERATE", feature["id"], f"planner-generate:{session}", lambda: planner.generate(session),
                                   lease_seconds=self._stage_seconds())
                actions.append({"feature": feature["slug"], "action": "planner_generate", "status": job.get("status")})
                if job.get("status") == "SUCCEEDED" or planner._load(session).get("status") == "GENERATED":  # noqa: SLF001
                    digest = planner.plan_definition_digest(session)
                    job = self.run_job("PLAN_READINESS", feature["id"], f"plan-readiness:{session}:{digest}",
                                       lambda: plan_readiness.evaluate(self.workspace, feature_id=feature["id"], planner_session_id=session))
                    actions.append({"feature": feature["slug"], "action": "plan_readiness",
                                    "decision": (job.get("result") or {}).get("decision_type"), "status": job.get("status")})
                    lifecycle.sync(feature["slug"], actor="system:DRIDH-AUTO")
        if stage in ("PLAN_VALIDATION", "EXECUTION") and sessions.get("planner_session_id"):
            session = sessions["planner_session_id"]
            controller = ExecutionController(self.workspace)
            gate = planner.gate(session)
            if gate.get("unlocked") and gate.get("system_decision_id"):
                started = self.run_job("RUN_START", feature["id"], f"run-start-job:{gate['system_decision_id']}",
                                       lambda: controller.start_by_system(feature["slug"], system_decision_id=gate["system_decision_id"]))
                run = started.get("result") or self._latest_run(feature["id"])
                if run:
                    actions.extend(self._drive(controller, feature, run["id"], lot_release))
        return actions

    def _latest_run(self, feature_id: str) -> dict[str, Any] | None:
        with self._store() as store:
            row = store.read().execute("SELECT * FROM execution_run WHERE workspace_id=? AND feature_id=? ORDER BY created_at DESC LIMIT 1",
                                       (self.workspace.workspace_id, feature_id)).fetchone()
        return dict(row) if row else None

    def _stage_seconds(self) -> int:
        from dridh.automation.settings import automation_config

        return automation_config(self.workspace).budgets.max_stage_duration_minutes * 60

    def _drive(self, controller: Any, feature: dict[str, Any], run_id: str, lot_release: Any) -> list[dict[str, Any]]:
        from dridh.automation.settings import automation_config
        from dridh.notifications.inbox import notify

        actions: list[dict[str, Any]] = []
        run = controller.status(run_id)["run"]
        from dridh.automation.budget import exceeded

        budgets = automation_config(self.workspace).budgets
        budget = budgets.max_run_duration_minutes
        started = datetime.fromisoformat(run["created_at"])
        reason = None
        if run["status"] == "RUNNING":
            if _now() - started > timedelta(minutes=budget):
                reason = f"time budget of {budget} minutes exhausted"
            else:
                reason = exceeded(self.workspace.project_root, run["created_at"], max_tokens=budgets.max_total_tokens,
                                  max_cost_usd=budgets.max_model_cost_usd)
        if reason:
            controller._set_run(run_id, "PAUSED", f"Run {reason}.", "system:DRIDH-AUTO")  # noqa: SLF001
            notify(self.workspace, feature_id=feature["id"], severity="ACTION_REQUIRED", kind="BUDGET_EXHAUSTED",
                   title="A run hit its budget", message=f"Run {run_id[:8]} was paused: {reason}.",
                   idempotency_key=f"notify:budget:{run_id}")
            return [{"feature": feature["slug"], "action": "budget_pause", "run": run_id, "reason": reason}]
        if run["status"] == "RUNNING":
            try:
                asyncio.run(asyncio.wait_for(controller.drive(run_id), timeout=self._stage_seconds()))
            except TimeoutError:
                actions.append({"feature": feature["slug"], "action": "drive_timeout", "run": run_id})
            actions.append({"feature": feature["slug"], "action": "drive", "run": run_id})
        for lot in controller.status(run_id)["lots"]:
            if lot["status"] == "AWAITING_REVIEW":
                job = self.run_job("LOT_RELEASE", feature["id"], f"lot-evaluate:{lot['id']}",
                                   lambda lot=lot: lot_release.evaluate(self.workspace, feature_id=feature["id"], run_id=run_id, lot_id=lot["id"]))
                actions.append({"feature": feature["slug"], "action": "lot_release", "lot": lot["ordinal"],
                                "decision": (job.get("result") or {}).get("decision_type"), "status": job.get("status")})
        return actions

    def run_forever(self, *, poll_seconds: float = 30.0, max_ticks: int | None = None) -> None:
        """Foreground loop (also what the background service runs). Ctrl-C stops it cleanly."""
        ticks = 0
        try:
            while max_ticks is None or ticks < max_ticks:
                self.tick()
                ticks += 1
                if max_ticks is not None and ticks >= max_ticks:
                    break
                time.sleep(poll_seconds)
        except KeyboardInterrupt:
            pass
        finally:
            self.release_leadership()

    def status(self) -> dict[str, Any]:
        from dridh.automation.qualification import usable
        from dridh.automation.settings import automation_config

        config = automation_config(self.workspace)
        qualified, why = usable(self.workspace)
        with self._store() as store:
            connection = store.read()
            jobs = [dict(r) for r in connection.execute(
                "SELECT kind, feature_id, status, attempt, last_error, updated_at FROM automation_job WHERE workspace_id=? AND kind<>'SUPERVISOR' "
                "ORDER BY updated_at DESC LIMIT 30", (self.workspace.workspace_id,))]
            leader = connection.execute("SELECT lease_owner, lease_expires_at FROM automation_job WHERE workspace_id=? AND idempotency_key=?",
                                        (self.workspace.workspace_id, LEADER_KEY)).fetchone()
            decisions = [dict(r) for r in connection.execute(
                "SELECT decision_type, subject_kind, subject_id, outcome, created_at FROM system_decision WHERE workspace_id=? "
                "ORDER BY created_at DESC LIMIT 20", (self.workspace.workspace_id,))]
        return {"mode": config.mode, "qualified": qualified, "qualification": why,
                "leader": dict(leader) if leader else None, "jobs": jobs, "system_decisions": decisions}
