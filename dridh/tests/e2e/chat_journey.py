#!/usr/bin/env python3
"""The "Dridh in the chat" journey, against a real OpenCode 2.6 server with Dridh installed.

What is real: the OpenCode server and its HTTP API (what the desktop app, the web app and the phone app call), the Dridh
plugin it loads, the bridge, the workspace and its database. Only the model is scripted (stub_provider.py): the
Coordinator's turn is one tool call, which registers the session with Dridh, as any Coordinator turn does. The workspace is
seeded with Dridh's own research code on a generic project ("Which job queue libraries suit a small Python service?").

Each step drives one state through the API, as a person's client would, and checks what Dridh recorded:

  1. plan waiting      a form with the person's name filled in; one choice plus Submit starts the research
  2. outdated form     the plan changes after the form was posted: the old form is refused and a fresh one is posted
  3. dossier in review a form with a reason field for Reject / Request changes; approve is recorded
  4. reject            Reject without a reason is refused by the server's own form check; with one it is recorded
  5. second session    another session gets no duplicate form (one form per decision)
  6. guards            an agent cannot answer a form, a replayed form id is refused, every decision is recorded with the person,
                       the revision, the hash and the channel

`--on-step COMMAND` runs COMMAND after each step with JOURNEY_STEP, JOURNEY_SESSION, JOURNEY_BASE_URL and JOURNEY_AUTH_TOKEN in its
environment: the phone-size screenshots reuse the journey this way. `--hold SECONDS` keeps the server up after the last step.

Usage: chat_journey.py --opencode BIN --dridh BIN --out DIR [--on-step COMMAND] [--hold SECONDS]
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
STUB = HERE / "stub_provider.py"
PASSWORD = "".join(secrets.choice("abcdef0123456789") for _ in range(24))  # made for this run
ACTOR = "agent:dridh/researcher"
PROMPT_TIMEOUT = 240

steps: list[dict[str, object]] = []


class Failed(Exception):
    pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until(predicate, timeout: float, every: float = 0.5):  # type: ignore[no-untyped-def]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found = predicate()
        if found:
            return found
        time.sleep(every)
    return predicate()


class Server:
    """An OpenCode server with its HTTP API, as a client (the phone app, the web app) calls it."""

    def __init__(self, base: str, project: Path) -> None:
        self.base, self.project = base, project

    def call(self, method: str, path: str, body: object | None = None, *, expect: tuple[int, ...] = (200, 201, 204)) -> tuple[int, object]:
        headers = {"Authorization": "Basic " + base64.b64encode(f"opencode:{PASSWORD}".encode()).decode(),
                   "x-opencode-directory": str(self.project), "content-type": "application/json"}
        request = urllib.request.Request(self.base + path, method=method, headers=headers,
                                         data=None if body is None else json.dumps(body).encode())
        try:
            with urllib.request.urlopen(request, timeout=60) as reply:  # noqa: S310 - the local server
                raw, status = reply.read(), reply.status
        except urllib.error.HTTPError as error:
            raw, status = error.read(), error.code
        data: object = json.loads(raw) if raw else None
        if expect and status not in expect:
            raise Failed(f"{method} {path} answered {status}: {str(data)[:300]}")
        return status, data

    def forms(self, session: str) -> list[dict]:
        _, data = self.call("GET", f"/api/session/{session}/form")
        return list((data or {}).get("data") or [])  # type: ignore[union-attr]

    def form(self, session: str, form_id: str) -> dict:
        _, data = self.call("GET", f"/api/session/{session}/form/{form_id}")
        return dict((data or {}).get("data") or {})  # type: ignore[union-attr]

    def reply(self, session: str, form_id: str, answer: dict, *, expect: tuple[int, ...] = (204,)) -> tuple[int, object]:
        return self.call("POST", f"/api/session/{session}/form/{form_id}/reply", {"answer": answer}, expect=expect)


def run(args: list[str], *, env: dict[str, str], cwd: Path | None = None, timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run(args, env=env, cwd=str(cwd) if cwd else None, capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Journey", "-c", "user.email=journey@example.invalid", *args],  # noqa: S603
                   check=True, capture_output=True)


def seed_project(project: Path, env: dict[str, str]) -> None:
    """A generic project, a Dridh workspace, and a research session whose brief waits for the person."""
    (project / "app").mkdir(parents=True)
    (project / "app" / "jobs.py").write_text('"""A tiny job runner."""\n\n\ndef enqueue(queue, job):\n    queue.append(job)\n    return len(queue)\n')
    git(project, "init", "-q", "-b", "main")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "A tiny job runner")
    code = run([sys.executable, "-m", "dridh", "init", "--mode", "existing", "--json", "--project", str(project)], env=env)
    if code.returncode != 0:
        raise Failed(f"dridh init failed: {code.stderr[-400:]}")


BRIEF = {"title": "Job queues for a small service", "restated": "Which job queue libraries suit a small Python service?",
         "questions": ["Which libraries are maintained?", "Which fit Python and AWS?"],
         "scope": {"in": ["app"], "out": ["mobile"]}, "sources": [{"kind": "web", "why": "the libraries' own docs"}],
         "deliverables": ["a shortlist with reasons"], "method": "Read the docs and compare.",
         # the options, criteria and suggested weights are proposed with the brief: one decision, not two
         "comparison": {
             "options": [{"id": "library-a", "label": "Library A", "kind": "buy"}, {"id": "library-b", "label": "Library B", "kind": "buy"},
                         {"id": "build", "label": "Build in house", "kind": "build"}],
             "criteria": [
                 {"id": "maintenance", "label": "Maintenance", "kind": "categorical", "direction": "higher",
                  "mapping": {"active": "1", "slow": "0.5", "stale": "0"}, "definition": "How actively it is maintained",
                  "evidence": "release history"},
                 {"id": "fit", "label": "Fit", "kind": "categorical", "direction": "higher",
                  "mapping": {"native": "1", "adapter": "0.5", "none": "0"}, "definition": "Fit with Python and AWS",
                  "evidence": "product documentation"},
                 {"id": "latency", "label": "Latency", "kind": "numeric", "direction": "lower", "unit": "s",
                  "definition": "Scheduling latency", "evidence": "documentation"}],
             "weights": {"maintenance": "50", "fit": "30", "latency": "20"}}}
QUESTION = "Which job queue libraries suit a small Python service?"


def seed_plan(project: Path) -> None:
    """A research session whose brief waits for the person: made with Dridh's own research code, as the Coordinator's and
    the Researcher's calls make it."""
    from dridh.research import brief, sessions
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question=QUESTION, mode="technology", actor="agent:dridh/coordinator")
        brief.record(connection, info, "RS-001", BRIEF, ACTOR)


def stub_entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def database(project: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(project / ".opencode" / "dridh" / "state" / "dridh.sqlite")
    connection.row_factory = sqlite3.Row
    return connection


def seed_second_plan(project: Path) -> None:
    """A second research session with a brief waiting (revision 1)."""
    from dridh.research import brief, sessions
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sessions.start(connection, info, question="Which job queue libraries run on a small AWS budget?", mode="technology",
                       actor="agent:dridh/coordinator", new=True)
        brief.record(connection, info, "RS-002", {**BRIEF, "title": "Queues on a small AWS budget"}, ACTOR)


def seed_plan_for(project: Path, question: str) -> str:
    """Another research session whose brief, with its comparison, waits for the person."""
    from dridh.research import brief, sessions
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        sid = sessions.start(connection, info, question=question, mode="technology", actor="agent:dridh/coordinator", new=True)["session_id"]
        brief.record(connection, info, sid, {**BRIEF, "title": "Queues, with equal weights", "restated": question}, ACTOR)
    return sid


def change_plan(project: Path, session: str) -> None:
    """The plan changes after its form was posted: a new revision of the brief."""
    from dridh.research import brief
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        brief.record(connection, info, session, {**BRIEF, "title": "Queues on a small AWS budget, narrowed",
                                                   "questions": ["Which libraries run on AWS Lambda?"]}, ACTOR)


def seed_budget_pause(project: Path) -> str:
    """A session that reached its token limit and paused (Dridh measured it: the next call pauses it)."""
    from dridh.research import sessions
    from dridh.state.store import RecordedRefusal, StateStore
    from dridh.workspace.layout import open_workspace

    os.environ["DRIDH_RESEARCH_BRIEF"] = "auto"  # opened without a brief to agree: this state is about the limit
    try:
        info = open_workspace(project)
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            sid = sessions.start(connection, info, question="Which job queues have a hosted free tier?", mode="technology",
                                 actor="agent:dridh/coordinator", new=True)["session_id"]
            limit = json.loads(sessions.get(connection, sid)["budget_json"])["max_total_tokens"]
            sessions.record_usage(connection, sid, "tokens", limit)
            try:
                sessions.require_open(connection, sid, ACTOR)
            except RecordedRefusal:
                pass
        return sid
    finally:
        os.environ["DRIDH_RESEARCH_BRIEF"] = "wait"


def seed_dossier(project: Path, question: str) -> str:
    """A session whose dossier waits for the person's decision: one verified finding from the project's own code, written up
    with Dridh's research code, as the Researcher's calls write it."""
    from dridh.research import dossier, evidence, findings, sessions
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    os.environ["DRIDH_RESEARCH_BRIEF"] = "auto"
    try:
        info = open_workspace(project)
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            sid = sessions.start(connection, info, question=question, mode="codebase", actor="agent:dridh/coordinator",
                                 new=True)["session_id"]
            sessions.record_plan(connection, sid, {"questions": [question], "method": "read the code"}, ACTOR)
            ref = evidence.capture_code(connection, info, session_id=sid, repository=project.name, root=project,
                                        path="app/jobs.py", lines=(4, 6), actor=ACTOR)
            findings.record_finding(connection, info, session_id=sid, claim="enqueue() appends the job and returns the queue length.",
                                    classification="VERIFIED", evidence=[f"{ref['evidence_id']}.1"], question=question, actor=ACTOR)
            dossier.generate(connection, info, session_id=sid, actor=ACTOR, sections={
                "brief": question, "method": "Read the runner's code at HEAD.", "analysis": "enqueue() keeps jobs in a plain list.",
                "conclusions": ["It is a minimal in-memory queue."], "code_locations": ["app/jobs.py"]})
        return sid
    finally:
        os.environ["DRIDH_RESEARCH_BRIEF"] = "wait"


def messages(server: Server, session: str) -> list[str]:
    _, data = server.call("GET", f"/api/session/{session}/message")
    found = json.dumps(data)
    return [found]


def open_coordinator(server: Server, title: str, calls: list[dict] | None = None) -> str:
    """A session on the Coordinator whose one scripted turn calls Dridh's bridge, which registers the session with Dridh, as
    any Coordinator turn does; when the turn ends Dridh posts the forms of what waits."""
    _, made = server.call("POST", "/api/session", {"title": title})
    session = str((made or {}).get("data", {}).get("id"))  # type: ignore[union-attr]
    server.call("POST", f"/api/session/{session}/agent", {"agent": "dridh/coordinator"})
    route = {"calls": calls or [{"tool": "bridge", "operation": "runtime.ping", "payload": {}}], "reply": "ready"}
    server.call("POST", f"/api/session/{session}/prompt", {"text": "ROUTE:" + json.dumps(route)})
    return session


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--opencode", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--on-step", default="")
    parser.add_argument("--hold", type=float, default=0)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    opencode, dridh = Path(args.opencode).resolve(), Path(args.dridh).resolve()

    work = Path(tempfile.mkdtemp(prefix="dridh-journey-"))
    home, config, project = work / "home", work / "config", work / "orders"
    for folder in (home, config, project):
        folder.mkdir(parents=True)
    stub_port, server_port = free_port(), free_port()
    control, stub_log = work / "control.json", out / "stub-provider.jsonl"
    control.write_text("{}")
    keep = ("PATH", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "CURL_CA_BUNDLE")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_CONFIG_DIR=str(config),
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=PASSWORD,
               DRIDH_SEARXNG="off", DRIDH_RESEARCH_BRIEF="wait", DRIDH_BIN=str(dridh), NO_COLOR="1", LANG="C.UTF-8",
               DRIDH_PUSH_LOG=str(out / "push.jsonl"), DRIDH_REPORT_POLL_MS="2000")
    env["PATH"] = f"{dridh.parent}:{env.get('PATH', '')}"
    processes: list[subprocess.Popen] = []
    code = 1

    def step(name: str, ok: bool, detail: object = "", session: str = "") -> None:
        steps.append({"step": name, "passed": bool(ok), "detail": str(detail)})
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
        if args.on_step and ok:
            hook = {**os.environ, "JOURNEY_STEP": name, "JOURNEY_SESSION": session, "JOURNEY_BASE_URL": f"http://127.0.0.1:{server_port}",
                    "JOURNEY_AUTH_TOKEN": base64.b64encode(f"opencode:{PASSWORD}".encode()).decode(),
                    "JOURNEY_PROJECT": str(project), "JOURNEY_OUT": str(out)}
            hooked = subprocess.run(args.on_step, shell=True, env=hook, check=False, timeout=900)  # noqa: S602 - the caller's own command
            if hooked.returncode != 0:
                steps.append({"step": f"{name}/on-step", "passed": False, "detail": f"exit {hooked.returncode}"})
                print(f"FAIL {name}/on-step the command run after the step exited {hooked.returncode}", flush=True)
                raise Failed(f"{name}/on-step")
        if not ok:
            raise Failed(name)

    try:
        seed_project(project, env)
        os.environ.update({k: env[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "DRIDH_RESEARCH_BRIEF")})
        seed_plan(project)
        installed = run([str(dridh), "install", "--config-dir", str(config)], env=env)
        if installed.returncode != 0:
            raise Failed(f"dridh install failed: {installed.stdout[-300:]} {installed.stderr[-300:]}")
        document = json.loads(next(config.glob("opencode.json*")).read_text())
        document.update({"model": "dridhtest/scripted", "providers": {"dridhtest": {
            "name": "Journey stub (the model boundary only)", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
            "models": {"scripted": {"name": "Scripted"}}}}})
        next(config.glob("opencode.json*")).write_text(json.dumps(document, indent=2))

        processes.append(subprocess.Popen([sys.executable, str(STUB), str(stub_port), str(stub_log), str(control)],  # noqa: S603
                                          stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        if not wait_until(lambda: socket.socket().connect_ex(("127.0.0.1", stub_port)) == 0, 20):
            raise Failed("the stub provider did not start")
        server_log = (out / "server.log").open("w")
        processes.append(subprocess.Popen([str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(server_port)],  # noqa: S603
                                          env=env, cwd=str(project), stdout=server_log, stderr=subprocess.STDOUT))
        server = Server(f"http://127.0.0.1:{server_port}", project)
        if not wait_until(lambda: socket.socket().connect_ex(("127.0.0.1", server_port)) == 0, 60):
            raise Failed("the OpenCode server did not start")
        step("0-server-up", True, f"OpenCode server on :{server_port} with Dridh installed")

        # Dridh's tools exist once the server has loaded the plugin and the plugin has started (it gives its bridge its secret):
        # wait for both, then start; nothing is retried.
        secret_files = home / ".local/state/dridh/form-secrets"

        def plugin_loaded() -> bool:
            status, listed = server.call("GET", "/api/plugin", expect=())  # 503 service_starting until the server is up
            if status != 200:
                return False
            return "dridh" in json.dumps(listed).lower() and secret_files.is_dir() and any(secret_files.iterdir())

        step("0a-plugin-ready", bool(wait_until(plugin_loaded, 90)), "the server loaded Dridh's plugin, and it started")

        # 1 · the plan is waiting: a form, with the name asked once; one choice plus Submit starts the research
        session = open_coordinator(server, "Research")
        posted = wait_until(lambda: server.forms(session), PROMPT_TIMEOUT)
        step("1-plan-form-posted", bool(posted), f"forms in the session: {[f.get('title') for f in posted or []]}", session)
        plan = server.form(session, posted[0]["id"])
        fields = {f["key"]: f for f in plan["fields"]}
        step("1a-plan-form-shape", fields["answer"]["type"] == "string" and len(fields["answer"]["options"]) > 1
             and fields["name"].get("required") is True and "when" not in fields["name"] and list(fields) == ["answer", "name"],
             f"fields {list(fields)}; the name is asked the first time", session)
        said = fields["answer"].get("description", "")
        step("1a2-plan-says-what-is-approved", all(part in said for part in ("Which job queue libraries suit a small Python service?",
             "Which libraries are maintained?", "In scope: app", "Out of scope: mobile", "Budget:",
             "Compares: Library A, Library B, Build in house", "Weights (suggested): Maintenance 50, Fit 30, Latency 20"))
             and [o["value"] for o in fields["answer"]["options"]][:2] == ["show-plan", "start"] and fields["answer"]["options"][-1]["value"] == "cancel",
             "the form shows the question, sub-questions, scope in and out, comparison and budget; Enter alone only shows the whole plan", session)
        server.reply(session, plan["id"], {"answer": "start", "name": "Rohit Roy"})
        agreed = wait_until(lambda: database(project).execute(
            "SELECT 1 FROM approval_form_use WHERE form_id=?", (plan["id"],)).fetchone(), 60)
        step("1b-plan-recorded", bool(agreed), "the answer was recorded once, under the name typed", session)
        confirmed = database(project).execute("SELECT confirmed_by, comparison_sha256 FROM research_confirmation WHERE session_id='RS-001'").fetchone()
        step("1b2-one-decision-confirms-the-comparison", confirmed is not None and confirmed[0] == "human:Rohit Roy",
             "agreeing the plan also confirmed the comparison shown with it: one stop, not two", session)
        wake = wait_until(lambda: "you answered" in messages(server, session)[0], 60)
        step("1c-wake-line", bool(wake), 'Dridh says in the chat: you answered "Start research with this plan" ... continuing', session)

        # 1d · /dridh-status: a read-only card in the chat where it is typed, from Dridh's own records
        def card(chat: str, command: str, kind: str) -> dict | None:
            server.call("POST", f"/api/session/{chat}/command", {"name": command, "text": ""}, expect=())
            found = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == kind], 60)
            return server.form(chat, found[0]["id"]) if found else None

        status_card = card(session, "dridh-status", "card.status")
        text = (status_card or {}).get("fields", [{}])[0].get("description", "")
        step("1d-status-card", bool(status_card) and "Research sessions: 1" in text and "Waiting for you: 0" in text,
             f"/dridh-status shows: {text[:90]!r}", session)
        if status_card:
            server.reply(session, status_card["id"], {"answer": "ok"})

        # 1e · /dridh-research and /dridh-docs: the phone's other two cards
        research_card = card(session, "dridh-research", "card.research")
        text = (research_card or {}).get("fields", [{}])[0].get("description", "")
        step("1e-research-card", bool(research_card) and "RS-001" in text and "Research (" in text,
             f"/dridh-research lists the sessions: {text[:80]!r}", session)
        if research_card:
            server.reply(session, research_card["id"], {"answer": "ok"})
        docs_card = card(session, "dridh-docs", "card.docs")
        text = (docs_card or {}).get("fields", [{}])[0].get("description", "")
        step("1f-docs-card", bool(docs_card) and "Documents (" in text, f"/dridh-docs lists the documents: {text[:80]!r}", session)
        if docs_card:
            server.reply(session, docs_card["id"], {"answer": "ok"})

        # 1g · the evaluator's key, on OpenCode's own key screen (the integration Dridh registers); never a chat form
        fake_key = "sk-" + secrets.token_hex(14)  # made for this run, against no real service
        _, integration = server.call("GET", "/api/integration/dridh-jev")
        methods = (integration or {}).get("data", {}).get("methods", [])  # type: ignore[union-attr]
        server.call("POST", "/api/integration/dridh-jev/connect/key", {"key": fake_key})
        key_card = wait_until(lambda: [f for f in server.forms(session) if f["metadata"].get("kind") == "card.jev-key"], 60)
        saved = (home / ".config/dridh/dridh.yaml")
        shown = json.dumps([server.form(session, f["id"]) for f in key_card or []])
        step("1g-jev-key-on-opencodes-screen", {"type": "key"} in [{"type": m["type"]} for m in methods] and bool(key_card)
             and "(not shown)" in shown and "- opencode" in shown and fake_key not in shown  # and the check's answer and saved.exists() and fake_key in saved.read_text()
             and (saved.stat().st_mode & 0o077) == 0,
             "OpenCode's key screen holds the key; Dridh saved it for the person only, checked it, and posted a card without it"
             + f" [methods {methods}; card {bool(key_card)}; saved file {saved.exists()}]", session)
        if key_card:
            server.reply(session, key_card[0]["id"], {"answer": "ok"})

        # 2 · an outdated form: the plan changes after the form was posted; the old form is refused and a fresh card is posted.
        # Dridh posts each decision's form once, to the session where the work started, else the latest Coordinator session.
        seed_second_plan(project)
        other = open_coordinator(server, "Second turn")  # a turn ends: Dridh posts what waits
        chats = [session, other]

        def turn(title: str) -> str:
            """Another Coordinator turn ends (a new chat): Dridh posts what waits, in the session where its work started."""
            chat = open_coordinator(server, title)
            chats.append(chat)
            return chat

        def waiting(subject: str, *, not_ids: tuple[str, ...] = ()) -> list[tuple[str, dict]]:
            return [(chat, f) for chat in chats for f in server.forms(chat)
                    if f["metadata"].get("subject") == subject and f["id"] not in not_ids and "followup" not in f["metadata"]]

        def followup(chat: str, subject: str, kind: str) -> dict | None:
            """The short form that asks for what only some answers need: a reason, a limit, a new name."""
            found = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("subject") == subject
                                        and f["metadata"].get("followup") == kind], 60)
            return server.form(chat, found[0]["id"]) if found else None

        second = wait_until(lambda: waiting("RS-002"), PROMPT_TIMEOUT)
        step("2-second-plan-form", bool(second), "a form for the second plan", session)
        stale_chat, stale = second[0]
        again = {f["key"]: f for f in server.form(stale_chat, stale["id"])["fields"]}
        step("2-name-remembered", list(again) == ["answer"] and again["answer"].get("description", "").endswith("Deciding as Rohit Roy.")
             and again["answer"]["options"][-1]["value"] == "change-name",
             "the name typed once is not a page: the form says 'Deciding as Rohit Roy.' and offers Change my name", stale_chat)
        change_plan(project, "RS-002")
        server.reply(stale_chat, stale["id"], {"answer": "start"})
        note = "Your answer wasn't recorded: it changed."
        fresh_first = wait_until(lambda: waiting("RS-002", not_ids=(stale["id"],)), 60)
        said = server.form(fresh_first[0][0], fresh_first[0][1]["id"])["fields"][0].get("description", "") if fresh_first else ""
        row = database(project).execute("SELECT 1 FROM approval_form_use WHERE form_id=?", (stale["id"],)).fetchone()
        step("2a-outdated-refused", bool(fresh_first) and said.startswith(note) and row is None
             and "did not record" not in messages(server, stale_chat)[0],
             "nothing was recorded; the fresh card says so at the top, and no message was posted to the chat", fresh_first[0][0] if fresh_first else stale_chat)

        def why() -> str:
            from dridh.approvals import pending as approvals
            from dridh.workspace.layout import open_workspace

            now = [(d["subject"], d["revision"], d["sha256"][:8]) for d in approvals.pending(open_workspace(project))["decisions"]]
            return f"pending {now}; forms {[(c[-4:], f['metadata'].get('subject'), f['metadata'].get('revision')) for c in chats for f in server.forms(c)]}"

        fresh = wait_until(lambda: waiting("RS-002", not_ids=(stale["id"],)), 60)
        step("2b-fresh-card", bool(fresh) and fresh[0][1]["metadata"]["revision"] != stale["metadata"]["revision"],
             "a fresh form for the new revision" if fresh else why(), fresh[0][0] if fresh else session)

        # 3 · research paused at its limit: the form asks for the new limit (only when raising it); raise and continue
        budget = seed_budget_pause(project)
        turn("A turn ends")
        raise_form = wait_until(lambda: waiting(budget), PROMPT_TIMEOUT)
        step("3-budget-form", bool(raise_form), f"a form for {budget}, paused at its limit", raise_form[0][0] if raise_form else session)
        budget_chat, raise_it = raise_form[0]
        step("3a-decision-form-is-the-choice-alone", [f["key"] for f in server.form(budget_chat, raise_it["id"])["fields"]] == ["answer"],
             "the form is the choice and Send: the limit is not one of its pages", budget_chat)
        said = server.form(budget_chat, raise_it["id"])["fields"][0].get("description", "")
        step("3a1-paused-card-says-which-limit", "Tokens: 4,000,000 of 4,000,000" in said and "Progress:" in said,
             f"the form shows the limit, used of allowed, and progress: {said[:120]!r}", budget_chat)
        step("3a1b-one-click-raises-it", [o["value"] for o in server.form(budget_chat, raise_it["id"])["fields"][0]["options"]][:3] == ["no", "raise-to", "raise"],
             "one choice raises the limit and continues at once; another limit can be typed; Enter alone changes nothing", budget_chat)
        server.reply(budget_chat, raise_it["id"], {"answer": "raise"})
        limit_form = followup(budget_chat, budget, "limit")
        step("3a2-limit-asked-after-raising", bool(limit_form) and limit_form["fields"][0]["type"] == "integer",
             "raising it asks for the new limit in a short form of its own", budget_chat)
        low = limit_form["fields"][0]
        status, refusal = server.reply(budget_chat, limit_form["id"], {"limit": 4_000_000}, expect=())
        step("3a3-limit-must-be-higher", "now 4,000,000" in low["title"] and low.get("default") is None and status == 400,
             f"the form shows the current limit and suggests 8,000,000; 4,000,000 is refused ({status})", budget_chat)
        server.reply(budget_chat, limit_form["id"], {"limit": 8_000_000})
        raised = wait_until(lambda: json.loads(database(project).execute(
            "SELECT budget_json FROM research_session WHERE id=?", (budget,)).fetchone()[0])["max_total_tokens"] == 8_000_000, 60)
        state = database(project).execute("SELECT state FROM research_session WHERE id=?", (budget,)).fetchone()[0]
        row3 = database(project).execute("SELECT state, pause_reason, pause_detail FROM research_session WHERE id=?", (budget,)).fetchone()
        step("3b-raised-and-continued", bool(raised) and state == "OPEN", f"the limit is 8,000,000 and {budget} is {state} ({tuple(row3)}; forms {[(f['metadata'].get('subject'), f['fields'][0].get('description', '')[:90]) for c in chats for f in [server.form(c, g['id']) for g in server.forms(c)]]}; used {[tuple(r) for r in database(project).execute('SELECT kind, subject, answer FROM approval_form_use').fetchall()]})", session)

        # 4 · a dossier in review: approve; a reason field exists, shown only for Reject and Request changes
        approve_sid = seed_dossier(project, "Does enqueue() keep jobs in memory?")
        from report_fixture import report_synthesis  # beside this script

        control.write_text(json.dumps({"report_synthesis": {approve_sid: report_synthesis(project, approve_sid)},
                                       "report_delay": 45 if args.on_step else 0}))  # time to photograph the form before the report exists
        turn("A turn ends")
        approve_form = wait_until(lambda: waiting(approve_sid), PROMPT_TIMEOUT)
        step("4-dossier-form", bool(approve_form), f"a form for {approve_sid}, whose dossier is in review", approve_form[0][0] if approve_form else session)
        approve_chat, approval = approve_form[0]
        fields = server.form(approve_chat, approval["id"])["fields"]
        step("4a0-no-approve-before-the-report", [o["value"] for o in fields[0]["options"]]
             == ["write-report", "next-section", "show-sources", "request-changes", "reject", "show-all", "change-name"]
             and "Readable report: not ready yet" in fields[0]["description"],
             "Dridh started the Report Writer; the form offers 'Write the readable report', not Approve", approve_chat)
        # the Report Writer runs (a session of its own); when its report exists the form is replaced by one with Approve
        ready = wait_until(lambda: waiting(approve_sid, not_ids=(approval["id"],)), PROMPT_TIMEOUT)
        written = database(project).execute("SELECT relative_path FROM research_report WHERE session_id=?", (approve_sid,)).fetchone()
        step("4a1-report-written-before-the-decision", bool(ready) and written is not None and (project / written[0]).is_file(),
             f"the Report Writer wrote {written[0] if written else None}; the decision is posted again", approve_chat)
        reads = [e for e in stub_entries(stub_log) if e.get("role") == "dridh/reporter" and e.get("action") == "tool_calls"]
        step("4a2-the-report-writer-read-every-page", len(reads) >= 3,
             f"the Report Writer read the table of contents, every page, then wrote ({len(reads)} calls)", approve_chat)
        approve_chat, approval = ready[0]
        fields = server.form(approve_chat, approval["id"])["fields"]
        step("4a-decision-form-is-the-choice-alone", [f["key"] for f in fields] == ["answer"]
             and [o["value"] for o in fields[0]["options"]] == ["read-report", "approve", "next-section", "show-sources", "request-changes", "reject", "show-all", "change-name"]
             and "Answer:" in fields[0]["description"] and "Readable report: written" in fields[0]["description"],
             "the answer; Read the report first, so a stray Enter approves nothing; then Approve, Show next section, Show sources, Request changes, Reject, Show all of it, Change my name", approve_chat)

        def reopen(kind: str, label: str, answer: str) -> dict:
            """Answer with a show: a card appears, then the same decision is posted again (a new form of the same revision)."""
            nonlocal approval, approve_chat
            server.reply(approve_chat, approval["id"], {"answer": answer})
            shown = wait_until(lambda: [f for f in server.forms(approve_chat) if f["metadata"].get("kind") == kind], 60)
            card_form = server.form(approve_chat, shown[0]["id"]) if shown else {}
            # the app shows one form at a time: while the card is open the decision is not posted again
            hidden = not [f for f in waiting(approve_sid, not_ids=(approval["id"],))]
            step(label, bool(shown) and hidden, f"{answer} showed a card; the decision is posted again once it is read", approve_chat)
            if shown:
                server.reply(approve_chat, shown[0]["id"], {"answer": "ok"})
            fresh_decision = wait_until(lambda: waiting(approve_sid, not_ids=(approval["id"],)), 60)
            if not fresh_decision:
                raise Failed(f"{label}: the decision was not posted again")
            approve_chat, approval = fresh_decision[0]  # the form may be posted to another chat of the project
            return card_form

        # the readable report: its parts to choose from, one at a time, then the decision again
        server.reply(approve_chat, approval["id"], {"answer": "read-report"})
        parts = wait_until(lambda: [f for f in server.forms(approve_chat) if f["metadata"].get("kind") == "menu.report"], 60)
        listed = {o["label"]: o["value"] for o in server.form(approve_chat, parts[0]["id"])["fields"][0]["options"]} if parts else {}
        asked = server.form(approve_chat, parts[0]["id"])["fields"][0]["description"] if parts else ""
        step("4b1-report-parts", "which part?" in asked and "The answer" in listed and "Back to the decision" in listed and "Sources" not in listed, f"{list(listed)}", approve_chat)
        server.reply(approve_chat, parts[0]["id"], {"answer": listed["The answer"]})
        read = wait_until(lambda: [f for f in server.forms(approve_chat) if f["metadata"].get("kind") == "card.report-text"], 60)
        text = server.form(approve_chat, read[0]["id"])["fields"][0]["description"] if read else ""
        step("4b2-report-text", "The answer" in text and "[^" not in text and "|" not in text, "a part of the report as plain text, without citation marks", approve_chat)
        server.reply(approve_chat, read[0]["id"], {"answer": "ok"})
        parts = wait_until(lambda: [f for f in server.forms(approve_chat) if f["metadata"].get("kind") == "menu.report"], 60)
        server.reply(approve_chat, parts[0]["id"], {"answer": "back"})
        again = wait_until(lambda: waiting(approve_sid, not_ids=(approval["id"],)), 60)
        step("4b3-back-to-the-decision", bool(again), "the decision is posted again; reading decided nothing", approve_chat)
        approve_chat, approval = again[0]
        section = reopen("card.dossier-section", "4c-next-section-card", "next-section")
        step("4c2-section-text", "(1 of" in section["fields"][0]["description"] and "The question" in section["fields"][0]["description"],
             "the first section, with its place in the dossier", approve_chat)
        sources = reopen("card.dossier-sources", "4d-sources-card", "show-sources")
        step("4d2-sources-text", "app/jobs.py" in sources["fields"][0]["description"], "the sources the findings rest on", approve_chat)
        # the rest of the summary, which would push the choices off a terminal's screen, is read page by page
        server.reply(approve_chat, approval["id"], {"answer": "show-all"})
        pages, seen, choices = [], set(), ["next"]
        while "next" in choices:
            cards = wait_until(lambda: [f for f in server.forms(approve_chat) if f["metadata"].get("kind") == "card.detail" and f["id"] not in seen], 60)
            if not cards:
                break
            seen.add(cards[0]["id"])
            page = server.form(approve_chat, cards[0]["id"])["fields"][0]
            pages.append(page["description"])
            choices = [o["value"] for o in page["options"]]
            server.reply(approve_chat, cards[0]["id"], {"answer": choices[0]})
        whole = "\n".join(pages)
        fresh_decision = wait_until(lambda: waiting(approve_sid, not_ids=(approval["id"],)), 60)
        step("4e-all-of-it-page-by-page", len(pages) > 1 and bool(fresh_decision)
             and all(part in whole for part in ("Answer:", "Top findings:", "(F-001; EV-001)", "Revision 1", "question answered")),
             f"{len(pages)} pages, then the decision again", approve_chat)
        approve_chat, approval = fresh_decision[0]
        server.reply(approve_chat, approval["id"], {"answer": "approve"})
        approved = wait_until(lambda: database(project).execute(
            "SELECT 1 FROM approval_form_use WHERE form_id=?", (approval["id"],)).fetchone(), 60)
        said = [m for m in __import__("re").findall(r"Dridh did not record that: ([^\"]{0,300})", messages(server, approve_chat)[0])]
        step("4b-dossier-approved", bool(approved), "approved under the name typed" if approved else f"refused: {said[-1:] }", session)

        # 5 · Reject needs its reason: the server's own form check refuses the reply without one
        reject_sid = seed_dossier(project, "Does enqueue() return the job it was given?")
        turn("A turn ends")
        reject_form = wait_until(lambda: waiting(reject_sid), PROMPT_TIMEOUT)
        reject_chat, rejection = reject_form[0]
        server.reply(reject_chat, rejection["id"], {"answer": "reject"})
        reason_form = followup(reject_chat, reject_sid, "reason")
        step("5-reject-asks-for-its-reason", bool(reason_form) and not database(project).execute("SELECT 1 FROM human_decision").fetchall()[1:],
             "choosing Reject asks for the reason in a short form of its own; nothing is recorded yet", reject_chat)
        status, refusal = server.reply(reject_chat, reason_form["id"], {}, expect=())
        step("5-reject-needs-a-reason", status >= 400 and "reason" in json.dumps(refusal),
             f"the server answered {status} without a reason: {json.dumps(refusal)[:100]}", reject_chat)
        server.reply(reject_chat, reason_form["id"], {"reason": "The conclusion is thinner than the question."})
        rejected = wait_until(lambda: database(project).execute(
            "SELECT 1 FROM approval_form_use WHERE form_id=?", (reason_form["id"],)).fetchone(), 60)
        reasoned = database(project).execute("SELECT reason FROM human_decision WHERE decision='REJECTED'").fetchone()
        step("5a-rejected-with-its-reason", bool(rejected) and reasoned is not None and "thinner" in reasoned[0],
             "rejected, and the reason was recorded", session)

        # 5b · Change my name: no decision, the name is kept, and the same decision is posted again saying who is deciding
        before = database(project).execute("SELECT count(*) FROM human_decision").fetchone()[0]
        rename = wait_until(lambda: waiting("RS-002"), 60)
        server.reply(rename[0][0], rename[0][1]["id"], {"answer": "change-name"})
        name_form = followup(rename[0][0], "RS-002", "name")
        server.reply(rename[0][0], name_form["id"], {"name": "R. Roy"})
        renamed = wait_until(lambda: waiting("RS-002", not_ids=(rename[0][1]["id"],)), 60)
        said = server.form(renamed[0][0], renamed[0][1]["id"])["fields"][0].get("description") if renamed else None
        step("5b-change-my-name", bool(renamed) and str(said).endswith("Deciding as R. Roy.")
             and database(project).execute("SELECT count(*) FROM human_decision").fetchone()[0] == before,
             f"no decision recorded; the next form says: {said} | forms: " + str([
                 (c[-4:], f["id"][-4:], f["metadata"].get("subject"), f["metadata"].get("followup"))
                 for c in chats for f in server.forms(c)]) + f" | first {rename[0][1]['id'][-4:]}", renamed[0][0] if renamed else rename[0][0])

        # 5c · an agent cannot answer a form: the Coordinator's own call to approval.record is refused, and nothing is recorded
        attempt = {"kind": "research.plan", "subject": "RS-002", "answer": "start", "reviewer": "Mallory", "form_id": "frm_by_an_agent"}
        turn_chat = open_coordinator(server, "An agent answers", [{"tool": "bridge", "operation": "approval.record", "payload": attempt}])
        chats.append(turn_chat)
        # the tool offers no such operation: OpenCode refuses the call before it reaches Dridh, and the agent is told so
        refused = wait_until(lambda: any('Invalid arguments for tool "dridh_bridge"' in str(result) and "operation" in str(result)
                                         for e in stub_entries(stub_log) for result in e.get("results") or []), 60)
        time.sleep(5)  # the turn's result is in; a late write would show now
        used = database(project).execute("SELECT 1 FROM approval_form_use WHERE form_id='frm_by_an_agent'").fetchone()
        count = database(project).execute("SELECT count(*) FROM human_decision").fetchone()[0]
        step("5c-an-agent-cannot-answer-a-form", bool(refused) and used is None and count == before and bool(waiting("RS-002")),
             "approval.record from an agent was refused: nothing recorded, the plan still waits", turn_chat)

        # 5d · a replayed form id is refused: the settled form answers 409, and nothing more is recorded
        recorded_before = database(project).execute("SELECT count(*) FROM approval_form_use").fetchone()[0]
        status, replayed = server.reply(approve_chat, approval["id"], {"answer": "approve"}, expect=())
        step("5d-a-replayed-form-is-refused", status == 409 and database(project).execute(
            "SELECT count(*) FROM approval_form_use").fetchone()[0] == recorded_before,
             f"the settled form answered {status} {json.dumps(replayed)[:80]}", approve_chat)

        # 5e · a second session: /dridh-decisions shows the card there, and no second copy of a form
        _, made = server.call("POST", "/api/session", {"title": "A second session"})
        other_chat = str((made or {}).get("data", {}).get("id"))  # type: ignore[union-attr]
        decisions_card = card(other_chat, "dridh-decisions", "card.decisions")
        text = (decisions_card or {}).get("fields", [{}])[0].get("description", "")
        copies = [f for f in server.forms(other_chat) if str(f["metadata"].get("kind", "")).startswith("research.")]
        step("5e-second-session-card", bool(decisions_card) and "RS-002" in text and "the form is in the chat" in text and not copies,
             f"the second session shows the card ({text[:60]!r}) and no form of a decision", other_chat)
        if decisions_card:
            server.reply(other_chat, decisions_card["id"], {"answer": "ok"})

        # 5f · Use equal weights: one decision agrees the plan and confirms the comparison with the weights shared equally
        equal_sid = seed_plan_for(project, "Which job queue libraries have an official Python client?")
        turn("A turn ends")
        equal_form = wait_until(lambda: waiting(equal_sid), PROMPT_TIMEOUT)
        equal_chat, equal_plan = equal_form[0]
        equal_options = [o["value"] for o in server.form(equal_chat, equal_plan["id"])["fields"][0]["options"]]
        server.reply(equal_chat, equal_plan["id"], {"answer": "weights"})
        equal_row = wait_until(lambda: database(project).execute(
            "SELECT p.plan_json, c.confirmed_by FROM research_confirmation c JOIN research_plan p ON p.session_id=c.session_id AND p.revision=c.plan_revision "
            "WHERE c.session_id=?", (equal_sid,)).fetchone(), 60)
        weights = json.loads(equal_row[0])["comparison"]["weights"] if equal_row else {}
        equal_state = database(project).execute("SELECT state FROM research_session WHERE id=?", (equal_sid,)).fetchone()[0]
        step("5f-equal-weights-in-one-decision", "weights" in equal_options and weights == {"maintenance": "33.33", "fit": "33.33", "latency": "33.34"}
             and equal_row[1] == "human:R. Roy" and equal_state == "OPEN",  # the name was changed in 5b
             f"the plan is agreed and the comparison confirmed with equal weights {weights}", equal_chat)

        # 5g · phone notifications: one per decision that waited, sent with its form and cleared once decided; never a key
        pushes = [json.loads(line) for line in (out / "push.jsonl").read_text().splitlines() if line.strip()] if (out / "push.jsonl").exists() else []
        sent = {(p["kind"], p["subject"]): p for p in pushes if p["action"] == "send"}
        cleared = {p["id"] for p in pushes if p["action"] == "clear"}
        titles = {kind: item["title"] for (kind, _), item in sent.items()}
        done = [sent[key]["id"] for key in sent if key[0] in ("research.plan", "research.budget", "research.dossier") and key[1] in ("RS-001", budget, approve_sid)]
        step("5g-phone-notifications", titles.get("research.plan") == "Plan ready" and titles.get("research.budget") == "Research paused"
             and titles.get("research.dossier") == "Dossier ready" and all(item["attention"] for item in sent.values()) and set(done) <= cleared
             and not any(word in json.dumps(pushes).lower() for word in ("secret", "password", "api_key", "apikey")),
             f"sent {sorted(titles.values())}; cleared once decided: {len(set(done) & cleared)} of {len(done)}; nothing with a key in it", session)

        # 5h · a document in review (generic, from the repository's own fixture): its card, its checklist ticked on one page, then Approve
        from planner_test_helpers import seed_approved_baseline  # beside this script

        # the app shows one form at a time, the oldest first: the second plan, still open from step 2, is answered so the document is next
        leftover = wait_until(lambda: waiting("RS-002"), 60)
        if leftover:
            server.reply(leftover[0][0], leftover[0][1]["id"], {"answer": "start"})
            wait_until(lambda: not waiting("RS-002"), 60)

        seed_approved_baseline(project, feature="order-intake", design_approved=False)
        turn("A turn ends")
        doc_subject = "designer-000000000013"
        doc_form = wait_until(lambda: waiting(doc_subject), PROMPT_TIMEOUT)
        doc_chat, doc_decision = doc_form[0]
        doc_fields = server.form(doc_chat, doc_decision["id"])["fields"]
        doc_text = doc_fields[0].get("description", "")
        step("5h-document-card", [o["value"] for o in doc_fields[0]["options"]][:3] == ["tick-checklist", "request-changes", "reject"]
             and "3 questions left for you" in doc_text and "Ticking all of them approves it" in doc_text and "What it decides" in doc_text,
             f"what the document decides, and the three questions only a person can answer: {' '.join(doc_text.split())[:300]}", doc_chat)
        server.reply(doc_chat, doc_decision["id"], {"answer": "tick-checklist"})
        ticks = followup(doc_chat, doc_subject, "ticks")
        tick_pages = {field["key"]: [o["value"] for o in field["options"]] for field in ticks["fields"]} if ticks else {}
        step("5h2-checklist-in-one-form", sum(map(len, tick_pages.values())) >= 3 and all(f["type"] == "multiselect" for f in ticks["fields"]),
             f"{sum(map(len, tick_pages.values()))} open items in one form, {[len(v) for v in tick_pages.values()]} to a page", doc_chat)
        # two of the three ticked: it is not approved, and the card comes back with the one that is left
        first_key = next(iter(tick_pages))
        server.reply(doc_chat, ticks["id"], {first_key: tick_pages[first_key][:2]})
        approvable = wait_until(lambda: [f for f in waiting(doc_subject, not_ids=(doc_decision["id"],))
                                         if "1 question left for you" in server.form(f[0], f[1]["id"])["fields"][0].get("description", "")], 60)
        ticked_now = database(project).execute("SELECT sum(checked), count(*) FROM review_checklist_item").fetchone()
        step("5h3-not-approved-by-part", bool(approvable),
             "two of three questions ticked: it still waits, with the last one" if approvable else
             f"checklist {tuple(ticked_now)}; forms {[(c[-4:], f['metadata'].get('subject'), f['metadata'].get('followup'), f['fields'][0].get('description', '')[:200]) for c in chats for f in [server.form(c, g['id']) for g in server.forms(c)]]}",
             approvable[0][0] if approvable else doc_chat)
        server.reply(approvable[0][0], approvable[0][1]["id"], {"answer": "tick-checklist"})
        last = followup(approvable[0][0], doc_subject, "ticks")
        server.reply(approvable[0][0], last["id"], {field["key"]: [o["value"] for o in field["options"]] for field in last["fields"]})
        decided = wait_until(lambda: database(project).execute(
            "SELECT actor_name, source, content_sha256 FROM human_decision WHERE decision_type='HUMAN_APPROVAL' AND subject_kind='TECHNICAL_DESIGN'").fetchone(), 90)
        step("5h4-document-approved", bool(decided) and decided[1] == "CHAT" and bool(decided[2]),
             f"approved by {decided[0] if decided else None} in the chat, bound to the revision's hash", doc_chat)

        # 5i · the document's notification: sent with its form, cleared when it was approved
        def push_lines() -> list[dict]:
            return [json.loads(line) for line in (out / "push.jsonl").read_text().splitlines() if line.strip()]

        doc_sent = next((p for p in push_lines() if p["action"] == "send" and p.get("subject") == doc_subject), None)
        cleared_doc = bool(doc_sent) and wait_until(lambda: any(p["action"] == "clear" and p["id"] == doc_sent["id"] for p in push_lines()), 30)
        step("5i-document-waiting-notification", doc_sent is not None and doc_sent["title"] == "Document waiting" and bool(cleared_doc),
             "'Document waiting' was sent with the form and cleared once it was approved", doc_chat)

        # 5j · the key is in none of the places a key must not be: the chat, the push log, the server log, the record of the journey
        kept = "".join(p.read_text(errors="replace") for p in out.rglob("*") if p.is_file() and p.suffix in (".log", ".jsonl", ".json"))
        every_form = json.dumps([server.form(c, f["id"]) for c in chats for f in server.forms(c)])
        step("5j-the-key-is-nowhere-it-must-not-be", fake_key not in kept and fake_key not in every_form and fake_key not in json.dumps(steps),
             "not in the chat, the push log, the server log or the journey's record", session)

        # 6 · one form per decision, whichever session is open
        everywhere = [f["metadata"].get("subject") for chat in chats for f in server.forms(chat)]
        step("6-no-duplicate-forms", len(everywhere) == len(set(everywhere)), f"waiting forms by subject: {everywhere}", session)

        # 7 · the guards
        records = database(project).execute("SELECT * FROM human_decision ORDER BY rowid").fetchall()
        used = database(project).execute("SELECT form_id, kind, subject, answer, reviewer FROM approval_form_use").fetchall()
        step("7-every-decision-recorded", len(used) >= 5 and all(r["reviewer"] in ("Rohit Roy", "R. Roy") for r in used),
             f"{len(used)} decisions from forms, each with its form id and the person; {len(records)} human decisions", session)
        for record in records:
            step("7a-decision-has-person-revision-hash-channel", bool(record["actor_name"] and record["revision_id"] and record["content_sha256"] and record["source"]),
                 f"{record['subject_id']}: {record['decision']} by {record['actor_name']} ({record['source']}), revision {record['revision_id']}, hash {str(record['content_sha256'])[:8]}", session)

        # 8 · /dridh-actions: what a person can do now, in the chat. A setting is changed without a terminal: the menu, the
        # action's own form, the values it asks for, then a card with the result; the file is checked by Dridh's own rules.
        actions_chat = turn("Actions")
        server.call("POST", f"/api/session/{actions_chat}/command", {"name": "dridh-actions", "text": ""}, expect=())
        menu = wait_until(lambda: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "menu.actions"], 60)
        options = server.form(actions_chat, menu[0]["id"])["fields"][0].get("options", []) if menu else []
        labels = [option["label"] for option in options]
        step("8-actions-menu", bool(menu) and "Change a setting" in labels and "Dridh's web search" in labels and labels[-1] == "Nothing now",
             f"/dridh-actions offers: {labels}", actions_chat)
        server.reply(actions_chat, menu[0]["id"], {"answer": next(o["value"] for o in options if o["label"] == "Change a setting")})
        setting = wait_until(lambda: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "settings.edit"
                                      and "followup" not in f["metadata"]], 60)
        first = server.form(actions_chat, setting[0]["id"])["fields"][0] if setting else {}
        said, areas = first.get("description", ""), [o["label"] for o in first.get("options", [])]
        budget, choices, part = None, [], next((o["value"] for o in first.get("options", []) if o["label"].startswith("Research (")), None)
        while part and not budget:  # the settings are chosen by area, and a long area in parts: no list is longer than the screen
            before = {f["id"] for f in server.forms(actions_chat)} | {setting[0]["id"]}
            server.reply(actions_chat, setting[0]["id"], {"answer": part})
            setting = wait_until(lambda seen=before: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "settings.edit" and f["id"] not in seen], 60)
            options = server.form(actions_chat, setting[0]["id"])["fields"][0]["options"] if setting else []
            choices += [o["label"] for o in options]
            budget = next((o["value"] for o in options if o["value"] == "research.budget.max_total_tokens"), None)
            part = next((o["value"] for o in options if o["label"].startswith("More choices")), None)
        step("8a-setting-form", bool(setting) and "never a setting" in said and budget is not None
             and any(label.startswith("Token limit for a new session (now ") for label in choices)
             and not any(label.split(" (now")[0].count(".") for label in choices),
             f"each setting is chosen by what it is for, with its value now (areas {areas}; no dotted key)", actions_chat)
        server.reply(actions_chat, setting[0]["id"], {"answer": budget})
        asked = followup(actions_chat, "settings", "input")
        fields = {field["key"]: field for field in (asked or {}).get("fields", [])}
        value = fields.get("value", {})
        step("8b-setting-values-asked", list(fields) == ["value", "scope"] and value.get("type") == "integer" and value.get("minimum") == 1000
             and value.get("title") == "Token limit for a new session" and "pauses and asks you" in value.get("description", "")
             and "Now: 4000000." in value.get("description", ""),
             "the setting's own question: a whole number with its range, what it does, its value now, and for which projects", actions_chat)
        server.reply(actions_chat, asked["id"], {"value": 9000000, "scope": "project"})
        done = wait_until(lambda: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "card.job"], 120)
        text = server.form(actions_chat, done[0]["id"])["fields"][0].get("description", "") if done else ""
        written = yaml.safe_load((project / ".opencode" / "dridh" / "dridh.yaml").read_text(encoding="utf-8")) or {}
        step("8c-setting-changed", "done." in text and "Token limit for a new session is now 9000000" in text and "(now " not in text
             and ((written.get("research") or {}).get("budget") or {}).get("max_total_tokens") == 9000000
             and (project / ".opencode" / "dridh" / "dridh.yaml.bak").is_file(),
             f"the card says {text[:90]!r}; the project's settings hold the new value, the previous file is kept as .bak", actions_chat)
        if done:
            server.reply(actions_chat, done[0]["id"], {"answer": "ok"})
        code = 0
    except Failed as failure:
        print(f"FAILED: {failure}", file=sys.stderr)
    finally:
        (out / "steps.json").write_text(json.dumps(steps, indent=2) + "\n")
        if args.hold and code == 0:
            time.sleep(args.hold)
        for process in processes:
            process.terminate()
        shutil.rmtree(work, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
