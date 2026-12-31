"""The two approval operations: listing what waits for the person (read-only), and recording a form's answer.

Callers: approval.pending is the plugin's, and the Coordinator may read it; no other agent may.
approval.record is the server plugin's alone - the form handler calls it as itself (source plugin,
no agent), which the dridh.bridge and dridh.research tools can never send since they always carry
the agent of the session they run in. Real workspace, real bridge protocol, no mocks.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from research_driver import AGENTS, Driver, make_project

from dridh.common.protocol import handle_request
from dridh.state.store import StateStore

COORDINATOR = "dridh/coordinator"
RESEARCHER = "dridh/researcher"
SECRET = "form-secret-the-handler-holds-0123456789abcdef"


@pytest.fixture(autouse=True)
def form_secret(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The secret the plugin generates at start and gives to its bridge process over stdin (never to a tool, never
    in the environment). Each test starts from none, as a fresh bridge process does."""
    from dridh.approvals import pending as approvals_module

    monkeypatch.setattr(approvals_module, "_FORM_SECRET", None)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))  # never the person's real state folder
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # nor their settings file: a form's name is remembered there


def form(info, payload: dict, *, secret: str | None = SECRET, source: str = "plugin-form", form_id: str = "frm_test") -> dict:
    """A call as the server plugin's form handler makes it: its own source, the secret it holds, and the form's id."""
    return call(info, "approval.record", {**payload, "form_id": form_id, **({"form_secret": secret} if secret is not None else {})}, source=source)


COMPLETE = {"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A research whose plan waits for the person."""
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    info = make_project(tmp_path)
    driver = Driver(info, AGENTS)
    driver.start(parts=COMPLETE)
    driver.run()
    return info


def call(info, operation: str, payload: dict | None = None, *, agent: str | None = None,
         source: str = "plugin", session: str = "ses_plugin_0001") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": payload or {},
               "caller": {"source": source, **({"agent": agent} if agent else {}), "session_id": session}}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


def refused(response: dict, text: str = "") -> None:
    assert not response["ok"], response
    assert text in json.dumps(response["error"]), response["error"]


# ---------------------------------------------------------------------------------- approval.pending (read-only)

def test_the_plugin_and_the_coordinator_may_read_what_waits_but_no_other_agent(project) -> None:
    listed = ok(call(project, "approval.pending"))
    plan = next((item for item in listed["decisions"] if item["kind"] == "research.start"), None)
    assert plan is not None, listed
    assert [answer["value"] for answer in plan["answers"] if answer["value"] != "recheck"] == ["start", "models", "change", "cancel"]
    assert ok(call(project, "approval.pending", agent=COORDINATOR))["decisions"]
    # the Researcher is refused even earlier: it may use research operations only
    refused(call(project, "approval.pending", agent=RESEARCHER), "can use only research operations")
    for other in ("dridh/technical-designer", "build"):
        refused(call(project, "approval.pending", agent=other), "is not available to")


def test_reading_it_changes_nothing(project) -> None:
    with StateStore(project.state_db, project.workspace_id) as store:
        before = store.read().execute("SELECT count(*) FROM research_session_event").fetchone()[0]
    ok(call(project, "approval.pending", agent=COORDINATOR))
    ok(call(project, "approval.pending"))
    with StateStore(project.state_db, project.workspace_id) as store:
        assert store.read().execute("SELECT count(*) FROM research_session_event").fetchone()[0] == before


# --------------------------------------------------------------------------------- approval.record (the form)

def _plan(project) -> dict:
    return next(item for item in ok(call(project, "approval.pending"))["decisions"] if item["kind"] == "research.start")


def test_the_secret_is_given_once_at_startup_and_never_replaced(project) -> None:
    assert ok(call(project, "approval.secret", {"secret": SECRET})) == {"stored": True}
    refused(call(project, "approval.secret", {"secret": "another-secret-that-is-long-enough-xx"}), "already set")
    refused(call(project, "approval.secret", {"secret": SECRET}, agent=COORDINATOR), "not available to")


def test_an_agent_can_never_record_a_decision_not_with_its_agent_nor_by_another_source(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    payload = {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
               "answer": "start", "reviewer": "Rohit Roy"}
    # a tool call always carries the session's agent: refused by name (the Researcher even earlier, by its own rule)
    refused(call(project, "approval.record", payload, agent=RESEARCHER), "can use only research operations")
    for agent in (COORDINATOR, "dridh/executor"):
        refused(call(project, "approval.record", payload, agent=agent), "not available to any agent")
    # a tool call whose agent is missing is still refused: the plain plugin source is not the handler's
    refused(call(project, "approval.record", payload), "form handler only")
    # and the source is never the tools' to choose
    refused(call(project, "approval.record", payload, source="cli"), "form handler only")
    # the handler's source alone is not enough: it also needs the secret (which a tool cannot know)
    refused(form(project, payload, secret=None), "needs the form handler's secret")
    refused(form(project, payload, secret="guessed"), "needs the form handler's secret")


def _binding(waiting: dict) -> dict:
    return {**{key: waiting[key] for key in ("kind", "subject", "revision", "sha256")}, "reviewer": "Rohit Roy"}


def _state(store: StateStore) -> str:
    return str(store.read().execute("SELECT state FROM research_session WHERE id='RS-001'").fetchone()[0])


def test_the_form_handler_records_the_answer_and_a_replay_is_refused(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    payload = {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
               "answer": "start", "reviewer": "Rohit Roy"}
    recorded = ok(form(project, payload))
    assert recorded["recorded"] is True and recorded["answer"] == "start" and recorded["reviewer"] == "Rohit Roy"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert _state(store) == "RUNNING"
    # the same form again: refused as a replay, before anything else
    refused(form(project, payload), "already answered")
    # a NEW form for a decision that is no longer waiting is refused too
    refused(form(project, payload, form_id="frm_second"), "no longer waiting")


def test_an_outdated_form_is_refused_and_says_so(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    ok(form(project, {**_binding(plan), "answer": "change", "values": {"words": "Leave the tests out."}}, form_id="frm_change"))
    Driver(project, AGENTS).run()  # the Researcher writes the next version
    refused(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"],
                           "sha256": plan["sha256"], "answer": "start", "reviewer": "Rohit Roy"}),
            "changed since this form was posted")
    fresh = _plan(project)
    assert fresh["revision"] == 2
    ok(form(project, {**{"kind": fresh["kind"], "subject": fresh["subject"], "answer": "start",
                         "reviewer": "Rohit Roy"}, "revision": fresh["revision"], "sha256": fresh["sha256"]}))


def test_an_answer_the_decision_does_not_allow_is_refused(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    refused(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"],
                           "sha256": plan["sha256"], "answer": "merge it", "reviewer": "Rohit Roy"}),
            "not one this decision allows")


def test_a_decision_needs_the_persons_name(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    refused(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"],
                           "sha256": plan["sha256"], "answer": "start"}), "person's name")


def _try(project, secret: str) -> dict:
    """An answer the decision does not allow: it shows whether the secret was accepted, and records nothing."""
    from dridh.approvals import pending as approvals_module

    approvals_module._FORM_SECRET = None  # the bridge runs one process per call: nothing is in memory
    plan = _plan(project)
    return form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                          "answer": "not an allowed answer", "reviewer": "Rohit Roy"}, secret=secret)


def test_each_running_opencode_keeps_its_own_secret(project) -> None:
    """The terminal, the desktop app and Dridh's own background agents are OpenCode processes of their own. One that starts
    later never takes away the first one's right to record (0.19: every answer was refused until OpenCode was restarted)."""
    from dridh.approvals import pending as approvals_module

    ok(call(project, "approval.secret", {"secret": SECRET}))
    approvals_module._FORM_SECRET = None
    other = "the-desktop-app-s-own-secret-0123456789abcdef"
    ok(call(project, "approval.secret", {"secret": other}))
    for known in (SECRET, other):
        refused(_try(project, known), "not one this decision allows")
    refused(_try(project, "a-secret-nobody-registered-0123456789abcdef"), "needs the form handler's secret")
    refused(_try(project, ""), "needs the form handler's secret")
    kept = list(approvals_module.form_secrets_dir().iterdir())
    assert len(kept) == 2 and all(path.stat().st_mode & 0o777 == 0o600 for path in kept)
    assert not any(SECRET in path.name or SECRET in path.read_text() for path in kept)  # a hash only


def test_the_secret_is_accepted_before_the_project_is_set_up(tmp_path: Path) -> None:
    """OpenCode starts first, then the person sets the project up: their first answer must be recorded."""
    from types import SimpleNamespace

    from dridh.approvals import pending as approvals_module

    root = tmp_path / "empty"
    root.mkdir()
    assert ok(call(SimpleNamespace(project_root=root), "approval.secret", {"secret": SECRET})) == {"stored": True}
    approvals_module._FORM_SECRET = None
    assert approvals_module.form_secret_known(SECRET)
    refused(call(SimpleNamespace(project_root=root), "approval.pending"), "no Dridh workspace")


def test_the_secret_of_an_opencode_started_before_an_update_still_works(project) -> None:
    from dridh.approvals import pending as approvals_module

    earlier = approvals_module.form_secret_path()  # one file for everyone: Dridh 0.19
    earlier.parent.mkdir(parents=True, exist_ok=True)
    earlier.write_text(SECRET)
    refused(_try(project, SECRET), "not one this decision allows")


def test_secrets_not_used_for_a_month_are_removed(project) -> None:
    import os
    import time

    from dridh.approvals import pending as approvals_module

    ok(call(project, "approval.secret", {"secret": SECRET}))
    old = next(iter(approvals_module.form_secrets_dir().iterdir()))
    os.utime(old, (time.time() - 31 * 86_400,) * 2)
    approvals_module._FORM_SECRET = None
    ok(call(project, "approval.secret", {"secret": "another-start-s-secret-0123456789abcdef"}))
    assert not old.exists()


# ------------------------------------------------------------------------------ a dossier decision and its reason

def test_the_name_given_on_a_form_is_remembered_for_the_next_one(project, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.approvals import decisions as service

    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _plan(project)
    assert not ok(call(project, "approval.pending", {}, source="plugin"))["reviewer_known"]  # the first time: asked
    ok(form(project, {**_binding(waiting), "answer": "start"}, form_id="frm_name"))
    assert service.remembered() == "Rohit Roy"
    assert ok(call(project, "approval.pending", {}, source="plugin"))["reviewer"] == "Rohit Roy"


def test_change_my_name_records_no_decision_and_keeps_the_name(project, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.approvals import decisions as service

    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _plan(project)
    answered = ok(form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "answer": "change-name",
                                 "reviewer": "R. Roy"}, form_id="frm_rename"))
    assert answered["recorded"] is False and answered["renamed"] is True
    assert service.remembered() == "R. Roy"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert store.read().execute("SELECT count(*) FROM research_decision").fetchone()[0] == 0
    assert ok(call(project, "approval.pending", {}, source="plugin"))["reviewer"] == "R. Roy"  # the next card says so
    # without the handler's secret nobody can rename the person
    refused = form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "answer": "change-name", "reviewer": "Mallory"},
                   secret="wrong", form_id="frm_rename2")
    assert not refused["ok"] and service.remembered() == "R. Roy"


def test_the_status_and_decisions_cards_come_from_dridhs_records(project) -> None:
    decisions = ok(call(project, "approval.card", {"which": "decisions"}))
    assert decisions["count"] == 1 and "RS-001" in decisions["text"] and "plan" in decisions["text"].lower()
    status = ok(call(project, "approval.card", {"which": "status"}))
    assert "Research: 1" in status["text"] and "Waiting for you: 1" in status["text"] and "RS-001" in status["text"]
    assert "|" not in status["text"]  # never a wide table
    assert not call(project, "approval.card", {"which": "nonsense"})["ok"]
    assert not call(project, "approval.card", {"which": "status"}, agent="dridh/researcher")["ok"]  # the Researcher has none


def test_the_decisions_card_is_empty_when_nothing_waits(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = ok(call(project, "approval.pending", {}, source="plugin"))["decisions"][0]
    ok(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                      "answer": "start", "reviewer": "Rohit Roy"}, form_id="frm_plan"))
    empty = ok(call(project, "approval.card", {"which": "decisions"}))
    assert empty["count"] == 0 and "Nothing" in empty["title"]


def test_the_research_and_documents_cards_list_what_exists_and_what_waits(project) -> None:
    research = ok(call(project, "approval.card", {"which": "research"}))
    assert research["title"] == "Research (1)" and "RS-001" in research["text"] and "waiting for you" in research["text"].lower()
    docs = ok(call(project, "approval.card", {"which": "docs"}))
    assert docs["title"].startswith("Documents (") and "text" in docs
    assert not call(project, "approval.card", {"which": "research"}, agent="dridh/researcher")["ok"]


def _design_in_review(tmp_path):
    """A generic technical design waiting for review, with a checklist (the repository's own fixture)."""
    from tests.e2e.planner_test_helpers import seed_approved_baseline

    info, _ = seed_approved_baseline(tmp_path / "docs-project", feature="order-intake", design_approved=False)
    return info


def _document(info) -> dict:
    return next(d for d in ok(call(info, "approval.pending", {}, source="plugin"))["decisions"] if d["kind"] == "document.design")


def test_a_document_in_review_is_one_decision_with_its_checklist_and_approve_only_when_it_is_ticked(tmp_path) -> None:
    info = _design_in_review(tmp_path)
    ok(call(info, "approval.secret", {"secret": SECRET}))
    waiting = _document(info)
    assert [a["value"] for a in waiting["answers"]] == ["tick-checklist", "request-changes", "reject", "comment"]   # no Approve yet
    assert "3 questions left for you" in waiting["detail"] and "002-TECHNICAL-DESIGN.md" in waiting["detail"] and waiting["checklist"]
    items = list(waiting["checklist"])
    base = {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"], "sha256": waiting["sha256"], "reviewer": "Rohit Roy"}
    refused = form(info, {**base, "answer": "approve"}, form_id="frm_doc_early")
    assert not refused["ok"]                                                    # not offered, and refused if sent anyway
    ok(form(info, {**base, "answer": "tick-checklist", "ticked": items[:2]}, form_id="frm_doc_t1"))
    part = _document(info)
    assert "1 question left for you" in part["detail"] and [a["value"] for a in part["answers"]][0] == "tick-checklist"
    approved = ok(form(info, {**base, "answer": "tick-checklist", "ticked": part["checklist"]}, form_id="frm_doc_t2"))
    assert approved["recorded"] is True and approved["approved"] is True        # the last question ticked approves it, as the form says
    with StateStore(info.state_db, info.workspace_id) as store:
        row = store.read().execute("SELECT decision, actor_name, source, content_sha256 FROM human_decision ORDER BY rowid DESC LIMIT 1").fetchone()
    assert (row["decision"], row["actor_name"], row["source"]) == ("APPROVED", "Rohit Roy", "CHAT") and row["content_sha256"]
    assert not any(d["kind"] == "document.design" for d in ok(call(info, "approval.pending", {}, source="plugin"))["decisions"])


def test_a_document_can_be_rejected_with_a_reason_and_only_with_one(tmp_path) -> None:
    info = _design_in_review(tmp_path)
    ok(call(info, "approval.secret", {"secret": SECRET}))
    waiting = _document(info)
    base = {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"], "sha256": waiting["sha256"], "reviewer": "Rohit Roy"}
    assert not form(info, {**base, "answer": "reject"}, form_id="frm_doc_noreason")["ok"]
    assert ok(form(info, {**base, "answer": "request-changes", "reason": "Name the retention rule."}, form_id="frm_doc_rej"))["recorded"] is True
    with StateStore(info.state_db, info.workspace_id) as store:
        row = store.read().execute("SELECT decision, reason FROM human_decision ORDER BY rowid DESC LIMIT 1").fetchone()
    assert row["decision"] == "REJECTED" and row["reason"].startswith("Changes requested: Name the retention")
    from dridh.designer.service import DesignerService

    after = DesignerService(info).status(waiting["subject"])  # the same session is open again and carries the person's words
    assert after["status"] == "INQUIRY" and after["changes_requested"][0]["wanted"] == "Name the retention rule."
    assert not after["topics_missing"]


KEYWORD = "sk-" + __import__("secrets").token_hex(12)  # made for each run, against no service


def test_the_key_from_opencodes_integration_is_stored_for_the_plugin_only_and_never_echoed(project) -> None:
    from dridh.jev import providers

    ok(call(project, "approval.secret", {"secret": SECRET}))
    # an agent, the tools' own source, no secret, a wrong secret: all refused, and none of them returns the key
    for refused in (call(project, "approval.key", {"key": KEYWORD, "provider": "judge", "form_secret": SECRET}, agent="dridh/coordinator", source="plugin-form"),
                    call(project, "approval.key", {"key": KEYWORD, "provider": "judge", "form_secret": SECRET}, source="plugin"),
                    form_key(project, secret=None), form_key(project, secret="wrong")):
        assert not refused["ok"] and KEYWORD not in json.dumps(refused)
    stored = ok(call(project, "approval.key", {"key": KEYWORD, "provider": "judge", "form_secret": SECRET}, source="plugin-form"))
    assert stored == {"stored": True, "provider": "judge", "key": "saved (not shown)"} and KEYWORD not in json.dumps(stored)
    from dridh.config.dridh_yaml import load_user_config, user_config_path

    assert load_user_config().jev.keys["judge"] == KEYWORD and (user_config_path().stat().st_mode & 0o077) == 0  # kept for the person only
    assert providers  # the module the CLI's `jev key` uses
    assert not call(project, "approval.key", {"key": "  ", "provider": "judge", "form_secret": SECRET}, source="plugin-form")["ok"]


def form_key(project, *, secret):
    return call(project, "approval.key", {"key": KEYWORD, "provider": "judge", **({"form_secret": secret} if secret else {})}, source="plugin-form")


# ------------------------------------------------------------------- approval.key: the copy follows OpenCode's key screen

def test_a_key_disconnected_on_opencodes_key_screen_is_forgotten_but_the_persons_own_key_stays(project) -> None:
    from dridh.config.dridh_yaml import load_user_config
    from dridh.jev import providers

    ok(call(project, "approval.secret", {"secret": SECRET}))
    providers.set_key("litellm", "my-own-key-typed-at-a-terminal")  # the person's own key: never removed for them
    stored = ok(call(project, "approval.key", {"key": "key-from-opencode-12345", "provider": "opencode", "form_secret": SECRET}, source="plugin-form"))
    assert stored["stored"] is True and "key-from-opencode" not in json.dumps(stored)
    config = load_user_config()
    assert config.jev.keys["opencode"] == "key-from-opencode-12345" and config.jev.from_opencode == ["opencode"]

    # disconnected in OpenCode: only its copy goes
    cleared = ok(call(project, "approval.key", {"clear": True, "form_secret": SECRET}, source="plugin-form"))
    assert cleared == {"cleared": ["opencode"]}
    config = load_user_config()
    assert "opencode" not in config.jev.keys and config.jev.keys["litellm"] == "my-own-key-typed-at-a-terminal"
    assert config.jev.from_opencode == []
    # nothing more to clear; and a key the person saves themselves later is not marked as OpenCode's
    assert ok(call(project, "approval.key", {"clear": True, "form_secret": SECRET}, source="plugin-form")) == {"cleared": []}
    providers.set_key("opencode", "typed-by-the-person-0001")
    assert load_user_config().jev.from_opencode == []


def test_clearing_needs_the_plugins_secret_like_storing(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    refused(call(project, "approval.key", {"clear": True}, source="plugin-form"), "needs the server plugin's secret")
    refused(call(project, "approval.key", {"clear": True, "form_secret": SECRET}, agent=COORDINATOR), "not available")


# --------------------------------------------------------------------------------------- a finished report

@pytest.fixture
def report(project) -> dict:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    ok(form(project, {**_binding(_plan(project)), "answer": "start"}, form_id="frm_start"))
    Driver(project, AGENTS).run()
    return next(d for d in ok(call(project, "approval.pending"))["decisions"] if d["kind"] == "research.report")


def test_a_report_offers_to_read_approve_or_change_it(project, report) -> None:
    assert [a["value"] for a in report["answers"]] == ["read-report", "approve", "text", "facts"]


@pytest.mark.parametrize("answer", ["text", "facts"])
def test_asking_for_changes_needs_the_persons_words(project, report, answer: str) -> None:
    refused(form(project, {**_binding(report), "answer": answer}, form_id="frm_no_words"), "Say what should change")
    ok(form(project, {**_binding(report), "answer": answer, "values": {"words": "Say which file to change."}}, form_id="frm_words"))
    with StateStore(project.state_db, project.workspace_id) as store:
        assert store.read().execute("SELECT decision, wanted FROM research_decision").fetchone()[:] == ("CHANGES", "Say which file to change.")
        assert _state(store) == "RUNNING"


def test_a_form_decision_is_the_persons_even_though_every_bridge_call_carries_the_agent_marker(project, report, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge process always has DRIDH_AGENT_SESSION set (it runs for agents), so a decision made there would be refused as
    an agent's. The form handler's own answer is the person's: recorded under their name, with the revision and hash."""
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    payload = {**_binding(report), "answer": "approve"}

    def decisions() -> int:
        with StateStore(project.state_db, project.workspace_id) as store:
            return store.read().execute("SELECT count(*) FROM research_decision").fetchone()[0]

    # the tools' own source, even with the right secret; an agent, whatever the source; no secret; a wrong one; the CLI source
    assert not form(project, payload, source="plugin", form_id="frm_a")["ok"]
    assert not call(project, "approval.record", {**payload, "form_id": "frm_b", "form_secret": SECRET}, agent=COORDINATOR, source="plugin-form")["ok"]
    assert not form(project, payload, secret=None, form_id="frm_c")["ok"]
    assert not form(project, payload, secret="wrong", form_id="frm_d")["ok"]
    assert not form(project, payload, source="cli", form_id="frm_e")["ok"]
    # and the decision itself, called from an agent's process
    from dridh.common.errors import DridhError
    from dridh.research import report as reports

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection, pytest.raises(DridhError):
        reports.decide(connection, project, "RS-001", answer="approve", revision=report["revision"], sha256=report["sha256"], reviewer="Mallory")
    assert decisions() == 0
    # the handler itself, as it should, can
    assert ok(form(project, payload, form_id="frm_f"))["recorded"] is True and decisions() == 1
    with StateStore(project.state_db, project.workspace_id) as store:
        row = store.read().execute("SELECT decided_by, report_revision, report_sha256, decision FROM research_decision").fetchone()
        assert tuple(row) == ("human:Rohit Roy", report["revision"], report["sha256"], "APPROVED") and _state(store) == "APPROVED"


def test_the_report_is_read_from_the_form(project, report) -> None:
    shown = ok(call(project, "approval.card", {"which": "report-text", "subject": report["subject"]}))
    assert shown["title"] == f"The report for {report['subject']}" and len(shown["text"]) > 200
    assert not any(line.startswith(("#", ">")) for line in shown["text"].splitlines())  # plain text: a form shows the marks


def test_dridh_is_updated_from_a_folder_that_is_no_dridh_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from dridh.approvals import jobs

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    ran = []
    monkeypatch.setattr(jobs, "run_command", lambda info, argv: ran.append((info.project_root, argv)) or {"ok": True, "data": {}})
    folder = tmp_path / "plain"
    folder.mkdir()
    plain = SimpleNamespace(project_root=folder)
    ok(call(plain, "approval.secret", {"secret": SECRET}))
    listed = ok(call(plain, "approval.pending", {"offers": True}))["decisions"]
    assert [d["kind"] for d in listed] == ["update.run"] and listed[0]["offer"] is True
    answer = {"kind": "update.run", "subject": "dridh", "answer": "update", "reviewer": "Rohit Roy"}
    refused(call(plain, "approval.record", {**answer, "form_id": "frm_none"}), "form handler")  # an agent cannot
    assert ok(form(plain, answer, form_id="frm_update"))["result"]["ok"] is True
    assert ran == [(folder, ["update"])] and not (folder / ".opencode").exists()
    refused(form(plain, answer, form_id="frm_update"), "already answered")
    assert len(ran) == 1
    refused(call(plain, "approval.pending"), "WORKSPACE_NOT_FOUND")  # nothing waits in a folder that is no project


def test_an_older_release_is_not_offered_as_an_update(monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh import updates
    from dridh.approvals import actions

    for latest, said in (("0.20.0", False), ("0.21.0", True)):
        monkeypatch.setattr(updates, "status", lambda latest=latest: {"version": "0.21.0rc1", "automatic": True, "latest": latest})
        assert ("The last check found" in actions._update_offers(None, {})[0].detail) is said


def test_asking_what_waits_leaves_the_database_files_as_they_were(project) -> None:
    """The plugin asks again when these files change: if asking changed them, it would ask every three seconds for ever."""
    files = [project.state_db, project.state_db.with_name(project.state_db.name + "-wal")]
    look = lambda: [(f.stat().st_mtime_ns, f.stat().st_size) if f.exists() else None for f in files]  # noqa: E731
    ok(call(project, "approval.pending"))  # the first one may settle what an earlier writer left
    before = look()
    for _ in range(3):
        ok(call(project, "approval.pending"))
    assert look() == before
    ok(call(project, "approval.pending", agent="dridh/coordinator"))  # an agent's question is still recorded
    with StateStore(project.state_db, project.workspace_id) as store:
        rows = store.read().execute("SELECT caller_agent FROM tool_invocation WHERE operation='approval.pending'").fetchall()
    assert [row[0] for row in rows] == ["dridh/coordinator"]
