"""Jev's advisory review of a feature's engineering findings.

Advisory only: its answers can hold work for a person (a warning in the delivery review), and they
never pass or fail a story or a delivery. Jev answers typed questions, so each one is a choice with
explicit criteria, bounded in number and in the text it receives. If Jev is not configured or does
not answer, the review says so and delivery carries on.

The exception path is not Jev's: only a person can accept a finding, through a typed confirmation.
"""

from __future__ import annotations

from typing import Any

MAX_QUESTIONS = 8
MAX_STATE_CHARS = 600

DUPLICATE = {"text": "Are these two pieces of code the same idea, so one should be reused instead of kept twice?",
             "criteria": {"true": "They do the same thing and should be one",
                          "false": "They differ in what they do, or the copy is justified"}}
DESIGN = {"text": "Does this area carry a design concern: a responsibility in the wrong place, or a boundary that leaks?",
          "criteria": {"true": "Yes, and it should be looked at by a person",
                       "false": "No concern beyond what Dridh already reported"}}


def _question(item: dict[str, Any]) -> Any:
    from dridh.jev.client import JevQuestion

    return JevQuestion(item["key"], "choice", item["question"]["text"], item["question"]["criteria"])


def questions(scan: dict[str, Any], changed: list[str], limit: int = MAX_QUESTIONS) -> list[dict[str, Any]]:
    """The bounded typed questions about the feature diff: likely duplicates first (the same idea written
    twice is what token matching cannot tell), then the areas with architecture findings, then one about
    the feature as a whole. Each carries the path it is about and what was seen."""
    items: list[dict[str, Any]] = []
    for finding in scan.get("findings") or []:
        if finding.get("check") == "duplicate" and not finding.get("blocking"):
            path = str(finding.get("path") or "")
            items.append({"key": f"dup.{len(items) + 1}", "question": DUPLICATE, "target": path,
                          "state": f"A near-identical span in {path}: {str(finding.get('message'))[:280]}"})
        if len(items) >= limit:
            return items
    for finding in scan.get("findings") or []:
        if finding.get("check") == "architecture" and finding.get("blocking"):
            path = str(finding.get("path") or "")
            items.append({"key": f"design.{len(items) + 1}", "question": DESIGN, "target": path,
                          "state": f"An architecture finding in {path}: {str(finding.get('message'))[:280]}"})
        if len(items) >= limit:
            return items
    if not items and changed:
        items.append({"key": "design.1", "question": DESIGN, "target": changed[0],
                      "state": "The feature changed these files: " + ", ".join(changed[:30])[:MAX_STATE_CHARS - 80]})
    return items


def run(workspace: Any, scan: dict[str, Any], changed: list[str], *, chain: Any = None) -> dict[str, Any]:
    """Ask Jev the bounded questions and read its typed answers. Never raises for a Jev failure and never
    changes a verdict: the caller records the result as advice."""
    from dridh.jev import providers

    items = questions(scan, changed)
    if not items:
        return {"status": "NOTHING", "advisory": True, "detail": "Nothing for Jev to review.", "concerns": [], "answers": []}
    try:
        chain = chain or providers.build_chain(workspace)
    except Exception as exc:  # noqa: BLE001 - advice that cannot be asked never stops delivery
        return {"status": "UNAVAILABLE", "advisory": True, "detail": str(exc)[:300], "concerns": [], "answers": []}
    answers: list[dict[str, Any]] = []
    concerns: list[dict[str, Any]] = []
    for item in items:
        state = item["state"][:MAX_STATE_CHARS]
        try:
            outcome = chain.evaluate(state, [_question(item)], lambda _question: None)
        except Exception as exc:  # noqa: BLE001 - one failed call is said, not raised
            answers.append({"key": item["key"], "target": item["target"], "status": "FAILED", "detail": str(exc)[:200]})
            continue
        if str(getattr(outcome.status, "value", outcome.status)) != "ANSWERED":
            answers.append({"key": item["key"], "target": item["target"], "status": str(getattr(outcome.status, "value", outcome.status))})
            continue
        answer = (outcome.answers or {}).get(item["key"]) or {}
        choice = str(answer.get("choice") or "")
        entry = {"key": item["key"], "target": item["target"], "status": "ANSWERED", "choice": choice,
                 "confidence": answer.get("confidence"), "provider": outcome.provider, "model": outcome.model,
                 "self_reported": bool(getattr(outcome, "self_reported", False))}
        answers.append(entry)
        if choice == "true":
            concerns.append(entry)
    answered = [a for a in answers if a.get("status") == "ANSWERED"]
    status = "COMPLETED" if len(answered) == len(items) else ("PARTIAL" if answered else "UNAVAILABLE")
    first = answered[0] if answered else {}
    failures = [a["detail"] for a in answers if a.get("status") == "FAILED" and a.get("detail")]
    detail = (f"Jev flagged {len(concerns)} thing(s) to look at; a person decides." if concerns else
              "Jev raised no concerns. Its review never passes or fails anything." if answered else
              "Jev did not answer; delivery continues without its advice." + (f" ({failures[0]})" if failures else ""))
    return {"status": status, "advisory": True, "detail": detail, "concerns": concerns, "answers": answers,
            "provider": first.get("provider"), "model": first.get("model")}
