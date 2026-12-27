"""Drives a research as OpenCode's plugin does: it asks Dridh which agents to start, opens a conversation for each, and lets a scripted agent
call the ``dridh_research`` operations through the real bridge protocol. No model and no network."""

from __future__ import annotations

import contextlib
import json
import subprocess
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dridh.common.protocol import handle_request
from dridh.workspace.layout import init_workspace

SMALL, STRONG = "free/tiny", "paid/large"
MODELS = [{"id": SMALL, "name": "Tiny", "provider": "Free", "input": 0, "output": 0, "tools": True},
          {"id": STRONG, "name": "Large", "provider": "Paid", "input": 3, "output": 15, "tools": True}]
QUEUE = '''jobs = []


def deliver(job):
    """Send a job."""
    return job


def retry(job):
    return deliver(job)
'''
ASK = "can our queue send the same job twice?? need to know if we fix it or replace it"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args], check=True, capture_output=True)


def make_project(folder: Path, files: dict[str, str] | None = None) -> Any:
    root = folder / "orders"
    for name, text in (files or {"orders/queue.py": QUEUE}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    (Path(info.root) / "models-live.json").write_text(json.dumps(MODELS))
    return info


COMPLETE = {"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"}


def running(info: Any, agents: dict[str, Callable[..., None]] | None = None) -> Driver:
    """RS-001 in this project: asked, planned and started by the person, with nothing looked into yet."""
    (Path(info.root) / "models-live.json").write_text(json.dumps(MODELS))
    driver = Driver(info, {**AGENTS, **(agents or {})})
    driver.start(parts=COMPLETE)
    driver.run()
    driver.answer("start")
    return driver


class Refused(Exception):
    pass


class Driver:
    """One OpenCode window. ``agents`` maps a role to a function ``(call, task) -> None``: what that agent does in its conversation."""

    def __init__(self, info: Any, agents: dict[str, Callable[..., None]] | None = None, owner: str = "window-1") -> None:
        self.info, self.agents, self.owner = info, agents or {}, owner
        self.started: list[dict[str, Any]] = []
        self.secret = "s" * 64

    # ---- the bridge
    def bridge(self, operation: str, payload: dict[str, Any] | None = None, *, agent: str | None = None, session: str | None = None, source: str = "plugin") -> dict[str, Any]:
        request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(self.info.project_root), "operation": operation, "payload": payload or {},
                   "caller": {"source": source, "agent": agent, "session_id": session}}
        reply = handle_request(json.dumps(request)).model_dump()
        if not reply["ok"]:
            raise Refused(json.dumps(reply["error"]))
        return reply["data"]

    def hook(self, name: str, agent: str, session: str | None = None, **payload: Any) -> dict[str, Any]:
        return self.bridge(f"hook.{name}", {"agent": agent, **({"session_id": session} if session else {}), **payload}, agent=agent, session=session)

    # ---- the person
    def start(self, text: str = ASK, kinds: tuple[str, ...] = ("codebase",), **more: Any) -> dict[str, Any]:
        return self.bridge("research.start", {"question": text, "kinds": list(kinds), "person_messages": ["hello", text], **more}, agent="dridh/coordinator", session="ses_chat")

    def waiting(self, subject: str = "") -> dict[str, Any] | None:
        found = [d for d in self.bridge("approval.pending", {}, source="plugin")["decisions"] if d["kind"].startswith(("research.", "models.")) and subject in ("", d["subject"])]
        return found[0] if found else None

    def answer(self, value: str, words: str = "", subject: str = "") -> dict[str, Any]:
        now = self.waiting(subject)
        assert now is not None, "nothing waits"
        with contextlib.suppress(Refused):  # it is given once per process
            self.bridge("approval.secret", {"secret": self.secret}, source="plugin")
        return self.bridge("approval.record", {"form_id": str(uuid.uuid4()), "form_secret": self.secret, "kind": now["kind"], "subject": now["subject"], "revision": now["revision"],
                                               "sha256": now["sha256"], "answer": value, "reviewer": "Sam", **({"values": {"words": words}} if words else {})}, source="plugin-form")

    # ---- the agents
    def step(self) -> list[dict[str, Any]]:
        """One round: start what Dridh says, let each agent work, and say that its turn ended."""
        given = self.hook("research_next", "dridh/coordinator", owner=self.owner)["start"]
        for task in given:
            chat = f"ses_{uuid.uuid4().hex[:12]}"
            self.hook("research_began", task["agent"], chat, task=task["task"])
            self.started.append({**task, "chat": chat})
        for task in self.started[len(self.started) - len(given):]:
            self.work(task)
        return given

    def work(self, task: dict[str, Any]) -> None:
        role = self.role(task)

        def call(operation: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
            return self.bridge(f"research.{operation}", payload or {}, agent=task["agent"], session=task["chat"])

        self.hook("model", task["agent"], task["chat"], model=task["model"] or STRONG)
        for _ in range(4):  # Dridh asks an agent that stopped early to go on
            self.agents[role](call, task)
            reply = self.hook("research_ended", task["agent"], task["chat"], outcome="succeeded", totals={"tokens": 1000, "cost_usd": 0.01})
            if not reply.get("go_on"):
                return

    @staticmethod
    def role(task: dict[str, Any]) -> str:
        said = task["title"].split(": ", 1)[1]
        return {"plan": "plan", "report": "write", "review of the report": "review-report"}.get(said) or (
            "second" if said.startswith(("second", "sorting")) else "challenge" if said.startswith("what speaks") else "review" if said.startswith("review") else "investigate")

    def run(self, rounds: int = 40) -> None:
        for _ in range(rounds):
            if not self.step():
                return
        raise AssertionError("the research does not end")

    def roles(self) -> list[str]:
        return [self.role(t) for t in self.started]


def question(task: dict[str, Any]) -> str:
    """The question an Investigator or a Reviewer was started for."""
    return task["title"].split(": ")[1].removeprefix("review of ").removeprefix("second opinion on ").removeprefix("sorting the options of ").removeprefix("what speaks against ").split(",")[0]


def questions_of(task: dict[str, Any]) -> list[str]:
    """The questions a review is about: several at once, or none when it is the whole."""
    import re

    return re.findall(r"Q\d+", question(task))


# ------------------------------------------------------------------------------------------------- scripted agents

CODE_PLAN = {"title": "Can a job be delivered twice?", "sources": [{"kind": "code", "why": "the queue is here"}],
             "questions": [{"text": f"What about the {aspect}?", "aspect": aspect, "done_when": f"We know the {aspect}", "needs": [f"the {aspect}"], "serves": "send the same job twice"}
                           for aspect in ("entry", "flow", "tests", "docs", "change")],
             "assumptions": ["You want to change it", "Nothing limits the answer", "Any part of the code", "It is for the team"]}


def plan_code(call: Callable[..., Any], task: dict[str, Any]) -> None:
    call("dossier")
    call("plan", CODE_PLAN)


def look_in_code(call: Callable[..., Any], task: dict[str, Any]) -> None:
    qid = question(task)
    call("dossier", {"question": qid})
    saved = call("code", {"path": "orders/queue.py", "lines": [1, 10]})
    call("finding", {"claim": f"The retry sends the job again ({qid}).", "proves": "Duplicates come from our code", "about": "code", "classification": "VERIFIED",
                     "quotes": [{"source": saved["evidence"], "words": "return deliver(job)"}]})
    call("done", {"answer": "Yes. A retry sends the job again.", "missing": ""})


def pass_all(call: Callable[..., Any], task: dict[str, Any]) -> None:
    import re

    about, ids, seen = questions_of(task), [], call("dossier")["content"] if question(task) == "the whole" else ""
    for qid in about:
        ids += [i for i in re.findall(r"^\| (Q\d+-F\d+) \|", call("dossier", {"question": qid})["content"], re.M) if i.startswith(f"{qid}-")]
    fresh = re.search(r"so judge these: ([^.]+)\.", task["prompt"])
    first = re.search(r"\b(Q\d+)-F\d+ \|", seen)
    call("review", {"claims": [{"finding": i, "proven": True, "why": "The words say exactly this"} for i in (fresh[1].split(", ") if fresh else ids)], "concerns": [],
                    **({"against": "A check of the job before it is sent"} if about else {"against": [{"question": first[1], "what": "A check of the job before it is sent"}]} if first else {})})


def write_report(call: Callable[..., Any], task: dict[str, Any]) -> None:
    given = call("report.context")
    records: dict[str, Any] = {}
    for page in range(1, given["pages"] + 1):
        for key, value in call("report.context", {"page": page})["content"].items():
            records[key] = [*records.get(key, []), *value] if isinstance(value, list) else value
    first = {f["question"]: f["finding_id"] for f in reversed(records["findings"])}
    any_ref = next(iter(first.values()), None)
    cite = f" [{any_ref}]" if any_ref else ""
    call("report.write", {"synthesis": {
        "title": "Can a job be delivered twice?",
        "answer": {"text": f"According to our code, a retry sends the job again{cite}.", "sure": "medium", "why_sure": f"One source says it: the code{cite}."},
        "questions": [{"question": q["id"], "text": f"According to the source, the retry sends it again [{first.get(q['id'], any_ref)}]."} for q in given["questions"]
                      if q["state"] != "unable" and any_ref],
        "open_points": [{"question": q["id"], "text": "Something is still missing.", "why": "No source says it.", "who": "The team"} for q in given["questions"] if q["state"] != "proven"],
        "actions": [{"text": "Check the job's id before sending it."}],
        **({"together": {"text": f"According to all chapters, the retry is the cause{cite}."}} if len(given["kinds"]) > 1 else {}),
        "parts": {p["id"]: {"state": "not_available", "why": "Nothing more was recorded."} if p["written_by"] == "Dridh" else {"paragraphs": [f"According to our code, the retry sends it again{cite}."]}
                  for p in given["parts"] if p["required"] and (p["written_by"] == "you" or not p.get("has_data"))}}})


def good_report(call: Callable[..., Any], task: dict[str, Any]) -> None:
    call("report.read")
    call("report.review", {"understood": {"asked": "Whether a job can be sent twice", "why": "To fix or replace the queue", "found": "Yes, on a retry", "do": "Check the id"}, "concerns": []})


def sorts_all(call: Callable[..., Any], task: dict[str, Any], mark: Callable[[str], int] = lambda line: 5) -> list[str]:
    """The Reviewer when options are sorted: each line gets its mark, and the first of those that seem to fit best are taken."""
    import re

    given, seen = call("sort"), []
    while "options" in given:
        page = re.findall(r"^(\d+)\. (.*)$", given["options"], re.M)
        seen += [line for _, line in page]
        given = call("sort", {"marks": {n: mark(line) for n, line in page}})
    if "seem_to_fit_best" in given:
        many = int(re.search(r"choose the (\d+)", given["next"])[1])
        assert call("sort", {"best": [int(n) for n in re.findall(r"^(\d+)\.", given["seem_to_fit_best"], re.M)][:many]})["done"] is True
    return seen


def second_opinion(call: Callable[..., Any], task: dict[str, Any]) -> None:
    import re

    if "sorting the options" in task["title"]:
        sorts_all(call, task)
        return

    call("second", {"answers": [{"finding": i, "probability": 0.95} for i in dict.fromkeys(re.findall(r"^(Q\d+-F\d+):", task["prompt"], re.M))]})


def nothing_against(call: Callable[..., Any], task: dict[str, Any]) -> None:
    call("note", {"kind": "dead_end", "text": "No check of the job in the callers"})
    call("done", {"answer": "Yes. A retry sends the job again."})


AGENTS: dict[str, Callable[..., None]] = {"plan": plan_code, "investigate": look_in_code, "challenge": nothing_against, "review": pass_all, "second": second_opinion, "write": write_report, "review-report": good_report}
