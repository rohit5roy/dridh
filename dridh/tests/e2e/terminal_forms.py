"""Answer Dridh's forms with the keyboard in OpenCode's real terminal app, as a person does.

    python tests/e2e/terminal_forms.py --opencode BIN --dridh BIN --out DIR

A real `opencode serve` with Dridh installed, a scripted model and the terminal app in tmux, at 80x24: the smallest size the
forms are made for, where a form does not scroll and anything too tall hides the choices. The server's API says what was
recorded; the screen says what the person saw. Exits 1 when a step fails; every screen is kept in DIR.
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

CHOICES = ("Start research with this plan", "Use equal weights", "Change the plan", "Show the full plan", "Cancel research")
FULL_PLAN = "Show the full plan"
LONG = [f"Question {n}: how does each queue library handle case {n} (retries, delays, ordering and failure reporting) in a small service?"
        for n in range(1, 13)]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--opencode", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    opencode, dridh, out = Path(args.opencode).resolve(), Path(args.dridh).resolve(), Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="dridh-terminal-"))
    home, config, project, control = work / "home", work / "config", work / "orders", work / "control.json"
    for folder in (home, config, project):
        folder.mkdir()
    control.write_text("{}")
    stub_port, port = journey.free_port(), journey.free_port()
    env = {name: value for name, value in os.environ.items() if "PROXY" in name.upper() or "CERT" in name.upper() or name == "PATH"}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_CONFIG_DIR=str(config),
               OPENCODE_DISABLE_MODELS_FETCH="1", OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD,
               OPENCODE_PASSWORD=journey.PASSWORD, DRIDH_SEARXNG="off", DRIDH_RESEARCH_BRIEF="wait", DRIDH_BIN=str(dridh),
               LANG="C.UTF-8", TERM="xterm-256color")
    env["PATH"] = f"{dridh.parent}:{env['PATH']}"
    sock, running, failed = f"dridh-forms-{port}", [], []

    def tmux(*command: str) -> str:
        return subprocess.run(["tmux", "-L", sock, *command], env=env, capture_output=True, text=True, check=False).stdout  # noqa: S603, S607

    def screen() -> str:
        return tmux("capture-pane", "-t", "forms", "-p")

    def step(name: str, passed: object, detail: str) -> None:
        (out / f"{name}.txt").write_text(screen())
        print(f"{'PASS' if passed else 'FAIL'} {name}: {detail}", flush=True)
        if not passed:
            failed.append(name)

    def shown(*texts: str, timeout: float = 30) -> bool:
        return journey.wait_until(lambda: all(text in screen() for text in texts), timeout)

    def choose(label: str) -> None:
        """Press the number the form shows beside a choice, as a person does."""
        found = journey.wait_until(lambda: re.search(rf"(\d)\. {re.escape(label)}", screen()), 15)
        tmux("send-keys", "-t", "forms", found.group(1) if found else "?")

    def state() -> str:
        return journey.database(project).execute("SELECT state FROM research_session WHERE id='RS-001'").fetchone()[0]

    try:
        journey.seed_project(project, env)
        os.environ.update({name: env[name] for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "DRIDH_RESEARCH_BRIEF")})
        from dridh.approvals import decisions

        decisions.remember("Ada")  # the name was given before: a decision is the choice alone
        installed = journey.run([str(dridh), "install", "--config-dir", str(config)], env=env)
        if installed.returncode:
            raise SystemExit(f"dridh install failed: {installed.stderr[-400:]}")
        path = next(config.glob("opencode.json*"))
        path.write_text(json.dumps({**json.loads(path.read_text()), "model": "dridhtest/scripted", "providers": {"dridhtest": {
            "name": "Scripted model", "package": "@opencode/ai/providers/openai-compatible",
            "settings": {"baseURL": f"http://127.0.0.1:{stub_port}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
            "models": {"scripted": {"name": "Scripted"}}}}}))
        running.append(subprocess.Popen([sys.executable, str(journey.STUB), str(stub_port), str(work / "stub.jsonl"), str(control)],  # noqa: S603
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        with (out / "server.log").open("w") as log:
            running.append(subprocess.Popen([str(opencode), "serve", "--hostname", "127.0.0.1", "--port", str(port)], env=env,  # noqa: S603
                                            cwd=project, stdout=log, stderr=subprocess.STDOUT))
        server = journey.Server(f"http://127.0.0.1:{port}", project)
        journey.wait_until(lambda: socket.socket().connect_ex(("127.0.0.1", port)) == 0, 60)
        journey.wait_until(lambda: "dridh" in json.dumps(server.call("GET", "/api/plugin", expect=())[1]).lower(), 60)

        # The terminal is open on the chat before the plan exists, as it is for a person.
        chat = journey.open_coordinator(server, "Research")
        tmux("new-session", "-d", "-s", "forms", "-x", "80", "-y", "24",
             f"cd {project} && {opencode} --server http://127.0.0.1:{port} --session {chat}")
        step("0-terminal-open", shown("ROUTE_DONE", timeout=90), "the chat is open and nothing waits")
        journey.BRIEF = {**journey.BRIEF, "questions": LONG}
        journey.seed_plan(project)
        server.call("POST", f"/api/session/{chat}/prompt", {"text": 'ROUTE:{"calls": [], "reply": "again"}'})

        step("1-form-appears-live", shown("Start research with this plan", timeout=60), "a form posted while the terminal is open shows in it")
        journey.wait_until(lambda: all(choice in screen() for choice in CHOICES), 15)  # a toast may cover them for a moment
        step("2-every-choice-on-screen", all(choice in screen() for choice in CHOICES), "a plan of twelve long questions leaves every choice visible")

        choose(FULL_PLAN)
        step("3-full-plan", shown("(1 of ", "Next page"), "the full plan opens as pages")
        tmux("send-keys", "-t", "forms", "Enter")
        step("4-next-page", shown("(2 of ", "Back to the decision"), "Enter turns the page, and the way back is on screen")
        tmux("send-keys", "-t", "forms", "Escape")
        step("5-esc-returns", shown("Start research with this plan"), "closing a page returns to the decision")

        tmux("send-keys", "-t", "forms", "Escape")
        journey.wait_until(lambda: not server.forms(chat), 15)
        step("6-esc-decides-nothing", not server.forms(chat) and state() == "BRIEFING", "closing the decision records nothing")
        tmux("send-keys", "-t", "forms", "-l", "/dridh-decisions")
        shown("What waits for your decision", timeout=10)
        tmux("send-keys", "-t", "forms", "Enter")
        if not shown("Start research with this plan", timeout=5):  # the first Enter only completed the command's name
            tmux("send-keys", "-t", "forms", "Enter")
        step("7-the-decision-comes-back", shown("Start research with this plan"), "/dridh-decisions shows it again")

        choose("Start research with this plan")
        step("8-one-key-starts-it", journey.wait_until(lambda: state() == "OPEN", 30), "one key on Start research started it")

        def last_choice() -> str:
            """The last choice of the open form, by the server: when it is on screen with the footer, so are all before it."""
            waiting = server.forms(chat)
            options = server.form(chat, waiting[0]["id"])["fields"][0].get("options") if waiting else None
            return f"{len(options)}. {options[-1]['label']}" if options else ""

        def fits(timeout: float = 30) -> bool:
            return journey.wait_until(lambda: (last := last_choice()) and last in screen() and "esc dismiss" in screen(), timeout)

        def command(name: str, *texts: str) -> bool:
            tmux("send-keys", "-t", "forms", "-l", name)
            journey.wait_until(lambda: name in screen(), 10)
            time.sleep(1)
            tmux("send-keys", "-t", "forms", "Enter")
            if shown(*texts, timeout=6):
                return True
            tmux("send-keys", "-t", "forms", "Enter")
            return shown(*texts)

        # A form that is posted while the person types waits until they stop: their Enter must never answer it.
        journey.seed_plan_for(project, "Which job queue libraries retry a failed job?")
        server.call("POST", f"/api/session/{chat}/prompt", {"text": 'ROUTE:{"calls": [], "reply": "again"}'})
        interrupted, posted_at = False, 0.0
        for _ in range(160):  # until well after the form was posted
            tmux("send-keys", "-t", "forms", "-l", "a")
            time.sleep(0.25)
            interrupted = interrupted or "Start research with this plan" in screen()
            if not posted_at and server.forms(chat):
                posted_at = time.monotonic()
            if posted_at and time.monotonic() - posted_at > 5:
                break
        step("8b-not-while-typing", posted_at and not interrupted, "a form posted while the person types does not come up")
        step("8c-after-typing", shown("Start research with this plan", timeout=15), "it comes up once they stop")
        tmux("send-keys", "-t", "forms", "Escape")
        journey.wait_until(lambda: not server.forms(chat), 15)
        tmux("send-keys", "-t", "forms", "C-u")
        time.sleep(1)

        # Agreed somewhere else (the command line) while its form is open here: the form goes, and the keyboard is the person's again.
        second = journey.seed_plan_for(project, "Which job queue libraries run on a small AWS budget?")
        server.call("POST", f"/api/session/{chat}/prompt", {"text": 'ROUTE:{"calls": [], "reply": "again"}'})
        appeared = shown("Start research with this plan", timeout=60)
        agreed = journey.run([str(dridh), "research", "agree", second, "--by", "Ada", "--project", str(project)], env=env)
        gone = journey.wait_until(lambda: not server.forms(chat) and "Start research with this plan" not in screen(), 20)
        step("8a-decided-elsewhere", appeared and agreed.returncode == 0 and gone, "a plan agreed on the command line takes its form away")

        # The longest lists: the menu, 64 settings, a dossier with a note, and a design's checklist.
        command("/dridh-actions", "What would you like to do?")
        step("9-menu-fits", fits(), f"the menu, to its last choice ({last_choice()})")
        menu = server.form(chat, server.forms(chat)[0]["id"])["fields"][0]["options"]
        server.reply(chat, server.forms(chat)[0]["id"], {"answer": next(o["value"] for o in menu if o["label"] == "Change a setting")})
        shown("Research (")
        step("10-settings-by-area", fits(), f"the settings' areas, to the last choice ({last_choice()})")
        areas = server.form(chat, server.forms(chat)[0]["id"])["fields"][0]["options"]
        server.reply(chat, server.forms(chat)[0]["id"], {"answer": next(o["value"] for o in areas if o["label"].startswith("Research ("))})
        shown("Back to the areas")
        step("11-one-area-fits", fits(), f"one area's settings, to the last choice ({last_choice()})")
        tmux("send-keys", "-t", "forms", "Escape")
        journey.wait_until(lambda: not server.forms(chat), 15)

        journey.seed_dossier(project, "Does enqueue() keep jobs in memory?")  # its Report Writer has nothing to write: the card says so
        server.call("POST", f"/api/session/{chat}/prompt", {"text": 'ROUTE:{"calls": [], "reply": "again"}'})
        shown("was not finished", timeout=60)
        step("12-dossier-fits", fits() and "was not finished" in screen(), f"the dossier's card with a note, to its last choice ({last_choice()})")
        tmux("send-keys", "-t", "forms", "Escape")
        journey.wait_until(lambda: not server.forms(chat), 15)

        from planner_test_helpers import seed_approved_baseline

        seed_approved_baseline(project, feature="order-intake", design_approved=False)
        server.call("POST", f"/api/session/{chat}/prompt", {"text": 'ROUTE:{"calls": [], "reply": "again"}'})
        shown("Check it and approve", timeout=60)
        choose("Check it and approve")
        journey.wait_until(lambda: any(f["metadata"].get("followup") == "ticks" for f in server.forms(chat)), 20)
        pages = server.form(chat, server.forms(chat)[0]["id"])["fields"]
        whole = True
        for page in pages:
            whole = whole and shown(f"{len(page['options'])}. [ ]", "esc dismiss", timeout=15)
            tmux("send-keys", "-t", "forms", "Enter")  # tick the first of the page
            shown("1. [✓]", timeout=5)
            tmux("send-keys", "-t", "forms", "Tab")
        step("13-checklist-fits", whole, f"{sum(len(p['options']) for p in pages)} items on {len(pages)} pages, each to its last item")
        shown("enter submit", timeout=10)
        tmux("send-keys", "-t", "forms", "Enter")
        by_person = "SELECT count(*) FROM review_checklist_item WHERE checked=1 AND checked_by LIKE 'human:%'"
        ticked = journey.wait_until(lambda: journey.database(project).execute(by_person).fetchone()[0] == len(pages), 40)
        step("14-ticks-recorded", ticked, "one item ticked on every page, all recorded")

        # The home screen, before any chat: what a person sees first. A command that needs OpenCode's key screen or a form opens
        # it (it used to say where to look, and named a menu the terminal does not have).
        def command(words: str) -> None:
            tmux("send-keys", "-t", "forms", "-l", words)
            shown(words, timeout=10)
            time.sleep(1)  # the list of commands follows the words typed
            tmux("send-keys", "-t", "forms", "Enter")

        tmux("kill-session", "-t", "forms")
        tmux("new-session", "-d", "-s", "forms", "-x", "120", "-y", "40", f"cd {project} && {opencode} --server http://127.0.0.1:{port}")
        shown("Ask anything", "dridh \u00b7", timeout=60)  # Dridh's own line: its commands are there
        if shown("What's new in", timeout=5):  # OpenCode's own window at its first start
            tmux("send-keys", "-t", "forms", "Escape")
            journey.wait_until(lambda: "What's new in" not in screen(), 10)
        before = {item["id"] for item in server.call("GET", "/api/session")[1]["data"]}
        command("/dridh-jev-key")
        shown("Connect an integration", timeout=15)
        tmux("send-keys", "-t", "forms", "-l", "dridh")  # what the notice says to type: the list is long
        found = shown("Dridh: Jev evaluator", timeout=15)
        tmux("send-keys", "-t", "forms", "Enter")
        opened = found and shown("Jev API key", timeout=15)
        step("15-key-screen-opens", opened, "/dridh-jev-key opens OpenCode's key screen, with Dridh's evaluator in it")
        tmux("send-keys", "-t", "forms", "Escape")
        time.sleep(1)
        command("/dridh-update")
        if not shown("Update Dridh now", timeout=5):  # the first Enter only completed the command's name
            tmux("send-keys", "-t", "forms", "Enter")
        opened = shown("Update Dridh now", "Not now", timeout=30)
        after = {item["id"] for item in server.call("GET", "/api/session")[1]["data"]}
        step("16-update-form-opens", opened and len(after - before) == 1, "/dridh-update opens its form, in a new chat when none is open")
    finally:
        tmux("kill-server")
        for process in running:
            process.terminate()
        shutil.rmtree(work, ignore_errors=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
