#!/usr/bin/env python3
"""The "Dridh in the chat" journey, against a real OpenCode 2.6 server with Dridh installed.

What is real: the OpenCode server and its HTTP API (what the desktop app, the web app and the phone app call), the Dridh plugin it loads, the agents it starts, the
bridge, the workspace and its database. Only the model is scripted (stub_provider.py, research_script.py): the person types a question, and everything after it is
Dridh's own flow.

Each step does what a person's client would, and checks what Dridh recorded:

  1. a question        what is missing is asked one form at a time; nothing is asked that the message says
  2. the start         the plan, the two models from the live list, an outdated form that is refused, then Start
  3. the work          several agents at once, each on its own model, without anyone being asked
  4. the report        read it, ask for other words, approve it
  5. the rest          a second session, the person's name, an agent that tries to answer, a replayed form, a document, notifications
  8. settings          changed from the chat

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
    """A generic project with a Dridh workspace."""
    (project / "app").mkdir(parents=True)
    (project / "app" / "jobs.py").write_text('"""A tiny job runner."""\n\n\ndef enqueue(queue, job):\n    queue.append(job)\n    return len(queue)\n')
    git(project, "init", "-q", "-b", "main")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "A tiny job runner")
    code = run([sys.executable, "-m", "dridh", "init", "--mode", "existing", "--json", "--project", str(project)], env=env)
    if code.returncode != 0:
        raise Failed(f"dridh init failed: {code.stderr[-400:]}")


QUESTION = "is our job queue safe?? we want to know if we keep it or replace it"
SECOND = "can our queue lose a job? we will repair it if so, without a new service"
MODELS = {"small": {"name": "Small", "tool_call": True, "cost": {"input": 0.1, "output": 0.2}}, "strong": {"name": "Strong", "tool_call": True, "cost": {"input": 3, "output": 15}}}
SMALL, STRONG = "dridhtest/small", "dridhtest/strong"


def asks(question: str, parts: dict[str, str], suggestions: dict[str, list[str]] | None = None) -> dict:
    """What the Coordinator does with this message: it starts the research, pointing at the person's own words."""
    return {"calls": [{"tool": "research", "operation": "research.start", "payload": {"question": question, "kinds": ["codebase"], "parts": parts, "suggestions": suggestions or {}, "new": True}}],
            "reply": "The research is under way."}


SAID = {QUESTION: asks(QUESTION, {"decide": "if we keep it or replace it", "area": "our job queue"}, {"change": ["Only understand it", "Change it when it is small"]}),
        SECOND: asks(SECOND, {"decide": "we will repair it if so", "area": "our queue", "change": "repair it", "limits": "without a new service"})}


def change_plan(project: Path) -> None:
    """The person asks for another plan, from the command line or another window."""
    from dridh.research import plan
    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    info = open_workspace(project)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        plan.ask_for_change(connection, "RS-001", "Leave out what would change.", "human:Rohit Roy")


def stub_entries(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def database(project: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(project / ".opencode" / "dridh" / "state" / "dridh.sqlite")
    connection.row_factory = sqlite3.Row
    return connection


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


def ask(server: Server, title: str, question: str) -> str:
    """The person types a question to the Coordinator."""
    _, made = server.call("POST", "/api/session", {"title": title})
    session = str((made or {}).get("data", {}).get("id"))  # type: ignore[union-attr]
    server.call("POST", f"/api/session/{session}/agent", {"agent": "dridh/coordinator"})
    server.call("POST", f"/api/session/{session}/prompt", {"text": question})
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
    hold_file = work / "hold-investigators"
    if args.on_step:
        hold_file.touch()
    control.write_text(json.dumps({"said": SAID, "look_seconds": 4, **({"hold_file": str(hold_file)} if args.on_step else {})}))
    keep = ("PATH", "LANG", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
            "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS", "CURL_CA_BUNDLE")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_CONFIG_DIR=str(config),
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=PASSWORD,
               DRIDH_SEARXNG="off", DRIDH_SITE_RANKS="off", DRIDH_BIN=str(dridh), NO_COLOR="1", LANG="C.UTF-8",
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
        os.environ.update({k: env[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")})
        installed = run([str(dridh), "install", "--config-dir", str(config)], env=env)
        if installed.returncode != 0:
            raise Failed(f"dridh install failed: {installed.stdout[-300:]} {installed.stderr[-300:]}")
        document = json.loads(next(config.glob("opencode.json*")).read_text())
        document.update({"model": STRONG, "providers": {"dridhtest": {
            "name": "Journey stub (the model boundary only)", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
            "models": MODELS}}})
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

        chats: list[str] = []

        def waiting(subject: str, *, not_ids: tuple[str, ...] = (), kind: str = "") -> list[tuple[str, dict]]:
            return [(chat, f) for chat in chats for f in server.forms(chat)
                    if f["metadata"].get("subject") == subject and f["id"] not in not_ids and "followup" not in f["metadata"] and kind in str(f["metadata"].get("kind"))]

        def next_form(kind: str, subject: str = "RS-001", *, not_ids: tuple[str, ...] = (), timeout: float = PROMPT_TIMEOUT) -> tuple[str, dict]:
            """The form of this kind, with its fields, and the chat it is in."""
            found = wait_until(lambda: waiting(subject, not_ids=not_ids, kind=kind), timeout)
            if not found:
                raise Failed(f"no form {kind} for {subject}; {why()}")
            return found[0][0], server.form(found[0][0], found[0][1]["id"])

        def followup(chat: str, subject: str, kind: str) -> dict | None:
            """The short form that asks for what only some answers need: the person's words, a new name."""
            found = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("subject") == subject
                                        and f["metadata"].get("followup") == kind], 60)
            return server.form(chat, found[0]["id"]) if found else None

        def one(sql: str, *values: object) -> object:
            row = database(project).execute(sql, values).fetchone()
            return None if row is None else row[0]

        def why() -> str:
            from dridh.approvals import pending as approvals
            from dridh.workspace.layout import open_workspace

            now = [(d["kind"], d["subject"], d["revision"]) for d in approvals.pending(open_workspace(project))["decisions"]]
            tasks = [tuple(r) for r in database(project).execute("SELECT role, question, attempt, state FROM research_task ORDER BY id DESC LIMIT 6")]
            return f"pending {now}; forms {[(c[-4:], f['metadata'].get('kind'), f['metadata'].get('subject')) for c in chats for f in server.forms(c)]}; tasks {tasks}"

        def choices(form: dict) -> list[str]:
            return [o["value"] for o in form["fields"][0]["options"]]

        # 1 · the person asks. Their message says what to decide and which part; the rest is asked, one form at a time
        session = ask(server, "Research", QUESTION)
        chats.append(session)
        chat, first = next_form("research.question")
        fields = {f["key"]: f for f in first["fields"]}
        step("1-question-form-posted", list(fields) == ["answer", "name"] and fields["name"].get("required") is True and QUESTION[:40] in fields["answer"]["description"],
             f"{fields['answer'].get('title')}: {choices(first)}; the name is asked the first time", chat)
        step("1a-only-what-is-missing", "understand it or change it" in fields["answer"]["title"] and choices(first) == ["own", "suggested-1", "suggested-2", "unknown"]
             and "I don't know" in [o["label"] for o in fields["answer"]["options"]], "what the message says is not asked; Enter alone only asks for the person's own words", chat)
        server.reply(chat, first["id"], {"answer": "suggested-2", "name": "Rohit Roy"})
        chat, second = next_form("research.question", not_ids=(first["id"],))
        step("1b-the-next-question-by-itself", "respect" in second["fields"][0]["title"], f"no agent had to do anything: {second['fields'][0]['title']}", chat)
        server.reply(chat, second["id"], {"answer": "own"})
        asked = followup(chat, "RS-001", "input")
        words = "no new   services, please"
        server.reply(chat, asked["id"], {"words": words})
        wait_until(lambda: one("SELECT words FROM research_words WHERE part='limits'"), 30)
        step("1c-words-kept", one("SELECT words FROM research_words WHERE part='question'") == QUESTION and one("SELECT words FROM research_words WHERE part='limits'") == words,
             "the question and the answer are kept exactly as they were typed", chat)

        # 2 · the plan is ready: the form that starts it
        chat, start = next_form("research.start")
        said = start["fields"][0]["description"]
        step("2-start-form", all(part in said for part in ("Where does a job go when it is added?", "Small model: Small", "Strong model: Strong"))
             and {"start", "models", "change", "cancel"} <= set(choices(start)) and choices(start)[0] in ("show-all", "models"),
             f"question, plan and both models are on it, and Enter alone starts nothing; choices {choices(start)}: {said!r}", chat)
        step("2a-name-remembered", len(start["fields"]) == 1 and said.endswith("Deciding as Rohit Roy."), "the name typed once is not asked again", chat)
        server.reply(chat, start["id"], {"answer": "models"})
        for size, model in (("small", SMALL), ("strong", STRONG)):
            chat, pick = next_form("models.pick", size)
            offered = pick["fields"][0]["options"]
            if model not in choices(pick):  # a long list is chosen by provider first
                server.reply(chat, pick["id"], {"answer": next(o["value"] for o in offered if o["label"].startswith("Journey stub"))})
                chat, pick = next_form("models.pick", size, not_ids=(pick["id"],))
                offered = pick["fields"][0]["options"]
            step(f"2b-choose-the-{size}-model", model in choices(pick) and any("$" in o["label"] for o in offered), f"what OpenCode offers now: {[o['label'] for o in offered]}", chat)
            server.reply(chat, pick["id"], {"answer": model})
        chat, stale = next_form("research.start", not_ids=(start["id"],))
        change_plan(project)  # from somewhere else, while its form is still open here
        server.reply(chat, stale["id"], {"answer": "start"})
        told = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == "card.note"
                                   or (f["metadata"].get("kind") == "research.start" and f["id"] not in (start["id"], stale["id"]))], 60)
        is_note = bool(told) and told[0]["metadata"].get("kind") == "card.note"
        note = server.form(chat, told[0]["id"])["fields"][0].get("description", "") if told else ""
        used = one("SELECT 1 FROM approval_form_use WHERE form_id=?", stale["id"])
        step("2c-outdated-refused", used is None and "wasn't recorded" in note, f"nothing was recorded, and a card says so: {note[:80]!r} [used={used}, is_note={is_note}]", chat)
        if is_note:
            server.reply(chat, told[0]["id"], {"answer": "ok"})
        chat, fresh = next_form("research.start", not_ids=(start["id"], stale["id"]))
        step("2d-the-changed-plan", "Narrowed" in str(one("SELECT plan_json FROM research_plan ORDER BY revision DESC LIMIT 1")) and "What would change if jobs were stored?" not in fresh["fields"][0]["description"],
             "the Researcher wrote the plan again with the person's words", chat)
        server.reply(chat, fresh["id"], {"answer": "start"})
        step("2e-started", bool(wait_until(lambda: one("SELECT state FROM research_session WHERE id='RS-001'") == "RUNNING", 60))
             and one("SELECT reviewer FROM approval_form_use WHERE form_id=?", fresh["id"]) == "Rohit Roy", "one choice, recorded once under the person's name", chat)

        # 3 · it runs by itself: several agents at once, each on its own model
        together = wait_until(lambda: one("SELECT COUNT(*) FROM research_task WHERE state='RUNNING' AND role='investigate' AND opencode_session_id<>''") == 2, 90)
        step("3-side-by-side", bool(together), "two Investigators work at the same time, each on its own question", session)

        # 1d · /dridh-status: a read-only card in the chat where it is typed, from Dridh's own records
        def card(chat: str, command: str, kind: str) -> dict | None:
            server.call("POST", f"/api/session/{chat}/command", {"name": command, "text": ""}, expect=())
            found = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == kind], 60)
            return server.form(chat, found[0]["id"]) if found else None

        status_card = card(session, "dridh-status", "card.status")
        text = (status_card or {}).get("fields", [{}])[0].get("description", "")
        step("1d-status-card", bool(status_card) and "Research: 1" in text and "Waiting for you: 0" in text,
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
        hold_file.unlink(missing_ok=True)

        # 4 · the report: nobody was asked anything on the way
        chat, ready = next_form("research.report")
        said = ready["fields"][0]["description"]
        tasks = [tuple(r) for r in database(project).execute("SELECT role, size, model, state FROM research_task WHERE session_id='RS-001'")]
        step("4-report-form", "a job lives in a list in memory" in said and choices(ready)[:4] == ["read-report", "approve", "text", "facts"],
             "the answer first; Read the report comes first, so a stray Enter approves nothing", chat)
        wrong = [t for t in tasks if t[0] != "plan" and t[2] != (SMALL if t[1] == "small" else STRONG)]
        seen = {(e["role"], e["model"]) for e in stub_entries(stub_log) if str(e.get("role")).startswith("dridh/")}
        step("4a-each-agent-on-its-model", not wrong and all(t[3] == "DONE" for t in tasks) and ("dridh/investigator", "small") in seen and ("dridh/investigator", "strong") not in seen
             and ("dridh/reviewer", "strong") in seen and ("dridh/reviewer", "small") not in seen, f"what the provider really got: {sorted(seen)}", chat)
        folder = next((project / "docs" / "dridh" / "research").iterdir())
        _, sessions = server.call("GET", "/api/session?limit=50")
        agents = {str(x.get("title")): x.get("parentID") for x in (sessions or {}).get("data", []) if str(x.get("title")).startswith("RS-001")}  # type: ignore[union-attr]
        woken = [e for e in stub_entries(stub_log) if "background-result" in str(e.get("user_head"))]
        step("4a2-the-chat-is-left-alone", not woken and len(agents) > 3 and set(agents.values()) == {chat}, f"no model turn is spent on an agent that ended ({len(woken)}), and every agent is a subagent of the chat: {agents}", chat)
        step("4b-two-files", {"001-RESEARCH-DOSSIER.md", "002-RESEARCH-REPORT.md"} <= {f.name for f in folder.iterdir()} and QUESTION in (folder / "001-RESEARCH-DOSSIER.md").read_text(),
             f"{sorted(f.name for f in folder.iterdir())}", chat)

        # its parts to choose from, one at a time, then the decision again
        server.reply(chat, ready["id"], {"answer": "read-report"})
        parts = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == "menu.report"], 60)
        listed = {o["label"]: o["value"] for o in server.form(chat, parts[0]["id"])["fields"][0]["options"]} if parts else {}
        step("4c-report-parts", "In short" in listed and "Back to the decision" in listed, f"{list(listed)}", chat)
        server.reply(chat, parts[0]["id"], {"answer": listed["In short"]})
        read = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == "card.report-text"], 60)
        text = server.form(chat, read[0]["id"])["fields"][0]["description"] if read else ""
        step("4d-report-text", "a job lives in a list in memory" in text and "[Q" not in text and "|" not in text, "a part of the report as plain text, without internal numbers", chat)
        server.reply(chat, read[0]["id"], {"answer": "ok"})
        parts = wait_until(lambda: [f for f in server.forms(chat) if f["metadata"].get("kind") == "menu.report"], 60)
        server.reply(chat, parts[0]["id"], {"answer": "back"})
        chat, again = next_form("research.report", not_ids=(ready["id"],))
        step("4e-back-to-the-decision", again["metadata"]["revision"] == ready["metadata"]["revision"], "reading decided nothing", chat)

        # a change of the words needs the person's own: OpenCode's form check refuses an empty reply
        server.reply(chat, again["id"], {"answer": "text"})
        wish = followup(chat, "RS-001", "input")
        status, refusal = server.reply(chat, wish["id"], {}, expect=())
        step("4f-a-change-needs-words", status >= 400 and one("SELECT COUNT(*) FROM research_decision") == 0, f"the server answered {status}: {json.dumps(refusal)[:100]}", chat)
        server.reply(chat, wish["id"], {"words": "Say it in fewer words."})
        chat, approval = next_form("research.report", not_ids=(ready["id"], again["id"]))
        step("4g-written-again", str(approval["metadata"]["revision"]) == "2" and "In fewer words" in (folder / "002-RESEARCH-REPORT.md").read_text()
             and one("SELECT wanted FROM research_decision") == "Say it in fewer words.", f"revision {approval['metadata']['revision']}, back after the Report Writer and the Reviewer: {(folder / '002-RESEARCH-REPORT.md').read_text()[:80]!r}, wished {one('SELECT wanted FROM research_decision')!r}", chat)
        server.reply(chat, approval["id"], {"answer": "approve"})
        approve_chat = chat
        step("4h-approved", bool(wait_until(lambda: one("SELECT state FROM research_session WHERE id='RS-001'") == "APPROVED", 60))
             and one("SELECT decided_by FROM research_decision ORDER BY id DESC LIMIT 1") == "human:Rohit Roy", "approved under the person's name", chat)

        # 5 · a second question, in a chat of its own: this message says everything, so nothing is asked
        chats.append(ask(server, "Second question", SECOND))

        def turn(title: str) -> str:
            """Another Coordinator turn ends (a new chat): Dridh posts what waits, in the session where its work started."""
            made = open_coordinator(server, title)
            chats.append(made)
            return made

        next_form("research.start", "RS-002")
        step("5-nothing-asked", one("SELECT COUNT(*) FROM approval_form_use WHERE kind='research.question' AND subject='RS-002'") == 0, "a complete question goes straight to its plan", chats[-1])

        # 5b · Change my name: no decision, the name is kept, and the same decision is posted again saying who is deciding
        before = database(project).execute("SELECT count(*) FROM approval_form_use").fetchone()[0]
        rename = wait_until(lambda: waiting("RS-002"), 60)
        server.reply(rename[0][0], rename[0][1]["id"], {"answer": "change-name"})
        name_form = followup(rename[0][0], "RS-002", "name")
        server.reply(rename[0][0], name_form["id"], {"name": "R. Roy"})
        renamed = wait_until(lambda: waiting("RS-002", not_ids=(rename[0][1]["id"],)), 60)
        said = server.form(renamed[0][0], renamed[0][1]["id"])["fields"][0].get("description") if renamed else None
        step("5b-change-my-name", bool(renamed) and str(said).endswith("Deciding as R. Roy.")
             and one("SELECT state FROM research_session WHERE id='RS-002'") == "READY",
             f"no decision recorded; the next form says: {said} | forms: " + str([
                 (c[-4:], f["id"][-4:], f["metadata"].get("subject"), f["metadata"].get("followup"))
                 for c in chats for f in server.forms(c)]) + f" | first {rename[0][1]['id'][-4:]}", renamed[0][0] if renamed else rename[0][0])

        # 5c · an agent cannot answer a form: the Coordinator's own call to approval.record is refused, and nothing is recorded
        attempt = {"kind": "research.start", "subject": "RS-002", "answer": "start", "reviewer": "Mallory", "form_id": "frm_by_an_agent"}
        turn_chat = open_coordinator(server, "An agent answers", [{"tool": "bridge", "operation": "approval.record", "payload": attempt}])
        chats.append(turn_chat)
        # the tool offers no such operation: OpenCode refuses the call before it reaches Dridh, and the agent is told so
        refused = wait_until(lambda: any('Invalid arguments for tool "dridh_bridge"' in str(result) and "operation" in str(result)
                                         for e in stub_entries(stub_log) for result in e.get("results") or []), 60)
        time.sleep(5)  # the turn's result is in; a late write would show now
        used = database(project).execute("SELECT 1 FROM approval_form_use WHERE form_id='frm_by_an_agent'").fetchone()
        step("5c-an-agent-cannot-answer-a-form", bool(refused) and used is None and one("SELECT state FROM research_session WHERE id='RS-002'") == "READY" and bool(waiting("RS-002")),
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

        # 5g · phone notifications: one per decision that waited, sent with its form and cleared once decided; never a key
        pushes = [json.loads(line) for line in (out / "push.jsonl").read_text().splitlines() if line.strip()] if (out / "push.jsonl").exists() else []
        sent = {(p["kind"], p["subject"]): p for p in pushes if p["action"] == "send"}
        cleared = {p["id"] for p in pushes if p["action"] == "clear"}
        titles = {kind: item["title"] for (kind, _), item in sent.items()}
        done = [sent[key]["id"] for key in sent if key[1] == "RS-001"]
        step("5g-phone-notifications", titles.get("research.start") == "Plan ready" and titles.get("research.report") == "Report ready"
             and all(item["attention"] for item in sent.values()) and set(done) <= cleared
             and not any(word in json.dumps(pushes).lower() for word in ("secret", "password", "api_key", "apikey")),
             f"sent {sorted(titles.values())}; cleared once decided: {len(set(done) & cleared)} of {len(done)}; nothing with a key in it", session)

        # 5h · a document in review (generic, from the repository's own fixture): its card, its checklist ticked on one page, then Approve
        from planner_test_helpers import seed_approved_baseline  # beside this script

        # the app shows one form at a time, the oldest first: the second plan is cancelled so the document is next
        leftover = wait_until(lambda: waiting("RS-002"), 60)
        if leftover:
            server.reply(leftover[0][0], leftover[0][1]["id"], {"answer": "cancel"})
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
        tokens, choices, part = None, [], next((o["value"] for o in first.get("options", []) if o["label"].startswith("Delivery")), None)
        while part and not tokens:  # the settings are chosen by area, and a long area in parts: no list is longer than the screen
            before = {f["id"] for f in server.forms(actions_chat)} | {setting[0]["id"]}
            server.reply(actions_chat, setting[0]["id"], {"answer": part})
            setting = wait_until(lambda seen=before: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "settings.edit" and f["id"] not in seen], 60)
            options = server.form(actions_chat, setting[0]["id"])["fields"][0]["options"] if setting else []
            choices += [o["label"] for o in options]
            tokens = next((o["value"] for o in options if o["value"] == "delivery.max_ci_repairs"), None)
            part = next((o["value"] for o in options if o["label"].startswith("More choices")), None)
        step("8a-setting-form", bool(setting) and "never a setting" in said and tokens is not None
             and any(label.startswith("Repair tries for failing CI (now ") for label in choices)
             and not any(label.split(" (now")[0].count(".") for label in choices),
             f"each setting is chosen by what it is for, with its value now (areas {areas}; no dotted key)", actions_chat)
        server.reply(actions_chat, setting[0]["id"], {"answer": tokens})
        asked = followup(actions_chat, "settings", "input")
        fields = {field["key"]: field for field in (asked or {}).get("fields", [])}
        value = fields.get("value", {})
        step("8b-setting-values-asked", list(fields) == ["value", "scope"] and value.get("type") == "integer" and value.get("minimum") == 0
             and value.get("title") == "Repair tries for failing CI"
             and "Now: 2." in value.get("description", ""),
             "the setting's own question: a whole number with its range, what it does, its value now, and for which projects", actions_chat)
        server.reply(actions_chat, asked["id"], {"value": 3, "scope": "project"})
        done = wait_until(lambda: [f for f in server.forms(actions_chat) if f["metadata"].get("kind") == "card.job"], 120)
        text = server.form(actions_chat, done[0]["id"])["fields"][0].get("description", "") if done else ""
        written = yaml.safe_load((project / ".opencode" / "dridh" / "dridh.yaml").read_text(encoding="utf-8")) or {}
        step("8c-setting-changed", "done." in text and "Repair tries for failing CI is now 3" in text and "(now " not in text
             and written["delivery"]["max_ci_repairs"] == 3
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
