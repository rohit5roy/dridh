#!/usr/bin/env python3
"""Dridh's supervisor releases a lot on its own, end to end, with test doubles at the model and container boundaries.

`auto-release PROJECT` builds the first-pass scenario of the shipped pilot corpus into PROJECT (approved Use Cases and
Technical Design, post_approval mode), records a test-only qualification signed by an E2E fixture reviewer, then runs
the real supervisor until it records a DRIDH-AUTO lot release. Doubles, and only these:

* model calls: the E2E stub's deterministic Planner workers and a scripted Executor that writes owned files and tests;
* story tests: run on the host instead of a container (this machine may have no Docker), and no container cleanup;
* Jev: a passing checkpoint result.

Everything Dridh decides (plan readiness, run start, risk, lot release) runs for real. This is not qualification
evidence: the qualification it records is test-only, and the real one comes from `dridh automation pilot`.

Usage: automation_fixture.py auto-release PROJECT
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
E2E_REVIEWER = "E2E fixture (test-only qualification)"


def _planner_reply(agent: str, prompt: str) -> dict[str, Any]:
    from multi_repo_fixture import _stub

    stub = _stub()
    return (stub._planner_indexer(prompt) if agent == "dridh/workers/planner-indexer"
            else stub._planner_component(prompt) if agent == "dridh/workers/planner-component" else stub._planner_testing(prompt))


def _execute(prompt: str, worktree: Path, story_id: str) -> dict[str, Any]:
    allowed = re.search(r"You may create or change files only under: ([^\n]+)\.", prompt)
    owned = [p.strip() for p in (allowed.group(1).split(",") if allowed else []) if p.strip() and not p.strip().startswith(("tests", "test", "spec", "__tests__", "src/test"))]
    for path in owned[:1] or ["quote/story.py"]:
        target = worktree / (path if path.endswith(".py") else f"{path.rstrip('/')}/{story_id.lower().replace('-', '_')}.py")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f'"""{story_id}."""\n\nVALUE = 1\n')
    flows = re.findall(r"^- ((?:SF|AF|EF|BE|BR)-\d{2}\.\d+) \(", prompt, re.MULTILINE)
    names = [f"test_{flow.lower().replace('-', '_').replace('.', '_')}" for flow in flows] or ["test_story"]
    (worktree / "tests").mkdir(exist_ok=True)
    (worktree / "tests" / f"test_{re.sub('[^a-z0-9]', '_', story_id.lower())}.py").write_text(
        "import unittest\n\n\nclass T(unittest.TestCase):\n" + "".join(f"    def {n}(self):\n        self.assertEqual(2 + 2, 4)\n\n" for n in names))
    return {"status": "DONE", "summary": "ok", "files_changed": [], "flows": [{"id": flow, "status": "IMPLEMENTED"} for flow in flows]}


class _Doubles:
    """Patch the model, container and Jev boundaries for the duration of the run."""

    def __enter__(self) -> _Doubles:
        from dridh.executor import containers
        from dridh.executor.policy import run_test_command
        from dridh.integrations.opencode import OpenCodeRunner
        from dridh.jev import checkpoints

        def init(self: Any, *_: Any, **__: Any) -> None:  # no OpenCode executable is needed: every call is a double
            self.timeout = 60

        def run_sync(self: Any, *, agent: str, prompt: str, **_: Any) -> Any:
            return SimpleNamespace(text=json.dumps(_planner_reply(agent, prompt)), session_id="ses_autorelease0001")

        async def run(self: Any, **kwargs: Any) -> Any:
            if kwargs["agent"] == "dridh/reviewer":  # it finds nothing wrong
                return SimpleNamespace(text=json.dumps({"summary": "It does what the story asks.", "must_fix": [], "consider": []}), session_id="ses-reviewer")
            story_id = kwargs["title"].split()[-1]
            reply = _execute(kwargs["prompt"], Path(kwargs["worktree_path"]), story_id)
            return SimpleNamespace(text=json.dumps(reply), session_id=f"ses-{story_id}")

        async def docker_available() -> tuple[bool, str]:
            return True, "E2E double: tests run on the host"

        async def run_in_container(plan: Any, path: Path, *, timeout: float) -> dict[str, Any]:
            return {**await run_test_command(plan.command, path, timeout=timeout), "containers": {"mode": "e2e-host-double", "cleanup": {}}}

        async def cleanup_stale(*_: Any, **__: Any) -> None:  # nothing to clean: no container was started
            return None

        def run_checkpoint(*_: Any, **__: Any) -> dict[str, Any]:
            return {"status": "SUCCEEDED", "decision": "PROCEED", "readiness": 0.95, "threshold": 0.8, "used_fallback": False, "flagged": False}

        self._saved = [(OpenCodeRunner, "__init__", OpenCodeRunner.__init__),
                       (OpenCodeRunner, "run_sync", OpenCodeRunner.run_sync), (OpenCodeRunner, "run", OpenCodeRunner.run),
                       (containers, "docker_available", containers.docker_available),
                       (containers, "run_in_container", containers.run_in_container),
                       (containers, "cleanup_stale", containers.cleanup_stale),
                       (checkpoints, "run_checkpoint", checkpoints.run_checkpoint)]
        OpenCodeRunner.__init__, OpenCodeRunner.run_sync, OpenCodeRunner.run = init, run_sync, run  # type: ignore[method-assign]
        containers.docker_available, containers.run_in_container, containers.cleanup_stale = docker_available, run_in_container, cleanup_stale
        checkpoints.run_checkpoint = run_checkpoint
        return self

    def __exit__(self, *_: object) -> None:
        for owner, name, value in self._saved:
            setattr(owner, name, value)


def auto_release(project: Path, *, max_ticks: int = 12) -> dict[str, Any]:
    from dridh.automation import corpus
    from dridh.automation.qualification import import_report, sign_off
    from dridh.automation.supervisor import AutomationSupervisor
    from dridh.state.store import StateStore

    scenario = next(s for s in corpus.scenarios() if s["kind"] == "first_pass")
    info = corpus.build(scenario, project)
    report = {"test_only": True, "stopped": None, "scenarios": [{"kind": kind, "live_model_invoked": True} for kind in
                                                                ("first_pass", "repair_converges", "repeated_failure_escalates",
                                                                 "dependency_pause", "ownership_out_of_contract", "ownership_in_contract")],
              "metrics": {"false_releases": 0, "approval_boundary_violations": 0, "repair_convergence": 1.0, "unnecessary_escalation_rate": 0.0}}
    stored = import_report(info, report)
    sign_off(info, stored["id"], reviewer=E2E_REVIEWER)

    actions: list[Any] = []
    with _Doubles():
        supervisor = AutomationSupervisor(info)
        for _ in range(max_ticks):
            actions.append(supervisor.tick().get("actions"))
            with StateStore(info.state_db, info.workspace_id) as store:
                released = store.read().execute("SELECT COUNT(*) FROM system_decision WHERE decision_type='LOT_RELEASE'").fetchone()[0]
            if released:
                break
        supervisor.release_leadership()
    with StateStore(info.state_db, info.workspace_id) as store:
        connection = store.read()
        decisions = [dict(r) for r in connection.execute("SELECT decision_type, actor_name, outcome FROM system_decision ORDER BY created_at")]
        started = connection.execute("SELECT COUNT(*) FROM automation_event WHERE kind='EXECUTION_STARTED'").fetchone()[0]
    return {"project": str(info.project_root), "decisions": decisions, "run_started": started, "ticks": len(actions),
            "released": any(d["decision_type"] == "LOT_RELEASE" for d in decisions)}


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "auto-release":
        raise SystemExit(__doc__)
    result = auto_release(Path(argv[1]))
    print(json.dumps(result))
    return 0 if result["released"] else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
