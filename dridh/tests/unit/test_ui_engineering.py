"""The engineering view-model the panels read: the rules in force, the feature-wide findings and a story's card."""

from __future__ import annotations

from pathlib import Path

from dridh.state.execution import ExecutionRepository
from dridh.state.lifecycle import LifecycleRepository
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore
from dridh.ui.state import _engineering_summary, lot_view
from dridh.workspace.layout import init_workspace

FINDING = "ENG-0123456789"


def test_the_engineering_summary_has_the_thresholds_their_source_and_the_delivery_findings(tmp_path: Path) -> None:
    root = tmp_path / "catalog"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        feature = LifecycleRepository(connection, info.workspace_id).create(slug="f", name="F", mode="new", actor="t")
        run = RunRepository(connection, info.workspace_id).create_run(
            feature_id=feature["id"], planner_session_id="planner-aaaaaaaaaaaa", plan_digest="d" * 64,
            max_parallel=1, max_repairs=0, confirmed_by="h", actor="human:h")
        attempt = RunRepository(connection, info.workspace_id).start_attempt(run_id=run["id"], story_id="ST-1.1", kind="IMPLEMENT", actor="t")
        RunRepository(connection, info.workspace_id).finish_attempt(
            attempt["id"], status="FAILED", commit_sha=None, actor="t",
            evidence={"engineering": {"architecture": {"state": "failed", "findings": [f"{FINDING} AR-01: CMP-02 depends on CMP-01"]},
                                      "measured": {"state": "warning", "findings": ["SRP-FUNCTION: too long"]}}})
        ExecutionRepository(connection, info.workspace_id).record_gate(
            gate_id="g1", story_id="ST-1.1", gate="FEATURE_ENGINEERING", status="FAIL",
            evidence={"findings": [{"id": FINDING, "check": "architecture", "rule": "AR-01", "message": "CMP-02 depends on CMP-01",
                                    "path": "src/orders/sender.py", "blocking": True}], "blocking": 1, "warnings": 0})

    summary = _engineering_summary(info)
    assert summary is not None
    assert summary["thresholds"]["duplicate_blocking"] == {"value": 0.95, "source": "dridh.yaml"}
    assert summary["delivery"]["blocking"] == 1 and summary["delivery"]["findings"][0]["id"] == FINDING
    assert summary["stories"][0]["story_id"] == "ST-1.1"
    card = summary["stories"][0]["engineering"]
    assert card["groups"]["enforced"][0]["check"] == "architecture"
    assert card["groups"]["enforced"][0]["state"] == "failed"
    assert card["groups"]["measured"][0]["state"] == "warning"
    assert card["groups"]["reviewed"][0]["state"] == "advisory"

    from dridh.engineering import exceptions

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        exceptions.accept(connection, info.workspace_id, finding_id=FINDING, reviewer="Rohit Roy", reason="Legacy adapter",
                          scope="feature", expires="2099-01-01")
    again = _engineering_summary(info)
    assert again["delivery"]["findings"][0]["exception"]["reviewer"] == "Rohit Roy"


def test_a_project_with_nothing_engineering_has_no_summary(tmp_path: Path) -> None:
    root = tmp_path / "empty"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    assert _engineering_summary(info) is None


def test_the_lot_view_carries_the_card_and_the_rules_per_story(tmp_path: Path) -> None:
    root = tmp_path / "catalog"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        feature = LifecycleRepository(connection, info.workspace_id).create(slug="f", name="F", mode="new", actor="t")
        run = RunRepository(connection, info.workspace_id).create_run(
            feature_id=feature["id"], planner_session_id="planner-aaaaaaaaaaaa", plan_digest="d" * 64,
            max_parallel=1, max_repairs=0, confirmed_by="h", actor="human:h")
        lot = RunRepository(connection, info.workspace_id).open_lot(run_id=run["id"], kind="PATHFINDER", story_ids=["ST-1.1"],
                                                                    threshold_percent=None, actor="t")
        attempt = RunRepository(connection, info.workspace_id).start_attempt(run_id=run["id"], story_id="ST-1.1", kind="IMPLEMENT", actor="t")
        RunRepository(connection, info.workspace_id).finish_attempt(
            attempt["id"], status="FAILED", commit_sha=None, actor="t",
            evidence={"engineering": {"architecture": {"state": "passed", "findings": []}}})
    view = lot_view(info, run["id"], lot["ordinal"])
    story = view["stories"][0]
    assert story["engineering"]["groups"]["enforced"][0] == {
        "check": "architecture", "state": "passed", "label": "passed", "reason": "", "findings": [], "accepted": []}
    assert story["engineering_rules"] == {"defined": False}
