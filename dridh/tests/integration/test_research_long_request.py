"""A long request with headings: nothing of it is lost on the way to the plan, and nobody has to copy it."""

from __future__ import annotations

import pytest
from research_driver import AGENTS, CODE_PLAN, Driver, Refused, make_project

from dridh.research import question as questions
from dridh.research import ready, review

FILL = "Say where each fact comes from. " * 90
LONG = f"""# Our queue

can our queue send the same job twice? need to know if we fix it or replace it. {FILL}

## 1. The retry

Look at what happens when a send fails. {FILL}

## 2. The tests

Which cases do our tests leave out? {FILL}

## 3. Restart

What is lost when the process stops? {FILL}

## 4. Rollout

How do we bring the change to production without losing jobs? {FILL}
"""
PARTS = {"decide": "need to know if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "without losing jobs"}


@pytest.fixture
def info(tmp_path, monkeypatch):
    monkeypatch.setattr(ready, "jev_ready", lambda workspace: {"ok": True, "detail": "judge answers", "did": ""})
    monkeypatch.setattr(review, "judge", lambda workspace, claims, opener=None: {"answers": {c["finding_id"]: 0.97 for c in claims}, "by": "judge", "detail": ""})
    return make_project(tmp_path)


def start(info, agents, **payload) -> Driver:
    driver = Driver(info, {**AGENTS, **agents})
    made = driver.bridge("research.start", {"kinds": ["codebase"], "person_messages": ["hello", LONG], "parts": PARTS, **payload}, agent="dridh/coordinator", session="ses_chat")
    assert made["created"] and made["state"] == "PLANNING"
    return driver


def plan(*serves: str) -> dict:
    asked = CODE_PLAN["questions"]
    return {**CODE_PLAN, "questions": [{**q, "serves": serves[n % len(serves)]} for n, q in enumerate(asked)]}


@pytest.mark.parametrize("given", [{}, {"question": LONG[:9000] + "… [900 chars]"}])
def test_the_request_is_kept_whole_without_a_copy_or_with_a_shortened_one(info, given):
    driver = start(info, {}, **given)
    whole = driver.bridge("research.dossier", {"session_id": "RS-001"}, agent="dridh/coordinator", session="ses_chat")
    assert whole["pages"] >= 1 and "> # Our queue" in whole["content"]


def test_a_part_may_join_sentences_of_theirs_but_no_other_words(info):
    start(info, {}, parts={**PARTS, "limits": "Look at what happens when a send fails. What is lost when the process stops?"})
    with pytest.raises(Refused, match="own words"):
        Driver(info, AGENTS).bridge("research.start", {"kinds": ["codebase"], "person_messages": ["is our queue slow?"], "new": True,
                                                       "parts": {"area": "Our queue is slow. It must be replaced."}}, agent="dridh/coordinator", session="ses_2")


def test_parts_no_question_points_at_are_named_twice_and_then_shown_to_the_person(info):
    heard, first = [], plan("can our queue send the same job twice?", "Look at what happens when a send fails.", "Which cases do our tests leave out?")

    def planning(call, task):
        heard.append(call("plan", first))
        heard.append(call("plan", first))
        heard.append(call("plan", plan("can our queue send the same job twice?", "Look at what happens when a send fails.", "Which cases do our tests leave out?",
                                       "What is lost when the process stops?")))

    driver = start(info, {"plan": planning})
    driver.run()
    assert heard[0]["plan"] is None and heard[0]["not_planned"] == ["3. Restart", "4. Rollout"]
    assert heard[1]["plan"] is None and heard[2]["plan"] == 1
    detail = driver.waiting()["detail"]
    assert "1 part of your request not covered" in detail and "- 4. Rollout" in detail


def test_one_question_shows_only_its_part_of_a_long_request(info):
    seen = []

    def look(call, task):
        seen.append(call("dossier", {"question": "Q1"})["content"])
        AGENTS["investigate"](call, task)

    driver = start(info, {"plan": lambda call, task: [call("plan", plan("What is lost when the process stops?")) for _ in range(3)], "investigate": look})
    driver.run()
    driver.answer("start")
    driver.run()
    assert "3. Restart" in seen[0] and "4. Rollout" not in seen[0].split("## Questions")[0] and "The whole request:" in seen[0]


def test_a_short_request_has_no_parts():
    assert questions.sections("can our queue send twice?\n# note\nx") == [] and questions.uncovered("can our queue send twice?", []) == []
