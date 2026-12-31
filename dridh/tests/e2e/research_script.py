"""What the agents of research say when the model is scripted (stub_provider.py): one tool call a turn, like a real agent. Everything else is real:
OpenCode, the plugin that starts them, the bridge and the checks."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

ROLES = ("dridh/researcher", "dridh/investigator", "dridh/reviewer", "dridh/reporter")
WORDS = "return len(queue)"
PLAN = {"title": "Is the queue safe?", "sources": [{"kind": "code", "why": "the job runner is here"}], "assumptions": [f"We assume the usual case, point {n}" for n in range(1, 9)],
        "questions": [{"text": "Where does a job go when it is added?", "aspect": "entry", "also": ["flow", "tests"], "done_when": "We know the function and what it returns", "needs": ["the function and what it returns"]},
                      {"text": "Do the code and its documentation agree?", "aspect": "docs", "done_when": "We know whether they say the same", "needs": ["what each of them says"]},
                      {"text": "What would change if jobs were stored?", "aspect": "change", "done_when": "We know each place that has to change", "needs": ["the places that have to change"]}]}


def role_of(system: str) -> str:
    return next((role for role in ROLES if f"Role identifier: {role}" in system), "")


def _json(text: str) -> dict[str, Any]:
    try:
        found = json.loads(text)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def reply(system: str, task: str, results: list[str], control: dict[str, Any]) -> dict[str, Any] | None:
    """The next step of the agent: ``{operation, payload}`` or ``{text}``; None when this is not an agent of research."""
    role = role_of(system)
    if not role or "ROUTE:{" in task or "Review feature work" in task:
        return None
    if results and "CODE" not in results[-1] and re.match(r"(?:Error: )?[A-Z_]{8,}: ", results[-1]):  # a refusal ends the script: the journey sees it in the log
        return {"text": "SCRIPT_REFUSED " + results[-1][:400]}
    step = len(results)
    steps = {"dridh/researcher": _plan, "dridh/investigator": _look, "dridh/reviewer": _review, "dridh/reporter": _write}[role](task, results, control)
    return steps[step] if step < len(steps) else {"text": "Done."}


def _op(operation: str, **payload: Any) -> dict[str, Any]:
    return {"operation": f"research.{operation}", "payload": payload}


def _plan(task: str, results: list[str], control: dict[str, Any]) -> list[dict[str, Any]]:
    said = " ".join(line[2:] for line in _json(results[0]).get("content", "").splitlines() if line.startswith("> ")) if results else ""
    changed = "wants the plan changed" in task
    longer = [{"text": text, "aspect": "flow", "done_when": f"Case {n} is known", "needs": [f"what case {n} shows"]} for n, text in enumerate(control.get("more_questions") or [], start=1)]
    questions = [{**q, "serves": said[:60].rsplit(" ", 1)[0]} for q in [*PLAN["questions"][: 2 if changed else None], *longer]]
    if changed:
        questions[0]["also"] = ["flow", "tests", "change"]
    return [_op("dossier"), _op("plan", **{**PLAN, "questions": questions, "title": "Is the queue safe? Narrowed" if changed else PLAN["title"]})]


def _look(task: str, results: list[str], control: dict[str, Any]) -> list[dict[str, Any]]:
    question = (re.search(r"\bQ\d+\b", task) or ["Q1"])[0]
    if len(results) == 1:
        time.sleep(float(control.get("look_seconds", 0)))  # long enough to see them work side by side, or to stop one
        hold = control.get("hold_file")
        deadline = time.monotonic() + 300
        while hold and Path(str(hold)).exists() and time.monotonic() < deadline:
            time.sleep(0.2)
    if "speaks against" in task:
        return [_op("dossier", question=question), _op("note", kind="dead_end", text="Nothing in the callers speaks against it"), _op("done", answer="A job is appended to a list.")]
    source = _json(results[1]).get("evidence", "EV-001") if len(results) > 1 else "EV-001"
    return [_op("dossier", question=question), _op("code", path="app/jobs.py", lines=[1, 6]),
            _op("finding", claim=f"enqueue() appends the job and returns the queue's length ({question}).", proves="Jobs live in a list in memory", about="code",
                classification="VERIFIED", quotes=[{"source": source, "words": WORDS}]),
            _op("done", answer="A job is appended to a list in memory.")]


def _review(task: str, results: list[str], control: dict[str, Any]) -> list[dict[str, Any]]:
    if "Review the report" in task:
        return [_op("report.read"), _op("report.review", understood={"asked": "Whether the queue is safe", "why": "To keep or replace it", "found": "Jobs live in memory", "do": "Store them"},
                                        concerns=[])]
    if "second opinion" in task:
        return [_op("second", answers=[{"finding": f, "probability": 0.9} for f in dict.fromkeys(re.findall(r"^(Q\d+-F\d+):", task, re.M))])]
    about = re.findall(r"^- (Q\d+): ", task, re.M)  # several questions in one review; none: the whole
    claims = dict.fromkeys(re.findall(r"\bQ\d+-F\d+\b", task))  # the task names what is to be judged
    body: dict[str, Any] = {"claims": [{"finding": i, "proven": True, "why": "The lines say exactly this"} for i in claims], "concerns": []}
    return [_op("dossier", **({"question": about[0]} if about else {})), _op("review", **body, **({} if about else {"against": [{"question": "Q1", "what": "Another place that stores the jobs"}]}))]


def _write(task: str, results: list[str], control: dict[str, Any]) -> list[dict[str, Any]]:
    given = _json(results[0]) if results else {}
    pages = int(given.get("pages") or 1)
    steps = [_op("report.context"), *(_op("report.context", page=page) for page in range(1, pages + 1))]
    if len(results) < len(steps):
        return steps
    records: dict[str, Any] = {}
    for page in results[1:pages + 1]:
        for key, value in (_json(page).get("content") or {}).items():
            records[key] = [*records.get(key, []), *value] if isinstance(value, list) else value
    first: dict[str, str] = {}
    for finding in records.get("findings", []):
        first.setdefault(finding["question"], finding["finding_id"])
    cite = f" [{next(iter(first.values()))}]" if first else ""
    asked = given.get("questions", [])
    synthesis = {
        "title": "Is the queue safe?", "answer": {"text": f"According to the code, a job lives in a list in memory{cite}.", "sure": "high", "why_sure": f"The code says it{cite}."},
        "questions": [{"question": q["id"], "text": f"According to the code, a job is appended to a list [{first[q['id']]}]."} for q in asked if q["state"] != "unable" and q["id"] in first],
        "open_points": [{"question": q["id"], "text": "Something is still missing.", "why": "The code does not say it.", "who": "The team"} for q in asked if q["state"] != "proven"],
        "actions": [{"text": "Store the jobs before they are sent."}],
        "parts": {p["id"]: {"state": "not_available", "why": "Nothing more was recorded."} if p["written_by"] == "Dridh" else {"paragraphs": [f"According to the code, a job is appended to a list{cite}."]}
                  for p in given.get("parts", []) if p["required"] and (p["written_by"] == "you" or not p.get("has_data"))}}
    if "fewer words" in task:
        synthesis["title"] = "Is the queue safe? In fewer words"
    return [*steps, _op("report.write", synthesis=synthesis)]
