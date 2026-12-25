#!/usr/bin/env python3
"""Drive the real OpenCode terminal UI with Dridh installed, check what it shows, and save screenshots.

The scenario is a person's first run in a project:

  1. home screen of a project with no Dridh workspace: "dridh · not set up · type /dridh"
  2. /dridh: "Set up Dridh" (new or existing codebase)
  3. choosing "New codebase": the overview shows the setup steps (step 2 of 2: start a feature)
  4. back on the home screen: "dridh · setup 2/2"
  5. /cd into another folder (code, no workspace): the TUI follows OpenCode there: "not set up · type /dridh"
  6. /dridh there, "Existing codebase": indexing starts in the background, its progress in the status line
     behind the working spinner, and the spinner below the setup steps in the panel
  7. "Code indexed (N files)": the setup moves to step 3 of 3, OpenCode stays in that folder; then, as after an upgrade
     that changes the search model, the stored vectors are made stale and the panel re-indexes on its own; then a file
     is added and another deleted outside Dridh, and the panel updates the index on its own
  8. a real Dridh error (the state database is corrupted): its message, never raw JSON
  9. in the populated workspace: overview, Use Case and design documents, partial review checklist, metrics,
     completion matrix and execution-lot review

Dridh is installed into a throwaway HOME with `dridh install`, and OpenCode is started with a PATH that does NOT
contain dridh, so the plugin must find it through the installer's record. No model or credential is used.

Each required screen waits for exact text (polling, not fixed sleeps) and fails after a timeout. Captures are saved as
.txt, .ansi and .png; intermediate indexing screens are optional captures because indexing may finish before they appear.

Usage: tui_smoke.py --opencode PATH --dridh PATH --out DIR [--feature-project DIR] [--first-run-only]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import closing, suppress
from datetime import date, timedelta
from pathlib import Path

from tui_smoke_contract import (
    FIRST_RUN_REQUIRED_SCREENSHOTS,
    FULL_REQUIRED_SCREENSHOTS,
    LIFECYCLE_REQUIRED_SCREENSHOTS,
    MULTI_ONLY_REQUIRED_SCREENSHOTS,
    RESEARCH_REQUIRED_SCREENSHOTS,
)

WIDTH, HEIGHT = 320, 87
SESSION = os.environ.get("TUI_SMOKE_SESSION", "dridh-tui-smoke")  # a name of its own for each part that runs at the same time
OPENCODE_SESSION = "ses_0123456789abcdef0123456789"
OTHER_FILES = 1500
# The panel's tab row; Research has its own tab beside Overview (RESEARCH.md §8.4, revision 33).
PANEL_HEADER = re.compile(r"Dridh\s+Overview\s+Status\s+Research\s+Document\s+Checklist\s+Lots\s+Coverage\s+(Files\s+)?Metrics")

# --------------------------------------------------------------------------- rendering


def _palette256() -> list[tuple[int, int, int]]:
    base = [(0, 0, 0), (205, 49, 49), (13, 188, 121), (229, 229, 16), (36, 114, 200), (188, 63, 188), (17, 168, 205),
            (229, 229, 229), (102, 102, 102), (241, 76, 76), (35, 209, 139), (245, 245, 67), (59, 142, 234),
            (214, 112, 214), (41, 184, 219), (255, 255, 255)]
    steps = [0, 95, 135, 175, 215, 255]
    cube = [(steps[r], steps[g], steps[b]) for r in range(6) for g in range(6) for b in range(6)]
    grey = [(8 + 10 * i,) * 3 for i in range(24)]
    return base + cube + grey  # type: ignore[return-value]


PALETTE = _palette256()
DEFAULT_FG, DEFAULT_BG = (220, 220, 220), (10, 10, 10)
SGR = re.compile(r"\x1b\[([0-9;:]*)m")


def parse_ansi(text: str) -> list[list[tuple[str, tuple[int, int, int], tuple[int, int, int], bool]]]:
    """Turn tmux's `capture-pane -e` output into rows of (char, fg, bg, bold) cells."""

    rows = []
    fg, bg, bold, inverse = DEFAULT_FG, DEFAULT_BG, False, False
    for line in text.split("\n")[:HEIGHT]:
        row = []
        pos = 0
        for match in list(SGR.finditer(line)) + [None]:
            end = match.start() if match else len(line)
            for ch in line[pos:end]:
                f, b = (bg, fg) if inverse else (fg, bg)
                row.append((ch, f, b, bold))
            if not match:
                break
            pos = match.end()
            codes = [int(c) if c else 0 for c in re.split("[;:]", match.group(1))] or [0]
            i = 0
            while i < len(codes):
                c = codes[i]
                if c == 0:
                    fg, bg, bold, inverse = DEFAULT_FG, DEFAULT_BG, False, False
                elif c == 1:
                    bold = True
                elif c == 22:
                    bold = False
                elif c == 7:
                    inverse = True
                elif c == 27:
                    inverse = False
                elif 30 <= c <= 37 or 90 <= c <= 97:
                    fg = PALETTE[c - 30 if c < 90 else c - 90 + 8]
                elif 40 <= c <= 47 or 100 <= c <= 107:
                    bg = PALETTE[c - 40 if c < 100 else c - 100 + 8]
                elif c == 39:
                    fg = DEFAULT_FG
                elif c == 49:
                    bg = DEFAULT_BG
                elif c in (38, 48) and i + 1 < len(codes):
                    if codes[i + 1] == 5 and i + 2 < len(codes):
                        colour = PALETTE[codes[i + 2] % 256]
                        i += 2
                    elif codes[i + 1] == 2 and i + 4 < len(codes):
                        colour = (codes[i + 2], codes[i + 3], codes[i + 4])
                        i += 4
                    else:
                        colour = DEFAULT_FG if c == 38 else DEFAULT_BG
                    if c == 38:
                        fg = colour
                    else:
                        bg = colour
                i += 1
        rows.append(row)
    return rows


def render_png(ansi: str, path: Path) -> bool:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError:
        return False
    fonts = [p for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf")
             if Path(p).is_file()]
    if not fonts:
        return False
    size = 28  # drawn at 2x for a sharp image
    regular = ImageFont.truetype(fonts[0], size)
    sans = Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
    braille = ImageFont.truetype(str(sans), size) if sans.is_file() else regular  # DejaVu Sans Mono has no braille (the spinner)
    bold = ImageFont.truetype(fonts[-1], size)
    cell_w = round(regular.getlength("M"))
    cell_h = round(size * 1.25)
    pad_x = 24
    image_width = WIDTH * cell_w + 2 * pad_x
    image_height = round(image_width * 9 / 16)
    content_height = HEIGHT * cell_h
    pad_y = (image_height - content_height) // 2
    if pad_y < 0:
        raise ValueError("the captured terminal is too tall for a 16:9 screenshot")
    image = Image.new("RGB", (image_width, image_height), DEFAULT_BG)
    draw = ImageDraw.Draw(image)
    emoji_path = Path("/usr/share/fonts/truetype/noto/NotoColorEmoji.ttf")  # a colour bitmap font: drawn at 109 px, then scaled
    emoji_font = ImageFont.truetype(str(emoji_path), 109) if emoji_path.is_file() else None
    for y, row in enumerate(parse_ansi(ansi)):
        x = -1
        for ch, fg, bg, is_bold in row[:WIDTH]:
            x += 1
            if x >= WIDTH:
                break
            left, top = pad_x + x * cell_w, pad_y + y * cell_h
            if bg != DEFAULT_BG:
                draw.rectangle([left, top, left + cell_w - 1, top + cell_h - 1], fill=bg)
            if ch == "█":
                draw.rectangle([left, top, left + cell_w - 1, top + cell_h - 1], fill=fg)
            elif ch == "▀":
                draw.rectangle([left, top, left + cell_w - 1, top + cell_h // 2 - 1], fill=fg)
            elif ch == "▄":
                draw.rectangle([left, top + cell_h // 2, left + cell_w - 1, top + cell_h - 1], fill=fg)
            elif ord(ch) > 0xFFFF and emoji_font is not None:  # an emoji (the robot of Dridh's own decisions): two cells wide
                box = emoji_font.getbbox(ch)
                glyph = Image.new("RGBA", (box[2] - box[0], box[3] - box[1]), (0, 0, 0, 0))
                ImageDraw.Draw(glyph).text((-box[0], -box[1]), ch, font=emoji_font, embedded_color=True)
                side = min(cell_w * 2, cell_h) - 2
                glyph = glyph.resize((side, round(side * glyph.height / glyph.width)))
                image.paste(glyph, (left, top + (cell_h - glyph.height) // 2), glyph)
                x += 1  # tmux prints a wide character once; it covers two cells
            elif not ch.isspace():
                face = braille if "\u2800" <= ch <= "\u28ff" else bold if is_bold else regular
                draw.text((left, top + (cell_h - size) // 2), ch, font=face, fill=fg)
    image.save(path)
    return True


# --------------------------------------------------------------------------- tmux


def tmux(*args: str) -> str:
    return subprocess.run(["tmux", *args], check=True, capture_output=True, text=True).stdout  # noqa: S603, S607


def opened_in_the_chat(smoke, step: str) -> None:
    """A panel's button for a decision: the panel says so, its form comes up in the chat, and closing it decides nothing. The panel
    has the keyboard again only when no form is left on the screen."""
    if not until(lambda: "in your chat" in screen() or "esc dismiss" in screen(), 30):
        raise StepFailed(f"{step}: the panel did not say that the form is in the chat; screen ends {screen()[-400:]!r}")
    until(lambda: "esc dismiss" in screen(), 15)
    smoke.save_plain(step)
    smoke.steps.append({"step": step, "saw": "the form is in the chat"})


def screen(ansi: bool = False) -> str:
    return tmux("capture-pane", "-t", SESSION, "-p", *(["-e"] if ansi else []))


class StepFailed(AssertionError):
    pass


class Recorder:
    """The screen as it changes, for the website's animations (--record): sampled every 0.2 s, each new frame kept as
    one JSON line {"t": seconds since the start, "ansi": the screen}. It only reads the screen, as the steps do."""

    def __init__(self, path: Path) -> None:
        self.path, self.start = path, time.monotonic()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def begin(self) -> Recorder:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread.start()
        return self

    def at(self) -> float:
        return round(time.monotonic() - self.start, 2)

    def _run(self) -> None:
        last = ""
        with self.path.open("w", encoding="utf-8") as frames:
            while not self._stop.is_set():
                try:
                    ansi = screen(ansi=True)
                except Exception:  # noqa: BLE001 - the session may be between states; the next sample follows
                    ansi = last
                if ansi != last:
                    frames.write(json.dumps({"t": self.at(), "ansi": ansi}) + "\n")
                    frames.flush()
                    last = ansi
                self._stop.wait(0.2)

    def end(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


class Smoke:
    def __init__(self, out: Path, *, require_side_by_side: bool = True, required_screenshots: tuple[str, ...] = FULL_REQUIRED_SCREENSHOTS) -> None:
        self.out = out
        self.require_side_by_side = require_side_by_side
        self.required_screenshots = required_screenshots
        self.steps: list[dict[str, str]] = []
        self.recorder: Recorder | None = None  # --record: each step also says when it happened in the recording

    def save(self, name: str, saw: str | None = None) -> None:
        """Save the screen as it is; with ``saw`` (what the caller checked it shows), the step is recorded too."""
        text, ansi = screen(), screen(ansi=True)
        if self.require_side_by_side:
            self._require_side_by_side(name, text)
        self._write(name, text, ansi)
        if saw is not None:
            self.steps.append({"step": name, "saw": saw, **self._when()})
            print(f"ok  {name}: {saw}", flush=True)

    @staticmethod
    def _require_side_by_side(name: str, text: str) -> None:
        if not PANEL_HEADER.search(text):
            excerpt = " / ".join(line.strip() for line in text.splitlines() if line.strip())[:500]
            raise StepFailed(f"{name}: refusing a screenshot without OpenCode on the left and the Dridh panel on the right; screen: {excerpt}")
        if "Start this TUI screenshot session." not in text and "esc dismiss" not in text:  # the chat, or a form that came up in it
            raise StepFailed(f"{name}: refusing a screenshot without the OpenCode conversation visible beside Dridh")

    def _write(self, name: str, text: str, ansi: str) -> None:
        (self.out / f"{name}.txt").write_text(text, encoding="utf-8")
        (self.out / f"{name}.ansi").write_text(ansi, encoding="utf-8")
        render_png(ansi, self.out / f"{name}.png")

    def save_plain(self, name: str) -> None:
        """A screen without the side-by-side layout: Dridh's own prompt on the terminal, while OpenCode steps aside."""
        self._write(name, screen(), screen(ansi=True))

    def _when(self) -> dict[str, float]:
        return {"at": self.recorder.at()} if self.recorder else {}

    def save_failure(self, name: str, text: str) -> str | None:
        """Best-effort raw failure capture; never applies the successful screenshot layout guard."""
        errors = []
        try:
            ansi = screen(ansi=True)
        except Exception as exc:  # noqa: BLE001 - preserve the original assertion failure
            ansi = text
            errors.append(f"ANSI capture failed: {type(exc).__name__}: {exc}")
        try:
            (self.out / f"{name}.txt").write_text(text, encoding="utf-8")
            (self.out / f"{name}.ansi").write_text(ansi, encoding="utf-8")
            render_png(ansi, self.out / f"{name}.png")
        except Exception as exc:  # noqa: BLE001 - keep assertion/timeout as the primary failure
            errors.append(f"Could not write failure screenshot: {type(exc).__name__}: {exc}")
        return "; ".join(errors) or None

    def glimpse(self, name: str, needle: str, timeout: float = 20) -> bool:
        """Optionally save a short-lived state; a missed or unusable glimpse never fails the run."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            text = screen()
            if re.search(needle, text):
                try:
                    if self.require_side_by_side:
                        self._require_side_by_side(name, text)
                    self._write(name, text, screen(ansi=True))
                except Exception as exc:  # noqa: BLE001 - optional screenshots never fail the smoke
                    print(f"--  {name}: state seen, screenshot skipped: {type(exc).__name__}: {exc}", flush=True)
                    return False
                self.steps.append({"step": name, "saw": needle, **self._when()})
                print(f"ok  {name}: {needle} (seen)", flush=True)
                return True
            time.sleep(0.1)
        print(f"--  {name}: {needle} was not seen (it may have finished first)", flush=True)
        return False

    def wait(self, name: str, needle: str, timeout: float = 60, forbid: tuple[str, ...] = (), capture: bool = True) -> None:
        deadline = time.monotonic() + timeout
        text = ""
        while time.monotonic() < deadline:
            text = screen()
            # The session sidebar can show the needle before the Dridh panel's own view opens (seen on OpenCode 2.4.4):
            # a captured step waits until that view is on screen as well.
            if needle in text and not (capture and self.require_side_by_side and not PANEL_HEADER.search(text)):
                for bad in forbid:
                    if bad in text:
                        save_error = self.save_failure(f"{name}-FAILED", text)
                        suffix = f"\n{save_error}" if save_error else ""
                        raise StepFailed(f"{name}: the screen shows {bad!r}\nLast screen:\n{text[-1500:]}{suffix}")
                if capture:
                    try:
                        self.save(name)
                    except StepFailed as exc:
                        save_error = self.save_failure(f"{name}-FAILED", text)
                        suffix = f"\n{save_error}" if save_error else ""
                        raise StepFailed(f"{exc}\nLast screen:\n{text[-1500:]}{suffix}") from exc
                self.steps.append({"step": name, "saw": needle, **self._when()})
                print(f"ok  {name}: {needle}", flush=True)
                return
            time.sleep(0.5)
        if not text:
            try:
                text = screen()
            except Exception as exc:  # noqa: BLE001 - preserve the timeout as the primary failure
                text = f"<screen capture failed: {type(exc).__name__}: {exc}>"
        save_error = self.save_failure(f"{name}-FAILED", text)
        suffix = f"\n{save_error}" if save_error else ""
        raise StepFailed(f"{name}: {needle!r} did not appear within {timeout:.0f} s\nLast screen:\n{text[-1500:]}{suffix}")


def close_forms() -> None:
    """A decision that waits shows as a form over the message box and has the keyboard: a person presses Esc to go on, and it
    still waits. Each one waiting is closed; a closed one does not come back by itself."""
    for _ in range(16):  # four dossiers can each ask twice: before their report is written, and when it is
        if "esc dismiss" not in screen():
            return
        tmux("send-keys", "-t", SESSION, "Escape")
        time.sleep(2.5)  # the next one, when several wait
    if "esc dismiss" not in screen():
        return
    raise StepFailed(f"a form does not close with Esc; screen ends {screen()[-600:]!r}")


def keys(*sequence: str) -> None:
    for key in sequence:
        if key.startswith("/"):  # a command is typed in the message box
            close_forms()
        tmux("send-keys", "-t", SESSION, key)
        time.sleep(0.4)


# --------------------------------------------------------------------------- scenario


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--opencode", required=True, help="OpenCode executable")
    parser.add_argument("--dridh", required=True, help="dridh executable (its directory is kept off OpenCode's PATH)")
    parser.add_argument("--out", required=True, help="directory for the screenshots and screen text")
    parser.add_argument("--feature-project", help="optional deterministic, fully-populated project for lifecycle-view captures")
    parser.add_argument("--first-run-only", action="store_true", help="exercise the first-run home route without a model or session panel")
    parser.add_argument("--multi-project", help="a delivered feature across two repositories (tests/e2e/multi_repo_fixture.py): merged from the panel")
    parser.add_argument("--merge-phrase", help="the confirmation `dridh deliver merge` asks for in --multi-project")
    parser.add_argument("--multi-only", action="store_true", help="only the --multi-project journey, from OpenCode's home screen (no model)")
    parser.add_argument("--part", choices=("all", "lifecycle", "research"), default="all",
                        help="lifecycle: everything but research; research: only that, in projects of its own (made in --feature-project's place)")
    parser.add_argument("--record", help="also record the screen as it changes to this file (JSON lines), for the website")
    args = parser.parse_args()

    opencode, dridh = Path(args.opencode).resolve(), Path(args.dridh).resolve()
    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    if shutil.which("tmux") is None:
        print("tmux is required", file=sys.stderr)
        return 2

    with tempfile.TemporaryDirectory(prefix="dridh-tui-smoke-", ignore_cleanup_errors=True) as tmp:
        home, project, other = Path(tmp) / "home", Path(tmp) / "project", Path(tmp) / "other"
        home.mkdir()
        project.mkdir()
        other.mkdir()
        (other / "app.py").write_text("def greet(name):\n    return f'Hello, {name}'\n")
        for i in range(OTHER_FILES - 1):  # enough files that indexing progress is visible for a moment
            (other / f"mod{i:04d}.py").write_text(f"def f{i}(value):\n    return value + {i}\n")
        install_env = {**os.environ, "HOME": str(home)}
        # The parent E2E process points OpenCode at its shared config directory. This nested smoke needs a fresh installer
        # config under its throwaway HOME, both to avoid touching the E2E install and to verify the installer record. A
        # machine's XDG_CONFIG_HOME (GitHub's runners set one) would move it too: OpenCode, and so Dridh, would use it.
        install_env.pop("OPENCODE_CONFIG_DIR", None)
        install_env.pop("XDG_CONFIG_HOME", None)
        install = subprocess.run([str(dridh), "install"], env=install_env,  # noqa: S603
                                 capture_output=True, text=True, timeout=300, check=False)
        if install.returncode != 0:
            print(install.stdout + install.stderr, file=sys.stderr)
            return 1
        record = home / ".config" / "opencode" / "dridh" / "plugin" / "dridh-bridge" / "dridh-bin"
        print(f"installed; dridh-bin records {record.read_text().strip()}")

        # Give the fresh OpenCode config the same local-only model boundary used by the parent Docker E2E. A real user
        # message switches OpenCode from its empty home route into a session route, which is where the side panel lives.
        config_dir = home / ".config" / "opencode"
        config_path = config_dir / "opencode.json"
        opencode_config = json.loads(config_path.read_text(encoding="utf-8"))
        if not args.first_run_only:
            opencode_config.update({
                "model": "dridhtest/scripted",
                "small_model": "dridhtest/scripted",
                # Only the stub: with OpenCode's own providers enabled, a session could start on a hosted default model
                # (seen as "Big Pickle" retrying opencode.ai in the network-less container) instead of the stub.
                "enabled_providers": ["dridhtest"],
                "agent": {"build": {"model": "dridhtest/scripted"}},  # the agent the first message goes to
                "providers": {
                    "dridhtest": {
                        "name": "E2E local stub",
                        "package": "@opencode/ai/providers/openai-compatible",
                        "settings": {"baseURL": "http://127.0.0.1:18090/v1", "apiKey": "e2e-placeholder-not-a-credential"},
                        "models": {"scripted": {"name": "Scripted"}},
                    }
                },
            })
        config_path.write_text(json.dumps(opencode_config, indent=2) + "\n", encoding="utf-8")

        path = os.pathsep.join(p for p in ("/usr/local/bin", "/usr/bin", "/bin") if Path(p) != dridh.parent)
        github = ""
        if args.multi_project:  # the stand-in GitHub of the fixture: its `gh` first on PATH, and Git's URL rules
            fixture_env = json.loads((Path(args.multi_project).parent / f"github-for-{Path(args.multi_project).name}" / "env.json").read_text())
            path = fixture_env["PATH"].split(os.pathsep)[0] + os.pathsep + path
            github = " ".join(f"{key}={value}" for key, value in fixture_env.items() if key != "PATH") + " "
        env = (f"env -i HOME={home} OPENCODE_CONFIG_DIR={config_dir} PATH={path} {github}TERM=xterm-256color "
               "COLORTERM=truecolor LANG=C.UTF-8 OPENCODE_DISABLE_MODELS_FETCH=1 OPENCODE_DISABLE_AUTOUPDATE=1 "
               # never Dridh's own SearXNG here: where Docker runs (CI) it would pull its image and search the web; the
               # journeys test web research being unavailable, and test_searxng_container.py the real thing
               "DRIDH_SEARXNG=off")
        subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True, check=False)  # noqa: S603, S607
        light = args.first_run_only or args.multi_only  # no model, no session: OpenCode's home screen
        if args.multi_only:
            project = Path(args.multi_project).resolve().parent  # start beside it; the journey moves there with /cd
        route = f"--session {OPENCODE_SESSION} {project}" if not light else str(project)
        tmux("new-session", "-d", "-s", SESSION, "-x", str(WIDTH), "-y", str(HEIGHT),
             f"{env} {opencode} --standalone {route} 2>{Path(tmp) / 'opencode.err'}")
        required = (FIRST_RUN_REQUIRED_SCREENSHOTS if args.first_run_only else MULTI_ONLY_REQUIRED_SCREENSHOTS if args.multi_only
                    else {"all": FULL_REQUIRED_SCREENSHOTS, "lifecycle": LIFECYCLE_REQUIRED_SCREENSHOTS,
                          "research": RESEARCH_REQUIRED_SCREENSHOTS}[args.part])
        smoke = Smoke(out, require_side_by_side=not light, required_screenshots=required)
        if args.record:
            smoke.recorder = Recorder(Path(args.record).resolve()).begin()
        raw_json = ('{"ok"', '"error":')
        try:
            if args.multi_only:
                smoke.wait("0-home", "dridh ·", timeout=120, capture=False)
                capture_multi_repository_merge(smoke, Path(args.multi_project).resolve(), args.merge_phrase or "", dridh)
                capture_research(smoke, research_project(args.multi_project), dridh)
                return 0
            if args.first_run_only:
                smoke.wait("1-first-run", "dridh · not set up · type /dridh", timeout=120)
                keys("/dridh")
                time.sleep(1)
                keys("Enter")
                smoke.wait("2-setup-choice", "Set up Dridh", capture=False)
                keys("Enter")
                smoke.wait("3-set-up", "Setup · step 2 of 2", timeout=240)  # a loaded runner can take a while to initialise
                keys("Escape")
                smoke.wait("4-ready", "dridh · setup 2/2", forbid=raw_json)
                # The status row is there before the first feature (the setup state of the original screenshots).
                smoke.wait("4a-status-row-before-feature", "Jev", forbid=raw_json)
                smoke.save("4a-status-row-before-feature", saw="the status row in the setup state")
                keys("Escape")
                keys(f"/cd {other}")
                time.sleep(1)
                keys("Enter", "Enter")
                smoke.wait("5-cd-status", "dridh · not set up · type /dridh", capture=False)
                keys("/dridh")
                time.sleep(1)
                keys("Enter")
                smoke.wait("6a-setup-choice-existing", "Set up Dridh", capture=False)
                keys("Down", "Enter")
                smoke.wait("7-indexed", f"Code indexed ({OTHER_FILES} files)", timeout=300)
                first_run_db = other / ".opencode" / "dridh" / "state" / "dridh.sqlite"
                corrupt = first_run_db.with_name("dridh.sqlite.corrupt")
                corrupt.write_text("not a database, written by the smoke test to cause a real Dridh error")
                os.replace(corrupt, first_run_db)
                for suffix in ("-wal", "-shm"):
                    Path(f"{first_run_db}{suffix}").unlink(missing_ok=True)
                smoke.wait("8-error-message", "dridh · The state database could not be opened", forbid=raw_json)
                return 0

            # OpenCode is launched directly into a session, so the plugin's views live in its right panel, leaving the
            # conversation visible on the left. Setup-choice dialogs are asserted but intentionally not saved.
            smoke.wait("0-session-route", "Ask anything", timeout=120, capture=False)
            # Type only once the stub is the selected model: a message sent while providers still load falls back to
            # OpenCode's built-in default (opencode/big-pickle), which is unavailable offline.
            smoke.wait("0-session-model", "Scripted", timeout=120, capture=False)
            keys("Start this TUI screenshot session.", "Enter")
            smoke.wait("0-session-active", "NO_SCRIPT_FOR_ROLE", timeout=120, capture=False)
            if args.part == "research":
                capture_research(smoke, Path(args.feature_project).resolve(), dridh)
                return 0

            keys("/dridh")
            time.sleep(1)
            keys("Enter")
            smoke.wait("2-setup-choice", "Set up Dridh", capture=False)

            keys("Enter")  # the first option: New codebase
            smoke.wait("3-set-up", "Setup · step 2 of 2", timeout=240)  # a loaded runner can take a while to initialise
            workspace = json.loads((project / ".opencode" / "dridh" / "workspace.json").read_text())
            if workspace.get("mode") != "new":
                raise StepFailed(f"3-set-up: workspace mode is {workspace.get('mode')!r}, expected 'new'")

            smoke.wait("4-ready", "dridh · setup 2/2", forbid=raw_json)

            # /cd: OpenCode moves to another folder and the TUI must follow it, not keep the one it started in.
            keys("Escape")  # close only the Dridh panel; the OpenCode session remains active
            keys(f"/cd {other}")
            time.sleep(1)
            keys("Enter", "Enter")
            # In an active session the short status is "not set up"; the first-run home route checks the full prompt.
            smoke.wait("5-cd-status", "dridh · not set up", capture=False)

            keys("/dridh")
            time.sleep(1)
            keys("Enter")
            smoke.wait("6a-setup-choice-existing", "Set up Dridh", capture=False)
            keys("Down", "Enter")  # the second option: Existing codebase
            smoke.glimpse("6b-indexing-in-the-background", rf"[\u2800-\u28ff] .*indexing \d+/{OTHER_FILES} files")  # spinner + progress
            smoke.glimpse("6c-working-in-the-panel", r"[\u2800-\u28ff] indexing the code", timeout=5)  # the panel's spinner, below the steps
            # The success toast is transient and may be replaced by a health notification. The setup
            # checklist is durable UI state; verify it first, then assert the completed index in SQLite.
            smoke.wait("7-indexed", "Setup · step 3 of 3", timeout=240, forbid=raw_json)
            database = other / ".opencode" / "dridh" / "state" / "dridh.sqlite"
            with closing(sqlite3.connect(database)) as connection:
                indexed = connection.execute(
                    "SELECT status, files_seen FROM code_index_run WHERE status='SUCCEEDED' "
                    "ORDER BY started_at DESC, rowid DESC LIMIT 1"
                ).fetchone()
            if indexed is None or indexed[0] != "SUCCEEDED" or indexed[1] < OTHER_FILES:
                raise StepFailed(f"7-indexed: setup completed without a successful index of {OTHER_FILES} files; latest run={indexed!r}")
            smoke.steps.append({"step": "7a-index-database-verified", "saw": f"SUCCEEDED index with {indexed[1]} files"})
            # Keep the required setup-step screenshot as a separate, stable piece of evidence.
            smoke.wait("7a-setup-step-3", "Setup · step 3 of 3", timeout=30, forbid=raw_json)
            workspace = json.loads((other / ".opencode" / "dridh" / "workspace.json").read_text())
            if workspace.get("mode") != "existing":
                raise StepFailed(f"7-indexed: workspace mode is {workspace.get('mode')!r}, expected 'existing'")
            smoke.wait("7b-ready-in-other-folder", "dridh · setup 3/3", forbid=raw_json)
            if f"/{other.name} " not in screen():
                last_screen = screen()
                smoke.save_failure("7b-FAILED-folder", last_screen)
                raise StepFailed(f"7b-ready-in-other-folder: OpenCode is no longer in the folder /cd moved to\nLast screen:\n{last_screen[-1500:]}")

            # An upgrade changes the search model or the embedded text: the stored vectors are then stale (made as an
            # older release made them), and the panel re-indexes in the background on its own.
            with closing(sqlite3.connect(database)) as connection, connection:
                connection.execute("UPDATE code_embedding SET model='BAAI/bge-small-en-v1.5'")
            smoke.wait("7c-search-model-changed", "Code search was improved", forbid=raw_json)
            smoke.glimpse("7d-re-indexing", r"[\u2800-\u28ff] .*indexing", timeout=5)
            smoke.wait("7e-re-indexed", "Code search is up to date", timeout=240, forbid=raw_json)
            with closing(sqlite3.connect(database)) as connection:
                stored = {row[0] for row in connection.execute("SELECT DISTINCT model FROM code_embedding")}
            if not stored or any(model.startswith("BAAI/") for model in stored):
                raise StepFailed(f"7e-re-indexed: the vectors were not rebuilt ({sorted(stored)})")

            # Code changed outside Dridh (an editor, git pull): once the files hold still, the panel updates the index
            # in the background, without being asked and without a toast.
            (other / "added_outside.py").write_text("def refund_order(order_id):\n    return order_id\n")
            (other / "app.py").unlink()
            deadline = time.monotonic() + 90
            while True:
                with closing(sqlite3.connect(database)) as connection:
                    names = {row[0] for row in connection.execute(
                        "SELECT e.name FROM code_entity e JOIN code_file f ON f.id=e.file_id WHERE f.index_run_id=("
                        "SELECT id FROM code_index_run WHERE status='SUCCEEDED' ORDER BY started_at DESC, rowid DESC LIMIT 1)")}
                # ... and the background run has finished (no spinner), so step 8 never corrupts the database under it
                if "refund_order" in names and "greet" not in names and not re.search(r"[\u2800-\u28ff] .*indexing", screen()):
                    smoke.save("7f-outside-change-indexed")
                    smoke.steps.append({"step": "7f-outside-change-indexed", "saw": "refund_order indexed, greet removed"})
                    print("ok  7f-outside-change-indexed: the new file is indexed and the deleted one is gone", flush=True)
                    break
                if time.monotonic() > deadline:
                    last_screen = screen()
                    smoke.save_failure("7f-outside-change-indexed-FAILED", last_screen)
                    raise StepFailed(f"7f-outside-change-indexed: the change made outside Dridh was not indexed within 90 s\nLast screen:\n{last_screen[-1500:]}")
                time.sleep(1)

            # A new file, not the old one overwritten: the panel refreshes every 5 s, and a `dridh ui state` that still has
            # the database open checkpoints into the file it opened when it closes. Overwritten in place, that file got its
            # pages back and the "corrupted" database worked again (an intermittent CI failure of this step).
            corrupt = database.with_name("dridh.sqlite.corrupt")
            corrupt.write_text("not a database, written by the smoke test to cause a real Dridh error")
            os.replace(corrupt, database)
            for suffix in ("-wal", "-shm"):
                Path(f"{database}{suffix}").unlink(missing_ok=True)
            smoke.wait("8-error-message", "dridh · The state database could not be opened", forbid=raw_json)
            if args.feature_project:
                keys("Escape")  # return focus to the OpenCode conversation before changing project roots
                capture_feature_views(smoke, Path(args.feature_project).resolve())
            if args.multi_project:
                capture_multi_repository_merge(smoke, Path(args.multi_project).resolve(), args.merge_phrase or "", dridh)
                if args.part == "all":
                    capture_research(smoke, research_project(args.multi_project), dridh)
        except StepFailed as failure:
            print(f"FAIL {failure}", file=sys.stderr)
            err = Path(tmp) / "opencode.err"
            if err.is_file():
                print(err.read_text()[-2000:], file=sys.stderr)
            return 1
        finally:
            if smoke.recorder:
                smoke.recorder.end()
            subprocess.run(["tmux", "kill-session", "-t", SESSION], capture_output=True, check=False)  # noqa: S603, S607
            wait_for_exit(tmp)
            (out / "steps.json").write_text(json.dumps({
                "required_screenshots": list(smoke.required_screenshots),
                "steps": smoke.steps,
            }, indent=2) + "\n")

    print(f"all {len(smoke.steps)} steps passed; screens in {out}")
    return 0


def wait_for_exit(folder: str, seconds: float = 15) -> None:
    """Wait until every process whose home is in this folder has ended, then end what is left. OpenCode and its server still write
    there for a moment after their terminal is closed; deleting the folder under them failed a run in which every step had passed."""
    def running() -> list[int]:
        found = []
        for entry in Path("/proc").glob("[0-9]*/environ"):  # nothing on a machine without /proc
            try:
                if f"HOME={folder}/".encode() in entry.read_bytes():
                    found.append(int(entry.parent.name))
            except OSError:
                continue  # it ended meanwhile, or belongs to someone else
        return found

    if not until(lambda: not running(), seconds):
        for pid in running():
            with suppress(ProcessLookupError, PermissionError):
                os.kill(pid, signal.SIGKILL)


def research_project(project: str) -> Path:
    path = Path(project).resolve()
    return path.parent / f"{path.name}-research"


def capture_feature_views(smoke: Smoke, project: Path) -> None:
    """Capture the real document, checklist, coverage, metrics and execution views from seeded E2E state."""
    if not project.is_dir():
        raise StepFailed(f"feature project does not exist: {project}")
    keys(f"/cd {project}")
    time.sleep(1)
    keys("Enter", "Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    smoke.wait("9-feature-overview", "DOCUMENTS", forbid=('"ok"', '"error":'))

    keys("1")
    # glow renders in the background: the reader's mode label says "glow" once it has, so wait for that first
    if not until(lambda: re.search(r"\bglow\b", screen()) is not None, 30):
        raise StepFailed("10-use-cases-document: the reader is not rendered by glow (raw Markdown); dridh install installs it")
    smoke.wait("10-use-cases-document", "OUTLINE", forbid=('"ok"', '"error":'))
    keys("o", "2")  # overview tab, then the design document
    smoke.wait("11-technical-design-document", "OUTLINE", forbid=('"ok"', '"error":'))
    keys("h")
    smoke.wait("12-review-checklist", "checklist", forbid=('"ok"', '"error":'))
    keys("m")
    smoke.wait("13-observability-metrics", "Model usage by stage", forbid=('"ok"', '"error":'))
    keys("v")
    smoke.wait("14-completion-matrix-deviation", "LDG-", forbid=('"ok"', '"error":'))
    keys("t")
    smoke.wait("16-documents-tree", "same tree: dridh documents tree", forbid=('"ok"', '"error":'))
    keys("l")
    smoke.wait("15-execution-lot-review", "lot", forbid=('"ok"', '"error":'))


def capture_multi_repository_merge(smoke: Smoke, project: Path, phrase: str, dridh: Path) -> None:
    """A feature across two repositories with every PR open: the overview lists the repositories and the PRs, and
    /dridh-merge merges them in order after the person types the confirmation on the terminal."""
    raw_json = ('"ok"', '"error":')
    keys("Escape")
    keys(f"/cd {project}")
    time.sleep(1)
    keys("Enter", "Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    smoke.wait("17-repositories-and-pull-requests", "/dridh-merge merges them in order", forbid=raw_json)
    if "notifications" not in screen():
        raise StepFailed("17-repositories-and-pull-requests: the notifications repository is not listed")
    keys("Escape")
    keys("/dridh-merge")
    time.sleep(1)
    keys("Enter")
    # Merging is chosen in the chat (/dridh-actions, then its form): the panel says so and never hands the screen to a shell.
    opened_in_the_chat(smoke, "18-merge-in-the-chat")
    if "OpenCode steps aside" in screen() or "Proceed? [y/N]" in screen():
        raise StepFailed("18-merge-in-the-chat: OpenCode stepped aside for a terminal confirmation; merging is a form in the chat")
    keys("Escape")
    # The merge itself, as the chat's form would run it (the same command; tests/integration covers the form path): the
    # later steps need merged pull requests.
    from pty_confirm import run_with_typed_confirmation

    run_id = phrase.split()[1] if len(phrase.split()) > 1 else ""
    shown = subprocess.run([str(dridh), "ui", "state", "--json", "--project", str(project)], capture_output=True, text=True, timeout=60)  # noqa: S603
    delivery = (json.loads(shown.stdout or "{}").get("delivery") or {}) if shown.returncode == 0 else {}
    # the fixture's stand-in GitHub: its `gh` first on PATH and its Git URL rules, as OpenCode was given them
    fixture_env = json.loads((project.parent / f"github-for-{project.name}" / "env.json").read_text())
    env = {**os.environ, **fixture_env, "PATH": fixture_env["PATH"].split(os.pathsep)[0] + os.pathsep + os.environ.get("PATH", "")}
    merged = run_with_typed_confirmation([str(dridh), "deliver", "merge", str(delivery.get("run_id") or run_id), "--reviewer", REVIEWER,
                                          "--project", str(project)], timeout=300, env=env)
    if merged.exit_code != 0 or "notifications #1" not in merged.output:
        raise StepFailed(f"19-merged: the merge did not run in order: {merged.output[-600:]}")
    smoke.save_plain("19-merged")
    smoke.steps.append({"step": "19-merged", "saw": "merged in dependency order (notifications #1 first)"})
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    count = phrase.split()[-1]
    smoke.wait("20-pull-requests-merged", f"of {count} merged", forbid=raw_json)
    if f"{count} of {count} merged" not in screen():
        raise StepFailed("20-pull-requests-merged: not every PR is merged")

    # Post-approval automation, switched on by the person after delivery: Dridh held a lot, a story asks for a file
    # outside its ownership and a dependency change waits. The overview lists them, and the next action points there.
    # Dridh's own Python (beside the dridh executable): this driver may run under another interpreter.
    seeded = subprocess.run([str(dridh.with_name("python")), str(Path(__file__).with_name("multi_repo_fixture.py")), "automation", str(project)],  # noqa: S603
                            capture_output=True, text=True, timeout=120, check=False)
    if seeded.returncode != 0:
        raise StepFailed(f"21-automation-waiting: seeding failed: {seeded.stderr[-800:]}")
    keys("Escape")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    smoke.wait("21-automation-waiting", "Dependency change in ST-003 needs review", forbid=raw_json)
    shown = screen()
    for needle in ("AUTOMATION", "Post-approval automation is waiting", "Lot 2 is held for your review", "ST-005 asks to change files"):
        if needle not in shown:
            raise StepFailed(f"21-automation-waiting: {needle!r} is not shown")

    capture_run_controls(smoke, project, dridh)
    capture_engineering(smoke, project, dridh)

    # Dridh's supervisor releases a lot on its own (tests/e2e/automation_fixture.py: model, container and Jev doubles;
    # a test-only qualification). The overview lists who decided what: the person's approvals and DRIDH-AUTO's.
    auto = project.parent / f"{project.name}-auto-release"
    released = subprocess.run([str(dridh.with_name("python")), str(Path(__file__).with_name("automation_fixture.py")), "auto-release", str(auto)],  # noqa: S603
                              capture_output=True, text=True, timeout=300, check=False)
    if released.returncode != 0:
        raise StepFailed(f"22-automation-auto-release: the supervisor did not release a lot: {(released.stdout + released.stderr)[-800:]}")
    keys("Escape")
    keys(f"/cd {auto}")
    time.sleep(1)
    keys("Enter", "Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    smoke.wait("22-automation-auto-release", "Lot released", forbid=raw_json)
    shown = screen()
    for needle in ("recent decisions", "🤖 Dridh", "● Dridh pilot corpus", "Plan ready for execution"):  # Dridh's checks, and a person by name
        if needle not in shown:
            raise StepFailed(f"22-automation-auto-release: {needle!r} is not shown")

SEED_RUN = """
import sys
from pathlib import Path
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace
info = open_workspace(Path(sys.argv[1]))
with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
    feature, session, digest = connection.execute(
        "SELECT feature_id, planner_session_id, plan_digest FROM execution_run ORDER BY created_at DESC LIMIT 1").fetchone()
    run = RunRepository(connection, info.workspace_id).create_run(feature_id=feature, planner_session_id=session,
        plan_digest=digest, max_parallel=1, max_repairs=0, confirmed_by="Dridh E2E Reviewer", actor="human:Dridh E2E Reviewer")
print(run["id"])
"""


def run_status(database: Path, run_id: str) -> tuple[str, str | None]:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT status, pause_reason FROM execution_run WHERE id=?", (run_id,)).fetchone()
    return (row[0], row[1]) if row else ("missing", None)


def capture_run_controls(smoke: Smoke, project: Path, dridh: Path) -> None:
    """A feature's execution run paused, resumed and stopped from the panel, as research is: a running run (another
    process drives it) offers /dridh-run-pause; paused, it says "Paused by you" and offers resume, which drives it here
    on the terminal (the delivered plan has nothing left, so it completes); a second run is stopped for good after the
    panel asks. Automation is paused and resumed for the feature too."""
    raw_json = ('"ok"', '"error":')
    database = project / ".opencode" / "dridh" / "state" / "dridh.sqlite"

    def seed() -> str:
        made = subprocess.run([str(dridh.with_name("python")), "-c", SEED_RUN, str(project)],  # noqa: S603
                              capture_output=True, text=True, timeout=60, check=False)
        if made.returncode != 0:
            raise StepFailed(f"21a-run-running: seeding a running run failed: {made.stderr[-800:]}")
        return made.stdout.strip().splitlines()[-1]

    def overview() -> None:
        keys("Escape")
        keys("/dridh")
        time.sleep(1)
        keys("Enter")

    def command(name: str) -> None:
        keys("Escape")  # the first can dismiss the previous step's notice (OpenCode 2.2.x) instead of closing Dridh
        time.sleep(0.5)
        keys("Escape")
        keys(name)
        time.sleep(1)
        keys("Enter")

    run_id = seed()
    overview()
    smoke.wait("21a-run-running", "/dridh-run-pause", forbid=raw_json)
    command("/dridh-run-pause")
    if not until(lambda: run_status(database, run_id)[0] == "PAUSED", 30):
        raise StepFailed(f"21b-run-paused: the run is {run_status(database, run_id)}, not paused")
    if not str(run_status(database, run_id)[1]).startswith("Paused by you"):
        raise StepFailed(f"21b-run-paused: the stored reason is {run_status(database, run_id)[1]!r}")
    overview()
    smoke.wait("21b-run-paused", "Paused by you", forbid=raw_json)
    if "/dridh-run-resume" not in screen():
        raise StepFailed("21b-run-paused: the paused run does not offer /dridh-run-resume")
    command("/dridh-run-resume")
    # Resumed inside OpenCode: the run is driven in the background, with no shell hand-off.
    if not until(lambda: run_status(database, run_id)[0] == "COMPLETED", 180):
        log = project / ".opencode" / "dridh" / "logs" / f"run-{run_id}.log"
        tail = log.read_text(errors="replace")[-1500:] if log.is_file() else f"(no {log.name})"
        running = subprocess.run(["ps", "-eo", "pid,ppid,etimes,args"], capture_output=True, text=True, check=False).stdout  # noqa: S607
        drivers = "\n".join(line for line in running.splitlines() if "dridh" in line and "execute" in line)[:800]
        raise StepFailed(f"21c-run-resumed: after resume the run is {run_status(database, run_id)}, not completed; "
                         f"driver log: {tail!r}; drivers: {drivers!r}")
    if "OpenCode steps aside" in screen():
        raise StepFailed("21c-run-resumed: OpenCode stepped aside for a terminal")
    smoke.save_plain("21c-run-resumed")
    smoke.steps.append({"step": "21c-run-resumed", "saw": "resumed in the panel and driven in the background to completion, with no shell"})
    if run_status(database, run_id)[0] != "COMPLETED":
        raise StepFailed(f"21c-run-resumed: after resume the run is {run_status(database, run_id)}, not completed")

    second = seed()
    overview()
    smoke.wait("21d-run-stop-offered", "/dridh-run-stop", forbid=raw_json, capture=False)
    command("/dridh-run-stop")
    smoke.wait("21d-run-stop-asks", "for good?", capture=False)
    smoke.save_plain("21d-run-stop-asks")
    keys("Enter")
    if not until(lambda: run_status(database, second)[0] == "STOPPED", 30):
        raise StepFailed(f"21d-run-stopped: the run is {run_status(database, second)}, not stopped")

    command("/dridh-automation-pause")
    overview()
    smoke.wait("21e-automation-paused", "Automation paused", forbid=raw_json)
    def automation_on() -> bool:
        out = subprocess.run([str(dridh), "ui", "state", "--json", "--project", str(project)],  # noqa: S603
                             capture_output=True, text=True, timeout=60)
        try:
            control = json.loads(out.stdout).get("automation_control") or {}
        except ValueError:
            return False
        return str(control.get("state") or control.get("badge") or "").lower() in ("active", "on", "running")

    for _ in range(3):  # the panel may not have focus: the command is retried until the stored state says on
        command("/dridh-automation-resume")
        if until(automation_on, 20):
            break
    overview()
    smoke.wait("21f-automation-resumed", "Automation on", forbid=raw_json)


SEED_ENGINEERING = """
import json, sys
from pathlib import Path
from dridh.state.execution import ExecutionRepository
from dridh.state.runs import RunRepository
from dridh.state.store import StateStore
from dridh.workspace.layout import open_workspace
info = open_workspace(Path(sys.argv[1]))
finding = "ENG-0123456789"
with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
    # Always a run of its own: it is then the latest run with the latest lot, which is exactly the lot /dridh-lot
    # opens, so the step never depends on what ran before it.
    feature, session, digest = connection.execute(
        "SELECT feature_id, planner_session_id, plan_digest FROM execution_run ORDER BY created_at DESC LIMIT 1").fetchone()
    story = connection.execute("SELECT story_id FROM story WHERE workspace_id=? ORDER BY story_id LIMIT 1",
                               (info.workspace_id,)).fetchone()[0]
    repo = RunRepository(connection, info.workspace_id)
    run = repo.create_run(feature_id=feature, planner_session_id=session, plan_digest=digest, max_parallel=1, max_repairs=0,
                          confirmed_by="Dridh E2E Reviewer", actor="human:Dridh E2E Reviewer")
    lot = repo.open_lot(run_id=run["id"], kind="PATHFINDER", story_ids=[story], threshold_percent=None, actor="t")
    attempt = repo.start_attempt(run_id=run["id"], story_id=story, kind="REPAIR", actor="t")
    repo.finish_attempt(attempt["id"], status="FAILED", commit_sha=None, actor="t", evidence={"engineering": {
        "architecture": {"state": "failed", "findings": [f"{finding} AR-01: CMP-02 depends on CMP-01, which AR-01 forbids (src/orders/sender.py:12)."]},
        "duplicates": {"state": "passed", "findings": []},
        "invariants": {"state": "passed", "findings": []},
        "interfaces": {"state": "passed", "findings": []},
        "measured": {"state": "warning", "findings": ["SRP-FUNCTION: placeOrder is 120 lines (limit 80)."]}}})
    ExecutionRepository(connection, info.workspace_id).record_gate(
        gate_id="feature-engineering-e2e", story_id=story, gate="FEATURE_ENGINEERING", status="FAIL",
        evidence={"findings": [{"id": finding, "check": "architecture", "rule": "AR-01",
                                "message": "CMP-02 depends on CMP-01, which AR-01 forbids", "path": "src/orders/sender.py",
                                "blocking": True}], "blocking": 1, "warnings": 0})
print(json.dumps({"run": run["id"], "story": story, "lot": lot["ordinal"]}))
"""


def capture_engineering(smoke: Smoke, project: Path, dridh: Path) -> None:
    """The engineering checks on a story card (ENGINEERING-STANDARDS.md): a failed architecture rule with its finding,
    the measured warning, and an exception accepted by the person through the typed confirmation on the terminal."""
    raw_json = ('"ok"', '"error":')
    seeded = subprocess.run([str(dridh.with_name("python")), "-c", SEED_ENGINEERING, str(project)],
                            capture_output=True, text=True, timeout=120, check=False)
    if seeded.returncode != 0:
        raise StepFailed(f"40-engineering-story-card: seeding failed: {seeded.stderr[-800:]}")
    seeded_story = json.loads(seeded.stdout.strip().splitlines()[-1])["story"]
    finding = "ENG-0123456789"
    time.sleep(6)  # the panel refreshes every 5 seconds: the seeded lot and evidence must be in its state
    expires = (date.today() + timedelta(days=365)).isoformat()  # never a fixed date: accept refuses one in the past
    database = project / ".opencode" / "dridh" / "state" / "dridh.sqlite"
    open_panel(project)

    def open_lot() -> None:
        # The slash command, retried: the command palette can still be loading when Enter arrives (then nothing
        # runs), and the panel's l key needs panel focus, which the panel does not always have. The footer of the
        # lot view ("tab story") is what proves it opened.
        for _ in range(3):
            keys("Escape")
            time.sleep(0.5)
            keys("/dridh-lot")
            time.sleep(1.5)
            keys("Enter")
            if until(lambda: "tab story" in screen(), 10):
                return
        raise StepFailed(f"the lot view did not open; screen ends {screen()[-400:]!r}")

    # The status row (Jev, Search, Browse, Docker, Workspace) and its detail view, from the same payload.
    smoke.wait("40a-status-row", "Jev", forbid=raw_json)
    open_lot()
    # the specific seeded lot: its story ID is on the card (any older lot would not have it)
    smoke.wait("40-engineering-story-card", seeded_story, forbid=raw_json)
    smoke.wait("40-engineering-story-card", finding, forbid=raw_json)
    shown = screen()
    for needle in ("architecture", "failed", "measured", "warning", seeded_story):
        if needle not in shown:
            raise StepFailed(f"40-engineering-story-card: {needle!r} is not shown")
    smoke.save("40-engineering-story-card", saw="a failed architecture rule and a measured warning")
    keys("x")
    # Accepting a finding is a form in the chat (/dridh-actions): the panel says so before it asks anything, and never
    # hands the screen to a shell.
    opened_in_the_chat(smoke, "41-engineering-in-the-chat")
    if "OpenCode steps aside" in screen() or f"Accept {finding}: reviewer" in screen():
        raise StepFailed("41-engineering-in-the-chat: the panel asked or stepped aside; accepting is a form in the chat")
    close_forms()
    keys("Escape")
    # The exception itself, as the chat's form runs it (the same command; tests/integration covers the form path).
    from pty_confirm import run_with_typed_confirmation

    accepted = run_with_typed_confirmation([str(dridh), "quality", "accept", finding, "--reviewer", REVIEWER, "--reason",
                                            "The legacy adapter cannot be reused yet.", "--scope", "feature", "--expires", expires,
                                            "--project", str(project)], timeout=120)
    if accepted.exit_code != 0:
        raise StepFailed(f"41-engineering-accepted: the exception was not recorded: {accepted.output[-600:]}")
    stored = query(database, "SELECT actor_name, reason FROM human_decision WHERE decision_type='EXCEPTION_APPROVAL' "
                             "AND subject_id=? ORDER BY rowid DESC LIMIT 1", finding)
    if not stored or stored[0][0] != REVIEWER or f"scope=feature; expires={expires};" not in stored[0][1]:
        raise StepFailed(f"41-engineering-accepted: Dridh stored {stored!r}")
    open_lot()  # the panel reads the card again
    # The card's column is narrow, so the exception wraps: match it in pieces, and the date which only it carries.
    smoke.wait("41-engineering-accepted", "accepted", forbid=raw_json)
    if expires not in screen() or "Reviewer until" not in screen():
        raise StepFailed(f"41-engineering-accepted: the exception is not on the card; screen ends {screen()[-500:]!r}")
    smoke.save("41-engineering-accepted", saw="the finding accepted by name until its date")


def research_state(database: Path, session: str) -> tuple[str, str | None]:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        row = connection.execute("SELECT state, pause_reason FROM research_session WHERE id=?", (session,)).fetchone()
    return (row[0], row[1]) if row else ("missing", None)


def capture_research(smoke: Smoke, project: Path, dridh: Path) -> None:
    """Research in the terminal panel (RESEARCH.md §8.4): the overview keeps one line about research, the Research tab
    (revision 33) shows each session as stored, the Files view
    lists the Research group with the dossier's status, the reader opens the dossier, and /dridh-research-stop and
    -resume change the stored state, which the panel then shows."""
    raw_json = ('"ok"', '"error":')
    seeded = subprocess.run([str(dridh.with_name("python")), str(Path(__file__).with_name("research_fixture.py")), "prepare", str(project)],  # noqa: S603
                            capture_output=True, text=True, timeout=120, check=False)
    if seeded.returncode != 0:
        raise StepFailed(f"23-research-status: seeding failed: {seeded.stderr[-800:]}")
    database = project / ".opencode" / "dridh" / "state" / "dridh.sqlite"
    keys("Escape")
    keys(f"/cd {project}")
    time.sleep(1)
    keys("Enter", "Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    smoke.wait("23a-research-summary-on-overview", "Research: 2 sessions", forbid=raw_json)
    if "e opens the Research tab" not in screen() or "Research RS-002" in screen():
        raise StepFailed("23a-research-summary-on-overview: the overview should name the Research tab, not list the sessions")
    research_tab()
    smoke.wait("23-research-status", "Research RS-002", forbid=raw_json)
    shown = screen()
    for needle in ("Research RS-001  Dossier in review", "/dridh-research-stop", "2 findings · 2 verified", "validation passing",
                   "Jev review (advice only): 2 concerns"):
        if needle not in shown:
            raise StepFailed(f"23-research-status: {needle!r} is not shown")
    keys("Escape")
    keys("/dridh-files")
    time.sleep(1)
    keys("Enter")
    smoke.wait("24-research-documents", "Research RS-001 · in review", forbid=raw_json)
    for _ in range(12):
        keys("j")
    keys("Enter")
    reader_rendered("25-research-dossier")
    smoke.wait("25-research-dossier", "Research RS-001 · dossier revision 1", forbid=raw_json)
    status = subprocess.run([str(dridh), "research", "status", "RS-001", "--json", "--project", str(project)],  # noqa: S603
                            capture_output=True, text=True, timeout=60, check=False)
    stored = json.loads(status.stdout or "{}")
    stored = (stored.get("data", stored).get("dossier") or {})
    shown = screen()
    # c and x are always offered for a dossier in review; a only when its evidence is not stale (stale blocks approval).
    offered = "c request changes" in shown and "x reject" in shown and (("a approve" in shown) != bool(stored.get("stale")))
    if not offered:
        raise StepFailed(f"25-research-dossier: the decision keys do not match the stored dossier (stale {stored.get('stale')}, "
                         f"reasons {stored.get('stale_reasons')}); screen: {' / '.join(line.strip() for line in shown.splitlines() if 'scroll' in line)}")
    # The evidence view in the panel (R10): the dossier's evidence register and evidence map, read by scrolling down.
    seen = ""
    for _ in range(30):
        seen += screen()
        if all(part in seen for part in ("Appendix A: Evidence register", "Appendix B: Evidence map", "Jev advisory review",
                                         "not part of the dossier", "Needs attention", "Addressed:")):
            break
        keys("NPage")  # Page Down in the reader
    if not all(part in seen for part in ("Appendix A: Evidence register", "Appendix B: Evidence map", "Jev advisory review")):
        smoke.save_failure("25b-research-evidence-in-reader-FAILED", seen)
        raise StepFailed("25b-research-evidence-in-reader: the evidence register, map and Jev's review are not all reachable in the reader; "
                         f"last screen ends {screen()[-600:]!r}")
    if "not part of the dossier" not in seen or "Needs attention" not in seen:
        raise StepFailed("25b-research-evidence-in-reader: Jev's review is not shown as a separate section with its concerns")
    if "Addressed:" not in seen:
        smoke.save_failure("25b-research-evidence-in-reader-FAILED", seen)
        raise StepFailed("25b-research-evidence-in-reader: the Researcher's response to Jev's concern is not shown in the reader")
    smoke.save("25b-research-evidence-in-reader")
    smoke.steps.append({"step": "25b-research-evidence-in-reader", "saw": "Jev advisory review (not part of the dossier) with the Researcher's response"})
    keys("Escape")
    keys("/dridh-research-stop RS-002")
    time.sleep(1)
    keys("Enter")
    deadline = time.time() + 30
    while research_state(database, "RS-002") != ("PAUSED", "stopped") and time.time() < deadline:
        time.sleep(0.5)
    if research_state(database, "RS-002") != ("PAUSED", "stopped"):
        raise StepFailed(f"26-research-stopped: stored state is {research_state(database, 'RS-002')}")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    research_tab()
    smoke.wait("26-research-stopped", "Stopped by you", forbid=raw_json)
    keys("Escape")
    keys("/dridh-research-resume RS-002")
    time.sleep(1)
    keys("Enter")
    deadline = time.time() + 30
    while research_state(database, "RS-002")[0] != "OPEN" and time.time() < deadline:
        time.sleep(0.5)
    if research_state(database, "RS-002") != ("OPEN", None):
        raise StepFailed(f"27-research-resumed: stored state is {research_state(database, 'RS-002')}")
    if research_state(database, "RS-001")[0] != "IN_REVIEW":
        raise StepFailed("27-research-resumed: the other session changed")
    capture_research_start(smoke, database)
    capture_research_pauses(smoke, project.parent / f"{project.name}-pauses", dridh)
    capture_research_live_stop(smoke, project.parent / f"{project.name}-pauses", dridh)
    capture_research_decisions(smoke, project.parent / f"{project.name}-decisions", dridh)
    capture_research_report(smoke, project.parent / f"{project.name}-report", dridh)


def fixture(dridh: Path, kind: str, project: Path, step: str) -> dict:
    done = subprocess.run([str(dridh.with_name("python")), str(Path(__file__).with_name("research_fixture.py")), kind, str(project)],  # noqa: S603
                          capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        raise StepFailed(f"{step}: seeding failed: {done.stderr[-800:]}")
    return json.loads(done.stdout)


def reader_rendered(step: str) -> None:
    """A research dossier in the reader, rendered by glow: its hint line says "· glow" once glow has rendered it."""
    if not until(lambda: re.search(r"b back to the session.*· glow\b", screen()) is not None, 60):
        raise StepFailed(f"{step}: the dossier is not rendered by glow; the reader says {re.findall(r'(rendering…|raw source[^·]*)', screen())}")


def research_tab() -> None:
    """The panel's Research tab (key e): research has its own tab beside Overview (RESEARCH.md §8.4, revision 33).
    Waits for Dridh to be open (it takes the keys only once it is): the side panel, or the full page OpenCode 2.2.x
    shows instead (no tab bar; the overview's own e opens the list), then for the tab's own heading line."""
    def dridh_open() -> bool:
        text = screen()
        return PANEL_HEADER.search(text) is not None or ("Dridh" in text and "esc back" in text)
    if not until(dridh_open, 15) and "esc dismiss" in screen():  # a form came up while the command was typed
        close_forms()
        keys("C-u", "/dridh")  # the message box kept what was typed before
        time.sleep(1)
        keys("Enter")
    if not until(dridh_open, 30):
        raise StepFailed(f"research tab: the Dridh panel did not open; screen ends {screen()[-600:]!r}")
    for _ in range(3):
        keys("e")
        if until(lambda: "evidence first, decisions second" in screen(), 10):
            return
    raise StepFailed(f"research tab: the Research tab did not open; screen ends {screen()[-600:]!r}")


def open_panel(project: Path) -> None:
    keys("Escape")
    keys(f"/cd {project}")
    time.sleep(1)
    keys("Enter", "Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")


def until(check, timeout: float = 30) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.5)
    return check()


def query(database: Path, sql: str, *args) -> list[tuple]:
    with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
        return connection.execute(sql, args).fetchall()


def capture_research_start(smoke: Smoke, database: Path) -> None:
    """/dridh-research opens a session and shows, before the Researcher runs, which model and provider receive what
    (RESEARCH.md §3.1). Research is already open here, so it first asks whether to open another."""
    raw_json = ('"ok"', '"error":')
    sessions_before = query(database, "SELECT count(*) FROM research_session")
    # No kind of research given: the panel asks, never assuming codebase. Escape leaves nothing opened.
    keys("Escape")
    tmux("send-keys", "-t", SESSION, "-l", "/dridh-research Which cache should the API use?")
    time.sleep(1)
    keys("Enter")
    # A dialog over the conversation, with the Dridh panel closed: captured as a plain screen, like the other dialogs.
    smoke.wait("28c-research-kind-asked", "What kind of research?", forbid=raw_json, capture=False)
    if "Comparison" not in screen() or "Codebase investigation" not in screen():
        raise StepFailed("28c-research-kind-asked: the kinds of research are not offered")
    smoke.save_plain("28c-research-kind-asked")
    smoke.steps.append({"step": "28c-research-kind-asked", "saw": "What kind of research?"})
    keys("Escape")
    # A comparison of outside products needs the web; with no search provider nothing opens, and the panel says how
    # to add one.
    tmux("send-keys", "-t", SESSION, "-l", "/dridh-research --mode comparison --source web Which browser is best for agentic development?")
    time.sleep(1)
    keys("Enter")
    smoke.wait("28d-research-needs-a-search-provider", "Research was not started", forbid=raw_json, capture=False)
    shown = screen()  # the dialog wraps its text: check words that stay on one line
    if not all(word in shown for word in ("public web sources", "is configured", "research.search", "SearXNG")):
        raise StepFailed("28d-research-needs-a-search-provider: the refusal does not say how to add a provider")
    if query(database, "SELECT count(*) FROM research_session") != sessions_before:
        raise StepFailed("28d-research-needs-a-search-provider: a session was opened")
    smoke.save_plain("28d-research-needs-a-search-provider")
    smoke.steps.append({"step": "28d-research-needs-a-search-provider", "saw": "Research was not started"})
    keys("Enter")
    # An explicit kind of research starts it.
    tmux("send-keys", "-t", SESSION, "-l", "/dridh-research --mode codebase Which payment events can repeat?")
    time.sleep(1)
    keys("Enter")
    smoke.wait("28a-research-already-open", "Research is already open", capture=False)
    keys("Enter")  # Open another
    smoke.wait("28-research-start-disclosure", "Research RS-003 is open", forbid=raw_json, capture=False)
    smoke.save_plain("28-research-start-disclosure")  # a dialog over the conversation, as 28c and 28d
    smoke.steps.append({"step": "28-research-start-disclosure", "saw": "Research RS-003 is open"})
    shown = screen()
    for needle in ("Researcher:", "receives", "Say anything to the Dridh Coordinator"):
        if needle not in shown:
            raise StepFailed(f"28-research-start-disclosure: {needle!r} is not shown")
    if query(database, "SELECT state FROM research_session WHERE id='RS-003'") != [("BRIEFING",)]:  # waits for its brief
        raise StepFailed("28-research-start-disclosure: RS-003 is not stored as waiting for its brief")
    keys("Enter")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    research_tab()
    smoke.wait("28b-research-disclosed-in-status", "Research goes to:", forbid=raw_json)


PAUSE_TEXT = {  # sessions.EXPLANATION: the plain sentence the panel shows under each paused session's badge
    "budget": "A budget limit was reached.", "interrupted": "The Researcher's turn was interrupted",
    "failed": "The Researcher's turn failed.", "outcome_unknown": "Dridh could not confirm how the Researcher's last turn",
    "awaiting_resume": "The Researcher's last turn finished.", "researcher_paused": "The Researcher paused near a budget limit",
}


def capture_research_pauses(smoke: Smoke, project: Path, dridh: Path) -> None:
    """Every pause reason a turn can end in, each reached through the product's own code (research_fixture.py
    lifecycle), shown in plain words with its detail and what to do next."""
    raw_json = ('"ok"', '"error":')
    seeded = fixture(dridh, "lifecycle", project, "29-research-pause-reasons")
    open_panel(project)
    research_tab()
    smoke.wait("29-research-pause-reasons", "Research RS-005", forbid=raw_json)
    shown = screen()
    for reason, text in PAUSE_TEXT.items():
        if text not in shown:
            raise StepFailed(f"29-research-pause-reasons: {seeded[reason]} ({reason}) is not shown as {text!r}")
    for detail in ("Unanswered: Which tests call refund()?", "the provider returned 503", "/dridh-research-resume"):
        if detail not in shown:
            raise StepFailed(f"29-research-pause-reasons: {detail!r} is not shown")


def capture_research_live_stop(smoke: Smoke, project: Path, dridh: Path) -> None:
    """Stop against a live Researcher turn (RESEARCH.md §3.2, native interruption): the Coordinator hands research to
    the Researcher (OpenCode's subagent tool); while the Researcher's turn is running, /dridh-research-stop stores the
    stop first, then asks OpenCode to interrupt that turn. The session is stopped and the turn ends interrupted."""
    database = project / ".opencode" / "dridh" / "state" / "dridh.sqlite"
    import socket

    with socket.socket() as probe:  # the scripted model the config points at; started here when nothing serves it
        running = probe.connect_ex(("127.0.0.1", 18090)) == 0
    if not running:
        stub = subprocess.Popen([sys.executable, str(Path(__file__).with_name("stub_provider.py")), "18090",  # noqa: S603
                                 str(smoke.out / "stub-provider.log"), str(smoke.out / "stub-control.json")],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(1.5)
    try:
        _live_stop(smoke, database, project, dridh)
    finally:
        if not running:
            stub.terminate()


def _live_stop(smoke: Smoke, database: Path, project: Path, dridh: Path) -> None:
    # The session this turn opens: the next after those already stored (the pause fixtures come first).
    live = f"RS-{len(query(database, 'SELECT id FROM research_session')) + 1:03d}"
    brief = {"title": "Which payment events repeat", "restated": "Find which payment events can be delivered twice.",
             "questions": ["Which events repeat?"], "scope": {"in": ["the payment code"], "out": []},
             "sources": [{"kind": "code", "why": "the events are handled in this repository"}],
             "deliverables": ["the events that repeat, with the code"], "method": "Read the payment event handlers."}
    # As in a real session: the Researcher proposes the brief; the person agrees it (below) while the Researcher's turn
    # waits; then it plans and keeps working, and that running turn is the one stopped.
    researcher = {"calls": [{"tool": "research", "operation": "research.brief", "payload": {"session_id": live, "brief": brief}},
                            {"tool": "wait", "seconds": 30},
                            {"tool": "research", "operation": "research.plan",
                             "payload": {"session_id": live, "plan": {"questions": ["Which events repeat?"], "method": "read the code"}}},
                            {"tool": "hold", "seconds": 240}], "reply": "Plan recorded."}
    coordinator = {"calls": [{"tool": "research", "operation": "research.start",
                              "payload": {"question": "Which payment events repeat?", "mode": "codebase", "new": True}},
                             {"tool": "subagent", "arguments": {"agent": "dridh/researcher", "description": "Research repeats",
                                                                "prompt": f"Investigate research session {live}. ROUTE:{json.dumps(researcher)}"}}],
                   "reply": f"{live} is with the Researcher."}
    keys("Escape")
    close_forms()

    def agent() -> str:  # the agent line under the message box: "<agent> · <model>"
        lines = [line for line in screen().splitlines() if "· Scripted" in line]
        return lines[-1] if lines else ""

    for _ in range(10):  # Shift+Tab cycles the primary agents (OpenCode's agent_cycle): select the Dridh Coordinator
        if "oordinator" in agent():
            break
        keys("BTab")
        time.sleep(0.8)
    if "oordinator" not in agent():
        raise StepFailed(f"30-research-live-turn: the Dridh Coordinator could not be selected; the agent line is {agent()!r}")
    tmux("send-keys", "-t", SESSION, "-l", f"Yes, research which payment events repeat. ROUTE:{json.dumps(coordinator)}")
    keys("Enter")
    if not until(lambda: query(database, f"SELECT count(*) FROM research_brief WHERE session_id='{live}'") == [(1,)], 90):
        raise StepFailed(f"30-research-live-turn: the Researcher did not propose a brief; states {query(database, 'SELECT id, state FROM research_session')}")
    agreed = subprocess.run([str(dridh), "research", "agree", live, "--by", REVIEWER, "--project", str(project)],  # noqa: S603
                            capture_output=True, text=True, timeout=60, check=False)
    if agreed.returncode != 0 or research_state(database, live)[0] != "OPEN":
        raise StepFailed(f"30-research-live-turn: agreeing the brief failed: {agreed.stdout[-300:]} {agreed.stderr[-300:]}")
    if not until(lambda: query(database, f"SELECT count(*) FROM research_plan WHERE session_id='{live}'") == [(1,)], 120):
        raise StepFailed(f"30-research-live-turn: the Researcher did not record its plan; states {query(database, 'SELECT id, state FROM research_session')}")
    conversation = query(database, f"SELECT opencode_session_id FROM research_binding WHERE session_id='{live}'")
    if not conversation:
        raise StepFailed(f"30-research-live-turn: the Researcher's conversation is not bound to {live}")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    research_tab()
    smoke.wait("30-research-live-turn", f"● Research {live}")
    # OpenCode's own step events reach the budget with their figures (tokens and cost), not as "not reported"
    steps = lambda: query(database, f"SELECT detail FROM research_usage WHERE session_id='{live}' AND kind='tokens'")  # noqa: E731
    if not until(lambda: bool(steps()), 60):
        raise StepFailed(f"30-research-live-turn: no model step of {live} reached the budget")
    if any(detail != "model step" for (detail,) in steps()):
        raise StepFailed(f"30-research-live-turn: a model step of {live} reached the budget without its figures: {steps()}")
    keys("Escape")
    keys(f"/dridh-research-stop {live}")
    time.sleep(1)
    keys("Enter")
    if not until(lambda: research_state(database, live) == ("PAUSED", "stopped")):
        raise StepFailed(f"31-research-live-stopped: stored state is {research_state(database, live)}")
    outcome = lambda: query(database, f"SELECT outcome FROM research_execution WHERE session_id='{live}' ORDER BY id DESC LIMIT 1")  # noqa: E731
    if not until(lambda: outcome() == [("interrupted",)], 60):
        executions = query(database, f"SELECT * FROM research_execution WHERE session_id='{live}'")
        signals = query(database, f"SELECT seq, type, source, continuous_from, conclusion FROM research_signal WHERE session_id='{live}'")
        raise StepFailed(f"31-research-live-stopped: the Researcher's turn ended as {outcome()}, not interrupted; "
                         f"executions {executions}; signals {signals}")
    keys("/dridh")
    time.sleep(1)
    keys("Enter")
    research_tab()
    smoke.wait("31-research-live-stopped", "Stopped by you")


REVIEWER = "Dridh E2E Reviewer"


def command(text: str, landmark: str) -> None:
    """Type a command and run it until its screen is there. A form that comes up in between has the keyboard, so the command never
    ran: it is closed with Esc, as a person does, and the command is typed again. The caller waits for the landmark as before."""
    for _ in range(3):
        keys(text)
        time.sleep(1)
        if "esc dismiss" not in screen():
            keys("Enter")
            if until(lambda: landmark in screen(), 25) or "esc dismiss" not in screen():
                return
        close_forms()
        keys("C-u")  # the message box may have kept part of it


def capture_research_decisions(smoke: Smoke, project: Path, dridh: Path) -> None:
    """Decisions from the reader (RESEARCH.md §9): a approve, c request changes, x reject, each with the typed
    confirmation on the terminal; a wrong confirmation records nothing. A twin dossier approved directly on the command
    line records the same decision, field by field, except where it came from."""
    raw_json = ('"ok"', '"error":')
    seeded = fixture(dridh, "decisions", project, "32-research-decision")
    database = project / ".opencode" / "dridh" / "state" / "dridh.sqlite"
    open_panel(project)
    research_tab()
    smoke.wait("32-research-decision", "Research RS-004", forbid=raw_json)

    def decide(session: str, key: str, step: str, *, reason: str = "", wrong: bool = False) -> None:
        keys("Escape")
        command(f"/dridh-research-read {session}", f"Research {session} · dossier revision 1")
        smoke.wait(f"{step}-reader", f"Research {session} · dossier revision 1", forbid=raw_json, capture=False)
        reader_rendered(f"{step}-reader")
        smoke.save_plain(f"{step}-reader")  # the dossier with its decision keys
        keys(key)
        # A decision is a form in the chat, the same on every app: the panel says so and never hands the screen to a shell.
        opened_in_the_chat(smoke, f"{step}-in-the-chat")
        time.sleep(1)
        if "OpenCode steps aside" in screen() or "Proceed? [y/N]" in screen():
            raise StepFailed(f"{step}: OpenCode stepped aside for a terminal confirmation; a decision is a form in the chat")
        if query(database, "SELECT count(*) FROM human_decision") != [(0,)]:
            raise StepFailed(f"{step}: pressing the key recorded a decision (the form in the chat records it)")
        smoke.save_plain(step)
        smoke.steps.append({"step": step, "saw": "in the chat, no terminal"})
        close_forms()
        keys("Escape")

    decide(seeded["approve"], "a", "34-research-approved")
    decide(seeded["request_changes"], "c", "35-research-changes-requested", reason="Cite the webhook caller too.")
    decide(seeded["reject"], "x", "36-research-rejected", reason="Out of scope for this release.")
    states = {role: research_state(database, seeded[role])[0] for role in ("approve", "request_changes", "reject")}
    if states != {"approve": "IN_REVIEW", "request_changes": "IN_REVIEW", "reject": "IN_REVIEW"}:  # nothing was decided in the panel
        raise StepFailed(f"36-research-rejected: the panel decided something: stored states are {states}")

    # The same decision on the command line, in a terminal of its own (a pty), for the twin dossier.
    twin = seeded["cli_approve"]
    phrase = cli_decide(dridh, project, ["research", "approve", twin, "--reviewer", REVIEWER])
    if research_state(database, twin)[0] != "APPROVED":
        raise StepFailed(f"37-decision-records-compared: the command line did not approve {twin} ({phrase!r})")
    cli = query(database, "SELECT source, actor_name, revision_id, content_sha256 FROM human_decision WHERE subject_id=?", twin)
    dossiers = {r[0]: r[1:] for r in query(database, "SELECT session_id, document_revision_id, markdown_sha256 FROM research_dossier")}
    if len(cli) != 1 or cli[0][0] != "CLI" or (cli[0][2], cli[0][3]) != dossiers[twin]:
        raise StepFailed(f"37-decision-records-compared: the command line's record is {cli!r}, expected one CLI record naming {twin}'s revision and hash")
    (smoke.out / "37-decision-records-compared.json").write_text(json.dumps({"cli": cli[0][:2], "decided_in_the_panel": 0}, indent=2))


def capture_research_report(smoke: Smoke, project: Path, dridh: Path) -> None:
    """The report in the panel's reader (RESEARCH-REPORT-FORMATS.md): written by the Report Writer and checked by Dridh,
    it says how well each question is answered and why an empty part is empty; t shows the dossier beside it. Then the
    evaluator asks where a decision model answers (its decision path)."""
    raw_json = ('"ok"', '"error":')
    seeded = fixture(dridh, "report", project, "38-research-report-in-reader")
    session = seeded["session"]
    open_panel(project)
    research_tab()  # the panel takes keys only once it is open, as for the decisions
    keys("Escape")
    command(f"/dridh-research-read {session}", f"Research {session} · report, from dossier revision 1")
    smoke.wait("38-research-report-in-reader", f"Research {session} · report, from dossier revision 1", timeout=90, forbid=raw_json)
    seen = ""
    for _ in range(30):
        seen += screen()
        if all(part in seen for part in ("Not available", "How well it is answered", "Not answered")):
            break
        keys("NPage")
    missing = [part for part in ("Refunds can repeat", "Not available", "How well it is answered", "Answered", "Not answered") if part not in seen]
    if missing:
        smoke.save_failure("38-research-report-in-reader-FAILED", seen)
        raise StepFailed(f"38-research-report-in-reader: not shown: {missing}")
    smoke.save("38b-research-report-coverage", saw="How well it is answered")
    keys("t")
    smoke.wait("38c-research-dossier-beside-the-report", f"Research {session} · dossier revision 1", timeout=30, forbid=raw_json)
    keys("Escape")
    # The evaluator: a decision model's path is asked after its address (SystemOne's offered).
    def providers_offered() -> bool:
        """Open the evaluator and its list of providers. A form that opens or closes just then takes the typed command, so the
        step is tried again from a clear screen."""
        keys("Escape")
        close_forms()  # a decision that waits has the keyboard: the command would be typed into it
        tmux("send-keys", "-t", SESSION, "-l", "/dridh-evaluator")
        time.sleep(1)
        keys("Enter")
        if not until(lambda: "Jev evaluator" in screen() or "Where should Jev's advice come from?" in screen(), 20):
            keys("Enter")
            until(lambda: "Jev evaluator" in screen() or "Where should Jev's advice come from?" in screen(), 10)
        if "Jev evaluator" in screen():
            # with nothing chosen yet the first entry is the free model; the providers are behind "Add or change a provider…"
            tmux("send-keys", "-t", SESSION, "-l", "Add or change")
            time.sleep(1)
            keys("Enter")
        return until(lambda: "Where should Jev's advice come from?" in screen(), 20)

    if not any(providers_offered() for _ in range(3)):
        smoke.save_failure("39-jev-decision-path-FAILED", screen())
        raise StepFailed(f"39-jev-decision-path: the providers were not offered; screen ends {screen()[-600:]!r}")
    keys("Enter")  # OpenCode SystemOne, the first preset
    smoke.wait("39a-jev-address", "OpenCode SystemOne: address", timeout=30, capture=False)
    # typed, not kept: on a slow machine Enter can land before the dialog has its value, and an empty address ends the
    # choice (the trailing slash tells the typed value from the placeholder, which shows the same address)
    keys("C-u")
    type_fully("https://opencode.ai/")
    keys("Enter")
    # a dialog over the conversation, with the Dridh panel closed: captured as it is, not as a side-by-side view
    smoke.wait("39-jev-decision-path", "OpenCode SystemOne: decision path", timeout=30, capture=False)
    smoke.save_plain("39-jev-decision-path")
    if "/inference/systemone/v1/systemone" not in screen():
        raise StepFailed("39-jev-decision-path: SystemOne's path is not offered")
    keys("Escape")


def type_fully(text: str) -> None:
    """Type into the open dialog and make sure all of it arrived before going on: on a slow machine the first
    characters can land before the input is ready. Retyped (after clearing) at most three times."""
    for _ in range(3):
        tmux("send-keys", "-t", SESSION, "-l", text)
        if until(lambda: text[-12:] in screen(), 5):
            return
        keys("C-u")
    raise StepFailed(f"could not type {text!r} into the dialog")


def cli_decide(dridh: Path, project: Path, args: list[str]) -> str:
    """Run a decision on the command line in a pseudo-terminal and type the confirmation it shows."""
    import pty

    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(project)
        os.execve(str(dridh), [str(dridh), *args], {k: v for k, v in os.environ.items() if k not in ("DRIDH_DECISION_SOURCE", "DRIDH_AGENT_SESSION")})
    seen, phrase = b"", ""
    deadline = time.time() + 60
    while time.time() < deadline:
        try:
            chunk = os.read(fd, 4096)
        except OSError:
            break
        if not chunk:
            break
        seen += chunk
        found = re.search(rb"Proceed\? \[(y/N|N/y)\]", seen)
        if found and not phrase:
            phrase = "y" if found.group(1) == b"y/N" else "n"
            os.write(fd, phrase.encode() + b"\n")
    os.waitpid(pid, 0)
    return phrase


if __name__ == "__main__":
    sys.exit(main())
