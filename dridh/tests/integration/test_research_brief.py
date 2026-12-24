"""The research brief (RESEARCH-GAPS.md item 18): the Researcher proposes what it will research, and nothing that
gathers evidence runs until the person agrees. Steering during the research, checkpoints, and question IDs."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import brief, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

RESEARCHER = "dridh/researcher"
BRIEF = {"title": "What refund subtracts", "restated": "Find what the refund function subtracts and why.",
         "questions": ["What is subtracted?", "Where does the value come from?"],
         "scope": {"in": ["orders/payments.py"], "out": ["chargebacks"]},
         "sources": [{"kind": "code", "why": "the refund code is in this repository"}],
         "deliverables": ["the answer with the code"], "method": "Read the refund function and its history."}


@pytest.fixture(autouse=True)
def wait_for_the_person(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "wait")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    fee = 2\n    return amount - fee\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def call(info, operation: str, payload: dict | None = None) -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": {**(payload or {}), "observation": {"state": "unset"}},
               "caller": {"source": "plugin", "agent": RESEARCHER, "session_id": "ses_researcher_0001"}}
    return handle_request(json.dumps(request)).model_dump()


def decide(info, session: str, decision: str, note: str | None = None, revision: int | None = None) -> dict:
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return brief.decide(connection, session, decision, actor="human:test", source="TEST", note=note,
                            expected_revision=revision)


def test_a_new_session_waits_for_a_brief_and_gathers_nothing_before_it_is_agreed(project) -> None:
    started = call(project, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})["data"]
    session = started["session_id"]
    assert started["state"] == "BRIEFING" and "research.brief" in started["next"]
    capture = call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "excerpts": [[2, 2]]})
    assert not capture["ok"] and "brief is not agreed yet" in capture["error"]["message"]
    recorded = call(project, "research.brief", {"session_id": session, "brief": BRIEF})["data"]
    assert recorded["revision"] == 1 and [q["id"] for q in recorded["questions"]] == ["Q1", "Q2"]
    assert recorded["state"] == "BRIEFING" and "Dridh asks them itself" in recorded["next"]
    status = decide(project, session, "AGREED", revision=1)
    assert status["state"] == "OPEN" and status["brief"]["decision"]["decision"] == "AGREED"
    assert call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "excerpts": [[2, 2]]})["ok"]


def test_the_person_can_ask_for_changes_and_the_agreement_binds_the_revision_they_read(project) -> None:
    session = call(project, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})["data"]["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    asked = decide(project, session, "CHANGES_ASKED", note="Also check who calls refund.")
    assert asked["state"] == "BRIEFING" and asked["brief"]["decision"]["note"] == "Also check who calls refund."
    revised = call(project, "research.brief", {"session_id": session, "brief": {**BRIEF, "questions": [*BRIEF["questions"], "Who calls refund?"]}})
    assert revised["data"]["revision"] == 2
    with pytest.raises(Exception, match="brief changed since it was shown"):
        decide(project, session, "AGREED", revision=1)
    assert decide(project, session, "AGREED", revision=2)["state"] == "OPEN"


def test_cancelling_closes_the_session_and_nothing_is_gathered(project) -> None:
    session = call(project, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})["data"]["session_id"]
    assert decide(project, session, "CANCELLED")["state"] == "CLOSED"


def test_an_incomplete_brief_is_refused_with_what_is_missing(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    response = call(project, "research.brief", {"session_id": session, "brief": {k: v for k, v in BRIEF.items() if k != "deliverables"}})
    assert not response["ok"] and "payload.brief.deliverables: is required" in json.dumps(response["error"])


def test_with_auto_the_brief_is_agreed_at_once(project, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "auto")
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    recorded = call(project, "research.brief", {"session_id": session, "brief": BRIEF})["data"]
    assert recorded["state"] == "OPEN"
    with StateStore(project.state_db, project.workspace_id) as store:
        assert brief.current(store.read(), session)["decision"]["source"] == "AUTO"


def test_findings_name_brief_questions_by_id_so_every_answer_counts(project) -> None:
    session = call(project, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})["data"]["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    decide(project, session, "AGREED")
    captured = call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "lines": [1, 3],
                                                       "excerpts": [[2, 2]]})["data"]
    excerpt = f"{captured['evidence_id']}.1"
    by_text = call(project, "research.finding.record", {"session_id": session, "claim": "refund subtracts a fee of 2.",
                                                        "classification": "VERIFIED", "evidence": [excerpt],
                                                        "question": "What is subtracted?"})
    assert by_text["ok"] and by_text["data"]["question"] == "Q1"  # text is turned into the brief's ID
    wrong = call(project, "research.finding.record", {"session_id": session, "claim": "x", "classification": "VERIFIED",
                                                      "evidence": [excerpt], "question": "Something else?"})
    assert not wrong["ok"] and "Q1 What is subtracted?" in json.dumps(wrong["error"])
    with StateStore(project.state_db, project.workspace_id) as store:
        status = sessions.status(store.read(), session, project)
    assert status["open_questions"] == ["Where does the value come from?"]  # Q1 is answered


def test_steering_during_the_research_records_a_new_revision_and_continues(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    decide(project, session, "AGREED")
    assert decide(project, session, "CHANGES_ASKED", note="Drop Q2.")["state"] == "OPEN"
    revised = call(project, "research.brief", {"session_id": session, "brief": {**BRIEF, "questions": BRIEF["questions"][:1]}})
    assert revised["ok"] and revised["data"]["state"] == "OPEN" and "continue" in revised["data"]["next"]


def test_a_checkpoint_is_recorded_for_the_panels(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    decide(project, session, "AGREED")
    assert call(project, "research.checkpoint", {"session_id": session, "found": "A fee of 2 is subtracted.",
                                                 "left": "Where it comes from (Q2).", "question": "Q1"})["ok"]
    with StateStore(project.state_db, project.workspace_id) as store:
        shown = sessions.status(store.read(), session, project)
    assert shown["checkpoint"]["found"] == "A fee of 2 is subtracted." and shown["checkpoint"]["question"] == "Q1"


def test_the_commands_refuse_an_agent_and_work_for_a_person(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    call(project, "research.brief", {"session_id": session, "brief": BRIEF})
    base = [sys.executable, "-m", "dridh", "research"]
    env = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    refused = subprocess.run([*base, "agree", session, "--project", str(project.project_root)], capture_output=True,
                             text=True, env={**env, "DRIDH_AGENT_SESSION": "1"}, timeout=120)
    assert refused.returncode != 0
    shown = subprocess.run([*base, "brief", session, "--project", str(project.project_root), "--json"], capture_output=True,
                           text=True, env=env, timeout=120)
    assert shown.returncode == 0 and '"title": "What refund subtracts"' in shown.stdout
    agreed = subprocess.run([*base, "agree", session, "--revision", "1", "--by", "Sam", "--project", str(project.project_root)],
                            capture_output=True, text=True, env=env, timeout=120)
    assert agreed.returncode == 0, agreed.stdout + agreed.stderr
    with StateStore(project.state_db, project.workspace_id) as store:
        assert sessions.get(store.read(), session)["state"] == "OPEN"


def answer_in_chat(info, questions, answers, agent: str = "dridh/coordinator") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": "hook.brief_answer", "payload": {"agent": agent, "session_id": "ses_coordinator_0001",
                                                              "questions": questions, "answers": answers},
               "caller": {"source": "plugin", "agent": agent, "session_id": "ses_coordinator_0001"}}
    return handle_request(json.dumps(request)).model_dump()


def question_for(info, session: str) -> dict:
    with StateStore(info.state_db, info.workspace_id) as store:
        return brief.ask(store.read(), session)["questions"][0]


def propose(info, session: str) -> dict:
    call(info, "research.brief", {"session_id": session, "brief": BRIEF})
    return question_for(info, session)


def test_the_person_answers_the_brief_in_the_conversation_and_dridh_records_it(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    recorded = call(project, "research.brief", {"session_id": session, "brief": BRIEF})["data"]
    assert "ask" not in recorded and "nobody asks it again" in recorded["next"]  # Dridh's form is the one place it is asked
    assert "ask" not in call(project, "research.status", {"session_id": session})["data"]
    asked = question_for(project, session)
    assert [o["label"] for o in asked["options"]] == ["Start research", "Change the brief", "Cancel research"]
    assert asked["question"].startswith(f"{session}, brief revision 1: What refund subtracts")
    # What the person is agreeing to is in the question itself, not only its title.
    for part in ("Find what the refund function subtracts and why.", "Sub-questions (2):", "1. What is subtracted?",
                 "2. Where does the value come from?", "Where the evidence comes from:", "code: the refund code is in this repository",
                 "What it produces:", "the answer with the code", "Out of scope:", "chargebacks",
                 "How: Read the refund function and its history.", "Start the research with this brief?"):
        assert part in asked["question"], part
    # A reworded question is not Dridh's: nothing is recorded, whatever the answer.
    reworded = [{**asked, "question": asked["question"].replace("Start the research", "Shall we begin")}]
    ignored = answer_in_chat(project, reworded, [["Start research"]])["data"]["recorded"]
    assert [r["decision"] for r in ignored] == ["NOT_RECORDED"] and "do not ask it yourself" in ignored[0]["note"]
    # Dridh's exact question, answered by the person: agreed, source CHAT, the session opens.
    done = answer_in_chat(project, [asked], [["Start research"]])["data"]["recorded"]
    assert done == [{"session_id": session, "revision": 1, "decision": "AGREED", "note": None, "state": "OPEN"}]
    with StateStore(project.state_db, project.workspace_id) as store:
        assert brief.current(store.read(), session)["decision"]["source"] == "CHAT"
        assert brief.ask(store.read(), session) is None  # answered: nothing more to ask


def test_a_typed_answer_asks_for_that_change_and_a_new_revision_is_asked_again(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    asked = propose(project, session)
    done = answer_in_chat(project, [asked], [["Also check the webhook retries"]])["data"]["recorded"]
    assert done[0]["decision"] == "CHANGES_ASKED" and done[0]["note"] == "Also check the webhook retries"
    again = propose(project, session)
    assert again["question"].startswith(f"{session}, brief revision 2:")
    old = answer_in_chat(project, [asked], [["Start research"]])["data"]["recorded"]  # the old revision's question
    assert [r["decision"] for r in old] == ["NOT_RECORDED"]


def test_only_the_coordinator_or_researcher_conversation_counts(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    asked = propose(project, session)
    assert answer_in_chat(project, [asked], [["Start research"]], agent="dridh/ideator")["data"]["recorded"] == []


def test_a_cancel_after_the_research_started_is_not_recorded_and_says_how_to_stop_it(project) -> None:
    """The Coordinator asked the plan a second time after it was agreed; the person chose Cancel research. Nothing is
    recorded for the old question, and the note tells the agent not to continue and where the person stops it."""
    session = call(project, "research.start", {"question": "q?", "mode": "codebase"})["data"]["session_id"]
    asked = propose(project, session)
    assert answer_in_chat(project, [asked], [["Start research"]])["data"]["recorded"][0]["state"] == "OPEN"
    late = answer_in_chat(project, [asked], [["Cancel research"]])["data"]["recorded"]
    assert late[0]["decision"] == "NOT_RECORDED" and late[0]["state"] == "OPEN"
    assert "do not continue it" in late[0]["note"] and "/dridh-actions" in late[0]["note"]
    again = answer_in_chat(project, [asked], [["Start research"]])["data"]["recorded"]
    assert "do not ask again" in again[0]["note"]


def test_every_criterion_to_correct_is_named_at_once(project) -> None:
    session = call(project, "research.start", {"question": "q?", "mode": "technology"})["data"]["session_id"]
    good = {"kind": "numeric", "definition": "d", "evidence": "e", "unit": "USD", "direction": "lower"}
    comparison = {"options": [{"id": "a", "label": "A"}, {"id": "b", "label": "B"}], "weights": {"cost": 60, "fee": 40},
                  "criteria": [{**good, "id": "cost", "unit": "% of the total"}, {**good, "id": "fee", "direction": "best"}]}
    refused = call(project, "research.brief", {"session_id": session, "brief": {**BRIEF, "comparison": comparison}})
    said = json.dumps(refused["error"])
    assert "cost" in said and "for example percent" in said and "fee" in said and "higher or lower" in said
