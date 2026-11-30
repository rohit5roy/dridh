"""Journey Map (Use Case Table 1C) rules the planner enforces in Python, not by asking a model.

* Order: ``ALWAYS_AFTER`` and ``BEFORE`` rows are constraints. A use case that always follows a flow waits for the
  stories that implement that flow; a use case that comes before a flow is implemented before the stories of that flow.
  ``AFTER`` is conditional (the journey may or may not go there), so it does not order stories.
* Coverage: every ``AFTER``, ``ALWAYS_AFTER`` and ``BEFORE`` link is a hand-off between two use cases, and some Table 15
  test phase must exercise both sides of it (the referenced flow and at least one flow of the linked use case), so the
  journey is tested end to end, not only use case by use case.
"""

from __future__ import annotations

from typing import Any

ORDERING = ("ALWAYS_AFTER", "BEFORE")
HAND_OFFS = ("AFTER", "ALWAYS_AFTER", "BEFORE")


def links(use_case_model: Any) -> list[dict[str, str]]:
    return [{"use_case_id": link.use_case_id, "relation": link.relation, "reference": link.reference, "condition": link.condition}
            for link in getattr(use_case_model, "links", ()) or ()]


def _covers(story: dict[str, Any], *, use_case: str | None = None, flow: str | None = None) -> bool:
    return (use_case is not None and use_case in story.get("use_case_ids", [])) or (flow is not None and flow in story.get("flow_ids", []))


def order_stories(stories: list[dict[str, Any]], journey: list[dict[str, str]]) -> None:
    """Add the dependencies the Journey Map requires, with a rationale; a story never depends on itself."""
    for link in journey:
        if link["relation"] not in ORDERING:
            continue
        use_case, flow = link["use_case_id"], link["reference"]
        if link["relation"] == "ALWAYS_AFTER":  # the use case's stories wait for the stories of the flow
            waiting = [s for s in stories if _covers(s, use_case=use_case)]
            providers = [s for s in stories if _covers(s, flow=flow)]
            why = f"Journey Map: {use_case} always follows {flow}."
        else:  # BEFORE: the flow's stories wait for the use case's stories
            waiting = [s for s in stories if _covers(s, flow=flow)]
            providers = [s for s in stories if _covers(s, use_case=use_case)]
            why = f"Journey Map: {use_case} comes before {flow}."
        provider_keys = {s["key"] for s in providers}
        for story in waiting:
            if story["key"] in provider_keys:
                continue  # one story implements both sides; its own steps keep the order
            for provider in providers:
                if provider["key"] not in story["dependencies"]:
                    story["dependencies"].append(provider["key"])
                    story["dependency_rationale"][provider["key"]] = why


def uncovered_hand_offs(phases: list[dict[str, Any]], journey: list[dict[str, str]], flow_owner: dict[str, str]) -> list[str]:
    """Hand-offs that no test phase exercises from one side to the other."""
    missing: list[str] = []
    for link in journey:
        if link["relation"] not in HAND_OFFS:
            continue
        use_case, flow = link["use_case_id"], link["reference"]
        if not any(flow in phase["flow_ids"] and any(flow_owner.get(f) == use_case for f in phase["flow_ids"]) for phase in phases):
            missing.append(f"{use_case} {link['relation']} {flow}")
    return missing
