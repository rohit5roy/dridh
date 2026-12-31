#!/usr/bin/env python3
"""A feature across two repositories, delivered to a local stand-in for GitHub, for the end-to-end tests.

`prepare` builds:
- the anchor (the project): Git, the approved use cases and a technical design whose Order Service (CMP-01) lives in
  the anchor and uses the Notification Service (CMP-02) of the `notifications` repository;
- the `notifications` repository, listed in dridh.yaml (optionally left missing, to be cloned from a panel);
- a bare repository per remote and `gh` (tests/e2e/fake_gh.py) on PATH, with `insteadOf` rules (in the environment,
  through GIT_CONFIG_*) sending https://github.com/acme/<name>.git to the bare repositories. The environment is saved
  in github-for-<project>/env.json for the processes that drive the panels.

`deliver` then runs the real Dridh services without a model: the planner (with the deterministic workers of the E2E
stub), its approval, execution with a scripted Executor, the checkpoint reviews, and delivery of every story to its own
repository. Each story's PR is open with green checks; merging is left to the test (`dridh deliver merge`).

`automation` switches the project to post_approval mode and records what Dridh would have asked a person for: a held
lot, an ownership request and a dependency change waiting for review (no supervisor runs; it is not qualified).

Usage: multi_repo_fixture.py prepare PROJECT [--design-review] [--missing] | deliver PROJECT | merged PROJECT | automation PROJECT
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from planner_test_helpers import DESIGNER_SESSION, seed_approved_baseline, tick_review  # noqa: E402

OWNER = "acme"
FEATURE = "Order intake"
SLUG = "order-intake"
TESTS = ["python3", "-m", "unittest", "discover", "-s", "tests"]


def _stub():  # the deterministic planner workers of the E2E model stub
    argv, sys.argv = sys.argv, ["stub_provider", "0", os.devnull, os.devnull]
    try:
        import stub_provider
    finally:
        sys.argv = argv
    return stub_provider


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


def github_dir(project: Path) -> Path:
    # Not "<project>-github": a sibling whose name starts with the project's is what `/cd <project>` completes to.
    return project.parent / f"github-for-{project.name}"


def url(name: str) -> str:
    return f"https://github.com/{OWNER}/{name}.git"


def environment(project: Path) -> dict[str, str]:
    """What a process needs to reach the stand-in GitHub: FAKE_GH_STATE, GIT_CONFIG_* and PATH (with `gh` first)."""
    return json.loads((github_dir(project) / "env.json").read_text())


def activate(project: Path) -> dict[str, str]:
    env = environment(project)
    os.environ.update(env)
    return env


def anchor_name(project: Path) -> str:
    from dridh.workspace.repositories import anchor_name as name

    return name(SimpleNamespace(project_root=project))


def prepare(project: Path, *, design_approved: bool = True, design_ticked: int = 0, diagrams: bool = False, missing: bool = False) -> dict[str, Any]:
    from dridh.config.dridh_yaml import load_config, save_config
    from dridh.workspace import repositories as repos

    project = project.resolve()
    project.mkdir(parents=True, exist_ok=True)
    anchor = anchor_name(project)
    hub = github_dir(project)
    (hub / "bin").mkdir(parents=True, exist_ok=True)
    bare = {anchor: hub / f"{anchor}.git", "notifications": hub / "notifications.git"}
    gh = hub / "bin" / "gh"
    gh.write_text(f"#!/bin/sh\nexec {sys.executable} {HERE / 'fake_gh.py'} \"$@\"\n")
    gh.chmod(0o755)
    (hub / "state.json").write_text(json.dumps({"repos": {f"{OWNER}/{name}": str(path) for name, path in bare.items()}, "prs": {}}))
    env = {"FAKE_GH_STATE": str(hub / "state.json"), "PATH": f"{hub / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}",
           "GIT_CONFIG_COUNT": str(len(bare))}
    for index, (name, path) in enumerate(bare.items()):
        env[f"GIT_CONFIG_KEY_{index}"] = f"url.{path}.insteadOf"
        env[f"GIT_CONFIG_VALUE_{index}"] = url(name)
    (hub / "env.json").write_text(json.dumps(env, indent=2))
    activate(project)

    info, _ = seed_approved_baseline(project, feature=FEATURE, design_approved=design_approved, design_ticked=design_ticked, diagrams=diagrams,
                                     component_lines={"CMP-01": [f"- Repository: {anchor}",
                                                                 "- Uses across repositories: CMP-02 (notifications): order confirmation events"],
                                                      "CMP-02": ["- Repository: notifications"]})
    # The anchor: only .gitignore is committed first; the documents reach GitHub in Dridh's documents PR.
    (project / ".gitignore").write_text(".*\n!.gitignore\n__pycache__/\n")
    for args in (["init", "-q", "-b", "main"], ["config", "user.email", "e2e@example.com"], ["config", "user.name", "e2e"],
                 ["add", ".gitignore"], ["commit", "-q", "-m", "base"]):
        git(project, *args)
    for path in bare.values():
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(path)], check=True)
    git(project, "remote", "add", "origin", url(anchor))
    git(project, "push", "-q", "origin", "main")
    # notifications: its own history, cloned from "GitHub" into a folder next to the anchor
    seed = hub / "notifications-seed"
    seed.mkdir(exist_ok=True)
    (seed / ".gitignore").write_text("__pycache__/\n")
    (seed / "README.md").write_text("Notification service\n")
    for args in (["init", "-q", "-b", "main"], ["-c", "user.name=e2e", "-c", "user.email=e2e@example.com", "add", "-A"],
                 ["-c", "user.name=e2e", "-c", "user.email=e2e@example.com", "commit", "-q", "-m", "base"]):
        git(seed, *args)
    git(seed, "push", "-q", str(bare["notifications"]), "main")
    folder = project.parent / f"notifications-for-{project.name}"
    subprocess.run(["git", "clone", "-q", url("notifications"), str(folder)], check=True)
    repos.add(info, "notifications", str(folder))

    path = info.root / "dridh.yaml"
    config = load_config(path)
    config = config.model_copy(update={
        "execution": config.execution.model_copy(update={"test_command": TESTS, "containers": config.execution.containers.model_copy(update={"mode": "off"})}),
        "delivery": config.delivery.model_copy(update={"enabled": True, "merge": True, "poll_seconds": 0.2, "checks_timeout_seconds": 30}),
        "repositories": [item.model_copy(update={"test_command": TESTS}) for item in config.repositories],
    })
    save_config(path, config)
    if missing:  # a computer without the repository: a panel clones it
        shutil.rmtree(folder)
    return {"project": str(project), "anchor": anchor, "notifications": str(folder), "github": str(hub), "missing": missing}


class _PlannerWorkers:
    def run_sync(self, *, agent: str, prompt: str, **_: object):
        stub = _stub()
        reply = (stub._planner_indexer(prompt) if agent == "dridh/workers/planner-indexer"
                 else stub._planner_component(prompt) if agent == "dridh/workers/planner-component" else stub._planner_testing(prompt))
        return SimpleNamespace(text=json.dumps(reply), session_id="ses_multirepo0001")


class _Executor:
    """Writes each story's files and one passing test per approved flow in the story's worktree, and reports them."""

    def __init__(self, stories: dict[str, dict[str, Any]]) -> None:
        self.stories = stories

    async def run(self, **kwargs: Any) -> Any:
        if kwargs["agent"] == "dridh/reviewer":  # it finds nothing wrong
            return SimpleNamespace(text=json.dumps({"summary": "It does what the story asks.", "must_fix": [], "consider": []}), session_id="ses-reviewer")
        story_id = kwargs["title"].split()[-1]
        root = Path(kwargs["worktree_path"])
        for owned in self.stories[story_id]["file_ownership"]:
            target = root / owned
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(f"# {story_id}\nVALUE = 1\n")
        flows = re.findall(r"^- ((?:SF|AF|EF|BE|BR)-\d{2}\.\d+) \(", kwargs["prompt"], re.MULTILINE)
        names = [f"test_{flow.lower().replace('-', '_').replace('.', '_')}" for flow in flows] or ["test_ok"]
        (root / "tests").mkdir(exist_ok=True)
        (root / "tests" / f"test_{re.sub('[^a-z0-9]', '_', story_id.lower())}.py").write_text(
            "import unittest\n\n\nclass T(unittest.TestCase):\n" + "".join(f"    def {n}(self):\n        self.assertTrue(True)\n\n" for n in names))
        reply = {"status": "DONE", "summary": "ok", "files_changed": [], "flows": [{"id": flow, "status": "IMPLEMENTED"} for flow in flows]}
        return SimpleNamespace(text=json.dumps(reply), session_id=f"ses-{story_id}")


class _Indexer:  # full-text only: the E2E machines need no search model
    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace

    def index(self, *, root: Path, repository: str = ".") -> dict[str, Any]:
        from dridh.code_reacher.indexer import CodeIndexer

        return CodeIndexer(self.workspace).index(root=root, embed=False, repository=repository)


def deliver(project: Path) -> dict[str, Any]:
    from dridh.config.dridh_yaml import load_config
    from dridh.delivery.engine import DeliveryEngine
    from dridh.executor.controller import ExecutionController
    from dridh.executor.story_runner import StoryRunner
    from dridh.planner.service import PlannerService
    from dridh.workspace.layout import open_workspace
    from dridh.workspace.repositories import repositories

    project = project.resolve()
    activate(project)
    info = open_workspace(project)
    for repository in repositories(info):  # a person's Git identity, which a fresh test HOME lacks
        for key, value in (("user.name", "e2e"), ("user.email", "e2e@example.com")):
            if subprocess.run(["git", "config", key], cwd=repository.root, capture_output=True, check=False).returncode != 0:
                git(repository.root, "config", key, value)
    planner = PlannerService(info, runner=_PlannerWorkers())
    session = planner.start(DESIGNER_SESSION, model="m")["session_id"]
    generated = planner.generate(session, model="m")
    if generated["status"] != "GENERATED":
        raise RuntimeError(f"the plan was not generated: {generated.get('last_error')}")
    tick_review(info, planner.open_review(session)["review_id"])
    planner.approve(session, reviewer="E2E Reviewer", confirmation=planner.approval_challenge(session)["confirmation"])
    from dridh.coordinator.lifecycle import FeatureLifecycle

    FeatureLifecycle(info).sync(SLUG, actor="e2e")
    stories = {item["story_id"]: item for item in planner.execution_stories(session)}

    config = load_config(info.root / "dridh.yaml")
    controller = ExecutionController(info, planner=planner, story_runner=StoryRunner(info, _Executor(stories), config.execution), settings=config.execution)
    run = controller.start(SLUG, confirmed_by="E2E Reviewer", confirmation=controller.challenge(SLUG)["confirmation"])
    result = asyncio.run(controller.drive(run["id"]))
    for _ in range(40):
        if result["run"]["status"] == "RUNNING":
            result = asyncio.run(controller.drive(run["id"]))
            continue
        waiting = [lot for lot in result["lots"] if lot["status"] == "AWAITING_REVIEW"]
        if result["run"]["status"] != "PAUSED" or not waiting:
            break
        for lot in waiting:
            check = controller.review_challenge(run["id"], lot["ordinal"], "approved")
            controller.review_lot(run["id"], lot["ordinal"], verdict="approved", reviewer="E2E Reviewer", notes="", confirmation=check["confirmation"])
        if controller.status(run["id"])["run"]["status"] == "PAUSED":
            controller.resume(run["id"], actor="e2e")
        result = controller.status(run["id"])
    statuses = {item["story_id"]: item["status"] for item in planner.execution_stories(session)}
    if set(statuses.values()) != {"COMPLETED"}:
        raise RuntimeError(f"execution did not complete: {statuses}")

    engine = DeliveryEngine(info, config=config.delivery, execution=config.execution, planner=planner, indexer=_Indexer(info))
    delivered = {}
    for story_id in stories:  # plan order: providers first
        outcome = engine.deliver_story(run["id"], story_id, sleep=lambda seconds: None)
        if not (outcome.get("integration") or {}).get("unlocked"):
            raise RuntimeError(f"{story_id} was not delivered: {outcome}")
        delivered[story_id] = {"repository": stories[story_id].get("repository"), "pr": outcome["pr"]["number"]}
    waiting = [item for item in engine.merge_order(run["id"]) if not item["merged"]]
    return {"run_id": run["id"], "stories": delivered, "to_merge": len(waiting), "phrase": f"MERGE {run['id'][:8]} {len(waiting)}",
            "order": [f"{item['repository']}:{item['story_id']}" for item in waiting]}


def merged(project: Path) -> dict[str, Any]:
    """What reached each repository's main branch on the stand-in GitHub, and the merges in the order they happened."""
    project = project.resolve()
    hub = github_dir(project)
    state = json.loads((hub / "state.json").read_text())
    trees = {}
    for name, bare in state["repos"].items():
        files = subprocess.run(["git", "--git-dir", bare, "ls-tree", "-r", "--name-only", "main"], capture_output=True, text=True, check=True).stdout.split()
        trees[name.split("/")[1]] = files
    return {"merges": state.get("merged", []), "main": trees}


def automation(project: Path) -> dict[str, Any]:
    from dridh.automation import dependencies
    from dridh.notifications.inbox import notify
    from dridh.workspace.layout import open_workspace

    workspace = open_workspace(project)
    config = workspace.root / "dridh.yaml"
    config.write_text(config.read_text(encoding="utf-8")
                      + "\nexecution:\n  containers:\n    mode: docker\nworkflow:\n  automation:\n    mode: post_approval\n", encoding="utf-8")
    notify(workspace, feature_id=None, severity="WARNING", kind="AUTOMATION_HOLD", title="Lot 2 is held for your review",
           message="ST-004 changes the database schema (risk rule SCHEMA_MIGRATION), so it is not released automatically.",
           idempotency_key="e2e-hold", deliver=False)
    notify(workspace, feature_id=None, severity="ACTION_REQUIRED", kind="OWNERSHIP_REQUEST",
           title="ST-005 asks to change files outside its ownership",
           message="ST-005 needs src/orders/api/routes.py: the cancel endpoint must be registered with the router.",
           idempotency_key="e2e-ownership", deliver=False)
    dependencies.request(workspace, feature_id=None, run_id="7f3c2a91-e2e", story_id="ST-003",
                         paths=["package.json", "package-lock.json"], diff='+    "nodemailer": "6.9.14"\n')
    return {"mode": "post_approval", "notifications": 3}


def main(argv: list[str]) -> int:
    command, project = argv[0], Path(argv[1])
    if command == "prepare":
        result = prepare(project, design_approved="--design-review" not in argv, design_ticked=1 if "--design-review" in argv else 0,
                         diagrams="--diagrams" in argv, missing="--missing" in argv)
    elif command == "deliver":
        result = deliver(project)
    elif command == "merged":
        result = merged(project)
    elif command == "automation":
        result = automation(project)
    else:
        raise SystemExit(__doc__)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
