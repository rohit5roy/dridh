"""R6: the restricted research tool, Dridh-side caller checks, the Researcher profile and disclosure (RESEARCH.md §3.1,
§7, §8.2; tests in §14)."""
from __future__ import annotations

import json
import re
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research.bridge_ops import ALLOWED, RESEARCH_OPERATIONS
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ROOT = Path(__file__).resolve().parents[2]
RESEARCHER = "dridh/researcher"
COORDINATOR = "dridh/coordinator"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    return amount\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def call(info, operation: str, payload: dict | None = None, *, agent: str | None = RESEARCHER,
         session: str = "ses_researcher_0001", source: str = "plugin") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": payload or {}}
    if agent is not None:
        request["caller"] = {"source": source, "agent": agent, "session_id": session}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


def refused(response: dict, text: str = "") -> None:
    assert not response["ok"], response
    assert text in json.dumps(response["error"]), response["error"]


# ---------------------------------------------------------------------------------------------- callers


def test_every_operation_has_an_allow_list_and_the_plugin_tool_sends_exactly_these() -> None:
    client = (ROOT / "opencode/plugins/dridh-bridge/src/bridge-client.ts").read_text()
    listed = re.search(r"export const RESEARCH_OPERATIONS = \[(.*?)\] as const", client, re.DOTALL)
    assert listed and set(re.findall(r'"([a-z_.]+)"', listed.group(1))) == set(RESEARCH_OPERATIONS) == set(ALLOWED)


@pytest.mark.parametrize("operation", sorted(op for op, allowed in ALLOWED.items() if COORDINATOR not in allowed))
def test_researcher_only_operations_are_refused_to_the_coordinator(project, operation: str) -> None:
    refused(call(project, operation, {"session_id": "RS-001"}, agent=COORDINATOR), "not available to dridh/coordinator")


@pytest.mark.parametrize("agent", ["dridh/ideator", "dridh/technical-designer", "dridh/planner", "dridh/executor"])
def test_other_agents_cannot_start_research(project, agent: str) -> None:
    refused(call(project, "research.start", {"question": "Q", "mode": "codebase"}, agent=agent),
            "Ask the Coordinator to propose research")


def test_requests_without_a_plugin_agent_are_refused(project) -> None:
    refused(call(project, "research.capabilities", agent=None), "only to Dridh agents")
    refused(call(project, "research.capabilities", source="cli"), "only to Dridh agents")


@pytest.mark.parametrize("operation", ["coordinator.status", "workspace.init", "code_reacher.index", "jev.select",
                                       "ideator.start", "coordinator.create_feature"])
def test_the_researcher_reaches_nothing_but_research_and_read_only_code(project, operation: str) -> None:
    refused(call(project, operation, {}), "only research operations")


def test_the_researcher_can_read_code_through_code_reacher(project) -> None:
    assert call(project, "code_reacher.index_status")["ok"]


def test_human_commands_are_not_operations_at_all() -> None:
    for verb in ("stop", "resume", "close", "approve", "reject", "request-changes", "confirm", "prune"):
        assert f"research.{verb}" not in RESEARCH_OPERATIONS


def test_the_researcher_profile_is_deny_by_default_with_exactly_its_tools() -> None:
    text = (ROOT / "opencode/agents/dridh/researcher.md").read_text()
    head = text.split("---")[1]
    rules = re.findall(r'- action: ([^\n]+)\n\s+resource: "([^"]+)"\n\s+effect: (allow|deny)', head)
    assert rules[0] == ('"*"', "*", "deny")
    allowed = {action for action, resource, effect in rules if effect == "allow"}
    assert allowed == {"dridh_research", "dridh_code", "read", "glob", "grep", "question", '"*_*"'}  # question: the brief; *_*: MCP tools, decided by Dridh
    denied_paths = {(a, r) for a, r, e in rules if e == "deny" and r != "*"}
    assert {("read", ".opencode/dridh/*"), ("read", ".git/*"), ("read", "../*")} <= denied_paths
    for tool in ("dridh_bridge", "bash", "execute", "edit", "write", "webfetch", "websearch", "dridh_jev_decide"):
        assert tool not in allowed


# ------------------------------------------------------------------------------------------- the flow


def test_a_codebase_research_session_end_to_end_through_the_tool(project) -> None:
    caps = ok(call(project, "research.capabilities", agent=COORDINATOR))
    assert {m["mode"] for m in caps["modes"] if m["available"]} >= {"codebase", "problem"}
    started = ok(call(project, "research.start", {"question": "Why do refunds post twice?", "mode": "codebase"},
                      agent=COORDINATOR, session="ses_coordinator_0001"))
    assert started["created"] and started["announce"].startswith("Research RS-001 started")
    assert started["disclosure"]["recipients"][0]["role"] == RESEARCHER
    sid = started["session_id"]
    idle = {"state": "unset"}
    ok(call(project, "research.plan", {"session_id": sid, "observation": idle,
                                       "plan": {"questions": ["Is refund() idempotent?"], "method": "read the code"}}))
    captured = ok(call(project, "research.capture_code", {"session_id": sid, "observation": idle, "path": "orders/payments.py",
                                                          "lines": [1, 2], "excerpts": [[1, 1]]}))
    assert captured["evidence_id"] == "EV-001"
    refused(call(project, "research.finding.record", {"session_id": sid, "observation": idle, "claim": "x",
                                                      "classification": "VERIFIED", "evidence": ["EV-999.1"]}), "No such evidence")
    ok(call(project, "research.finding.record", {"session_id": sid, "observation": idle,
                                                 "claim": "refund() takes no idempotency key.", "classification": "VERIFIED",
                                                 "evidence": ["EV-001.1"], "question": "Is refund() idempotent?"}))
    assert ok(call(project, "research.validate", {"session_id": sid}, agent=COORDINATOR))["ok"]
    dossier = ok(call(project, "research.generate", {"session_id": sid, "observation": idle, "sections": {
        "brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"], "code_locations": ["orders/payments.py"]}}))
    assert dossier["status"] == "IN_REVIEW" and (project.project_root / dossier["path"]).is_file()
    status = ok(call(project, "research.status", {"session_id": sid}, agent=COORDINATOR))
    assert status["state"] == "IN_REVIEW" and status["dossier"]["revision"] == 1
    evidence = ok(call(project, "research.evidence.get", {"evidence_id": "EV-001"}, agent=COORDINATOR))
    assert evidence["text"].startswith("def refund")


def test_a_model_supplied_observation_never_reaches_dridh_as_evidence(project) -> None:
    """The plugin attaches the observation; Dridh still treats anything malformed as unavailable."""
    started = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))
    sid = started["session_id"]
    ok(call(project, "research.plan", {"session_id": sid, "observation": {"state": "value", "value": 10},
                                       "plan": {"questions": ["q"], "method": "m"}}))
    response = call(project, "research.plan", {"session_id": sid, "observation": {"state": "value", "value": "yesterday"},
                                               "plan": {"questions": ["q"], "method": "m"}})
    refused(response, "ended without a recorded outcome")
    with StateStore(project.state_db, project.workspace_id) as store:
        row = store.read().execute("SELECT state, pause_reason FROM research_session").fetchone()
        plans = store.read().execute("SELECT count(*) FROM research_plan").fetchone()[0]
    assert tuple(row) == ("PAUSED", "outcome_unknown") and plans == 1  # the refused call wrote nothing


def test_a_changed_model_is_disclosed_again_before_it_receives_anything(project, monkeypatch: pytest.MonkeyPatch) -> None:
    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    monkeypatch.setenv("DRIDH_USAGE_MODEL_LABEL", "another-provider/another-model")
    plan = {"session_id": sid, "observation": {"state": "unset"}, "plan": {"questions": ["q"], "method": "m"}}
    refused(call(project, "research.plan", plan), "another-provider/another-model")
    assert ok(call(project, "research.plan", plan))["revision"] == 1  # disclosed (and recorded); now it may proceed


def model_request(project, model: str, conversation: str = "ses_researcher_0001") -> dict:
    return ok(call(project, "hook.research_model", {"agent": RESEARCHER, "session_id": conversation, "model": model},
                   session=conversation))


def test_the_model_opencode_actually_calls_is_disclosed_before_it_receives_anything(project) -> None:
    """Seen in the example research: a model chosen at run time (`opencode run -m`, or picked in the app) was never
    disclosed, and the dossier said 'unknown via unknown'. OpenCode's `model.request` hook now asks Dridh first."""
    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    first = model_request(project, "opencode/some-free-model")
    assert first["allowed"] is False and first["sessions"] == [sid] and "opencode/some-free-model" in first["message"]
    status = ok(call(project, "research.status", {"session_id": sid}))
    assert status["model"]["recipients"][0]["model"] == "opencode/some-free-model"  # what the panels now show
    assert model_request(project, "opencode/some-free-model")["allowed"] is True  # shown once: it may proceed
    plan = {"session_id": sid, "observation": {"state": "unset"}, "plan": {"questions": ["q"], "method": "m"}}
    assert ok(call(project, "research.plan", plan))["revision"] == 1  # tool calls agree with the observed model
    switched = model_request(project, "another/model")
    assert switched["allowed"] is False and switched["sessions"] == [sid]


def test_research_started_by_the_coordinator_discloses_the_model_its_researcher_inherits(project) -> None:
    """Seen in the live research run: research.start disclosed "OpenCode default", so the Researcher's first call (on the
    Coordinator's model, which OpenCode gives a subagent without a model of its own) was stopped as undisclosed, and
    the conversation showed "Researcher failed". The plugin now passes the Coordinator's model with research.start."""
    started = ok(call(project, "research.start", {"question": "Q", "mode": "codebase", "caller_model": "opencode-go/beam-contributor"},
                      agent=COORDINATOR, session="ses_coordinator"))
    assert started["disclosure"]["recipients"][0]["model"] == "opencode-go/beam-contributor"
    assert "opencode-go/beam-contributor" in started["announce"]
    assert model_request(project, "opencode-go/beam-contributor", conversation="ses_child")["allowed"] is True  # not stopped
    assert model_request(project, "another/model", conversation="ses_child")["allowed"] is False  # a change still is


def test_only_the_coordinators_research_start_uses_the_callers_model(project) -> None:
    own = ok(call(project, "research.start", {"question": "Q1", "mode": "codebase", "caller_model": "opencode-go/x"}))
    assert own["disclosure"]["recipients"][0]["model"] != "opencode-go/x"  # the Researcher itself: no parent to inherit
    garbage = ok(call(project, "research.start", {"question": "Q2", "mode": "codebase", "new": True, "caller_model": ["x"]},
                      agent=COORDINATOR, session="ses_coordinator"))
    assert garbage["disclosure"]["recipients"][0]["model"] != ["x"]


def test_the_model_check_reaches_only_the_research_a_conversation_can_reach(project) -> None:
    bound = ok(call(project, "research.start", {"question": "Q1", "mode": "codebase"}))["session_id"]
    ok(call(project, "research.plan", {"session_id": bound, "observation": {"state": "unset"},  # binds ses_researcher_0001
                                       "plan": {"questions": ["q"], "method": "m"}}))
    other = ok(call(project, "research.start", {"question": "Q2", "mode": "codebase", "new": True}, agent=COORDINATOR,
                    session="ses_coordinator"))["session_id"]
    assert model_request(project, "opencode/m1")["sessions"] == [bound]  # the bound conversation: its own session only
    assert model_request(project, "opencode/m1", conversation="ses_new_conversation")["sessions"] == [other]
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        from dridh.research import sessions
        sessions.close(connection, other, "cli:person")
    assert model_request(project, "opencode/m2", conversation="ses_third")["allowed"] is True  # nothing open to reach


def test_a_tool_abort_pauses_the_session_as_interrupted(project) -> None:
    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    ok(call(project, "research.plan", {"session_id": sid, "observation": {"state": "unset"},
                                       "plan": {"questions": ["q"], "method": "m"}}))
    ok(call(project, "hook.research_event", {"agent": RESEARCHER, "session_id": "ses_researcher_0001", "type": "tool.abort",
                                              "research_session": sid}))
    status = ok(call(project, "research.status", {"session_id": sid}))
    assert (status["state"], status["pause_reason"]) == ("PAUSED", "interrupted")
    refused(call(project, "research.plan", {"session_id": sid, "observation": {"state": "unset"},
                                            "plan": {"questions": ["q"], "method": "m"}}), "not open")


def test_web_operations_are_not_available_without_web_research(project) -> None:
    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    refused(call(project, "research.search", {"session_id": sid, "query": "x"}), "not available")
    refused(call(project, "research.start", {"question": "Vendors", "mode": "build_vs_buy", "new": True}, agent=COORDINATOR),
            "not available")


# ------------------------------------------------------------------------------------------- disclosure


@pytest.mark.parametrize(("endpoint", "upstream", "proxy", "expected"), [
    ("http://127.0.0.1:11434/v1", "local", False, "Declared fully local — not independently verified"),
    ("http://localhost:4000", "unknown", None, "upstream unknown"),
    ("http://127.0.0.1:4000", "remote", True, "upstream declared remote"),
    ("https://api.example.com/v1", "local", False, "Remote"),
    (None, "unknown", None, "Unknown endpoint"),
])
def test_locality_is_never_overstated(endpoint, upstream, proxy, expected) -> None:
    from dridh.research.disclosure import label, locality

    text = label(locality(endpoint), upstream, proxy)
    assert expected in text
    assert text == "Declared fully local — not independently verified" or "fully local" not in text.lower()


def test_a_model_call_past_the_token_budget_is_stopped_before_it_reaches_the_model(project) -> None:
    """The budget is checked in OpenCode's model.request hook, not only before the next research operation: a session
    whose recorded steps reached its token limit pauses there and the call is refused."""
    from dridh.research import executions

    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    model_request(project, "opencode/m1")  # disclosed
    ok(call(project, "research.plan", {"session_id": sid, "observation": {"state": "unset"},
                                       "plan": {"questions": ["q"], "method": "m"}}))  # binds ses_researcher_0001
    assert model_request(project, "opencode/m1")["allowed"] is True
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        limit = json.loads(connection.execute("SELECT budget_json FROM research_session WHERE id=?", (sid,)).fetchone()[0])["max_total_tokens"]
        executions.on_event(connection, opencode_session_id="ses_researcher_0001", type_="session.step.ended", seq=7,
                            event_id="evt_7", continuous_from=0, data={"tokens": {"input": limit, "output": 0, "reasoning": 0,
                                                                                  "cache": {"read": 0, "write": 0}}, "cost": 0.0})
    stopped = model_request(project, "opencode/m1")
    assert stopped["allowed"] is False and f"Research {sid} is paused at its budget (tokens" in stopped["message"]
    status = ok(call(project, "research.status", {"session_id": sid}))
    assert (status["state"], status["pause_reason"]) == ("PAUSED", "budget")


def test_a_model_steps_tokens_and_cost_reach_the_budget_through_the_hook_and_nothing_else_does(project) -> None:
    """Through hook.research_event, as the plugin sends it: OpenCode's step event with its figures (and, as OpenCode
    has them, other fields Dridh must not keep). The budget counts the step in full and the session stays open."""
    sid = ok(call(project, "research.start", {"question": "Q", "mode": "codebase"}))["session_id"]
    model_request(project, "opencode/m1")
    ok(call(project, "research.plan", {"session_id": sid, "observation": {"state": "unset"},
                                       "plan": {"questions": ["q"], "method": "m"}}))  # binds ses_researcher_0001
    step = {"tokens": {"input": 1200, "output": 300, "reasoning": 50, "cache": {"read": 4000, "write": 0}}, "cost": 0.0042,
            "snapshot": "private", "files": ["a.py"], "assistantMessageID": "msg_1"}
    recorded = ok(call(project, "hook.research_event", {"agent": RESEARCHER, "session_id": "ses_researcher_0001",
                                                        "type": "session.step.ended", "seq": 3, "event_id": "evt_3",
                                                        "continuous_from": 0, "source": "live", "data": step},
                       session="ses_researcher_0001"))
    assert recorded["conclusion"] == "usage recorded"
    status = ok(call(project, "research.status", {"session_id": sid}))
    assert status["budget"]["total_tokens"]["used"] == 1550 and status["budget"]["model_cost_usd"]["used"] == 0.0042  # cache reads are not counted
    assert status["budget"]["total_tokens"]["completeness"] == "complete" == status["budget"]["model_cost_usd"]["completeness"]
    assert model_request(project, "opencode/m1")["allowed"] is True and status["state"] == "OPEN"
    with StateStore(project.state_db, project.workspace_id) as store:
        kept = store.read().execute("SELECT detail_json FROM research_signal WHERE seq=3").fetchone()[0]
    assert "private" not in kept and "a.py" not in kept and "msg_1" not in kept  # only the figures are kept
