#!/usr/bin/env python3
"""Drive the real native OpenCode desktop app (2.6 and later, "Rune") with Dridh installed, and save screenshots.

The same path a person takes: `dridh install` writes the plugin into a throwaway HOME's OpenCode configuration (no
runner credential reaches the app; the only thing sent to a model is the single word "hello", to open a session, and
nothing from Dridh); the app starts on a virtual screen (Xvfb, Vulkan software rendering); it asks once whether to enable the "Dridh" package plugin and the test presses Enable; a session opens; the
side panel's launcher lists Dridh; and the Dridh panel is read back with OCR: the status row, the next step, the evaluator.
The evaluator dialog and the key dialog are opened and closed (a key is never typed). Exit code 0 only when every check
passed.

Usage: rune_smoke.py --app DIR --dridh PATH --out DIR [--record]
  --app    the extracted AppImage (the folder holding usr/bin/opencode)
  --dridh  the dridh command of the environment to test
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

WIDTH, HEIGHT = 1400, 900
DISPLAY = ":97"
COMPOSER = (700, 460)
SEND = (1117, 486)
SIDE_PANEL = (1306, 118)
PLUS = (566, 118)
LAUNCHER_DRIDH = (606, 152)


class Failed(Exception):
    pass


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False, **kwargs)  # noqa: S603


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--record", action="store_true")
    args = parser.parse_args()
    app, dridh, out = Path(args.app).resolve(), Path(args.dridh).resolve(), Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    for tool in ("Xvfb", "xdotool", "import", "tesseract"):
        if shutil.which(tool) is None:
            print(f"{tool} is required", file=sys.stderr)
            return 2

    home = Path(tempfile.mkdtemp(prefix="dridh-rune-"))
    project = home / "Documents" / "Default Project"  # the project the app opens by itself
    project.mkdir(parents=True)
    keep = (
        "PATH",
        "LANG",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "no_proxy",
        "SSL_CERT_FILE",
        "REQUESTS_CA_BUNDLE",
        "NODE_EXTRA_CA_CERTS",
        "CURL_CA_BUNDLE",
    )
    # Only what the app needs: no token or key of the runner reaches OpenCode or Dridh.
    env = {k: v for k, v in os.environ.items() if k in keep}
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(home / ".config"),
        XDG_DATA_HOME=str(home / ".local/share"),
        XDG_STATE_HOME=str(home / ".local/state"),
        XDG_CACHE_HOME=str(home / ".cache"),
        DISPLAY=DISPLAY,
        WGPU_BACKEND="vulkan",
        DRIDH_SEARXNG="off",
    )
    steps: list[dict[str, object]] = []
    xvfb = app_process = recorder = None
    code = 1

    def step(name: str, ok: bool = True, detail: object = "") -> None:
        shot = out / f"{name}.png"
        run(["import", "-window", "root", str(shot)], env=env)
        steps.append({"step": name, "passed": ok, "detail": detail, "screenshot": shot.name})
        print(f"{'PASS' if ok else 'FAIL'} {name} {detail}")
        if not ok:
            raise Failed(name)

    def click(point: tuple[int, int], wait: float = 2.0) -> None:
        run(["xdotool", "mousemove", str(point[0]), str(point[1]), "click", "1"], env=env)
        time.sleep(wait)

    def text() -> str:
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(shot)], env=env)
        read = run(["tesseract", str(shot), "-", "--psm", "3"], env=env).stdout
        shot.unlink(missing_ok=True)
        return " ".join(read.split())

    def dialog_text(geometry: str = "480x340+460+250") -> str:
        """The dialog in the middle of the screen, read back with OCR (light text on dark reads only when cropped and inverted)."""
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-crop", geometry, "+repage", str(shot)], env=env)
        run(["convert", str(shot), "-resize", "300%", "-colorspace", "Gray", "-negate", "-threshold", "45%", str(shot)], env=env)
        read = run(["tesseract", str(shot), "-", "--psm", "6"], env=env).stdout
        shot.unlink(missing_ok=True)
        return " ".join(read.split())

    def word_at(word: str) -> tuple[int, int]:
        """Where a word is on screen (the lowest match), read back with OCR on the enlarged screen."""
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-resize", "200%", str(shot)], env=env)
        tsv = run(["tesseract", str(shot), "-", "--psm", "11", "tsv"], env=env).stdout
        shot.unlink(missing_ok=True)
        found = []
        for line in tsv.splitlines()[1:]:
            cells = line.split("\t")
            if len(cells) == 12 and cells[11].strip().strip(".…") == word:
                left, top, width, height = (int(v) for v in cells[6:10])
                found.append(((left + width // 2) // 2, (top + height // 2) // 2))
        if not found:
            raise Failed(f"{word!r} is not on screen")
        return max(found, key=lambda point: point[1])

    def wait_for(phrases: tuple[str, ...], seconds: float) -> str:
        deadline, seen = time.time() + seconds, ""
        while time.time() < deadline:
            seen = text()
            if all(p.lower() in seen.lower() for p in phrases):
                return seen
            time.sleep(2)
        return seen

    try:
        for command in (["git", "init", "-q"], [str(dridh), "init", "--mode", "new", "--json"]):
            if run(command, cwd=project, env=env).returncode != 0:
                raise Failed(f"setup: {' '.join(command[:2])} failed")
        installed = run([str(dridh), "install"], cwd=home, env=env)
        step_ok = installed.returncode == 0 and (home / ".config/opencode/dridh/plugin/dridh-bridge/rune/plugin.toml").is_file()
        shipped = json.loads((home / ".config/opencode/dridh/plugin/dridh-bridge/package.json").read_text())["exports"]["./gui-experimental"]
        if not step_ok or shipped != "./rune/plugin.toml":
            raise Failed(f"install: the 2.6 desktop plugin was not shipped ({shipped})")

        xvfb = subprocess.Popen(["Xvfb", DISPLAY, "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-ac"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
        time.sleep(2)
        if args.record and shutil.which("ffmpeg"):
            recorder = subprocess.Popen(
                [
                    "ffmpeg",
                    "-y",
                    "-loglevel",
                    "error",
                    "-f",
                    "x11grab",
                    "-video_size",
                    f"{WIDTH}x{HEIGHT}",
                    "-framerate",
                    "10",  # noqa: S603
                    "-i",
                    DISPLAY,
                    "-pix_fmt",
                    "yuv420p",
                    str(out / "desktop.mp4"),
                ],
                stdin=subprocess.PIPE,
            )
        log = (out / "app.log").open("w")
        app_process = subprocess.Popen([str(app / "usr/bin/opencode")], env=env, stdout=log, stderr=subprocess.STDOUT, cwd=home)  # noqa: S603

        seen = wait_for(("opencode",), 60)
        step("01-app-started", "opencode" in seen.lower() or "ask anything" in seen.lower(), "the native app is on screen")

        # The first run asks whether to trust the package plugin: a person presses Enable.
        asked = ""
        for _ in range(30):
            asked = dialog_text()
            if "enable plugin" in asked.lower():
                break
            time.sleep(2)
        step("02-asks-to-enable", "enable plugin" in asked.lower(), f"the app asks whether to enable the Dridh package plugin (read: {asked[:60]!r})")
        # Enable sits at the dialog's bottom right; its height follows how the folder path wraps, so press where it can be.
        for y in (584, 592):
            click((887, y), 1.5)
        time.sleep(3)

        click(COMPOSER, 1)
        run(["xdotool", "type", "--delay", "30", "hello"], env=env)
        time.sleep(1)
        click(SEND, 8)
        click(SIDE_PANEL, 2)
        click(PLUS, 1)
        launcher = text()
        step("03-launcher-lists-dridh", "Dridh - Research" in launcher or "Dridh Research" in launcher, "the + menu lists the Dridh panels")
        click(LAUNCHER_DRIDH, 8)

        panel = wait_for(("No feature yet", "Status", "Workspace"), 60)
        ok = all(p.lower() in panel.lower() for p in ("No feature yet", "Status", "Workspace", "Next step", "Evaluator"))
        step("04-dridh-panel", ok, "the panel shows the status row, next step and evaluator read from `dridh ui state`")
        state = json.loads(run([str(dridh), "ui", "state", "--json", "--project", str(project)], env=env).stdout)
        names = {item["label"] for item in state["status"]["items"]}
        step(
            "05-panel-matches-state",
            {"Jev", "Search", "Browse", "Workspace"} <= names and all(n in panel for n in ("Jev", "Search", "Browse", "Workspace")),
            f"the rows on screen are the ones Dridh reports: {sorted(names)}",
        )

        click((616, 752), 3)  # the light button: OCR misses dark-on-light text
        evaluator = dialog_text("480x340+460+300")
        step(
            "06-evaluator-dialog",
            "choose the jev evaluator" in evaluator.lower() and "free model" in evaluator.lower(),
            "Choose evaluator opens a dialog offering OpenCode's free model and saying Jev advises only",
        )
        run(["xdotool", "key", "Escape"], env=env)
        time.sleep(1)
        click(word_at("Set"), 3)
        keydialog = dialog_text("480x340+460+300")
        step("07-key-dialog", "key for" in keydialog.lower(), "Set key opens a password-style prompt; nothing is typed")
        run(["xdotool", "key", "Escape"], env=env)
        time.sleep(1)
        step("08-closed-again", "Choose evaluator" in text(), "closing the dialogs leaves the panel as it was")
        code = 0
    except Failed as failure:
        print(f"FAILED: {failure}", file=sys.stderr)
        steps.append({"step": "failed", "passed": False, "detail": str(failure)})
        run(["import", "-window", "root", str(out / "failed.png")], env=env)
    finally:
        (out / "steps.json").write_text(json.dumps(steps, indent=2) + "\n")
        if recorder:
            try:
                recorder.communicate(b"q", timeout=30)
            except subprocess.TimeoutExpired:
                recorder.kill()
        for process in (app_process, xvfb):
            if process:
                process.terminate()
        for service in run(["pgrep", "-f", f"{home}.*opencode-cli"]).stdout.split():
            run(["kill", service])
        shutil.rmtree(home, ignore_errors=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
