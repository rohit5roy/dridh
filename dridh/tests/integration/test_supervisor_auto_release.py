"""The supervisor takes an approved design to a released lot on its own, recorded as DRIDH-AUTO, and the panels'
read model shows those decisions beside the person's approvals. Model, container and Jev boundaries are test doubles
(tests/e2e/automation_fixture.py); every Dridh decision runs for real. Not qualification evidence."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "e2e"))

from automation_fixture import E2E_REVIEWER, auto_release  # noqa: E402


def test_the_supervisor_releases_an_eligible_lot_and_the_panels_show_who_decided(tmp_path):
    from dridh.automation.corpus import PILOT_REVIEWER
    from dridh.ui.state import workspace_state
    from dridh.workspace.layout import open_workspace

    result = auto_release(tmp_path / "shop")
    assert result["released"] and result["run_started"] == 1
    assert [d["decision_type"] for d in result["decisions"]] == ["PLAN_EXECUTION_READY", "LOT_RELEASE"]
    assert {d["actor_name"] for d in result["decisions"]} == {"DRIDH-AUTO"}

    automation = workspace_state(open_workspace(Path(result["project"])))["automation"]
    assert automation["mode"] == "post_approval" and automation["qualified"] is True
    by_type = {d["decision_type"]: d for d in automation["decisions"]}
    assert by_type["LOT_RELEASE"]["actor"] == "DRIDH-AUTO" and by_type["LOT_RELEASE"]["label"] == "Lot released"
    assert by_type["EXECUTION_STARTED"]["actor"] == "DRIDH-AUTO"
    humans = {d["by"] for d in automation["decisions"] if d["actor"] == "HUMAN"}
    assert humans <= {PILOT_REVIEWER, E2E_REVIEWER} and humans  # the corpus approvals and the test-only sign-off, by name
