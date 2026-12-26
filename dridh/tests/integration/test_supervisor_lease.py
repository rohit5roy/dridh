"""However long automation's work takes, it keeps its claim: another supervisor never starts the same work beside it."""

from __future__ import annotations

import time

from dridh.automation import supervisor
from dridh.workspace.layout import init_workspace


def test_the_lead_and_the_job_are_kept_while_the_work_goes_on(tmp_path, monkeypatch):
    monkeypatch.setattr(supervisor, "LEASE_SECONDS", 0.8)
    info, _ = init_workspace(tmp_path, mode="new")
    first, second = supervisor.AutomationSupervisor(info, owner="one"), supervisor.AutomationSupervisor(info, owner="two")
    assert first.acquire_leadership()
    seen = []

    def work():
        time.sleep(1.6)  # twice as long as the claim lasts by itself
        seen.append((second.acquire_leadership(), second.run_job("PLANNER_GENERATE", "f", "key", lambda: "again")["ran"]))

    assert first.run_job("PLANNER_GENERATE", "f", "key", work)["status"] == "SUCCEEDED"
    assert seen == [(False, False)]
    time.sleep(1)
    assert second.acquire_leadership(), "the work is over and the first one is gone"
