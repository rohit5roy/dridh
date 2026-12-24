"""What a person does when research stops, on a real OpenCode server: nothing may look finished, blocked or lost when it is not.

    python tests/e2e/research_recovery.py --opencode BIN --dridh BIN --out DIR

1. The update form opens in a folder where Dridh is not set up.
2. "Change the plan" asks what to change, once; the plan is not posted again until it is a new revision, and the
   Coordinator gets the words.
3. The Researcher's conversation goes on while Dridh is not looking (a server without its plugin). Afterwards the usage
   equals OpenCode's own total, and the research does not pause.
4. Interrupted research, resumed from /dridh-actions: the Coordinator is told to hand it back.

Exits 1 when a step fails.
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import chat_journey as journey  # noqa: E402
from chat_journey import ACTOR, Failed, Server, database, wait_until  # noqa: E402

PROVIDER = {"dridhtest": {"name": "Stub (the model boundary only)", "package": "@opencode/ai/providers/openai-compatible",
                          "models": {"scripted": {"name": "Scripted"}}}}


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("--opencode", "--dridh", "--out"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    opencode, dridh, out = (Path(value).resolve() for value in (args.opencode, args.dridh, args.out))
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="dridh-recovery-"))
    home, config, bare, project, plain = work / "home", work / "config", work / "bare-config", work / "orders", work / "plain"
    for folder in (home, config, bare, project, plain):
        folder.mkdir()
    control, stub_log, stub_port = work / "control.json", out / "stub-provider.jsonl", journey.free_port()
    stub_log.unlink(missing_ok=True)  # an earlier run in the same folder must not answer for this one
    control.write_text(json.dumps({"usage": [1000, 200]}))
    env = {k: v for k, v in os.environ.items() if k == "PATH" or "PROXY" in k.upper() or "CERT" in k.upper()}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_DISABLE_MODELS_FETCH="1",
               OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD, DRIDH_SEARXNG="off", DRIDH_JOB_POLL_MS="500",
               DRIDH_RESEARCH_BRIEF="wait", DRIDH_BIN=str(dridh), NO_COLOR="1", LANG="C.UTF-8")
    env["PATH"] = f"{dridh.parent}:{env['PATH']}"
    running: list[subprocess.Popen] = []
    steps: list[dict] = []

    def step(name: str, ok: object, detail: object = "") -> None:
        steps.append({"step": name, "passed": bool(ok), "detail": str(detail)})
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
        if not ok:
            raise Failed(name)

    def serve(settings: Path, *, plugin: bool) -> tuple[subprocess.Popen, Server]:
        port = journey.free_port()
        log = (out / f"server-{len(running)}.log").open("w")
        process = subprocess.Popen([str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)],  # noqa: S603
                                   env={**env, "OPENCODE_CONFIG_DIR": str(settings)}, cwd=str(project), stdout=log, stderr=subprocess.STDOUT)
        running.append(process)
        server = Server(f"http://127.0.0.1:{port}", project)

        def ready() -> bool:
            if socket.socket().connect_ex(("127.0.0.1", port)):
                return False
            status, listed = server.call("GET", "/api/plugin", expect=())
            return status == 200 and (not plugin or "dridh" in json.dumps(listed).lower())

        if not wait_until(ready, 90):
            raise Failed("the OpenCode server did not start")
        return process, server

    def say(server: Server, session: str, text: str) -> None:
        before = totals(server, session)
        server.call("POST", f"/api/session/{session}/prompt", {"text": text})
        if not wait_until(lambda: totals(server, session) != before and idle(server, session), 90):
            raise Failed(f"no reply to {text[:60]!r}")

    def info(server: Server, session: str) -> dict:
        _, data = server.call("GET", f"/api/session/{session}")
        return dict((data or {}).get("data") or data or {})  # type: ignore[union-attr]

    def idle(server: Server, session: str) -> bool:
        time = info(server, session).get("time") or {}
        return bool(time.get("idle")) and time["idle"] >= (time.get("busy") or 0)

    def totals(server: Server, session: str) -> float:
        """What Dridh counts (cache reads apart), from OpenCode's own total of the conversation."""
        tokens = info(server, session).get("tokens") or {}
        return sum(tokens.get(k) or 0 for k in ("input", "output", "reasoning")) + ((tokens.get("cache") or {}).get("write") or 0)

    def coordinator(server: Server, title: str) -> str:
        session = journey.open_coordinator(server, title)
        if not wait_until(lambda: idle(server, session), 90):
            raise Failed("the Coordinator's turn did not end")
        return session

    def form(server: Server, session: str, matches, timeout: float = 60) -> dict:  # type: ignore[no-untyped-def]
        def look() -> dict | None:
            return next((full for f in server.forms(session) for full in [server.form(session, f["id"])] if matches(full)), None)
        found = wait_until(look, timeout)
        if not found:
            raise Failed(f"no such form; there are {[f.get('title') for f in server.forms(session)]}")
        return found

    def options(posted: dict) -> dict[str, str]:
        return {o["label"]: o["value"] for o in posted["fields"][0]["options"]}

    def prompts(text: str) -> list[dict]:
        return [e for e in map(json.loads, stub_log.read_text().splitlines()) if text in json.dumps(e)]

    try:
        journey.seed_project(project, env)
        os.environ.update({k: env[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "DRIDH_RESEARCH_BRIEF")})
        journey.seed_plan(project)
        installed = journey.run([str(dridh), "install", "--config-dir", str(config)], env=env)
        if installed.returncode:
            raise Failed(f"dridh install failed: {installed.stderr[-300:]}")
        PROVIDER["dridhtest"]["settings"] = {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"}
        found = next(config.glob("opencode.json*"))
        found.write_text(json.dumps({**json.loads(found.read_text()), "model": "dridhtest/scripted", "providers": PROVIDER}))
        (bare / "opencode.json").write_text(json.dumps({"model": "dridhtest/scripted", "providers": PROVIDER}))
        running.append(subprocess.Popen([sys.executable, str(journey.STUB), str(stub_port), str(stub_log), str(control)],  # noqa: S603
                                        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        process, server = serve(config, plugin=True)

        # 1 · updating Dridh is about the program: it works in a folder that is not a Dridh project
        elsewhere = Server(server.base, plain)
        _, made = elsewhere.call("POST", "/api/session", {"title": "Any folder"})
        chat = str(made["data"]["id"])  # type: ignore[index]

        def update_form() -> dict | None:  # the plugin starts in the folder with its first request
            status, _ = elsewhere.call("POST", f"/api/session/{chat}/command", {"name": "dridh-update", "text": ""}, expect=())
            if status >= 400:
                return None
            return wait_until(lambda: next((elsewhere.form(chat, f["id"]) for f in elsewhere.forms(chat)), None), 15)

        posted = wait_until(update_form, 60, 1)
        step("1-update-form-without-a-project", posted and "updates" in posted["title"] and "Update Dridh now (a safe release only)" in options(posted),
             f"{posted and posted.get('title')}; nothing was set up: {not (plain / '.opencode').exists()}")
        answer = {"answer": options(posted)["Not now"], **({"name": "Rohit Roy"} if len(posted["fields"]) > 1 else {})}
        elsewhere.reply(chat, posted["id"], answer)
        step("1a-not-now-is-recorded", wait_until(lambda: not elsewhere.forms(chat), 20), "no error and no second form")

        # 2 · change the plan: what to change is asked with it, and the old plan is not posted again
        session = coordinator(server, "Research")
        plan = form(server, session, lambda f: f["metadata"].get("kind") == "research.plan")
        named = {"name": "Rohit Roy"} if any(f["key"] == "name" for f in plan["fields"]) else {}
        server.reply(session, plan["id"], {"answer": "change", **named})
        ask = form(server, session, lambda f: f["metadata"].get("followup") == "reason")
        step("2-what-should-change", "What should change?" in ask["fields"][0]["title"], ask["fields"][0]["title"])
        server.reply(session, ask["id"], {"reason": "Leave out anything that needs AWS."})
        told = wait_until(lambda: prompts("Leave out anything that needs AWS."), 60)
        step("2a-the-coordinator-has-the-words", told, "it need not ask the person again")
        wait_until(lambda: idle(server, session), 30)
        again = wait_until(lambda: [f for f in server.forms(session) if f["metadata"].get("kind") == "research.plan"], 8)
        step("2b-the-old-plan-is-not-posted-again", not again, "the Researcher revises it first")

        # 3 · the Researcher works; then its conversation goes on where Dridh does not see it
        journey.change_plan(project, "RS-001")
        with journey_store(project) as connection:
            from dridh.research import brief

            brief.decide(connection, "RS-001", "AGREED", actor="human:Rohit Roy", source="CLI")
        _, made = server.call("POST", "/api/session", {"title": "Researcher"})
        researcher = str(made["data"]["id"])  # type: ignore[index]
        server.call("POST", f"/api/session/{researcher}/agent", {"agent": "dridh/researcher"})
        work_on = "ROUTE:" + json.dumps({"calls": [{"tool": "research", "operation": "research.status", "payload": {"session_id": "RS-001"}},
                                                   {"tool": "research", "operation": "research.checkpoint", "payload": {"session_id": "RS-001", "found": "Two are maintained.", "left": "Which fit."}}],
                                         "reply": "done"})

        def counted() -> tuple[float, int]:
            db = database(project)
            used = db.execute("SELECT COALESCE(SUM(amount), 0) FROM research_usage WHERE session_id='RS-001' AND kind='tokens'").fetchone()[0]
            return used, db.execute("SELECT count(*) FROM research_usage WHERE session_id='RS-001' AND detail LIKE 'usage events may%'").fetchone()[0]

        # its model was not named to the person yet: Dridh stops the first call and records who receives the research
        server.call("POST", f"/api/session/{researcher}/prompt", {"text": work_on})
        wait_until(lambda: database(project).execute("SELECT 1 FROM research_session_event WHERE event='disclosed'").fetchone()
                   and idle(server, researcher), 60)
        say(server, researcher, work_on)
        first = wait_until(lambda: counted()[0] == totals(server, researcher) and counted(), 20)
        step("3-every-step-counted", first, f"Dridh {counted()[0]:g}, OpenCode {totals(server, researcher):g} tokens")
        process.terminate()
        process.wait(20)
        process, server = serve(bare, plugin=False)
        server.call("POST", f"/api/session/{researcher}/agent", {"agent": "build"})
        say(server, researcher, "Said while Dridh was away")
        whole = totals(server, researcher)
        process.terminate()
        process.wait(20)
        process, server = serve(config, plugin=True)
        step("3a-something-was-missed", whole > counted()[0], f"Dridh {counted()[0]:g}, OpenCode {whole:g} tokens")
        server.call("POST", f"/api/session/{researcher}/agent", {"agent": "dridh/researcher"})
        say(server, researcher, work_on)
        settled = wait_until(lambda: counted()[0] == totals(server, researcher), 20)
        step("3b-the-missed-use-is-counted", settled and counted()[1] == 0, f"Dridh {counted()[0]:g}, OpenCode {totals(server, researcher):g} tokens")
        state = database(project).execute("SELECT state, pause_reason FROM research_session WHERE id='RS-001'").fetchone()
        step("3c-research-is-not-paused", tuple(state) == ("OPEN", None), tuple(state))

        shown = journey.run([str(dridh), "ui", "research-view", "RS-001", "--project", str(project)], env=env).stdout
        step("3d-a-cost-of-nothing-is-explained", "reports none (a subscription or a free model)" in shown, "the cost limit is not shown as if it protected anything")

        kept = [json.loads(r[0]).get("busy") for r in database(project).execute(
            "SELECT detail_json FROM research_signal WHERE type='session.execution.started' AND seq IS NOT NULL ORDER BY id DESC LIMIT 1")]
        step("3e-the-turn-is-known-by-its-start", kept == [info(server, researcher)["time"]["busy"]],
             "OpenCode names the same start after the turn as when it began: an end can be paired although events were missed")

        # 4 · interrupted research goes on from /dridh-actions
        with journey_store(project) as connection:
            from dridh.research import sessions

            sessions.pause(connection, "RS-001", "interrupted", ACTOR)
        session = coordinator(server, "Resume it")
        server.call("POST", f"/api/session/{session}/command", {"name": "dridh-actions", "text": ""})
        menu = form(server, session, lambda f: f["metadata"].get("kind") == "menu.actions")
        label = next((name for name in options(menu) if "research RS-001" in name), None)
        step("4-actions-offer-resume", label and label.startswith("Resume"), label)
        server.reply(session, menu["id"], {"answer": options(menu)[label]})
        control_form = form(server, session, lambda f: f["metadata"].get("kind") == "research.control")
        server.reply(session, control_form["id"], {"answer": "resume"})
        told = wait_until(lambda: prompts("Continue RS-001: hand the same session to the Researcher now."), 90)
        step("4a-the-coordinator-is-told-to-go-on", told, "resuming does not end at a card that says done")
        state = database(project).execute("SELECT state FROM research_session WHERE id='RS-001'").fetchone()[0]
        step("4b-it-is-open", state == "OPEN", state)
        return 0
    except Failed as error:
        print(f"stopped: {error}", flush=True)
        return 1
    finally:
        for one in reversed(running):
            one.terminate()
        (out / "steps.json").write_text(json.dumps(steps, indent=1))
        print(f"{sum(s['passed'] for s in steps)} of {len(steps)} steps passed")


def journey_store(project: Path):  # type: ignore[no-untyped-def]
    """A write transaction on the project's records, closed at the end."""
    import contextlib

    from dridh.state.store import StateStore
    from dridh.workspace.layout import open_workspace

    @contextlib.contextmanager
    def opened():  # type: ignore[no-untyped-def]
        info = open_workspace(project)
        with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
            yield connection
    return opened()


if __name__ == "__main__":
    sys.exit(main())
