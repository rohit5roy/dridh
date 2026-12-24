"""From the first story to the finished program in the person's folder, with a scripted agent and real Git.

Each test is something that stopped a real run: Dridh's own files in a story's folder, a repository without a commit, two
stories that wrote the same file, stories that were never tested together, and a program that never reached the folder.
Unlike the other executor tests, the project does not ignore ``.opencode``: a person's project does not either.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.executor.combine import COMBINED, Combiner, latest, view
from dridh.state.lifecycle import LifecycleRepository
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore
from tests.e2e.planner_test_helpers import seed_approved_baseline
from tests.integration.test_executor_controller import PASSING_TEST, FakePlanner, ScriptedAgent, _controller, _git, _good, _run, _story, approve, finish


@pytest.fixture()
def project(tmp_path: Path):
    info, _session = seed_approved_baseline(tmp_path / "project")
    _git(info.project_root, "init", "-q", "-b", "main")
    _git(info.project_root, "config", "user.email", "t@example.com")
    _git(info.project_root, "config", "user.name", "t")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        feature = LifecycleRepository(connection, info.workspace_id).create(slug="orders", name="Orders", mode="new", actor="t")
    return info, feature


@pytest.fixture()
def committed(project):
    info, feature = project
    (info.project_root / "README.md").write_text("# Orders\n")
    _git(info.project_root, "add", "README.md")
    _git(info.project_root, "commit", "-q", "-m", "base")
    return info, feature


def _status_files(root: Path) -> None:
    """What the plugin of Dridh 0.17 to 0.19 wrote into every folder an agent ran in."""
    folder = root / ".opencode" / "dridh"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "mcp-live.json").write_text("[]")
    (folder / "mcp-live.alive").write_text("1")


def test_dridhs_own_status_files_never_fail_a_story(committed) -> None:
    info, feature = committed

    def script(story_id, call, root, kwargs):
        _status_files(root)
        return _good(story_id, call, root, kwargs)

    agent = ScriptedAgent(script)
    controller = _controller(info, FakePlanner([_story("ST-001")]), agent, pathfinder_checkpoint=False, checkpoint_percentages=[100])
    run = _run(info, feature)
    assert finish(controller, run["id"])["run"]["status"] == "COMPLETED"
    assert len(agent.calls) == 1  # no repair for something the agent did not do
    assert "mcp-live" not in _git(info.project_root, "show", "--name-only", "--format=", controller.status(run["id"])["attempts"][0]["commit_sha"])


def test_what_installing_the_program_generates_is_never_part_of_a_story(committed) -> None:
    """In a container the tests install the program first; pip then writes orders.egg-info. Two stories conflicted over those files."""
    info, feature = committed

    def script(story_id, call, root, kwargs):
        for folder in ("src/orders.egg-info", "orders.egg-info", ".eggs", "node_modules/left"):
            (root / folder).mkdir(parents=True, exist_ok=True)
            (root / folder / "SOURCES.txt").write_text(f"{story_id}\n")
        return _good(story_id, call, root, kwargs)

    planner = FakePlanner([_story("ST-001"), _story("ST-002"), _story("ST-003", deps=("ST-001", "ST-002"))])
    controller = _controller(info, planner, ScriptedAgent(script))
    run = _run(info, feature)
    assert finish(controller, run["id"])["run"]["status"] == "COMPLETED"
    for attempt in controller.status(run["id"])["attempts"]:
        names = _git(info.project_root, "show", "--name-only", "--format=", attempt["commit_sha"])
        assert "egg" not in names and "node_modules" not in names


def test_an_agent_that_changes_other_protected_files_is_still_refused(committed) -> None:
    info, feature = committed

    def script(story_id, call, root, kwargs):
        reply = _good(story_id, call, root, kwargs)
        (root / ".opencode").mkdir(exist_ok=True)
        (root / ".opencode" / "config.json").write_text("{}")
        return reply

    agent = ScriptedAgent(script)
    controller = _controller(info, FakePlanner([_story("ST-001")]), agent)
    run = _run(info, feature)
    result = asyncio.run(controller.drive(run["id"]))
    assert result["run"]["status"] == "PAUSED" and "ST-001" in result["run"]["pause_reason"]
    assert len(agent.calls) == 2  # the same failure twice: the third and fourth try are saved
    from dridh.ui.state import lot_view

    assert "Protected files" in lot_view(info, run["id"], 1)["stories"][0]["findings"][0]


def test_a_repository_without_a_commit_is_said_before_the_run_and_made_on_request(project) -> None:
    info, feature = project
    (info.project_root / "notes.txt").write_text("mine\n")
    controller = _controller(info, FakePlanner([_story("ST-001")]), ScriptedAgent(_good))
    assert controller.first_commit_missing()
    plan = controller.first_commit_plan()
    assert "notes.txt" in plan["left_out"] and all(name.startswith("docs/dridh/") for name in plan["files"])
    with pytest.raises(DridhError, match="no commit yet"):
        controller.challenge("orders")
    assert controller.make_first_commit()["made"] is True
    assert not controller.first_commit_missing()
    assert "notes.txt" not in _git(info.project_root, "ls-files")
    assert not any(name.startswith(".opencode") for name in _git(info.project_root, "ls-files").splitlines())
    assert controller.make_first_commit() == {"made": False}


def _writes_shared(text_by_story: dict[str, str], resolve: str | None):
    """Stories that both create tests/shared.txt; the agent resolves a conflict in it with `resolve` (None: it leaves it)."""
    seen: list[str] = []

    def script(story_id, call, root, kwargs):
        if "Git left conflict markers" in kwargs["prompt"]:
            seen.append(kwargs["prompt"])
            if resolve is not None:
                (root / "tests" / "shared.txt").write_text(resolve)
            return {"status": "DONE", "summary": "resolved", "files_changed": ["tests/shared.txt"]}
        reply = _good(story_id, call, root, kwargs)
        if story_id in text_by_story:
            (root / "tests" / "shared.txt").write_text(text_by_story[story_id])
        return reply

    return script, seen


def test_two_stories_that_wrote_the_same_lines_are_reconciled_by_an_agent(committed) -> None:
    info, feature = committed
    script, seen = _writes_shared({"ST-001": "one\n", "ST-002": "two\n"}, "one\ntwo\n")
    planner = FakePlanner([_story("ST-001"), _story("ST-002"), _story("ST-003", deps=("ST-001", "ST-002"))])
    controller = _controller(info, planner, ScriptedAgent(script))
    run = _run(info, feature)
    assert finish(controller, run["id"])["run"]["status"] == "COMPLETED"
    asyncio.run(controller.finish(run["id"], actor="t"))
    assert len(seen) == 2 and "tests/shared.txt" in seen[0]  # for ST-003's base, and for the finished program
    record = latest(info, COMBINED, run["id"])
    assert record["passed"] and record["repositories"][0]["resolved"] == ["tests/shared.txt"]


def test_a_conflict_nobody_resolved_says_which_file_and_rework_starts_clean(committed) -> None:
    info, feature = committed
    script, _ = _writes_shared({"ST-001": "one\n", "ST-002": "two\n"}, None)
    planner = FakePlanner([_story("ST-001"), _story("ST-002"), _story("ST-003", deps=("ST-001", "ST-002"))])
    controller = _controller(info, planner, ScriptedAgent(script))
    run = _run(info, feature)
    result = finish(controller, run["id"])
    assert planner.stories["ST-003"]["status"] == "BLOCKED"
    lot = next(item for item in result["lots"] if item["status"] == "AWAITING_REVIEW")
    from dridh.approvals.actions import _lot_evidence

    assert "tests/shared.txt" in _lot_evidence(info, run["id"], lot["ordinal"])  # never only "failed"
    script, _ = _writes_shared({}, "one\ntwo\n")
    controller._story_runner.runner.script = script
    approve(controller, run["id"], lot["ordinal"], "rework", "Keep both lines")
    controller.resume(run["id"], actor="t")
    assert finish(controller, run["id"])["run"]["status"] == "COMPLETED"


def test_discarding_a_story_also_discards_the_merge_it_was_built_on(committed) -> None:
    info, feature = committed
    script, _ = _writes_shared({"ST-001": "one\n", "ST-002": "two\n"}, None)
    planner = FakePlanner([_story("ST-001"), _story("ST-002"), _story("ST-003", deps=("ST-001", "ST-002"))])
    controller = _controller(info, planner, ScriptedAgent(script))
    run = _run(info, feature)
    finish(controller, run["id"])
    controller.discard_story(run["id"], "ST-003", reviewer="h")
    assert not any("st-003" in path.name for path in controller._story_runner.worktrees.managed_root.iterdir())
    assert "int-exec" not in _git(info.project_root, "branch", "--list", "*st-003*")


BREAKS_TOGETHER = "import pathlib\nimport unittest\n\n\nclass Alone(unittest.TestCase):\n    def test_alone(self):\n" \
                  "        self.assertFalse(pathlib.Path('src/st-002.py').exists())\n"


def test_the_stories_are_tested_together_and_a_failure_is_repaired(committed) -> None:
    """ST-001's test holds only while ST-002 is not there: each story passes alone, the program does not."""
    info, feature = committed
    repairs = []

    def script(story_id, call, root, kwargs):
        if "are now together" in kwargs["prompt"]:
            repairs.append(kwargs["prompt"])
            (root / "tests" / "test_alone.py").write_text(PASSING_TEST)
            return {"status": "DONE", "summary": "the test knows the other story", "files_changed": ["tests/test_alone.py"]}
        reply = _good(story_id, call, root, kwargs)
        if story_id == "ST-001":
            (root / "tests" / "test_alone.py").write_text(BREAKS_TOGETHER)
        return reply

    controller = _controller(info, FakePlanner([_story("ST-001"), _story("ST-002")]), ScriptedAgent(script))
    run = _run(info, feature)
    result = finish(controller, run["id"])
    assert result["run"]["status"] == "COMPLETED"
    asyncio.run(controller.finish(run["id"], actor="t"))
    record = latest(info, COMBINED, run["id"])
    assert record["passed"] and record["repositories"][0]["repairs"] == 1 and "test_alone" in repairs[0]
    assert view(info, feature["id"])["passed"]


def test_a_program_that_does_not_work_as_a_whole_is_not_called_finished(committed) -> None:
    info, feature = committed

    def script(story_id, call, root, kwargs):
        if "are now together" in kwargs["prompt"]:
            return {"status": "BLOCKED", "summary": "I cannot", "files_changed": []}
        reply = _good(story_id, call, root, kwargs)
        if story_id == "ST-001":
            (root / "tests" / "test_alone.py").write_text(BREAKS_TOGETHER)
        return reply

    controller = _controller(info, FakePlanner([_story("ST-001"), _story("ST-002")]), ScriptedAgent(script))
    run = _run(info, feature)
    finish(controller, run["id"])
    asyncio.run(controller.finish(run["id"], actor="t"))
    shown = view(info, feature["id"])
    assert shown["tested"] and not shown["passed"] and "do not work together" in shown["record"]["problem"]
    with pytest.raises(DridhError, match="not put together and tested"):
        Combiner(controller).hand_over(run["id"], reviewer="Asha")


def _finished(info, feature):
    controller = _controller(info, FakePlanner([_story("ST-001"), _story("ST-002")]), ScriptedAgent(_good))
    run = _run(info, feature)
    finish(controller, run["id"])
    asyncio.run(controller.finish(run["id"], actor="t"))
    return controller, run


def test_the_finished_program_is_put_in_the_persons_folder_when_they_say_so(committed) -> None:
    info, feature = committed
    controller, run = _finished(info, feature)
    assert not (info.project_root / "src").exists()  # not before
    handed = Combiner(controller).hand_over(run["id"], reviewer="Asha")
    assert handed["repositories"][0]["branch"] == "main" and handed["by"] == "human:Asha"
    assert sorted(path.name for path in (info.project_root / "src").iterdir()) == ["st-001.py", "st-002.py"]
    assert Combiner(controller).hand_over(run["id"], reviewer="Asha")["repositories"][0]["already"] is True
    assert view(info, feature["id"])["handed_over"]


def test_the_persons_own_changes_are_never_overwritten(committed) -> None:
    info, feature = committed
    controller, run = _finished(info, feature)
    (info.project_root / "src").mkdir()
    (info.project_root / "src" / "st-001.py").write_text("my own work\n")
    before = _git(info.project_root, "rev-parse", "HEAD")
    with pytest.raises(DridhError, match="nothing in your folder was changed"):
        Combiner(controller).hand_over(run["id"], reviewer="Asha")
    assert (info.project_root / "src" / "st-001.py").read_text() == "my own work\n"
    # committed on their side: the merge conflicts, is undone and said
    _git(info.project_root, "add", "src")
    _git(info.project_root, "commit", "-q", "-m", "mine")
    with pytest.raises(DridhError, match="changed the same lines"):
        Combiner(controller).hand_over(run["id"], reviewer="Asha")
    assert _git(info.project_root, "status", "--porcelain", "--untracked-files=no") == ""
    assert _git(info.project_root, "rev-parse", "HEAD~1") == before


def test_the_newest_completed_run_is_the_one_shown(committed) -> None:
    info, feature = committed
    assert view(info, feature["id"]) is None
    _, run = _finished(info, feature)
    with StateStore(info.state_db, info.workspace_id) as store:
        assert RunRepository(store.read(), info.workspace_id).get_run(run["id"])["status"] == "COMPLETED"
    assert view(info, feature["id"])["run_id"] == run["id"]


def test_the_chat_says_where_the_program_is_and_offers_to_put_it_in_the_folder(committed) -> None:
    from dridh.approvals.actions import SPECS, _delivery_review, _run_waiting

    info, feature = committed
    controller, run = _finished(info, feature)
    state = {"feature": {**feature, "stage": "DELIVERY_REVIEW"}}
    offered = _delivery_review(info, state)
    assert [item.kind for item in offered] == ["feature.handover", "feature.complete"]
    assert "tests" in offered[0].detail or "passed" in offered[0].detail
    assert "It is not in your folder yet" in offered[1].detail
    spec = next(item for item in SPECS if item.kind == "feature.complete")  # one at a time: completing waits until the program is there
    assert [d.kind for d in spec.waiting(info, state)] == ["feature.handover"] and [d.kind for d in spec.offers(info, state)] == ["feature.complete"]
    from dridh.ui.state import _human_action

    assert "in your folder" in _human_action(state["feature"], {}, [], info)["text"]  # the panels name the same step as the form
    Combiner(controller).hand_over(run["id"], reviewer="Asha")
    assert _human_action(state["feature"], {}, [], info)["text"] == "Complete the feature."
    after = _delivery_review(info, state)
    assert [item.kind for item in after] == ["feature.complete"] and "in your folder, on the branch main" in after[0].detail
    again = _run_waiting(info, {"feature": {**feature, "stage": "EXECUTION"}, "human_action": {"kind": "advance"}})
    assert again == []  # a finished run is never offered again


def test_starting_the_first_run_offers_the_first_commit_and_names_what_stays_out(project) -> None:
    from dridh.approvals.actions import _run_waiting

    info, feature = project
    (info.project_root / "notes.txt").write_text("mine\n")
    state = {"feature": {**feature, "stage": "EXECUTION"}, "human_action": {"kind": "execute"}}
    decision = _run_waiting(info, state)[0]
    assert decision.answers[0].label == "Make the first commit and start" and "notes.txt" in decision.detail
    assert "--first-commit" in decision.extra["argv"]["start"]
    _git(info.project_root, "add", "notes.txt")
    _git(info.project_root, "commit", "-q", "-m", "mine")
    decision = _run_waiting(info, state)[0]
    assert decision.answers[0].label == "Start the run" and "--first-commit" not in decision.extra["argv"]["start"]


def test_a_folder_without_git_gets_a_repository_under_the_persons_name(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    for name in [key for key in __import__("os").environ if key.startswith(("GIT_AUTHOR", "GIT_COMMITTER", "GIT_CONFIG_COUNT", "GIT_CONFIG_KEY", "GIT_CONFIG_VALUE", "GIT_CONFIG_GLOBAL"))]:
        monkeypatch.delenv(name)
    info, _session = seed_approved_baseline(tmp_path / "project")
    (info.project_root / "notes.txt").write_text("mine\n")
    controller = _controller(info, FakePlanner([_story("ST-001")]), ScriptedAgent(_good))
    if (info.project_root / ".git").exists():  # the fixture may have made one
        import shutil

        shutil.rmtree(info.project_root / ".git")
    assert "notes.txt" in controller.first_commit_plan()["left_out"]
    assert not (info.project_root / ".git").exists()  # looking changes nothing
    assert controller.make_first_commit("Ada Lovelace")["made"] is True
    assert _git(info.project_root, "log", "--format=%an") == "Ada Lovelace"
    assert "notes.txt" not in _git(info.project_root, "ls-files")


def test_a_name_git_already_knows_is_never_changed(committed) -> None:
    info, _feature = committed
    _controller(info, FakePlanner([_story("ST-001")]), ScriptedAgent(_good)).identify("Somebody Else")
    assert _git(info.project_root, "config", "user.name") == "t"


def test_a_project_of_0_19_goes_on(committed) -> None:
    """Its folder list, its half-done review with the old ten questions, and its stuck worktrees all still work."""
    from dridh.state.reviews import ReviewRepository
    from dridh.ui.state import _review
    from dridh.workspace.layout import GITIGNORE, refresh_gitignore
    from dridh.workspace.worktree import WorktreeManager

    info, _feature = committed
    ignore = info.root / ".gitignore"
    ignore.write_text("# Generated by Dridh. Runtime state and logs are never committed.\nstate/\nlogs/\n*.tmp\n")
    refresh_gitignore(info.root)
    assert ignore.read_text() == GITIGNORE
    ignore.write_text("state/\nmine/\n")
    refresh_gitignore(info.root)
    assert ignore.read_text() == "state/\nmine/\n"  # changed by the person: theirs

    exclude = info.project_root / ".git" / "info" / "exclude"
    exclude.parent.mkdir(exist_ok=True)
    exclude.write_text(WorktreeManager._EXCLUDE_MARKER + "\n__pycache__/\n")  # what 0.19 wrote, once
    WorktreeManager(info.project_root).exclude_test_byproducts()
    WorktreeManager(info.project_root).exclude_test_byproducts()
    assert exclude.read_text().count("mcp-live") == 1 and exclude.read_text().count("*.egg-info/") == 1

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        row = connection.execute("SELECT id, revision_id FROM review LIMIT 1").fetchone()
        document = connection.execute("SELECT document_id, revision_id FROM review WHERE id=?", (row["id"],)).fetchone()
        reviews = ReviewRepository(connection, info.workspace_id)
        old = reviews.create_review(document_id=document["document_id"], revision_id=document["revision_id"], reviewer="r", actor="coordinator:planner")
        for number in range(10):
            reviews.set_checklist(old, f"Technical item {number}", False, actor="coordinator:planner")
    shown = _review(info, old)
    assert shown["total"] == 10 and shown["ticked"] == 0  # a review opened before keeps its own questions, for the person


def test_the_whole_program_can_be_tested_in_a_container_too(committed, monkeypatch) -> None:
    """With Docker the combined run is recorded like a story's, though it belongs to no story. Docker itself is stood in for here;
    CI runs the same way with the real one (tests/e2e/whole_feature.py)."""
    from dridh.executor import containers
    from dridh.executor.policy import run_test_command

    async def there():
        return True, "28"

    async def in_container(plan, worktree, *, timeout):
        for folder in ("orders.egg-info", ".eggs"):  # what the container's installation leaves behind
            (worktree / folder).mkdir(exist_ok=True)
            (worktree / folder / "SOURCES.txt").write_text(str(worktree))
        return {**await run_test_command(plan.command, worktree, timeout=timeout), "containers": {"mode": "docker", "status": "CLEANED", "cleanup": []}}

    monkeypatch.setattr(containers, "docker_available", there)
    monkeypatch.setattr(containers, "run_in_container", in_container)
    info, feature = committed
    planner = FakePlanner([_story("ST-001"), _story("ST-002"), _story("ST-003", deps=("ST-001", "ST-002"))])
    controller = _controller(info, planner, ScriptedAgent(_good))
    controller.settings.containers.mode = "auto"
    run = _run(info, feature)
    assert finish(controller, run["id"])["run"]["status"] == "COMPLETED"
    asyncio.run(controller.finish(run["id"], actor="t"))
    record = latest(info, COMBINED, run["id"])
    assert record["passed"], record["problem"]
    assert Combiner(controller).hand_over(run["id"], reviewer="Asha")["repositories"][0]["branch"] == "main"

