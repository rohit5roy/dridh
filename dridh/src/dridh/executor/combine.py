"""The finished program: every approved story together on one branch, tested as a whole, then put in the person's folder.

Each story is built and tested on a branch of its own, on top of the stories it depends on. Two stories that never met can
still disagree, so before a feature may leave execution its stories are merged on one branch (``dridh/combined/<feature>``)
in the plan's order, and the project's whole test suite runs there. A failure is repaired by the Executor within the
usual tries, or shown to the person with its reason.

Without a delivery through GitHub, that branch is also how the program reaches the person: ``hand_over`` merges it into the
branch they have checked out. Their own uncommitted work is never overwritten (Git refuses first), and nothing is pushed.

What happened is kept as append-only events (``COMBINED``, ``HANDED_OVER``), bound to the exact story commits.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import uuid
from typing import TYPE_CHECKING, Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.executor.story_runner import _REPOSITORY, AGENT, PROTECTED, StoryRunner, bad_result, describe_tests
from dridh.integrations.opencode import AgentRunError
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo

if TYPE_CHECKING:
    from dridh.executor.controller import ExecutionController

COMBINED, HANDED_OVER = "COMBINED", "HANDED_OVER"


def combined_branch(feature: str) -> str:
    return f"dridh/combined/{feature}"


def delivery_enabled(workspace: WorkspaceInfo) -> bool:
    """Whether finished stories go through GitHub pull requests (which verify and merge them there)."""
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config

    path = workspace.root / CONFIG_FILENAME
    return path.is_file() and bool(load_config(path).delivery.enabled)


def _event(workspace: WorkspaceInfo, kind: str, run: dict[str, Any], key: str, payload: dict[str, Any]) -> None:
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        connection.execute(
            "INSERT INTO automation_event(event_id,workspace_id,feature_id,kind,idempotency_key,payload,created_at,handled_at) VALUES(?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), workspace.workspace_id, run["feature_id"], kind, key, json.dumps(payload, sort_keys=True), utc_now(), utc_now()))


def latest(workspace: WorkspaceInfo, kind: str, run_id: str) -> dict[str, Any] | None:
    """The newest COMBINED or HANDED_OVER record of a run."""
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        row = store.read().execute(
            "SELECT payload, created_at FROM automation_event WHERE workspace_id=? AND kind=? AND json_extract(payload, '$.run_id')=? "
            "ORDER BY seq DESC LIMIT 1", (workspace.workspace_id, kind, run_id)).fetchone()
    return {**json.loads(row["payload"]), "at": row["created_at"]} if row else None


def view(workspace: WorkspaceInfo, feature_id: str) -> dict[str, Any] | None:
    """What the panels and the chat show of the newest completed run: whether its stories were tested together, on which branch
    they are, and whether they are in the person's folder. ``None`` when no run completed, or when GitHub delivers it."""
    from dridh.state.runs import RunRepository

    if delivery_enabled(workspace):
        return None
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        repo = RunRepository(store.read(), workspace.workspace_id)
        run = next((item for item in reversed(repo.runs(feature_id)) if item["status"] == "COMPLETED"), None)
        built = run is not None and any(a["status"] == "PASSED" and a["commit_sha"] for a in repo.attempts(run["id"]))
    if run is None or not built:
        return None
    record, handed = latest(workspace, COMBINED, run["id"]), latest(workspace, HANDED_OVER, run["id"])
    return {"run_id": run["id"], "tested": record is not None, "passed": bool(record and record["passed"]), "record": record, "handed_over": handed}


class Combiner:
    def __init__(self, controller: ExecutionController) -> None:
        self.controller, self.workspace = controller, controller.workspace

    def _plan(self, run_id: str) -> tuple[dict[str, Any], str, dict[str | None, list[dict[str, Any]]]]:
        """The run, its feature's name for the branch, and per repository the stories in the plan's order with their commits."""
        run = self.controller._run(run_id)  # noqa: SLF001 - the controller's own reader
        stories = self.controller.planner.execution_stories(run["planner_session_id"])
        if run["status"] != "COMPLETED" or any(s["status"] != "COMPLETED" for s in stories):
            raise DridhError(ErrorCode.INVALID_TRANSITION, "The stories are put together once every one of them is approved.")
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            from dridh.state.runs import RunRepository

            connection = store.read()
            repo = RunRepository(connection, self.workspace.workspace_id)
            slug = connection.execute("SELECT slug FROM feature WHERE id=?", (run["feature_id"],)).fetchone()[0]
            commits = {s["story_id"]: self._commit(repo, run, s["story_id"]) for s in stories}
        runner = self.controller._story_runner_instance()  # noqa: SLF001
        found: dict[str | None, list[dict[str, Any]]] = {}
        for story in stories:
            if commits[story["story_id"]]:
                name = None if runner._is_anchor(story.get("repository")) else story["repository"]  # noqa: SLF001
                found.setdefault(name, []).append({**story, "commit": commits[story["story_id"]]})
        if not found:
            raise DridhError(ErrorCode.INVALID_TRANSITION, "This run has no story commits to put together.")
        return run, str(slug), found

    def _commit(self, repo: Any, run: dict[str, Any], story_id: str) -> str | None:
        """The story's commit from this run, or from the earlier run that completed it."""
        for item in [run, *(r for r in reversed(repo.runs(run["feature_id"])) if r["id"] != run["id"])]:
            commit = repo.passing_commit(item["id"], story_id)
            if commit:
                return str(commit)
        return None

    async def combine(self, run_id: str, *, actor: str) -> dict[str, Any]:
        """Merge the run's stories and test them together. Returns the record; a run already combined and passing is not repeated."""
        run, feature, repositories = self._plan(run_id)
        digest = hashlib.sha256(json.dumps({str(k): [s["commit"] for s in v] for k, v in repositories.items()}, sort_keys=True).encode()).hexdigest()
        earlier = latest(self.workspace, COMBINED, run_id)
        if earlier and earlier["passed"] and earlier["commits_sha256"] == digest:
            return earlier
        results = []
        for name, stories in repositories.items():
            token = _REPOSITORY.set(name)
            try:
                results.append(await self._combine_one(run, feature, name, stories))
            finally:
                _REPOSITORY.reset(token)
        record = {"run_id": run_id, "feature": feature, "branch": combined_branch(feature), "commits_sha256": digest, "actor": actor,
                  "passed": all(item["passed"] for item in results), "repositories": results,
                  "problem": next((item["problem"] for item in results if item.get("problem")), None)}
        _event(self.workspace, COMBINED, run, f"combined:{run_id}:{uuid.uuid4()}", record)
        return latest(self.workspace, COMBINED, run_id) or record

    async def _combine_one(self, run: dict[str, Any], feature: str, name: str | None, stories: list[dict[str, Any]]) -> dict[str, Any]:
        runner = self.controller._story_runner_instance()  # noqa: SLF001
        manager = runner.worktrees
        worktree_id, branch = f"combined-{feature}"[:80], combined_branch(feature)
        shown: dict[str, Any] = {"repository": name, "stories": [s["story_id"] for s in stories], "passed": False}
        try:
            await asyncio.to_thread(manager.discard_integration, worktree_id, branch)  # always from the person's current code
            base = await asyncio.to_thread(manager.head)
            info = await asyncio.to_thread(manager.allocate_from_commit, worktree_id, feature, base, branch)
            shown["base"], shown["resolved"] = base, []
            for story in stories:
                resolved = await runner.merge_resolved(info.path, story["commit"], f"{story['story_id']}: {story['title']}"[:200])
                shown["resolved"] += resolved
            await self._test(runner, run, info.path, worktree_id, shown)
            shown["commit"] = await asyncio.to_thread(manager._git, "rev-parse", "HEAD", cwd=info.path)  # noqa: SLF001
        except DridhError as error:
            shown["problem"] = " ".join([error.message, *[str(item) for item in error.details or ()][:4]])[:1500]
        return shown

    async def _test(self, runner: StoryRunner, run: dict[str, Any], path: Any, worktree_id: str, shown: dict[str, Any]) -> None:
        """Run the whole suite on the combined program; let the Executor repair a failure within the usual tries."""
        from dridh.executor.policy import detect_test_command

        manager, session_id, earlier = runner.worktrees, None, None
        await asyncio.to_thread(manager.exclude_test_byproducts)
        for attempt in range(self.controller.settings.max_repair_attempts + 1):
            command = runner._test_command() or detect_test_command(path)  # noqa: SLF001
            if command is None:
                raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "No test command was recognised for this project; set execution.test_command.")
            test = await runner._run_tests(command, path, run_id=run["id"], story_id="combined", worktree_id=None)  # noqa: SLF001
            shown["tests"] = {**{k: test.get(k) for k in ("command", "exit_code", "passed")}, "said": describe_tests(test), "tail": str(test.get("output") or "")[-3000:]}
            shown["repairs"] = attempt
            wrong: list[str] = []
            if test["passed"]:
                shown["passed"] = True
                shown.pop("problem", None)
                wrong = await self._reviewed(runner, path, shown)
                if not wrong or attempt == self.controller.settings.max_repair_attempts:
                    return  # what is still open stands in shown["review"], for the person who decides
            else:
                shown["problem"] = f"The stories do not work together yet: {bad_result(test)}"
            if not wrong and (test.get("infrastructure_failure") or attempt == self.controller.settings.max_repair_attempts or shown["tests"]["said"] == earlier):
                return
            earlier = None if wrong else shown["tests"]["said"]
            try:
                result = await runner.runner.run(agent=AGENT, prompt=_repair_prompt(shown, wrong), session_id=session_id, model=runner.model,
                                                 title="Dridh: the stories together", worktree_path=path)
            except AgentRunError as error:
                shown["problem"] = f"{shown.get('problem', '')} The repair could not run: {error.message}".strip()
                return
            session_id = getattr(result, "session_id", None) or session_id
            await asyncio.to_thread(manager._git, "add", "-A", cwd=path)  # noqa: SLF001
            changed = (await asyncio.to_thread(manager._git, "diff", "--cached", "--name-only", "HEAD", cwd=path)).splitlines()  # noqa: SLF001
            refused = [item for item in changed if PROTECTED.search(item)]
            if refused or not changed:
                shown["problem"] = (shown.get("problem", "") + (" The repair changed protected files." if refused else " The repair changed nothing.")).strip()
                await asyncio.to_thread(manager._git, "reset", "-q", "--hard", "HEAD", cwd=path)  # noqa: SLF001
                return
            await asyncio.to_thread(manager.commit_changes, worktree_id, "Make the stories work together")

    async def _reviewed(self, runner: StoryRunner, path: Any, shown: dict[str, Any]) -> list[str]:
        """The Reviewer reads the finished feature against the approved use cases. What must be fixed goes back to the Executor."""
        from dridh.orchestration import reviewer

        diff = await asyncio.to_thread(runner.worktrees._git, "diff", shown["base"], "HEAD", cwd=path)  # noqa: SLF001
        work = diff if len(diff) <= reviewer.MAX_DIFF else diff[:reviewer.MAX_DIFF] + "\n(The change is longer; this is its first part.)"
        flows = [flow for story in shown["stories"] for flow in runner._flows(story)]  # noqa: SLF001
        reply = await reviewer.look(runner.runner, "feature", {"stories": shown["stories"], "approved_flows": flows}, work,
                                    (shown.get("review") or {}).get("must_fix") or [], workspace=self.workspace, path=path)
        shown["review"] = reply
        return list(reply["must_fix"])

    def hand_over(self, run_id: str, *, reviewer: str) -> dict[str, Any]:
        """Human-only: merge the combined, tested program into the branch checked out in the person's folder."""
        from dridh.approvals.human_approval import check_reviewer, refuse_agent_session

        refuse_agent_session()
        name = check_reviewer(reviewer)
        record = latest(self.workspace, COMBINED, run_id)
        if record is None or not record["passed"]:
            raise DridhError(ErrorCode.INVALID_TRANSITION, "The stories were not put together and tested yet.",
                             recovery="Choose \"Put the stories together\" on its form in the chat first.")
        run = self.controller._run(run_id)  # noqa: SLF001
        runner = self.controller._story_runner_instance()  # noqa: SLF001
        done = []
        for item in record["repositories"]:
            token = _REPOSITORY.set(item["repository"])
            try:
                into = runner.worktrees.merge_into_checkout(item["commit"], f"{record['feature']}: the finished program (Dridh)")
                done.append({"repository": item["repository"], **into})
            finally:
                _REPOSITORY.reset(token)
        payload = {"run_id": run_id, "by": f"human:{name}", "repositories": done}
        _event(self.workspace, HANDED_OVER, run, f"handed-over:{run_id}:{uuid.uuid4()}", payload)
        return payload


def _repair_prompt(shown: dict[str, Any], wrong: list[str]) -> str:
    said = ("The project's tests pass, but the Reviewer found this wrong in the whole:\n" + "\n".join(f"- {item}" for item in wrong) + "\n" if wrong
            else f"The project's tests fail there:\n{shown['tests']['tail'][-2500:]}\n")
    return (
        f"You are {AGENT}. The approved stories {', '.join(shown['stories'])} were each built and tested on their own, and are now together in "
        "this worktree for the first time. " + said +
        "Make the parts work together with the smallest change. Keep what every story does. Never remove, skip or weaken a test; change a "
        "test only when it states something another approved story deliberately changed, and say which. Add no mocks. You cannot run "
        "commands: Dridh runs the tests after you finish.\n"
        'Reply with exactly one JSON object: {"status": "DONE" or "BLOCKED", "summary": "one sentence", "files_changed": ["relative/path"]}'
    )
