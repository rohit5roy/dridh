"""One line for every panel: what waits, what is being done and since when."""

from __future__ import annotations

import json
import os
from types import SimpleNamespace

import pytest

from dridh.research.review import FINDING_QUESTIONS, _item
from dridh.ui.now import doing, now


@pytest.fixture
def workspace(tmp_path):
    return SimpleNamespace(root=tmp_path)


def test_long_work_names_its_step_while_it_runs_and_never_afterwards(workspace) -> None:
    with doing(workspace, "dridh/workers/designer-doc-generator"):
        line = now(workspace.root, {"human_action": {"kind": "approve", "text": "Approve it."}})
        assert line["kind"] == "working" and line["text"] == "Design: writing it (step 1 of 2)" and line["since"]
    assert now(workspace.root, {"human_action": {"kind": "approve", "text": "Approve it."}}) == {"kind": "needs_you", "text": "Approve it.", "since": None}


def test_a_step_whose_process_died_is_not_shown(workspace) -> None:
    with doing(workspace, "dridh/workers/planner-indexer"):
        path = workspace.root / "state" / "now.json"
        found = json.loads(path.read_text())
        child = os.fork()
        if child == 0:
            os._exit(0)
        os.waitpid(child, 0)
        path.write_text(json.dumps({**found, "pid": child}))
        assert now(workspace.root, {})["kind"] == "idle"
        path.write_text("{half")
        assert now(workspace.root, {})["kind"] == "idle"


@pytest.mark.parametrize(("state", "kind", "text"), [
    ({"research": {"sessions": [{"session_id": "RS-001", "state": "BRIEFING", "brief": {}}]}}, "idle", "Nothing needs you."),
    ({"research": {"sessions": [{"session_id": "RS-001", "state": "BRIEFING", "brief": {"revision": 1}}]}}, "needs_you", "RS-001: the plan waits for you"),
    ({"research": {"sessions": [{"session_id": "RS-001", "state": "IN_REVIEW", "report": {"exists": False, "being_written": True, "writing_since": "t"}}]}},
     "working", "RS-001: writing the report"),
    ({"runs": [{"status": "RUNNING", "built": {"done": 4, "total": 19}}], "human_action": {"kind": "wait", "text": "x"}}, "working", "Building the stories (4 of 19 built)"),
    ({"runs": [{"status": "RUNNING", "built": {"done": 4, "total": 19}}], "human_action": {"kind": "lot", "text": "Review lot 2."}}, "needs_you", "Review lot 2."),
    ({"activity": {"state": "working", "label": "Searching the web", "at": "t"}}, "working", "Searching the web")])
def test_what_the_line_says(workspace, state, kind, text) -> None:
    line = now(workspace.root, state)
    assert (line["kind"], line["text"]) == (kind, text)


def test_an_evaluator_that_is_not_sure_is_never_shown_as_fine() -> None:
    spec = FINDING_QUESTIONS["support"]
    read = lambda confidence, choice="supports": _item("F-001", "F-001", spec, {"choice": choice, "confidence": confidence}, "p", "m")  # noqa: E731
    assert read(0.9)["severity"] == "ok" and read(None)["severity"] == "ok"
    unsure = read(0.4)
    assert unsure["outcome"] == "not_sure" and unsure["severity"] == "suggestion" and "not sure" in unsure["explanation"]
    assert read(0.3, "not_supported")["severity"] == "suggestion"  # nor as a finding


def test_opencode_go_has_its_own_address_and_key() -> None:
    from dridh.jev import providers

    preset = next(item for item in providers.preset_list() if item["id"] == "opencode-go")
    assert preset["path"] == "/zen/go/v1/systemone" and preset["key_env"] == "OPENCODE_API_KEY"
    assert providers.preset_of("anything", "https://opencode.ai", path=preset["path"]) == "opencode-go"
    assert providers.preset_of("anything", "https://opencode.ai", path="/inference/systemone/v1/systemone") == "opencode"


def test_a_document_that_waits_is_said_whatever_stage_the_feature_is_in(workspace) -> None:
    waiting = {"label": "Use Cases", "status": "IN_REVIEW", "review": {"status": "OPEN"}}
    line = now(workspace.root, {"documents": {"use_cases": waiting}, "human_action": None})
    assert line == {"kind": "needs_you", "text": "Use Cases: they wait for your decision", "since": None}
    assert now(workspace.root, {"documents": {"use_cases": {**waiting, "status": "APPROVED"}}})["kind"] == "idle"


def test_a_card_says_what_the_document_contains_before_anybodys_remarks(tmp_path) -> None:
    from dridh.approvals.documents import card

    (tmp_path / "a.md").write_text("### UC-01: Lend a tool\n")
    text = card("use_cases", {"label": "Use Cases", "document": "a.md", "review": {"ticked": 0, "total": 3}, "concerns": ["A remark."]},
                SimpleNamespace(project_root=tmp_path))
    assert text.index("Lend a tool") < text.index("A remark.")
