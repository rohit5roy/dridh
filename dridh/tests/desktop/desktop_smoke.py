#!/usr/bin/env python3
"""Drive the real OpenCode desktop app with Dridh installed, check what Dridh records, and save screenshots.

Runs the packaged app (an extracted AppImage) on a virtual screen (Xvfb), with a throwaway HOME:

1. `dridh install` puts the plugin, including its desktop part, into the HOME's OpenCode configuration. Every model
   provider is switched off, so nothing typed can ever reach a model.
2. A feature across two repositories is seeded (tests/e2e/multi_repo_fixture.py; the HOME itself is the anchor, so the
   app's own sessions open in it): approved use cases, a technical design waiting for review with 8 of its 10
   checklist items ticked, and `notifications`, listed but not on this computer. GitHub is a local stand-in.
3. The app opens the session; the Dridh tab, the reading view, Request changes, the checklist, Approve with the typed
   confirmation, and the All documents tree are driven with the mouse and keyboard.
4. Repositories: Clone… clones `notifications` into the folder typed in the dialog; Add a repository adds a folder.
5. The plan, execution and delivery then run without a model (each story's PR open on its own repository's GitHub),
   and Merge in order… with the typed confirmation merges them all: dependency order across both repositories, the
   anchor's documents last.

The panel cannot be read from outside the app, so each step that changes something is checked against what Dridh
recorded or what reached the stand-in GitHub: the checklist ticked, the design approved under the reviewer typed in
the dialog, the repositories ready where they were typed, and every PR merged in order. Before text is typed into a
dialog, the test checks that a dialog is open. Screenshots of every step go to --out with steps.json. Exit code 0 only
when every check passed.

Usage: desktop_smoke.py --app DIR --dridh PATH --out DIR [--repo DIR] [--dark] [--record]
  --app    the extracted AppImage (the folder holding ai.opencode)
  --dridh  the dridh command of the environment to test (its Python seeds the project)
  --repo   the dridh/ folder of the checkout (the seed helper lives in tests/e2e), default: two levels up
  --dark   run the app in dark mode
  --record also record the screen to --out/desktop.mp4 (needs ffmpeg)
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import date, timedelta
from pathlib import Path

WIDTH, HEIGHT = 1280, 800
DISPLAY = ":97"
REVIEWER = "CI Reviewer"
FEATURE = "order-intake"

# Screen positions in a 1280x800 window of the OpenCode desktop app (checked on 2.4.2 and 2.4.4; the app fills the screen; there is no window manager).
SESSIONS = (67, 21)            # the sessions list button
FIRST_SESSION = (518, 215)     # the first session in the list
SIDE_PANEL = (1245, 67)        # toggles the side panel; the Dridh tab opens by itself
ENABLE_PLUGIN = (827, 529)     # "Enable" in the plugin-permission modal of the newest desktop releases (measured)
MESSAGE_BOX = (230, 650)       # the session's message box, under the conversation
REVIEW_BUTTON = (618, 303)     # "Review the technical design" on the overview
OUTLINE_ARCHITECTURE = (568, 450)  # "System Context and Architecture" in the outline
DIAGRAM = (975, 265)           # the flowchart under that heading; a click opens it large
REQUEST_CHANGES = (1076, 766)
PUT_IN_MESSAGE_BOX = (769, 539)
CHECKLIST_LINK = (590, 766)    # "2 checklist items left to check" scrolls to the checklist
UNTICKED = ((523, 516), (523, 651))
APPROVE = (1208, 766)
BACK = (496, 124)
PANEL_BODY = (900, 500)        # anywhere over the panel's content, for the scroll wheel
CLONE_BUTTON = (1184, 745)     # "Clone…" beside the missing repository, once the overview is scrolled to the end
ADD_REPOSITORY = (1172, 609)   # "Add a repository", once notifications is cloned (its row has no button then)
MERGE_BUTTON = (591, 473)      # "Merge N in order…" on the Pull requests card, once scrolled to the end
VISUALISE = (1076, 378)        # "Visualise" on the Use Cases item, overview at the top (with its Next step box)
JOURNEY_BRANCH = (748, 398)    # EF-01.1, an exception branch hanging under SF-01.2 (the journey fitted to the panel)
JOURNEY_IN_DOCUMENT = (601, 289)  # "In the document" in UC-01's stretch
JOURNEY_FULL_SCREEN = (1170, 217)  # "Full screen" in the journey toolbar
STUB_PORT = 18091             # the scripted model (tests/e2e/stub_provider.py)
SEND_BUTTON = (429, 757)      # the send button of the message box (grey or dark); covered while the journey is full screen
STEP_MARKER = (595, 317)       # the green "1" of SF-01.1, the first step of UC-01's stretch


class Failed(Exception):
    pass


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False, **kwargs)  # noqa: S603


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    parser.add_argument("--dark", action="store_true")
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    app, dridh, out, repo = Path(args.app).resolve(), Path(args.dridh).resolve(), Path(args.out).resolve(), Path(args.repo).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for tool in ("Xvfb", "xdotool", "import", "tesseract"):
        if shutil.which(tool) is None:
            print(f"{tool} is required", file=sys.stderr)
            return 2

    # Two kinds of app are driven by this file: the Electron releases (up to 2.5, the root holds ai.opencode) with their
    # own panel, and the native app (2.6 and later). The 2.5 journey is the one that was green; everything written for
    # the native app (the light-theme request, the plugin modal, the measured dimming) applies to the native app only.
    native = not (app / "ai.opencode").exists()
    steps: list[dict[str, object]] = []
    home = Path(tempfile.mkdtemp(prefix="dridh-desktop-"))
    env = {**{k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG_DIR", "NODE_OPTIONS")},
           "HOME": str(home), "XDG_CONFIG_HOME": str(home / ".config"), "XDG_DATA_HOME": str(home / ".local/share"),
           "XDG_STATE_HOME": str(home / ".local/state"), "XDG_CACHE_HOME": str(home / ".cache"), "DISPLAY": DISPLAY,
           "DRIDH_SEARXNG": "off"}  # never a real web search from the smoke; Dridh's SearXNG has its own container test
    if native:
        # The smoke's OCR and colour checks are written for the light theme; the native app follows the system, which is
        # dark under Xvfb. Asking GTK for the light variant keeps them meaningful.
        env["GTK_THEME"] = "Adwaita:light"
    xvfb = app_process = recorder = stub = None
    recording: list[float] = []  # when --record started: each step's time in the video, to cut it by step
    code = 1

    def step(name: str, ok: bool = True, detail: object = "") -> None:
        shot = out / f"{name}.png"
        run(["import", "-window", "root", str(shot)], env=env)
        steps.append({"step": name, "passed": ok, "detail": detail, "screenshot": shot.name,
                      **({"at": round(time.time() - recording[0], 1)} if recording else {})})  # seconds into desktop.mp4
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
        if not ok:
            raise Failed(name)

    def click(point: tuple[int, int], wait: float = 2.0) -> None:
        run(["xdotool", "mousemove", str(point[0]), str(point[1]), "click", "1"], env=env)
        time.sleep(wait)

    def keys(*names: str, wait: float = 0.5) -> None:
        run(["xdotool", "key", *names], env=env)
        time.sleep(wait)

    def type_text(text: str, wait: float = 0.8) -> None:
        run(["xdotool", "type", "--delay", "30", text], env=env)
        time.sleep(wait)

    def greenest(point: tuple[int, int], radius: int = 6) -> tuple[int, int, int]:
        """The most success-green pixel in a small square around ``point``: a small marker drawn at a scale that varies
        with the panel's width still lands inside it."""
        side = 2 * radius + 1
        text = run(["import", "-window", "root", "-crop", f"{side}x{side}+{point[0] - radius}+{point[1] - radius}",
                    "-depth", "8", "txt:-"], env=env).stdout
        pixels = [tuple(int(v) for v in m.groups()) for m in re.finditer(r"\((\d+),(\d+),(\d+)", text)]
        return max(pixels, key=lambda rgb: rgb[1] - max(rgb[0], rgb[2]), default=(0, 0, 0))  # type: ignore[return-value]

    def greenest_in(box: tuple[int, int, int, int]) -> tuple[int, int, int]:
        """The most success-green pixel in a whole region (the journey), so a marker that moves with the layout is
        still found: no fixed point to go stale."""
        x, y, width, height = box
        text = run(["import", "-window", "root", "-crop", f"{width}x{height}+{x}+{y}", "-depth", "8", "txt:-"], env=env).stdout
        pixels = [tuple(int(v) for v in m.groups()) for m in re.finditer(r"\((\d+),(\d+),(\d+)", text)]
        return max(pixels, key=lambda rgb: rgb[1] - max(rgb[0], rgb[2]), default=(0, 0, 0))  # type: ignore[return-value]

    def colour(point: tuple[int, int]) -> tuple[int, int, int]:
        pixel = run(["import", "-window", "root", "-crop", f"1x1+{point[0]}+{point[1]}", "-depth", "8", "txt:-"], env=env).stdout
        found = re.search(r"\((\d+),(\d+),(\d+)", pixel)
        return tuple(int(v) for v in found.groups()) if found else (0, 0, 0)  # type: ignore[return-value]

    def dialog_shown(baseline: tuple[int, int, int] | None = None) -> bool:
        """A dialog is open: the page behind it is dimmed. With a baseline (the page colour just before opening), any
        clear change at that point means a dialog (it darkens in the dark theme and lightens towards grey in the light
        one); without one, a dialog's surface must be clearly brighter than the page (tall dialogs, as the select).
        OCR cannot read the dark dialogs' small text, so their presence is measured, not guessed."""
        page = colour((640, 700))
        if baseline is not None:
            return abs(sum(page) - sum(baseline)) > 20
        return sum(colour((640, 400))) - sum(page) > 30

    def plugin_modal_open() -> bool:
        """The plugin-permission modal: its Enable button contrasts with the dialog surface below it, in either
        theme (light fill on a dark dialog, or a dark button on a light one). Once answered, both points are the
        page, so they match. This tests the button itself, not a guessed scrim colour."""
        button = sum(colour(ENABLE_PLUGIN))
        surface = sum(colour((ENABLE_PLUGIN[0], ENABLE_PLUGIN[1] + 30)))
        return abs(button - surface) > 120

    def dialog_open() -> bool:
        """A dialog dims the app behind it: the empty conversation area turns from white to grey. Checked before typing,
        so text meant for a dialog never lands in the message box."""
        pixel = run(["import", "-window", "root", "-crop", "1x1+40+300", "-depth", "8", "txt:-"], env=env).stdout
        found = re.search(r"\((\d+),(\d+),(\d+)", pixel)
        return bool(found) and max(int(v) for v in found.groups()) < 235

    def into_dialog(name: str) -> None:
        if not dialog_open():
            raise Failed(f"{name}: the dialog did not open; nothing was typed")

    def hold(name: str) -> None:
        """Local runs only: DRIDH_SMOKE_HOLD=<step>:<seconds> keeps the app open there, to look around."""
        wanted, _, seconds = os.environ.get("DRIDH_SMOKE_HOLD", "").partition(":")
        if wanted == name:
            time.sleep(float(seconds or 300))

    def state() -> dict:
        result = run([str(dridh), "ui", "state", "--json", "--project", str(home)], env=env)
        return json.loads(result.stdout)

    def screen_words() -> list[tuple[str, int, int]]:
        """What is on screen, read back with OCR (tesseract, the screen enlarged 2x for small text): each word and its
        centre in screen coordinates. The research journey checks the text the person sees, not only stored state."""
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(shot)], env=env)
        tsv = run(["tesseract", str(shot), "-", "--psm", "11", "tsv"], env=env).stdout
        shot.unlink(missing_ok=True)
        words = []
        for line in tsv.splitlines()[1:]:
            cells = line.split("\t")
            if len(cells) == 12 and cells[11].strip() and float(cells[10]) > 30:
                left, top, width, height = (int(v) for v in cells[6:10])
                words.append((cells[11].strip(), (left + width // 2) // 2, (top + height // 2) // 2))
        return words

    def screen_text() -> str:
        """The screen's text in reading order (OCR's page layout mode), for checking whole phrases."""
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(shot)], env=env)
        text = run(["tesseract", str(shot), "-", "--psm", "3"], env=env).stdout
        shot.unlink(missing_ok=True)
        return " ".join(text.split())

    def button(label: str, below: int, words: list[tuple[str, int, int]]) -> tuple[int, int] | None:
        """A card's button: `label` on the same row as the card's first "Close…" button below `below` (the same word
        in the card's sentences, such as "Resume when you want it…", is not on that row)."""
        close = word_at("Close", below=below, words=words)
        if close is None:
            return None
        same_row = sorted((x, y) for w, x, y in words if w.strip(".,:…") == label and abs(y - close[1]) <= 6)
        if same_row:
            return same_row[0]
        if label == "Close":
            return close
        # OCR does not read white text on a dark (contrast) button: it is the dark button left of every button OCR can
        # read on the row ("Raise budget…", "Change…", "Close…": a card's ghost buttons come right of its contrast one).
        # A button is dark above and below its label (its fill); a ghost button's label strokes are not.
        row = [x for w, x, y in words if abs(y - close[1]) <= 6 and close[0] - 300 <= x <= close[0] and w.strip(".,:…") not in ("", "|")]
        start = min(row) if row else close[0]
        for x in range(start - 30, start - 260, -4):
            if all(max(colour((x, close[1] + dy))) < 90 for dy in (-9, 9)):
                return (x - 20, close[1])
        return None

    def word_at(word: str, below: int = 0, words: list[tuple[str, int, int]] | None = None) -> tuple[int, int] | None:
        """The first `word` on screen (top to bottom) whose centre lies below `below`."""
        found = sorted((y, x) for w, x, y in (words or screen_words()) if w.strip(".,:…") == word and y > below)
        return (found[0][1], found[0][0]) if found else None

    try:
        installed = run([str(dridh), "install"], env=env, timeout=300)
        if installed.returncode != 0 or not (home / ".config/opencode/dridh/plugin/dridh-bridge/gui/gui-experimental.cjs").is_file():
            raise Failed(f"dridh install did not place the desktop part: {installed.stdout[-400:]}{installed.stderr[-400:]}")
        # The only model is a local, scripted one (tests/e2e/stub_provider.py): the Coordinator's turns in the research
        # journey are scripted in the message they answer; nothing reaches a hosted model.
        opencode_json = home / ".config" / "opencode" / "opencode.json"
        settings = json.loads(opencode_json.read_text()) if opencode_json.is_file() else {}
        opencode_json.write_text(json.dumps({**settings, "enabled_providers": ["dridhtest"], "model": "dridhtest/scripted",
                                             "small_model": "dridhtest/scripted", "providers": {"dridhtest": {
                                                 "name": "E2E local stub", "package": "@opencode/ai/providers/openai-compatible",
                                                 "settings": {"baseURL": f"http://127.0.0.1:{STUB_PORT}/v1", "apiKey": "e2e-placeholder-not-a-credential"},
                                                 "models": {"scripted": {"name": "Scripted"}}}}}, indent=2))
        stub = subprocess.Popen([sys.executable, str(repo / "tests" / "e2e" / "stub_provider.py"), str(STUB_PORT),  # noqa: S603
                                 str(out / "stub-provider.log"), str(out / "stub-control.json")],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # The feature across two repositories (tests/e2e/multi_repo_fixture.py): the design waits for review with 8 of
        # its 10 checklist items ticked; `notifications` is listed but not on this computer; GitHub is a local stand-in.
        python = str(dridh.with_name("python"))
        fixture = str(repo / "tests" / "e2e" / "multi_repo_fixture.py")
        seed = run([python, fixture, "prepare", str(home), "--design-review", "--diagrams", "--missing"], env=env, timeout=300)
        if seed.returncode != 0:
            raise Failed(f"seeding failed: {seed.stderr[-1200:]}")
        env.update(json.loads((home.parent / f"github-for-{home.name}" / "env.json").read_text()))  # gh and Git reach the stand-in
        run([str(dridh), "feature", "sync", FEATURE, "--json", "--project", str(home)], env=env)
        before = state()
        if before.get("human_action", {}).get("kind") != "checklist":
            raise Failed(f"the seeded project is not waiting for review: {before.get('human_action')}")
        listed = json.loads(run([str(dridh), "ui", "repositories", "--project", str(home)], env=env).stdout)
        if [(r["name"], r["state"]) for r in listed["repositories"]][1:] != [("notifications", "missing")]:
            raise Failed(f"notifications is not listed as missing: {listed}")
        clone_into = home.parent / f"{home.name}-notifications"
        inventory = home.parent / f"{home.name}-inventory"  # a repository already on this computer, added from the panel
        for git_args in (["init", "-q", "-b", "main", str(inventory)],
                         ["-C", str(inventory), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "base"]):
            run(["git", *git_args], env=env)

        xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-ac"],  # noqa: S603
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        log = (out / "app.log").open("w")
        if args.record and shutil.which("ffmpeg"):
            recorder = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab", "-video_size", f"{WIDTH}x{HEIGHT}",  # noqa: S603
                                         "-framerate", "20", "-i", DISPLAY, "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                                         "-crf", "23", str(out / "desktop.mp4")], stdin=subprocess.PIPE, env=env)
            recording.append(time.time())
        flags = ["--no-sandbox", "--disable-gpu", "--force-device-scale-factor=1", *(["--force-dark-mode"] if args.dark else []),
                 *([f"--remote-debugging-port={os.environ['DRIDH_SMOKE_CDP']}"] if os.environ.get("DRIDH_SMOKE_CDP") else [])]
        # The app's own entry point, wherever a release puts it: AppRun is the AppImage's standard link (2.6.4 keeps
        # its program in usr/bin/opencode); older releases had ai.opencode at the root.
        executable = next((candidate for candidate in (app / "AppRun", app / "ai.opencode", app / "usr" / "bin" / "opencode")
                           if candidate.exists()), app / "ai.opencode")
        app_process = subprocess.Popen([str(executable), *flags],  # noqa: S603
                                       cwd=app, env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.time() + 120
        while time.time() < deadline and not run(["xdotool", "search", "--name", "OpenCode"], env=env).stdout.strip():
            time.sleep(2)
        step("1-app-started")

        # The newest release asks once to enable the Dridh plugin. It renders a few seconds after the window, so
        # the dialog is waited for, its Enable button clicked, and the result re-checked - retried, never assumed
        # (a single early pixel check once said "closed" while the dialog was still opening, and everything after
        # it was blocked by the modal).
        if not native:
            time.sleep(25)  # the Electron app starts its background server and loads the plugin's desktop part
        seen = False
        for _ in range(3 if native else 0):  # the Electron releases never ask
            for _ in range(60):
                if plugin_modal_open():
                    seen = True
                    break
                time.sleep(2)
            if not seen:
                break  # nothing to enable: already enabled, or this release does not ask
            click(ENABLE_PLUGIN, 3)
            for _ in range(10):
                if not plugin_modal_open():
                    break
                time.sleep(1)
            if not plugin_modal_open():
                break
        step("1a-plugin-enabled", not native or not plugin_modal_open())

        # A session in the project (the HOME), created through the app's own server, then opened in the app.
        # The bundled CLI moved from resources/ to usr/share/opencode/ in 2.6.4: find it either way.
        cli = next((candidate for candidate in (app / "resources" / "opencode-cli", app / "usr" / "share" / "opencode" / "opencode-cli")
                    if candidate.exists()), app / "resources" / "opencode-cli")
        created = None
        for _ in range(10):
            created = run([str(cli), "api", "POST", "/api/session", "-d", json.dumps({"title": "Order intake design review"})],
                          env=env, cwd=home, timeout=60)
            if created.returncode == 0:
                break
            time.sleep(3)
        if created is None or created.returncode != 0:
            raise Failed(f"could not create a session: {created.stderr[-2500:] if created else ''}")
        click(SESSIONS, 3)
        click(FIRST_SESSION, 6)
        # No fixed sleep for the app's background server and plugin. The side panel is clicked, then the wait follows
        # what the app is: desktop 2.6+ opens a menu of Dridh views (its rows carry shortcut badges such as
        # "Terminal"), and the Dridh row is clicked; the last Electron release (2.5) opens its Dridh panel directly,
        # so its wait is for that panel's own words. Both are bounded and retried, never a blind sleep.
        def menu_shown() -> bool:
            return bool(word_at("Terminal", words=screen_words()))

        def panel_shown() -> bool:
            words = {w.strip(".,:…").lower() for w, _x, _y in screen_words()}
            return "dridh" in words and bool(words & {"stage", "stages", "documents", "evaluator", "research"})

        mode = None  # "menu" for 2.6+, "panel" for 2.5
        if not native:
            click(SIDE_PANEL, 8)  # the Electron panel opens directly (one click: a second would close it)
            mode = "panel"
        for _ in range(6 if native else 0):  # a cold start loads the plugin in its own time: bounded, and retried, never a fixed sleep
            click(SIDE_PANEL, 2)
            for _ in range(15):
                if menu_shown():
                    mode = "menu"
                    break
                if panel_shown():
                    mode = "panel"
                    break
                time.sleep(2)
            if mode:
                break
        if mode is None:
            raise Failed("neither the Dridh views menu (2.6+) nor the Dridh panel (2.5) appeared within 3 minutes")
        if mode == "menu":
            rows = sorted((y, x) for w, x, y in screen_words() if w.strip(".,:…") == "Dridh")
            if rows:
                click((PANEL_BODY[0], rows[0][0]), 6)  # the row itself, right of its label
        # 1b: the first health check sets Jev up. With no working evaluator the picker opens once (each panel in its
        # own words: the Electron panel "Set up Jev", the native one "Choose the Jev evaluator"); nothing is saved, and
        # "Not now" keeps the fixed fallback. The title proves the dialog: it is drawn only in it (the dimming check is
        # theme-dependent in the newest release).
        asked = False
        for _ in range(15):
            if re.search(r"Set\s+up\s+Jev|Choose the Jev evaluator", screen_text()):
                asked = True
                break
            time.sleep(2)
        record = home / ".opencode" / "dridh" / "state" / "jev-first-run.json"
        recorded = json.loads(record.read_text()) if record.is_file() else {}
        jev_listed = state().get("jev", {}).get("configured")
        if native:
            # The native picker's small text is not OCR-readable in the dark theme: its presence is measured (the page dims
            # behind it) and the record proves the first-run hook ran; the OCR title is only reported.
            shown = dialog_shown()
            step("1b-jev-first-run-asks", shown and bool(recorded) and not jev_listed,
                 f"picker measured {shown} (title OCR {asked}); recorded {sorted(recorded)}; configured {jev_listed}")
        else:
            step("1b-jev-first-run-asks", asked and dialog_open() and bool(recorded) and not jev_listed,
                 f"picker shown {asked}; recorded {sorted(recorded)}; configured {jev_listed}")
        # 1c: the picker's own next step, per panel: the Electron one asks a decision model's path; the native one
        # lists what it can use.
        systemone = sorted((x, y) for w, x, y in screen_words() if w.strip(".,:…") == "SystemOne")
        if systemone:
            click(systemone[0], 5)
            picked = screen_text()
            step("1c-jev-decision-path", "Decision path" in picked and "/inference/systemone/v1/systemone" in picked,
                 f"SystemOne chosen {bool(systemone)}; decision path shown {'Decision path' in picked}")
        else:
            # The native picker (rune/): its choices are not OCR-readable in the dark theme, so it is verified by
            # being open and closing again - and the record above proves it came from the first-run hook.
            was_open = dialog_shown()
            keys("Escape", wait=2)
            step("1c-jev-native-picker", was_open and not dialog_shown(), f"the native picker opened {was_open} and closed {not dialog_shown()}")
        keys("Escape", wait=2)  # Not now
        if dialog_open():
            keys("Escape", wait=2)
        step("2-dridh-tab-overview")

        # 2a: the terminal panel's /dridh-evaluator and /dridh-jev-key are palette commands here too, and the second opens the
        # same secure key dialog, for the built-in provider (it takes a key like any other).
        def palette(filter_text: str) -> str:
            for shortcut in ("ctrl+shift+p", "ctrl+k"):
                keys(shortcut, wait=2)
                type_text(filter_text, wait=1.5)
                shown = screen_text()
                if "Dridh" in shown:
                    return shown
                keys("Escape", wait=1)
            return screen_text()

        palette_text = palette("Jev")
        # OCR reads the highlighted match ("Jev", blue) unevenly, so the commands are found by the words around it
        has_evaluator = bool(re.search(r"Dridh:\s*Choose the\s+(?:\S{2,6}\s+)?evaluator", palette_text))
        has_key = bool(re.search(r"Dridh:\s*Set the\s+(?:\S{2,6}\s+)?key", palette_text))
        step("2a-palette-jev-commands", has_evaluator and has_key, f"evaluator {has_evaluator}; key {has_key}")
        keys("Escape", wait=1)
        palette("Set the Jev key")
        page_before = colour((640, 700))
        keys("Return", wait=3)
        # The key prompt is a dialog whose small text OCR cannot read in the dark theme: its presence is measured
        # (the page dims behind it), and the provider it is for comes from the panel's own state.
        providers = [p["name"] for p in (state().get("jev") or {}).get("providers") or []]
        if native:
            opened = dialog_shown(page_before)
            step("2b-set-key-dialog-for-the-built-in-provider", opened and "opencode" in providers,
                 f"key dialog measured {opened}; providers {providers}")
        else:
            key_dialog = screen_text()
            step("2b-set-key-dialog-for-the-built-in-provider", "Key for opencode" in key_dialog and "settings file" in key_dialog,
                 f"key dialog open: {'Key for opencode' in key_dialog}")
        keys("Escape", wait=1)
        if dialog_open():
            keys("Escape", wait=1)
        details = word_at("Details")
        if details:
            click(details, 2)
        shown = screen_text()
        step("2c-status-details", all(word in shown for word in ("Jev", "Search", "Browse", "Docker", "Workspace")),
             f"status row words on screen; details opened {bool(details)}")
        if details:
            click(word_at("Hide") or details, 1)

        # "Review the technical design" found by its words (a fixed point missed it in the newest release, and the
        # step passed anyway because it asserted nothing): both words on one row, the second right of the first.
        def like(word: str, wanted: str) -> bool:
            """OCR may misread a letter: close enough counts."""
            return difflib.SequenceMatcher(None, word.strip(".,:…").lower(), wanted).ratio() >= 0.75

        def matching(first: str, second: str) -> list[tuple[int, int]]:
            """Every row where ``first`` and ``second`` appear side by side, top to bottom."""
            words = screen_words()
            found = []
            for w, x, y in sorted(words, key=lambda item: (item[2], item[1])):
                if like(w, first) and any(like(w2, second) and abs(y2 - y) <= 6 and 0 < x2 - x < 260 for w2, x2, y2 in words):
                    found.append((x, y))
            return found

        # The technical design opened by its row in the Documents list, found by its words: the toolbar's
        # "Review the technical design" is not read by the smoke's sparse OCR, and a fixed point missed it.
        # The last "Technical design" on screen is that row, and it opens the reading view.
        rows = matching("technical", "design")
        if not rows:
            raise Failed("no 'Technical design' row on the overview")
        click(rows[-1], 5)
        opened = ""
        for _ in range(20):  # the reading view shows the document itself: a heading or the path, not the overview
            opened = screen_text()
            if re.search(r"System Context|TECHNICAL[- ]DESIGN\.md", opened, re.IGNORECASE):
                break
            time.sleep(1)
        shown = bool(re.search(r"System Context|TECHNICAL[- ]DESIGN\.md", opened, re.IGNORECASE))
        step("3-design-reading-view", shown, f"the reading view of the technical design is open: {shown}")
        click(OUTLINE_ARCHITECTURE, 3)
        step("3a-diagram-drawn")
        click(DIAGRAM, 3)
        step("3b-diagram-enlarged")
        keys("Escape", wait=1)

        # The reading view's own shortcuts (gui/src/reading-keys.ts, tested): a approve, c request changes. The click
        # goes on a heading found on screen (not a fixed point), so the view, not the composer, has focus; if the key
        # is declined, the hint line says what had focus, and the failure screenshot carries it.
        target = word_at("Context") or word_at("System") or (PANEL_BODY[0], 420)
        click(target, 2)
        keys("c", wait=2)
        # By its own words, not a dialog heuristic: the title and the field it shows.
        said = screen_text()
        if "Request changes" not in said or not re.search(r"What should change", said):
            raise Failed(f"4-request-changes: c did not open the request-changes dialog; the screen says: {said[-300:]}")
        type_text("Payment retries are not covered. Add what happens when the payment provider times out.")
        click(PUT_IN_MESSAGE_BOX, 3)
        step("4-request-changes-in-message-box")
        keys("Escape")

        click(CHECKLIST_LINK, 3)
        step("5-review-checklist")
        for point in UNTICKED:
            click(point, 4)
        review = state()["documents"]["design"]["review"]
        step("6-checklist-ticked", review["ticked"] == review["total"] == 10, f"{review['ticked']} of {review['total']} ticked")

        challenge = run([str(dridh.with_name("python")), "-c",
                         "import sys; from pathlib import Path; from dridh.workspace.layout import open_workspace;"
                         "from dridh.designer.service import DesignerService; s=DesignerService(open_workspace(Path(sys.argv[1])));"
                         "print(s.approval_challenge(sys.argv[2])['confirmation'])",
                         str(home), str(before["documents"]["design"]["session_id"])], env=env).stdout.strip()
        click(APPROVE, 3)
        into_dialog("7-approve-name")
        keys("ctrl+a")
        type_text(REVIEWER)
        step("7-approve-name")
        keys("Return", wait=7)
        step("8-approve-typed-confirmation")
        type_text(challenge, wait=1.5)
        keys("Return", wait=7)
        after = state()
        approved_by = after["documents"]["design"]["review"].get("approved_by")
        step("9-approved", after["documents"]["design"]["status"] == "APPROVED" and approved_by == REVIEWER,
             f"status {after['documents']['design']['status']}, approved by {approved_by}, feature {after['feature']['stage']}")

        click(BACK, 5)
        tree = json.loads(run([str(dridh), "ui", "documents", "--project", str(home)], env=env).stdout)
        names = [node["name"] for node in tree["features"][0]["tree"]]
        step("10-all-documents-tree", names[:2] == ["001-USE-CASES.md", "002-TECHNICAL-DESIGN.md"], f"{tree['features'][0]['folder']}: {names}")

        def scroll_to_end() -> None:
            run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
            for _ in range(30):
                run(["xdotool", "click", "5"], env=env)
            time.sleep(2)

        def repositories() -> dict:
            listed = json.loads(run([str(dridh), "ui", "repositories", "--project", str(home)], env=env).stdout)
            return {r["name"]: r for r in listed["repositories"]}

        scroll_to_end()
        step("11-repositories-missing")
        hold("repositories")
        click(CLONE_BUTTON, 3)
        into_dialog("12-clone-dialog")
        keys("ctrl+a")
        type_text(str(clone_into))
        step("12-clone-dialog")
        keys("Return", wait=12)
        notifications = repositories()["notifications"]
        step("13-repository-cloned", notifications["state"] == "ready" and notifications["path"] == str(clone_into) and (clone_into / ".git").is_dir(),
             f"notifications {notifications['state']} in {notifications['path']}")

        click(ADD_REPOSITORY, 3)
        into_dialog("14-add-repository-dialog")
        type_text("inventory")
        keys("Tab")
        type_text(str(inventory))
        step("14-add-repository-dialog")
        keys("Return", wait=10)
        added = repositories().get("inventory", {})
        step("15-repository-added", added.get("state") == "ready" and added.get("path") == str(inventory), f"inventory {added.get('state')} in {added.get('path')}")

        # Plan, execution and delivery run as the agents and the person would (no model): every story has a PR open
        # on its own repository's GitHub with green checks. Then the person merges them in order from the panel.
        delivered = run([python, fixture, "deliver", str(home)], env=env, timeout=900)
        if delivered.returncode != 0:
            raise Failed(f"delivery failed: {delivered.stderr[-1500:]}")
        result = json.loads(delivered.stdout)
        time.sleep(12)  # the panel follows Dridh's stamp within a few seconds; the delivery just wrote a lot
        scroll_to_end()
        step("16-pull-requests-to-merge", state().get("delivery", {}).get("to_merge") == result["to_merge"],
             f"{result['to_merge']} PRs: {', '.join(result['order'])}")
        hold("merge")
        click(MERGE_BUTTON, 6)
        into_dialog("17-merge-confirmation")
        step("17-merge-confirmation")
        type_text(result["phrase"], wait=1.5)
        keys("Return", wait=30)
        merged = json.loads(run([python, fixture, "merged", str(home)], env=env).stdout)
        heads = [f"{m['repo'].split('/')[1]}:{m['head'].split('/')[-1]}" for m in merged["merges"]]
        ordered = [m["repo"].split("/")[1] for m in merged["merges"]] == [o.split(":")[0] for o in result["order"]] + [listed["anchor"]]
        step("18-merged-in-order", ordered and heads[-1].endswith("order-intake") and state()["delivery"]["merged"] == result["to_merge"],
             " → ".join(heads))
        # Post-approval automation, switched on after delivery: Dridh has held a lot, a story asks for a file outside its
        # ownership and a dependency change waits for review. The overview lists them (read-only: decisions stay typed).
        keys("Escape", wait=1)  # close the merge dialog
        automation = run([python, fixture, "automation", str(home)], env=env, timeout=120)
        if automation.returncode != 0:
            raise Failed(f"automation seeding failed: {automation.stderr[-1200:]}")
        time.sleep(12)  # the panel follows Dridh's stamp within a few seconds; the delivery just wrote a lot
        scroll_to_end()
        auto = state().get("automation") or {}
        step("18a-automation-waiting", auto.get("mode") == "post_approval" and auto.get("open") == 3 and auto.get("qualified") is False,
             f"mode {auto.get('mode')}, {auto.get('open')} open, qualified {auto.get('qualified')}")
        # The use cases as one connected journey: each stretch's success path with its branches, colour-coded, every flow proven.
        run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
        for _ in range(30):
            run(["xdotool", "click", "4"], env=env)  # back to the top of the overview
        time.sleep(2)
        hold("journeys")
        # Found on screen, not a fixed point (which missed in the newest release without failing anything):
        # "Visualise" on the Use Cases item opens the journey.
        click(word_at("Visualise") or VISUALISE, 5)
        opened_journey = False
        for _ in range(12):  # the journey's own toolbar words, which the overview does not have
            words = screen_words()
            if any(w.strip(".,:…") == "Fit" for w, _x, _y in words) and any(w.strip(".,:…") == "Across" for w, _x, _y in words):
                opened_journey = True
                break
            time.sleep(1)
        if not opened_journey:
            raise Failed("the journey view did not open (no Fit/Across toolbar)")
        journeys = json.loads(run([str(dridh), "ui", "journeys", "--project", str(home)], env=env).stdout)
        flows = sum(len(uc["path"]) + sum(len(s["branches"]) for s in uc["path"]) for uc in journeys["use_cases"])
        states = {n["state"]["state"] for uc in journeys["use_cases"] for s in uc["path"] for n in [s, *s["branches"]] if "state" in n}
        for _ in range(8):  # the journey is on screen once SF-01.1's step marker shows the success green (Fit settles after load)
            # the whole journey region, not one point: the layout moves between app releases
            red, green, blue = greenest_in((max(0, PANEL_BODY[0] - 320), 180, 760, 520))
            if green > red + 40 and green > blue + 20:
                break
            time.sleep(1)
        checks = {"valid": journeys["validation"]["ok"], "every flow once": flows == sum(journeys["counts"].values()),
                  "all proven": states == {"proven"}, "marker green": green > red + 40 and green > blue + 20}
        step("19-use-case-journeys", all(checks.values()),
             f"{len(journeys['use_cases'])} use cases, {flows} flows; {checks}; states {sorted(states)}; marker rgb {(red, green, blue)}"
             + ("" if journeys["validation"]["ok"] else f"; errors {journeys['validation']['errors'][:3]}"))
        hold("journey-node")
        click(JOURNEY_BRANCH, 3)
        step("20-journey-branch-details")
        before_words = screen_words()
        # "Full screen" in the journey toolbar, found by its words (the fixed point missed it in the newest release).
        full = next(((x, y) for w, x, y in before_words if difflib.SequenceMatcher(None, w.strip(".,:…").lower(), "fullscreen").ratio() >= 0.7
                     or w.strip(".,:…").lower() in ("full", "screen")), None) or JOURNEY_FULL_SCREEN
        click(full, 3)
        after_words = screen_words()
        # OCR, not a fixed point: the journey's own title moves to the top of the window, and the panel's normal
        # heading (its tab row) is covered. The send button's position changes between releases, so it is not used.
        title_after = next((y for w, _x, y in after_words if w.strip(".,:…") == "journey"), None)
        tabs_before = any(w.strip(".,:…") == "Research" for w, _x, _y in before_words)
        tabs_after = any(w.strip(".,:…") == "Research" for w, _x, _y in after_words)
        step("21-journey-full-screen", title_after is not None and title_after < 60 and tabs_before and not tabs_after,
             f"the journey covers the whole window: title at y {title_after}, panel tabs before {tabs_before} after {tabs_after}")
        keys("Escape", wait=2)
        # The step-4 note was the person's to send (its text also kept the send button dark for step 21); cleared now
        # so the research screens do not carry it.
        click(MESSAGE_BOX, 1)
        keys("ctrl+a")
        keys("BackSpace", wait=1)
        click(JOURNEY_IN_DOCUMENT, 5)
        step("22-journey-to-document")

        # Research (RESEARCH.md §8.4, §14): the Research cards and the reading view, driven with the mouse and read back
        # from the screen. Seeded: a dossier in review whose evidence has since changed, an open session, a stopped one.
        seeded = run([str(dridh.with_name("python")), str(repo / "tests" / "e2e" / "research_fixture.py"), "seed", str(home)], env=env)
        if seeded.returncode != 0:
            raise Failed(f"research seeding failed: {seeded.stderr[-1200:]}")
        ids = json.loads(seeded.stdout)
        hold("research")
        click(BACK, 5)  # from the use cases document back to the overview
        time.sleep(6)  # the panel refreshes every 5 seconds

        def ocr_ids(text: str) -> str:
            """Session IDs as OCR read them, with the usual misreadings in their digits undone (RS-OOS is RS-005)."""
            return re.sub(r"RS-[0-9OSDo]{3}", lambda m: "RS-" + m.group(0)[3:].upper().translate(str.maketrans("OSD", "050")), text)

        def to_top() -> None:
            run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
            for _ in range(60):
                run(["xdotool", "click", "4"], env=env)
            time.sleep(1)

        def bring_into_view(*patterns: str, scrolls: int = 30) -> str:
            """Scroll the panel from the top until every regular expression matches the screen being shown, and return
            that screen's text: a step's screenshot then shows what the step checks."""
            to_top()
            for _ in range(scrolls):
                text = ocr_ids(screen_text())
                if all(re.search(p, text) for p in patterns):
                    return text
                for _ in range(2):
                    run(["xdotool", "click", "5"], env=env)
                time.sleep(1)
            return ""

        # 18b-18f: the feature's execution run paused, resumed and stopped from the Execution card, as research is, and
        # automation paused and resumed. A run is seeded as running (another process drives it); the delivered plan has
        # nothing left to do, so a resumed run completes without a model.
        seed_run = ("import sys\nfrom pathlib import Path\nfrom dridh.state.runs import RunRepository\nfrom dridh.state.store import StateStore\n"
                    "from dridh.workspace.layout import open_workspace\ninfo = open_workspace(Path(sys.argv[1]))\n"
                    "with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:\n"
                    "    feature, session, digest = connection.execute('SELECT feature_id, planner_session_id, plan_digest FROM execution_run ORDER BY created_at DESC LIMIT 1').fetchone()\n"
                    "    run = RunRepository(connection, info.workspace_id).create_run(feature_id=feature, planner_session_id=session, plan_digest=digest, "
                    "max_parallel=1, max_repairs=0, confirmed_by=sys.argv[2], actor='human:' + sys.argv[2])\nprint(run['id'])\n")

        def seeded_run() -> str:
            made = run([python, "-c", seed_run, str(home), REVIEWER], env=env, timeout=60)
            if made.returncode != 0:
                raise Failed(f"seeding a running run failed: {made.stderr[-800:]}")
            time.sleep(12)  # the panel follows Dridh's stamp within a few seconds; the delivery just wrote a lot
            return made.stdout.strip().splitlines()[-1]

        def latest_run() -> dict:
            return (state().get("runs") or [{}])[-1]

        def until_state(check, seconds: float = 60) -> bool:  # type: ignore[no-untyped-def]
            deadline = time.time() + seconds
            while time.time() < deadline:
                if check():
                    return True
                time.sleep(2)
            return bool(check())

        def dark_left_of(anchor: tuple[int, int]) -> tuple[int, int] | None:
            """A contrast button (white text OCR cannot read) just left of a readable one on the same row."""
            for x in range(anchor[0] - 40, anchor[0] - 240, -4):
                if max(colour((x, anchor[1]))) < 90:
                    return (x - 20, anchor[1])
            return None

        def dark_right_of(anchor: tuple[int, int]) -> tuple[int, int] | None:
            for x in range(anchor[0] + 30, anchor[0] + 260, 4):
                if max(colour((x, anchor[1]))) < 90:
                    return (x + 20, anchor[1])
            return None

        RUN_HEADING = r"Run\s+[0-9a-zA-Z]{8}\b"  # noqa: N806 - the card shows only the latest run, and OCR can misread a digit of its ID
        first = seeded_run()
        shown = bring_into_view(RUN_HEADING, r"Pause")
        def on_button_row(label: str, below: int, words: list[tuple[str, int, int]]) -> tuple[int, int] | None:
            """A card's button: `label` on the row of its "Stop…" button below `below` (the same word in the card's own
            sentence, "Pause stops them…", is not on that row)."""
            stop_at = word_at("Stop", below=below, words=words)
            if stop_at is None:
                return None
            row = sorted((x, y) for w, x, y in words if w.strip(".,:…") == label and abs(y - stop_at[1]) <= 6)
            return row[0] if row else None

        words = screen_words()
        heading = word_at(first[:8], words=words) or word_at("Run", words=words)
        pause = on_button_row("Pause", heading[1] if heading else 0, words)
        step("18b-run-running", bool(shown) and pause is not None and latest_run().get("controls") == ["pause", "stop"],
             f"run {first[:8]}: {latest_run().get('badge')!r}, controls {latest_run().get('controls')}")
        if pause is None:
            raise Failed("no Pause button on the running run's card")
        click(pause, 1.5)
        run(["import", "-window", "root", str(out / "18c-just-after-pause-click.png")], env=env)  # what the click did, before anything else moves
        time.sleep(2.5)
        paused = until_state(lambda: latest_run().get("status") == "PAUSED", 30)
        time.sleep(6)
        shown = bring_into_view(r"Paused by you")
        step("18c-run-paused", paused and bool(shown) and str(latest_run().get("explanation", "")).startswith("Paused by you"),
             f"stored {latest_run().get('status')}: {latest_run().get('explanation')!r}; on screen {bool(shown)}")
        words = screen_words()
        stop_word = word_at("Stop", below=(word_at("Paused", words=words) or (0, 0))[1], words=words)
        resume = dark_left_of(stop_word) if stop_word else None
        if resume is None:
            raise Failed("no Resume button on the paused run's card")
        click(resume, 4)
        completed = until_state(lambda: latest_run().get("status") == "COMPLETED", 120)  # driven in the background
        time.sleep(6)
        bring_into_view(RUN_HEADING)
        step("18d-run-resumed", completed, f"after Resume (driven in the background): {latest_run().get('status')}")

        second = seeded_run()
        bring_into_view(RUN_HEADING, r"Stop")
        words = screen_words()
        heading = word_at(second[:8], words=words) or word_at("Run", words=words)
        stop_word = on_button_row("Stop", heading[1] if heading else 0, words)
        if stop_word is None:
            raise Failed("no Stop… button on the running run's card")
        click(stop_word, 2)
        asked = dialog_open() and "for good" in screen_text()
        step("18e-run-stop-asks", asked, f"Stop asks first: {asked}")
        keep = word_at("Keep")
        confirm_button = dark_right_of(keep) if keep else None
        if confirm_button is None:
            raise Failed("no Stop it button in the dialog")
        click(confirm_button, 4)
        stopped = until_state(lambda: latest_run().get("status") == "STOPPED", 30)
        step("18f-run-stopped", stopped and latest_run().get("controls") == [], f"stored {latest_run().get('status')}")

        control = lambda: (state().get("automation_control") or {}).get("state")  # noqa: E731

        def automation_button(label: str, scrolls: int = 12) -> tuple[int, int] | None:
            """The Execution card's automation `label` button, scrolling one notch at a time while its heading shows
            but its button row is still below the panel's edge. The heading is the topmost "Automation" on screen (the
            notices further down use the word too). Each attempt is kept as .automation-N.png for a failure's report."""
            for attempt in range(scrolls):
                words = screen_words()
                # its heading, or a word of its sentence ("…by itself…", "…no new automatic work…"): OCR can miss the
                # bold heading beside the yellow badge
                heading = sorted((y, x) for w, x, y in words if w.strip(".,;:") in {"Automation", "itself", "automatic"} and y > 120)
                if heading:
                    found = on_button_row(label, heading[0][0], words)
                    if found is not None:
                        return found
                run(["import", "-window", "root", str(out / f".automation-{label}-{attempt}.png")], env=env)
                run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
                run(["xdotool", "click", "5"], env=env)
                time.sleep(1)
            return None

        bring_into_view(r"Automation on")
        auto_pause = automation_button("Pause")
        if auto_pause is None:
            raise Failed("no Pause button for automation")
        click(auto_pause, 4)
        paused_auto = until_state(lambda: control() == "PAUSED", 30)
        time.sleep(6)
        bring_into_view(r"Stopped\s+by\s+you")  # the stopped run's sentence; the automation part follows it
        stop_word = automation_button("Stop")
        seen = ocr_ids(screen_text())
        near = seen[max(0, seen.find("Automation") - 40):][:240].replace("\n", " ")
        step("18g-automation-paused", paused_auto and stop_word is not None and bool(re.search(r"Paused\s+by\s+you", seen)),
             f"automation {control()}; on screen: {near!r}")
        auto_resume = dark_left_of(stop_word) if stop_word else None
        if auto_resume is None:
            raise Failed("no Resume button for automation")
        click(auto_resume, 4)
        resumed_auto = until_state(lambda: control() == "ACTIVE", 30)
        time.sleep(6)
        bring_into_view(r"Automation on")
        step("18h-automation-resumed", resumed_auto, f"automation {control()}")

        # 23a: the Dridh tab keeps one line about research and a button to the Research tab; no research cards here.
        overview = bring_into_view(r"Open Dridh - Research")
        summary = {"summary line": re.search(r"Research\W+\d+ sessions?", overview) is not None,
                   "button": "Open Dridh - Research" in overview, "no cards on the overview": re.search(r"RS-\d{3}", overview) is None}  # every research card names its session; the line does not
        step("23a-research-summary-on-overview", all(summary.values()), f"on screen {summary}")
        # 23b: All documents on the Dridh tab still has the Research group, with the stale dossier marked (§8.3).
        tree = bring_into_view(r"in review\W+stale", r"stale: its evidence changed")
        group = {"research group": re.search(r"RS-\d{3} · in review · stale|RS-\d{3}\W+in review\W+stale", tree) is not None,
                 "stale marker": "stale: its evidence changed" in tree}
        step("23b-research-in-all-documents", all(group.values()), f"on screen {group}")

        def research_tab() -> None:
            """Click the side panel's Research tab, found by OCR in the tab strip above the tab's own heading."""
            tab = sorted((x, y) for w, x, y in screen_words() if w.strip(".,:…") == "Research" and y < 95)
            if not tab:
                raise Failed("no Research tab in the side panel")
            click(tab[0], 4)
            to_top()

        research_tab()

        def research_state(session: str) -> tuple[str, list[str]]:
            rows = {r["session_id"]: r for r in (state().get("research") or {}).get("sessions") or []}
            return rows[session]["shown_as"], rows[session]["controls"]

        def scroll_to(word: str, near: str) -> list[tuple[str, int, int]]:
            """Scroll the panel down until `word` and `near` are both on screen."""
            for _ in range(30):
                words = screen_words()
                if word_at(word, words=words) and any(w.startswith(near) for w, _, _ in words):
                    return words
                for _ in range(2):
                    run(["xdotool", "click", "5"], env=env)
                time.sleep(1)
            raise Failed(f"'{word}' near '{near}' never came on screen")

        def card_in_view(session: str) -> list[tuple[str, int, int]]:
            """The session's card with its button row on screen, wherever the list put it (what needs the person comes
            first, so a resumed or stopped session moves): from the top, down until both are shown."""
            to_top()
            for _ in range(30):
                words = screen_words()
                heading = word_at(session, words=words)
                if heading and word_at("Close", below=heading[1], words=words) and heading[1] < HEIGHT - 120:
                    return words
                run(["xdotool", "click", "5"], env=env)
                time.sleep(1)
            raise Failed(f"the card of {session} never came on screen with its buttons")

        words = card_in_view(ids["stopped"])
        text = screen_text()
        shown = {s: research_state(s) for s in (ids["in_review"], ids["open"], ids["stopped"])}
        expected = {ids["in_review"]: ("Dossier in review", ["close"]), ids["open"]: ("Open", ["stop", "change", "close"]),
                    ids["stopped"]: ("Stopped by you", ["resume", "change", "close"])}  # change: steer the brief
        on_screen = {"card": f"Research {ids['stopped']}" in text, "stopped by you": "Stopped by you" in text,
                     "resume": word_at("Resume", words=words) is not None}
        step("23-research-card", shown == expected and all(on_screen.values()), f"stored {shown}; on screen {on_screen}")

        heading = word_at(ids["stopped"], words=words)
        resume = button("Resume", heading[1] if heading else 0, words)
        if resume is None:
            raise Failed("no Resume button on the stopped session's card")
        click(resume, 4)
        resumed = research_state(ids["stopped"])
        step("24-research-resumed", resumed == ("Open", ["stop", "change", "close"]), f"{ids['stopped']} after Resume: {resumed}")

        words = card_in_view(ids["stopped"])  # resumed, it moved from the paused sessions to the open ones
        heading = word_at(ids["stopped"], words=words)
        stop = button("Stop", heading[1] if heading else 0, words)
        if stop is None:
            raise Failed("no Stop button under the resumed session")
        click(stop, 4)
        stopped_again = research_state(ids["stopped"])
        step("25-research-stopped", stopped_again == ("Stopped by you", ["resume", "change", "close"]), f"after Stop: {stopped_again}")

        words = card_in_view(ids["stopped"])  # stopped again, it moved back
        heading = word_at(ids["stopped"], words=words)
        close = button("Close", heading[1] if heading else 0, words)
        if close is None:
            raise Failed("no Close… button under the stopped session")
        click(close, 2)
        asked = dialog_open() and f"Close {ids['stopped']}?" in screen_text()
        step("26-research-close-asks", asked, f"confirmation shown {asked}")
        keep = word_at("Keep")  # "Keep it"; Escape cancels the same way when OCR misses it on the dimmed screen
        if keep:
            click(keep, 2)
        else:
            keys("Escape", wait=2)
        kept = research_state(ids["stopped"])
        step("26a-research-kept", not dialog_open() and kept == ("Stopped by you", ["resume", "change", "close"]),
             f"dialog closed {not dialog_open()}; {ids['stopped']} kept: {kept}")

        # the in-review card, all on one screen: from its badge down to its decision buttons (the Jev line is between)
        seen = bring_into_view(r"[Dd]ossier in review", r"Request changes")
        card = {"dossier in review": re.search(r"[Dd]ossier in review", seen) is not None,
                "request changes button": "Request changes" in seen, "reject button": "Reject" in seen,
                "no terminal command": "dridh research approve" not in seen,
                "quality line": re.search(r"\d+ finding.* verified", seen) is not None,
                "stale warning": re.search(r"Evidence changed since capture|stale", seen) is not None,
                "jev review on the card": re.search(r"Jev review.*advice", seen) is not None and "2 concerns" in seen}
        step("26b-research-in-review-card", all(card.values()), f"on screen {card}")
        def ocr_id(word: str) -> str:
            """A session ID as OCR read it, with the usual misreadings in its digits undone (RS-OOS5 is RS-005)."""
            found = re.match(r"RS-([0-9OSoD]{3})[0-9OSoD]?", word.upper())
            if not found:
                return ""
            return "RS-" + found.group(1).translate(str.maketrans("OSD", "050"))

        def card_heading(x: int, y: int, words: list[tuple[str, int, int]]) -> bool:
            """A card's "Research RS-NNN"; on the tree row the word before the session is its folder."""
            left = sorted((wx, w) for w, wx, wy in words if abs(wy - y) <= 6 and wx < x)
            return bool(left) and left[-1][1] == "Research"

        def open_reader(session: str) -> str:
            """Open a session's dossier from the All documents tree; returns the reading view's text once loaded."""
            run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
            for _ in range(80):  # from the top of the overview, down to the tree
                run(["xdotool", "click", "4"], env=env)
            folder = str(state_of(session)["folder"]).rstrip("/").split("/")[-1] + "/"
            for _ in range(40):  # the tree's Research rows, below the cards: the session's folder name (long and
                words = screen_words()  # unique, so a close OCR match is enough; session IDs alone are often misread)
                best = max(((difflib.SequenceMatcher(None, w.upper().replace("O", "0"), folder.replace("O", "0")).ratio(), x, y)
                            for w, x, y in words), default=(0.0, 0, 0))
                if best[0] >= 0.8:
                    click((best[1], best[2]), 3)
                    break
                ids_on_row = [(x, y) for w, x, y in words if ocr_id(w) == session and not card_heading(x, y, words)]
                if ids_on_row:  # or the session ID on the tree row, OCR's O-for-0 and S-for-5 undone
                    click(ids_on_row[-1], 3)
                    break
                for _ in range(3):
                    run(["xdotool", "click", "5"], env=env)
                time.sleep(1)
            else:
                raise Failed(f"the All documents row of {session} never came on screen")
            text = ""
            for _ in range(8):  # the reading view loads the dossier after it opens
                text = screen_text()
                if "Request changes" in text:
                    break
                time.sleep(2)
            return text

        def reader_button(verb: str) -> tuple[int, int]:
            words = screen_words()
            request = word_at("Request", words=words)
            if request is None:
                raise Failed("no Request changes… button in the reading view")
            if verb == "request-changes":
                return request
            if verb == "reject":
                found = sorted((x, y) for w, x, y in words if w.startswith("Reject") and abs(y - request[1]) <= 6)
                if not found:
                    raise Failed("no Reject… button in the reading view")
                return found[0]
            for x in range(request[0] - 60, request[0] - 260, -4):  # Approve… is the dark button left of it
                if max(colour((x, request[1]))) < 90:
                    return (x - 20, request[1])
            raise Failed("no enabled Approve… button in the reading view")

        def state_of(session: str) -> dict:
            return json.loads(run([str(dridh), "research", "status", session, "--json", "--project", str(home)], env=env).stdout)

        def phrase(session: str, verb: str) -> str:
            d = state_of(session)["dossier"]
            return f"{verb.replace('-', ' ')} {session} revision {d['revision']} {d['markdown_sha256'][:12]}"

        def decision_flow(session: str, verb: str, reason: str, typed: str, label: str) -> bool:
            """In the open reading view: the decision button, your name (and reason), then the typed confirmation, each
            screen saved as a step of `label`. Returns whether Dridh's challenge was shown."""
            click(reader_button(verb), 3)
            keys("ctrl+a")
            type_text(REVIEWER)
            if reason:
                keys("Tab")
                type_text(reason)
            step(f"{label}-dialog", dialog_open(), f"{verb}: reviewer {REVIEWER!r}{f' and reason {reason!r}' if reason else ''} typed")
            keys("Return", wait=6)  # Continue: Dridh starts the command and shows what to type
            asked = "type exactly" in screen_text()
            step(f"{label}-challenge", asked, "Dridh's typed confirmation is asked, naming the session, revision and hash")
            type_text(typed)
            step(f"{label}-typed", dialog_open(), f"typed {typed!r}")
            keys("Return", wait=6)
            return asked

        def decide_in_app(session: str, verb: str, label: str, reason: str = "", wrong_first: bool = False) -> tuple[bool, bool]:
            refused = True
            if wrong_first:  # a wrong confirmation: the dialog keeps it from Dridh and says so; nothing is recorded
                wrong = f"{label.split('-')[0]}a-research-wrong-confirmation"
                asked_wrong = decision_flow(session, verb, reason, f"{verb} something else", wrong)
                refused = asked_wrong and state_of(session)["state"] == "IN_REVIEW" and re.search(
                    r"Does not match|did not match|Nothing (?:was changed|is recorded)", screen_text()) is not None
                step(wrong, refused, f"challenge shown {asked_wrong}; refused and nothing recorded {refused}")
                keys("Escape", wait=2)
                if "Request changes" not in screen_text():
                    open_reader(session)
            return decision_flow(session, verb, reason, phrase(session, verb), label), refused

        def row_shows(session: str, status: str) -> bool:
            """After a decision: the dossier's row on the Research tab, brought into view, shows its new status. The ID and
            the status are matched apart: OCR can read a wide row's right-hand side after the rows below it, and each
            decision here leaves a status no other dossier has."""
            return bool(bring_into_view(session, rf"revision \d+\W+{status}"))

        # 27: the stale dossier in the reading view: status, the stale warning, findings, and Approve disabled.
        text = open_reader(ids["in_review"])
        seen = text
        run(["xdotool", "mousemove", "640", "450"], env=env)
        for _ in range(30):  # the dossier is long and Jev's section is at its end
            if re.search(r"(?i)\bverified\b", seen) and re.search(r"(?i)advisory\s+review", seen) and re.search(r"(?i)not\s+part\s+of", seen) and re.search(r"(?i)addressed", seen):  # the dossier's words, then Jev's section with the Researcher's response
                break
            for _ in range(3):
                run(["xdotool", "click", "5"], env=env)
            time.sleep(1)
            seen += " " + screen_text()
        # 27a: a picture of Jev's separate section with the Researcher's answer, as the person sees it (bottom of the
        # reader), checked on the screen being saved, not on everything read while scrolling.
        current = screen_text()
        review_on_screen = {"researcher response": re.search(r"(?i)addressed", current) is not None,
                            "jev's table": re.search(r"(?i)\bjev", current) is not None}
        step("27a-research-jev-review-in-reader", all(review_on_screen.values()), f"on screen {review_on_screen}")
        for _ in range(30):  # back to the top, where the decision buttons are
            run(["xdotool", "click", "4"], env=env)
            time.sleep(0.5)
            if "Request changes" in screen_text():
                break
        time.sleep(1)
        # the reading view opens in the panel itself (revision 35), not in a dialog over the app
        reader = {"reading view": re.search(r"(?i)revision \d+", text) is not None, "status": re.search(r"in revie|revision \d+\W+SHA-?2", seen) is not None,
                  "stale": re.search(r"Stale|changed since it was captured", seen) is not None,
                  "approval disabled": "Approval is disabled while cited evidence is stale" in text,
                  "decision buttons": "Request changes" in text and "Reject" in text,
                  "no terminal command": "dridh research approve" not in text, "findings": re.search(r"(?i)\bverified\b", seen) is not None,
                  "jev review separate": re.search(r"(?i)advisory\s+review", seen) is not None and re.search(r"(?i)not part of the", seen) is not None,
                  "researcher response": re.search(r"(?i)addressed", seen) is not None}
        step("27-research-dossier-reader", all(reader.values()), f"reading view {reader}")

        # 28: request changes on the stale dossier, in the app.
        asked, _ = decide_in_app(ids["in_review"], "request-changes", "28-research-changes-requested-in-app",
                                 reason="Re-capture the changed refund code")
        after = state_of(ids["in_review"])
        keys("Escape", wait=2)
        shown_row = row_shows(ids["in_review"], "changes requested")
        step("28-research-changes-requested-in-app", asked and after["state"] == "OPEN" and shown_row,
             f"challenge shown {asked}; {ids['in_review']} is {after['state']}; row shows it {shown_row}")
        keys("Escape", wait=2)

        # 29: approve a fresh dossier: a wrong confirmation records nothing, the right one approves.
        open_reader(ids["to_approve"])
        asked, refused = decide_in_app(ids["to_approve"], "approve", "29-research-approved-in-app", wrong_first=True)
        after = state_of(ids["to_approve"])
        keys("Escape", wait=2)
        shown_row = row_shows(ids["to_approve"], "approved")
        step("29-research-approved-in-app", asked and refused and after["state"] == "APPROVED" and shown_row,
             f"challenge shown {asked}; wrong confirmation refused {refused}; {ids['to_approve']} is {after['state']}; row shows it {shown_row}")
        keys("Escape", wait=2)

        # 30: reject another, with its reason.
        open_reader(ids["to_reject"])
        asked, _ = decide_in_app(ids["to_reject"], "reject", "30-research-rejected-in-app", reason="The evidence does not cover refunds")
        after = state_of(ids["to_reject"])
        keys("Escape", wait=2)
        shown_row = row_shows(ids["to_reject"], "rejected")
        step("30-research-rejected-in-app", asked and after["state"] == "REJECTED" and shown_row,
             f"challenge shown {asked}; {ids['to_reject']} is {after['state']}; row shows it {shown_row}")
        keys("Escape", wait=2)

        # 31: the decisions as stored: one RESEARCH_DECISION each, under the reviewer's name, bound to the revision.
        ledger = json.loads(run([str(dridh), "ui", "state", "--json", "--project", str(home)], env=env).stdout)
        shown = {r["session_id"]: r["shown_as"] for r in (ledger.get("research") or {}).get("sessions") or []}
        listed = bring_into_view(rf"{ids['to_approve']}\W+revision \d+\W+approved", rf"{ids['to_reject']}\W+revision \d+\W+rejected")
        import sqlite3  # what Dridh stored for each decision made in the app: the reviewer and reason typed, exactly
        with sqlite3.connect(f"file:{home / '.opencode' / 'dridh' / 'state' / 'dridh.sqlite'}?mode=ro", uri=True) as db:
            stored = db.execute("SELECT decision, actor_name, reason FROM human_decision WHERE decision_type='RESEARCH_DECISION' ORDER BY rowid").fetchall()
        expected = [("CHANGES_REQUESTED", REVIEWER, "Re-capture the changed refund code"), ("APPROVED", REVIEWER, ""),
                    ("REJECTED", REVIEWER, "The evidence does not cover refunds")]
        step("31-research-decisions-shown", shown.get(ids["to_approve"]) == "Dossier approved"
             and shown.get(ids["to_reject"]) == "Dossier rejected" and shown.get(ids["in_review"]) in ("Open", "Running") and bool(listed)
             and stored == expected,
             f"both panels' payload: {shown}; both on the Dossiers list {bool(listed)}; stored {stored}")

        # 32–33: the Coordinator suggests research in the app's own conversation and the person answers (RESEARCH.md
        # §3.1). The messages go to the app's server as its message box sends them; the model is the scripted one.
        made = json.loads(created.stdout)
        conversation = made.get("id") or (made.get("data") or {}).get("id") or (made.get("info") or {}).get("id")
        if not conversation:
            raise Failed(f"the session's ID is not in the server's answer: {created.stdout[:300]}")

        def say(text: str, calls: list, reply: str) -> None:
            body = f"{text} ROUTE:{json.dumps({'calls': calls, 'reply': reply})}"
            sent = run([str(cli), "api", "POST", f"/api/session/{conversation}/prompt", "-d", json.dumps({"text": body})],
                       env=env, cwd=home, timeout=60)
            if sent.returncode != 0:
                raise Failed(f"the message was not sent: {sent.stderr[-400:]}")

        switched = run([str(cli), "api", "POST", f"/api/session/{conversation}/agent", "-d", json.dumps({"agent": "dridh/coordinator"})],
                       env=env, cwd=home, timeout=60)
        if switched.returncode != 0:
            raise Failed(f"could not select the Dridh Coordinator: {switched.stderr[-400:]}")
        before = {r["session_id"] for r in (state().get("research") or {}).get("sessions") or []}
        say("Refunds sometimes post twice and I don't know why.", [],
            "That sounds worth researching before changing anything. Shall I start research on why refunds post twice?")
        suggested = False
        for _ in range(20):
            time.sleep(3)
            if re.search(r"Shall \S{1,2} start research", screen_text()):  # OCR reads "I" as "|" or "l"
                suggested = True
                break
        nothing_started = {r["session_id"] for r in (state().get("research") or {}).get("sessions") or []} == before
        step("32-research-suggested-by-coordinator", suggested and nothing_started,
             f"suggestion on screen {suggested}; nothing started before the answer {nothing_started}")
        say("Yes, research it.", [{"tool": "research", "operation": "research.start",
                                   "payload": {"question": "Why do refunds post twice?", "mode": "codebase", "new": True}}],
            "Research is open. The Researcher proposes a brief first; nothing is gathered until you agree it.")
        started: list[str] = []
        for _ in range(20):
            time.sleep(3)
            started = sorted({r["session_id"] for r in (state().get("research") or {}).get("sessions") or []} - before)
            if started:
                break
        if not started:
            raise Failed("the person's yes did not start research")
        new_session = state_of(started[0])
        time.sleep(6)
        seen = bring_into_view(rf"Research {started[0]}", r"goes to")
        card = {"session waits for its brief": new_session.get("state") == "BRIEFING", "card": started[0] in seen,
                "disclosure before the Researcher runs": "goes to" in seen}
        step("33-research-started-on-yes", all(card.values()), f"{started[0]}: {card}")

        # 34: every way a Researcher's turn can end paused, seeded through the product's own code; the cards say each
        # in plain words. The terminal panel's smoke checks the same payload on its screen (both panels, one state).
        seeded = run([str(dridh.with_name("python")), str(repo / "tests" / "e2e" / "research_fixture.py"), "lifecycle", str(home)], env=env)
        if seeded.returncode != 0:
            raise Failed(f"lifecycle seeding failed: {seeded.stderr[-1200:]}")
        reasons = {k: v for k, v in json.loads(seeded.stdout).items() if k != "project"}
        payload = {r["session_id"]: r for r in (state().get("research") or {}).get("sessions") or []}
        time.sleep(6)
        def sentence(sid: str) -> str:  # the card's plain sentence (sessions.EXPLANATION), its first words for OCR
            return " ".join(str(payload[sid]["explanation"]).split()[:5])

        for letter, (reason, sid) in zip("abcdef", reasons.items(), strict=False):  # each paused card, on its own screen
            shown_card = bring_into_view(rf"Research {sid}", re.escape(sentence(sid)))
            step(f"34{letter}-research-paused-{reason.replace('_', '-')}", bool(shown_card),
                 f"{sid}: badge {payload[sid]['badge']!r}, {payload[sid]['explanation']!r} on screen {bool(shown_card)}")
        to_top()
        seen = ""
        for _ in range(20):
            seen += " " + screen_text()
            if "Dossiers" in seen:
                break
            for _ in range(2):
                run(["xdotool", "click", "5"], env=env)
            time.sleep(1)
        # Each paused card says what happened in its own plain sentence; the technical detail stays behind Details.
        compared = {reason: {"badge": payload[sid]["badge"], "explanation": payload[sid]["explanation"],
                             "detail": payload[sid].get("detail"), "on screen": sentence(sid) in " ".join(seen.split())}
                    for reason, sid in reasons.items()}
        (out / "research-paused-cards.json").write_text(json.dumps(compared, indent=2))
        step("34-research-paused-cards", all(c["on screen"] for c in compared.values())
             and compared["failed"]["badge"] == "Needs attention",
             json.dumps(compared))

        # 35: a report in the reader, as the Report Writer left it and Dridh checked it (RESEARCH-REPORT-FORMATS.md): the
        # report first, the dossier beside it, how well each question is answered, and why an empty part is empty.
        made = run([str(dridh.with_name("python")), str(repo / "tests" / "e2e" / "research_fixture.py"), "report", str(home)], env=env)
        if made.returncode != 0:
            raise Failed(f"report seeding failed: {made.stderr[-1200:]}")
        reported = json.loads(made.stdout)["session"]
        time.sleep(6)
        text = open_reader(reported)
        report_top = {"the report first": "Refunds can repeat" in text, "the dossier beside it": "Dossier" in text}
        asked = sorted((x, y) for w, x, y in screen_words() if w.strip(".,:…") == "asked" and x < PANEL_BODY[0])
        if asked:
            click(asked[0], 3)
        seen = screen_text()
        for _ in range(4):
            if "Not answered" in seen:
                break
            run(["xdotool", "mousemove", str(PANEL_BODY[0]), str(PANEL_BODY[1])], env=env)
            for _ in range(3):
                run(["xdotool", "click", "5"], env=env)
            time.sleep(1)
            seen += screen_text()
        report_top["how well each question is answered"] = "Not answered" in seen and "Answered" in seen
        step("35-research-report-in-reader", all(report_top.values()), json.dumps(report_top))

        # 36: the engineering checks on the Feature tab and an exception accepted through the typed confirmation
        # (ENGINEERING-STANDARDS.md): a failed architecture rule with its finding, a measured warning, then the same
        # finding shown as accepted, recorded as a human decision the Executor could never make.
        keys("Escape", wait=2)  # the reader closes
        made = run([str(dridh.with_name("python")), str(repo / "tests" / "e2e" / "research_fixture.py"), "engineering", str(home)], env=env)
        if made.returncode != 0:
            raise Failed(f"engineering seeding failed: {made.stderr[-1200:]}")
        seeded = json.loads(made.stdout)
        finding = seeded["finding"]
        expires = (date.today() + timedelta(days=365)).isoformat()  # never a fixed date: accept refuses one in the past
        time.sleep(6)  # the panel refreshes every 5 seconds
        tab = sorted((x, y) for w, x, y in screen_words() if w.strip(".,:…") == "Feature" and y < 95)
        if tab:
            click(tab[0], 3)
        # The card's words, not the strong ENG ID: OCR reads the hex badly, and the rule is what matters here.
        card = bring_into_view("Engineering", r"Feature-wide")
        if not card:
            raise Failed("the Engineering card is not shown on the Feature tab")
        shown = {"heading": "Engineering" in card, "delivery findings": re.search(r"Feature-wide", card) is not None}
        step("36-engineering-card", all(shown.values()), json.dumps(shown))
        checks = bring_into_view(r"architecture", r"failed", r"measured")
        step("36a-engineering-story-checks", bool(checks) and "warning" in checks.lower(), "the story's failed architecture rule and measured warning")
        area = bring_into_view("Engineering", r"Feature-wide", r"Accept")
        heading = word_at("Feature-wide", words=screen_words()) or word_at("Engineering", words=screen_words())
        accept = word_at("Accept", below=heading[1] if heading else 0) if area else None
        if accept is None:
            raise Failed("no Accept… button beside a blocking finding")
        click(accept, 3)
        step("36a-engineering-accept-dialog", dialog_open() and "Your name" in screen_text(), "the accept dialog is open")
        keys("ctrl+a")
        type_text(REVIEWER)
        keys("Tab")
        type_text("The legacy adapter cannot be reused yet.")
        keys("Tab")
        type_text("feature")
        keys("Tab")
        type_text(expires)
        step("36b-engineering-accept-typed", dialog_open(), "name, reason, scope and expiry typed")
        keys("Return", wait=5)
        if "type exactly" not in screen_text().lower():  # the focus may still be in the field: Tab to Continue, then Return
            keys("Tab")
            keys("Return", wait=5)
        if "type exactly" not in screen_text().lower():
            cont = word_at("Continue")
            if cont:
                click(cont, 3)
        asked = "type exactly" in screen_text().lower()
        step("36c-engineering-challenge", asked, "Dridh asks for the typed confirmation")
        type_text(f"accept {finding} until {expires}")
        keys("Return", wait=8)
        recorded = run([str(dridh), "quality", "exceptions", "--project", str(home)], env=env).stdout
        accepted = "Rohit" in recorded or REVIEWER in recorded
        step("36d-engineering-accepted", accepted and not dialog_open(), f"the exception is recorded ({accepted})")
        time.sleep(6)  # the panel refreshes every 5 seconds
        keys("Escape", wait=1)  # nothing modal is left; closes anything the terminal left open
        found = bring_into_view("accepted")
        in_data = bool(((state().get("engineering") or {}).get("delivery") or {}).get("findings", [{}])[0].get("exception"))
        step("36e-engineering-accepted-on-card", bool(found) and in_data,
             f"the finding shows its accepted exception: on screen {bool(found)}, in the panel data {in_data}")

        # 37: the status row (Jev, Search, Browse, Docker, Workspace) and its detail view, from the one payload both
        # panels read: the row names every item, and Details expands each one's reason.
        row = bring_into_view(r"Jev", r"Workspace", r"Details")
        shown = {item: re.search(item, row) is not None for item in ("Jev", "Search", "Browse", "Docker", "Workspace")}
        step("37-status-row", all(shown.values()) and bool(row), json.dumps(shown))
        details = word_at("Details")
        if details is None:
            raise Failed("no Details button beside the status row")
        click(details, 3)
        expanded = bring_into_view(r"Hide details")
        payload = (state().get("status") or {}).get("items") or []
        first_reason = str(payload[0].get("reason") or "")[:40] if payload else ""
        step("37a-status-detail", bool(expanded), f"the detail view opened ({bool(expanded)}); first item: {first_reason}")

        code = 0
    except Failed as failure:
        print(f"FAIL {failure}", file=sys.stderr)
        run(["import", "-window", "root", str(out / "failure.png")], env=env)  # always: the failure's own screen
        code = 1
    finally:
        (out / "steps.json").write_text(json.dumps({"steps": steps, "passed": code == 0}, indent=2) + "\n")
        if recorder is not None:
            recorder.communicate(b"q", timeout=30)  # ffmpeg finishes the file on q
        for process in (app_process, xvfb, stub):
            if process is not None:
                process.terminate()
        run(["pkill", "-f", str(locals().get("cli", app / "resources" / "opencode-cli"))])  # cli may not be set yet
        for leftover in (home, *home.parent.glob(f"{home.name}-*"), *home.parent.glob(f"*-for-{home.name}")):
            shutil.rmtree(leftover, ignore_errors=True)
    return code




if __name__ == "__main__":
    sys.exit(main())
