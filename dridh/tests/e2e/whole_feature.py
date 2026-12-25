#!/usr/bin/env python3
"""From an empty folder to a finished program, the way a person does it: only the chat, against a real OpenCode server.

What is real: OpenCode, the Dridh plugin, the bridge, every background worker (``opencode run`` in its own process and folder), Git,
the tests of the program and every form. Only the model's words are scripted (feature_script.py). The person of this test answers
forms and types to the Coordinator; they run no terminal command, restart nothing and touch no Git.

Things that stopped real runs are part of the way: the folder is empty (no Git, no name known to Git), a second OpenCode opens
the same project half way, two stories write the same file differently, and a document is sent back once.

Usage: whole_feature.py --opencode BIN --dridh BIN --out DIR
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_journey as journey  # noqa: E402

PERSON = "Ada Lovelace"
IDEATOR_TOPICS = ("problem", "why_for_whom", "solution", "scope", "out_of_scope", "actors", "journey", "success_flow", "alternate_flow",
                  "failure_handling", "boundary_cases", "business_rules", "priority", "assumptions")


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("--opencode", "--dridh", "--out"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    opencode, dridh = Path(args.opencode).resolve(), Path(args.dridh).resolve()
    work = Path(tempfile.mkdtemp(prefix="dridh-feature-"))
    home, config, project = work / "home", work / "config", work / "orders"
    for folder in (home, config, project):
        folder.mkdir(parents=True)
    stub_port, control = journey.free_port(), work / "control.json"
    control.write_text(json.dumps({"feature": True}))
    keep = ("LANG", "SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "NODE_EXTRA_CA_CERTS")
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_CONFIG_DIR=str(config),
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD, GIT_CONFIG_NOSYSTEM="1",
               DRIDH_SEARXNG="off", DRIDH_BIN=str(dridh), DRIDH_OPENCODE_BIN=str(opencode), NO_COLOR="1", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
               PATH=f"{dridh.parent}:{os.environ.get('PATH', '')}")
    processes: list[subprocess.Popen] = []
    started = time.monotonic()
    failed = ""

    def step(name: str, ok: object, detail: object = "") -> None:
        nonlocal failed
        print(f"{'PASS' if ok else 'FAIL'} {name} [{time.monotonic() - started:.0f} s] {detail}", flush=True)
        if not ok:
            failed = name
            raise journey.Failed(name)

    def serve(name: str) -> journey.Server:
        port = journey.free_port()
        processes.append(subprocess.Popen([str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)], env=env, cwd=project,  # noqa: S603
                                          stdout=(out / f"{name}.log").open("w"), stderr=subprocess.STDOUT))
        found = journey.Server(f"http://127.0.0.1:{port}", project)
        journey.wait_until(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0, 60)
        journey.wait_until(lambda: "dridh" in json.dumps(found.call("GET", "/api/plugin", expect=())[1]).lower(), 60)
        return found

    def state() -> dict:
        shown = journey.run([str(dridh), "ui", "state", "--project", str(project)], env=env)  # what the panels read
        return json.loads(shown.stdout) if shown.returncode == 0 else {}

    try:
        installed = journey.run([str(dridh), "install", "--config-dir", str(config)], env=env)
        step("0-installed", installed.returncode == 0, installed.stderr[-300:])
        path = next(config.glob("opencode.json*"))
        path.write_text(json.dumps({**json.loads(path.read_text()), "model": "dridhtest/scripted", "providers": {"dridhtest": {
            "name": "Scripted model", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
            "models": {"scripted": {"name": "Scripted"}}}}}))
        processes.append(subprocess.Popen([sys.executable, str(journey.STUB), str(stub_port), str(out / "stub.jsonl"), str(control)],  # noqa: S603
                                          stdout=subprocess.DEVNULL, stderr=(out / "stub.log").open("w")))
        server = serve("server")
        step("1-an-empty-folder", not any(project.iterdir()), "nothing in it, no Git")

        chat = journey.open_coordinator(server, "Orders", calls=[{"tool": "bridge", "operation": "workspace.init", "payload": {"mode": "new"}},
                                                                 {"tool": "bridge", "operation": "coordinator.create_feature", "payload": {"name": "Order intake"}}])
        step("2-set-up-from-the-chat", journey.wait_until(lambda: (state().get("feature") or {}).get("slug") == "order-intake", 90), "the workspace and the feature")

        def say(calls: list[dict]) -> None:
            server.call("POST", f"/api/session/{chat}/prompt", {"text": "ROUTE:" + json.dumps(
                {"calls": [{"tool": "bridge", **call} for call in calls], "reply": "done"})})

        def session(stage: str) -> str:
            return str(((state().get("documents") or {}).get(stage) or {}).get("session_id") or "")

        def start(stage: str, calls: list[dict]) -> str:
            """Say it, and once more when it did not start: Dridh's own "you answered ..." message can arrive within the turn, and the
            scripted model follows only the newest message (a real one has both)."""
            for _ in range(3):
                say(calls)
                started = journey.wait_until(lambda: session(stage), 45)
                if started:
                    return str(started)
            return ""

        def refused() -> str:
            """The last refusal an agent got, for a failure's message."""
            for entry in reversed(journey.stub_entries(out / "stub.jsonl")):
                for result in reversed(entry.get("results") or []):
                    if '"ok":false' in result.replace(" ", "") or "rror" in result[:200]:
                        return result[:500]
            return ""

        asked: list[str] = []

        def decide(kind: str, answer: str, *, on: journey.Server | None = None, extra: dict | None = None, timeout: float = 120) -> dict:
            """Answer the form of a decision as the person does, with its follow-up when it has one. Returns the form."""
            where = on or server

            def waiting(followup: bool) -> dict | None:
                for item in where.forms(chat):
                    if item["metadata"].get("kind") == kind and ("followup" in item["metadata"]) == followup:
                        return where.form(chat, item["id"])
                return None

            form = journey.wait_until(lambda: waiting(False), timeout)
            if not form:
                raise journey.Failed(f"no form for {kind}; now: {state().get('now')}; refused: {refused()}")
            fields = {field["key"]: field for field in form["fields"]}
            options = [option["value"] for option in fields["answer"]["options"]]
            if answer not in options:
                raise journey.Failed(f"{kind} does not offer {answer}: {options}; {fields['answer'].get('description', '')[:400]}")
            reply = {"answer": answer}
            if "name" in fields:
                asked.append(kind)
                reply["name"] = PERSON
            where.reply(chat, form["id"], reply)
            if extra is not None or answer == "tick-checklist":
                follow = journey.wait_until(lambda: waiting(True), 30)
                if not follow:
                    raise journey.Failed(f"{kind}: {answer} asked nothing more")
                where.reply(chat, follow["id"], extra or {field["key"]: [o["value"] for o in field["options"]] for field in follow["fields"]})
            return form

        def approved(stage: str) -> bool:
            return bool(journey.wait_until(lambda: ((state().get("documents") or {}).get(stage) or {}).get("status") == "APPROVED", 90))

        # ---- the use cases, sent back once
        say([{"operation": "ideator.start", "payload": {"objective": "Accept orders without losing any.", "feature": "order-intake"}}])
        ideator = journey.wait_until(lambda: session("use_cases"), 60)
        step("3-discovery-started", ideator, ideator or refused())
        say([*({"operation": "ideator.answer", "payload": {"session_id": ideator, "topic": topic, "question": f"What about {topic}?", "answer": f"Agreed: {topic}.",
                                                           "source": PERSON}} for topic in IDEATOR_TOPICS),
             {"operation": "ideator.generate", "payload": {"session_id": ideator}}])
        decide("document.use_cases", "request-changes", extra={"reason": "Say that a clerk types the order."}, timeout=240)
        said = journey.wait_until(lambda: (project / ".opencode/dridh/artifacts/ideator" / ideator / "inquiry.json").read_text().count("clerk types the order"), 30)
        step("4-changes-asked", said, "the session is open again and carries the person's words")
        say([{"operation": "ideator.generate", "payload": {"session_id": ideator}}])
        decide("document.use_cases", "tick-checklist", timeout=240)
        step("5-use-cases-approved", approved("use_cases"), "after three questions")
        prompts = (project / ".opencode/dridh/artifacts/ideator" / ideator / "inquiry.json").read_text()
        step("6-numbers-kept", '"UC-01"' in prompts and '"UC-02"' not in prompts, "the second version kept UC-01")

        # ---- the design
        designer = start("design", [{"operation": "coordinator.sync"}, {"operation": "designer.start", "payload": {"ideator_session_id": ideator, "feature": "order-intake"}}])
        step("7-design-started", designer, designer or refused())
        from dridh.designer.service import TOPICS

        say([*({"operation": "designer.answer", "payload": {"session_id": designer, "topic": topic[0], "answer": "Keep it small.", "source": PERSON}} for topic in TOPICS),
             {"operation": "designer.generate", "payload": {"session_id": designer}}])
        decide("document.design", "tick-checklist", timeout=240)
        step("8-design-approved", approved("design"), "with a worked example for the rule")

        # ---- the plan, while a second OpenCode opens the same project
        second = serve("second-server")
        journey.open_coordinator(second, "Another window")
        planner = start("plan", [{"operation": "coordinator.sync"}, {"operation": "planner.start", "payload": {"designer_session_id": designer}}])
        step("9-plan-started", planner, planner or refused())
        journey.wait_until(lambda: ((state().get("documents") or {}).get("plan") or {}).get("status") == "INQUIRY", 120)
        say([{"operation": "planner.generate", "payload": {"session_id": planner}}, {"operation": "coordinator.sync"}])
        if journey.wait_until(lambda: any(f["metadata"].get("kind") in ("document.open_review", "document.plan") for f in server.forms(chat)), 180):
            if any(f["metadata"].get("kind") == "document.open_review" for f in server.forms(chat)):
                offer = server.form(chat, next(f["id"] for f in server.forms(chat) if f["metadata"].get("kind") == "document.open_review"))
                decide("document.open_review", next(o["value"] for o in offer["fields"][0]["options"] if o["value"] != "not-now"))
        decide("document.plan", "tick-checklist")
        step("10-plan-approved", approved("plan"), "with a second OpenCode open on the project")

        # ---- the run: no Git in the folder, no name known to Git
        form = decide("execute.run", "start")
        step("11-first-commit-offered", "Make the first commit and start" in json.dumps(form), "the form says that Dridh makes the first commit")
        lots = 0
        deadline = time.monotonic() + 420
        while time.monotonic() < deadline:
            now = state()
            run = (now.get("runs") or [{}])[-1]
            if run.get("status") == "COMPLETED":
                break
            for item in server.forms(chat):
                if item["metadata"].get("kind") == "execute.lot" and "followup" not in item["metadata"]:
                    shown = server.form(chat, item["id"])["fields"][0]
                    if "approved" not in [o["value"] for o in shown["options"]]:
                        raise journey.Failed(f"a story could not be built: {shown.get('description', '')[:900]}")
                    decide("execute.lot", "approved")
                    lots += 1
            time.sleep(1)
        run = (state().get("runs") or [{}])[-1]
        step("12-every-story-built", run.get("status") == "COMPLETED", f"{lots} lots approved; {run.get('status')} {run.get('pause_reason') or ''}")

        resolved = [entry for entry in journey.stub_entries(out / "stub.jsonl") if "Two approved stories changed the same lines" in str(entry.get("user_head"))]
        step("12b-a-conflict-was-resolved", resolved, f"an agent reconciled the file two stories wrote ({len(resolved)} turns)")

        # ---- the stories together, and in the folder
        form = decide("feature.handover", "put", timeout=180)
        step("13-tested-together", "all stories work together" in form["fields"][0].get("description", ""), form["fields"][0].get("description", "")[:120])
        here = journey.wait_until(lambda: (project / "src" / "limit.py").is_file(), 60)
        shared = (project / "tests" / "shared.py").read_text() if here else ""
        step("14-in-the-folder", here and "CUSTOMER" in shared and "NOBODY" in shared, "the program, with both stories' lines in the file they shared")
        tests = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=project, capture_output=True, text=True, check=False)  # noqa: S603
        step("15-its-tests-pass", tests.returncode == 0 and re.search(r"4 passed", tests.stdout), tests.stdout.strip().splitlines()[-1:])
        decide("feature.complete", "complete")
        step("16-completed", journey.wait_until(lambda: (state().get("feature") or {}).get("stage") == "COMPLETED", 60), "the feature")
        step("17-the-name-was-asked-once", asked == ["document.use_cases"], asked)
        author = subprocess.run(["git", "log", "--format=%an", "--reverse"], cwd=project, capture_output=True, text=True, check=False).stdout.split("\n")[0]  # noqa: S603, S607
        step("18-the-persons-own-commit", author == PERSON, author)
        tracked = subprocess.run(["git", "ls-files"], cwd=project, capture_output=True, text=True, check=False).stdout  # noqa: S603, S607
        step("19-none-of-dridhs-files-in-it", ".opencode/" not in tracked, "only the program and its documents are committed")
    except journey.Failed as error:
        print(f"FAILED: {error}", flush=True)
        failed = failed or str(error)
    finally:
        for process in processes:
            process.terminate()
        state_dir = project / ".opencode" / "dridh"
        if failed and state_dir.is_dir():
            shutil.copytree(state_dir / "artifacts", out / "artifacts", dirs_exist_ok=True) if (state_dir / "artifacts").is_dir() else None
            shutil.copy(state_dir / "state" / "dridh.sqlite", out / "dridh.sqlite") if (state_dir / "state" / "dridh.sqlite").is_file() else None
        shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
