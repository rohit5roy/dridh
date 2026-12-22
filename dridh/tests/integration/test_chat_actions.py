"""Actions a person takes, from a chat form: waiting decisions, offers, the job that runs the CLI's own command, and the guards.

Every action is answered in a form Dridh posts and recorded by the server plugin's form handler (its source and secret);
the command line it runs is Dridh's own, read from the decision, never from the reply. Generic fixtures only.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.approvals import actions, jobs
from dridh.common.protocol import handle_request
from dridh.workspace.layout import init_workspace

SECRET = "form-secret-the-handler-holds-0123456789abcdef"
COORDINATOR = "dridh/coordinator"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from dridh.approvals import pending as approvals_module

    monkeypatch.setattr(approvals_module, "_FORM_SECRET", None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    # the runner is a process of its own in real use; here the queued job is run in this process, so the test sees it
    monkeypatch.setattr(jobs, "start_runner", lambda info, job_id: None)


def call(info, operation: str, payload: dict | None = None, *, agent: str | None = None, source: str = "plugin") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": payload or {},
               "caller": {"source": source, **({"agent": agent} if agent else {}), "session_id": "ses_plugin_0001"}}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


def refused(response: dict, text: str = "") -> None:
    assert not response["ok"], response
    assert text in json.dumps(response["error"]), response["error"]


def form(info, payload: dict, *, form_id: str) -> dict:
    return call(info, "approval.record", {**payload, "form_id": form_id, "form_secret": SECRET}, source="plugin-form")


@pytest.fixture
def delivery_review(tmp_path: Path):
    """A feature waiting to be completed (its earlier stages are covered elsewhere)."""
    root = tmp_path / "orders"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    info, _ = init_workspace(root, mode="new")
    from dridh.coordinator.lifecycle import FeatureLifecycle

    FeatureLifecycle(info).create_feature("Order intake", actor="agent:dridh/coordinator")
    with sqlite3.connect(info.state_db) as connection:
        connection.execute("UPDATE feature SET stage='DELIVERY_REVIEW'")
    ok(call(info, "approval.secret", {"secret": SECRET}))
    return info


def _decision(info, kind: str, *, offers: bool = False) -> dict:
    listed = ok(call(info, "approval.pending", {"offers": offers}))["decisions"]
    found = next((item for item in listed if item["kind"] == kind), None)
    assert found is not None, [item["kind"] for item in listed]
    return found


def test_completing_a_feature_is_a_chat_decision_that_runs_the_clis_own_command(delivery_review) -> None:
    info = delivery_review
    decision = _decision(info, "feature.complete")
    assert [a["value"] for a in decision["answers"]] == ["complete", "not-now"]
    assert decision["argv"]["complete"][:3] == ["feature", "complete", "order-intake"]

    queued = ok(form(info, {"kind": decision["kind"], "subject": decision["subject"], "answer": "complete", "reviewer": "Rohit Roy"},
                     form_id="frm_complete"))
    assert queued["recorded"] is True and queued["status"] == "QUEUED"
    result = jobs.run(info, queued["job"])
    assert result and result["ok"], result
    done = ok(call(info, "approval.job", {"job": queued["job"]}))
    assert done["status"] == "DONE"
    with sqlite3.connect(info.state_db) as connection:
        assert connection.execute("SELECT stage FROM feature").fetchone()[0] == "COMPLETED"
    # once done, nothing waits; the job is claimed once
    assert not any(item["kind"] == "feature.complete" for item in ok(call(info, "approval.pending"))["decisions"])
    assert jobs.run(info, queued["job"]) is None


def test_not_now_records_the_answer_and_runs_nothing(delivery_review) -> None:
    info = delivery_review
    decision = _decision(info, "feature.complete")
    answered = ok(form(info, {"kind": decision["kind"], "subject": decision["subject"], "answer": "not-now", "reviewer": "Rohit Roy"},
                       form_id="frm_later"))
    assert answered["nothing"] is True and "job" not in answered
    with sqlite3.connect(info.state_db) as connection:
        assert connection.execute("SELECT stage FROM feature").fetchone()[0] == "DELIVERY_REVIEW"
        assert connection.execute("SELECT count(*) FROM approval_action_job").fetchone()[0] == 0


def test_an_action_is_never_recorded_by_an_agent_a_tool_or_a_replayed_form(delivery_review) -> None:
    info = delivery_review
    decision = _decision(info, "feature.complete")
    payload = {"kind": decision["kind"], "subject": decision["subject"], "answer": "complete", "reviewer": "Rohit Roy", "form_id": "frm_x"}
    refused(call(info, "approval.record", {**payload, "form_secret": SECRET}, agent=COORDINATOR), "not available to any agent")
    refused(call(info, "approval.record", {**payload, "form_secret": SECRET}), "form handler only")  # a tool's own source
    refused(call(info, "approval.record", {**payload, "form_secret": "guessed"}, source="plugin-form"), "needs the form handler's secret")
    ok(form(info, payload, form_id="frm_once"))
    refused(form(info, payload, form_id="frm_once"), "already answered")
    # the job's status is read by the plugin and the Coordinator only
    refused(call(info, "approval.job", {"job": "x"}, agent="dridh/technical-designer"), "not available to")


def test_the_command_comes_from_dridhs_decision_and_typed_values_cannot_become_options() -> None:
    now = {"argv": {"rework": ["execute", "review", "run-1", "2", "--verdict", "rework", "--reviewer", "{reviewer}", "--notes", "{reason}"],
                    "discard": ["execute", "discard", "run-1", "{story}", "--reviewer", "{reviewer}"]},
           "inputs": {"rework": [{"key": "reason", "type": "string"}],
                      "discard": [{"key": "story", "type": "multiselect", "options": [{"value": "ST-1.1"}, {"value": "ST-1.2"}]}]}}
    argv, then, long_ = actions.command_for(now, "rework", {"reason": "--force everything"}, "Rohit Roy")
    assert argv[-2:] == ["--reviewer=Rohit Roy", "--notes=--force everything"] and then is None and long_ is False
    argv, _, _ = actions.command_for(now, "discard", {"story": ["ST-1.2"]}, "Rohit Roy")
    assert argv[3] == "ST-1.2"
    from dridh.common.errors import DridhError

    with pytest.raises(DridhError, match="not one of the choices"):
        actions.command_for(now, "discard", {"story": ["--all"]}, "Rohit Roy")
    with pytest.raises(DridhError, match="needs a value"):
        actions.command_for(now, "rework", {}, "Rohit Roy")
    with pytest.raises(DridhError, match="runs nothing"):
        actions.command_for(now, "merge", {}, "Rohit Roy")


def test_outside_a_form_the_command_still_asks_a_person_at_a_terminal(delivery_review) -> None:
    """The form scope exists only in the runner of a recorded answer: the same command without it needs a terminal."""
    result = jobs.run_command(delivery_review, ["feature", "list"])
    assert result["ok"], result
    from dridh.cli import main as cli
    from dridh.common.errors import DridhError

    with pytest.raises(DridhError, match="interactive terminal"):
        cli._confirm("COMPLETE order-intake", "Complete it?")


def test_the_runner_is_a_process_of_its_own_that_claims_the_job_once(delivery_review, monkeypatch: pytest.MonkeyPatch) -> None:
    """In real use the bridge call that queues the job returns at once; a process of its own runs it."""
    import importlib
    import time

    importlib.reload(jobs)  # the real runner, not the in-process stand-in (the isolated folders stay)
    info = delivery_review
    decision = _decision(info, "feature.complete")
    queued = ok(form(info, {"kind": decision["kind"], "subject": decision["subject"], "answer": "complete", "reviewer": "Rohit Roy"},
                     form_id="frm_bg"))
    deadline = time.time() + 60
    status = {}
    while time.time() < deadline:
        status = ok(call(info, "approval.job", {"job": queued["job"]}))
        if status["status"] in ("DONE", "FAILED"):
            break
        time.sleep(0.5)
    assert status["status"] == "DONE", status
    with sqlite3.connect(info.state_db) as connection:
        assert connection.execute("SELECT stage FROM feature").fetchone()[0] == "COMPLETED"
