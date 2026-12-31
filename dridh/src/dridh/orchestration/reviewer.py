"""The Reviewer in feature building: another agent, on the strong model, checks each piece of work against what the person asked for.

It looks at the use cases, the design, the plan, each story's code and the finished feature. What must be fixed goes back to the author by itself, at
most twice for a document; for code it uses one of the story's repair tries. What is still open then, and what is only worth knowing, is shown to
the person where they decide. The Reviewer never approves anything. When it cannot answer (a provider that does not respond), the work goes on and the
person is told that nobody else looked at it.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

AGENT = "dridh/reviewer"
REWRITES = 2  # times a document goes back to its author
MAX_DIFF = 60_000
SHAPE = ('Answer with exactly one JSON object and nothing else: {"summary": "one or two sentences", "must_fix": [{"where": "the use case, section, story or file", '
         '"what": "exactly what has to change", "why": "what the person asked for or approved that this breaks"}], "consider": ["worth knowing, but not wrong"]}. '
         "Both lists are empty when all is well. Dridh has already checked the format, the identifiers, the references and the tests: raise nothing about them.")
LOOKS_AT = {
    "use_cases": "These use cases were written from what the person said. Does every one say what the person meant? Is anything they asked for lost, changed or invented? Are the "
                 "exceptions and limits they named there?",
    "design": "This technical design was written for the approved use cases and the person's answers. Would the program it describes behave as approved in every flow and rule? Does a "
              "part contradict another, or leave open what an answer settled?",
    "plan": "These stories were planned from the approved design. Built exactly as written, would they give the approved feature? Is a flow, a rule or a needed piece in no story, or "
            "does a story ask for something nobody approved?",
    "story": "This code was written for one story, and its tests pass. Does the code do what every acceptance criterion and flow says, also for the cases the tests do not try? Do the "
             "tests really prove it, or would they pass without the change? Judge only this story; other stories are built beside it.",
    "feature": "All stories are together and the tests pass. Does the whole behave as the approved use cases say, from start to end? Is something unreachable, not connected, or done twice?",
}


def prompt(stage: str, asked: dict[str, Any], work: str, earlier: list[str] | None = None, number: int = 0) -> str:
    return "\n\n".join([
        f"Review feature work. {LOOKS_AT[stage]}", SHAPE,
        *(["You asked for these fixes before" + (f" (rewrite {number} of {REWRITES})" if number else "") + ". Check that each is solved, and raise again only what is not:\n" + "\n".join(f"- {item}" for item in earlier)] if earlier else []),
        "WHAT THE PERSON ASKED FOR OR APPROVED:\n" + json.dumps(asked, ensure_ascii=False), "THE WORK:\n" + work])


def check(reply: dict[str, Any]) -> None:
    """The reply's shape; a fix that does not say what and why is refused, so the author always knows what to do."""
    def wrong(what: str) -> DridhError:
        return DridhError(ErrorCode.WORKER_FAILED, "The review is not in the agreed shape.", details=(what,))

    if not isinstance(reply.get("summary"), str):
        raise wrong("summary (string) is missing")
    if not isinstance(reply.get("must_fix"), list) or not isinstance(reply.get("consider"), list):
        raise wrong("must_fix and consider are arrays")
    for index, item in enumerate(reply["must_fix"]):
        if not isinstance(item, dict) or not all(isinstance(item.get(key), str) and len(item[key].strip()) >= minimum for key, minimum in (("where", 1), ("what", 8), ("why", 8))):
            raise wrong(f"must_fix[{index}] needs where, what (exactly what has to change) and why")
    if not all(isinstance(item, str) for item in reply["consider"]):
        raise wrong("consider is an array of sentences")


def fixes(reply: dict[str, Any]) -> list[str]:
    return [f"{item['where'].strip()}: {item['what'].strip()} (because: {item['why'].strip()})" for item in reply["must_fix"]]


def rewrite(fixes: list[str], before: Any, number: int) -> str:
    """What the author is told when its work comes back."""
    if not fixes:
        return ""
    return ("\nTHE REVIEWER FOUND THIS WRONG (rewrite " + f"{number} of {REWRITES}). Solve every point, and keep the rest of your last version word for word:\n" + "\n".join(f"- {f}" for f in fixes)
            + "\nYOUR LAST VERSION:\n" + json.dumps(before, ensure_ascii=False))


def back_and_forth(write: Callable[[str], Any], review: Callable[[Any, list[str], int], dict[str, Any]]) -> tuple[Any, dict[str, Any]]:
    """The author writes, the Reviewer reads, and what must be fixed goes back, until all is well or the rewrites are used. Returns the last work and
    ``{summary, must_fix, consider}``. A Reviewer that cannot answer never loses the work."""
    work, asked = write(""), []
    for left in range(REWRITES, -1, -1):
        try:
            reply = review(work, asked, REWRITES - left)
        except Exception as error:  # noqa: BLE001 - whatever went wrong with the review, the work stands and the person is told
            return work, unseen(error)
        asked = fixes(reply)
        if not asked or not left:
            return work, {"summary": reply["summary"].strip()[:5000], "must_fix": asked, "consider": [item.strip() for item in reply["consider"] if item.strip()]}
        work = write(rewrite(asked, work, REWRITES - left + 1))
    raise AssertionError("unreachable")


async def look(runner: Any, stage: str, asked: dict[str, Any], work: str, earlier: list[str], *, workspace: Any, path: Any) -> dict[str, Any]:
    """A review during a run: ``{summary, must_fix, consider}``. It is asked once more for a reply in the agreed shape."""
    from dridh.orchestration.output import extract_json_object

    said, session = prompt(stage, asked, work, earlier), None
    error: Exception = DridhError(ErrorCode.WORKER_FAILED, "The review is not in the agreed shape.")
    for _ in range(2):
        try:
            result = await runner.run(agent=AGENT, prompt=said, session_id=session, model=model(workspace), title=f"Dridh Reviewer: {stage}", worktree_path=path)
            reply = extract_json_object(result.text) or {}
            check(reply)
            return {"summary": reply["summary"], "must_fix": fixes(reply), "consider": reply["consider"]}
        except DridhError as wrong:
            error, session = wrong, getattr(result, "session_id", None)
            said = f"Your answer is not in the agreed shape ({'; '.join(wrong.details)}). {SHAPE}"
        except Exception as failed:  # noqa: BLE001 - a provider that does not answer: the work goes on, and the person is told
            return unseen(failed)
    return unseen(error)


def unseen(error: Exception) -> dict[str, Any]:
    return {"summary": "The Reviewer could not look at this.", "must_fix": [], "consider": [f"Nobody else checked this: {getattr(error, 'message', type(error).__name__)}"[:400]]}


def model(workspace: Any) -> str | None:
    from dridh.observability import model_choice

    return model_choice.expected(workspace, AGENT)
