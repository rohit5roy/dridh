#!/usr/bin/env python3
"""A real research session, end to end, for verification and for the website's screenshots.

Runs inside the local test container (``scripts/test-local.sh live-research``), on the compose network beside a real
SearXNG (JSON enabled). Nothing is scripted: the real Dridh Coordinator and Researcher on a real model, real web
search and capture, Dridh's validation, Jev's advisory review on a real provider, and the person's decisions typed as
a person types them. Then the terminal panel is driven over the result and every screen is saved, in order.

    python live_research.py --question "..." --model opencode-go/beam-contributor \\
        --jev-model subq-savant-1.4-free --out /repo/.local-evidence/live

Needs the person's OpenCode auth file mounted at --auth (never printed, never written into --out). The OpenCode Go key
for Jev is read from it and passed to Dridh only through an environment variable, as dridh.yaml's key_env names it.
Opt-in and costly: never part of CI.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tui_smoke as tui  # noqa: E402  - the terminal driver and its 16:9 renderer
from pty_confirm import run_with_typed_confirmation  # noqa: E402

REVIEWER = "Dridh Demo Reviewer"
COORDINATOR_SESSION = "ses_1a2b3c4d5e6f7a8b9c0d1e2f3a"  # the Coordinator's conversation, reopened for the screenshots
RESEARCHER_PROMPT = ("Investigate research session RS-001 in this project. Record a plan, search the web, capture the "
                     "pages you rely on, record findings that cite them, and generate the dossier. Do not edit anything.")
CONTINUE_PROMPT = ("Continue research session RS-001 from where it stands (research.status shows it). {confirmed}"
                   "Finish the research and generate the dossier. Do not edit anything.")
CONFIRMED = ("I have confirmed the comparison exactly as you proposed it: do not change the plan or the comparison; "
             "record the evidence map and score it. ")
GO_URL = "https://opencode.ai/zen/go/v1"


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out)
        self.home = Path("/tmp/live-home")  # outside --out: it holds the auth copy, never kept as evidence
        self.project = self.out / "project"
        self.shots = self.out / "screens-tui"
        self.steps: list[dict] = []
        self.dridh = shutil.which("dridh") or "/opt/venv/bin/dridh"
        self.opencode = os.environ["DRIDH_OPENCODE_BIN"]
        key = json.loads(Path(args.auth).read_text())["opencode-go"]["key"]
        self.env = {k: v for k, v in os.environ.items() if k not in {"OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME"}} | {
            "HOME": str(self.home), "OPENCODE_GO_KEY": key, "OPENCODE_DISABLE_AUTOUPDATE": "1"}
        self.oc_env = self.env | {"OPENCODE_CONFIG_DIR": str(self.home / ".config" / "opencode")}

    # ------------------------------------------------------------------ helpers

    def sh(self, argv: list[str], *, env: dict | None = None, timeout: int = 600, name: str = "") -> subprocess.CompletedProcess:
        env = (env or self.env) | {"PWD": str(self.project)}
        try:
            # stdin closed: `opencode run` reads piped input before it starts, and waits forever on an open, silent stdin.
            done = subprocess.run(argv, env=env, cwd=self.project, capture_output=True, text=True, timeout=timeout,  # noqa: S603
                                  stdin=subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired as exc:
            done = subprocess.CompletedProcess(argv, 124, str(exc.stdout or ""), f"timed out after {timeout}s")
        if name:
            (self.out / "logs").mkdir(parents=True, exist_ok=True)
            (self.out / "logs" / f"{len(self.steps):02d}-{name}.log").write_text(
                f"$ {' '.join(argv[:6])}{' …' if len(argv) > 6 else ''}\nexit {done.returncode}\n\n{done.stdout}\n{done.stderr}")
        return done

    def record(self, step: str, ok: bool, detail: object = "") -> None:
        self.steps.append({"step": step, "ok": ok, "detail": detail, "at": time.strftime("%H:%M:%S")})
        log(f"{'ok ' if ok else 'FAIL'} {step} {str(detail)[:200]}")
        (self.out / "steps.json").write_text(json.dumps(self.steps, indent=2))

    def status(self) -> dict:
        done = self.sh([self.dridh, "research", "status", "RS-001", "--json"])
        data = json.loads(done.stdout or "{}") if done.returncode == 0 else {}
        return data.get("data", data)

    def py(self, code: str) -> str:
        return self.sh([str(Path(self.dridh).with_name("python")), "-c", code]).stdout.strip()

    def needs_confirmation(self) -> bool:
        return self.py(
            "import sys; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
            "from dridh.state.store import StateStore; from dridh.research import comparison, sessions;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open(); c=s.read();"
            "p=sessions.current_plan(c,'RS-001') if c.execute(\"SELECT 1 FROM research_session WHERE id='RS-001'\").fetchone() else None;"
            "print('yes' if p and 'comparison' in p and comparison.confirmation(c,'RS-001') is None else 'no')") == "yes"

    def dossier(self) -> Path | None:
        found = sorted((self.project / "docs" / "dridh" / "research").glob("*/001-RESEARCH-DOSSIER.json"))
        return found[0] if found else None

    # ------------------------------------------------------------------ the research

    def setup(self) -> None:
        shutil.rmtree(self.out, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)
        (self.home / ".local" / "share" / "opencode").mkdir(parents=True)
        auth = self.home / ".local" / "share" / "opencode" / "auth.json"
        auth.write_bytes(Path(self.args.auth).read_bytes())
        auth.chmod(0o600)
        self.project.mkdir(parents=True)
        (self.project / "README.md").write_text("# Agent workspace\n\nWhere we decide which browser our coding agents should drive.\n")
        for git in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", "commit", "-q", "-m", "start"]):
            subprocess.run(["git", "-C", str(self.project), *git], check=True, capture_output=True)  # noqa: S603, S607
        installed = self.sh([self.dridh, "install"], name="install")
        inited = self.sh([self.dridh, "init", "--mode", "new"], name="init")
        import yaml

        config_path = self.project / ".opencode" / "dridh" / "dridh.yaml"  # the workspace's own config, written by init
        config = yaml.safe_load(config_path.read_text()) if config_path.is_file() else {}
        config = config or {}
        config.setdefault("research", {})["search"] = {"providers": [{"name": "searxng", "kind": "searxng", "base_url": self.args.searxng}]}
        config["research"]["review"] = {"enabled": True}
        config.setdefault("jev", {})["providers"] = [{"name": "opencode-go", "kind": "openai_compatible", "base_url": GO_URL,
                                                      "model": self.args.jev_model, "key_env": "OPENCODE_GO_KEY", "timeout_seconds": 30}]
        config_path.write_text(yaml.safe_dump(config, sort_keys=False))
        caps = self.sh([self.dridh, "research", "status", "--json"], name="capabilities")
        payload = json.loads(caps.stdout or "{}") if caps.returncode == 0 else {}
        web = payload.get("data", payload).get("capabilities", {}).get("web", {}).get("available")
        jev = self.sh([self.dridh, "jev", "status", "--json"], name="jev-status")
        self.record("01-setup", installed.returncode == 0 and inited.returncode == 0 and bool(web),
                    {"install": installed.returncode, "init": inited.returncode, "web search available": bool(web),
                     "jev": jev.stdout[-300:]})
        if not web:
            raise SystemExit("web research is not available: the search provider was not picked up")

    def coordinator(self) -> None:
        def say(text: str, name: str) -> subprocess.CompletedProcess:
            return self.sh([self.opencode, "--standalone", "run", "--agent", "dridh/coordinator", "-m", self.args.model, "--session",
                            COORDINATOR_SESSION, text], env=self.oc_env, timeout=900, name=name)
        turn = say(self.args.question, "coordinator-question")
        started = self.status().get("session_id") == "RS-001"
        # Asking first is correct for a bare question; only a failed or silent turn is a failure.
        self.record("02-coordinator-question", turn.returncode == 0 and bool(turn.stdout.strip()),
                    {"exit": turn.returncode, "research started": started, "reply": turn.stdout.strip()[-500:]})
        if turn.returncode != 0:
            raise SystemExit(f"the Coordinator turn failed: {turn.stderr[-300:]}")
        if not started:  # the Coordinator asked first, as it must for anything but an explicit request: the person answers
            turn = say("Yes, research it: compare the browsers from public web sources.", "coordinator-yes")
            started = self.status().get("session_id") == "RS-001"
            self.record("03-coordinator-yes", started, {"exit": turn.returncode, "reply": turn.stdout.strip()[-500:]})
        if not started:
            raise SystemExit("the Coordinator did not start research")
        status = self.status()
        self.record("04-research-open", True, {k: status.get(k) for k in ("mode", "question", "state", "step", "disclosure")})

    def researcher(self) -> None:
        began = time.time()
        confirmed_now = False
        for turn in range(1, self.args.max_turns + 1):
            status = self.status()
            if status.get("state") == "PAUSED":  # the model was disclosed, or a turn ended: the person resumes
                resumed = self.sh([self.dridh, "research", "resume", "RS-001"], name=f"resume-{turn}")
                self.record(f"05-resume-{turn}", resumed.returncode == 0, {"reason": status.get("pause_reason"), "detail": status.get("pause_detail")})
            if self.needs_confirmation():  # the person confirms the comparison exactly as proposed, typed
                plan = json.loads(self.py(
                    "import json; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
                    "from dridh.state.store import StateStore; from dridh.research import comparison;"
                    f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open();"
                    "c,r,d=comparison.current(s.read(),'RS-001'); print(json.dumps(c))") or "{}")
                (self.out / "comparison-confirmed.json").write_text(json.dumps(plan, indent=2))
                confirmed = run_with_typed_confirmation([self.dridh, "research", "confirm", "RS-001", "--reviewer", REVIEWER,
                                                         "--project", str(self.project)], timeout=60)
                confirmed_now = confirmed.exit_code == 0
                self.record(f"06-confirm-comparison-{turn}", confirmed.exit_code == 0 and confirmed.prompted,
                            {"options": [o.get("name") for o in plan.get("options", [])], "criteria": [c.get("name") for c in plan.get("criteria", [])]})
            if self.dossier():
                break
            prompt = (CONTINUE_PROMPT.format(confirmed=CONFIRMED if confirmed_now else "") if turn > 1 or confirmed_now
                      else RESEARCHER_PROMPT)
            confirmed_now = False
            done = self.sh([self.opencode, "--standalone", "run", "--agent", "dridh/researcher", "-m", self.args.model, prompt],
                           env=self.oc_env, timeout=self.args.turn_timeout, name=f"researcher-{turn}")
            status = self.status()
            self.record(f"07-researcher-turn-{turn}", done.returncode == 0,
                        {"state": status.get("state"), "step": status.get("step"), "counts": status.get("counts"), "reply": done.stdout.strip()[-300:]})
            if self.dossier():
                break
        dossier = self.dossier()
        self.record("08-dossier", dossier is not None, {"minutes": round((time.time() - began) / 60, 1), "path": str(dossier)})
        if dossier is None:
            raise SystemExit("no dossier was generated")
        shutil.copy(dossier.with_suffix(".md"), self.out / "dossier.md")
        sections = json.loads(dossier.read_text()).get("sections", {})
        card = sections.get("scorecard")
        if self.status().get("mode") in ("comparison", "build_vs_buy"):  # Dridh's own scorecard, never the model's text
            self.record("08b-scorecard", isinstance(card, dict) and str(card.get("engine_version", "")).startswith("dridh-scorecard"),
                        {"leader": (card or {}).get("leader") if isinstance(card, dict) else None,
                         "results": (card or {}).get("results") if isinstance(card, dict) else card})
        status = self.status()
        (self.out / "status.json").write_text(json.dumps(status, indent=2))
        review = status.get("review") or {}
        self.record("09-jev-review", bool(review.get("reviewed")), {k: review.get(k) for k in ("status", "headline", "provider", "model", "detail")})
        discoveries = self.py(
            "import json; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
            "from dridh.state.store import StateStore; from dridh.research import search;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open();"
            "print(json.dumps(search.discoveries(s.read(),'RS-001'), default=str))")
        (self.out / "discoveries.json").write_text(discoveries or "[]")
        found = json.loads(discoveries or "[]")
        self.record("10-web-search", bool(found), {"searches": len(found), "provider": sorted({d.get("provider") for d in found}),
                                                   "results": sum(len(d.get("results") or []) for d in found)})

    # ------------------------------------------------------------------ the terminal panel, every screen

    def screens(self) -> None:
        self.shots.mkdir(parents=True, exist_ok=True)
        smoke = tui.Smoke(self.shots, require_side_by_side=False)
        count = [0]

        def shot(name: str) -> None:
            count[0] += 1
            smoke.save_plain(f"{count[0]:02d}-{name}")
            self.record(f"tui-{count[0]:02d}-{name}", True)

        env = " ".join(f"{k}={v}" for k, v in {"HOME": self.home, "OPENCODE_CONFIG_DIR": self.home / ".config" / "opencode",
                                                 "PATH": "/opt/venv/bin:/usr/local/bin:/usr/bin:/bin", "TERM": "xterm-256color",
                                                 "COLORTERM": "truecolor", "LANG": "C.UTF-8", "OPENCODE_DISABLE_AUTOUPDATE": "1"}.items())
        subprocess.run(["tmux", "kill-session", "-t", tui.SESSION], capture_output=True, check=False)  # noqa: S603, S607
        os.environ["OPENCODE_GO_KEY"] = self.env["OPENCODE_GO_KEY"]  # tmux's shell expands it; it is never in --out
        tui.tmux("new-session", "-d", "-s", tui.SESSION, "-x", str(tui.WIDTH), "-y", str(tui.HEIGHT),
                 f"cd {self.project} && env -i {env} OPENCODE_GO_KEY=$OPENCODE_GO_KEY {self.opencode} --session {COORDINATOR_SESSION} {self.project}")
        try:
            tui.until(lambda: "dridh" in tui.screen(), 120)
            time.sleep(5)
            shot("conversation")  # the Coordinator conversation that started the research
            tui.keys("/dridh")
            time.sleep(1)
            tui.keys("Enter")
            tui.until(lambda: tui.PANEL_HEADER.search(tui.screen()) is not None, 60)
            time.sleep(3)
            shot("overview-with-research-line")
            tui.research_tab()
            time.sleep(2)
            shot("research-tab")
            tui.keys("1")
            tui.until(lambda: "Research RS-001 · revision" in tui.screen() and "· glow" in tui.screen(), 90)
            time.sleep(3)
            shot("dossier-top")
            previous, page = "", 0
            while page < 40:  # every page of the dossier, down to Jev's section
                tui.keys("NPage")
                time.sleep(1.5)
                text = tui.screen()
                if text == previous:
                    break
                previous, page = text, page + 1
                shot(f"dossier-page-{page:02d}")
            tui.keys("b")
            time.sleep(2)
            if self.args.decide:
                self.decide_in_terminal(shot)
        finally:
            subprocess.run(["tmux", "kill-session", "-t", tui.SESSION], capture_output=True, check=False)  # noqa: S603, S607

    def decide_in_terminal(self, shot) -> None:
        status = self.status()
        dossier = status.get("dossier") or {}
        verb, key = ("approve", "a") if not dossier.get("stale") else ("request changes", "c")
        tui.keys("1")
        tui.until(lambda: "Research RS-001 · revision" in tui.screen() and "· glow" in tui.screen(), 90)
        time.sleep(2)
        tui.keys(key)
        tui.until(lambda: "Recorded with the decision as attribution" in tui.screen(), 30)
        time.sleep(1)
        if REVIEWER not in tui.screen():
            tui.tmux("send-keys", "-t", tui.SESSION, "C-u")
            tui.type_fully(REVIEWER)
        shot("decision-reviewer")
        reason = "" if verb == "approve" else "Re-capture the pages that changed."
        after = ("What should change?",) if reason else ("OpenCode steps aside",)
        for _ in range(3):
            tui.keys("Enter")
            if tui.until(lambda: any(t in tui.screen() for t in after), 10):
                break
        if reason:
            time.sleep(1)
            tui.type_fully(reason)
            shot("decision-reason")
            tui.keys("Enter")
            tui.until(lambda: "OpenCode steps aside" in tui.screen(), 15)
        shot("decision-steps-aside")
        tui.keys("Enter")
        tui.until(lambda: re.search(rf"Type exactly: {verb} RS-001 ", tui.screen()) is not None, 90)
        shot("decision-typed-confirmation-asked")
        phrase = re.findall(rf"Type exactly: ({verb} RS-001 .+)", tui.screen())[-1].strip()
        tui.tmux("send-keys", "-t", tui.SESSION, "-l", phrase)
        time.sleep(1)
        shot("decision-typed")
        tui.keys("Enter")
        tui.until(lambda: "[dridh exited 0]" in tui.screen(), 120)
        shot("decision-recorded")
        tui.keys("Enter")
        time.sleep(3)
        tui.keys("/dridh")
        time.sleep(1)
        tui.keys("Enter")
        time.sleep(3)
        tui.research_tab()
        time.sleep(2)
        shot("research-tab-after-decision")
        stored = self.py(
            "from pathlib import Path; from dridh.workspace.layout import open_workspace; from dridh.state.store import StateStore;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open();"
            "print(s.read().execute(\"SELECT decision||'|'||actor_name FROM human_decision WHERE decision_type='RESEARCH_DECISION' ORDER BY rowid DESC LIMIT 1\").fetchone()[0])")
        self.record("11-decision-stored", stored.endswith(f"|{REVIEWER}"), stored)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--question", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--jev-model", required=True)
    parser.add_argument("--searxng", default="http://searxng:8080")
    parser.add_argument("--auth", default="/run/secrets/opencode-auth.json")
    parser.add_argument("--out", required=True)
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--turn-timeout", type=int, default=1500)
    parser.add_argument("--decide", action="store_true", help="also decide on the dossier in the terminal panel, typed")
    args = parser.parse_args()
    run = Run(args)
    run.setup()
    run.coordinator()
    run.researcher()
    run.screens()
    failed = [s["step"] for s in run.steps if not s["ok"]]
    log(f"done: {len(run.steps)} steps, failed: {failed or 'none'}; evidence in {args.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
