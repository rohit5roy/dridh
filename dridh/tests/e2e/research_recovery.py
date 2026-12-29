"""What a person does when research stops, on a real OpenCode server: nothing may look finished, blocked or lost when it is not.

    python tests/e2e/research_recovery.py --opencode BIN --dridh BIN --out DIR

1. The update form opens in a folder where Dridh is not set up.
2. OpenCode is killed while two agents work. Started again, the same questions go on as the same try, with everything found so far.
3. The person stops the research from /dridh-actions: the agents are interrupted and nothing starts. Resumed, it goes on.
4. It ends in a report, no try was lost, and what it used equals OpenCode's own total of its conversations.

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
from chat_journey import Failed, Server, database, wait_until  # noqa: E402

PROVIDER = {"dridhtest": {"name": "Stub (the model boundary only)", "package": "@opencode/ai/providers/openai-compatible", "models": journey.MODELS}}


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("--opencode", "--dridh", "--out"):
        parser.add_argument(name, required=True)
    args = parser.parse_args()
    opencode, dridh, out = (Path(value).resolve() for value in (args.opencode, args.dridh, args.out))
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="dridh-recovery-"))
    home, config, project, plain = work / "home", work / "config", work / "orders", work / "plain"
    for folder in (home, config, project, plain):
        folder.mkdir()
    control, stub_log, stub_port = work / "control.json", out / "stub-provider.jsonl", journey.free_port()
    stub_log.unlink(missing_ok=True)  # an earlier run in the same folder must not answer for this one
    control.write_text(json.dumps({"usage": [1000, 200], "said": journey.SAID, "look_seconds": 12}))
    env = {k: v for k, v in os.environ.items() if k == "PATH" or "PROXY" in k.upper() or "CERT" in k.upper()}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_DISABLE_MODELS_FETCH="1",
               OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD, DRIDH_SEARXNG="off", DRIDH_JOB_POLL_MS="500",
               DRIDH_SITE_RANKS="off", DRIDH_BIN=str(dridh), NO_COLOR="1", LANG="C.UTF-8")
    env["PATH"] = f"{dridh.parent}:{env['PATH']}"
    running: list[subprocess.Popen] = []
    steps: list[dict] = []

    def step(name: str, ok: object, detail: object = "") -> None:
        steps.append({"step": name, "passed": bool(ok), "detail": str(detail)})
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}", flush=True)
        if not ok:
            raise Failed(name)

    def serve() -> tuple[subprocess.Popen, Server]:
        port = journey.free_port()
        log = (out / f"server-{len(running)}.log").open("w")
        process = subprocess.Popen([str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)],  # noqa: S603
                                   env={**env, "OPENCODE_CONFIG_DIR": str(config)}, cwd=str(project), stdout=log, stderr=subprocess.STDOUT)
        running.append(process)
        server = Server(f"http://127.0.0.1:{port}", project)

        def ready() -> bool:
            if socket.socket().connect_ex(("127.0.0.1", port)):
                return False
            status, listed = server.call("GET", "/api/plugin", expect=())
            return status == 200 and "dridh" in json.dumps(listed).lower()

        if not wait_until(ready, 90):
            raise Failed("the OpenCode server did not start")
        return process, server

    def tasks(where: str = "1=1") -> list[tuple]:
        return [tuple(r) for r in database(project).execute(f"SELECT question, attempt, state, opencode_session_id FROM research_task WHERE {where} ORDER BY id")]  # noqa: S608

    def state() -> str:
        return str(database(project).execute("SELECT state FROM research_session WHERE id='RS-001'").fetchone()[0])

    def act(server: Server, session: str, label: str, answer: str) -> None:
        """/dridh-actions, the research's own form, and the choice."""
        server.call("POST", f"/api/session/{session}/command", {"name": "dridh-actions", "text": ""})
        menu = form(server, session, lambda f: f["metadata"].get("kind") == "menu.actions")
        found = next((name for name in options(menu) if "RS-001" in name and label in name), None)
        if found is None:
            raise Failed(f"/dridh-actions offers no {label}: {list(options(menu))}")
        server.reply(session, menu["id"], {"answer": options(menu)[found]})
        control_form = form(server, session, lambda f: f["metadata"].get("kind") == "research.control")
        server.reply(session, control_form["id"], {"answer": answer})
        card = form(server, session, lambda f: f["metadata"].get("kind") == "card.job")
        server.reply(session, card["id"], {"answer": "ok"})

    def form(server: Server, session: str, matches, timeout: float = 60) -> dict:  # type: ignore[no-untyped-def]
        def look() -> dict | None:
            return next((full for f in server.forms(session) for full in [server.form(session, f["id"])] if matches(full)), None)
        found = wait_until(look, timeout)
        if not found:
            raise Failed(f"no such form; there are {[f.get('title') for f in server.forms(session)]}")
        return found

    def options(posted: dict) -> dict[str, str]:
        return {o["label"]: o["value"] for o in posted["fields"][0]["options"]}

    try:
        journey.seed_project(project, env)
        os.environ.update({k: env[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")})
        installed = journey.run([str(dridh), "install", "--config-dir", str(config)], env=env)
        if installed.returncode:
            raise Failed(f"dridh install failed: {installed.stderr[-300:]}")
        PROVIDER["dridhtest"]["settings"] = {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"}
        found = next(config.glob("opencode.json*"))
        found.write_text(json.dumps({**json.loads(found.read_text()), "model": journey.STRONG, "providers": PROVIDER}))
        running.append(subprocess.Popen([sys.executable, str(journey.STUB), str(stub_port), str(stub_log), str(control)],  # noqa: S603
                                        stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT))
        process, server = serve()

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

        # 2 · OpenCode is killed in the middle of the work
        session = journey.ask(server, "Research", journey.SECOND)
        start = form(server, session, lambda f: f["metadata"].get("kind") == "research.start", 120)
        named = {"name": "Rohit Roy"} if any(f["key"] == "name" for f in start["fields"]) else {}
        server.reply(session, start["id"], {"answer": "start", **named})
        at_work = "state='RUNNING' AND role='investigate' AND opencode_session_id<>''"
        step("2-agents-work", wait_until(lambda: len(tasks(at_work)) >= 2, 90), tasks(at_work))
        before = tasks(at_work)
        process.kill()
        process.wait(20)
        process, server = serve()
        again = wait_until(lambda: (now := tasks(at_work)) and {t[0] for t in now} >= {t[0] for t in before} and not {t[3] for t in now} & {t[3] for t in before} and now, 200)
        step("2a-the-same-questions-go-on", again and all(t[1] == 1 for t in again), f"new conversations, still the first try: {again or tasks()}")

        # 3 · stopped by the person, then resumed
        act(server, session, "Stop", "stop")
        step("3-stopped", wait_until(lambda: state() == "PAUSED" and not tasks("state='RUNNING'"), 60), f"{state()}, nothing runs")
        count = len(tasks("opencode_session_id<>''"))
        step("3a-nothing-starts", not wait_until(lambda: len(tasks("opencode_session_id<>''")) > count or tasks("state='RUNNING'"), 25, 2), "also not after a while")
        act(server, session, "Resume", "resume")
        step("3b-resumed", wait_until(lambda: state() == "RUNNING" and tasks("state='RUNNING'"), 60), f"{state()}: {tasks("state='RUNNING'")}")

        # 4 · it ends as if nothing had happened
        form(server, session, lambda f: f["metadata"].get("kind") == "research.report", 300)
        tried = {row[0]: row[1] for row in database(project).execute("SELECT question, MAX(attempt) FROM research_task WHERE role='investigate' GROUP BY question")}
        step("4-no-try-was-lost", tried and set(tried.values()) == {1}, tried)
        def counted() -> tuple[float, float, int]:
            _, listed = server.call("GET", "/api/session?limit=100")
            mine = [x for x in (listed or {}).get("data", []) if str(x.get("title")).startswith("RS-001")]  # type: ignore[union-attr]
            theirs = sum(sum((x.get("tokens") or {}).get(k) or 0 for k in ("input", "output", "reasoning")) for x in mine)
            ours = database(project).execute("SELECT COALESCE(SUM(amount), 0) FROM research_usage WHERE session_id='RS-001' AND kind='tokens'").fetchone()[0]
            return ours, theirs, len(mine)

        # The report form can appear before the final Reviewer turn finishes and reports its tokens.
        wait_until(lambda: (c := counted())[0] and abs(c[0] - c[1]) <= 0.02 * c[1], 15, 0.5)
        ours, theirs, count = counted()
        step("4a-everything-used-is-counted", ours and abs(ours - theirs) <= 0.02 * theirs, f"Dridh {ours:g}, OpenCode {theirs:g} tokens in {count} conversations")
        return 0
    except Failed as error:
        print(f"stopped: {error}", flush=True)
        return 1
    finally:
        for one in reversed(running):
            one.terminate()
        (out / "steps.json").write_text(json.dumps(steps, indent=1))
        print(f"{sum(s['passed'] for s in steps)} of {len(steps)} steps passed")


if __name__ == "__main__":
    sys.exit(main())
