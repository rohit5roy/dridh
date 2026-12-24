"""The Researcher answers the concerns Jev raised, also after a newer dossier revision was reviewed.

Found in use: the Researcher fixes a concern, generates a new dossier revision, and that revision's review comes back clean.
Answering the first review's concern was then refused ("That is not a concern of this review"), because a response was
matched against the latest review only."""
from __future__ import annotations

import pytest

from dridh.common.errors import DridhError
from dridh.research import dossier, review
from dridh.state.store import StateStore

# the fixtures of the review tests, as they are
from tests.unit.test_research_review import ACTOR, Jev, generate, make_session, run, tx
from tests.unit.test_research_review import project as project  # noqa: F401 - the review tests' fixture


def _responses(info, sid) -> list[tuple[int, str, str]]:
    with StateStore(info.state_db, info.workspace_id) as store:
        return [(r["review_id"], r["item_key"], r["response"]) for r in store.read().execute(
            "SELECT review_id, item_key, response FROM research_review_response ORDER BY id")]


def _the_person_asks_for_changes(info, sid) -> None:
    """After a review with concerns the person asks for changes; the session is open again and the Researcher revises."""
    with tx(info) as c:
        latest = dossier.latest_dossier(c, sid)
        dossier.decide(c, info, session_id=sid, decision="CHANGES_REQUESTED", reviewer="Tester", reason="Look at the first concern.",
                       expected_revision=latest["revision"], expected_sha256=latest["markdown_sha256"], source="TEST")


def test_a_concern_from_an_earlier_review_can_still_be_answered_after_a_clean_review_of_a_newer_revision(project) -> None:  # noqa: F811 - the review tests' fixture
    sid = make_session(project)
    generate(project, sid)
    first = run(project, sid, Jev(lambda key, criteria: "partly" if key == "F-001.support" else next(iter(criteria))))
    assert [i["key"] for i in first["items"] if i["severity"] != "ok"] == ["F-001.support"]
    _the_person_asks_for_changes(project, sid)
    generate(project, sid, conclusion="It returns the amount it was given, unchanged.")  # the Researcher fixed it: a new revision
    clean = run(project, sid, Jev())                                                     # whose review raises nothing
    assert [i for i in clean["items"] if i["severity"] != "ok"] == []
    with tx(project) as c:
        answered = review.respond(c, sid, [{"key": "F-001.support", "response": "ADDRESSED", "note": "The conclusion now says what the code does."}], ACTOR)
    assert answered["recorded"] == 1
    assert _responses(project, sid) == [(answered["review_id"], "F-001.support", "ADDRESSED")]
    with tx(project) as c, pytest.raises(DridhError, match="not a concern") as refused:  # a key no review of the session raised
        review.respond(c, sid, [{"key": "F-009.support", "response": "ADDRESSED", "note": "x"}], ACTOR)
    assert "F-001.support" in str(refused.value.details)  # the refusal lists the concerns that can be answered


def test_naming_the_review_still_answers_only_that_reviews_concerns(project) -> None:  # noqa: F811 - the review tests' fixture
    sid = make_session(project)
    generate(project, sid)
    first = run(project, sid, Jev(lambda key, criteria: "partly" if key == "F-001.support" else next(iter(criteria))))
    _the_person_asks_for_changes(project, sid)
    generate(project, sid, conclusion="It returns the amount it was given, unchanged.")
    second = run(project, sid, Jev())
    with tx(project) as c:
        with pytest.raises(DridhError, match="not a concern"):
            review.respond(c, sid, [{"key": "F-001.support", "response": "ADDRESSED", "note": "x"}], ACTOR, review_id=second["review_id"])
        assert review.respond(c, sid, [{"key": "F-001.support", "response": "ADDRESSED", "note": "Done."}], ACTOR,
                              review_id=first["review_id"])["recorded"] == 1


def test_an_answer_written_as_the_tool_and_the_researcher_say_passes_the_tool_check_and_is_recorded(project) -> None:  # noqa: F811 - the review tests' fixture
    """Found in use: the tool's schema required "concern" while Dridh read "key" (and the Researcher's guide said "key"),
    so every answer failed, one way or the other. The payload the guide shows now passes the tool's own check and is
    recorded; the older field name is still read; the review's id may be a number."""
    from dridh.research import operations

    sid = make_session(project)
    generate(project, sid)
    first = run(project, sid, Jev(lambda key, criteria: "partly" if key == "F-001.support" else next(iter(criteria))))
    payload = {"session_id": sid, "review_id": first["review_id"],
               "responses": [{"key": "F-001.support", "response": "DISAGREE", "note": "The code is quoted in full."}]}
    operations.check("research.review.respond", payload)  # what the tool call is checked against: no problem
    operations.check("research.review.respond", operations.OPERATIONS["research.review.respond"]["example"])
    with tx(project) as c:
        assert review.respond(c, sid, payload["responses"], ACTOR, payload["review_id"])["recorded"] == 1
        older = [{"concern": "F-001.support", "response": "ADDRESSED", "note": "Rewrote the conclusion."}]
        assert review.respond(c, sid, older, ACTOR)["recorded"] == 1
    assert [r[1:] for r in _responses(project, sid)] == [("F-001.support", "DISAGREE"), ("F-001.support", "ADDRESSED")]
