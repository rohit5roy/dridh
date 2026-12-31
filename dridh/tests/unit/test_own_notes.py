"""An agent's notes to itself never reach the person."""

import pytest

from dridh.research.question import about_the_work, own_notes


@pytest.mark.parametrize("text", ["PLACEHOLDER PLACEHOLDER", "Remove this stray sentence in final.", "Wait I must not send placeholders.", "The caller knows. I'll clean below.",
                                  "Cost: TBD", "delete this line before sending", "I need to add the source here."])
def test_notes_are_seen(text):
    assert own_notes(text)


@pytest.mark.parametrize("text", ["The template has a placeholder for the name.", "The code says `TODO: retry` there.", "The page says \"Remove this line to disable it\".", "Users wait up to 8 ms.",
                                  "“I need to add a queue”, one user writes.", "Remove the retry in work().", "The owner should add a test."])
def test_plain_text_is_fine(text):
    assert own_notes(text) == ""


@pytest.mark.parametrize("text", ["The stale Reviewer note is already resolved.", "Addressed the two requested issues: quotes were replaced.", "For my assigned options: RQ fits.",
                                  "For the two assigned Q2-passed options, all is filled.", "No change is needed in the current dossier state."])
def test_an_answer_about_the_work_is_seen(text):
    assert about_the_work(text)


@pytest.mark.parametrize("text", ["RQ and Huey meet all four must-haves.", "One reviewer on a forum says it is slow.", "The team fixed the duplicate jobs in version 3.",
                                  "The page says \"addressed the reported issue\"."])
def test_an_answer_is_fine(text):
    assert about_the_work(text) == ""
