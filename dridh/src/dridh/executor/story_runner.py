"""Runs one story: worktree, implementation agent, deterministic checks, tests, local commit, bounded repair."""

from __future__ import annotations

import asyncio
import contextvars
import hashlib
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from dridh.common.errors import DridhError, ErrorCode
from dridh.config.dridh_yaml import ExecutionConfig
from dridh.executor.flow_coverage import check_report, prove, unproven_claims, unused_examples
from dridh.executor.policy import WireMockException, detect_test_command, run_test_command, scan_new_mocks, skipped_tests, test_quality_warnings, wiremock_added_files
from dridh.integrations.opencode import AgentErrorCode, AgentRunError
from dridh.orchestration import reviewer as second_look
from dridh.orchestration.output import extract_json_object
from dridh.orchestration.roster import parse_worker_result, paths_within
from dridh.state.execution import ExecutionRepository
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore
from dridh.workspace.layout import WorkspaceInfo
from dridh.workspace.worktree import MergeConflict, WorktreeManager

AGENT = "dridh/executor"
TEST_DIRECTORIES = ("tests", "test", "src/test", "__tests__", "spec")
PROTECTED = re.compile(r"(^|/)(\.opencode|\.git)(/|$)|(^|/)\.env[^/]*$")
CONFLICT_MARK = re.compile(r"^(<{7}|={7}|>{7})( |$)", re.M)
ACTOR = "executor"

# what the usual test tools say at the end of a run: "102 passed", "Ran 426 tests", "Tests run: 12, Failures: 1", "# pass 9"
_COUNTS = (re.compile(r"\b\d+ (?:passed|failed|errors?|skipped)\b(?:, \d+ \w+)*"), re.compile(r"^Ran \d+ tests?", re.M),
           re.compile(r"Tests run: \d+, Failures: \d+, Errors: \d+"), re.compile(r"Tests: +[^\n]*\d+ total"), re.compile(r"^\W* ?pass \d+", re.M))
_FAILED_TEST = re.compile(r"^(?:FAILED|ERROR):? +([^\s(]+(?: \([^)]+\))?)|^\s*✖ (.+?)(?: \(|$)|\[ERROR\]\s+(\S+:\d+)", re.M)


def describe_tests(test: dict[str, Any]) -> str:
    """The result in the test tool's own words, in one line: "425 passed, 1 failed"."""
    output = str(test.get("output") or test.get("tail") or "")
    for pattern in _COUNTS:
        found = pattern.findall(output)
        if found:
            return str(found[-1]).strip()
    return "tests passed" if test.get("passed") or test.get("exit_code") == 0 else "tests failed"


def bad_result(test: dict[str, Any]) -> str:
    """Why a test run counts as failed, for a person: which tests, or that they could not run."""
    if test.get("infrastructure_failure"):
        return f"the test environment failed: {str(test.get('output') or '')[-300:]}"
    if test.get("timed_out"):
        return "the tests did not finish in time"
    names = list(dict.fromkeys(next(part for part in found if part) for found in _FAILED_TEST.findall(str(test.get("output") or ""))))
    return describe_tests(test) + (f" ({', '.join(names[:3])}{', ...' if len(names) > 3 else ''})" if names else "")


def conflict_prompt(files: list[str], problem: str = "") -> str:
    return (
        f"You are {AGENT}. Two approved stories changed the same lines, and Git left conflict markers (<<<<<<<, =======, >>>>>>>) in this "
        f"worktree, in: {', '.join(files)}.\n"
        "Resolve each conflict in those files only. Keep what both stories do; when both wrote the same thing in different words, keep "
        "one. Remove every marker. Change nothing else.\n" + (f"{problem}\n" if problem else "")
        + 'Reply with exactly one JSON object: {"status": "DONE" or "BLOCKED", "summary": "one sentence", "files_changed": ["relative/path"]}'
    )


def _environment_value(text: str, name: str) -> str:
    """One ``name: value`` item of a test phase's environment text (the planner writes dependency, contract, owner, expiry)."""
    match = re.search(rf"(?im)\b{re.escape(name)}\s*:\s*([^\n,;]+)", text)
    return match.group(1).strip() if match else ""


def story_branch(run_id: str, story_id: str) -> str:
    return f"dridh/story/{story_id.lower()}-{run_id[:8]}"


class AgentRunner(Protocol):
    async def run(self, **kwargs: Any) -> Any: ...


@dataclass
class StoryOutcome:
    story_id: str
    passed: bool
    commit_sha: str | None
    branch: str
    attempts: int
    findings: list[str] = field(default_factory=list)
    summary: str = ""


def flow_rules(flows: list[dict[str, Any]]) -> str:
    """The story's approved flows and how to report and test them (empty for a story that owns no flow)."""
    if not flows:
        return ""
    listed = "\n".join(f"- {f['id']} ({f['type'].lower()}): {f['text']}" + (f"\n  Worked example, approved: {f['example']}" if f.get("example") else "")
                       for f in flows)
    example = flows[0]["id"]
    tag = example.lower().replace("-", "_").replace(".", "_")
    return (
        f"\nApproved flows this story implements:\n{listed}\n"
        "Every flow you implement needs at least one test whose name contains its ID, for example "
        f"test_{tag}_<what_it_checks>, @DisplayName(\"{example} ...\") or it(\"[{example}] ...\"). Dridh runs the tests and "
        "checks that each named test passed; a flow you report IMPLEMENTED without such a passing test fails the story.\n"
        + ("The test of a flow with a worked example uses exactly the values of that example and expects exactly its result.\n"
           if any(f.get("example") for f in flows) else "") +
        "Report every flow in \"flows\": IMPLEMENTED (built as written), CHANGED (built differently: say how in \"note\") or "
        "NOT_DONE (not built: say why in \"note\"). CHANGED and NOT_DONE become ledger entries a human must approve.\n"
    )


def contract_section(contract: list[str]) -> str:
    """The approved API/event references for the story, copied from the approved design (empty when there are none)."""
    if not contract:
        return ""
    listed = "\n".join(f"- {item}" for item in contract)
    return ("Approved contract for this story (copied from the approved design; implement these names and parameters exactly; "
            f"if a todo or acceptance criterion disagrees, the contract wins):\n{listed}\n")


def engineering_section(story: dict[str, Any]) -> str:
    """The engineering rules the story is checked against, from the approved design (Standards 2.4.0)."""
    engineering = story.get("engineering") or {}
    if not engineering.get("defined"):
        return ""
    rules = engineering.get("rules") or {}
    component = story.get("component_id")
    lines = [f"Engineering rules from the approved design for {component} (a violation fails the story):",
             f"- Layer: {engineering.get('layer') or 'not stated'} · Bounded context: {engineering.get('context') or 'not stated'}."]
    for edge in rules.get("allowed") or []:
        if component in (edge.get("source"), edge.get("target")):
            lines.append(f"- Allowed dependency {edge.get('rule_id')}: {edge.get('source')} -> {edge.get('target')} "
                         f"(contract {edge.get('contract')}); {edge.get('reason')}")
    for edge in rules.get("forbidden") or []:
        if component in (edge.get("source"), edge.get("target")):
            lines.append(f"- Forbidden dependency {edge.get('rule_id')}: {edge.get('source')} -> {edge.get('target')}; {edge.get('reason')}")
    if engineering.get("invariants"):
        lines.append(f"- Prove each invariant with a passing test named for it: {', '.join(engineering['invariants'])}.")
    if engineering.get("interfaces"):
        lines.append(f"- Prove each interface's contract test for its implementation: {', '.join(engineering['interfaces'])}.")
    thresholds = engineering.get("standards") or {}
    if thresholds:
        lines.append("- Measured (a warning, not a failure): " + ", ".join(f"{key} {value}" for key, value in sorted(thresholds.items())))
    lines.append("- Search Code Reacher for an existing helper before writing a new one. Near-identical code fails the story above the "
                 "blocking threshold unless you justify it: add \"duplicate_justifications\": [{\"symbol\": \"<matched symbol>\", "
                 "\"reason\": \"<why it cannot be reused>\"}] to your reply.")
    return "\n".join(lines) + "\n"


def implementation_prompt(story: dict[str, Any], allowed: list[str], feedback: list[str]) -> str:
    def bullets(items: list[str]) -> str:
        return "\n".join(f"- {item}" for item in items) or "- (none)"

    text = (
        f"You are {AGENT}. Implement story {story['story_id']} of the approved plan inside this worktree.\n"
        f"Title: {story['title']}\nComponent: {story['component_id']}\nDescription: {story.get('description', '')}\n"
        + contract_section(story.get("approved_contract") or [])
        + engineering_section(story)
        + f"Todos:\n{bullets(story['todos'])}\nAcceptance criteria:\n{bullets(story['acceptance_criteria'])}\n"
        f"Definition of done:\n{bullets(story['definition_of_done'])}\n"
        f"You may create or change files only under: {', '.join(allowed)}.\n"
        "Write tests that exercise real dependencies. Do not introduce mocks, stubs or fakes of the system under test or its "
        "dependencies; any new mock fails the story. You cannot run commands: Dridh runs the project's tests after you finish.\n"
        "Other stories add tests beside yours: name test files after what this story does, and leave package markers (for example "
        "tests/__init__.py) empty, so that two stories never write different text in the same file.\n"
        + flow_rules(story.get("flows") or [])
        + "Reply with exactly one JSON object and nothing else:\n"
        + ('{"status": "DONE" or "BLOCKED", "summary": "one sentence", "files_changed": ["relative/path"]'
           + (', "flows": [{"id": "<flow ID>", "status": "IMPLEMENTED" or "CHANGED" or "NOT_DONE", "note": "..."}]' if story.get("flows") else "")
           + "}\n")
        + "Report BLOCKED with a reason if you cannot complete the story. If it needs a file outside the paths above, do not "
          "change it: report BLOCKED and add \"ownership_request\": {\"paths\": [\"relative/path\"], \"reason\": \"...\"}."
    )
    if story.get("ci_findings"):
        text += ("\nThis story's pull request failed its required checks on GitHub. Fix only what these failures require, "
                 "keep the story's scope, and do not weaken or remove tests:\n" + bullets(story["ci_findings"]) + "\n")
    if story.get("review_notes"):
        text += "\nA human reviewer asked for changes to your earlier work on this story:\n" + bullets(story["review_notes"]) + "\n"
    if feedback:
        text += "\nThe previous attempt failed these checks; fix only these issues:\n" + bullets(feedback)
    return text


# The repository of the story the current task runs. Each story runs as its own asyncio task, so parallel stories in
# different repositories each see their own; ``None`` is the project itself (the anchor).
_REPOSITORY: contextvars.ContextVar[str | None] = contextvars.ContextVar("dridh_story_repository", default=None)


class StoryRunner:
    def __init__(self, workspace: WorkspaceInfo, runner: AgentRunner, settings: ExecutionConfig, *, model: str | None = None) -> None:
        self.workspace, self.runner, self.settings, self.model = workspace, runner, settings, model
        self._managers: dict[str | None, WorktreeManager] = {None: WorktreeManager(workspace.project_root)}
        self._test_commands: dict[str | None, list[str] | None] = {None: settings.test_command}
        self._flag_cache: dict[str, dict[str, bool] | None] = {}
        self._last_failure: dict[tuple[str, str], dict[str, str]] = {}

    @property
    def worktrees(self) -> WorktreeManager:
        """The worktree manager of the current story's repository (its worktrees live under the anchor)."""
        name = _REPOSITORY.get()
        if name not in self._managers:
            from dridh.workspace.repositories import get, worktree_root

            repository = get(self.workspace, name)
            self._managers[name] = WorktreeManager(repository.root, worktree_root(self.workspace, repository)) if not repository.anchor else self._managers[None]
            self._test_commands[name] = list(repository.test_command) if repository.test_command else (None if not repository.anchor else self.settings.test_command)
        return self._managers[name]

    def _test_command(self) -> list[str] | None:
        self.worktrees  # noqa: B018 - loads the repository's settings
        return self._test_commands.get(_REPOSITORY.get())

    def _store(self) -> StateStore:
        return StateStore(self.workspace.state_db, self.workspace.workspace_id)

    async def execute(self, run: dict[str, Any], story: dict[str, Any], prerequisite_commits: list[str], baseline: str | None = None) -> StoryOutcome:
        token = _REPOSITORY.set(None if self._is_anchor(story.get("repository")) else story["repository"])
        try:
            return await self._execute(run, story, prerequisite_commits, baseline)
        finally:
            _REPOSITORY.reset(token)

    async def _execute(self, run: dict[str, Any], story: dict[str, Any], prerequisite_commits: list[str], baseline: str | None) -> StoryOutcome:
        story_id = story["story_id"]
        branch = story_branch(run["id"], story_id)
        worktree_id = f"exec-{run['id'][:8]}-{story_id.lower()}"
        resolved: list[str] = []
        try:
            info = await self._prepare_resolved(resolved, worktree_id, story_id, branch, prerequisite_commits, baseline)
        except DridhError as exc:
            reason = [f"Worktree preparation failed: {exc.message}", *[str(item)[:300] for item in (exc.details or ())][:3]]
            attempt = self._start_attempt(run["id"], story_id, "REPAIR" if story.get("ci_findings") else "IMPLEMENT")
            self._finish(attempt, "FAILED", None, {"worktree_error": reason})  # a blocked story must always say why
            return StoryOutcome(story_id, False, None, branch, 1, reason)
        self._record_workspace(story_id, worktree_id, info, branch)
        story = {**story, "flows": self._flows(story_id)}
        allowed = list(story["file_ownership"]) + list(TEST_DIRECTORIES)
        findings: list[str] = []
        session_id: str | None = None
        ci_repair = bool(story.get("ci_findings"))
        head_before = (await asyncio.to_thread(self.worktrees._git, "rev-parse", "HEAD", cwd=info.path)) if ci_repair else None  # noqa: SLF001
        total = self.settings.max_repair_attempts + 1
        asked_before: list[str] = []
        for number in range(1, total + 1):
            kind = "IMPLEMENT" if number == 1 and not ci_repair else "REPAIR"
            attempt = self._start_attempt(run["id"], story_id, kind)
            evidence: dict[str, Any] = {"kind": kind, **({"trigger": "CI", "ci_round": story.get("ci_round")} if ci_repair else {}),
                                        **({"merge_resolved": resolved} if resolved else {})}
            try:
                result = await self.runner.run(
                    agent=AGENT, prompt=implementation_prompt(story, allowed, findings), session_id=session_id, model=self.model,
                    title=f"Dridh Executor {story_id}", worktree_path=info.path,
                )
                session_id = getattr(result, "session_id", None) or session_id
                report = parse_worker_result(result.text)
                document = extract_json_object(result.text) or {}
                flow_report, report_findings = check_report(document.get("flows"), [f["id"] for f in story["flows"]])
                justified = [{"symbol": str(item["symbol"])[:200], "reason": str(item["reason"])[:500]}
                             for item in (document.get("duplicate_justifications") or [])[:20]
                             if isinstance(item, dict) and str(item.get("symbol") or "").strip() and str(item.get("reason") or "").strip()]
                story = {**story, "duplicate_justifications": justified}
            except AgentRunError as exc:
                findings = [f"Agent run failed: {exc.message}"]
                interrupted = {"interrupted": "the run was paused or stopped"} if exc.code == AgentErrorCode.CANCELLED else {}
                self._finish(attempt, "FAILED", None, {**evidence, "agent_error": exc.to_dict(), **interrupted})
                return StoryOutcome(story_id, False, None, branch, number, findings)  # provider failures are never repaired
            except DridhError as exc:
                findings = [exc.message, *[str(item) for item in (exc.details or ())][:3]]
                self._finish(attempt, "FAILED", None, {**evidence, "contract": findings})
                continue
            evidence["summary"] = report.summary
            if report.status != "DONE":
                request = self._ownership_request(run, story_id, extract_json_object(result.text) or {})
                if request:
                    evidence["ownership_request"] = request
                self._finish(attempt, "FAILED", None, {**evidence, "blocked": report.summary})
                return StoryOutcome(story_id, False, None, branch, number, [f"The agent reported BLOCKED: {report.summary}"], report.summary)
            if report_findings:  # an invalid flow report is repaired like a failing check, before any test runs
                findings = report_findings
                self._finish(attempt, "FAILED", None, {**evidence, "findings": findings})
                stop = await asyncio.to_thread(self._converging, run["id"], story_id, number, findings, info.path)
                if stop:
                    findings = [*findings, stop]
                    break
                continue
            evidence["flow_report"] = flow_report
            try:
                findings, commit = await self._verify(worktree_id, info.path, story, allowed, story_id, evidence, self._original_base(worktree_id, info.base_commit), run_id=run["id"])
            except DridhError as exc:  # e.g. Git cannot commit: an environment problem the agent cannot repair
                reason = [f"Dridh could not verify or commit the story: {exc.message}", *[str(item)[:300] for item in (exc.details or ())][:3]]
                self._finish(attempt, "FAILED", None, {**evidence, "environment_error": reason})
                return StoryOutcome(story_id, False, None, branch, number, reason)
            if not findings and ci_repair and commit == head_before:
                findings = ["The repair produced no new commit, so the pull request is unchanged; change the code the failing checks cover."]
            if not findings:
                asked_before = findings = await self._reviewed(story, info.path, self._original_base(worktree_id, info.base_commit), evidence, asked_before)
                stuck = bool(findings) and number < total and await asyncio.to_thread(self._converging, run["id"], story_id, number, findings, info.path)
                if findings and (number == total or stuck):  # no try is left, or another one changes nothing: the tests pass, so a person decides about it with the lot
                    evidence["review"]["open"], findings = findings, []
            if not findings:
                from dridh.jev.checkpoints import run_checkpoint

                evidence["jev"] = await asyncio.to_thread(
                    run_checkpoint, self.workspace, stage="executor", subject_id=f"{run['id']}:{story_id}", agent_id=AGENT,
                    session_id=session_id, summary=(
                        f"Story {story_id}: {story['title']}. Acceptance criteria: {len(story['acceptance_criteria'])}; changed files: "
                        f"{len(evidence.get('changed_files', []))}; project tests passed; no new mocks; attempt {number}."),
                    metadata={"source_revision_sha": commit})
                evidence["ledger_drafts"] = self._draft_deviations(story_id, flow_report, evidence)
                self._finish(attempt, "PASSED", commit, evidence)
                self._record_risk(run, attempt, evidence)
                self._record_gate(story_id, commit, evidence)
                return StoryOutcome(story_id, True, commit, branch, number, [], report.summary)
            self._finish(attempt, "FAILED", None, {**evidence, "findings": findings})
            if "review" in evidence:
                continue  # the Reviewer's points: whether another repair makes sense was looked at above
            if any(item.startswith(("No test command", "DEPENDENCY_REVIEW_REQUIRED")) for item in findings):
                break  # nothing the agent can repair: a setting, or a person's review
            stop = await asyncio.to_thread(self._converging, run["id"], story_id, number, findings, info.path)
            if stop:
                findings = [*findings, stop]
                break
        return StoryOutcome(story_id, False, None, branch, number, findings)

    def _is_anchor(self, name: str | None) -> bool:
        if name is None:
            return True
        from dridh.workspace.repositories import anchor_name

        return name == anchor_name(self.workspace)

    def discard(self, run: dict[str, Any], story_id: str, repository: str | None = None) -> dict[str, Any]:
        token = _REPOSITORY.set(None if self._is_anchor(repository) else repository)
        try:
            return self._discard(run, story_id)
        finally:
            _REPOSITORY.reset(token)

    def _discard(self, run: dict[str, Any], story_id: str) -> dict[str, Any]:
        """Remove the story's worktree and branch (a human decision) without losing work.

        Uncommitted changes are saved on a recovery ref first, and the branch tip is pinned on another before the branch is deleted.
        Attempts stay on record. Returns what was kept so the human can restore it.
        """
        worktree_id = f"exec-{run['id'][:8]}-{story_id.lower()}"
        branch = story_branch(run["id"], story_id)
        kept: dict[str, Any] = {"snapshot": None, "branch_tip": None}
        removed = self.worktrees.cleanup(worktree_id, force=True, reason=f"discard {story_id}")
        kept["snapshot"] = removed["snapshot"]
        try:
            tip = self.worktrees._git("rev-parse", "--verify", branch)  # noqa: SLF001
            kept["branch_tip"] = {"ref": self.worktrees.keep_ref(worktree_id, "branch-tip", tip), "commit": tip}
            self.worktrees._git("branch", "-D", branch)  # noqa: SLF001
        except DridhError:
            pass  # the branch did not exist
        self.worktrees.discard_integration(f"int-{worktree_id}")  # the merge it was built on: made again from the approved stories
        with self._store() as store, store.transaction() as connection:
            repo = ExecutionRepository(connection, self.workspace.workspace_id)
            repo.record_worktree(worktree_id=worktree_id, path=str(self.worktrees.managed_root / worktree_id), story_id=story_id, status="CLEANED")
            repo.record_branch(branch_id=f"branch-{worktree_id}", name=branch, story_id=story_id, status="DELETED")
        return kept

    # ----------------------------------------------------------------- helpers

    def _flows(self, story_id: str) -> list[dict[str, Any]]:
        from dridh.ledger.flows import flows_for_story

        with self._store() as store:
            flows = flows_for_story(store.read(), self.workspace.workspace_id, story_id)
        from dridh.designer.service import worked_examples

        examples = worked_examples(self.workspace) if flows else {}
        return [{**flow, "example": examples[flow["id"]]} if flow["id"] in examples else flow for flow in flows]

    def _draft_deviations(self, story_id: str, flow_report: dict[str, dict[str, str]], evidence: dict[str, Any]) -> list[str]:
        """Write the flows reported CHANGED or NOT_DONE to the ledger as drafts awaiting a human decision. A failure is
        recorded, not raised: the delivery check then still blocks, because the deviation has no ledger entry."""
        from dridh.ledger.drafts import add_drafts, drafts_from_report
        from dridh.ledger.flows import still_open_elsewhere

        drafts = drafts_from_report(story_id, flow_report)
        if drafts:
            # A flow this story did not build, or built only its own layer of, is not a deviation while another story that owns it
            # can still build the rest (or already did): a store story need not build its pages. The last owner's report decides.
            with self._store() as store:
                connection = store.read()
                deferred = [d["flow"] for d in drafts
                            if still_open_elsewhere(connection, self.workspace.workspace_id, story_id, d["flow"], changed=d["status"] != "NOT_DONE")]
            if deferred:
                evidence.setdefault("warnings", []).extend(  # not a decision yet, and never silent
                    f"{flow} is built only in part here, or differently: {str((flow_report.get(flow) or {}).get('note') or 'no note')[:300]}"
                    for flow in deferred if (flow_report.get(flow) or {}).get("status") == "CHANGED")
                evidence.setdefault("deferred_to_other_stories", deferred)
                drafts = [d for d in drafts if d["flow"] not in deferred]
        if not drafts:
            return []
        try:
            return add_drafts(self.workspace, drafts)["written"]
        except DridhError as exc:
            evidence.setdefault("warnings", []).append(f"The deviations could not be written to the ledger: {exc.message}")
            return []

    def _prepare(self, worktree_id: str, story_id: str, branch: str, prerequisites: list[str], baseline: str | None = None) -> Any:
        if baseline:  # delivery is on: start from the verified, pushed integration commit
            return self.worktrees.allocate_from_commit(worktree_id, story_id, baseline, branch)
        if prerequisites:
            base = self.worktrees.integrate_prerequisites(f"int-{worktree_id}", prerequisites)
            return self.worktrees.allocate_from_commit(worktree_id, story_id, base, branch)
        return self.worktrees.allocate(worktree_id, story_id, branch)

    async def _prepare_resolved(self, resolved: list[str], *args: Any) -> Any:
        """The story's worktree on top of the stories it needs. Where those changed the same lines, the Executor resolves it."""
        while True:
            try:
                return await asyncio.to_thread(self._prepare, *args)
            except MergeConflict as conflict:
                resolved += await self._resolve(conflict)  # commits that merge, or raises: the loop ends

    async def merge_resolved(self, worktree: Path, commit: str, message: str) -> list[str]:
        """Merge a commit; where both sides changed the same lines the Executor resolves it. Returns the files it resolved."""
        try:
            await asyncio.to_thread(self.worktrees.merge, worktree, commit, message)
            return []
        except MergeConflict as conflict:
            return await self._resolve(conflict)

    async def _resolve(self, conflict: MergeConflict) -> list[str]:
        """Let the Executor finish a conflicted merge: only the files in conflict, no marker left, both sides kept. Two tries;
        then the merge is undone and the story says which files need a person."""
        git, session_id, problem = self.worktrees._git, None, ""  # noqa: SLF001
        binary = [name for name in conflict.files if not (conflict.worktree / name).is_file()]
        for _ in range(0 if binary else 2):
            try:
                result = await self.runner.run(agent=AGENT, prompt=conflict_prompt(conflict.files, problem), session_id=session_id, model=self.model,
                                               title="Dridh: two stories changed the same lines", worktree_path=conflict.worktree)
            except AgentRunError as error:
                problem = f"Agent run failed: {error.message}"
                break
            session_id = getattr(result, "session_id", None) or session_id
            left = [name for name in conflict.files if CONFLICT_MARK.search((conflict.worktree / name).read_text(encoding="utf-8", errors="replace"))]
            if left:
                problem = f"Conflict markers are still in: {', '.join(left)}."
                continue
            await asyncio.to_thread(git, "add", "--", *conflict.files, cwd=conflict.worktree)
            other = [name for name in (await asyncio.to_thread(git, "diff", "--name-only", cwd=conflict.worktree)).splitlines() if name]
            if other:
                await asyncio.to_thread(git, "checkout", "--", *other, cwd=conflict.worktree)  # it may change the files in conflict only
            await asyncio.to_thread(git, "clean", "-fdq", cwd=conflict.worktree)  # a worktree of Dridh's own: nothing in it is a person's
            await asyncio.to_thread(git, "commit", "-q", "--no-edit", cwd=conflict.worktree)
            return list(conflict.files)
        await asyncio.to_thread(self.worktrees.abandon_merge, conflict.worktree)
        raise DridhError(ErrorCode.WORKER_FAILED, "Two stories changed the same lines and the conflict could not be resolved.",
                         details=(f"Files: {', '.join(conflict.files[:8])}", problem or "One of them is deleted on one side."),
                         recovery="Send it back for rework to try again; your note is read.")

    async def _reviewed(self, story: dict[str, Any], path: Path, base: str, evidence: dict[str, Any], earlier: list[str]) -> list[str]:
        """The Reviewer reads the story's whole change. What must be fixed uses one of the story's repair tries, like a failing test."""
        diff = await asyncio.to_thread(self.worktrees._git, "diff", base, "HEAD", cwd=path)  # noqa: SLF001
        asked = {key: story.get(key) for key in ("story_id", "title", "description", "acceptance_criteria", "definition_of_done", "flows", "approved_contract")}
        work = diff if len(diff) <= second_look.MAX_DIFF else diff[:second_look.MAX_DIFF] + "\n(The change is longer; this is its first part.)"
        reply = await second_look.look(self.runner, "story", asked, work, earlier, workspace=self.workspace, path=path)
        evidence["review"] = {"summary": reply["summary"], "must_fix": reply["must_fix"], "consider": reply["consider"]}
        return list(reply["must_fix"])

    async def _verify(self, worktree_id: str, path: Path, story: dict[str, Any], allowed: list[str],
                      story_id: str, evidence: dict[str, Any], base_commit: str, *, run_id: str) -> tuple[list[str], str | None]:
        git = self.worktrees._git  # noqa: SLF001 - the manager is this package's own worktree primitive
        await asyncio.to_thread(self.worktrees.exclude_test_byproducts)
        await asyncio.to_thread(git, "add", "-A", cwd=path)
        await asyncio.to_thread(self.worktrees.unstage_test_byproducts, path)
        changed = [line for line in (await asyncio.to_thread(git, "diff", "--cached", "--name-only", "HEAD", cwd=path)).splitlines() if line]
        evidence["changed_files"] = changed
        findings: list[str] = []
        committed = [line for line in (await asyncio.to_thread(git, "diff", "--name-only", base_commit, "HEAD", cwd=path)).splitlines() if line]
        if not changed and not committed:  # a reworked story may already carry its earlier commits
            findings.append("The story produced no file changes.")
        protected = [item for item in changed if PROTECTED.search(item)]
        if protected:
            findings.append(f"Protected files were changed: {', '.join(protected[:5])}.")
        outside = [] if (not story["file_ownership"] and story.get("infrastructure")) else paths_within(tuple(allowed), tuple(changed))
        if outside:
            findings.append(f"Files outside the story's ownership were changed: {', '.join(outside[:5])}.")
        diff = await asyncio.to_thread(git, "diff", "--cached", "HEAD", cwd=path)
        # A WireMock exception approves a dependency for the whole file, so the file's real text is read from the
        # worktree (the diff only carries the context lines); a deleted or unreadable file falls back to the diff.
        texts = {}
        for relative in wiremock_added_files(diff):
            try:
                texts[relative] = (path / relative).read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
        scan = scan_new_mocks(diff, wiremock_exceptions=self._wiremock_exceptions(story), file_texts=texts)
        mocks = scan["findings"]
        if mocks:
            findings.append(f"New mocks are not allowed (use real dependencies): {mocks[0]}")
        evidence["new_mocks"] = mocks[:5]
        if scan["wiremock_allowed"]:
            evidence["wiremock_allowed"] = scan["wiremock_allowed"][:5]
        quality = test_quality_warnings(diff)
        if quality:
            evidence.setdefault("warnings", []).extend(quality[:10])
        # Engineering rules (Standards 2.4.0): architecture and duplicates before the tests; a design that defines
        # none reports "not defined" and changes nothing.
        engineering = await asyncio.to_thread(self._engineering, path, story, changed, diff, "pre")
        evidence["engineering"] = engineering["checks"]
        findings += engineering["findings"]
        evidence.setdefault("warnings", []).extend(engineering["warnings"])
        if findings:
            return findings, None
        held = await asyncio.to_thread(self._dependency_hold, path, run_id, story_id, changed)
        if held:
            return held, None
        command = self._test_command() or detect_test_command(path)
        if command is None:
            return ["No test command was recognised for this project; set execution.test_command."], None
        test = await self._run_tests(command, path, run_id=run_id, story_id=story_id, worktree_id=worktree_id)
        evidence["tests"] = test
        skipped = skipped_tests(str(test.get("output") or ""))
        if skipped:  # never a failure (skips can be legitimate), but the reviewer must see it
            test["skipped"] = skipped
            evidence.setdefault("warnings", []).append(
                f"{skipped} test(s) were skipped. Check that none of them is this story's acceptance test before approving.")
        if test.get("infrastructure_failure"):
            return [f"The test environment failed, not the code (tests did not run): {str(test['output'])[-800:]}"], None
        if not test["passed"]:
            reason = "timed out" if test["timed_out"] else f"exited {test['exit_code']}"
            return [f"Tests ({' '.join(command)}) {reason}: {str(test['output'])[-800:]}"], None
        # Invariants, interface contracts (from the passing tests) and the measured proxies.
        engineering = await asyncio.to_thread(self._engineering, path, story, changed, diff, "post", test)
        evidence["engineering"] = {**evidence.get("engineering", {}), **engineering["checks"]}
        findings += engineering["findings"]
        evidence.setdefault("warnings", []).extend(engineering["warnings"])
        if findings:
            return findings, None
        if story.get("flows"):  # each flow reported IMPLEMENTED must be proven by a passing test named for it
            proof = prove([f["id"] for f in story["flows"]], test, path)
            evidence["flow_proof"] = proof
            unproven = unproven_claims(evidence.get("flow_report") or {}, proof)
            if unproven:
                return unproven, None
            built = [f for f in story["flows"] if ((evidence.get("flow_report") or {}).get(f["id"]) or {}).get("status") == "IMPLEMENTED"]
            evidence.setdefault("warnings", []).extend(await asyncio.to_thread(unused_examples, built, path))
        risk = await asyncio.to_thread(self._classify_risk, path, run_id)
        evidence["risk"] = risk.to_dict()
        if risk.outcome == "BLOCKED":  # e.g. a secret committed: the agent repairs it like any failing check
            return [f"Blocked by risk rule {item['rule']}: {item['reason']} ({item['path'] or 'design'})."
                    for item in risk.matched if item["outcome"] == "BLOCKED"], None
        commit = await asyncio.to_thread(self.worktrees.commit_changes, worktree_id, f"{story_id}: {story['title']}"[:200])
        return [], commit

    def _ownership_request(self, run: dict[str, Any], story_id: str, reply: dict[str, Any]) -> dict[str, Any] | None:
        """A BLOCKED report may ask for paths outside the story. Dridh records the request for a person (never grants it)."""
        raw = reply.get("ownership_request")
        if not isinstance(raw, dict):
            return None
        paths = [str(p)[:300] for p in raw.get("paths", []) if isinstance(p, str) and p.strip()][:20]
        if not paths:
            return None
        import json as _json

        from dridh.notifications.inbox import notify
        from dridh.state.store import utc_now

        request = {"run_id": run["id"], "story_id": story_id, "paths": paths, "reason": str(raw.get("reason", ""))[:1000]}
        key = f"ownership:{run['id']}:{story_id}:{hashlib.sha256(_json.dumps(paths).encode()).hexdigest()[:16]}"
        with self._store() as store, store.transaction() as connection:
            connection.execute(
                "INSERT OR IGNORE INTO automation_event(event_id,workspace_id,feature_id,kind,idempotency_key,payload,created_at) "
                "VALUES(?,?,?,'OWNERSHIP_REQUEST',?,?,?)",
                (str(uuid.uuid4()), self.workspace.workspace_id, run["feature_id"], key, _json.dumps(request, sort_keys=True), utc_now()))
        notify(self.workspace, feature_id=run["feature_id"], severity="ACTION_REQUIRED", kind="OWNERSHIP_REQUEST",
               title=f"{story_id} asks to change files outside its ownership",
               message=f"{story_id} needs {', '.join(paths[:3])}: {request['reason'][:200]}. Re-plan or rework the story.",
               details=request, idempotency_key=key)
        return request

    def _engineering(self, path: Path, story: dict[str, Any], changed: list[str], diff: str, stage: str,
                     test: dict[str, Any] | None = None) -> dict[str, Any]:
        """One stage of the engineering checks, with the workspace connection the code index lives in."""
        from dridh.engineering import exceptions as engineering_exceptions
        from dridh.executor.engineering_checks import run_checks

        with self._store() as store:
            accepted = engineering_exceptions.accepted_map(store.read(), self.workspace.workspace_id)
            outcome = run_checks(store.read(), workspace_id=self.workspace.workspace_id,
                                 project_root=self.workspace.project_root, worktree=path, changed=changed,
                                 diff_text=diff, story=story, stage=stage, test=test, accepted=accepted)
        return {"findings": outcome.findings, "warnings": outcome.warnings, "checks": outcome.checks}

    def _wiremock_exceptions(self, story: dict[str, Any]) -> list[WireMockException]:
        """The approved Table 15 WIREMOCK_EXCEPTION phases that cover this story's component or use cases, with the
        dependency, expiry and owner their environment text documents. A line is allowed only by an unexpired one."""
        component = str(story.get("component_id") or "")
        use_cases = [str(item) for item in story.get("use_case_ids") or []]
        sql = ("SELECT DISTINCT tp.test_phase_id, tp.environment FROM test_phase tp WHERE tp.workspace_id=? AND "
               "tp.dependency_mode='WIREMOCK_EXCEPTION' AND tp.status<>'NOT_APPLICABLE' AND ("
               "tp.test_phase_id IN (SELECT test_phase_id FROM test_phase_component WHERE workspace_id=? AND component_id=?)")
        args: list[Any] = [self.workspace.workspace_id, self.workspace.workspace_id, component]
        if use_cases:
            sql += (f" OR tp.test_phase_id IN (SELECT test_phase_id FROM test_phase_use_case WHERE workspace_id=? AND "
                    f"use_case_id IN ({', '.join('?' for _ in use_cases)}))")
            args += [self.workspace.workspace_id, *use_cases]
        sql += ")"
        found = []
        with self._store() as store:
            for row in store.read().execute(sql, args):
                environment = row["environment"] or ""
                dependency = _environment_value(environment, "dependency")
                if not dependency:
                    continue  # the planner refuses this; an older record without one allows nothing
                found.append(WireMockException(row["test_phase_id"], dependency, _environment_value(environment, "expires"),
                                               _environment_value(environment, "owner"), _environment_value(environment, "contract")))
        return found

    def _dependency_hold(self, path: Path, run_id: str, story_id: str, changed: list[str]) -> list[str]:
        """post_approval: a dependency change waits for a person before the tests install it (automation/dependencies.py)."""
        from dridh.automation import dependencies
        from dridh.automation.settings import post_approval
        from dridh.risk.engine import is_dependency_change

        paths = [item for item in changed if is_dependency_change(item)]
        if not paths or not post_approval(self.workspace):
            return []
        diff = self.worktrees._git("diff", "--cached", "HEAD", "--", *paths, cwd=path)  # noqa: SLF001
        if dependencies.approved(self.workspace, run_id, story_id, dependencies.diff_digest(diff)):
            return []
        with self._store() as store:
            feature_id = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)["feature_id"]
        dependencies.request(self.workspace, feature_id=feature_id, run_id=run_id, story_id=story_id, paths=paths, diff=diff)
        return [f"{dependencies.FINDING}: {', '.join(paths[:5])} changed. A person must review the dependency change "
                f"(dridh automation dependency {run_id} {story_id}); then rework the story."]

    def _classify_risk(self, path: Path, run_id: str):  # type: ignore[no-untyped-def]
        """The fixed risk rules over the actual staged change and the approved design's risk flags."""
        from dridh.risk.engine import classify, parse_name_status

        git = self.worktrees._git  # noqa: SLF001
        changes = parse_name_status(git("diff", "--cached", "--name-status", "-M", "HEAD", cwd=path),
                                    git("diff", "--cached", "--raw", "-M", "HEAD", cwd=path))
        return classify(changes, self._risk_flags(run_id))

    def _risk_flags(self, run_id: str) -> dict[str, bool] | None:
        """The approved design's risk flags for this run's plan; None (unknown, so human review) when unreadable."""
        if run_id not in self._flag_cache:
            try:
                from dridh.contract.approved_contract import feature_contract

                with self._store() as store:
                    session = RunRepository(store.read(), self.workspace.workspace_id).get_run(run_id)["planner_session_id"]
                self._flag_cache[run_id] = feature_contract(self.workspace, session)["risk_flags"]
            except DridhError:
                self._flag_cache[run_id] = None
        return self._flag_cache[run_id]

    def _record_risk(self, run: dict[str, Any], attempt_id: str, evidence: dict[str, Any]) -> None:
        risk = evidence.get("risk")
        if not risk:
            return
        import json as _json

        with self._store() as store, store.transaction() as connection:
            connection.execute(
                "INSERT INTO risk_decision(id,workspace_id,feature_id,subject_kind,subject_id,policy_version,outcome,matched_rules,"
                "evidence_json,created_at) VALUES(?,?,?,'STORY_ATTEMPT',?,?,?,?,?,datetime('now'))",
                (str(uuid.uuid4()), self.workspace.workspace_id, run["feature_id"], attempt_id, risk["policy_version"], risk["outcome"],
                 _json.dumps([item["rule"] for item in risk["matched"]]), _json.dumps(risk["matched"], sort_keys=True)))

    async def _run_tests(self, command: list[str], path: Path, *, run_id: str, story_id: str, worktree_id: str | None) -> dict[str, Any]:
        """Run the story's tests in a container when configured and possible, else on the host. The stories together (combine.py)
        belong to no story's worktree: ``worktree_id`` is then ``None``."""
        from dridh.executor import containers as c

        config = self.settings.containers
        timeout = self.settings.test_timeout_seconds
        if config.mode == "off":
            return {**await run_test_command(command, path, timeout=timeout), "containers": {"mode": "host", "reason": "execution.containers.mode is off"}}
        available, detail = await c.docker_available()
        kind = c.project_kind(command)
        image = config.image or c.DEFAULT_IMAGES.get(kind or "")
        if not available or image is None:
            reason = detail if not available else "no container image is known for this project; set execution.containers.image"
            if config.mode == "docker":
                return {"command": command, "passed": False, "exit_code": None, "timed_out": False, "infrastructure_failure": True,
                        "output": f"execution.containers.mode is docker but {reason}.", "containers": {"mode": "refused", "reason": reason}}
            return {**await run_test_command(command, path, timeout=timeout), "containers": {"mode": "host", "reason": reason}}
        plan = c.ContainerPlan(
            image=image, setup=config.setup if config.setup is not None else c.default_setup(kind, path, command), command=command,
            compose_file=c.find_compose_file(path, config.compose_file), memory=config.memory, cpus=config.cpus,
            docker_socket=config.docker_socket, names=c.environment_names(self.workspace.workspace_id, run_id, story_id),
            labels=c.labels(self.workspace.workspace_id, run_id, story_id))
        self._record_environment(plan, story_id, worktree_id, "RUNNING", {})
        result = await c.run_in_container(plan, path, timeout=timeout)
        record = result.get("containers", {})
        self._record_environment(plan, story_id, worktree_id, "CLEANED" if record.get("cleanup") is not None else record.get("status", "FAILED"), record)
        return result

    def _record_environment(self, plan: Any, story_id: str, worktree_id: str | None, status: str, record: dict[str, Any]) -> None:
        with self._store() as store, store.transaction() as connection:
            ExecutionRepository(connection, self.workspace.workspace_id).record_docker_environment(
                environment_id=plan.names["id"], compose_project=plan.names["project"], network_name=record.get("network") or plan.names["network"],
                story_id=story_id, worktree_id=worktree_id, status=status, image_digest=record.get("image_digest"),
                evidence={**record, "result": record.get("status")})

    def _original_base(self, worktree_id: str, fallback: str) -> str:
        """The commit the story's worktree was first created from (a reused worktree reports its current HEAD)."""
        with self._store() as store:
            row = store.read().execute("SELECT base_sha FROM worktree WHERE id=? AND workspace_id=?", (worktree_id, self.workspace.workspace_id)).fetchone()
        return (row["base_sha"] if row and row["base_sha"] else fallback)

    def _record_workspace(self, story_id: str, worktree_id: str, info: Any, branch: str) -> None:
        with self._store() as store, store.transaction() as connection:
            repo = ExecutionRepository(connection, self.workspace.workspace_id)
            repo.record_branch(branch_id=f"branch-{worktree_id}", name=branch, story_id=story_id, base_ref=info.base_commit)
            repo.record_worktree(worktree_id=worktree_id, path=str(info.path), story_id=story_id,
                                 branch_id=f"branch-{worktree_id}", base_sha=info.base_commit)

    def _start_attempt(self, run_id: str, story_id: str, kind: str) -> str:
        with self._store() as store, store.transaction() as connection:
            return RunRepository(connection, self.workspace.workspace_id).start_attempt(
                run_id=run_id, story_id=story_id, kind=kind, actor=ACTOR)["id"]

    def _converging(self, run_id: str, story_id: str, number: int, findings: list[str], path: Path) -> str | None:
        """Stop a repair loop that repeats the same failure or makes no change (automation.repair), instead of spending every
        attempt on what an agent evidently cannot repair."""
        from dridh.automation import repair

        diff_digest = hashlib.sha256(self.worktrees._git("diff", "HEAD", cwd=path).encode()).hexdigest()  # noqa: SLF001
        key = (run_id, story_id)
        decision = repair.verdict(findings, diff_digest, self._last_failure.get(key))
        repair.record(self.workspace, run_id=run_id, story_id=story_id, attempt=number, findings=findings,
                      diff_digest=diff_digest, decision=decision)
        self._last_failure[key] = {"fingerprint": repair.fingerprint(findings), "diff_digest": diff_digest}
        if decision == "NO_PROGRESS":
            return "Stopped early: the repair changed nothing and the same checks still fail; a person needs to look."
        if decision == "REPEATED_FAILURE":
            return "Stopped early: the same failure repeated after a repair; a person needs to look."
        return None

    def _finish(self, attempt_id: str, status: str, commit: str | None, evidence: dict[str, Any]) -> None:
        with self._store() as store, store.transaction() as connection:
            RunRepository(connection, self.workspace.workspace_id).finish_attempt(
                attempt_id, status=status, commit_sha=commit, evidence=evidence, actor=ACTOR)

    def _record_gate(self, story_id: str, commit: str | None, evidence: dict[str, Any]) -> None:
        with self._store() as store, store.transaction() as connection:
            ExecutionRepository(connection, self.workspace.workspace_id).record_gate(
                gate_id=str(uuid.uuid4()), story_id=story_id, gate="TESTS_PASSED", status="PASS",
                evidence={"tests": evidence.get("tests", {}).get("command"), "changed_files": evidence.get("changed_files")},
                revision_sha=commit)
