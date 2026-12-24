"""One line that says what Dridh is doing now, the same in the terminal, the desktop app and the chat.

What waits for the person comes first; then the work under way, with its step and since when; then the last thing that happened.
Long work (writing a design takes many minutes) names its step in a small file that only counts while its process lives.
"""

from __future__ import annotations

import contextlib
import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

# worker -> (what it does, its step, of how many)
STEPS = {
    "dridh/workers/ideator-inquirer": ("Use cases: reading your answers", 1, 3),
    "dridh/workers/ideator-doc-generator": ("Use cases: writing them", 2, 3),
    "dridh/workers/ideator-handoff": ("Use cases: checking them", 3, 3),
    "dridh/workers/designer-inquirer": ("Design: preparing the questions", 1, 1),
    "dridh/workers/designer-doc-generator": ("Design: writing it", 1, 2),
    "dridh/workers/designer-handoff": ("Design: looking for contradictions", 2, 2),
    "dridh/workers/planner-indexer": ("Plan: splitting the design into stories", 1, 3),
    "dridh/workers/planner-component": ("Plan: placing the stories", 2, 3),
    "dridh/workers/planner-testing": ("Plan: planning the tests", 3, 3),
}


def _file(root: Path) -> Path:
    return root / "state" / "now.json"


@contextlib.contextmanager
def doing(workspace: Any, agent: str) -> Iterator[None]:
    """Name the step while it runs. A progress line never fails the work it describes."""
    path = _file(Path(workspace.root))
    text, step, of = STEPS.get(agent, ("Working", 1, 1))
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"text": text, "step": step, "of": of, "since": datetime.now(UTC).isoformat(timespec="seconds"), "pid": os.getpid()}),
                        encoding="utf-8")
    try:
        yield
    finally:
        with contextlib.suppress(OSError):
            path.unlink()


def _step(root: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(_file(root).read_text(encoding="utf-8"))
        os.kill(int(found["pid"]), 0)
        return dict(found)
    except (OSError, ValueError, KeyError, TypeError):
        return None  # nothing is being written, or its process ended without saying so


def now(root: Path, state: dict[str, Any]) -> dict[str, Any]:
    """``{kind, text, since, step, of}``: ``needs_you``, ``working`` or ``idle``. ``since`` lets a panel show the time passed."""
    step = _step(root)
    if step:
        count = f" (step {step['step']} of {step['of']})" if step["of"] > 1 else ""
        return {"kind": "working", "text": f"{step['text']}{count}", "since": step["since"], "step": step["step"], "of": step["of"]}
    for session in (state.get("research") or {}).get("sessions") or []:
        report = session.get("report") or {}
        waits = {"BRIEFING": "the plan waits for you" if session.get("brief") else None, "PAUSED": "paused: it waits for you",
                 "IN_REVIEW": "the dossier waits for you" if report.get("exists") else None}.get(str(session.get("state")))
        if waits:
            return {"kind": "needs_you", "text": f"{session['session_id']}: {waits}", "since": None}
        if report.get("being_written"):
            return {"kind": "working", "text": f"{session['session_id']}: writing the report", "since": report.get("writing_since")}
    for document in (state.get("documents") or {}).values():  # its form waits as soon as it is written, whatever stage the feature shows
        if (document.get("review") or {}).get("status") == "OPEN" and document.get("status") != "APPROVED":
            label = str(document.get("label") or "document")
            return {"kind": "needs_you", "text": f"{label}: {'they wait' if label.endswith('s') else 'it waits'} for your decision", "since": None}
    action = state.get("human_action") or {}
    run = next((item for item in reversed(state.get("runs") or []) if item["status"] == "RUNNING"), None)
    if run is not None and action.get("kind") in (None, "wait"):
        built = run.get("built") or {}
        text = f"Building the stories ({built['done']} of {built['total']} built)" if built else "Building the stories"
        return {"kind": "working", "text": text, "since": run.get("since")}
    if action and action.get("kind") not in ("wait", "advance", "create", "stale"):
        return {"kind": "needs_you", "text": str(action["text"]), "since": None}
    activity = state.get("activity") or {}
    if activity.get("state") == "working" and activity.get("label"):
        return {"kind": "working", "text": str(activity["label"]), "since": activity.get("at")}
    return {"kind": "idle", "text": str(action.get("text") or "Nothing needs you."), "since": None}
