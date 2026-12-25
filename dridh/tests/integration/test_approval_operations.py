"""The two approval operations: listing what waits for the person (read-only), and recording a form's answer.

Callers: approval.pending is the plugin's, and the Coordinator may read it; no other agent may.
approval.record is the server plugin's alone - the form handler calls it as itself (source plugin,
no agent), which the dridh.bridge and dridh.research tools can never send since they always carry
the agent of the session they run in. Real workspace, real bridge protocol, no mocks.
"""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import brief, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

COORDINATOR = "dridh/coordinator"
RESEARCHER = "dridh/researcher"
BRIEF = {"title": "Job queues for a small service", "restated": "Which job queue libraries suit a small Python service?",
         "questions": ["Which libraries are maintained?", "Which fit Python and AWS?"],
         "scope": {"in": ["app"], "out": ["mobile"]}, "sources": [{"kind": "web", "why": "the libraries' own docs"}],
         "deliverables": ["a shortlist with reasons"], "method": "Read the docs and compare."}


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


@pytest.fixture(autouse=True)
def wait_for_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    """The brief waits for the person (the suite sets auto for the older tests): a plan decision is pending."""
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "wait")


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "app").mkdir(parents=True)
    (root / "app" / "orders.py").write_text("def lookup(order_id):\n    return order_id\n")
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    info, _ = init_workspace(root, mode="existing")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Which job queue libraries suit a small Python service?",
                       mode="technology", actor="agent:dridh/coordinator")
        brief.record(connection, info, "RS-001", BRIEF, "agent:dridh/researcher")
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
    plan = next((item for item in listed["decisions"] if item["kind"] == "research.plan"), None)
    assert plan is not None, listed
    assert [answer["value"] for answer in plan["answers"]] == ["start", "change", "show-plan", "cancel"]  # equal weights only when the plan proposes weights
    assert plan["continues"] == "Continue RS-001."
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
    return next(item for item in ok(call(project, "approval.pending"))["decisions"] if item["kind"] == "research.plan")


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


def test_the_form_handler_records_the_answer_and_a_replay_is_refused(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    payload = {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
               "answer": "start", "reviewer": "Rohit Roy"}
    recorded = ok(form(project, payload))
    assert recorded["recorded"] is True and recorded["answer"] == "start" and recorded["reviewer"] == "Rohit Roy"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert brief.current(store.read(), "RS-001")["decision"]["decision"] == "AGREED"
    # the same form again: refused as a replay, before anything else
    refused(form(project, payload), "already answered")
    # a NEW form for a decision that is no longer waiting is refused too
    refused(form(project, payload, form_id="frm_second"), "no longer waiting")


def test_an_outdated_form_is_refused_and_says_so(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.record(connection, project, "RS-001", {**BRIEF, "title": "Job queues, revised"}, "agent:dridh/researcher")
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


def _budget_form(project) -> dict:
    """A session paused at its token limit, and the pending budget decision."""
    from dridh.research import sessions
    from dridh.state.store import StateStore

    # an open session first: agree its brief through the plan form
    plan = _plan(project)
    ok(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                      "answer": "start", "reviewer": "Rohit Roy"}, form_id="frm_open_budget"))
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        budget = json.loads(connection.execute("SELECT budget_json FROM research_session").fetchone()[0])
        connection.execute("UPDATE research_session SET budget_json=?", (json.dumps({**budget, "max_total_tokens": 1_000}),))
        connection.execute("INSERT INTO research_usage (session_id, kind, amount, detail, recorded_at) "
                           "VALUES ('RS-001', 'tokens', 2000, '', '2026-12-22T10:00:00+00:00')")
        sessions.pause(connection, "RS-001", "budget", "agent")
    return next(item for item in ok(call(project, "approval.pending"))["decisions"] if item["kind"] == "research.budget")


def test_a_repeated_raise_budget_form_raises_nothing_twice(project) -> None:
    """Every kind records its form once (the form's id is the key): a replay changes nothing."""
    from dridh.state.store import StateStore

    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _budget_form(project)
    payload = {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"],
               "sha256": waiting["sha256"], "answer": "raise", "limit": 8_000, "reviewer": "Rohit Roy"}
    first = ok(form(project, payload, form_id="frm_budget"))
    assert first["recorded"] is True
    refused(form(project, payload, form_id="frm_budget"), "already answered")
    with StateStore(project.state_db, project.workspace_id) as store:
        limit = json.loads(store.read().execute("SELECT budget_json FROM research_session").fetchone()[0])["max_total_tokens"]
    assert limit == 8_000  # raised once


def test_raise_budget_needs_the_new_limit(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _budget_form(project)
    refused(form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"],
                           "sha256": waiting["sha256"], "answer": "raise", "reviewer": "Rohit Roy"}, form_id="frm_no_limit"),
            "number field")


# ------------------------------------------------------------------------------ a dossier decision and its reason

def _dossier_decision(project, monkeypatch: pytest.MonkeyPatch, *, report: bool = True) -> dict:
    """A generic dossier in review (made through the research code, as the Researcher's calls would), and its pending decision."""
    from dridh.research import dossier, evidence, findings

    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    actor = "agent:dridh/researcher"
    question = "Does lookup() return the id it is given?"
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        sid = sessions.start(connection, project, question=question, mode="codebase", actor=actor, new=True)["session_id"]
        sessions.record_plan(connection, sid, {"questions": [question], "method": "read the code"}, actor)
        ref = evidence.capture_code(connection, project, session_id=sid, repository=project.project_root.name,
                                    root=project.project_root, path="app/orders.py", lines=(1, 2), actor=actor)
        findings.record_finding(connection, project, session_id=sid, claim="lookup() returns its argument.",
                                classification="VERIFIED", evidence=[f"{ref['evidence_id']}.1"], question=question, actor=actor)
        dossier.generate(connection, project, session_id=sid, actor=actor, sections={
            "brief": question, "method": "Read the code at HEAD.", "analysis": "lookup() returns its argument.",
            "conclusions": ["It returns the id."], "code_locations": ["app/orders.py"]})
    if report:  # the readable report comes first: Approve is offered once it is written
        from dridh.research import report as reports
        from tests.e2e.report_fixture import report_synthesis

        synthesis = report_synthesis(project.project_root, sid)
        with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
            reports.write(connection, project, sid, synthesis, "agent:dridh/reporter")
    waiting = next(item for item in ok(call(project, "approval.pending"))["decisions"]
                   if item["kind"] == "research.dossier" and item["subject"] == sid)
    return waiting


def _dossier_payload(waiting: dict, answer: str, **more) -> dict:
    return {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"], "sha256": waiting["sha256"],
            "answer": answer, "reviewer": "Rohit Roy", **more}


def test_a_dossier_offers_approve_request_changes_and_reject(project, monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = _dossier_decision(project, monkeypatch)
    assert [item["value"] for item in waiting["answers"]] == ["read-report", "approve", "next-section", "show-sources", "request-changes", "reject"]
    assert waiting["fields"] == []  # a reason is part of every dossier form, not an extra input of this kind


@pytest.mark.parametrize("answer", ["reject", "request-changes"])
def test_rejecting_or_asking_for_changes_needs_a_reason_and_records_it(project, monkeypatch: pytest.MonkeyPatch, answer: str) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    refused(form(project, _dossier_payload(waiting, answer), form_id="frm_no_reason"), "needs a reason")
    recorded = ok(form(project, _dossier_payload(waiting, answer, reason="The conclusion is stronger than the evidence."), form_id="frm_reason"))
    assert recorded["recorded"] is True
    from dridh.research import dossier

    with StateStore(project.state_db, project.workspace_id) as store:
        latest = dossier.latest_dossier(store.read(), waiting["subject"])
    assert latest["status"] == {"reject": "REJECTED", "request-changes": "CHANGES_REQUESTED"}[answer]


def test_approving_needs_no_reason(project, monkeypatch: pytest.MonkeyPatch) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    assert ok(form(project, _dossier_payload(waiting, "approve"), form_id="frm_approve"))["recorded"] is True


def test_a_form_decision_is_recorded_as_chat_even_though_every_bridge_call_carries_the_agent_marker(project, monkeypatch: pytest.MonkeyPatch) -> None:
    """The bridge process always has DRIDH_AGENT_SESSION set (it runs for agents), so a decision made there would be refused as
    an agent's. The form handler's own answer is the person's: recorded under their name, with the revision and hash, as CHAT."""
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    recorded = ok(form(project, _dossier_payload(waiting, "approve"), form_id="frm_chat"))
    assert recorded["recorded"] is True
    with StateStore(project.state_db, project.workspace_id) as store:
        row = store.read().execute("SELECT actor_name, source, revision_id, content_sha256, decision FROM human_decision "
                                   "WHERE subject_id=?", (waiting["subject"],)).fetchone()
    assert (row["actor_name"], row["source"], row["decision"]) == ("Rohit Roy", "CHAT", "APPROVED")
    assert row["revision_id"] and row["content_sha256"] == waiting["sha256"]
    # the marker still refuses everything else: a command in an agent's shell cannot decide
    from dridh.approvals.human_approval import refuse_agent_session
    from dridh.common.errors import DridhError

    with pytest.raises(DridhError):
        refuse_agent_session()


def test_the_name_given_on_a_form_is_remembered_for_the_next_one(project, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.approvals import decisions as service

    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    assert not ok(call(project, "approval.pending", {}, source="plugin"))["reviewer_known"]  # the first time: asked
    ok(form(project, _dossier_payload(waiting, "approve"), form_id="frm_name"))
    assert service.remembered() == "Rohit Roy"
    assert ok(call(project, "approval.pending", {}, source="plugin"))["reviewer"] == "Rohit Roy"


def test_change_my_name_records_no_decision_and_keeps_the_name(project, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.approvals import decisions as service

    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    answered = ok(form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "answer": "change-name",
                                 "reviewer": "R. Roy"}, form_id="frm_rename"))
    assert answered["recorded"] is False and answered["renamed"] is True
    assert service.remembered() == "R. Roy"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert store.read().execute("SELECT count(*) FROM human_decision").fetchone()[0] == 0
    assert ok(call(project, "approval.pending", {}, source="plugin"))["reviewer"] == "R. Roy"  # the next card says so
    # without the handler's secret nobody can rename the person
    refused = form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "answer": "change-name", "reviewer": "Mallory"},
                   secret="wrong", form_id="frm_rename2")
    assert not refused["ok"] and service.remembered() == "R. Roy"


def test_under_the_marker_only_the_form_handler_with_its_secret_can_record(project, monkeypatch: pytest.MonkeyPatch) -> None:
    """Every other way to record a human decision still refuses under the agent marker the bridge always carries."""
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    monkeypatch.setenv("DRIDH_AGENT_SESSION", "1")
    payload = _dossier_payload(waiting, "approve")
    def decisions() -> int:
        with StateStore(project.state_db, project.workspace_id) as store:
            return store.read().execute("SELECT count(*) FROM human_decision").fetchone()[0]

    # the tools' own source, even with the right secret
    assert not form(project, payload, source="plugin", form_id="frm_a")["ok"]
    # an agent, whatever the source or secret
    assert not call(project, "approval.record", {**payload, "form_id": "frm_b", "form_secret": SECRET}, agent="dridh/coordinator",
                    source="plugin-form")["ok"]
    # the handler's source without the secret, and with a wrong one
    assert not form(project, payload, secret=None, form_id="frm_c")["ok"]
    assert not form(project, payload, secret="wrong", form_id="frm_d")["ok"]
    # the CLI source
    assert not form(project, payload, source="cli", form_id="frm_e")["ok"]
    assert decisions() == 0
    # and the decision commands themselves
    from dridh.common.errors import DridhError
    from dridh.research import dossier as dossier_module

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection, pytest.raises(DridhError):
        dossier_module.decide(connection, project, session_id=waiting["subject"], decision="APPROVED", reviewer="Mallory")
    assert decisions() == 0
    # the handler itself, as it should, can
    assert ok(form(project, payload, form_id="frm_f"))["recorded"] is True and decisions() == 1


def test_the_status_and_decisions_cards_come_from_dridhs_records(project) -> None:
    decisions = ok(call(project, "approval.card", {"which": "decisions"}))
    assert decisions["count"] == 1 and "RS-001" in decisions["text"] and "plan" in decisions["text"].lower()
    status = ok(call(project, "approval.card", {"which": "status"}))
    assert "Research sessions: 1" in status["text"] and "Waiting for you: 1" in status["text"] and "RS-001" in status["text"]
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


def test_the_plan_form_says_what_is_being_approved(project) -> None:
    plan = ok(call(project, "approval.pending", {}, source="plugin"))["decisions"][0]
    text = plan["detail"]
    assert "Which job queue libraries suit a small Python service?" in text
    assert "Which libraries are maintained?" in text                      # the sub-questions
    assert "In scope: app; Out of scope: mobile" in text                  # scope in and out
    assert "Budget: 4M tokens" in text
    assert len(text.split("\n")) <= 11                                    # what leaves the choices on screen in 24 rows
    full = ok(call(project, "approval.card", {"which": "plan", "subject": "RS-001"}))
    assert full["title"].startswith("The full plan") and "Sources:" in full["text"] and "Method:" in full["text"] and "It will produce:" in full["text"]
    assert "In scope:" in full["text"] and "Out of scope:" in full["text"]


def test_the_paused_card_names_the_limit_what_was_used_and_how_far_it_got(project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    from dridh.research import sessions as sessions_module

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        sid = sessions_module.start(connection, project, question="Which job queues have a hosted free tier?", mode="technology",
                                    actor="agent:dridh/coordinator", new=True)["session_id"]
        limit = json.loads(sessions_module.get(connection, sid)["budget_json"])["max_total_tokens"]
        sessions_module.record_usage(connection, sid, "tokens", limit)
        with pytest.raises(Exception):  # noqa: B017 - the refusal that pauses it
            sessions_module.require_open(connection, sid, "agent:dridh/researcher")
    paused = next(d for d in ok(call(project, "approval.pending", {}, source="plugin"))["decisions"] if d["kind"] == "research.budget")
    assert f"{limit:,} of {limit:,}" in paused["detail"] and "Tokens" in paused["detail"]
    assert "Progress:" in paused["detail"]
    assert paused["limit"] == {"name": "max_total_tokens", "label": "token", "current": limit, "suggested": limit * 2, "decimal": False}


def test_the_dossier_form_summarises_and_opens_sections_and_sources(project, monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = _dossier_decision(project, monkeypatch)
    text = waiting["detail"]
    assert text.index("Answer:") < text.index("Top findings:") < text.index("Revision 1")  # the answer, the findings, then the counts
    assert "(F-001; EV-001)" in text and "1 verified, 0 corroborated, 0 contested; validation passing" in text
    assert "1 of 1 question answered" in text
    first = ok(call(project, "approval.card", {"which": "dossier-section", "subject": waiting["subject"], "index": 0}))
    assert first["more"] is True and "(1 of" in first["title"]
    last = ok(call(project, "approval.card", {"which": "dossier-section", "subject": waiting["subject"], "index": 99}))
    assert last["more"] is False
    sources = ok(call(project, "approval.card", {"which": "dossier-sources", "subject": waiting["subject"]}))
    assert "app/orders.py" in sources["text"]
    ok(call(project, "approval.secret", {"secret": SECRET}))
    for answer in ("show-plan", "next-section", "show-sources"):  # they show, they never decide
        assert not form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"],
                                  "sha256": waiting["sha256"], "answer": answer, "reviewer": "Rohit Roy"}, form_id=f"frm_{answer}")["ok"]


def test_a_changed_source_takes_approve_away_and_says_what_to_choose(project, monkeypatch: pytest.MonkeyPatch) -> None:
    """Found by a person: the form offered Approve, refused it, and cut the reason in the middle of a word."""
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch)
    assert waiting["suggested_reason"] is None or waiting["suggested_reason"] == ""
    (project.project_root / "app" / "orders.py").write_text("def lookup(order_id):\n    return None\n")
    refused(form(project, _dossier_payload(waiting, "approve"), form_id="frm_changed"), "stale")  # an older form: checked again now
    now = next(d for d in ok(call(project, "approval.pending"))["decisions"] if d["subject"] == waiting["subject"])
    values = [answer["value"] for answer in now["answers"]]
    assert "approve" not in values and "request-changes" in values and "read-report" in values
    first = now["detail"].split("\n\n")[0]
    assert first.startswith("**This version can't be approved:** One source has changed") and "orders.py" in first and "Request changes" in first
    assert "orders.py" in now["suggested_reason"]
    ok(form(project, _dossier_payload(now, "request-changes", reason=now["suggested_reason"]), form_id="frm_ask"))


def test_the_report_is_read_from_the_form(project, monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = _dossier_decision(project, monkeypatch)
    shown = ok(call(project, "approval.card", {"which": "report-text", "subject": waiting["subject"]}))
    assert shown["title"] == f"The report for {waiting['subject']}" and len(shown["text"]) > 200
    assert not any(line.startswith(("#", ">")) for line in shown["text"].splitlines())  # plain text: a form shows the marks
    from dridh.research import view

    with StateStore(project.state_db, project.workspace_id) as store:
        built = view.build(store.read(), project, waiting["subject"])
    assert (project.project_root / built["report"]["path"]).is_file()  # what the desktop's Open report opens
    listed = ok(call(project, "approval.card", {"which": "research"}))
    assert built["report"]["path"] in listed["text"]


def test_a_new_limit_must_be_higher(project, monkeypatch: pytest.MonkeyPatch) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    from dridh.research import sessions as sessions_module

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        sid = sessions_module.start(connection, project, question="Which job queues have a hosted free tier?", mode="technology",
                                    actor="agent:dridh/coordinator", new=True)["session_id"]
        limit = json.loads(sessions_module.get(connection, sid)["budget_json"])["max_total_tokens"]
        sessions_module.record_usage(connection, sid, "tokens", limit)
        with pytest.raises(Exception):  # noqa: B017
            sessions_module.require_open(connection, sid, "agent:dridh/researcher")
    for given in (limit, limit - 1):
        refused = form(project, {"kind": "research.budget", "subject": sid, "answer": "raise", "reviewer": "Rohit Roy", "limit": given},
                       form_id=f"frm_{given}")
        assert not refused["ok"], given
    assert ok(form(project, {"kind": "research.budget", "subject": sid, "answer": "raise", "reviewer": "Rohit Roy", "limit": limit * 2},
                   form_id="frm_higher"))["recorded"] is True
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), sid)["state"] == "OPEN"  # raised and continued in one answer


def test_the_plan_card_shows_the_proposed_comparison_one_line_per_fact(project) -> None:
    comparison = {"options": [{"id": "a", "label": "Library A", "kind": "buy"}, {"id": "b", "label": "Library B", "kind": "buy"}],
                  "criteria": [{"id": "fit", "label": "Fit", "kind": "categorical", "direction": "higher", "mapping": {"yes": "1", "no": "0"},
                                "definition": "Fit with Python", "evidence": "documentation"}],
                  "weights": {"fit": "100"}}
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.record(connection, project, "RS-001", {**BRIEF, "comparison": comparison}, "agent:dridh/researcher")
    plan = ok(call(project, "approval.pending", {}, source="plugin"))["decisions"][0]
    assert "Compares: Library A, Library B  \nWeights (suggested): Fit 100  \n" in plan["detail"]
    assert "?\n\n- Which libraries are maintained?\n- Which fit Python and AWS?" in plan["detail"]  # one sub-question per line
    full = ok(call(project, "approval.card", {"which": "plan", "subject": "RS-001"}))["text"]
    assert "Comparison:" in full and "Options: Library A, Library B" in full  # the whole table is in the full plan


def test_a_cost_or_time_limit_can_be_raised_from_the_form_and_must_be_higher(project, monkeypatch: pytest.MonkeyPatch) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    from dridh.research import sessions as sessions_module

    for kind, field, decimal, usage in (("model_cost", "max_model_cost_usd", True, "cost_usd"), ("operations", "max_operations", False, "operation")):
        with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
            sid = sessions_module.start(connection, project, question=f"Which job queues have a hosted free tier? {kind}", mode="technology",
                                        actor="agent:dridh/coordinator", new=True)["session_id"]
            budget = json.loads(sessions_module.get(connection, sid)["budget_json"])
            current = budget[field]
            # the stopped limit is the one nearest to its limit: make it this one
            connection.execute("UPDATE research_session SET budget_json=? WHERE id=?", (json.dumps({**budget, field: 1}), sid))
            sessions_module.record_usage(connection, sid, usage, 1)
            sessions_module.pause(connection, sid, "budget", "dridh:test")
        paused = next(d for d in ok(call(project, "approval.pending", {}, source="plugin"))["decisions"]
                      if d["kind"] == "research.budget" and d["subject"] == sid)
        assert paused["limit"]["name"] == field and paused["limit"]["decimal"] is decimal, paused["limit"]
        assert paused["limit"]["current"] == 1 and paused["limit"]["suggested"] == 2
        for bad in (1, 0.5):
            assert not form(project, {"kind": "research.budget", "subject": sid, "answer": "raise", "reviewer": "Rohit Roy", "limit": bad},
                            form_id=f"frm_{field}_{bad}")["ok"]
        assert ok(form(project, {"kind": "research.budget", "subject": sid, "answer": "raise", "reviewer": "Rohit Roy", "limit": 2},
                       form_id=f"frm_{field}_ok"))["recorded"] is True
        with StateStore(project.state_db, project.workspace_id) as store:
            assert json.loads(sessions_module.get(store.read(), sid)["budget_json"])[field] == 2
        assert current  # the session's own limit was set before the test lowered it


COMPARISON = {"options": [{"id": "a", "label": "Library A", "kind": "buy"}, {"id": "b", "label": "Library B", "kind": "buy"}],
              "criteria": [{"id": "fit", "label": "Fit", "kind": "categorical", "direction": "higher", "mapping": {"yes": "1", "no": "0"},
                            "definition": "Fit with Python", "evidence": "documentation"},
                           {"id": "age", "label": "Age", "kind": "categorical", "direction": "higher", "mapping": {"old": "1", "new": "0"},
                            "definition": "How long it has existed", "evidence": "release history"},
                           {"id": "size", "label": "Size", "kind": "categorical", "direction": "lower", "mapping": {"big": "0", "small": "1"},
                            "definition": "Footprint", "evidence": "documentation"}],
              "weights": {"fit": "60", "age": "25", "size": "15"}}


def _plan_with_comparison(project) -> dict:
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.record(connection, project, "RS-001", {**BRIEF, "comparison": COMPARISON}, "agent:dridh/researcher")
    return ok(call(project, "approval.pending", {}, source="plugin"))["decisions"][0]


def _confirmation(project) -> tuple | None:
    with StateStore(project.state_db, project.workspace_id) as store:
        row = store.read().execute("SELECT plan_revision, comparison_sha256, confirmed_by FROM research_confirmation WHERE session_id='RS-001'").fetchone()
        plan = sessions.current_plan(store.read(), "RS-001")
    return None if row is None else (row["confirmed_by"], row["plan_revision"] == plan["revision"], plan["comparison"]["weights"])


def test_one_decision_agrees_the_brief_and_confirms_the_comparison_proposed_with_it(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan_with_comparison(project)
    assert _confirmation(project) is None                                # proposed, not yet confirmed
    ok(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                      "answer": "start", "reviewer": "Rohit Roy"}, form_id="frm_start"))
    by, current_revision, weights = _confirmation(project)
    assert by == "human:Rohit Roy" and current_revision and weights == {"age": "25", "fit": "60", "size": "15"}  # exactly what was shown
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), "RS-001")["state"] == "OPEN"


def test_use_equal_weights_agrees_and_confirms_equal_weights_in_one_decision(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan_with_comparison(project)
    ok(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                      "answer": "weights", "reviewer": "Rohit Roy"}, form_id="frm_equal"))
    by, current_revision, weights = _confirmation(project)
    assert by == "human:Rohit Roy" and current_revision
    assert weights == {"fit": "33.33", "age": "33.33", "size": "33.34"} and sum(float(w) for w in weights.values()) == 100
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), "RS-001")["state"] == "OPEN"


def test_equal_weights_always_sum_to_one_hundred() -> None:
    for count in range(1, 12):
        criteria = [{"id": f"c{i}"} for i in range(count)]
        weights = brief.equal_weights({"criteria": criteria})
        from decimal import Decimal

        assert sum(Decimal(w) for w in weights.values()) == 100 and len(weights) == count


def test_a_brief_agreed_automatically_also_confirms_its_comparison(project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.record(connection, project, "RS-001", {**BRIEF, "comparison": COMPARISON}, "agent:dridh/researcher")
    by, current_revision, _ = _confirmation(project)
    assert by == "dridh:auto" and current_revision


def test_without_a_comparison_there_are_no_weights_to_share(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = ok(call(project, "approval.pending", {}, source="plugin"))["decisions"][0]
    assert "weights" not in [a["value"] for a in plan["answers"]]
    assert not form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                              "answer": "weights", "reviewer": "Rohit Roy"}, form_id="frm_w")["ok"]
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), "RS-001")["state"] == "BRIEFING"  # nothing was agreed


def test_the_research_and_documents_cards_list_what_exists_and_what_waits(project) -> None:
    research = ok(call(project, "approval.card", {"which": "research"}))
    assert research["title"] == "Research (1)" and "RS-001" in research["text"] and "waiting for you" in research["text"].lower()
    docs = ok(call(project, "approval.card", {"which": "docs"}))
    assert docs["title"].startswith("Documents (") and "text" in docs
    assert not call(project, "approval.card", {"which": "research"}, agent="dridh/researcher")["ok"]


def test_approve_is_offered_only_once_the_readable_report_exists(project, monkeypatch: pytest.MonkeyPatch) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _dossier_decision(project, monkeypatch, report=False)
    values = [a["value"] for a in waiting["answers"]]
    assert "approve" not in values and values[0] == "write-report" and waiting["report"]["exists"] is False
    assert "Readable report: not ready yet" in waiting["detail"]
    refused = form(project, _dossier_payload(waiting, "approve"), form_id="frm_early")
    assert not refused["ok"]                                                  # not offered, and not accepted if sent anyway
    assert not form(project, _dossier_payload(waiting, "write-report"), form_id="frm_wr")["ok"]
    # the Coordinator reads the status before it starts a Report Writer: no report yet, none for this revision
    status = ok(call(project, "research.status", {"session_id": waiting["subject"]}, agent="dridh/coordinator"))
    assert status["report"] == {"exists": False, "being_written": False, "writing_since": None, "dossier_revision": 1, "revision": None, "path": None}
    # the report is written (the Report Writer's own call): the same decision now offers Approve, and it records
    from dridh.research import report as reports
    from tests.e2e.report_fixture import report_synthesis

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        reports.write(connection, project, waiting["subject"], report_synthesis(project.project_root, waiting["subject"]), "agent:dridh/reporter")
    now = next(d for d in ok(call(project, "approval.pending"))["decisions"] if d["subject"] == waiting["subject"] and d["kind"] == "research.dossier")
    assert [a["value"] for a in now["answers"]][:2] == ["read-report", "approve"] and now["report"]["exists"] is True
    status = ok(call(project, "research.status", {"session_id": waiting["subject"]}, agent="dridh/coordinator"))
    assert status["report"]["exists"] is True and status["report"]["path"].endswith(".md")
    assert "Readable report: written" in now["detail"]
    assert ok(form(project, _dossier_payload(now, "approve"), form_id="frm_ok"))["recorded"] is True


def test_the_context_is_paged_and_the_report_a_person_approved_is_locked(project, monkeypatch: pytest.MonkeyPatch) -> None:
    waiting = _dossier_decision(project, monkeypatch, report=False)
    sid = waiting["subject"]
    context = ok(call(project, "research.report.context", {"session_id": sid}, agent="dridh/reporter"))
    assert context["pages"] >= 1 and context["dossier_state"]["session"] == "IN_REVIEW" and context["dossier_state"]["report"] is None
    assert [item["page"] for item in context["dossier_toc"]] == list(range(1, context["pages"] + 1)) and "dossier" not in context
    page = ok(call(project, "research.report.context", {"session_id": sid, "page": 1}, agent="dridh/reporter"))
    assert page["page"] == 1 and page["pages"] == context["pages"] and page["content"]
    refused = call(project, "research.report.context", {"session_id": sid, "page": 99}, agent="dridh/reporter")
    assert not refused["ok"] and "no page 99" in refused["error"]["message"] and "1 to" in refused["error"]["recovery"]
    # approve (a report first): the report the person read is the one that stays
    from dridh.research import report as reports
    from tests.e2e.report_fixture import report_synthesis

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        reports.write(connection, project, sid, report_synthesis(project.project_root, sid), "agent:dridh/reporter")
    ok(call(project, "approval.secret", {"secret": SECRET}))
    now = next(d for d in ok(call(project, "approval.pending"))["decisions"] if d["subject"] == sid and d["kind"] == "research.dossier")
    ok(form(project, _dossier_payload(now, "approve"), form_id="frm_appr"))
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), sid)["state"] == "APPROVED"
    before = ok(call(project, "research.status", {"session_id": sid}, agent="dridh/coordinator"))["report"]
    for operation, payload in (("research.report.context", {}), ("research.report.write", {"synthesis": report_synthesis(project.project_root, sid)})):
        refused = call(project, operation, {"session_id": sid, **payload}, agent="dridh/reporter")
        assert not refused["ok"] and "approved this report" in refused["error"]["message"]
    assert ok(call(project, "research.status", {"session_id": sid}, agent="dridh/coordinator"))["report"] == before


def test_a_refusal_for_a_session_that_is_not_in_review_names_the_next_step(project) -> None:
    refused = call(project, "research.report.context", {"session_id": "RS-001"}, agent="dridh/reporter")
    assert not refused["ok"] and "Next step:" in refused["error"]["recovery"] and "plan" in refused["error"]["recovery"].lower()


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


# ------------------------------------------------------------------------- a comparison proposed after the plan

LATER_COMPARISON = {"options": [{"id": "a", "label": "Library A"}, {"id": "b", "label": "Library B"}],
              "criteria": [{"id": "ease", "definition": "How easy it is to run", "direction": "higher", "kind": "categorical",
                            "mapping": {"easy": 1, "hard": 0}, "evidence": "the library's own docs"},
                           {"id": "price", "definition": "What it costs", "direction": "lower", "kind": "numeric", "unit": "USD/month",
                            "evidence": "the price page"}],
              "weights": {"ease": 60, "price": 40}, "assumptions": []}


def _comparison_after_the_plan(project) -> dict | None:
    from dridh.research import comparison

    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, "RS-001", "AGREED", actor="human:Rohit Roy", source="CLI")
        sessions.record_plan(connection, "RS-001", {"questions": ["Which one is easier?"], "method": "Read the docs"}, "agent:dridh/researcher")
        comparison.define(connection, "RS-001", LATER_COMPARISON, "agent:dridh/researcher")
    return next((item for item in ok(call(project, "approval.pending"))["decisions"] if item["kind"] == "research.comparison"), None)


def _answer(project, waiting: dict, answer: str, **more) -> dict:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    return form(project, {"kind": waiting["kind"], "subject": waiting["subject"], "revision": waiting["revision"],
                          "sha256": waiting["sha256"], "answer": answer, "reviewer": "Rohit Roy", **more})


def test_a_comparison_proposed_after_the_plan_has_its_own_form(project) -> None:
    """0.19: Dridh told the agent that a form would appear, and none did; the dossier could never be written."""
    waiting = _comparison_after_the_plan(project)
    assert waiting is not None
    assert "Library A" in waiting["detail"] and "weight 60" in waiting["detail"]
    assert [item["value"] for item in waiting["answers"]] == ["confirm", "request-changes"]
    assert ok(_answer(project, waiting, "confirm"))["recorded"] is True
    assert _confirmation(project) is not None
    assert not any(item["kind"] == "research.comparison" for item in ok(call(project, "approval.pending"))["decisions"])


def test_asking_for_another_comparison_keeps_what_the_person_wrote_and_waits_for_the_next_one(project) -> None:
    waiting = _comparison_after_the_plan(project)
    refused(_answer(project, waiting, "request-changes"), "Say what should change")
    from dridh.approvals import pending as approvals_module

    approvals_module._FORM_SECRET = None
    ok(_answer(project, waiting, "request-changes", reason="Price matters most to me"))
    assert not any(item["kind"] == "research.comparison" for item in ok(call(project, "approval.pending"))["decisions"])
    with StateStore(project.state_db, project.workspace_id) as store:
        note = store.read().execute("SELECT note FROM research_brief_decision ORDER BY rowid DESC LIMIT 1").fetchone()[0]
    assert "Price matters most to me" in note
    assert _confirmation(project) is None


# ------------------------------------------------------------------------------ research that stopped goes on

def _open(project, sid: str = "RS-001"):
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE research_session SET state='OPEN' WHERE id=?", (sid,))


def _waiting(project, kind: str, **payload) -> dict | None:
    return next((d for d in ok(call(project, "approval.pending", payload))["decisions"] if d["kind"] == kind), None)


def test_a_limit_is_raised_with_one_choice_and_never_by_a_slip(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    waiting = _budget_form(project)
    assert "stopped at a limit" in waiting["title"] and "Tokens: 2,000 of 1,000 (limit reached)" in waiting["detail"]
    assert [(a["value"], a["label"]) for a in waiting["answers"]][:2] == [
        ("raise-to", "Raise the token limit to 2,000 and continue"), ("raise", "Choose another limit")]
    base = {"kind": "research.budget", "subject": "RS-001", "reviewer": "Rohit Roy"}
    refused(form(project, {**base, "answer": "raise", "limit": 800_500}, form_id="frm_slip"), "more than 10 times")
    refused(form(project, {**base, "answer": "continue"}, form_id="frm_over"), "not one this decision allows")  # it would only stop again


def test_a_pause_that_is_no_limit_offers_to_go_on_not_to_raise_one(project) -> None:
    from dridh.research import executions

    ok(call(project, "approval.secret", {"secret": SECRET}))
    _open(project)
    step = {"tokens": {"input": 10, "output": 1, "reasoning": 0, "cache": {"read": 0, "write": 0}}, "cost": 0.1}
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        executions.bind(connection, "RS-001", "ses_r", "dridh/researcher")
        for seq in (5, 9):
            executions.on_event(connection, opencode_session_id="ses_r", type_="session.step.ended", seq=seq, event_id=f"e{seq}",
                                continuous_from=seq, data=step)
        assert sessions.check_before_model_call(connection, "RS-001", "opencode:model.request")
    waiting = _waiting(project, "research.budget")
    assert [a["value"] for a in waiting["answers"]] == ["continue", "no"] and "No limit was reached" in waiting["detail"]
    ok(form(project, {"kind": "research.budget", "subject": "RS-001", "answer": "continue", "reviewer": "Rohit Roy"}, form_id="frm_go_on"))
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), "RS-001")["state"] == "OPEN"
        assert sessions.continue_requested(store.read(), "RS-001")


@pytest.mark.parametrize("reason", ["interrupted", "failed", "stopped", "outcome_unknown"])
def test_resuming_hands_the_session_back_to_the_researcher(project, reason: str) -> None:
    _open(project)
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        sessions.pause(connection, "RS-001", reason, "agent")
    offer = _waiting(project, "research.control", offers=True)
    assert offer["argv"]["resume"] == ["research", "continue", "RS-001"]  # not only reopened
    assert offer["continues"].startswith("Continue RS-001: hand the same session to the Researcher")


def test_an_open_session_nobody_works_on_can_be_continued_from_the_actions(project) -> None:
    _open(project)
    offer = _waiting(project, "research.control", offers=True)
    assert offer["answers"][0] == {"value": "resume", "label": "Continue it now"}


def test_a_plan_to_change_carries_the_words_and_waits_for_the_new_plan(project) -> None:
    ok(call(project, "approval.secret", {"secret": SECRET}))
    plan = _plan(project)
    ok(form(project, {"kind": plan["kind"], "subject": plan["subject"], "revision": plan["revision"], "sha256": plan["sha256"],
                      "answer": "change", "reason": "Leave out  paid ones.", "reviewer": "Rohit Roy"}, form_id="frm_change"))
    assert _waiting(project, "research.plan") is None  # the old plan is not asked again
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        assert brief.current(connection, "RS-001")["decision"]["note"] == "Leave out paid ones."
        brief.record(connection, project, "RS-001", {**BRIEF, "title": "Without paid ones"}, "agent:dridh/researcher")
    assert _waiting(project, "research.plan")["revision"] == 2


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
