"""A feature across two repositories, from the approved design to the merge, without a model.

The real planner (with the E2E stub's deterministic workers), execution with a scripted Executor, delivery to each
repository's own stand-in GitHub (tests/e2e/fake_gh.py, a real `gh` on PATH backed by bare repositories), and
`dridh deliver merge` with the typed confirmation in a pseudo-terminal, as a person types it.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

E2E = Path(__file__).resolve().parents[1] / "e2e"
sys.path.insert(0, str(E2E))

import multi_repo_fixture as fixture  # noqa: E402
from pty_confirm import run_with_typed_confirmation  # noqa: E402

DRIDH = [sys.executable, "-m", "dridh"]


@pytest.fixture()
def delivered(tmp_path):
    saved = dict(os.environ)  # the fixture points PATH, gh and Git at the stand-in GitHub: undone after the test
    project = tmp_path / "orders"
    try:
        fixture.prepare(project)
        yield project, fixture.deliver(project)
    finally:
        os.environ.clear()
        os.environ.update(saved)


def test_two_repositories_from_design_to_merge(delivered):
    project, result = delivered
    repositories = {sid: item["repository"] for sid, item in result["stories"].items()}
    assert set(repositories.values()) == {"orders", "notifications"}
    # the design says the Order Service uses the Notification Service's contract: its stories come first
    order = [entry.split(":")[0] for entry in result["order"]]
    assert order == sorted(order, key=lambda name: name != "notifications")
    assert {item["pr"] for item in result["stories"].values() if item["repository"] == "notifications"} == {1, 2}  # each repository's own #1

    refused = run_with_typed_confirmation([*DRIDH, "deliver", "merge", result["run_id"], "--project", str(project)], answer="MERGE nope", timeout=120)
    assert refused.exit_code != 0 and "did not match. Nothing was changed" in refused.output
    assert fixture.merged(project)["merges"] == []

    merged = run_with_typed_confirmation([*DRIDH, "deliver", "merge", result["run_id"], "--project", str(project)], timeout=600)
    assert merged.exit_code == 0, merged.output[-2000:]
    assert f"Type exactly: {result['phrase']}" in merged.output and "notifications #1" in merged.output
    state = fixture.merged(project)
    heads = [(item["repo"].split("/")[1], item["head"]) for item in state["merges"]]
    assert [repo for repo, _ in heads[:-1]] == order and heads[-1] == ("orders", "dridh/documents/order-intake")  # documents last
    assert any(path.startswith("src/") for path in state["main"]["notifications"])
    assert "docs/dridh/001-ORDER-INTAKE/002-TECHNICAL-DESIGN.md" in state["main"]["orders"]
    assert not any(path.startswith("docs/") for path in state["main"]["notifications"])  # documents stay in the anchor
    again = run_with_typed_confirmation([*DRIDH, "deliver", "merge", result["run_id"], "--project", str(project)], timeout=60)
    assert again.exit_code != 0 and "merged already" in again.output
    ui = json.loads(os.popen(f"{sys.executable} -m dridh ui state --project {project}").read())  # noqa: S605
    assert ui["delivery"]["merged"] == ui["delivery"]["pull_requests"] == len(result["stories"])
