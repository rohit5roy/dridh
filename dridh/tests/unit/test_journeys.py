"""The use cases as journeys: read straight from the document's numbering, never guessed."""

from __future__ import annotations

from pathlib import Path

from dridh.document_contracts.validator import FLOW_TYPE_BY_PREFIX
from dridh.ui.journeys import KINDS, document_journeys, render

FIXTURE = Path(__file__).resolve().parents[1] / "e2e" / "fixtures" / "planner-use-cases.md"


def _text() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def test_every_branch_hangs_off_its_origin_success_step_in_numbering_order():
    data = document_journeys(_text(), "001-USE-CASES.md")
    assert data["validation"]["ok"]
    uc1 = data["use_cases"][0]
    assert (uc1["id"], uc1["title"], uc1["actor_name"]) == ("UC-01", "Place an order", "Customer")
    assert [(step["id"], step["step"]) for step in uc1["path"]] == [("SF-01.1", 1), ("SF-01.2", 2)]
    assert [b["id"] for b in uc1["path"][0]["branches"]] == ["AF-01.1", "BE-01.1"]   # kinds in a fixed order
    assert [b["id"] for b in uc1["path"][1]["branches"]] == ["EF-01.1", "BR-01.1"]
    assert {b["kind"] for b in uc1["path"][1]["branches"]} == {"exception", "rule"}
    assert all(b["origin"] == step["id"] for step in uc1["path"] for b in step["branches"])
    assert uc1["counts"] == {"SUCCESS": 2, "ALTERNATIVE": 1, "EXCEPTION": 1, "BOUNDARY": 1, "BUSINESS_RULE": 1}
    assert data["counts"]["EXCEPTION"] == 2 and uc1["unattached"] == [] and data["orphans"] == []
    flows = sum(len(uc["path"]) + sum(len(s["branches"]) for s in uc["path"]) for uc in data["use_cases"])
    assert flows == sum(data["counts"].values())  # every flow appears exactly once


def test_a_branch_whose_origin_is_not_a_success_step_is_reported_not_placed():
    broken = _text().replace("| AF-01.1 | ALTERNATIVE | SF-01.1 |", "| AF-01.1 | ALTERNATIVE | SF-01.9 |")
    data = document_journeys(broken, "001-USE-CASES.md")
    uc1 = data["use_cases"][0]
    assert [b["id"] for b in uc1["unattached"]] == ["AF-01.1"]
    assert "AF-01.1" not in [b["id"] for step in uc1["path"] for b in step["branches"]]
    assert not data["validation"]["ok"] and any("ORIGIN_INVALID" in str(e) for e in data["validation"]["errors"])
    assert "origin not a success step" in render(data) and "does not validate" in render(data)


def test_flow_states_are_attached_only_where_given():
    data = document_journeys(_text(), "001-USE-CASES.md", states={"EF-01.1": {"state": "proven", "label": "✓ proven", "tone": "ok"}})
    nodes = {n["id"]: n for uc in data["use_cases"] for step in uc["path"] for n in [step, *step["branches"]]}
    assert nodes["EF-01.1"]["state"]["tone"] == "ok" and "state" not in nodes["SF-01.1"]


def test_the_kinds_are_the_validators_flow_types_and_render_draws_the_tree():
    assert set(KINDS) == set(FLOW_TYPE_BY_PREFIX.values())
    text = render({**document_journeys(_text(), "001-USE-CASES.md"), "feature": {"name": "Order intake"}}).splitlines()
    assert text[0] == "Order intake · use cases"  # one tree: the feature, then every use case under it
    assert text[1].startswith("├── UC-01  Place an order") and any(line.startswith("└── UC-02  Cancel an order") for line in text)
    assert "│   ├── ● SF-01.1  Customer submits basket" in text and "│   │   ├── ↳ AF-01.1  Customer saves basket for later" in text
    assert "│       └── § BR-01.1  Order is over the review limit" in text and "        └── ✕ EF-02.1  Order has already shipped" in text


def _without_map(text: str) -> str:
    head, _, rest = text.partition("## Journey Map")
    return head.replace("2.2.0", "2.1.0", 1) + rest[rest.index("## Assumptions"):]


def test_the_journey_map_connects_use_cases_where_its_rows_say_and_nowhere_else():
    data = document_journeys(_text(), "001-USE-CASES.md")
    uc1, uc2 = data["use_cases"]
    assert data["journey"]["mapped"] and data["journey"]["starts"] == ["UC-01"] and data["journey"]["unresolved"] == []
    assert uc1["starts"] == [{"actor": "ACT-01", "actor_name": "Customer", "condition": "The customer has a basket to submit"}]
    assert uc2["starts"] == [] and uc2["before"] == [] and data["journey"]["order"] == ["UC-01", "UC-02"]
    assert uc2["after"] == [{"flow": "SF-01.2", "use_case": "UC-01", "relation": "AFTER",
                             "condition": "A paid order can be cancelled until it ships"}]
    nodes = {n["id"]: n for uc in data["use_cases"] for step in uc["path"] for n in [step, *step["branches"]]}
    assert nodes["SF-01.2"]["next"] == [{"use_case": "UC-02", "title": "Cancel an order", "relation": "AFTER",
                                         "condition": "A paid order can be cancelled until it ships"}]
    assert all(node["next"] == [] for flow_id, node in nodes.items() if flow_id != "SF-01.2")
    text = render(data)
    assert "SF-01.2  Payment is authorised   → then may UC-02 (A paid order can be cancelled until it ships)" in text
    assert "[started by Customer]" in text and "No Journey Map" not in text


def test_a_document_without_a_map_is_shown_unconnected_and_says_so():
    data = document_journeys(_without_map(_text()), "001-USE-CASES.md")
    assert data["validation"]["ok"] and data["validation"]["warnings"] == []  # 2.1.0 stays valid as it is
    assert data["journey"] == {"mapped": False, "starts": [], "order": ["UC-01", "UC-02"], "links": [], "unresolved": []}
    assert all(uc["starts"] == [] for uc in data["use_cases"])
    assert "No Journey Map in this document (Standards 2.1.0)" in render(data)


def test_a_journey_row_that_does_not_resolve_is_reported_not_placed():
    broken = _text().replace("| UC-02 | AFTER | SF-01.2 |", "| UC-02 | AFTER | SF-02.1 |")  # its own flow
    data = document_journeys(broken, "001-USE-CASES.md")
    assert [row["reason"] for row in data["journey"]["unresolved"]] == ["not a flow of another use case"]
    assert all(n["next"] == [] for uc in data["use_cases"] for step in uc["path"] for n in [step, *step["branches"]])
    assert any("JOURNEY_SELF_LINK" in e for e in data["validation"]["errors"])
    assert "Journey link not placed: UC-02 AFTER SF-02.1" in render(data)


def test_journey_order_follows_the_links_and_an_after_loop_keeps_the_first_order():
    from dridh.state.usecases import JourneyLinkRecord, parse_use_case_model
    from dridh.ui.journeys import journeys

    model = parse_use_case_model(_text())
    reorder = lambda links: journeys(model.__class__(model.actors, model.use_cases, model.flows, links))["journey"]["order"]  # noqa: E731
    start = JourneyLinkRecord("UC-02", "STARTED_BY", "ACT-01", "—", 1)
    assert reorder((start, JourneyLinkRecord("UC-02", "BEFORE", "SF-01.1", "Sign in first", 2))) == ["UC-02", "UC-01"]
    assert reorder((JourneyLinkRecord("UC-01", "STARTED_BY", "ACT-01", "—", 1),
                    JourneyLinkRecord("UC-02", "AFTER", "SF-01.2", "Once paid", 2),
                    JourneyLinkRecord("UC-01", "AFTER", "SF-02.1", "Order again", 3))) == ["UC-01", "UC-02"]
