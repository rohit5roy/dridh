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


# ------------------------------------------------------------------------------------------------ research (batch 2)

BRIEF = {"title": "Job queues for a small service", "restated": "Which job queue libraries suit a small Python service?",
         "questions": ["Which libraries are maintained?"], "scope": {"in": ["app"], "out": ["mobile"]},
         "sources": [{"kind": "web", "why": "the libraries' own docs"}], "deliverables": ["a shortlist"], "method": "Read the docs."}


@pytest.fixture
def research(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "wait")
    root = tmp_path / "queues"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    info, _ = init_workspace(root, mode="new")
    from dridh.research import brief, sessions
    from dridh.state.store import StateStore

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Which job queue libraries suit a small Python service?", mode="technology",
                       actor="agent:dridh/coordinator")
        brief.record(connection, info, "RS-001", BRIEF, "agent:dridh/researcher")
    ok(call(info, "approval.secret", {"secret": SECRET}))
    return info


def _state(info, session: str = "RS-001") -> str:
    with sqlite3.connect(info.state_db) as connection:
        return connection.execute("SELECT state FROM research_session WHERE id=?", (session,)).fetchone()[0]


def test_cancelling_at_the_plan_closes_the_session_and_gathers_nothing(research) -> None:
    plan = _decision(research, "research.plan")
    assert "cancel" in [a["value"] for a in plan["answers"]]
    ok(form(research, {"kind": "research.plan", "subject": "RS-001", "revision": plan["revision"], "sha256": plan["sha256"],
                       "answer": "cancel", "reviewer": "Rohit Roy"}, form_id="frm_cancel"))
    assert _state(research) == "CLOSED"


def test_a_session_is_closed_from_the_actions_menu_and_closing_is_final(research) -> None:
    offer = _decision(research, "research.control", offers=True)
    assert offer["offer"] is True and "close" in [a["value"] for a in offer["answers"]]
    assert not any(item["kind"] == "research.control" for item in ok(call(research, "approval.pending"))["decisions"])  # offered, not posted
    queued = ok(form(research, {"kind": "research.control", "subject": "RS-001", "answer": "close", "reviewer": "Rohit Roy"}, form_id="frm_close"))
    result = jobs.run(research, queued["job"])
    assert result and result["ok"], result
    assert _state(research) == "CLOSED"
    assert not any(item["kind"] == "research.control" for item in ok(call(research, "approval.pending", {"offers": True}))["decisions"])


def test_a_domain_owner_is_recorded_from_a_form_and_its_optional_detail_may_be_left_out(research) -> None:
    offer = _decision(research, "research.owner", offers=True)
    fields = {field["key"]: field for field in offer["inputs"]["record"]}
    assert set(fields) == {"domain", "owner", "basis", "detail"} and fields["detail"]["required"] is False
    queued = ok(form(research, {"kind": "research.owner", "subject": "domain", "answer": "record", "reviewer": "Rohit Roy",
                                "values": {"domain": "vendor.example", "owner": "Vendor Ltd", "basis": ["person"]}}, form_id="frm_owner"))
    result = jobs.run(research, queued["job"])
    assert result and result["ok"], result
    # a basis outside the choices is refused before anything is queued
    refused(form(research, {"kind": "research.owner", "subject": "domain", "answer": "record", "reviewer": "Rohit Roy",
                            "values": {"domain": "other.example", "owner": "X", "basis": ["--all"]}}, form_id="frm_owner2"), "not one of the choices")


def test_optional_and_list_values_fill_the_command_exactly() -> None:
    now = {"argv": {"record": ["research", "owner", "{domain}", "{owner}", "--basis", "{basis}", "--detail", "{detail?}"],
                    "accept": ["research", "accept", "RS-1", "{findings*}", "--reviewer", "{reviewer}"]},
           "inputs": {"record": [{"key": "domain", "type": "string"}, {"key": "owner", "type": "string"},
                                 {"key": "basis", "type": "multiselect", "options": [{"value": "person"}, {"value": "legal_notice"}]},
                                 {"key": "detail", "type": "string", "required": False}],
                      "accept": [{"key": "findings", "type": "multiselect", "options": [{"value": "F-001"}, {"value": "F-002"}]}]}}
    argv, _, _ = actions.command_for(now, "record", {"domain": "v.example", "owner": "V", "basis": ["person"]}, "R")
    assert argv == ["research", "owner", "v.example", "V", "--basis=person"]  # the empty optional detail and its option are left out
    argv, _, _ = actions.command_for(now, "record", {"domain": "v.example", "owner": "V", "basis": ["person"], "detail": "https://v.example/legal"}, "R")
    assert argv[-1] == "--detail=https://v.example/legal"
    argv, _, _ = actions.command_for(now, "accept", {"findings": ["F-001", "F-002"]}, "R")
    assert argv == ["research", "accept", "RS-1", "F-001", "F-002", "--reviewer=R"]
    from dridh.common.errors import DridhError

    with pytest.raises(DridhError, match="not one of the choices"):
        actions.command_for(now, "accept", {"findings": ["F-001", "F-999"]}, "R")


# ------------------------------------------------------------------------------------------ search, updates, settings (batch 3)

def test_a_setting_is_chosen_by_what_it_is_for_and_asked_in_its_own_kind_of_field(delivery_review) -> None:
    info = delivery_review
    offer = _decision(info, "settings.edit", offers=True)
    labels = {a["value"]: a["label"] for a in offer["answers"]}
    # chosen by its purpose, with its value now: never a key, a secret or the workspace's identity
    assert labels["research.budget.max_total_tokens"].startswith("Research · Token limit for a new session (now ")
    assert not any(value.startswith(("workspace.", "jev.")) or value.endswith(("_key", "_token", "_secret")) for value in labels)
    assert all(not label.split(" (now")[0].count(".") for label in labels.values()), "a label shows a dotted key"
    # its own field: a number with its range, On/Off, or its choices; each says what it does and its value now
    number = {f["key"]: f for f in offer["inputs"]["research.budget.max_total_tokens"]}
    assert number["value"]["type"] == "integer" and number["value"]["minimum"] == 1000
    assert "pauses and asks you" in number["value"]["description"] and "Now: 4000000." in number["value"]["description"]
    assert [o["label"] for o in number["scope"]["options"]] == ["This project only", "All my projects"]
    switch = {f["key"]: f for f in offer["inputs"]["delivery.enabled"]}["value"]
    assert [o["label"] for o in switch["options"]] == ["On", "Off"] and "Now: Off." in switch["description"]
    choice = {f["key"]: f for f in offer["inputs"]["delivery.merge_method"]}["value"]
    assert [o["value"] for o in choice["options"]] == ["merge", "squash", "rebase"]

    queued = ok(form(info, {"kind": "settings.edit", "subject": "settings", "answer": "research.budget.max_total_tokens", "reviewer": "Rohit Roy",
                            "values": {"value": "9000000", "scope": ["project"]}}, form_id="frm_setting"))
    result = jobs.run(info, queued["job"])
    assert result and result["ok"] and result["data"]["to"] == 9000000 and result["data"]["name"] == "Token limit for a new session", result
    queued = ok(form(info, {"kind": "settings.edit", "subject": "settings", "answer": "delivery.enabled", "reviewer": "Rohit Roy",
                            "values": {"value": ["true"], "scope": ["project"]}}, form_id="frm_switch"))
    assert jobs.run(info, queued["job"])["data"]["to"] is True
    queued = ok(form(info, {"kind": "settings.edit", "subject": "settings", "answer": "delivery.required_checks", "reviewer": "Rohit Roy",
                            "values": {"value": "test, lint", "scope": ["project"]}}, form_id="frm_list"))
    assert jobs.run(info, queued["job"])["data"]["to"] == ["test", "lint"]  # words separated by commas become a list
    # a number below the setting's own range is refused before anything runs
    refused(form(info, {"kind": "settings.edit", "subject": "settings", "answer": "research.budget.max_total_tokens", "reviewer": "Rohit Roy",
                        "values": {"value": "5", "scope": ["project"]}}, form_id="frm_low"), "at least")
    from dridh.config.dridh_yaml import load_config

    assert load_config(info.root / "dridh.yaml").research.budget.max_total_tokens == 9000000


def test_every_setting_is_explained_or_says_why_it_is_not_offered() -> None:
    from dridh.cli.main import _settings_schema
    from dridh.config.setting_help import HELP, NOT_OFFERED

    keys = set(_settings_schema())
    assert set(HELP) | set(NOT_OFFERED) == keys and not set(HELP) & set(NOT_OFFERED)
    for key, explained in HELP.items():
        assert explained.area and explained.name and explained.purpose.endswith("."), key
        assert "." not in explained.name and "_" not in explained.name, f"{key}: its name is a key, not words"


def test_search_and_updates_are_offered_with_the_commands_they_run(delivery_review) -> None:
    search = _decision(delivery_review, "search.setup", offers=True)
    assert search["argv"]["prepare-native"] == ["searxng", "install", "--native"] and "prepare" in search["long"]
    update = _decision(delivery_review, "update.run", offers=True)
    assert update["argv"]["update"] == ["update"] and update["argv"]["update-anyway"] == ["update", "--yes"]
    assert ("off" in update["argv"]) != ("on" in update["argv"])


# ------------------------------------------------------------------------------- the evaluator, deviations, automation, repair

def test_the_evaluator_is_added_from_a_form_and_its_key_is_never_asked(delivery_review) -> None:
    offer = _decision(delivery_review, "jev.setup", offers=True)
    keys = {field["key"] for field in offer["inputs"]["add"]}
    assert keys == {"preset", "model", "base_url", "kind"} and not any("key" in key for key in keys)
    assert "Integrations" in offer["detail"]


def test_a_qualification_waits_for_sign_off_and_is_signed_off_from_the_chat(delivery_review) -> None:
    from dridh.automation import qualification

    info = delivery_review
    # a report that passed its checks (how it passed is the qualification's own test): it waits for the person
    original = qualification.check_report
    qualification.check_report = lambda report: []
    try:
        stored = qualification.import_report(info, {"pilot": "generic"})
    finally:
        qualification.check_report = original
    assert stored["status"] == "PASSED_PENDING_SIGNOFF"
    waiting = _decision(info, "automation.signoff")
    assert waiting["subject"] == stored["id"] and waiting["offer"] is False
    queued = ok(form(info, {"kind": "automation.signoff", "subject": stored["id"], "answer": "signoff", "reviewer": "Rohit Roy"}, form_id="frm_q"))
    result = jobs.run(info, queued["job"])
    assert result and result["ok"], result
    assert not any(item["kind"] == "automation.signoff" for item in ok(call(info, "approval.pending"))["decisions"])


def test_a_moved_project_is_repaired_from_the_chat_without_opening_its_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    first = tmp_path / "before"
    first.mkdir()
    subprocess.run(["git", "-C", str(first), "init", "-q", "-b", "main"], check=True)
    subprocess.run(["git", "-C", str(first), "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "--allow-empty", "-m", "init"], check=True)
    init_workspace(first, mode="new")
    moved = tmp_path / "after"
    shutil.move(str(first), str(moved))
    from types import SimpleNamespace

    def request(op: str, payload: dict, source: str = "plugin") -> dict:
        return call(SimpleNamespace(project_root=moved), op, payload, source=source)
    ok(request("approval.secret", {"secret": SECRET}))
    waiting = ok(request("approval.pending", {}))
    assert waiting["repair"] == "root_mismatch"
    repair = waiting["decisions"][0]
    assert repair["kind"] == "workspace.repair" and "relocate" in [a["value"] for a in repair["answers"]]
    payload = {"kind": "workspace.repair", "subject": repair["subject"], "answer": "relocate", "reviewer": "Rohit Roy", "form_id": "frm_r"}
    refused(request("approval.record", payload, "plugin-form"), "secret")  # no secret: refused, nothing run
    done = ok(request("approval.record", {**payload, "form_secret": SECRET}, "plugin-form"))
    assert done["result"]["ok"], done
    from dridh.workspace import repair as workspace_repair

    assert workspace_repair.diagnose(moved)["verdict"] == "ok"
    assert "decisions" in ok(request("approval.pending", {}))  # the workspace opens again: the usual decisions


def test_the_findings_of_an_approved_dossier_are_offered_for_a_feature(research, monkeypatch: pytest.MonkeyPatch) -> None:
    """0.19 read each finding's "id", which a dossier calls "finding_id": the action was never offered."""
    from dridh.approvals import actions
    from dridh.research import dossier

    monkeypatch.setattr(dossier, "dossier_json", lambda connection, session, revision: {"findings": [
        {"finding_id": "F-001", "claim": "Library A keeps jobs in the database"},
        {"finding_id": "F-002", "claim": "A claim that was taken back", "withdrawn": True}]})
    state = {"research": {"sessions": [{"session_id": "RS-001", "dossier": {"status": "APPROVED", "revision": 1}}]}}
    offered = actions._accept_offers(research, state)
    assert [offer.title for offer in offered] == ["Accept findings of RS-001 for a feature"]
    options = offered[0].extra["inputs"]["accept"][0]["options"]
    assert [option["value"] for option in options] == ["F-001"]


def test_a_panel_asks_the_chat_for_the_form_and_decides_nothing(tmp_path) -> None:
    from typer.testing import CliRunner

    from dridh.cli.main import app
    from dridh.workspace.layout import init_workspace

    root = tmp_path / "orders"
    root.mkdir()
    info, _ = init_workspace(root)
    asked = CliRunner().invoke(app, ["ui", "ask", "--session", "ses_1", "--project", str(root)])
    assert asked.exit_code == 0, asked.output
    assert json.loads((info.root / "state" / "ask-forms.json").read_text())["session"] == "ses_1"
    refused = CliRunner().invoke(app, ["ui", "ask", "--session", "../x", "--project", str(root)])
    assert refused.exit_code != 0


@pytest.mark.parametrize(("answer", "exits", "ok", "words"), [
    ({"ok": True, "action": "updated", "from": "0.20.0", "version": "0.21.0"}, False, True, "Updated Dridh 0.20.0 → 0.21.0."),
    ({"ok": True, "action": "up_to_date", "version": "0.21.0"}, False, True, "Dridh 0.21.0 is the newest release."),
    ({"ok": False, "action": "busy", "version": "0.20.0", "reason": "Dridh work is running (dridh execute run); try again when it finishes"}, True, False, "Not now: Dridh work is running"),
    ({"ok": False, "action": "waiting_for_you", "version": "0.20.0", "latest": "0.21.0", "reason": "it cannot open your projects"}, False, False, "Nothing was installed"),
])
def test_an_update_from_the_chat_says_what_happened(delivery_review, monkeypatch: pytest.MonkeyPatch, answer, exits, ok, words) -> None:
    from dridh import updates

    monkeypatch.setattr(updates, "update_now", lambda **_kwargs: answer)
    result = jobs.run_command(delivery_review, ["update"])
    assert result["ok"] is ok and words in (result["said"] if ok else result["error"]["message"])
