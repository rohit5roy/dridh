"""Actions a person takes, as chat decisions: everything the command line asks a person for, inside OpenCode.

Two sorts:

* **waiting**: Dridh needs the person now (a lot to review, a run to start, a feature to complete). It is posted in the chat by
  itself, like the research and document decisions.
* **offers**: something the person may choose at any time (pause a running run, merge, update Dridh). `/dridh-actions` lists
  them; choosing one posts its decision form.

Either way the answer is recorded by the form handler (approval.record, with its secret, never an agent), queued as a job
(``approvals.jobs``) and run once by the same command the CLI has, with its "Proceed? [y/N]" already answered by the form.
Each action names the command line it runs, so the CLI and the chat can never do different things.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dridh.approvals.decisions import Answer, Decision

ActionList = Callable[[Any, dict[str, Any]], list[Decision]]


@dataclass(frozen=True)
class Spec:
    kind: str
    waiting: ActionList | None = None    # decisions Dridh posts by itself
    offers: ActionList | None = None     # what /dridh-actions lists
    long: bool = False                   # runs for minutes (a run, a delivery): a progress card, then a result card


def _input(key: str, kind: str, title: str, **extra: Any) -> dict[str, Any]:
    """One field of a follow-up form (the chat asks it on a page of its own after the choice)."""
    return {"key": key, "type": kind, "title": title, "required": True, **extra}


def _reason(title: str) -> list[dict[str, Any]]:
    return [_input("reason", "string", title)]


def _feature(state: dict[str, Any]) -> dict[str, Any] | None:
    return state.get("feature") if isinstance(state.get("feature"), dict) else None


def _runs(state: dict[str, Any]) -> list[dict[str, Any]]:
    return [run for run in state.get("runs") or [] if isinstance(run, dict)]


def _active(state: dict[str, Any]) -> dict[str, Any] | None:
    return next((run for run in reversed(_runs(state)) if run.get("status") in ("RUNNING", "PAUSED")), None)


# --------------------------------------------------------------------------------------------- execution and delivery

def _run_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    feature = _feature(state)
    action = state.get("human_action") or {}
    if not feature or feature.get("stage") != "EXECUTION":
        return []
    if action.get("kind") == "execute":  # the plan is approved and no run is active
        return [Decision("execute.run", feature["slug"], f"Start the run for {feature['name']}",
                         detail=f"**Start the execution run**\n\nFeature: {feature['name']}\n\nExecutor agents edit only story worktrees; "
                                "nothing is pushed. The run stops at each checkpoint lot for your verdict.",
                         answers=(Answer("start", "Start the run"), Answer("not-now", "Not now")),
                         extra={"argv": {"start": ["execute", "start", feature["slug"], "--confirmed-by", "{reviewer}"]},
                                "long": ["start"]})]
    return []


def _run_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    run = _active(state)
    if run is None:
        return []
    controls = list(run.get("controls") or [])
    labels = {"pause": "Pause the run", "resume": "Resume the run", "stop": "Stop the run for good"}
    answers = tuple(Answer(control, labels[control]) for control in controls if control in labels)
    if not answers:
        return []
    short = run["id"][:8]
    argv = {"pause": ["execute", "pause", run["id"]], "stop": ["execute", "stop", run["id"]],
            "resume": ["execute", "resume", run["id"]]}
    return [Decision("execute.control", run["id"], f"Run {short}: {str(run.get('badge') or run.get('status')).lower()}",
                     detail=f"**Run {short}**\n\n{run.get('explanation') or ''}\n\n{run.get('next') or ''}".strip(),
                     answers=answers, extra={"argv": argv, "long": ["resume"]})]


def _lot_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    action = state.get("human_action") or {}
    if action.get("kind") != "lot":
        return []
    run_id, ordinal = str(action["run_id"]), int(action["lot"])
    run = next((item for item in _runs(state) if item.get("id") == run_id), {})
    lot = next((item for item in run.get("lots") or [] if item.get("ordinal") == ordinal), {})
    evidence = _lot_evidence(info, run_id, ordinal)
    detail = (f"**Lot {ordinal} ({str(lot.get('kind') or '').lower()})**\n\nStories: {', '.join(lot.get('story_ids') or [])}\n\n"
              + (evidence or "The tests and gates of each story are in the Dridh panel.")
              + "\n\nThe verdict applies to the whole lot. Approving releases its stories; the run then continues.")
    return [Decision("execute.lot", f"{run_id}#{ordinal}", f"Lot {ordinal} is waiting for your verdict", detail=detail,
                     answers=(Answer("approved", "Approve the lot"), Answer("rework", "Send it back for rework")),
                     extra={"argv": {"approved": ["execute", "review", run_id, str(ordinal), "--verdict", "approved", "--reviewer", "{reviewer}"],
                                     "rework": ["execute", "review", run_id, str(ordinal), "--verdict", "rework", "--reviewer", "{reviewer}",
                                                "--notes", "{reason}"]},
                            "then": {"approved": ["execute", "resume", run_id]},
                            "inputs": {"rework": _reason("What must change? (needed for rework)")},
                            "long": ["approved"]})]


def _lot_evidence(info: Any, run_id: str, ordinal: int) -> str:
    """Each story's tests and gates, in one line each, from Dridh's records."""
    try:
        from dridh.ui.state import lot_view

        view = lot_view(info, run_id, ordinal)
    except Exception:  # noqa: BLE001 - the card still says where to look
        return ""
    lines = []
    for story in view.get("stories") or []:
        gates = story.get("gates") or {}
        passed = sum(1 for gate in gates.values() if (gate or {}).get("status") == "PASS") if isinstance(gates, dict) else 0
        total = len(gates) if isinstance(gates, dict) else 0
        lines.append(f"- {story.get('story_id')}: {str(story.get('status') or '').lower()}" + (f", gates {passed} of {total} passed" if total else ""))
    return "Evidence:\n\n" + "\n".join(lines) if lines else ""


def _discard_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    run = next((item for item in reversed(_runs(state)) if item.get("status") in ("PAUSED", "STOPPED")), None)
    if run is None:
        return []
    stories = sorted({story for lot in run.get("lots") or [] for story in lot.get("story_ids") or []})
    if not stories:
        return []
    return [Decision("execute.discard", run["id"], f"Discard a story's work in run {run['id'][:8]}",
                     detail="**Discard a story's worktree and branch** so it can start again. Its attempts stay on record.",
                     answers=(Answer("discard", "Choose the story to discard"), Answer("not-now", "Not now")),
                     extra={"argv": {"discard": ["execute", "discard", run["id"], "{story}", "--reviewer", "{reviewer}"]},
                            "inputs": {"discard": [_input("story", "multiselect", "Which story?", minItems=1, maxItems=1,
                                                          options=[{"value": story, "label": story} for story in stories])]}})]


def _delivery_offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    delivery = state.get("delivery") or {}
    runs = _runs(state)
    found: list[Decision] = []
    if delivery and runs and runs[-1].get("status") == "COMPLETED":
        run_id = runs[-1]["id"]
        found.append(Decision("deliver.run", run_id, f"Deliver run {run_id[:8]}",
                              detail="**Deliver the approved stories**\n\nDridh pushes each story branch, opens its pull request and waits "
                                     "for the checks (a failing check may get a bounded repair). Nothing is force-pushed and nothing is merged.",
                              answers=(Answer("deliver", "Deliver now"), Answer("not-now", "Not now")),
                              extra={"argv": {"deliver": ["deliver", "run", run_id]}, "long": ["deliver"]}))
    if delivery.get("merge_enabled") and delivery.get("to_merge"):
        run_id = str(delivery["run_id"])
        found.append(Decision("deliver.merge", run_id, f"Merge {delivery['to_merge']} pull request(s) of run {run_id[:8]}",
                              detail=f"**Merge in dependency order**\n\n{delivery['to_merge']} pull request(s) merge on GitHub with "
                                     f"'{delivery.get('merge_method')}', each after the ones it depends on and only with its checks green; the "
                                     "documents pull request merges last. The first problem stops it; nothing is reverted or force-pushed.",
                              answers=(Answer("merge", "Merge them in order"), Answer("not-now", "Not now")),
                              extra={"argv": {"merge": ["deliver", "merge", run_id, "--reviewer", "{reviewer}"]}, "long": ["merge"]}))
    return found


def _complete_waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    feature = _feature(state)
    if not feature or feature.get("stage") != "DELIVERY_REVIEW":
        return []
    return [Decision("feature.complete", feature["slug"], f"Complete {feature['name']}",
                     detail=f"**Complete the feature**\n\n{feature['name']} is in delivery review. Completing it is recorded under your name.",
                     answers=(Answer("complete", "Complete the feature"), Answer("not-now", "Not now")),
                     extra={"argv": {"complete": ["feature", "complete", feature["slug"], "--reviewer", "{reviewer}"]}})]


SPECS: tuple[Spec, ...] = (
    Spec("execute.run", waiting=_run_waiting),
    Spec("execute.control", offers=_run_offers),
    Spec("execute.lot", waiting=_lot_waiting),
    Spec("execute.discard", offers=_discard_offers),
    Spec("deliver", offers=_delivery_offers),
    Spec("feature.complete", waiting=_complete_waiting),
)

# Answers that decide to do nothing: recorded as the person's "not now", no job.
NOT_NOW = "not-now"


def kinds() -> set[str]:
    """Every decision kind an action can have (deliver.run and deliver.merge share one spec)."""
    return {"execute.run", "execute.control", "execute.lot", "execute.discard", "deliver.run", "deliver.merge", "feature.complete"}


def waiting(info: Any, state: dict[str, Any]) -> list[Decision]:
    found: list[Decision] = []
    for spec in SPECS:
        if spec.waiting:
            try:
                found.extend(spec.waiting(info, state))
            except Exception as error:  # noqa: BLE001 - one action that cannot be read must not hide the others
                import logging

                logging.getLogger(__name__).warning("action %s could not be read: %s", spec.kind, error)
    return found


def offers(info: Any, state: dict[str, Any]) -> list[Decision]:
    found: list[Decision] = []
    for spec in SPECS:
        if spec.offers:
            try:
                found.extend(spec.offers(info, state))
            except Exception as error:  # noqa: BLE001
                import logging

                logging.getLogger(__name__).warning("action %s could not be read: %s", spec.kind, error)
    return found


def command_for(now: dict[str, Any], answer: str, values: dict[str, Any], reviewer: str) -> tuple[list[str], list[str] | None, bool]:
    """The command line this answer runs (and the one after it, e.g. resume after a lot is approved), with the person's
    name and their follow-up answers put in. Raises when a needed value is missing."""
    from dridh.common.errors import DridhError, ErrorCode

    argv_by_answer = now.get("argv") or {}
    if answer not in argv_by_answer:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That answer runs nothing.", details=(answer,))
    # Only the follow-up fields this answer asks for are read, each checked against its own spec: a value outside the
    # offered options is refused, and nothing typed can become an option of the command (each value is one argument).
    asked = {str(field.get("key")): field for field in ((now.get("inputs") or {}).get(answer) or [])}
    filled: dict[str, str] = {"reviewer": reviewer}
    for key, field in asked.items():
        value = _one((values or {}).get(key))
        text = "" if value is None else str(value).strip()
        options = [str(option.get("value")) for option in field.get("options") or []]
        if options and text not in options:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"That is not one of the choices for {key}.", details=(text[:80],))
        if field.get("type") in ("integer", "number") and text:
            try:
                number = float(text)
            except ValueError:
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} must be a number.") from None
            if field.get("minimum") is not None and number < float(field["minimum"]):
                raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} must be at least {field['minimum']}.")
        filled[key] = text

    def fill(argv: list[str]) -> list[str]:
        out = []
        for index, word in enumerate(argv):
            if word.startswith("{") and word.endswith("}"):
                value = str(filled.get(word[1:-1]) or "").strip()
                if not value:
                    raise DridhError(ErrorCode.VALIDATION_FAILED, f"The form needs a value for {word[1:-1]}.")
                if index and argv[index - 1].startswith("--"):  # an option's value: joined to it, so it is never read as another option
                    out[-1] = f"{out[-1]}={value}"
                    continue
                if value.startswith("-"):  # an argument on its own is never an option of the command
                    raise DridhError(ErrorCode.VALIDATION_FAILED, f"{word[1:-1]} cannot start with '-'.")
                out.append(value)
            else:
                out.append(word)
        return out

    then = (now.get("then") or {}).get(answer)
    return fill(list(argv_by_answer[answer])), (fill(list(then)) if then else None), answer in set(now.get("long") or [])


def _one(value: Any) -> Any:
    return value[0] if isinstance(value, list) and len(value) == 1 else value
