"""The planner orders stories by the Journey Map and checks that test phases exercise its hand-offs."""

from __future__ import annotations

from dridh.planner.journey import order_stories, uncovered_hand_offs


def _story(key, uc, flows):
    return {"key": key, "use_case_ids": [uc], "flow_ids": flows, "dependencies": [], "dependency_rationale": {}}


def test_always_after_and_before_order_stories_after_is_conditional():
    stories = [_story("pay", "UC-01", ["SF-01.2"]), _story("ship", "UC-02", ["SF-02.1"]), _story("cancel", "UC-03", ["SF-03.1"]),
               _story("audit", "UC-04", ["SF-04.1"])]
    order_stories(stories, [
        {"use_case_id": "UC-02", "relation": "ALWAYS_AFTER", "reference": "SF-01.2", "condition": "paid"},
        {"use_case_id": "UC-04", "relation": "BEFORE", "reference": "SF-02.1", "condition": "always audited"},
        {"use_case_id": "UC-03", "relation": "AFTER", "reference": "SF-01.2", "condition": "maybe"},
    ])
    by = {s["key"]: s for s in stories}
    assert by["ship"]["dependencies"] == ["pay", "audit"]
    assert "Journey Map" in by["ship"]["dependency_rationale"]["pay"]
    assert by["cancel"]["dependencies"] == []  # AFTER does not order
    assert by["pay"]["dependencies"] == [] and by["audit"]["dependencies"] == []


def test_a_story_covering_both_sides_is_not_made_to_wait_for_itself():
    stories = [_story("both", "UC-02", ["SF-02.1"])]
    stories[0]["flow_ids"].append("SF-01.2")
    order_stories(stories, [{"use_case_id": "UC-02", "relation": "ALWAYS_AFTER", "reference": "SF-01.2", "condition": "x"}])
    assert stories[0]["dependencies"] == []


def test_hand_offs_need_a_phase_spanning_both_sides():
    owner = {"SF-01.2": "UC-01", "SF-02.1": "UC-02"}
    link = [{"use_case_id": "UC-02", "relation": "AFTER", "reference": "SF-01.2", "condition": "x"},
            {"use_case_id": "UC-01", "relation": "STARTED_BY", "reference": "ACT-01", "condition": "—"}]
    split = [{"flow_ids": ["SF-01.2"]}, {"flow_ids": ["SF-02.1"]}]
    assert uncovered_hand_offs(split, link, owner) == ["UC-02 AFTER SF-01.2"]
    assert uncovered_hand_offs([{"flow_ids": ["SF-01.2", "SF-02.1"]}], link, owner) == []
