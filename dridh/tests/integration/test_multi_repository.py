"""A feature across two repositories, against real Git worktrees and two local bare remotes.

The anchor (the project) keeps the documents; `payments` is a listed repository. A payments story provides a contract,
an anchor story uses it, and another payments story builds on the first. Each story runs in a worktree of its own
repository with that repository's tests, gets a PR on its own repository, integrates on its own integration branch,
and the merge goes in dependency order across both, with the anchor's documents PR last.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path
from typing import Any

import pytest

from dridh.config.dridh_yaml import DeliveryConfig, ExecutionConfig, load_config, save_config
from dridh.delivery.engine import DeliveryEngine
from dridh.executor.controller import ExecutionController
from dridh.executor.story_runner import StoryRunner, story_branch
from dridh.state.documents import DocumentRepository
from dridh.state.store import StateStore
from dridh.workspace import repositories as repos
from tests.integration.test_delivery_engine import FakeGitHub, _reviewed, git
from tests.integration.test_executor_controller import (  # noqa: F401 - env is a pytest fixture
    FakePlanner,
    ScriptedAgent,
    _good,
    _run,
    _story,
    env,
)

TESTS = ["python3", "-m", "unittest", "discover", "-s", "tests"]


class Indexer:
    def __init__(self, workspace) -> None:
        self.workspace, self.calls = workspace, []

    def index(self, *, root: Path, repository: str = ".") -> dict[str, Any]:
        from dridh.code_reacher.indexer import CodeIndexer

        self.calls.append(repository)
        return CodeIndexer(self.workspace).index(root=root, embed=False, repository=repository)


def _bare_clone(source: Path, bare: Path) -> None:
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True)


@pytest.fixture()
def two(env, tmp_path):  # noqa: F811 - `env` is the pytest fixture imported above
    info, feature = env
    root = info.project_root
    git(root, "branch", "-M", "main")
    anchor_remote = tmp_path / "remotes" / "project.git"
    anchor_remote.parent.mkdir()
    subprocess.run(["git", "init", "-q", "--bare", str(anchor_remote)], check=True)
    git(root, "remote", "add", "origin", str(anchor_remote))
    git(root, "push", "-q", "origin", "main")
    # payments: its own repository, folder and remote, outside the anchor's folder
    seed = tmp_path / "seed-payments"
    seed.mkdir()
    git(seed, "init", "-q", "-b", "main")
    git(seed, "config", "user.email", "t@example.com")
    git(seed, "config", "user.name", "t")
    (seed / ".gitignore").write_text("__pycache__/\n")
    (seed / "README.md").write_text("payments\n")
    git(seed, "add", "-A")
    git(seed, "commit", "-q", "-m", "base")
    payments_remote = tmp_path / "remotes" / "payments.git"
    _bare_clone(seed, payments_remote)
    payments = tmp_path / "elsewhere" / "payments"
    subprocess.run(["git", "clone", "-q", str(payments_remote), str(payments)], check=True)
    git(payments, "config", "user.email", "t@example.com")
    git(payments, "config", "user.name", "t")
    repos.add(info, "payments", str(payments))
    path = info.root / "dridh.yaml"
    config = load_config(path)
    save_config(path, config.model_copy(update={"repositories": [config.repositories[0].model_copy(update={"test_command": TESTS})]}))

    stories = [
        {**_story("ST-001"), "repository": "payments", "component_id": "CMP-02"},                    # provides the charge API
        {**_story("ST-002", deps=("ST-001",)), "repository": None},                                   # the anchor uses it
        {**_story("ST-003", deps=("ST-001",)), "repository": "payments", "component_id": "CMP-02"},   # builds on ST-001
    ]
    planner = FakePlanner(stories)
    settings = ExecutionConfig(test_timeout_seconds=120, containers={"mode": "off"}, test_command=TESTS)
    anchor_github, payments_github = FakeGitHub(root), FakeGitHub(payments)
    indexer = Indexer(info)
    engine = DeliveryEngine(info, config=DeliveryConfig(enabled=True, poll_seconds=0.01, checks_timeout_seconds=0.05), execution=settings,
                            planner=planner, adapter=anchor_github, adapters={"payments": payments_github}, indexer=indexer)
    agent = ScriptedAgent(_good)
    controller = ExecutionController(info, planner=planner, story_runner=StoryRunner(info, agent, settings), settings=settings, delivery=engine)
    run = _run(info, feature)
    return {"info": info, "feature": feature, "root": root, "payments": payments, "anchor_remote": anchor_remote,
            "payments_remote": payments_remote, "planner": planner, "engine": engine, "controller": controller, "run": run,
            "anchor_github": anchor_github, "payments_github": payments_github, "agent": agent, "indexer": indexer}


def _deliver(engine, run_id, story_id):
    pr = engine.create_pr(run_id, story_id)
    assert engine.wait_for_checks(story_id, sleep=lambda s: None)["state"] == "PASS"
    return pr, engine.integrate(run_id, story_id)


def _tree(remote: Path, ref: str) -> set[str]:
    return set(git(remote, "ls-tree", "-r", "--name-only", ref).split())


def test_each_story_runs_tests_and_delivers_in_its_own_repository(two):
    engine, controller, planner, rid = two["engine"], two["controller"], two["planner"], two["run"]["id"]
    asyncio.run(controller.drive(rid))
    worktree = Path(two["agent"].calls[0]["worktree_path"])
    assert planner.stories["ST-002"]["status"] == "NOT_STARTED"  # waits for the contract it uses from payments
    assert worktree.parent == two["info"].root / "worktrees" / "repos" / "payments"
    assert git(worktree, "rev-parse", "--show-toplevel") == str(worktree)
    assert Path(git(worktree, "rev-parse", "--git-common-dir")).resolve() == (two["payments"] / ".git").resolve()

    _reviewed(controller, rid, planner, ["ST-001"])
    pr1, out1 = _deliver(engine, rid, "ST-001")
    assert out1["unlocked"] and pr1["base"] == "main"
    assert two["payments_github"].prs[pr1["number"]]["head"] == story_branch(rid, "ST-001") and not two["anchor_github"].prs
    body = two["payments_github"].prs[pr1["number"]]["body"]
    assert "Design documents" in body and "anchor repository `project`" in body

    _reviewed(controller, rid, planner, ["ST-002", "ST-003"])
    pr2, out2 = _deliver(engine, rid, "ST-002")
    pr3, out3 = _deliver(engine, rid, "ST-003")
    assert out2["unlocked"] and out3["unlocked"]
    assert pr2["base"] == "main"                          # its dependency is in another repository: not a base here
    assert pr3["base"] == story_branch(rid, "ST-001")     # stacked on its predecessor in payments
    payments_tree = _tree(two["payments_remote"], "dridh/integration/f")
    anchor_tree = _tree(two["anchor_remote"], "dridh/integration/f")
    assert {"src/st-001.py", "src/st-003.py"} <= payments_tree and "src/st-002.py" not in payments_tree
    assert "src/st-002.py" in anchor_tree and "src/st-001.py" not in anchor_tree
    assert git(two["payments"], "status", "--porcelain") == ""   # the repository itself gets nothing but branches
    assert two["indexer"].calls == ["payments", ".", "payments"]
    status = {item["story_id"]: item["repository"] for item in engine.status(rid)}
    assert status == {"ST-001": "payments", "ST-002": "project", "ST-003": "payments"}


def test_the_merge_goes_in_dependency_order_across_repositories_with_the_documents_last(two):
    engine, controller, planner, rid, info = two["engine"], two["controller"], two["planner"], two["run"]["id"], two["info"]
    asyncio.run(controller.drive(rid))
    _reviewed(controller, rid, planner, ["ST-001"])
    _deliver(engine, rid, "ST-001")
    _reviewed(controller, rid, planner, ["ST-002", "ST-003"])
    _deliver(engine, rid, "ST-002")
    _deliver(engine, rid, "ST-003")
    with StateStore(info.state_db, info.workspace_id) as store:
        folder = store.read().execute("SELECT folder FROM feature_folder WHERE feature_id=?", (two["feature"]["id"],)).fetchone()
    if folder is None:  # a feature from before feature folders: give it one for the documents PR
        pytest.skip("the seeded feature has no documents folder")
    doc = f"{folder[0]}/001-USE-CASES.md"
    (two["root"] / doc).parent.mkdir(parents=True, exist_ok=True)
    (two["root"] / doc).write_text("# Use cases\n")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        DocumentRepository(connection, info.workspace_id).record_revision(
            relative_path=doc, document_type="artifact", content="# Use cases\n", standards_version="2.1.0", source_path=doc)

    engine.config = engine.config.model_copy(update={"merge": True})
    order = engine.merge_order(rid)
    assert [(item["story_id"], item["repository"]) for item in order] == [("ST-001", "payments"), ("ST-002", "project"), ("ST-003", "payments")]
    result = engine.merge_in_order(rid, sleep=lambda s: None)
    assert result["complete"], result
    assert [item["repository"] for item in result["merged"]] == ["payments", "project", "payments"]
    payments_numbers = {pr["head"]: n for n, pr in two["payments_github"].prs.items()}
    assert two["payments_github"].merged_order == [payments_numbers[story_branch(rid, "ST-001")], payments_numbers[story_branch(rid, "ST-003")]]
    anchor = two["anchor_github"]
    assert [anchor.prs[n]["head"] for n in anchor.merged_order] == [story_branch(rid, "ST-002"), "dridh/documents/f"]  # documents last
    assert {"src/st-001.py", "src/st-003.py"} <= _tree(two["payments_remote"], "main")
    assert {"src/st-002.py", doc} <= _tree(two["anchor_remote"], "main")
    assert doc not in _tree(two["payments_remote"], "main")  # documents stay in the anchor


def test_pr_numbers_repeat_across_repositories(two):
    """Both repositories have a PR #1; Dridh keeps both (schema v17 makes a PR unique by its URL)."""
    engine, controller, planner, rid, info = two["engine"], two["controller"], two["planner"], two["run"]["id"], two["info"]
    two["payments_github"].create_pr(title="other", body="", head="main", base="main")  # payments' next PR is #2
    asyncio.run(controller.drive(rid))
    _reviewed(controller, rid, planner, ["ST-001"])
    _deliver(engine, rid, "ST-001")
    _reviewed(controller, rid, planner, ["ST-002", "ST-003"])
    pr2, _ = _deliver(engine, rid, "ST-002")      # the anchor's #1
    pr3, _ = _deliver(engine, rid, "ST-003")      # payments' #3
    assert pr2["number"] == 1
    two["payments_github"].prs.clear()
    with StateStore(info.state_db, info.workspace_id) as store:
        rows = store.read().execute("SELECT story_id, number FROM pull_request ORDER BY story_id").fetchall()
    assert [(r[0], r[1]) for r in rows] == [("ST-001", 2), ("ST-002", 1), ("ST-003", 3)]


def test_migration_to_v17_keeps_every_pull_request(tmp_path):
    """A v16 database (PRs unique by number) is rebuilt with PRs unique by URL; rows and checks are kept."""
    import sqlite3

    from dridh.state.migration import migrate_to_current, schema_version
    from tests.e2e.planner_test_helpers import seed_approved_baseline

    info, _ = seed_approved_baseline(tmp_path / "project")
    db = sqlite3.connect(info.state_db)
    old = db.execute("SELECT sql FROM sqlite_master WHERE name='pull_request'").fetchone()[0].replace("UNIQUE(workspace_id,url)", "UNIQUE(workspace_id,number)")
    db.executescript(f"PRAGMA foreign_keys=OFF; DROP TABLE use_case_journey_link; DROP TABLE pull_request; {old}; "
                    "UPDATE meta SET value='16' WHERE key='schema_version';")
    db.execute("INSERT INTO pull_request(id,workspace_id,story_id,number,url,title,base_ref,head_ref,head_sha,state,created_at,updated_at) "
               "VALUES('pr-1',?,'ST-001',1,'https://github.com/o/r/pull/1','t','main','h','s','OPEN','now','now')", (info.workspace_id,))
    db.execute("INSERT INTO pull_request_check(id,pull_request_id,check_name,status,head_sha,updated_at) VALUES('c1','pr-1','ci','completed','s','now')")
    db.commit()
    db.close()
    result = migrate_to_current(info.state_db)
    assert [step["to_version"] for step in result["steps"]] == [17, 18, 19]  # then v18 adds the Journey Map table
    assert result["steps"][0]["rows_preserved"] == {"pull_request": 1}
    assert schema_version(info.state_db) == 19
    db = sqlite3.connect(info.state_db)
    assert db.execute("SELECT name FROM sqlite_master WHERE name='use_case_journey_link'").fetchone() is not None
    assert db.execute("SELECT story_id FROM pull_request").fetchall() == [("ST-001",)]
    assert db.execute("SELECT pull_request_id FROM pull_request_check").fetchall() == [("pr-1",)]
    db.execute("INSERT INTO pull_request(id,workspace_id,number,url,title,base_ref,head_ref,head_sha,state,created_at,updated_at) "
               "VALUES('pr-2',?,1,'https://github.com/o/payments/pull/1','t','main','h','s','OPEN','now','now')", (info.workspace_id,))
