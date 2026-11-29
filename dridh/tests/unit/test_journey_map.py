"""Table 1C, the Journey Map (TABLE-STANDARDS 4.6): every rule has a case, and the Ideator writes the map only from
the proposal's explicit journey rows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.document_contracts.validator import validate_use_cases
from dridh.state.usecases import JourneyLinkRecord, parse_use_case_model

FIXTURE = Path(__file__).resolve().parents[1] / "e2e" / "fixtures" / "planner-use-cases.md"
PROPOSAL = Path(__file__).resolve().parents[1] / "fixtures" / "ideator" / "valid-proposal.json"
MAP = ("| UC-01 | STARTED_BY | ACT-01 | The customer has a basket to submit |\n"
       "| UC-02 | AFTER | SF-01.2 | A paid order can be cancelled until it ships |\n")


def _with(rows: str, *, version: str = "2.2.0") -> str:
    text = FIXTURE.read_text(encoding="utf-8").replace(MAP, rows)
    return text.replace("2.2.0", version, 1)


def _codes(text: str) -> list[str]:
    return [f.code for f in validate_use_cases(text, file="001-USE-CASES.md").findings]


def test_the_fixture_map_is_valid_and_parsed_in_row_order():
    assert _codes(_with(MAP)) == []
    assert parse_use_case_model(_with(MAP)).links == (
        JourneyLinkRecord("UC-01", "STARTED_BY", "ACT-01", "The customer has a basket to submit", 1),
        JourneyLinkRecord("UC-02", "AFTER", "SF-01.2", "A paid order can be cancelled until it ships", 2),
    )


@pytest.mark.parametrize(("rows", "code"), [
    ("| UC-01 | STARTED_BY | ACT-01 | — |\n", "JOURNEY_UNREACHED"),                       # UC-02 has no row
    ("| UC-01 | AFTER | SF-02.1 | Once cancelled |\n| UC-02 | AFTER | SF-01.2 | Once paid |\n", "JOURNEY_NO_START"),
    ("| UC-09 | STARTED_BY | ACT-01 | — |\n" + MAP, "JOURNEY_USE_CASE_UNKNOWN"),
    (MAP + "| UC-02 | LEADS_TO | SF-01.2 | Once paid |\n", "ENUM_INVALID"),
    (MAP + "| UC-02 | AFTER | SF-01.2 | Again |\n", "DUPLICATE_DEFINITION"),
    (MAP + "| UC-02 | STARTED_BY | ACT-09 | — |\n", "ACTOR_UNRESOLVED"),
    (MAP + "| UC-02 | BEFORE | ACT-01 | Before the customer |\n", "JOURNEY_REFERENCE_INVALID"),
    (MAP + "| UC-02 | AFTER | SF-01.9 | Once paid |\n", "JOURNEY_REFERENCE_INVALID"),
    (MAP + "| UC-02 | ALWAYS_AFTER | EF-02.1 | Its own exception |\n", "JOURNEY_SELF_LINK"),
    (MAP + "| UC-02 | ALWAYS_AFTER | EF-01.1 | Declined |\n| UC-01 | STARTED_BY | ACT-02 | — |\n"
           "| UC-01 | ALWAYS_AFTER | EF-01.1 | Declined |\n", "JOURNEY_SELF_LINK"),
    (MAP + "| UC-02 | AFTER | SF-01.1 | |\n", "REQUIRED_FIELD_MISSING"),
    (MAP + "| UC-02 | AFTER | SF-01.1 | — |\n", "REQUIRED_FIELD_MISSING"),
    (MAP + "| UC-02 | BEFORE | SF-01.1 | Before submitting |\n| UC-02 | ALWAYS_AFTER | SF-01.2 | After paying |\n",
     "JOURNEY_CYCLE"),  # UC-01 waits for UC-02 and UC-02 waits for UC-01
])
def test_each_table_1c_rule(rows: str, code: str):
    assert code in _codes(_with(rows))


def test_always_after_leads_to_one_use_case_only():
    text = _with(MAP).replace("| UC-02 | Cancel an order | ACT-01 | Customer requests cancellation | Core |",
                              "| UC-02 | Cancel an order | ACT-01 | Customer requests cancellation | Core |\n"
                              "| UC-03 | Retry payment | ACT-01 | Payment declined | Core |")
    text = text.replace("## Journey Map", "### UC-03: Retry payment\n\n"
                        "| Flow ID | Type | Origin Step | Subject | Actor ID | Action | Result | Priority |\n"
                        "|---|---|---|---|---|---|---|---|\n"
                        "| SF-03.1 | SUCCESS | — | Customer retries | ACT-01 | Retry | Payment retried | HIGH |\n\n## Journey Map")
    rows = MAP + "| UC-02 | ALWAYS_AFTER | EF-01.1 | Declined |\n| UC-03 | ALWAYS_AFTER | EF-01.1 | Declined |\n"
    assert "JOURNEY_ALWAYS_AMBIGUOUS" in _codes(text.replace(MAP, rows))
    assert _codes(text.replace(MAP, MAP + "| UC-03 | ALWAYS_AFTER | EF-01.1 | Declined |\n")) == []


def test_after_may_return_to_an_earlier_use_case():
    assert _codes(_with(MAP + "| UC-01 | AFTER | SF-02.1 | A customer may order again after cancelling |\n")) == []


def test_the_map_is_required_from_2_2_0_and_optional_before():
    head, _, rest = _with(MAP).partition("## Journey Map")
    without = head + rest[rest.index("## Assumptions"):]
    assert "JOURNEY_MAP_MISSING" in _codes(without)
    assert _codes(without.replace("2.2.0", "2.1.0", 1)) == []  # a 2.1.0 document is valid as it is
    assert "TABLE_HEADER_MISMATCH" in _codes(_with(MAP).replace("| Use Case | Relation | Reference | Condition |",
                                                                "| Use Case | Relation | Reference | When |"))
    assert "JOURNEY_MAP_DUPLICATE" in _codes(_with(MAP).replace("## Assumptions", "## Journey Map\n\n"
                                             "| Use Case | Relation | Reference | Condition |\n|---|---|---|---|\n" + MAP + "\n## Assumptions"))


def _proposal(**changes: object) -> dict:
    proposal = json.loads(PROPOSAL.read_text(encoding="utf-8"))
    second = {**proposal["use_cases"][0], "title": "Cancel an order", "flows": proposal["use_cases"][0]["flows"][:1]}
    proposal["use_cases"].append(second)
    proposal["journey"] = [{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
                           {"use_case": 2, "relation": "AFTER", "from_use_case": 1, "from_flow": 1, "condition": "Once submitted"}]
    proposal.update(changes)
    return proposal


@pytest.mark.parametrize(("journey", "message"), [
    ([], "must list who starts"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"}], "does not place use case(s) 2"),
    ([{"use_case": 1, "relation": "AFTER", "from_use_case": 2, "from_flow": 1, "condition": "x"},
      {"use_case": 2, "relation": "AFTER", "from_use_case": 1, "from_flow": 1, "condition": "y"}], "at least one STARTED_BY"),
    ([{"use_case": 3, "relation": "STARTED_BY", "actor": "Customer"}], "use_case must be a 1-based position from 1 to 2"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Nobody"}], "unknown actor"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
      {"use_case": 2, "relation": "AFTER", "from_use_case": 2, "from_flow": 1, "condition": "x"}], "links to its own flow"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
      {"use_case": 2, "relation": "AFTER", "from_use_case": 1, "from_flow": 3, "condition": "x"}], "from_flow must be"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
      {"use_case": 2, "relation": "AFTER", "from_use_case": 1, "from_flow": 1}], "needs a condition"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
      {"use_case": 2, "relation": "BEFORE", "from_use_case": 1, "from_flow": 1, "condition": "x"},
      {"use_case": 2, "relation": "ALWAYS_AFTER", "from_use_case": 1, "from_flow": 2, "condition": "y"}], "wait for each other"),
    ([{"use_case": 1, "relation": "STARTED_BY", "actor": "Customer"},
      {"use_case": 2, "relation": "NEXT", "from_use_case": 1, "from_flow": 1, "condition": "x"}], "needs a relation"),
])
def test_the_ideator_refuses_a_journey_it_cannot_write_truthfully(journey: list, message: str):
    from dridh.ideator.service import IdeatorError, _validate_journey

    proposal = _proposal(journey=journey)
    names = {actor["name"].casefold() for actor in proposal["actors"]}
    with pytest.raises(IdeatorError) as raised:
        _validate_journey(proposal["journey"], proposal["use_cases"], names)
    assert message in str(raised.value)
