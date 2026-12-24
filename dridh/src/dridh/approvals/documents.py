"""Document approvals as chat decisions: the use cases, the technical design and the plan.

Each document in review is one decision: a card (the document, its path and revision, the checklist, the concerns), the choices
Approve, Request changes and Reject, and "Check it and approve" while any item is still open (Approve is offered only when
every item is ticked, as the review itself requires). Ticking is a follow-up form: one page with the open items as a
multiselect. The recording goes through the same services and review repository as the command line.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from dridh.approvals.decisions import Answer, Decision
from dridh.common.errors import DridhError, ErrorCode

TICK = Answer("tick-checklist", "Check it and approve")  # the questions only a person can answer; all ticked approves it
APPROVE, CHANGES, REJECT = Answer("approve", "Approve it"), Answer("request-changes", "Request changes"), Answer("reject", "Reject it")
COMMENT = Answer("comment", "Add a comment")  # kept on the review; it decides nothing, and the card is posted again
# each stage: its service, and the feature column that binds its session
STAGES = {"use_cases": ("dridh.ideator.service", "IdeatorService", "ideator_session_id", "use cases"),
          "design": ("dridh.designer.service", "DesignerService", "designer_session_id", "technical design"),
          "plan": ("dridh.planner.service", "PlannerService", "planner_session_id", "plan")}


def _service(info: Any, key: str) -> Any:
    import importlib

    module, name, _, _ = STAGES[key]
    return getattr(importlib.import_module(module), name)(info)


# what each document decides, by the headings its own standard gives it
_HEADINGS = {"use_cases": (re.compile(r"^### UC-\d+: (.+)$", re.M), "What it will do"),
             "design": (re.compile(r"^#### DD-\d+: (.+)$", re.M), "What it decides")}


def _contents(info: Any, key: str, stage: dict[str, Any]) -> str:
    """What the document in review says, in a few lines from its own headings; empty when it cannot be read."""
    if key not in _HEADINGS or info is None or not stage.get("document"):
        return ""
    pattern, label = _HEADINGS[key]
    try:
        titles = pattern.findall((Path(info.project_root) / stage["document"]).read_text(encoding="utf-8"))
    except OSError:
        return ""
    shown = [" ".join(title.split())[:80] for title in titles[:8]]  # in one paragraph: a form has room for a few lines only
    return f"{label}: " + " · ".join(shown) + (f" · and {len(titles) - 8} more" if len(titles) > 8 else "") if shown else ""


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def card(key: str, stage: dict[str, Any], info: Any = None, feature: str = "") -> str:
    """What the person reads before deciding, the most useful first: whose document, whether anything is open or in doubt, what
    it says; where the file is and its revision come last."""
    review = stage.get("review") or {}
    ticked, total = review.get("ticked", 0), review.get("total", 0)
    lines = [f"**{stage.get('label') or STAGES[key][3].capitalize()}" + (f" of {feature}" if feature else "") + "**"]
    if ticked != total:
        lines.append(f"{total - ticked} question{'' if total - ticked == 1 else 's'} left for you. Ticking {'it' if total - ticked == 1 else 'all of them'} approves it.")
    for item in (stage.get("removed") or [])[:6]:
        lines.append(f"**Removed since the last version:** {str(item)[:200]}")
    conflicts = [" ".join(str(item).split()) for item in stage.get("conflicts") or []]
    if conflicts:  # one line, so that a small form still shows it: the rest is under "Show all of it"
        lines.append(f"**Check this:** {_short(conflicts[0], 170)}" + (f" (and {len(conflicts) - 1} more)" if len(conflicts) > 1 else ""))
    contents = _contents(info, key, stage)
    if contents:
        lines.append(contents)
    concerns = [str(c) for c in stage.get("concerns") or []]
    if concerns:
        lines.append("Concerns raised:\n" + "\n".join(f"- {c[:140]}" for c in concerns[:3]) + (f"\n- and {len(concerns) - 3} more" if len(concerns) > 3 else ""))
    if stage.get("stories"):
        lines.append(f"The plan has {stage['stories']} stories and {stage.get('test_phases', 0)} test phases: " + _short(" · ".join(stage.get("story_titles") or []), 420))
    if conflicts and (len(conflicts) > 1 or len(conflicts[0]) > 170):
        lines.append("Contradictions to check:\n" + "\n".join(f"- {item[:400]}" for item in conflicts[:8]))
    jev = stage.get("jev")
    if isinstance(jev, dict) and jev.get("summary"):
        lines.append(f"Jev's check (advice only): {str(jev['summary'])[:160]}")
    if ticked == total:
        lines.append("You ticked every question.")
    lines.append(f"Document: {stage.get('document') or 'not written yet'}\n"
                 f"Revision: {str(review.get('revision_id') or '')[:12]}" + (f"  \nSHA-256: {str(stage['sha256'])[:12]}…" if stage.get("sha256") else ""))
    return "\n\n".join(lines)


def decisions(documents: dict[str, Any], info: Any = None, feature: str = "") -> list[Decision]:
    """The documents in review that wait for the person."""
    found = []
    for key, stage in (documents or {}).items():
        review = stage.get("review") or {}
        if key not in STAGES or review.get("status") != "OPEN" or stage.get("status") == "APPROVED" or stage.get("checking"):
            continue
        items = [item["item"] for item in review.get("items") or [] if not item.get("checked")]
        label = STAGES[key][3]
        answers = ((APPROVE,) if not items else (TICK,)) + (CHANGES, REJECT, COMMENT)
        found.append(Decision(f"document.{key}", str(stage["session_id"]), f"The {label} {'are' if key == 'use_cases' else 'is'} waiting for you", detail=card(key, stage, info, feature),
                              revision=review.get("revision_id"), sha256=stage.get("sha256") or review.get("revision_id"), answers=answers,
                              extra={"continues": f"Carry on after the {label} decision.", "about": f"the {label}" + (f" of {feature}" if feature else ""), "checklist": items, "review_id": review.get("id"),
                                     "inputs": {COMMENT.value: [{"key": "comment", "type": "string", "title": "Your comment", "required": True}]}}))
    return found


def apply(info: Any, kind: str, session_id: str, answer: str, reviewer: str, now: dict[str, Any], fields: dict[str, Any]) -> dict[str, Any]:
    """Record one answer through the services and the review repository: tick items, approve, or reject with a reason."""
    from dridh.state.reviews import ReviewRepository
    from dridh.state.store import StateStore

    key = kind.split(".", 1)[1]
    if key not in STAGES:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That kind of document is not recorded from the chat.", details=(kind,))
    review_id = str(now.get("review_id") or "")
    actor = f"human:{reviewer}"
    if answer == TICK.value:
        open_items = set(now.get("checklist") or [])
        ticked = [str(item) for item in fields.get("ticked") or [] if str(item) in open_items]
        if not ticked:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Choose the items you have read and checked.", details=tuple(sorted(open_items)))
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            repository = ReviewRepository(connection, info.workspace_id)
            for item in ticked:
                repository.set_checklist(review_id, item, True, actor=actor)
        still_open = sorted(open_items - set(ticked))
        if still_open:
            return {"ticked": ticked, "still_open": still_open}
        answer = APPROVE.value  # everything is checked: the form said that this approves it
    if answer == COMMENT.value:
        text = str((fields.get("values") or {}).get("comment") or "").strip()
        if not text:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "The comment is empty.")
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            comment_id = ReviewRepository(connection, info.workspace_id).add_comment(review_id, actor=actor, comment=text[:4000])
        return {"commented": True, "comment_id": comment_id}
    if answer == APPROVE.value:
        service = _service(info, key)
        challenge = service.approval_challenge(session_id)
        approved = service.approve(session_id, reviewer=reviewer, confirmation=challenge["confirmation"])
        from dridh.cli.main import _advance_after_approval

        return {**_advance_after_approval(str(info.project_root), STAGES[key][2], session_id, reviewer, dict(approved)), "approved": True}
    reason = str(fields.get("reason") or "").strip()
    if not reason:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A reason is needed to reject it or ask for changes.")
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        row = connection.execute("SELECT revision_id FROM review WHERE id=? AND workspace_id=?", (review_id, info.workspace_id)).fetchone()
        approval = ReviewRepository(connection, info.workspace_id).decide(
            review_id, decision="REJECTED", reviewer=reviewer, actor=actor, revision_id=row["revision_id"],
            reason=("Changes requested: " if answer == CHANGES.value else "") + reason)
    if answer == CHANGES.value:
        _service(info, key).request_changes(session_id, reviewer=reviewer, reason=reason)
    return {"decision": "REJECTED", "approval_id": approval}
