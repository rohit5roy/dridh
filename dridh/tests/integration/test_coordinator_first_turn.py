"""The Coordinator's first turn in a project with no features, no research, and a Jev condition that fails.

The bridge is called exactly as the plugin calls it. The conversation itself (a model reading coordinator.md) is not run
here: what is checked is every answer the Coordinator would act on, and that the prompt carries the gate it must follow."""

from __future__ import annotations

import json
import re
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.jev import providers
from dridh.research import sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace
from tests.unit.test_jev_key_resolution import SystemOne

ROOT = Path(__file__).resolve().parents[2]
COORDINATOR = "dridh/coordinator"


def call(info, operation: str, payload: dict | None = None, *, agent: str = COORDINATOR) -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": payload or {},
               "caller": {"source": "plugin", "agent": agent, "session_id": "ses_first_turn_0001"}}
    return handle_request(json.dumps(request)).model_dump()


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    for name in providers.BUILTIN_KEY_ENVS + ("DRIDH_JEV_URL", "DRIDH_JEV_MODEL"):
        monkeypatch.delenv(name, raising=False)
    root = tmp_path / "service"
    root.mkdir()
    return init_workspace(root, mode="new")[0]


@pytest.mark.parametrize("operation", ["runtime.health", "coordinator.status", "research.status", "research.capabilities"])
def test_the_first_turn_succeeds_with_no_features_and_no_research(project, operation: str) -> None:
    response = call(project, operation)
    assert response["ok"], response
    if operation == "coordinator.status":
        assert response["data"]["feature"] is None and response["data"]["features"] == []
        assert response["data"]["next_action"] == "create_feature"


def test_several_features_and_none_named_lists_them_instead_of_failing(project) -> None:
    for name in ("Export orders", "Retry failed jobs"):
        assert call(project, "coordinator.create_feature", {"name": name})["ok"]
    data = call(project, "coordinator.status")["data"]
    assert data["next_action"] == "choose_feature" and {f["name"] for f in data["features"]} == {"Export orders", "Retry failed jobs"}
    assert call(project, "coordinator.sync")["ok"] is False  # sync and transition still need a feature


@pytest.mark.parametrize("operation", ["coordinator.status", "research.status", "research.capabilities"])
def test_another_agent_is_told_how_to_get_to_the_coordinator(project, operation: str) -> None:
    response = call(project, operation, agent="build")
    assert response["ok"] is False and response["error"]["code"] == "AUTHORIZATION_DENIED"
    assert "Switch this session to the Dridh Coordinator agent" in json.dumps(response["error"])


def test_a_dridh_subagent_is_still_refused_exactly(project) -> None:
    assert call(project, "coordinator.status", agent="dridh/planner")["ok"] is False  # authorization is not loosened


def test_a_failing_jev_condition_is_reported_by_a_live_check_and_no_research_session_exists(project, tmp_path, monkeypatch) -> None:
    server = SystemOne(accepts={"the-right-key"})
    try:
        monkeypatch.setenv("DRIDH_JEV_URL", server.url)
        monkeypatch.setenv("DRIDH_JEV_MODEL", "jev-1.13")
        providers.set_key("opencode", "a-wrong-key-0000")
        checked = call(project, "jev.check")
        assert checked["ok"], checked
        data = checked["data"]
        assert data["passed"] is False and data["status"] == "KEY_REFUSED" and data["key_source"] == "saved"
        assert "dridh jev key opencode" in data["fix"] and "a-wrong-key-0000" not in json.dumps(checked)
    finally:
        server.close()
    # The Coordinator's prompt makes that result a gate: it calls no research.start, so no session was created.
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.existing_research(store.read()) == []


def test_a_jev_check_before_any_choice_sends_nothing_and_says_so(project) -> None:
    data = call(project, "jev.check")["data"]
    assert data["passed"] is False and data["status"] == "NOT_CONFIGURED" and "free SystemOne model needs no key" in data["fix"]


def test_the_prompt_carries_the_gate_and_the_honest_wording() -> None:
    text = (ROOT / "opencode/agents/dridh/coordinator.md").read_text()
    flat = re.sub(r"\s+", " ", text)
    assert "A condition the person sets is a gate" in flat and "`jev.check`" in flat
    assert "do not call `research.start`" in flat and "do not start the Researcher" in flat and "do not ask for the brief's approval" in flat
    assert "explicitly waives" in flat and "stop at the brief stage" in flat
    assert "RS-NNN created, brief drafted, nothing gathered yet" in flat
