"""A feature's execution run and its automation, paused and resumed as research is: what both panels show and allow."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from dridh.executor.controller import PAUSED_BY_YOU
from dridh.ui.state import run_view


def test_a_running_run_can_be_paused_or_stopped() -> None:
    shown = run_view("RUNNING", None, [])
    assert shown["badge"] == "Running" and shown["controls"] == ["pause", "stop"]


def test_a_run_paused_by_the_person_says_so_and_resumes() -> None:
    shown = run_view("PAUSED", PAUSED_BY_YOU, [])
    assert shown["badge"] == "Paused" and shown["explanation"].startswith("Paused by you")
    assert shown["controls"] == ["resume", "stop"] and "Resume continues" in shown["next"]


def test_a_run_waiting_for_a_lot_review_says_which_lot() -> None:
    lots = [{"ordinal": 1, "kind": "PATHFINDER", "status": "APPROVED", "story_ids": []},
            {"ordinal": 2, "kind": "THRESHOLD", "status": "AWAITING_REVIEW", "story_ids": ["ST-3"]}]
    shown = run_view("PAUSED", "Checkpoint lot 2 (threshold, 1 stories) awaits a whole-lot human verdict.", lots)
    assert shown["badge"] == "Waiting for you" and shown["next"] == "Review lot 2, then resume the run."
    assert shown["explanation"].startswith("Checkpoint lot 2")


@pytest.mark.parametrize(("status", "badge"), [("COMPLETED", "Completed"), ("STOPPED", "Stopped"), ("FAILED", "Failed")])
def test_an_ended_run_offers_no_controls(status: str, badge: str) -> None:
    shown = run_view(status, None, [])
    assert shown["badge"] == badge and shown["controls"] == []


def test_resume_in_the_background_returns_at_once_and_a_detached_driver_drives_the_run(tmp_path, monkeypatch) -> None:
    """The desktop app resumes a run without waiting on it for hours: the run is set running here (refusals answer at
    once), and a detached `dridh execute resume` drives it, its output in the workspace's logs."""
    import subprocess

    from dridh.cli import main as cli
    from dridh.workspace.layout import init_workspace

    (tmp_path / "project").mkdir()
    info, _ = init_workspace(tmp_path / "project", mode="new")
    started: list[dict] = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: started.append({"argv": argv, **kwargs}))
    controller = SimpleNamespace(status=lambda run_id: {"run": {"id": run_id, "status": "RUNNING"}})
    result = cli._drive_in_background(controller, "run-1", "", str(info.project_root))  # noqa: SLF001
    (launch,) = started
    assert launch["argv"][1:6] == ["-m", "dridh", "execute", "resume", "run-1"] and launch["start_new_session"] is True
    assert result["driving"] == "background" and result["log"].endswith("logs/run-run-1.log")
    assert launch["stdin"] is subprocess.DEVNULL
