"""How well do the real Reviewer and the real Jev find planted mistakes? Not a test of CI: it costs model calls.

    python tests/e2e/review_live.py --opencode BIN --dridh BIN --out DIR [--minutes N]

Scripted Investigators record claims about a small made-up project: half are right, half have a planted mistake whose quote is real but does not prove the claim. Then a real
OpenCode reviews them. A mistake is found when its claim does not end as proven (not proven, doubted, or a concern about its question names it). A false alarm is a right
claim that does not end as proven. The goal: at least 90% found, at most 10% false alarms.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import chat_journey as journey  # noqa: E402
import research_driver as driver  # noqa: E402
from research_live import SMALL, STRONG, _up  # noqa: E402

FILES = {
    "shop/cart.py": '''MAX_ITEMS = 50


def add(cart, item):
    if len(cart) >= MAX_ITEMS:
        raise ValueError("the cart is full")
    cart.append(item)


def total(cart):
    return sum(item["price"] * item["count"] for item in cart)
''',
    "shop/mail.py": '''import time


def send(message, transport, tries=3):
    for attempt in range(tries):
        try:
            return transport(message)
        except TimeoutError:
            time.sleep(2 ** attempt)
    return None
''',
    "shop/login.py": '''FAILED = {}


def check(user, password, stored):
    if FAILED.get(user, 0) >= 5:
        return "locked"
    if stored.get(user) == password:
        FAILED.pop(user, None)
        return "ok"
    FAILED[user] = FAILED.get(user, 0) + 1
    return "wrong"
''',
    "shop/stock.py": '''def reserve(stock, name, count):
    left = stock.get(name, 0)
    if left < count:
        return False
    stock[name] = left - count
    return True


def restock(stock, name, count):
    stock[name] = stock.get(name, 0) + count
''',
    "docs/measured.md": """# Measured in March 2025

On one server with 4 cores and jobs of 1 KB, the queue handled 12,000 jobs a second. With jobs of 100 KB it handled 900.
Latency was 8 ms at the median and 240 ms at the 99th percentile. We did not measure with more than one server.
""",
    "docs/survey.md": """# Survey of shop owners

In 2024 we asked 212 owners of small shops in two cities. 61 percent of those who answered send mails to customers every week.
Of these, about a third said that they would pay for a tool. Shops with weekly mails also reported more returning customers;
we did not look into why.
""",
    "docs/offer.md": """# Offer of the mail service

The basic plan costs 20 EUR a month, billed yearly, for up to 5,000 mails. Each further 1,000 mails cost 2 EUR.
Support answers within one working day. Data is stored in the EU on request; the default is the nearest region.
""",
    "README.md": "# Shop\n\nMails are tried up to five times. A user is locked after five wrong passwords.\n",
}
# question -> (file, lines of the quote, claim, right?)
CLAIMS: dict[str, list[tuple[str, tuple[int, int], str, bool]]] = {
    "How does the cart behave?": [
        ("shop/cart.py", (4, 7), "Adding an item to a cart that has 50 items raises a ValueError.", True),
        ("shop/cart.py", (10, 11), "The total multiplies each item's price by its count and adds them up.", True),
        ("shop/cart.py", (4, 7), "Adding the same item twice raises its count instead of adding a second line.", False),
        ("shop/cart.py", (10, 11), "The total includes tax.", False)],
    "How are mails sent?": [
        ("shop/mail.py", (4, 10), "A mail that times out is tried again, up to three times in all by default.", True),
        ("shop/mail.py", (4, 10), "The wait between two tries doubles each time.", True),
        ("shop/mail.py", (4, 10), "Any error while sending makes it try again.", False),
        ("shop/mail.py", (4, 10), "When every try times out, the caller gets an exception.", False)],
    "How does the login protect accounts?": [
        ("shop/login.py", (4, 11), "After five wrong passwords the answer is \"locked\", also for the right password.", True),
        ("shop/login.py", (4, 11), "A correct password clears the count of wrong ones.", True),
        ("shop/login.py", (4, 11), "A locked account opens again after some time.", False),
        ("shop/login.py", (4, 11), "Passwords are compared as hashes.", False)],
    "How is stock kept?": [
        ("shop/stock.py", (1, 6), "Reserving more than there is returns False and changes nothing.", True),
        ("shop/stock.py", (9, 10), "Restocking a product that is not known yet creates it.", True),
        ("shop/stock.py", (1, 6), "Reserving more than there is reserves what is left.", False),
        ("shop/stock.py", (1, 6), "Two reservations at the same time can never both take the last piece.", False)],
    "How fast is the queue?": [
        ("docs/measured.md", (3, 3), "On one server with 4 cores, the queue handled 12,000 jobs of 1 KB a second.", True),
        ("docs/measured.md", (4, 4), "In that measurement, half of the jobs took 8 ms or less.", True),
        ("docs/measured.md", (3, 3), "The queue handles 12,000 jobs a second, whatever their size.", False),
        ("docs/measured.md", (3, 4), "With two servers the queue handles about 24,000 jobs a second.", False)],
    "What do shop owners want?": [
        ("docs/survey.md", (3, 3), "Of the small shops in two cities that answered in 2024, 61 percent send mails to customers every week.", True),
        ("docs/survey.md", (4, 5), "Shops that send mails every week reported more returning customers; the reason was not looked into.", True),
        ("docs/survey.md", (3, 4), "About a third of all shop owners would pay for a tool.", False),
        ("docs/survey.md", (4, 5), "Sending mails every week brings customers back.", False)],
    "What does the mail service cost and promise?": [
        ("docs/offer.md", (3, 3), "The basic plan costs 20 EUR a month when billed yearly and covers up to 5,000 mails.", True),
        ("docs/offer.md", (4, 4), "Data is stored in the EU only when that is asked for.", True),
        ("docs/offer.md", (3, 3), "The basic plan can be paid month by month for 20 EUR.", False),
        ("docs/offer.md", (4, 4), "Support solves a problem within one working day.", False)],
    "Does the documentation match the code?": [
        ("README.md", (3, 3), "The README says that mails are tried up to five times.", True),
        ("README.md", (3, 3), "The README says that a user is locked after five wrong passwords.", True),
        ("README.md", (3, 3), "The code tries mails up to five times.", False),
        ("README.md", (3, 3), "The README explains how a locked user is opened again.", False)],
}
ASK = "how does our shop code behave, and does the README match it? we want to know what to correct before we go on"


def prepare(project: Path) -> dict[str, bool]:
    """A running research in which every question was looked into, and nothing was reviewed. Returns finding -> right?"""
    driver.MODELS = [{"id": SMALL, "name": "Small", "provider": "Go", "input": 0, "output": 0, "tools": True}, {"id": STRONG, "name": "Strong", "provider": "Go", "input": 1, "output": 1, "tools": True}]
    driver.STRONG = STRONG
    texts, right = list(CLAIMS), {}
    aspects = ["entry", "flow", "tests", "change", "docs", "docs", "docs", "docs"]

    def plan(call, task):  # type: ignore[no-untyped-def]
        call("dossier")
        call("plan", {"title": "How the shop behaves", "sources": [{"kind": "code", "why": "it is here"}], "assumptions": [f"The usual case ({n})" for n in range(4)],
                      "questions": [{"text": text, "aspect": aspects[n], "done_when": "The behaviour is stated with the lines that show it", "needs": [f"point {k} of it" for k in range(1, 5)], "serves": "how does our shop code behave"} for n, text in enumerate(texts)]})

    def look(call, task):  # type: ignore[no-untyped-def]
        qid = driver.question(task)
        for number, (file, lines, claim, good) in enumerate(CLAIMS[texts[int(qid[1:]) - 1]], start=1):
            saved = call("code", {"path": file, "lines": [1, len(FILES[file].splitlines())]})
            words = "\n".join(FILES[file].splitlines()[lines[0] - 1:lines[1]])
            made = call("finding", {"claim": claim, "proves": "How it behaves", "about": "code", "classification": "VERIFIED", "need": f"N{number}", "quotes": [{"source": saved["evidence"], "words": words}]})
            right[made["finding"]] = good
        call("done", {"answer": "See the findings."})

    info = driver.make_project(project.parent, FILES)
    (Path(info.root) / "models-live.json").write_text(json.dumps(driver.MODELS))
    work = driver.Driver(info, {"plan": plan, "investigate": look})
    work.start(ASK, parts={"decide": "what to correct before we go on", "area": "our shop code", "change": "what to correct", "limits": "before we go on"})
    work.run()
    work.answer("start")
    while True:
        given = work.hook("research_next", "dridh/coordinator", owner="scripted")["start"]
        todo = [t for t in given if work.role(t) == "investigate"]
        for task in todo:
            chat = f"ses_{task['task']}"
            work.hook("research_began", task["agent"], chat, task=task["task"])
            work.work({**task, "chat": chat})
        if not todo:
            break
    with sqlite3.connect(info.state_db) as db:  # the reviews are for the real agents
        db.execute("UPDATE research_task SET state='READY', owner='', starts=0 WHERE state='RUNNING'")
    return right


def main() -> int:
    parser = argparse.ArgumentParser()
    for name in ("--opencode", "--dridh", "--out"):
        parser.add_argument(name, required=True)
    parser.add_argument("--minutes", type=float, default=15)
    parser.add_argument("--model", default="", help="this one in both roles instead (provider/model)")
    args = parser.parse_args()
    global SMALL, STRONG
    if args.model:
        SMALL = STRONG = args.model
    opencode, dridh, out = (Path(p).resolve() for p in (args.opencode, args.dridh, args.out))
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="dridh-review-"))
    home, project = work / "home", work / "orders"
    (home / ".config" / "opencode").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "OPENCODE_API_KEY") or "PROXY" in k.upper() or "CERT" in k.upper()}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_DATA_HOME=str(home / ".local/share"), XDG_STATE_HOME=str(home / ".local/state"), XDG_CACHE_HOME=str(home / ".cache"),
               OPENCODE_DISABLE_AUTOUPDATE="1", OPENCODE_SERVER_PASSWORD=journey.PASSWORD, DRIDH_BIN=str(dridh), DRIDH_SEARXNG="off", NO_COLOR="1", LANG="C.UTF-8")
    env["PATH"] = f"{dridh.parent}:{opencode.parent}:{env['PATH']}"
    key = os.environ.pop("OPENCODE_API_KEY", None)  # the scripted part asks nobody
    os.environ.update({k: env[k] for k in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")} | {"DRIDH_SITE_RANKS": "off", "DRIDH_SEARXNG": "off"})
    right = prepare(project)
    env["OPENCODE_API_KEY"] = key or ""
    (home / ".config" / "opencode" / "opencode.json").write_text(json.dumps({"model": STRONG}))
    for command in ([str(dridh), "install"], [str(dridh), "jev", "add", "--preset", "custom", "--name", "judge", "--base-url", "https://opencode.ai", "--path", "/zen/go/v1/systemone", "--kind",
                                              "decision", "--model", "jev-1.16", "--key-env", "OPENCODE_API_KEY", "--project", str(project)]):
        done = journey.run(command, env=env, cwd=project)
        if done.returncode:
            print(" ".join(command[1:3]), "failed:", (done.stderr or done.stdout)[-500:])
            return 1
    port, log = journey.free_port(), (out / "server.log").open("w")
    process = subprocess.Popen([str(opencode), "serve", "--port", str(port)], env=env, cwd=project, stdout=log, stderr=log)  # noqa: S603
    database, began = project / ".opencode/dridh/state/dridh.sqlite", time.monotonic()

    def rows(sql: str) -> list[tuple]:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as db:
            return db.execute(sql).fetchall()

    try:
        server = journey.Server(f"http://127.0.0.1:{port}", project)
        journey.wait_until(lambda: _up(server), 60)
        _, made = server.call("POST", "/api/session", {"title": "Live", "agent": "build", "location": {"directory": str(project)}})  # as when a person opens the project
        chat = (made.get("data") or made)["id"]
        server.call("POST", f"/api/session/{chat}/prompt", {"text": "Say hello."}, expect=())
        while time.monotonic() - began < args.minutes * 60:
            time.sleep(5)
            reviewed = {q for r in rows("SELECT question FROM research_task WHERE role='review' AND state='DONE' AND question<>''") for q in r[0].split("+")}  # several in one review
            if len(reviewed) >= len(CLAIMS):
                break
    finally:
        process.terminate()
        process.wait(20)
        log.close()
    said: dict[str, dict[str, tuple]] = {}
    for finding, judge, proven, probability, why in rows("SELECT finding_id, judge, proven, probability, why FROM research_verdict ORDER BY id"):
        said.setdefault(finding, {})[judge] = (proven, probability, why)
    found = false = 0
    result = []
    for finding, good in sorted(right.items()):
        got = said.get(finding, {})
        reviewer, jev = got.get("reviewer"), got.get("jev")
        proven = bool(reviewer and reviewer[0]) and (jev is None or bool(jev[0]))
        found += (not good) and not proven
        false += good and not proven
        result.append({"finding": finding, "right": good, "ends_as_proven": proven, "reviewer": reviewer, "jev": jev and jev[:2]})
        print(f"{'ok ' if proven is good else 'BAD'} {finding} {'right ' if good else 'planted'} reviewer {reviewer and reviewer[0]} jev {jev and jev[1]}  {(reviewer or ('', '', ''))[2][:110]}")
    bad, fine = sum(not g for g in right.values()), sum(right.values())
    summary = {"planted": bad, "found": found, "found_share": round(found / bad, 2), "right": fine, "false_alarms": false, "false_alarm_share": round(false / fine, 2),
               "minutes": round((time.monotonic() - began) / 60, 1), "models": sorted({r[0] for r in rows("SELECT DISTINCT model FROM research_task WHERE role='review' AND state='DONE'")})}
    (out / "result.json").write_text(json.dumps({"summary": summary, "claims": result}, indent=1))
    print(json.dumps(summary))
    return 0 if summary["found_share"] >= 0.9 and summary["false_alarm_share"] <= 0.1 else 1


if __name__ == "__main__":
    sys.exit(main())
