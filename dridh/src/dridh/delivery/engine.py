"""The delivery engine.

For each reviewed story: push its branch and open a PR on a deterministic base, evaluate the required checks for
that exact head SHA, integrate the story into ``dridh/integration/<feature>`` locally, verify it, push that branch
with a guarded fast-forward (never forced), index the integrated revision and only then record
``DEPENDENTS_UNLOCKED`` in one transaction. Remote approval and merge are never prerequisites; ``REMOTE_MERGED``
is only observed.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

from dridh.code_reacher.indexer import CodeIndexer
from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.config.dridh_yaml import DeliveryConfig, ExecutionConfig
from dridh.delivery.github import GhCli, GitHubAdapter, parse_remote
from dridh.delivery.policy import FAILING, evaluate_checks, select_base
from dridh.executor.policy import detect_test_command, run_test_command
from dridh.executor.story_runner import story_branch
from dridh.planner.service import PlannerService
from dridh.state.documents import DocumentRepository, content_hash
from dridh.state.execution import ExecutionRepository
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore, utc_now
from dridh.workspace.documents_layout import feature_layout
from dridh.workspace.layout import WorkspaceInfo
from dridh.workspace.repositories import Repository, anchor_name, worktree_root
from dridh.workspace.repositories import get as get_repository
from dridh.workspace.worktree import WorktreeManager

ACTOR = "delivery"
ELIGIBLE_STATUSES = ("IN_REVIEW", "COMPLETED")


def feature_gate_status(result: dict[str, Any]) -> str:
    """FAIL only for a blocking finding; warnings (and Jev's advice) are PASS with their evidence. The gate status is
    PENDING, PASS, FAIL or BLOCKED only: a warning holds automatic release, it does not block a person."""
    return "FAIL" if result.get("blocking") else "PASS"


class DeliveryEngine:
    """Delivery for one repository. The engine for the project (the anchor) also routes each story to the engine of
    the repository it belongs to, so callers use one engine whatever the number of repositories."""

    def __init__(self, workspace: WorkspaceInfo, *, config: DeliveryConfig, execution: ExecutionConfig | None = None,
                 planner: PlannerService | None = None, adapter: GitHubAdapter | None = None, indexer: Any = None,
                 repository: Repository | None = None, adapters: dict[str, GitHubAdapter] | None = None,
                 anchor: DeliveryEngine | None = None) -> None:
        self.workspace = workspace
        self.execution = execution or ExecutionConfig()
        self.planner = planner or PlannerService(workspace)
        self._adapter, self._indexer, self._adapters = adapter, indexer, adapters or {}
        self.repository = repository  # None: the anchor
        self._anchor, self._engines = anchor or self, {}
        if repository is None:
            self.config, self.root, self.index_key = config, workspace.project_root, "."
            self.worktrees = WorktreeManager(self.root)
        else:  # another listed repository: its own remote, target branch, folder and index
            self.config = config.model_copy(update={"remote": repository.remote, "target_branch": repository.base_branch})
            self.root, self.index_key = repository.root, repository.name
            self.worktrees = WorktreeManager(self.root, worktree_root(workspace, repository))
            if repository.test_command:
                self.execution = self.execution.model_copy(update={"test_command": list(repository.test_command)})

    # ------------------------------------------------------- repositories

    def _is_mine(self, name: str | None) -> bool:
        if self.repository is None:
            return name is None or name == anchor_name(self.workspace)
        return name == self.repository.name

    def for_repository(self, name: str | None) -> DeliveryEngine:
        """The engine of the named repository (``None`` or the anchor's name: the anchor's engine)."""
        anchor = self._anchor
        if anchor._is_mine(name):
            return anchor
        assert name is not None
        if name not in anchor._engines:
            anchor._engines[name] = DeliveryEngine(
                self.workspace, config=anchor.config, execution=anchor.execution, planner=anchor.planner,
                adapter=anchor._adapters.get(name), indexer=anchor._indexer, repository=get_repository(self.workspace, name),
                anchor=anchor)
        return anchor._engines[name]

    def _story_repository(self, story_id: str, run_id: str | None = None) -> str | None:
        """The repository a story belongs to: from the plan when the run is known, else from its PR record."""
        if run_id is not None:
            with self._store() as store:
                run = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)
            for story in self.planner.execution_stories(run["planner_session_id"]):
                if story["story_id"] == story_id:
                    return story.get("repository")
        with self._store() as store:
            row = store.read().execute("SELECT evidence_json FROM story_gate WHERE workspace_id=? AND story_id=? AND gate='PR_CREATED'",
                                       (self.workspace.workspace_id, story_id)).fetchone()
        return json.loads(row["evidence_json"]).get("repository") if row else None

    def _route(self, story_id: str, run_id: str | None = None) -> DeliveryEngine:
        return self.for_repository(self._story_repository(story_id, run_id))

    # ------------------------------------------------------------ plumbing

    def _git(self, *args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess[str]:
        done = subprocess.run(["git", *args], cwd=cwd or self.root, capture_output=True, text=True, check=False, timeout=300)
        if check and done.returncode != 0:
            raise DridhError(ErrorCode.PROCESS_EXECUTION_FAILED, f"git {args[0]} failed.", details=(str(redact(done.stderr.strip()))[:300],))
        return done

    def _store(self) -> StateStore:
        return StateStore(self.workspace.state_db, self.workspace.workspace_id)

    def adapter(self) -> GitHubAdapter:
        if self._adapter is None:
            # The URL as configured, not as `insteadOf` rewrites it for transport (a mirror, ssh for https): it names
            # the GitHub repository.
            configured = self._git("config", "--get", f"remote.{self.config.remote}.url", check=False).stdout
            owner, repo = parse_remote(configured or self._git("remote", "get-url", self.config.remote).stdout)
            self._adapter = GhCli(owner, repo)
        return self._adapter

    def _gate(self, story_id: str, gate: str, status: str, evidence: dict[str, Any], sha: str | None = None) -> None:
        with self._store() as store, store.transaction() as connection:
            ExecutionRepository(connection, self.workspace.workspace_id).record_gate(
                gate_id=str(uuid.uuid4()), story_id=story_id, gate=gate, status=status, evidence=evidence, revision_sha=sha)

    def gates(self, story_id: str) -> dict[str, dict[str, Any]]:
        with self._store() as store:
            rows = store.read().execute("SELECT gate,status,revision_sha,evidence_json FROM story_gate WHERE workspace_id=? AND story_id=?",
                                        (self.workspace.workspace_id, story_id)).fetchall()
        return {r["gate"]: {"status": r["status"], "sha": r["revision_sha"]} for r in rows}

    def _run_and_story(self, run_id: str, story_id: str) -> tuple[dict[str, Any], dict[str, Any], dict[str, dict[str, Any]], str]:
        with self._store() as store:
            repo = RunRepository(store.read(), self.workspace.workspace_id)
            run = repo.get_run(run_id)
            commit = repo.passing_commit(run_id, story_id)
            feature = store.read().execute("SELECT slug FROM feature WHERE id=?", (run["feature_id"],)).fetchone()["slug"]
        everything = {s["story_id"]: s for s in self.planner.execution_stories(run["planner_session_id"])}
        # This repository's stories, each with only its dependencies in this repository: a dependency in another
        # repository (a contract it uses) is ordered by the plan but is never part of this repository's branches.
        stories = {sid: {**s, "dependencies": [d for d in s["dependencies"] if self._is_mine(everything[d].get("repository"))]}
                   for sid, s in everything.items() if self._is_mine(s.get("repository"))}
        if story_id not in stories:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown story '{story_id}'" + (" in this repository." if story_id in everything else "."))
        if stories[story_id]["status"] not in ELIGIBLE_STATUSES or not commit:
            raise DridhError(ErrorCode.INVALID_TRANSITION, f"{story_id} has not passed its tests and review yet.")
        return run, stories[story_id], stories, feature

    def integration_branch(self, feature: str) -> str:
        return f"dridh/integration/{feature}"

    # ------------------------------------------------------------- PR step

    def _transitive(self, story_id: str, stories: dict[str, dict[str, Any]]) -> set[str]:
        found: set[str] = set()
        todo = list(stories[story_id]["dependencies"])
        while todo:
            item = todo.pop()
            if item not in found:
                found.add(item)
                todo.extend(stories[item]["dependencies"])
        return found

    def _remote_has(self, branch: str) -> bool:
        return bool(self._git("ls-remote", "--heads", self.config.remote, branch, check=False).stdout.strip())

    def create_pr(self, run_id: str, story_id: str) -> dict[str, Any]:
        if (engine := self._route(story_id, run_id)) is not self:
            return engine.create_pr(run_id, story_id)
        run, story, stories, feature = self._run_and_story(run_id, story_id)
        branch = story_branch(run_id, story_id)
        head = self._git("rev-parse", branch).stdout.strip()
        with self._store() as store:
            existing = store.read().execute("SELECT * FROM pull_request WHERE workspace_id=? AND story_id=? ORDER BY created_at DESC LIMIT 1",
                                            (self.workspace.workspace_id, story_id)).fetchone()
            commits = {dep: RunRepository(store.read(), self.workspace.workspace_id).passing_commit(run_id, dep) for dep in self._transitive(story_id, stories)}
        if existing is not None and existing["head_sha"] == head and existing["state"] == "OPEN":
            return {"created": False, "story_id": story_id, "number": existing["number"], "url": existing["url"], "base": existing["base_ref"]}
        integration = self.integration_branch(feature)

        def ancestry(ref: str, needed: set[str]) -> bool:
            return all(commits.get(dep) and self._git("merge-base", "--is-ancestor", commits[dep], f"{self.config.remote}/{ref}", check=False).returncode == 0
                       for dep in needed)

        self._git("fetch", self.config.remote, check=False)
        chosen = select_base(direct=story["dependencies"], transitive=self._transitive(story_id, stories), target=self.config.target_branch,
                             integration_branch=integration,
                             predecessor_branch=lambda dep: story_branch(run_id, dep) if self._remote_has(story_branch(run_id, dep)) else None,
                             contains_ancestry=ancestry)
        base = chosen["base"]
        if not self._remote_has(base):
            raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, f"The PR base '{base}' is not on {self.config.remote}; integrate the predecessors first.",
                             details=(chosen["rule"],))
        needed = {dep: commits.get(dep) for dep in self._transitive(story_id, stories)}
        remote_base = f"{self.config.remote}/{base}"
        for dep, commit in needed.items():  # the base must hold every predecessor, and so must the story itself
            if not commit or any(self._git("merge-base", "--is-ancestor", commit, ref, check=False).returncode != 0 for ref in (remote_base, head)):
                raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"The PR base '{base}' or the story branch does not contain predecessor {dep}; reconcile before opening a PR.")
        if self._git("merge-base", remote_base, head, check=False).returncode != 0:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"The PR base '{base}' shares no history with the story branch.")
        self._git("push", self.config.remote, f"{branch}:{branch}")  # never forced
        title = f"{story_id}: {story['title']}"[:200]
        created = self.adapter().create_pr(title=title, body=self._body(story, stories, branch, run["feature_id"]), head=branch, base=base)
        with self._store() as store, store.transaction() as connection:
            ExecutionRepository(connection, self.workspace.workspace_id).record_pull_request(
                pr_id=f"pr-{run_id[:8]}-{story_id.lower()}", title=title, head_ref=branch, head_sha=head, base_ref=base, story_id=story_id,
                number=created["number"], url=created["url"], base_sha=created.get("base_sha"))
        self._gate(story_id, "PR_CREATED", "PASS", {"number": created["number"], "url": created["url"], "base": base, "rule": chosen["rule"],
                                                    **({"repository": self.index_key} if self.repository else {})}, head)
        return {"created": True, "story_id": story_id, "number": created["number"], "url": created["url"], "base": base, "rule": chosen["rule"]}

    def _documents_link(self, feature_id: str) -> str:
        """For a PR in another repository: where the feature's design documents are, in the anchor."""
        if self.repository is None:
            return ""
        with self._store() as store:
            folder = feature_layout(store.read(), self.workspace.workspace_id, feature_id).folder
        anchor = get_repository(self.workspace, None)
        where = f"`{folder}/`" if folder else "the feature's documents"
        return (f"\n\n### Design documents\nIn the anchor repository `{anchor.name}`" + (f" ({anchor.url})" if anchor.url else "")
                + f", {where} on `{anchor.base_branch}`; they arrive there in Dridh's documents pull request, merged last.")

    def _body(self, story: dict[str, Any], stories: dict[str, dict[str, Any]], branch: str, feature_id: str | None = None) -> str:
        def lines(items: list[str]) -> str:
            return "\n".join(f"- {item}" for item in items) or "- (none)"

        deps = [f"{dep} ({stories[dep]['title']})" for dep in story["dependencies"]]
        return (f"## {story['story_id']}: {story['title']}\n\nComponent: {story['component_id']}\n"
                f"Use cases: {', '.join(story['use_case_ids']) or 'none'}\n\n### Depends on\n{lines(deps)}\n\n"
                f"### Acceptance criteria\n{lines(story['acceptance_criteria'])}\n\n### Definition of done\n{lines(story['definition_of_done'])}\n\n"
                f"### Test evidence\nThe story's tests passed locally before this PR was opened (gate `TESTS_PASSED`).\n\n"
                f"Branch: `{branch}`. Opened by Dridh; merging is a human decision."
                + (self._documents_link(feature_id) if feature_id else ""))

    # ---------------------------------------------------------- check step

    def refresh_checks(self, story_id: str) -> dict[str, Any]:
        """Evaluate the required checks for the PR's recorded head SHA, and invalidate if the head moved."""
        if (engine := self._route(story_id)) is not self:
            return engine.refresh_checks(story_id)
        with self._store() as store:
            pr = store.read().execute("SELECT * FROM pull_request WHERE workspace_id=? AND story_id=? ORDER BY created_at DESC LIMIT 1",
                                      (self.workspace.workspace_id, story_id)).fetchone()
        if pr is None:
            raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, f"{story_id} has no pull request.")
        view = self.adapter().pr_view(int(pr["number"]))
        sha = pr["head_sha"]
        if view["head_sha"] != sha and self._behind(view["head_sha"], sha):
            # GitHub moves a PR's head a few seconds after a push: the head it reports is an ancestor of the commit
            # Dridh pushed (found live after a CI repair). Not a moved head; wait for GitHub to catch up.
            return {"story_id": story_id, "state": "PENDING", "head_sha": sha, "failures": [],
                    "reasons": [f"GitHub still reports {view['head_sha'][:10]} as the PR head; waiting for it to show {sha[:10]}."]}
        if view["head_sha"] != sha:
            for gate in ("GHA_PASSED", "DEPENDENTS_UNLOCKED"):
                if self.gates(story_id).get(gate, {}).get("status") == "PASS":
                    self._gate(story_id, gate, "FAIL", {"reason": "The PR head SHA changed after it was evaluated.", "recorded": sha, "current": view["head_sha"]}, view["head_sha"])
            return {"story_id": story_id, "state": "STALE", "reasons": [f"The PR head moved from {sha[:10]} to {view['head_sha'][:10]}; push is not a Dridh action, so reconcile the branch."]}
        runs = self.adapter().check_runs(sha)
        with self._store() as store, store.transaction() as connection:
            repo = ExecutionRepository(connection, self.workspace.workspace_id)
            for check in runs:
                repo.record_check(check_id=f"{pr['id']}:{check.get('run_id') or check['name']}:{check['name']}", pr_id=pr["id"], name=check["name"],
                                  head_sha=sha, status=check["status"], conclusion=check.get("conclusion"), run_id=check.get("run_id"),
                                  url=check.get("url"), started_at=check.get("started_at"), completed_at=check.get("completed_at"))
        result = evaluate_checks(runs, required=self.config.required_checks, optional=self.config.optional_checks)
        failures = [{"name": c["name"], "conclusion": c.get("conclusion"), "url": c.get("url"), "summary": c.get("summary", "")}
                    for c in runs if c["status"] == "completed" and c.get("conclusion") in FAILING]
        gate_status = {"PASS": "PASS", "PENDING": "PENDING", "FAIL": "FAIL"}[result["state"]]
        self._gate(story_id, "GHA_PASSED", gate_status, {"reasons": result["reasons"], "checks": len(runs), "failures": failures[:10]}, sha)
        if view.get("merged"):
            self._gate(story_id, "REMOTE_MERGED", "PASS", {"state": view["state"]}, sha)
        return {"story_id": story_id, "state": result["state"], "reasons": result["reasons"], "head_sha": sha, "failures": failures[:10]}

    def _behind(self, reported: str, recorded: str) -> bool:
        """True when GitHub's reported head is a strict ancestor of the head Dridh recorded (GitHub lagging a push)."""
        done = self._git("merge-base", "--is-ancestor", reported, recorded, check=False)
        return done.returncode == 0

    def wait_for_checks(self, story_id: str, *, sleep=time.sleep) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        if (engine := self._route(story_id)) is not self:
            return engine.wait_for_checks(story_id, sleep=sleep)
        deadline = time.monotonic() + self.config.checks_timeout_seconds
        while True:
            result = self.refresh_checks(story_id)
            if result["state"] != "PENDING" or time.monotonic() >= deadline:
                return result
            sleep(self.config.poll_seconds)

    # ------------------------------------------------- CI failure repair (16.7)

    def _ci_rounds(self, run_id: str, story_id: str) -> int:
        with self._store() as store:
            attempts = RunRepository(store.read(), self.workspace.workspace_id).attempts(run_id, story_id)
        return len({a["evidence"].get("ci_round") for a in attempts if a["evidence"].get("trigger") == "CI"})

    def repair_failed_checks(self, run_id: str, story_id: str, *, runner: Any) -> dict[str, Any]:
        """One bounded round: give the failing check details to the Executor, push its fix and re-evaluate the new head SHA.

        ``runner`` is a StoryRunner. The repair reuses the story's worktree and branch, must produce a new commit, and still
        passes the ownership, no-new-mock and test checks. The push is an ordinary fast-forward, never forced.
        """
        if (engine := self._route(story_id, run_id)) is not self:
            return engine.repair_failed_checks(run_id, story_id, runner=runner)
        before = self.refresh_checks(story_id)
        if before["state"] != "FAIL":
            return {**before, "repaired": False, "rounds": self._ci_rounds(run_id, story_id)}
        rounds = self._ci_rounds(run_id, story_id)
        if rounds >= self.config.max_ci_repairs:
            return {**before, "repaired": False, "rounds": rounds, "exhausted": True,
                    "message": "The tries to repair CI are used up; a human must decide (Dridh never retries without bound)."}
        findings = [f"Check '{f['name']}' concluded {f['conclusion']}" + (f": {f['summary']}" if f["summary"] else "") + (f" ({f['url']})" if f["url"] else "")
                    for f in before["failures"]] or list(before["reasons"])
        run, story, _stories, _feature = self._run_and_story(run_id, story_id)
        outcome = asyncio.run(runner.execute(run, dict(story, ci_findings=findings, ci_round=rounds + 1), [], None))
        if not outcome.passed:
            return {**before, "repaired": False, "rounds": rounds + 1, "findings": outcome.findings}
        branch = story_branch(run_id, story_id)
        self._git("push", self.config.remote, f"{branch}:{branch}")  # fast-forward; a rejected push raises
        with self._store() as store:
            pr = store.read().execute("SELECT * FROM pull_request WHERE workspace_id=? AND story_id=? ORDER BY created_at DESC LIMIT 1",
                                      (self.workspace.workspace_id, story_id)).fetchone()
        with self._store() as store, store.transaction() as connection:
            ExecutionRepository(connection, self.workspace.workspace_id).record_pull_request(
                pr_id=pr["id"], title=pr["title"], head_ref=pr["head_ref"], head_sha=outcome.commit_sha or "", base_ref=pr["base_ref"],
                story_id=story_id, number=pr["number"], url=pr["url"], base_sha=pr["base_sha"])
        self._gate(story_id, "GHA_PASSED", "PENDING", {"reasons": ["Waiting for checks on the repaired commit."]}, outcome.commit_sha)
        return {"story_id": story_id, "state": "PENDING", "repaired": True, "rounds": rounds + 1, "head_sha": outcome.commit_sha,
                "previous_failures": before["failures"]}

    def repair_until_green(self, run_id: str, story_id: str, *, runner: Any, sleep=time.sleep) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        """Wait for checks; while they fail and tries are left, repair, push and wait again."""
        if (engine := self._route(story_id, run_id)) is not self:
            return engine.repair_until_green(run_id, story_id, runner=runner, sleep=sleep)
        result = self.wait_for_checks(story_id, sleep=sleep)
        while result["state"] == "FAIL":
            step = self.repair_failed_checks(run_id, story_id, runner=runner)
            if not step.get("repaired"):
                return {**result, **{k: v for k, v in step.items() if k in ("exhausted", "message", "findings", "rounds")}}
            result = {**self.wait_for_checks(story_id, sleep=sleep), "rounds": step["rounds"], "repaired": True}
        return result

    def deliver_story(self, run_id: str, story_id: str, *, runner: Any = None, sleep=time.sleep) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        """PR, checks (with bounded CI repair when ``runner`` is given), then local integration and unlock."""
        if (engine := self._route(story_id, run_id)) is not self:
            return engine.deliver_story(run_id, story_id, runner=runner, sleep=sleep)
        pr = self.create_pr(run_id, story_id)
        if runner is not None and self.config.max_ci_repairs > 0:
            checks = self.repair_until_green(run_id, story_id, runner=runner, sleep=sleep)
        else:
            checks = self.wait_for_checks(story_id, sleep=sleep)
        if checks["state"] != "PASS":
            return {"story_id": story_id, "pr": pr, "checks": checks, "integration": None}
        return {"story_id": story_id, "pr": pr, "checks": checks, "integration": self.integrate(run_id, story_id)}

    # ---------------------------------------------------- integration step

    def integrate(self, run_id: str, story_id: str) -> dict[str, Any]:
        if (engine := self._route(story_id, run_id)) is not self:
            return engine.integrate(run_id, story_id)
        run, story, stories, feature = self._run_and_story(run_id, story_id)
        if story["status"] != "COMPLETED":
            raise DridhError(ErrorCode.INVALID_TRANSITION, f"{story_id} has not been approved in a reviewed lot (status {story['status']}).")
        gates = self.gates(story_id)
        with self._store() as store:
            pr = store.read().execute("SELECT * FROM pull_request WHERE workspace_id=? AND story_id=? ORDER BY created_at DESC LIMIT 1",
                                      (self.workspace.workspace_id, story_id)).fetchone()
        branch = story_branch(run_id, story_id)
        head = self._git("rev-parse", branch).stdout.strip()
        if pr is None or gates.get("GHA_PASSED", {}).get("status") != "PASS" or gates["GHA_PASSED"]["sha"] != head or pr["head_sha"] != head:
            raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, f"{story_id} has no passing required checks for its current head commit.",
                             recovery="Run `dridh deliver checks` after the PR checks finish.")
        if self.adapter().pr_view(int(pr["number"]))["head_sha"] != head:
            self.refresh_checks(story_id)
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The PR head changed since its checks passed; eligibility was withdrawn.")
        name = self.integration_branch(feature)
        worktree = self._integration_worktree(feature, name)
        before = self._git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        merge = self._git("merge", "--no-ff", "-m", f"Integrate {story_id}: {story['title']}"[:200], head, cwd=worktree, check=False)
        if merge.returncode != 0:
            self._git("merge", "--abort", cwd=worktree, check=False)
            self._gate(story_id, "LOCALLY_INTEGRATED", "BLOCKED", {"reason": "merge conflict", "detail": str(redact(merge.stdout + merge.stderr))[:400]}, head)
            return {"story_id": story_id, "integrated": False, "blocked": "The story conflicts with the integration branch; the PR and worktree are preserved."}
        # The documents live in the anchor: only its integration branch carries them.
        documents = self._commit_documents(worktree, run["feature_id"], feature) if self.repository is None else {"folder": None, "committed": [], "skipped": []}
        merged = self._git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        command = self.execution.test_command or detect_test_command(worktree)
        if command is None:
            self._git("reset", "--hard", before, cwd=worktree)
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "No test command is recognised for integration verification; set execution.test_command.")
        test = asyncio.run(run_test_command(command, worktree, timeout=self.execution.test_timeout_seconds))
        if not test["passed"]:
            self._git("reset", "--hard", before, cwd=worktree)
            self._gate(story_id, "LOCALLY_INTEGRATED", "FAIL", {"tests": test["command"], "exit_code": test["exit_code"], "output": test["output"][-600:]}, head)
            return {"story_id": story_id, "integrated": False, "blocked": "Integration verification failed; the merge was undone."}
        self._gate(story_id, "LOCALLY_INTEGRATED", "PASS", {"tests": test["command"], "documents": documents}, merged)
        pushed = self._git("push", self.config.remote, f"{name}:{name}", cwd=worktree, check=False)  # fast-forward only, never forced
        if pushed.returncode != 0:
            self._gate(story_id, "INTEGRATION_PUSHED", "BLOCKED", {"reason": "the remote integration branch diverged", "detail": str(redact(pushed.stderr))[:400]}, merged)
            return {"story_id": story_id, "integrated": True, "blocked": "The remote integration branch diverged; reconcile it manually (Dridh never force-pushes)."}
        self._gate(story_id, "INTEGRATION_PUSHED", "PASS", {"remote_ref": f"{self.config.remote}/{name}"}, merged)
        with self._store() as store, store.transaction() as connection:
            repo = ExecutionRepository(connection, self.workspace.workspace_id)
            predecessors = sorted({story_id, *self._transitive(story_id, stories)})
            repo.record_integration(integration_id=str(uuid.uuid4()), branch_name=name, commit_sha=merged, feature_id=run["feature_id"],
                                    remote_ref=f"{self.config.remote}/{name}", source_pr_id=pr["id"], predecessor_story_ids=predecessors,
                                    verification={"tests": test["command"]})
        try:
            indexed = (self._indexer or CodeIndexer(self.workspace)).index(root=worktree, **({"repository": self.index_key} if self.repository else {}))
        except Exception as exc:  # noqa: BLE001 - a failed index must be recorded, never left as a crash after the push
            self._gate(story_id, "INDEXED", "FAIL", {"error": f"{type(exc).__name__}: {str(redact(str(exc)))[:200]}", "integration_commit": merged}, merged)
            return {"story_id": story_id, "integrated": True, "blocked": "Code Reacher failed to index the integrated revision; dependents stay locked. "
                    "The integration is pushed and safe: fix the cause and deliver the run again (/dridh-actions).", "integration_commit": merged}
        index_sha = self._index_revision()
        if index_sha != merged:
            self._gate(story_id, "INDEXED", "FAIL", {"index_revision": index_sha, "integration_commit": merged, "result": indexed.get("status")}, merged)
            return {"story_id": story_id, "integrated": True, "blocked": "The code index does not match the integration commit."}
        from dridh.code_reacher.mapping import refresh_mapping

        mapping = refresh_mapping(self.workspace) if self.repository is None else {"skipped": "the story map covers the anchor's code"}
        self._gate(story_id, "INDEXED", "PASS", {"index_revision": index_sha, "story_mapping": mapping}, merged)
        with self._store() as store, store.transaction() as connection:  # all evidence is present: unlock in one transaction
            present = {r["gate"]: (r["status"], r["revision_sha"]) for r in connection.execute(
                "SELECT gate,status,revision_sha FROM story_gate WHERE workspace_id=? AND story_id=?", (self.workspace.workspace_id, story_id))}
            required = ("TESTS_PASSED", "PR_CREATED", "GHA_PASSED", "LOCALLY_INTEGRATED", "INTEGRATION_PUSHED", "INDEXED")
            missing = [gate for gate in required if present.get(gate, ("", ""))[0] != "PASS"]
            if missing:
                raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "Unlock evidence is incomplete.", details=tuple(missing))
            ExecutionRepository(connection, self.workspace.workspace_id).record_gate(
                gate_id=str(uuid.uuid4()), story_id=story_id, gate="DEPENDENTS_UNLOCKED", status="PASS",
                evidence={"integration_commit": merged, "branch": name}, revision_sha=merged)
        return {"story_id": story_id, "integrated": True, "unlocked": True, "integration_commit": merged, "branch": name}

    def _commit_documents(self, worktree: Path, feature_id: str, feature: str) -> dict[str, Any]:
        """Commit the feature's documents folder to the integration branch, so they reach GitHub with the code.

        Only a document whose file still matches the revision Dridh recorded is committed (approved documents are the
        recorded revision); one edited outside Dridh is left out and listed. Features from before feature folders have
        no folder and commit nothing. Returns what was committed and what was left out.
        """
        with self._store() as store:
            connection = store.read()
            layout = feature_layout(connection, self.workspace.workspace_id, feature_id)
            if layout.folder is None:
                return {"folder": None, "committed": [], "skipped": []}
            source = Path(self.workspace.project_root) / layout.folder
            documents = DocumentRepository(connection, self.workspace.workspace_id)
            committed, skipped = [], []
            for path in sorted(source.rglob("*.md")) if source.is_dir() else ():
                relative = path.relative_to(self.workspace.project_root).as_posix()
                revision = documents.current_revision(relative)
                if revision is None or content_hash(path.read_text(encoding="utf-8")) != revision.content_sha256:
                    skipped.append(relative)
                    continue
                target = worktree / relative
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
                committed.append(relative)
        if committed:
            self._git("add", "--", *committed, cwd=worktree)
            if self._git("diff", "--cached", "--quiet", cwd=worktree, check=False).returncode != 0:
                self._git("commit", "-m", f"Dridh documents for {feature}", cwd=worktree)
        return {"folder": layout.folder, "committed": committed, "skipped": skipped}

    def _integration_worktree(self, feature: str, name: str) -> Path:
        worktree_id = f"integration-{feature}" if self.repository is None else f"integration-{self.repository.name}-{feature}"
        self._git("fetch", self.config.remote, check=False)
        remote_ref = f"{self.config.remote}/{name}"
        if self._git("rev-parse", "--verify", "--quiet", remote_ref, check=False).returncode == 0:
            base = self._git("rev-parse", remote_ref).stdout.strip()
        else:
            target = f"{self.config.remote}/{self.config.target_branch}"
            base = self._git("rev-parse", target if self._git("rev-parse", "--verify", "--quiet", target, check=False).returncode == 0
                             else self.config.target_branch).stdout.strip()
        info = self.worktrees.allocate_from_commit(worktree_id, feature, base, name)
        if self._git("rev-parse", "--verify", "--quiet", remote_ref, check=False).returncode == 0:
            ahead = self._git("merge-base", "--is-ancestor", remote_ref, "HEAD", cwd=info.path, check=False).returncode == 0
            if not ahead:
                behind = self._git("merge", "--ff-only", remote_ref, cwd=info.path, check=False)
                if behind.returncode != 0:
                    raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The local integration branch diverged from the remote; reconcile it (no force-push).")
        return info.path

    # ---------------------------------------------------- merging, in order (a person starts it)

    def merge_order(self, run_id: str) -> list[dict[str, Any]]:
        """The story PRs in the order they merge: every story after the stories it depends on, otherwise plan order."""
        with self._store() as store:
            run = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)
            prs = {row["story_id"]: dict(row) for row in store.read().execute(
                "SELECT * FROM pull_request WHERE workspace_id=? AND story_id IS NOT NULL ORDER BY created_at", (self.workspace.workspace_id,))}
        stories = self.planner.execution_stories(run["planner_session_id"])
        by_id = {story["story_id"]: story for story in stories}
        ordered: list[dict[str, Any]] = []
        placed: set[str] = set()

        def place(story_id: str, trail: tuple[str, ...] = ()) -> None:
            if story_id in placed or story_id not in by_id:
                return
            if story_id in trail:
                raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The stories depend on each other in a circle; there is no merge order.",
                                 details=(" -> ".join((*trail, story_id)),))
            for dependency in by_id[story_id]["dependencies"]:
                place(dependency, (*trail, story_id))
            placed.add(story_id)
            pr = prs.get(story_id)
            ordered.append({"story_id": story_id, "title": by_id[story_id]["title"], "dependencies": list(by_id[story_id]["dependencies"]),
                            "repository": by_id[story_id].get("repository") or anchor_name(self.workspace),
                            "number": pr and pr["number"], "url": pr and pr["url"], "head_sha": pr and pr["head_sha"],
                            "merged": self.gates(story_id).get("REMOTE_MERGED", {}).get("status") == "PASS"})

        for story in stories:
            place(story["story_id"])
        return ordered

    def documents_branch(self, feature: str) -> str:
        return f"dridh/documents/{feature}"

    def merge_in_order(self, run_id: str, *, sleep=time.sleep) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        """Merge every story PR in dependency order, then the feature's documents PR, through GitHub's own merge.

        Before each merge: the PRs it depends on are merged, its base is the target branch, and its required checks
        passed for the exact head Dridh recorded (GitHub refuses the merge if the head moved). The first problem stops
        the run and says why; nothing already merged is reverted; running it again continues where it stopped.
        """
        if not self.config.merge:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "Merging is off.", recovery="Set delivery.merge: true in .opencode/dridh/dridh.yaml.")
        with self._store() as store:
            run = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)
            feature = store.read().execute("SELECT slug FROM feature WHERE id=?", (run["feature_id"],)).fetchone()["slug"]
        order = self.merge_order(run_id)
        missing = [item["story_id"] for item in order if not item["number"]]
        if missing:
            raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "Every story needs a delivered PR before merging starts.",
                             details=tuple(missing), recovery="Deliver the run first (/dridh-actions).")
        merged: list[dict[str, Any]] = []

        def stop(story_id: str, reason: str) -> dict[str, Any]:
            return {"run_id": run_id, "merged": merged, "stopped_at": story_id, "reason": reason, "complete": False,
                    "recovery": "Fix the cause on GitHub, then merge again from /dridh-actions: it continues from here."}

        # Every story is integrated before any PR merges: scan the whole feature once now, so a blocking finding
        # stops delivery before anything is merged. Parallel stories never saw each other's unmerged code, so only
        # this scan sees what they did together. Warnings and Jev's advice are recorded for the review.
        engineering = self._feature_engineering(run_id, feature, order)
        if engineering.get("blocking"):
            first = next(f for f in engineering["findings"] if f["blocking"])
            return {**stop(engineering.get("story_id") or "feature",
                           f"The feature-wide engineering scan found {engineering['blocking']} blocking finding(s), "
                           f"first {first['id']}: {first['message']}"),
                    "engineering": engineering}

        for item in order:  # each PR on its own repository's GitHub, against that repository's target branch
            story_id, number, head = item["story_id"], int(item["number"]), item["head_sha"]
            engine = self.for_repository(item["repository"])
            adapter, target = engine.adapter(), engine.config.target_branch
            view = adapter.pr_view(number)
            if view.get("merged"):
                if not item["merged"]:
                    self._gate(story_id, "REMOTE_MERGED", "PASS", {"number": number, "merged_by": "GitHub (before this run)"}, head)
                continue
            if view["head_sha"] != head:
                return stop(story_id, f"PR #{number}'s head moved from {head[:10]} to {view['head_sha'][:10]} after it was checked.")
            waiting = [dep for dep in item["dependencies"] if self.gates(dep).get("REMOTE_MERGED", {}).get("status") != "PASS"]
            if waiting:
                return stop(story_id, f"PR #{number} depends on {', '.join(waiting)}, which is not merged.")
            if view["base_ref"] != target:  # a stacked PR: its predecessors are in the target branch now
                adapter.update_base(number, target)
            checks = self.wait_for_checks(story_id, sleep=sleep)
            if checks["state"] != "PASS":
                return stop(story_id, f"PR #{number}'s required checks are {checks['state']}: " + "; ".join(checks.get("reasons", [])[:3]))
            try:
                result = adapter.merge_pr(number, sha=head, method=self.config.merge_method, title=f"{story_id}: {item['title']}"[:200])
            except DridhError as exc:  # not mergeable: a conflict, a required review, a protection rule
                return stop(story_id, f"GitHub refused to merge PR #{number}: {exc.message} {' '.join(exc.details)}".strip())
            if not result.get("merged"):
                return stop(story_id, f"GitHub did not merge PR #{number}.")
            self._gate(story_id, "REMOTE_MERGED", "PASS", {"number": number, "method": self.config.merge_method, "merge_sha": result.get("sha")}, head)
            with self._store() as store, store.transaction() as connection:  # PR numbers repeat across repositories: match the story
                connection.execute("UPDATE pull_request SET state='MERGED', merged_at=?, updated_at=? WHERE workspace_id=? AND story_id=? AND number=?",
                                   (utc_now(), utc_now(), self.workspace.workspace_id, story_id, number))
            merged.append({"story_id": story_id, "number": number, "sha": result.get("sha"), "repository": item["repository"]})
        documents = self._merge_documents(run, feature, sleep=sleep)
        if documents.get("stopped"):
            return {**stop("documents", documents["stopped"]), "documents": documents, "engineering": engineering}
        return {"run_id": run_id, "merged": merged, "documents": documents, "engineering": engineering, "complete": True}

    def _feature_engineering(self, run_id: str, feature: str, order: list[dict[str, Any]]) -> dict[str, Any]:
        """The feature-wide engineering scan of the integrated code, with the design's rules and the person's
        unexpired exceptions. Blocking findings stop delivery; warnings go to the review. A design that predates
        Standards 2.4.0 defines nothing, and the scan says so instead of passing or blocking."""
        if self.repository is not None:
            return {"skipped": "the feature-wide scan runs in the anchor repository only"}
        from dridh.delivery.feature_scan import scan_feature
        from dridh.engineering import EngineeringRules
        from dridh.engineering import exceptions as engineering_exceptions

        with self._store() as store:
            run = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)
        try:
            stories = self.planner.planned_stories(run["planner_session_id"])
        except (DridhError, AttributeError) as exc:  # a plan that cannot be read never blocks a merge by itself
            return {"defined": False, "detail": f"The feature-wide scan could not read the plan: {exc}"}
        engineering = next((story.get("engineering") for story in stories if (story.get("engineering") or {}).get("defined")), None)
        if not engineering:
            return {"defined": False, "detail": "This design does not define engineering rules; the feature-wide scan did not run."}
        rules = EngineeringRules.from_json(engineering.get("rules"))
        name = self.integration_branch(feature)
        worktree = self._integration_worktree(feature, name)
        self._git("fetch", self.config.remote, check=False)
        remote = f"{self.config.remote}/{self.config.target_branch}"
        base = self._git("merge-base", remote, "HEAD", cwd=worktree, check=False).stdout.strip() or \
            self._git("rev-parse", remote, cwd=worktree, check=False).stdout.strip()
        head = self._git("rev-parse", "HEAD", cwd=worktree).stdout.strip()
        changed = [line for line in self._git("diff", "--name-only", base, "HEAD", cwd=worktree, check=False).stdout.splitlines() if line] if base else []
        diff_text = self._git("diff", "-U0", base, "HEAD", cwd=worktree, check=False).stdout if base else ""
        with self._store() as store:
            accepted = engineering_exceptions.accepted_map(store.read(), self.workspace.workspace_id)
            result = scan_feature(connection=store.read(), workspace_id=self.workspace.workspace_id,
                                  project_root=self.workspace.project_root, root=worktree, changed=changed, rules=rules,
                                  file_components=engineering.get("file_components") or [],
                                  standards=engineering.get("standards") or {}, accepted=accepted, diff_text=diff_text)
        # Jev may advise on possible semantic duplication and design concerns; it can hold work for a person
        # (a warning), never pass or fail anything. It is asked only when configured.
        try:
            from dridh.engineering import review as engineering_review
            from dridh.jev import providers

            advisory = (engineering_review.run(self.workspace, result, changed)
                        if providers.status(self.workspace).get("configured") else
                        {"status": "SKIPPED", "advisory": True, "detail": "Jev is not configured.", "concerns": [], "answers": []})
        except Exception as exc:  # noqa: BLE001 - advice never stops delivery
            advisory = {"status": "UNAVAILABLE", "advisory": True, "detail": str(exc)[:300], "concerns": [], "answers": []}
        result = {**result, "jev": advisory}
        last = order[-1]["story_id"] if order else ""
        if last:
            self._gate(last, "FEATURE_ENGINEERING", feature_gate_status(result), result, head)
        return {**result, "defined": True, "story_id": last, "head": head}

    def _merge_documents(self, run: dict[str, Any], feature: str, *, sleep=time.sleep) -> dict[str, Any]:  # type: ignore[no-untyped-def]
        """Last: one PR that brings the feature's documents folder to the target branch, then its merge."""
        adapter, target, branch = self.adapter(), self.config.target_branch, self.documents_branch(feature)
        existing = adapter.find_pr(branch)
        if existing and existing["state"] == "MERGED":
            return {"number": existing["number"], "merged": True}
        if existing is None or existing["state"] != "OPEN":
            self._git("fetch", self.config.remote, check=False)
            base = self._git("rev-parse", f"{self.config.remote}/{target}").stdout.strip()
            worktree = self.worktrees.allocate_from_commit(f"documents-{feature}", feature, base, branch).path
            committed = self._commit_documents(worktree, run["feature_id"], feature)
            if self._git("rev-parse", "HEAD", cwd=worktree).stdout.strip() == base:
                return {"merged": False, "skipped": "the target branch already has the feature's documents" if committed["folder"] else
                        "the feature has no documents folder", "left_out": committed["skipped"]}
            self._git("push", self.config.remote, f"{branch}:{branch}", cwd=worktree)  # never forced
            body = (f"The documents of feature `{feature}` ({committed['folder']}), as Dridh recorded them.\n\n"
                    + "\n".join(f"- `{path}`" for path in committed["committed"])
                    + ("\n\nLeft out (edited outside Dridh since it was recorded):\n" + "\n".join(f"- `{path}`" for path in committed["skipped"])
                       if committed["skipped"] else ""))
            existing = adapter.create_pr(title=f"Dridh documents for {feature}", body=body, head=branch, base=target)
            existing = {**existing, "state": "OPEN"}
        number, head = int(existing["number"]), existing["head_sha"]
        deadline = time.monotonic() + self.config.checks_timeout_seconds
        while True:
            result = evaluate_checks(adapter.check_runs(head), required=self.config.required_checks, optional=self.config.optional_checks)
            if result["state"] != "PENDING" or time.monotonic() >= deadline:
                break
            sleep(self.config.poll_seconds)
        if result["state"] != "PASS":
            return {"number": number, "merged": False, "stopped": f"The documents PR #{number}'s checks are {result['state']}."}
        try:
            merged = adapter.merge_pr(number, sha=head, method=self.config.merge_method, title=f"Dridh documents for {feature}")
        except DridhError as exc:
            return {"number": number, "merged": False, "stopped": f"GitHub refused to merge the documents PR #{number}: {exc.message}"}
        return {"number": number, "merged": bool(merged.get("merged")), "sha": merged.get("sha")}

    def _index_revision(self) -> str | None:
        with self._store() as store:
            row = store.read().execute("SELECT source_sha FROM code_index_run WHERE workspace_id=? AND repository_path=? AND status='SUCCEEDED' "
                                       "ORDER BY started_at DESC, rowid DESC LIMIT 1", (self.workspace.workspace_id, self.index_key)).fetchone()
        return row["source_sha"] if row else None

    def baseline(self, feature_id: str, repository: str | None = None) -> str | None:
        """The latest pushed integration commit for a feature in a repository (the base for dependent story worktrees)."""
        if not self._is_mine(repository):
            return self.for_repository(repository).baseline(feature_id, repository)
        with self._store() as store:
            rows = store.read().execute("SELECT commit_sha FROM integration_commit WHERE workspace_id=? AND feature_id=? AND remote_ref IS NOT NULL "
                                        "ORDER BY created_at DESC, rowid DESC", (self.workspace.workspace_id, feature_id)).fetchall()
        for row in rows:  # every repository records its integrations in the one table: take this repository's own
            if self._git("cat-file", "-e", f"{row['commit_sha']}^{{commit}}", check=False).returncode == 0:
                return row["commit_sha"]
        return None

    def status(self, run_id: str) -> list[dict[str, Any]]:
        with self._store() as store:
            run = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)
        return [{"story_id": s["story_id"], "status": s["status"], "repository": s.get("repository") or anchor_name(self.workspace),
                 "gates": {k: v["status"] for k, v in self.gates(s["story_id"]).items()}}
                for s in self.planner.execution_stories(run["planner_session_id"])]
