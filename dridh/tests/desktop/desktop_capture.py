#!/usr/bin/env python3
"""Screenshots of a real research project in the real OpenCode desktop app, for review and for the website.

Opens --project (a workspace a real research run left, e.g. .local-evidence/live/project) in the extracted desktop
app on a virtual screen, and saves, in order: the Dridh tab with its research line, the Research tab screen by screen,
the Start research dialog, and every page of the dossier in the reading view. Nothing is decided or changed here.
Runs in the amd64 desktop container (scripts/test-local.sh desktop-capture); no model is called.

    python3.13 desktop_capture.py --app <squashfs-root> --dridh <dridh> --project <dir> --out <dir>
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

WIDTH, HEIGHT = 1280, 800
DISPLAY = ":98"
SESSIONS = (67, 21)          # the sessions list button (as desktop_smoke.py; checked on 2.4.x)
FIRST_SESSION = (518, 215)   # the first session in the list
SIDE_PANEL = (1245, 67)      # toggles the side panel
PANEL_BODY = (900, 500)      # over the panel's content, for the scroll wheel
DIALOG_BODY = (640, 450)     # over a large dialog's content


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False, **kwargs)  # noqa: S603


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--app", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--dark", action="store_true", help="the app's dark theme")
    parser.add_argument("--feature-only", action="store_true", help="every screen of the Dridh - Feature tab, then stop")
    parser.add_argument("--record", action="store_true", help="also record the screen to --out/capture.mp4 (ffmpeg), each shot's time in shots.json")
    args = parser.parse_args()
    app, dridh, project, out = Path(args.app), Path(args.dridh), Path(args.project).resolve(), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    # The project is the app's HOME, as in desktop_smoke.py: the app opens it directly, and the workspace's recorded root
    # (an absolute path) still matches. The app's own folders stay out of the project's git status.
    home = project
    exclude = project / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    kept = exclude.read_text() if exclude.is_file() else ""
    exclude.write_text(kept + "".join(f"{entry}\n" for entry in ("/.config/", "/.local/", "/.cache/", "/.pki/", "/.bun/", "/.npm/") if entry not in kept))
    # The app's profile, OpenCode's configuration and every other XDG folder stay inside the container, as in
    # desktop_smoke.py: Electron's profile on the host-shared project folder left the window black.
    local = Path("/tmp/desktop-capture")
    env = {**{k: v for k, v in os.environ.items() if k not in ("OPENCODE_CONFIG_DIR", "NODE_OPTIONS")},
           "HOME": str(home), "XDG_CONFIG_HOME": str(local / "config"), "XDG_DATA_HOME": str(local / "share"),
           "XDG_STATE_HOME": str(local / "state"), "XDG_CACHE_HOME": str(local / "cache"), "DISPLAY": DISPLAY,
           "DRIDH_SEARXNG": "off"}  # screenshots of what is already there: no web search started, no notice about it
    shots: list[dict] = []
    recording: list[float] = []  # when --record started

    def shot(name: str, detail: str = "") -> None:
        path = out / f"{len(shots) + 1:02d}-{name}.png"
        run(["import", "-window", "root", str(path)], env=env)
        shots.append({"n": len(shots) + 1, "name": name, "file": path.name, "detail": detail,
                      **({"at": round(time.time() - recording[0], 1)} if recording else {})})  # seconds into capture.mp4
        print(f"shot {path.name} {detail}", flush=True)
        (out / "shots.json").write_text(json.dumps(shots, indent=2))

    def click(point: tuple[int, int], wait: float = 2.0) -> None:
        run(["xdotool", "mousemove", str(point[0]), str(point[1]), "click", "1"], env=env)
        time.sleep(wait)

    def wheel(button: int, times: int, at: tuple[int, int] = PANEL_BODY) -> None:
        run(["xdotool", "mousemove", str(at[0]), str(at[1])], env=env)
        for _ in range(times):
            run(["xdotool", "click", str(button)], env=env)
        time.sleep(1.5)

    def screen_words() -> list[tuple[str, int, int]]:
        ocr = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(ocr)], env=env)
        tsv = run(["tesseract", str(ocr), "-", "--psm", "11", "tsv"], env=env).stdout
        ocr.unlink(missing_ok=True)
        words = []
        for line in tsv.splitlines()[1:]:
            cells = line.split("\t")
            if len(cells) == 12 and cells[11].strip() and float(cells[10]) > 30:
                left, top, width, height = (int(v) for v in cells[6:10])
                words.append((cells[11].strip(), (left + width // 2) // 2, (top + height // 2) // 2))
        return words

    def screen_text() -> str:
        ocr = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(ocr)], env=env)
        text = run(["tesseract", str(ocr), "-", "--psm", "3"], env=env).stdout
        ocr.unlink(missing_ok=True)
        return " ".join(text.split())

    def find(word: str, *, above: int = HEIGHT, below: int = 0) -> tuple[int, int] | None:
        hits = sorted((y, x) for w, x, y in screen_words() if w.strip(".,:…") == word and below < y < above)
        return (hits[0][1], hits[0][0]) if hits else None

    def colour(point: tuple[int, int]) -> tuple[int, int, int]:
        pixel = run(["import", "-window", "root", "-crop", f"1x1+{point[0]}+{point[1]}", "-depth", "8", "txt:-"], env=env).stdout
        found = re.search(r"\((\d+),(\d+),(\d+)", pixel.splitlines()[-1] if pixel.strip() else "")
        return (int(found[1]), int(found[2]), int(found[3])) if found else (255, 255, 255)

    def dark_between(top: tuple[int, int] | None, bottom: tuple[int, int] | None) -> tuple[int, int] | None:
        """A contrast button between two words, below the first: what stands out from the page's background there
        (black on the light theme, grey on the dark one). Returns a point inside it."""
        if top is None or bottom is None:
            return None
        x = bottom[0]
        ground = colour((x, top[1] + 12))
        for y in range(top[1] + 12, bottom[1] - 8, 3):
            if sum(abs(a - b) for a, b in zip(colour((x, y)), ground, strict=True)) > 120:
                return (x + 20, y + 10)
        return None

    def pages(name: str, at: tuple[int, int], limit: int = 30) -> None:
        """Every screen of a scrolling view, top to bottom, until the screen stops changing."""
        wheel(4, 60, at)
        previous = ""
        for page in range(1, limit + 1):
            text = screen_text()
            if text == previous:
                break
            shot(f"{name}-{page:02d}")
            previous = text
            wheel(5, 6, at)

    xvfb = app_process = recorder = None
    code = 1
    try:
        installed = run([str(dridh), "install"], env=env, timeout=300)
        if installed.returncode != 0:
            raise SystemExit(f"dridh install failed: {installed.stderr[-400:]}")
        opencode_json = local / "config" / "opencode" / "opencode.json"  # where OpenCode and dridh install both look
        settings = json.loads(opencode_json.read_text()) if opencode_json.is_file() else {}
        opencode_json.write_text(json.dumps({**settings, "enabled_providers": []}, indent=2))  # nothing can reach a model
        run(["git", "config", "--global", "--add", "safe.directory", "*"], env=env)
        xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-ac"],  # noqa: S603
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(2)
        log = (out / "app.log").open("w")
        if args.record and shutil.which("ffmpeg"):
            recorder = subprocess.Popen(["ffmpeg", "-y", "-loglevel", "error", "-f", "x11grab", "-video_size", f"{WIDTH}x{HEIGHT}",  # noqa: S603
                                         "-framerate", "20", "-i", DISPLAY, "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                                         "-crf", "23", str(out / "capture.mp4")], stdin=subprocess.PIPE, env=env)
            recording.append(time.time())
        app_process = subprocess.Popen([str(app / "ai.opencode"), "--no-sandbox", "--disable-gpu", "--force-device-scale-factor=1",
                                        *(["--force-dark-mode"] if args.dark else [])],  # noqa: S603
                                       cwd=app, env=env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.time() + 600  # under emulation the app starts slowly
        while time.time() < deadline and not run(["xdotool", "search", "--name", "OpenCode"], env=env).stdout.strip():
            time.sleep(5)
        time.sleep(60)
        cli = app / "resources" / "opencode-cli"
        for _ in range(20):
            created = run([str(cli), "api", "POST", "/api/session", "-d", json.dumps({"title": "Which browser is best for agentic capabilities?"})],
                          env=env, cwd=home, timeout=120)
            if created.returncode == 0:
                break
            time.sleep(10)
        else:
            raise SystemExit(f"could not create a session: {created.stderr[-400:]}")
        click(SESSIONS, 5)
        click(FIRST_SESSION, 15)
        click(SIDE_PANEL, 20)
        if re.search(r"Set\s+up\s+Jev", screen_text()):  # the first health check asks for an evaluator: not now
            run(["xdotool", "key", "Escape"], env=env)
            time.sleep(3)
        shot("dridh-tab")
        if args.feature_only:
            pages("feature-tab", PANEL_BODY)
            # the corner badge's status dialog, and from it the evaluator's choice of provider
            wheel(4, 60)
            badge = find("attention", above=140)
            if badge:
                click(badge, 4)
                shot("status-dialog")
                change = find("Change")
                if change:
                    click(change, 4)
                    shot("evaluator-dialog")
                    run(["xdotool", "key", "Escape"], env=env)
                    time.sleep(2)
                run(["xdotool", "key", "Escape"], env=env)
            code = 0
            return code
        wheel(4, 60)
        for _ in range(20):  # the Dridh tab's one research line, with its button
            if "Open Dridh - Research" in screen_text():
                break
            wheel(5, 2)
        shot("dridh-tab-research-line")
        tab = find("Research", above=95)
        if tab is None:
            raise SystemExit("no Research tab in the side panel")
        click(tab, 10)
        pages("research-tab", PANEL_BODY)
        wheel(4, 60)
        start = dark_between(find("Evidence"), find("Sessions"))  # white on dark: OCR cannot read "Start research"
        if start is None:
            raise SystemExit("no Start research button between the Research tab's subtitle and its Sessions")
        if start:
            click(start, 5)
            shot("start-research-dialog")
            run(["xdotool", "key", "Escape"], env=env)  # OCR cannot read its Cancel on the dark theme
            time.sleep(3)
        def dossier_row() -> tuple[tuple[int, int] | None, int | None]:
            """The first row under the Dossiers heading: its folder name ("001-WHICH-…/") when OCR reads it, else the
            row's middle, 39 px under the heading (OCR placed the row's "RS-001" label 30 px below where it is drawn)."""
            words = screen_words()
            heading = min(((x, y) for w, x, y in words if w == "Dossiers"), default=None, key=lambda v: v[1])
            if heading is None:
                return None, None
            folder = next(((x, y) for w, x, y in sorted(words, key=lambda v: v[2])
                           if heading[1] < y < heading[1] + 70 and w.endswith("/") and re.match(r"[0-9OoIl]{2,3}-", w)), None)
            return folder or (heading[0] + 120, heading[1] + 39), heading[1]

        time.sleep(3)  # the Start research dialog has closed
        for _ in range(30):  # the dossier's row on the Research tab's Dossiers list
            hit, heading = dossier_row()
            if hit:
                # one click (a second would land on the reader's backdrop and close it), then what the screen shows
                print(f"the dossier row: {hit}, below the Dossiers heading at y={heading}", flush=True)
                click(hit, 1)
                began = time.time()
                while time.time() < began + 120 and "Contents" not in screen_text():
                    time.sleep(3)
                if "Contents" not in screen_text():
                    shot("dossier-reader-not-open")
                    raise SystemExit("the dossier's reader did not open (no Contents list)")
                print(f"the reader shows its contents {time.time() - began + 1:.0f} s after the click", flush=True)
                break
            wheel(5, 2)
        else:
            raise SystemExit("no dossier row on the Research tab")
        pages("dossier", DIALOG_BODY, limit=150)  # to the end: a real comparison dossier ran past 60 screens
        code = 0
    finally:
        if recorder is not None:
            recorder.communicate(b"q", timeout=30)  # ffmpeg finishes the file on q
        for process in (app_process, xvfb):
            if process is not None:
                process.terminate()
        print(f"{len(shots)} screenshots in {out}", flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
