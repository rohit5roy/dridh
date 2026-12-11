#!/usr/bin/env python3
"""A real research session, end to end, for verification and for the website's screenshots and recording.

Nothing is scripted but the person's part: the real Dridh Coordinator, Researcher and Report Writer on a real model,
real web search and capture, Dridh's checks, Jev's advisory review when a Jev model is given, and the person's
decisions made where a person makes them (the brief agreed in the terminal panel, the decision typed). The terminal
panel is open beside OpenCode the whole time and is recorded: the session page updates as the Researcher works.

    python live_research.py --question "..." --model provider/model --searxng http://127.0.0.1:8888 \\
        --out DIR [--home DIR] [--auth auth.json] [--jev-url URL --jev-model NAME --jev-key-env NAME] [--decide]

Keys are never printed and never written into --out. A provider key OpenCode reads from the environment (for example
OPENROUTER_API_KEY) is passed through as it is; --auth copies an OpenCode auth file into the throwaway HOME; Jev's key
is named in dridh.yaml as "{env:NAME}" and read from the environment by Dridh. Opt-in and costly: never part of CI.

Writes into --out: steps.json, logs/, status.json, discoveries.json, dossier.md and .json, report.md, screens-tui/
(.txt, .ansi, .png), recording.jsonl (every screen change) and recording.mp4 when ffmpeg is installed.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import tui_smoke as tui  # noqa: E402  - the terminal driver, its recorder and its 16:9 renderer
from pty_confirm import run_with_typed_confirmation  # noqa: E402

REVIEWER = "Dridh Demo Reviewer"
SESSION = "RS-001"
COORDINATOR_SESSION = "ses_1a2b3c4d5e6f7a8b9c0d1e2f3a"  # the Coordinator's conversation, open in the terminal throughout
BRIEF_PROMPT = (f"Research session {SESSION} is waiting for its brief. Propose the brief (research.brief), show it in a "
                "few lines, then stop and wait for the person. Do not gather evidence yet.")
RESEARCHER_PROMPT = (f"The person agreed the brief of research session {SESSION}. Do the research: search the web, capture "
                     "the pages you rely on, record findings that cite them, and generate the dossier. Do not edit anything.")
CONTINUE_PROMPT = (f"Continue research session {SESSION} from where it stands (research.status shows it). {{confirmed}}"
                   "Finish the research and generate the dossier. Do not edit anything.")
CONFIRMED = ("I have confirmed the comparison exactly as you proposed it: do not change the plan or the comparison; "
             "record the evidence map and score it. ")
REPORT_PROMPT = f"Write the report for research session {SESSION}."


def log(message: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {message}", flush=True)


class Run:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.out = Path(args.out).resolve()
        self.home = Path(args.home).resolve()  # outside --out: it may hold an auth copy, never kept as evidence
        if self.home == self.out or self.out in self.home.parents:
            raise SystemExit("--home must be outside --out")
        self.project = self.out / "project"
        self.shots = self.out / "screens-tui"
        self.steps: list[dict] = []
        self.dridh = args.dridh or shutil.which("dridh") or "/opt/venv/bin/dridh"
        self.opencode = args.opencode or os.environ.get("DRIDH_OPENCODE_BIN") or shutil.which("opencode") or "opencode"
        self.env = {k: v for k, v in os.environ.items() if k not in {"OPENCODE_CONFIG_DIR", "XDG_CONFIG_HOME", "DRIDH_RESEARCH_BRIEF"}} | {
            "HOME": str(self.home), "OPENCODE_DISABLE_AUTOUPDATE": "1"}
        self.oc_env = self.env | {"OPENCODE_CONFIG_DIR": str(self.home / ".config" / "opencode")}
        self.smoke: tui.Smoke | None = None
        self.count = 0
        self.recorder: tui.Recorder | None = None
        self.recording = self.out / "recording.jsonl"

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
        self.steps.append({"step": step, "ok": ok, "detail": detail, "at": time.strftime("%H:%M:%S"),
                           **({"recording_at": self.recorder.at()} if self.recorder else {})})
        log(f"{'ok ' if ok else 'FAIL'} {step} {str(detail)[:200]}")
        (self.out / "steps.json").write_text(json.dumps(self.steps, indent=2))

    def status(self) -> dict:
        done = self.sh([self.dridh, "research", "status", SESSION, "--json"])
        data = json.loads(done.stdout or "{}") if done.returncode == 0 else {}
        return data.get("data", data)

    def py(self, code: str) -> str:
        return self.sh([str(Path(self.dridh).with_name("python")), "-c", code]).stdout.strip()

    def needs_confirmation(self) -> bool:
        return self.py(
            "import sys; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
            "from dridh.state.store import StateStore; from dridh.research import comparison, sessions;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open(); c=s.read();"
            f"p=sessions.current_plan(c,{SESSION!r}) if c.execute(\"SELECT 1 FROM research_session WHERE id='{SESSION}'\").fetchone() else None;"
            f"print('yes' if p and 'comparison' in p and comparison.confirmation(c,{SESSION!r}) is None else 'no')") == "yes"

    def folder(self) -> Path | None:
        found = sorted((self.project / "docs" / "dridh" / "research").glob("*/001-RESEARCH-DOSSIER.json"))
        return found[0].parent if found else None

    def agent(self, agent: str, prompt: str, name: str, *, session: str | None = None, timeout: int | None = None) -> subprocess.CompletedProcess:
        argv = [self.opencode, "--standalone", "run", "--agent", agent, "-m", self.args.model]
        if session:
            argv += ["--session", session]
        return self.sh([*argv, prompt], env=self.oc_env, timeout=timeout or self.args.turn_timeout, name=name)

    def shot(self, name: str) -> None:
        if self.smoke is None:
            return
        self.count += 1
        self.smoke.save_plain(f"{self.count:02d}-{name}")
        self.record(f"tui-{self.count:02d}-{name}", True)

    # ------------------------------------------------------------------ setup

    def resume(self) -> None:
        """--resume: the project of an earlier run, as it stands; only the terminal steps run again (fresh screens)."""
        if not self.folder():
            raise SystemExit(f"--resume needs an earlier run's project with a dossier in {self.project}")
        stamp = time.strftime("%Y%m%d-%H%M%S")  # the earlier run's screens and recording are kept, never replaced
        self.shots = self.out / f"screens-tui-resumed-{stamp}"
        self.recording = self.out / f"recording-resumed-{stamp}.jsonl"
        self.steps = json.loads((self.out / "steps.json").read_text()) if (self.out / "steps.json").is_file() else []

    def setup(self) -> None:
        shutil.rmtree(self.out, ignore_errors=True)
        shutil.rmtree(self.home, ignore_errors=True)
        (self.home / ".local" / "share" / "opencode").mkdir(parents=True)
        if self.args.auth:
            auth = self.home / ".local" / "share" / "opencode" / "auth.json"
            auth.write_bytes(Path(self.args.auth).read_bytes())
            auth.chmod(0o600)
        self.project.mkdir(parents=True)
        (self.project / "README.md").write_text("# Research workspace\n\nA place to research questions before deciding.\n")
        for git in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=Demo", "-c", "user.email=demo@example.invalid", "commit", "-q", "-m", "start"]):
            subprocess.run(["git", "-C", str(self.project), *git], check=True, capture_output=True)  # noqa: S603, S607
        installed = self.sh([self.dridh, "install"], name="install")
        opencode_json = self.home / ".config" / "opencode" / "opencode.json"
        if opencode_json.is_file():  # the model the terminal uses too; Dridh's install leaves the person's model alone
            data = json.loads(opencode_json.read_text())
            data["model"] = self.args.model
            opencode_json.write_text(json.dumps(data, indent=2))
        inited = self.sh([self.dridh, "init", "--mode", "new"], name="init")
        import yaml

        config_path = self.project / ".opencode" / "dridh" / "dridh.yaml"  # the workspace's own config, written by init
        config = (yaml.safe_load(config_path.read_text()) if config_path.is_file() else {}) or {}
        config.setdefault("research", {})["search"] = {"providers": [{"name": "searxng", "kind": "searxng", "base_url": self.args.searxng}]}
        config["research"]["review"] = {"enabled": bool(self.args.jev_model)}
        if self.args.web_proxy:  # a machine whose only way out is a proxy: Dridh's captures go through it, named here
            config["research"].setdefault("web", {})["proxy"] = {"url": self.args.web_proxy}
        if self.args.jev_model:
            config.setdefault("jev", {})["providers"] = [{
                "name": "live-jev", "kind": "openai_compatible", "base_url": self.args.jev_url, "model": self.args.jev_model,
                "api_key": f"{{env:{self.args.jev_key_env}}}", "timeout_seconds": 30}]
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

    # ------------------------------------------------------------------ the person asks; the Coordinator starts research

    def coordinator(self) -> None:
        turn = self.agent("dridh/coordinator", self.args.question, "coordinator-question", session=COORDINATOR_SESSION, timeout=900)
        started = self.status().get("session_id") == SESSION
        # Asking first is correct for a bare question; only a failed or silent turn is a failure.
        self.record("02-coordinator-question", turn.returncode == 0 and bool(turn.stdout.strip()),
                    {"exit": turn.returncode, "research started": started, "reply": turn.stdout.strip()[-500:]})
        if turn.returncode != 0:
            raise SystemExit(f"the Coordinator turn failed: {turn.stderr[-300:]}")
        if not started:  # the Coordinator asked first, as it must for anything but an explicit request: the person answers
            turn = self.agent("dridh/coordinator", "Yes, research it from public web sources.", "coordinator-yes",
                              session=COORDINATOR_SESSION, timeout=900)
            started = self.status().get("session_id") == SESSION
            self.record("03-coordinator-yes", started, {"exit": turn.returncode, "reply": turn.stdout.strip()[-500:]})
        if not started:
            raise SystemExit("the Coordinator did not start research")
        status = self.status()
        self.record("04-research-briefing", status.get("state") in ("BRIEFING", "OPEN"),
                    {k: status.get(k) for k in ("mode", "question", "state", "step", "disclosure")})

    # ------------------------------------------------------------------ the terminal, open and recorded throughout

    def open_terminal(self) -> None:
        self.shots.mkdir(parents=True, exist_ok=True)
        self.smoke = tui.Smoke(self.shots, require_side_by_side=False)
        path = os.pathsep.join([str(Path(self.dridh).parent), str(Path(self.opencode).parent), "/usr/local/bin", "/usr/bin", "/bin"])
        keep = {"HOME": self.home, "OPENCODE_CONFIG_DIR": self.home / ".config" / "opencode", "PATH": path,
                "TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": "C.UTF-8", "OPENCODE_DISABLE_AUTOUPDATE": "1"}
        passed = [name for name in self.args.pass_env if name in os.environ]  # keys: expanded by tmux's shell, never written
        command = " ".join([f"cd {self.project} && env -i", *(f"{k}={v}" for k, v in keep.items()),
                            *(f'{name}="${name}"' for name in passed),
                            *(f'{name}="${name}"' for name in ("HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "SSL_CERT_FILE",
                                                                "NODE_EXTRA_CA_CERTS") if name in os.environ),
                            self.opencode, "--standalone", "--session", COORDINATOR_SESSION, str(self.project)])
        subprocess.run(["tmux", "kill-session", "-t", tui.SESSION], capture_output=True, check=False)  # noqa: S603, S607
        tui.tmux("new-session", "-d", "-s", tui.SESSION, "-x", str(tui.WIDTH), "-y", str(tui.HEIGHT), command)
        self.recorder = tui.Recorder(self.recording).begin()
        tui.until(lambda: "dridh" in tui.screen().lower(), 120)
        time.sleep(5)
        self.shot("conversation")
        tui.keys("/dridh")
        time.sleep(1)
        tui.keys("Enter")
        tui.until(lambda: tui.PANEL_HEADER.search(tui.screen()) is not None, 60)
        time.sleep(3)
        self.shot("overview")
        tui.research_tab()
        time.sleep(2)
        self.shot("research-tab")
        tui.keys("1")
        tui.until(lambda: f"{SESSION} ·" in tui.screen() and "Now:" in tui.screen(), 60)
        time.sleep(2)
        self.shot("session-page")

    def close_terminal(self) -> None:
        if self.recorder:
            self.recorder.end()
        subprocess.run(["tmux", "kill-session", "-t", tui.SESSION], capture_output=True, check=False)  # noqa: S603, S607

    # ------------------------------------------------------------------ the brief, agreed in the panel

    def brief(self) -> None:
        status = self.status()
        if status.get("state") == "BRIEFING" and not (status.get("brief") or {}).get("revision"):
            turn = self.agent("dridh/researcher", BRIEF_PROMPT, "researcher-brief")
            status = self.status()
            self.record("05-brief-proposed", bool((status.get("brief") or {}).get("revision")),
                        {"exit": turn.returncode, "brief": status.get("brief"), "reply": turn.stdout.strip()[-500:]})
        if status.get("state") != "BRIEFING":
            return
        if not (status.get("brief") or {}).get("revision"):
            raise SystemExit("the Researcher did not propose a brief")
        tui.until(lambda: "a start research" in tui.screen(), 30)
        time.sleep(2)
        self.shot("brief-proposed")
        tui.keys("a")
        tui.until(lambda: "Your name" in tui.screen(), 15)  # who agrees: recorded with the decision as attribution
        time.sleep(1)
        tui.tmux("send-keys", "-t", tui.SESSION, "C-u")
        tui.type_fully(REVIEWER)
        self.shot("brief-agree-name")
        tui.keys("Enter")
        agreed = tui.until(lambda: self.status().get("state") == "OPEN", 30)
        time.sleep(3)
        self.shot("brief-agreed")
        self.record("06-brief-agreed-in-panel", agreed, {"state": self.status().get("state"), "brief": (self.status().get("brief") or {}).get("decision")})
        if not agreed:
            raise SystemExit("agreeing the brief in the panel did not open the session")

    # ------------------------------------------------------------------ the research, watched live

    def watch(self, stop: threading.Event) -> None:
        """While a Researcher turn runs: a screenshot of the session page whenever its counts change (at most one a
        minute), each section once in a while, so the screenshots show the page as it fills."""
        last, taken = "", 0.0
        section = 0
        while not stop.wait(15):
            text = tui.screen()
            counts = " ".join(re.findall(r"(?:answered|in progress|not started|finding[s]?|EV-\d+)", text))
            if counts != last and time.time() - taken > 60:
                section = (section + 1) % 5
                self.shot(f"live-{section}")
                tui.keys("Tab")
                last, taken = counts, time.time()

    def research(self) -> None:
        began = time.time()
        confirmed_now = False
        for turn in range(1, self.args.max_turns + 1):
            status = self.status()
            if status.get("state") == "PAUSED":  # the model was disclosed, or a turn ended: the person resumes
                resumed = self.sh([self.dridh, "research", "resume", SESSION], name=f"resume-{turn}")
                self.record(f"07-resume-{turn}", resumed.returncode == 0, {"reason": status.get("pause_reason"), "detail": status.get("pause_detail")})
            if self.needs_confirmation():  # the person confirms the comparison exactly as proposed, typed
                confirmed = run_with_typed_confirmation([self.dridh, "research", "confirm", SESSION, "--reviewer", REVIEWER,
                                                         "--project", str(self.project)], timeout=60)
                confirmed_now = confirmed.exit_code == 0
                self.record(f"08-confirm-comparison-{turn}", confirmed.exit_code == 0 and confirmed.prompted, "")
            if self.folder():
                break
            prompt = RESEARCHER_PROMPT if turn == 1 and not confirmed_now else CONTINUE_PROMPT.format(confirmed=CONFIRMED if confirmed_now else "")
            confirmed_now = False
            stop = threading.Event()
            watcher = threading.Thread(target=self.watch, args=(stop,), daemon=True)
            watcher.start()
            done = self.agent("dridh/researcher", prompt, f"researcher-{turn}")
            stop.set()
            watcher.join(timeout=5)
            status = self.status()
            self.record(f"09-researcher-turn-{turn}", done.returncode == 0,
                        {"state": status.get("state"), "step": status.get("step"), "counts": status.get("counts"), "reply": done.stdout.strip()[-300:]})
            if self.folder():
                break
        folder = self.folder()
        self.record("10-dossier", folder is not None, {"minutes": round((time.time() - began) / 60, 1), "path": str(folder)})
        if folder is None:
            raise SystemExit("no dossier was generated")
        shutil.copy(folder / "001-RESEARCH-DOSSIER.md", self.out / "dossier.md")
        shutil.copy(folder / "001-RESEARCH-DOSSIER.json", self.out / "dossier.json")
        status = self.status()
        (self.out / "status.json").write_text(json.dumps(status, indent=2))
        review = status.get("review") or {}
        if self.args.jev_model:
            self.record("11-jev-review", bool(review.get("reviewed")), {k: review.get(k) for k in ("status", "headline", "provider", "model", "detail")})
        discoveries = self.py(
            "import json; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
            "from dridh.state.store import StateStore; from dridh.research import search;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open();"
            f"print(json.dumps(search.discoveries(s.read(),{SESSION!r}), default=str))")
        (self.out / "discoveries.json").write_text(discoveries or "[]")
        found = json.loads(discoveries or "[]")
        self.record("12-web-search", bool(found), {"searches": len(found), "provider": sorted({d.get("provider") for d in found}),
                                                   "results": sum(len(d.get("results") or []) for d in found)})

    # ------------------------------------------------------------------ the report, by the Report Writer

    def report(self) -> None:
        folder = self.folder()
        for attempt in range(1, 4):
            done = self.agent("dridh/reporter", REPORT_PROMPT if attempt == 1 else
                              f"{REPORT_PROMPT} Dridh refused the last attempt: read its reasons (research.report.context) and write it again.",
                              f"reporter-{attempt}")
            written = folder is not None and (folder / "002-RESEARCH-REPORT.md").is_file()
            self.record(f"13-report-{attempt}", written, {"exit": done.returncode, "reply": done.stdout.strip()[-400:]})
            if written:
                shutil.copy(folder / "002-RESEARCH-REPORT.md", self.out / "report.md")
                return

    # ------------------------------------------------------------------ the reader, every page

    def pages(self, name: str) -> None:
        previous, page = "", 0
        while page < 40:
            tui.keys("NPage")
            time.sleep(1.5)
            text = tui.screen()
            if text == previous:
                break
            previous, page = text, page + 1
            self.shot(f"{name}-page-{page:02d}")

    def session_page(self) -> None:
        """The session page, from wherever the panel is: the reader (b), the Research list (1), or elsewhere (e, 1)."""
        for _ in range(4):
            text = tui.screen()
            if "Now:" in text and f"{SESSION} ·" in text:
                return
            if f"Research {SESSION} ·" in text and "b back to the session" in text:
                tui.keys("b")
            elif "evidence first, decisions second" in text:
                tui.keys("1")
            else:
                tui.research_tab()
            tui.until(lambda: "Now:" in tui.screen(), 15)
        raise SystemExit("the session page did not open")

    def read(self) -> None:
        self.session_page()
        time.sleep(2)
        for name in ("Progress", "Findings", "Sources", "Budget and activity", "Files"):
            tui.until(lambda name=name: f"[{name}]" in tui.screen(), 5)
            time.sleep(1)
            self.shot(f"session-{name.split()[0].lower()}")
            tui.keys("Tab")
        tui.keys("r")
        tui.until(lambda: f"Research {SESSION} ·" in tui.screen(), 60)
        time.sleep(4)
        has_report = "from dossier revision" in tui.screen()
        self.shot("report-top" if has_report else "dossier-top")
        self.pages("report" if has_report else "dossier")
        if has_report:
            tui.keys("t")
            tui.until(lambda: f"Research {SESSION} · dossier revision" in tui.screen(), 30)
            time.sleep(3)
            self.shot("dossier-top")
            self.pages("dossier")

    def decide(self) -> None:
        self.session_page()
        tui.keys("r")
        tui.until(lambda: f"Research {SESSION} ·" in tui.screen() and "b back to the session" in tui.screen(), 60)
        time.sleep(3)
        status = self.status()
        verb, key = ("approve", "a") if not (status.get("dossier") or {}).get("stale") else ("request changes", "c")
        tui.keys(key)
        tui.until(lambda: "Recorded with the decision as attribution" in tui.screen(), 30)
        time.sleep(1)
        if REVIEWER not in tui.screen():
            tui.tmux("send-keys", "-t", tui.SESSION, "C-u")
            tui.type_fully(REVIEWER)
        self.shot("decision-reviewer")
        reason = "" if verb == "approve" else "Re-capture the pages that changed."
        after = ("What should change?",) if reason else ("OpenCode steps aside",)
        for _ in range(3):
            tui.keys("Enter")
            if tui.until(lambda: any(t in tui.screen() for t in after), 10):
                break
        if reason:
            time.sleep(1)
            tui.type_fully(reason)
            tui.keys("Enter")
            tui.until(lambda: "OpenCode steps aside" in tui.screen(), 15)
        self.shot("decision-steps-aside")
        tui.keys("Enter")
        tui.until(lambda: re.search(rf"Type exactly: {verb} {SESSION} ", tui.screen()) is not None, 90)
        self.shot("decision-typed-confirmation-asked")
        phrase = re.findall(rf"Type exactly: ({verb} {SESSION} .+)", tui.screen())[-1].strip()
        tui.tmux("send-keys", "-t", tui.SESSION, "-l", phrase)
        time.sleep(1)
        tui.keys("Enter")
        tui.until(lambda: "[dridh exited 0]" in tui.screen(), 120)
        self.shot("decision-recorded")
        tui.keys("Enter")
        stored = self.py(
            "from pathlib import Path; from dridh.workspace.layout import open_workspace; from dridh.state.store import StateStore;"
            f"i=open_workspace(Path({str(self.project)!r})); s=StateStore(i.state_db,i.workspace_id); s.open();"
            "print(s.read().execute(\"SELECT decision||'|'||actor_name FROM human_decision WHERE decision_type='RESEARCH_DECISION' ORDER BY rowid DESC LIMIT 1\").fetchone()[0])")
        self.record("14-decision-stored", stored.endswith(f"|{REVIEWER}"), stored)


def render_video(frames: Path, video: Path, *, width: int = 1920, longest: float = 2.0) -> bool:
    """recording.jsonl as an mp4: each screen held until the next one, a long wait (a model thinking) shortened to
    `longest` seconds, so the video shows every change without the waiting."""
    if not shutil.which("ffmpeg") or not frames.is_file():
        return False
    from PIL import Image

    lines = [json.loads(line) for line in frames.read_text().splitlines() if line.strip()]
    if not lines:
        return False
    work = video.with_suffix(".frames")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir()
    listing = []
    for i, frame in enumerate(lines):
        png = work / f"{i:05d}.png"
        if not tui.render_png(frame["ansi"], png):
            return False
        image = Image.open(png)
        image.resize((width, round(image.height * width / image.width)), Image.LANCZOS).save(png)
        hold = (lines[i + 1]["t"] - frame["t"]) if i + 1 < len(lines) else 3.0
        listing.append(f"file '{png.name}'\nduration {min(max(hold, 0.2), longest):.2f}\n")
    listing.append(f"file '{work / f'{len(lines) - 1:05d}.png'}'\n")
    (work / "list.txt").write_text("".join(listing))
    done = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(work / "list.txt"),  # noqa: S603, S607
                           "-vf", "fps=10,format=yuv420p", "-c:v", "libx264", "-crf", "23", str(video)], cwd=work, check=False)
    shutil.rmtree(work, ignore_errors=True)
    return done.returncode == 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--question", required=True)
    parser.add_argument("--model", required=True, help="provider/model, as OpenCode names it")
    parser.add_argument("--searxng", default="http://searxng:8080")
    parser.add_argument("--auth", default="", help="an OpenCode auth.json to copy into the throwaway HOME")
    parser.add_argument("--pass-env", nargs="*", default=["OPENROUTER_API_KEY", "OPENAI_API_KEY", "ANTHROPIC_API_KEY"],
                        help="provider keys the terminal's OpenCode reads from the environment (passed, never written)")
    parser.add_argument("--jev-url", default="")
    parser.add_argument("--jev-model", default="")
    parser.add_argument("--jev-key-env", default="")
    parser.add_argument("--web-proxy", default="", help="research.web.proxy.url, when captures must go through a proxy")
    parser.add_argument("--out", required=True)
    parser.add_argument("--home", default="/tmp/live-home")
    parser.add_argument("--dridh", default="")
    parser.add_argument("--opencode", default="")
    parser.add_argument("--max-turns", type=int, default=8)
    parser.add_argument("--turn-timeout", type=int, default=1500)
    parser.add_argument("--decide", action="store_true", help="also decide on the dossier in the terminal panel, typed")
    parser.add_argument("--resume", action="store_true", help="reopen --out's finished project: read, record and decide again")
    args = parser.parse_args()
    run = Run(args)
    if args.resume:
        run.resume()
    else:
        run.setup()
        run.coordinator()
    try:
        run.open_terminal()
        if not args.resume:
            run.brief()
            run.research()
            run.report()
        run.read()
        if args.decide:
            run.decide()
    finally:
        run.close_terminal()
        video = run.recording.with_suffix(".mp4")
        made = render_video(run.recording, video)
        run.record("15-recording", made, str(video) if made else "ffmpeg or Pillow is not installed")
    failed = [s["step"] for s in run.steps if not s["ok"]]
    log(f"done: {len(run.steps)} steps, failed: {failed or 'none'}; evidence in {args.out}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
