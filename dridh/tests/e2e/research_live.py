"""One whole research with real models in a real OpenCode, answered as a person would answer. It is not a test of CI: it costs model calls.

    python tests/e2e/research_live.py --opencode BIN --dridh BIN --out DIR [--case code|web|four|double-refund|...] [--minutes N]

The cases with known answers (dridh research benchmark list) are scored at the end.

Only two models are ever used, both free of cost here: ``opencode-go/iceman-contributor-free`` (small) and ``opencode-go/beam-contributor`` (strong),
with Jev 1.16. They may learn from what they are sent, so every case is made up and neutral. A request to any other model fails the run.
``--model`` uses one other model in both roles, which may cost money: only when the person who pays for it said so.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import chat_journey as journey  # noqa: E402
from chat_journey import Server, git, run, wait_until  # noqa: E402

SMALL, STRONG = "opencode-go/iceman-contributor-free", "opencode-go/beam-contributor"
QUEUE = '''"""Sends the jobs of the orders service."""
import time

jobs = []


def add(job):
    jobs.append(job)


def deliver(job, send):
    send(job["to"], job["body"])
    job["done"] = True


def work(send, tries=3):
    """Send every open job. A job whose sending fails is tried again."""
    for job in list(jobs):
        for attempt in range(tries):
            try:
                deliver(job, send)
                break
            except TimeoutError:
                time.sleep(attempt)
'''
TEST = '''from orders.queue import add, jobs, work


def test_a_job_is_sent():
    sent = []
    add({"to": "a", "body": "hello"})
    work(lambda to, body: sent.append(to))
    assert sent == ["a"]
'''
README = "# Orders\n\nJobs are sent exactly once: `work()` sends every open job and marks it as done.\n"
CASES = {
    "code": {"ask": "research this please: can our queue send the same job twice?? need to know if we fix it or replace it",
             "answers": {"Which part": "the sending and the retry", "understand it or change": "I want to fix it if it is small", "respect": "no new services", "decide": "fix it or replace it"}},
    "web": {"ask": "research: compare open source job queues for a small python service that runs on our own server. I will pick one this week",
            "answers": {"able to do": "retries, and jobs that run later", "rules an option out": "it needs a paid licence, or it is no longer maintained", "How big": "one server, about 5,000 jobs a day",
                        "matters most": "little to run and look after", "respect": "Python 3.12, no cloud service", "decide": "which one to use"}},
    "four": {"ask": "research for me: is there a market for a hosted job queue for small python teams, who are the competitors, can two people build it in half a year, and is PostgreSQL good enough as its base?",
             "answers": {"decide": "whether we start building it"}},
}
LONG = """# A job queue for our orders service

We run a small orders service in Python on our own server. Three people work on it. We want to know whether to build a job queue ourselves or use one that exists, and what follows from that.

## 1. Background

About 5,000 jobs a day, 20,000 in December. Jobs send mails, write invoices and call the parcel service.

## 2. Users and needs

### 2.1 The team

Three developers, none of them on call at night.

### 2.2 The shop staff

They want to see which jobs failed and to start them again.

## 3. Options

### 3.1 Libraries for Python

Which open source libraries can do it?

### 3.2 Servers

Which stand-alone queue servers can do it?

### 3.3 PostgreSQL

We have PostgreSQL 16 already. Can it be the queue?

## 4. What it must do

Retries with a growing pause, jobs that run later, and no job lost when the process stops. No paid licence, and it must be maintained.

## 5. Reliability

What happens to a running job when the server restarts? Can a job run twice?

## 6. Speed

Is it fast enough for ten times our load?

## 7. Running it

How much work is it to run, watch and update?

## 8. Security

Known security problems of each, and how fast they were fixed.

## 9. Cost of building it ourselves

How many weeks does it take to build and test?

## 10. Moving over

How do we move without losing jobs?

## 11. Risks

What can go wrong, and what reduces it?

## 12. Sources

Use official documentation, release notes and issue trackers. No marketing pages as proof.

## 13. Evidence rules

Every price and every version has a link and a date. Say how sure each statement is.

## 14. Deliverables

The report must include: 1. a summary for the shop owner, 2. a table of the options, 3. a list of risks, 4. a plan for the first three months.

## 15. Questions the report must answer

1. Build or use one that exists? 2. Which one? 3. What do we do first? 4. When would we change our mind?

## 16. Final verdict

End with one of BUILD, USE AN EXISTING ONE or WAIT, and say why.

### 16.1 Roadmap

Weeks 1 to 4, weeks 5 to 8, weeks 9 to 12.
"""
CASES["long"] = {"ask": f"research this:\n\n{LONG}", "answers": {"decide": "whether to build it or use one", "able to do": "retries and jobs that run later", "rules an option out": "a paid licence",
                                                                  "How big": "one server, about 5,000 jobs a day", "matters most": "little to run", "respect": "our own server"}}
KNOWN = {path.stem: json.loads(path.read_text()) for path in sorted((Path(__file__).resolve().parents[2] / "src/dridh/research/benchmark_corpus").glob("*.json"))}
CASES.update({name: {"ask": f"research this: {known['question']}", "files": known["files"], "answers": {"decide": "what we change next"}} for name, known in KNOWN.items()})


journey.PASSWORD = os.environ.get("DRIDH_LIVE_PASSWORD") or journey.PASSWORD  # set it to look into the run from outside


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("--opencode", "--dridh", "--out"):
        parser.add_argument(name, required=True)
    parser.add_argument("--case", choices=sorted(CASES), default="code")
    parser.add_argument("--minutes", type=float, default=30)
    parser.add_argument("--searxng", default="", help="a SearXNG to search with (JSON enabled); without it, Dridh runs its own")
    parser.add_argument("--model", default="", help="this one in both roles instead (provider/model), while the provider limits the others; it may cost money")
    parser.add_argument("--change", default="", help="ask once for this change of the text before the report is approved")
    parser.add_argument("--iceman-only", action="store_true", help="the small model in both roles, while the provider limits the strong one")
    parser.add_argument("--plan-only", action="store_true", help="stop when the plan waits for the person")
    parser.add_argument("--resume", default="", help="the work folder of an earlier run: OpenCode starts again there and the research goes on")
    args = parser.parse_args()
    global SMALL, STRONG
    before = {SMALL, STRONG} if args.resume else set()  # what the run was started with stays in its records
    if args.model:
        SMALL = STRONG = args.model
    elif args.iceman_only:
        STRONG = SMALL
    opencode, dridh, out, case = Path(args.opencode).resolve(), Path(args.dridh).resolve(), Path(args.out).resolve(), CASES[args.case]
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.resume) if args.resume else Path(tempfile.mkdtemp(prefix="dridh-live-"))
    home, project = work / "home", work / "orders"
    (home / ".config" / "opencode").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "OPENCODE_API_KEY") or "PROXY" in k.upper() or "CERT" in k.upper()}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"), XDG_STATE_HOME=str(home / ".local/state"),
               XDG_CACHE_HOME=str(home / ".cache"), OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD, DRIDH_BIN=str(dridh), NO_COLOR="1", LANG="C.UTF-8")
    env["PATH"] = f"{dridh.parent}:{opencode.parent}:{env['PATH']}"
    steps = [[str(dridh), "install"]]  # an earlier run gets the newest Dridh, as an update would bring it
    if not args.resume:
        ours = {"orders/queue.py": QUEUE, "tests/test_queue.py": TEST, "README.md": README, "orders/__init__.py": ""}
        for name, text in case.get("files", ours).items():
            (project / name).parent.mkdir(parents=True, exist_ok=True)
            (project / name).write_text(text)
        git(project, "init", "-q", "-b", "main")
        git(project, "add", ".")
        git(project, "commit", "-q", "-m", "The orders service")
        (home / ".config" / "opencode" / "opencode.json").write_text(json.dumps({"model": STRONG}))
        steps += [[str(dridh), "init", "--mode", "existing", "--project", str(project)],
                  [str(dridh), "jev", "add", "--preset", "custom", "--name", "judge", "--base-url", "https://opencode.ai", "--path", "/zen/go/v1/systemone", "--kind", "decision",
                   "--model", "jev-1.16", "--key-env", "OPENCODE_API_KEY", "--project", str(project)]]
    for command in steps:
        done = run(command, env=env, cwd=project)
        if done.returncode:
            print(" ".join(command[1:3]), "failed:", (done.stderr or done.stdout)[-700:])
            return 1
    if args.searxng:
        import yaml

        settings = project / ".opencode" / "dridh" / "dridh.yaml"
        written = yaml.safe_load(settings.read_text())
        written["research"]["search"]["providers"] = [{"name": "local", "kind": "searxng", "base_url": args.searxng}]
        settings.write_text(yaml.safe_dump(written, sort_keys=False))
    port = journey.free_port()
    log = (out / "server.log").open("w")
    server_process = subprocess.Popen([str(opencode), "serve", "--port", str(port)], env=env, cwd=project, stdout=log, stderr=log)  # noqa: S603
    began, said = time.monotonic(), []
    try:
        server = Server(f"http://127.0.0.1:{port}", project)
        wait_until(lambda: _up(server), 60)
        if args.resume:  # as a person who opens the app and their chat again: nothing is typed
            _, listed = server.call("GET", "/api/session?limit=100")
            server.call("GET", "/api/agent")  # opens the project, as the app does: OpenCode loads its plugins only then
            chat = next(str(one["id"]) for one in (listed.get("data") or listed) if one.get("title") == "Live")
        else:
            _, made = server.call("POST", "/api/session", {"title": "Live", "agent": "dridh/coordinator", "model": {"providerID": STRONG.split("/")[0], "id": STRONG.split("/", 1)[1]},
                                                            "location": {"directory": str(project)}})
            chat = str((made.get("data") or made)["id"])
            server.call("POST", f"/api/session/{chat}/prompt", {"text": case["ask"]}, expect=())
        state = ""
        while time.monotonic() - began < args.minutes * 60:
            time.sleep(3)
            if args.plan_only and _state(project).startswith("READY"):  # nobody starts it
                print(f"{time.monotonic() - began:5.0f}s  {_state(project)}", flush=True)
                state = "READY"
                break
            for form in server.forms(chat):
                if (form.get("state") or {}).get("status") not in (None, "pending", "waiting"):
                    continue
                wanted = args.change if (form.get("metadata") or {}).get("kind") == "research.report" else ""
                answered = _answer(server, chat, form, case["answers"], wanted)
                args.change = "" if answered and wanted and (form.get("metadata") or {}).get("followup") else args.change  # its words are asked for next
                if answered:
                    said.append(f"{time.monotonic() - began:5.0f}s  {answered}")
                    print(said[-1], flush=True)
            now = _state(project)
            if now != state:
                state = now
                print(f"{time.monotonic() - began:5.0f}s  {state}", flush=True)
            if state.startswith("APPROVED") or args.plan_only and state.startswith("READY"):
                break
        _keep(project, home, out)
        if args.case in KNOWN:
            print((run([str(dridh), "research", "benchmark", "score", args.case, "RS-001", "--project", str(project)], env=env, cwd=project)).stdout)
        others = _models_used(home) - {SMALL, STRONG} - before
        if others:
            print("OTHER MODELS WERE USED:", ", ".join(sorted(others)))
        return 0 if state.startswith("APPROVED") and not others else 1
    finally:
        server_process.terminate()
        try:
            server_process.wait(20)
        except subprocess.TimeoutExpired:
            server_process.kill()
        log.close()
        print("work folder:", work)


def _up(server: Server) -> bool:
    try:
        return server.call("GET", "/api/session?limit=1", expect=())[0] == 200
    except OSError:
        return False


def _answer(server: Server, chat: str, form: dict, answers: dict[str, str], change: str = "") -> str | None:
    kind, fields = (form.get("metadata") or {}).get("kind", ""), form.get("fields") or []
    if (form.get("metadata") or {}).get("followup"):
        title = str(form.get("title"))
        words = change or next((v for k, v in answers.items() if k.lower() in title.lower()), "I leave that to you")
        reply = {str(f["key"]): words for f in fields}
    else:
        field = next((f for f in fields if f["key"] == "answer"), None)
        if field is None:
            return None
        values = [o["value"] for o in field["options"]]
        title = str(field.get("title"))
        if kind == "research.question":
            choice = "own" if any(k.lower() in title.lower() for k in answers) else "unknown"
        elif kind == "models.pick":
            choice = next((v for v in values if v in (SMALL if (form["metadata"]).get("subject") == "small" else STRONG,)), None) or next(v for v in values if v.startswith("view:"))
        elif kind == "research.start":
            choice = "start" if _chosen(server.project) == (SMALL, STRONG) else "models"
        elif kind == "research.report":
            choice = "text" if change else "approve"
        else:
            choice = "ok" if "ok" in values else values[0]
        reply = {"answer": choice, **({str(f["key"]): change for f in fields if change and f["key"] not in ("answer", "name")}), **({"name": "Sam"} if any(f["key"] == "name" for f in fields) else {})}
    status, data = server.reply(chat, str(form["id"]), reply, expect=())
    return f"{kind or form.get('title')}: {title[:80]} -> {list(reply.values())[0]}" + ("" if status == 204 else f" ({status} {str(data)[:200]})")


def _chosen(project: Path) -> tuple[str | None, str | None]:
    import yaml

    models = (yaml.safe_load((project / ".opencode/dridh/dridh.yaml").read_text()) or {}).get("models") or {}
    return models.get("small"), models.get("strong")


def _state(project: Path) -> str:
    path = project / ".opencode/dridh/state/dridh.sqlite"
    try:
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as db:
            row = db.execute("SELECT state FROM research_session ORDER BY number DESC LIMIT 1").fetchone()
            tasks = db.execute("SELECT role || ' ' || question || ' ' || attempt || ' ' || state FROM research_task WHERE state!='DONE' ORDER BY id").fetchall()
            done = db.execute("SELECT COUNT(*) FROM research_task WHERE state='DONE'").fetchone()[0]
            found = db.execute("SELECT COUNT(*) FROM research_finding").fetchone()[0]
        return f"{row[0] if row else 'nothing yet'} · {done} done, {found} findings · " + ", ".join(t[0] for t in tasks)
    except sqlite3.Error:
        return "nothing yet"


def _models_used(home: Path) -> set[str]:
    """Every model OpenCode's own record of the conversations names."""
    used = set()
    with sqlite3.connect(home / ".local/share/opencode/opencode.db") as db:
        for (data,) in db.execute("SELECT data FROM session_message"):
            model = json.loads(data).get("model") or {}
            if model.get("providerID"):
                used.add(f"{model['providerID']}/{model['id']}")
    return used


def _keep(project: Path, home: Path, out: Path) -> None:
    shutil.copytree(project / "docs" / "dridh" / "research", out / "research", dirs_exist_ok=True) if (project / "docs/dridh/research").is_dir() else None
    with sqlite3.connect(project / ".opencode/dridh/state/dridh.sqlite") as live, sqlite3.connect(out / "state.sqlite") as kept:
        live.backup(kept)  # with what is still in its log


if __name__ == "__main__":
    sys.exit(main())
