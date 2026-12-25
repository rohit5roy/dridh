#!/usr/bin/env python3
"""Drive the real native OpenCode desktop app (2.6 and later, "Rune") with Dridh installed, and save screenshots.

The same path a person takes: `dridh install` writes the plugin into a throwaway HOME's OpenCode configuration (no
runner credential reaches the app; the only thing sent to a model is the single word "hello", to open a session, and
nothing from Dridh); the app starts on a virtual screen (Xvfb, Vulkan software rendering); it asks once whether to enable the "Dridh" package plugin and the test presses Enable; a session opens; the
side panel's launcher lists Dridh; and the Dridh panel is read back with OCR: the status row, the next step, the evaluator.
The evaluator dialog is opened and closed. The panel asks for no decision and no key itself: Set key points to OpenCode's
own key screen, and Approve says the approval waits in the chat (a form, one click), with nothing recorded from the panel;
once the approval is recorded as the chat records it, the panel shows it. Exit code 0 only when every check passed.

Usage: rune_smoke.py --app DIR --dridh PATH --out DIR [--record]
  --app    the extracted AppImage (the folder holding usr/bin/opencode)
  --dridh  the dridh command of the environment to test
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

WIDTH, HEIGHT = 1400, 900
REVIEWER = "CI Reviewer"
DISPLAY = ":97"
COMPOSER = (700, 460)
SEND = (1117, 486)
SIDE_PANEL = (1306, 118)
PLUS = (566, 118)
LAUNCHER_DRIDH = (606, 152)
PLUS_WITH_TAB = (664, 118)  # beside the Dridh panel's own tab
LAUNCHER_RESEARCH = (740, 152)
OPEN_SESSION = (573, 252)
OPEN_REPORT = (594, 271)


class Failed(Exception):
    pass


def display_of(read_end: int, xvfb: subprocess.Popen) -> str:
    """The display number Xvfb chose (it writes it to the -displayfd pipe once it accepts connections)."""
    import select

    ready, _, _ = select.select([read_end], [], [], 30)
    number = os.read(read_end, 32).decode().strip() if ready else ""
    os.close(read_end)
    if not number.isdigit():
        raise Failed(f"the virtual screen did not start (Xvfb {'exited' if xvfb.poll() is not None else 'gave no display'})")
    return f":{number}"


def run(args: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, check=False, **kwargs)  # noqa: S603


def main() -> int:
    global DISPLAY  # chosen by Xvfb at start (-displayfd)
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", required=True)
    parser.add_argument("--dridh", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--repo", default=str(Path(__file__).resolve().parents[2]))
    args = parser.parse_args()
    app, dridh, out, repo = Path(args.app).resolve(), Path(args.dridh).resolve(), Path(args.out).resolve(), Path(args.repo).resolve()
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

    def word_at(word: str, left_of: int = WIDTH) -> tuple[int, int]:
        """Where a word is on screen (the lowest match)."""
        return max(words_at(word, left_of), key=lambda point: point[1])

    def words_at(word: str, left_of: int = WIDTH) -> list[tuple[int, int]]:
        """Every place a word is on screen, read back with OCR on the enlarged screen; the screen is read twice, as it is
        and inverted, because dark text on a light button only reads inverted."""
        found = []
        for invert in ([], ["-negate"]):
            shot = out / ".ocr.png"
            run(["import", "-window", "root", "-resize", "200%", str(shot)], env=env)
            if invert:
                run(["convert", str(shot), *invert, str(shot)], env=env)
            tsv = run(["tesseract", str(shot), "-", "--psm", "11", "tsv"], env=env).stdout
            shot.unlink(missing_ok=True)
            for line in tsv.splitlines()[1:]:
                cells = line.split("\t")
                if len(cells) == 12 and cells[11].strip().strip(".…") == word:
                    left, top, width, height = (int(v) for v in cells[6:10])
                    point = ((left + width // 2) // 2, (top + height // 2) // 2)
                    if point[0] < left_of:
                        found.append(point)
        if not found:
            raise Failed(f"{word!r} is not on screen")
        return found

    def row_text(word: str) -> str:
        """The words of one row of the panel, also the dim grey ones: OCR of the whole screen drops those when the chat beside the
        panel shows something bright (a form, a notice)."""
        y = word_at(word, left_of=700)[1]
        shot = out / ".ocr.png"
        run(["import", "-window", "root", "-crop", f"460x26+540+{y - 13}", "+repage", str(shot)], env=env)
        run(["convert", str(shot), "-colorspace", "Gray", "-resize", "400%", "-level", "10%,40%", "-negate", "-bordercolor", "white", "-border", "20", str(shot)], env=env)
        read = run(["tesseract", str(shot), "-", "--psm", "7"], env=env).stdout
        shot.unlink(missing_ok=True)
        return " ".join(read.split())

    def notice(phrases: tuple[str, ...], seconds: float = 10) -> str:
        """A toast's words (bottom right, light text on dark): read whole and cropped-inverted until one phrase shows."""
        deadline, seen = time.time() + seconds, ""
        while time.time() < deadline:
            seen = f"{text()} {dialog_text('560x260+840+620')}"
            if any(p.lower() in seen.lower() for p in phrases):
                return seen
            time.sleep(1)
        return seen

    def wait_for(phrases: tuple[str, ...], seconds: float) -> str:
        deadline, seen = time.time() + seconds, ""
        while time.time() < deadline:
            seen = text()
            if all(p.lower() in seen.lower() for p in phrases):
                return seen
            time.sleep(2)
        return seen

    try:
        # A feature whose technical design waits for review, one of its three questions ticked (the same fixture as the Electron
        # journey): the fixture creates the Git repository and the workspace.
        python = str(dridh.with_name("python"))
        seed = run([python, str(repo / "tests" / "e2e" / "multi_repo_fixture.py"), "prepare", str(project), "--design-review"], env=env, timeout=300)
        if seed.returncode != 0:
            raise Failed(f"seeding failed: {seed.stderr[-600:]}")
        env.update(json.loads((project.parent / f"github-for-{project.name}" / "env.json").read_text()))
        run([str(dridh), "feature", "sync", "Order intake", "--json", "--project", str(project)], env=env)
        installed = run([str(dridh), "install"], cwd=home, env=env)
        step_ok = installed.returncode == 0 and (home / ".config/opencode/dridh/plugin/dridh-bridge/rune/plugin.toml").is_file()
        shipped = json.loads((home / ".config/opencode/dridh/plugin/dridh-bridge/package.json").read_text())["exports"]["./gui-experimental"]
        if not step_ok or shipped != "./rune/plugin.toml":
            raise Failed(f"install: the 2.6 desktop plugin was not shipped ({shipped})")

        # A display of its own: Xvfb picks a free number and says which (-displayfd), so a leftover server or lock on a fixed
        # number can never answer for it. Before the app starts, this server must be alive and must answer a client.
        read_end, write_end = os.pipe()
        xvfb = subprocess.Popen(["Xvfb", "-displayfd", str(write_end), "-screen", "0", f"{WIDTH}x{HEIGHT}x24", "-ac", "-nolisten", "tcp",
                                 "-noreset"],  # else it restarts when its last client leaves: the check below, just as the app connects  # noqa: S603
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, pass_fds=(write_end,))
        os.close(write_end)
        DISPLAY = display_of(read_end, xvfb)
        env["DISPLAY"] = DISPLAY
        for _ in range(30):
            if xvfb.poll() is not None:
                raise Failed(f"the virtual screen exited at start (code {xvfb.returncode})")
            if run(["xdotool", "getdisplaygeometry"], env=env).returncode == 0:
                break
            time.sleep(1)
        else:
            raise Failed(f"the virtual screen {DISPLAY} did not answer within 30 s")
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
        # One start: the screen answered above, so an app that cannot connect is a real failure, shown with its log.
        log = (out / "app.log").open("a")
        app_process = subprocess.Popen([str(app / "usr/bin/opencode")], env=env, stdout=log, stderr=subprocess.STDOUT, cwd=home)  # noqa: S603
        for _ in range(10):
            time.sleep(1)
            if app_process.poll() is not None:
                tail = (out / "app.log").read_text(errors="replace")[-1500:]
                raise Failed(f"the app exited at start (code {app_process.returncode}) on {DISPLAY}: {tail}")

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

        # The first time the panel opens in a project with no working evaluator, it runs Dridh's first health check, which
        # asks once which evaluator to use (as the Electron panel does): the picker sits over the middle of the overview, so
        # it is answered with "Not now" (Escape) before the overview is read. Nothing is saved by that.
        asked = ""
        for _ in range(15):
            asked = dialog_text("480x340+460+300")
            if "choose the jev evaluator" in asked.lower():
                break
            time.sleep(2)
        step("04a-first-run-picker", "choose the jev evaluator" in asked.lower(), "the first health check asks which evaluator to use, once")
        run(["xdotool", "key", "Escape"], env=env)
        time.sleep(2)
        step("04b-picker-dismissed", "choose the jev evaluator" not in dialog_text("480x340+460+300").lower(), "Not now closes it and saves nothing")

        # The overview's order is the product's: the status row (with Workspace), then the documents, then the evaluator. The
        # section headings are dim grey and OCR does not read them reliably, so the bright rows stand for their sections.
        wanted = ("Order intake", "Workspace", "technical", "opencode")
        panel = wait_for(wanted, 60)
        missing = []
        for phrase in wanted:
            if phrase.lower() in panel.lower():
                continue
            try:  # the page-layout read dropped it: look for the word itself (OCR drops a word now and then)
                word_at(phrase.split()[0], left_of=700)
            except Failed:
                missing.append(phrase)
        step(
            "04-dridh-panel",
            not missing,
            f"the panel shows the feature, the status row with Workspace, the documents and the evaluator, read from `dridh ui state` (missing: {missing})",
        )
        rows = {name: word_at(name, left_of=700)[1] for name in ("Workspace", "technical", "opencode")}
        step("04c-overview-order", rows["Workspace"] < rows["technical"] < rows["opencode"], f"top to bottom: {sorted(rows, key=rows.get)} (status row, documents, evaluator)")
        state = json.loads(run([str(dridh), "ui", "state", "--json", "--project", str(project)], env=env).stdout)
        names = {item["label"] for item in state["status"]["items"]}
        step(
            "05-panel-matches-state",
            {"Jev", "Search", "Browse", "Workspace"} <= names and sum(n in panel for n in ("Jev", "Search", "Browse", "Workspace")) >= 3,
            f"the rows on screen are the ones Dridh reports: {sorted(names)}",
        )

        click((616, word_at("Set")[1] + 34), 3)  # the light button under the provider row: OCR cannot read it
        evaluator = dialog_text("480x340+460+300")
        step(
            "06-evaluator-dialog",
            "choose the jev evaluator" in evaluator.lower() and "free model" in evaluator.lower(),
            "Choose evaluator opens a dialog offering OpenCode's free model and saying Jev advises only",
        )
        run(["xdotool", "key", "Escape"], env=env)
        time.sleep(1)
        click(word_at("Set"), 1)
        said = notice(("Integrations", "key screen"))
        step("07-key-on-opencodes-screen", ("integrations" in said.lower() or "key screen" in said.lower())
             and "key for" not in dialog_text("480x340+460+300").lower(),
             "Set key opens no prompt: it points to OpenCode's own key screen (Integrations, then Dridh: Jev evaluator)")
        time.sleep(6)  # the toast goes
        # The panel redraws after the dialog closes: waited for, not assumed, and read with the robust OCR helper
        # (normal and inverted, sparse mode) rather than one page-layout pass that misses the small button text.
        back = False
        for _ in range(60):
            for landmark in ("Workspace", "Status"):  # a bright status row, or the section heading (dim grey: OCR misses it at times)
                try:
                    word_at(landmark, left_of=700)
                    back = True
                    break
                except Failed:
                    continue
            if back:
                break
            time.sleep(1)
        step("08-closed-again", back, "closing the dialogs leaves the panel as it was")

        # A document opens in OpenCode's own viewer, in a tab beside the panel; closing that brings the panel back.
        row = word_at("technical", left_of=700)
        click((row[0] + 170, row[1]), 4)
        shown = wait_for(("TECHNICAL-DESIGN.md", "Document Control"), 20)
        step("08a-document-opens", "Document Control" in shown, "Open beside a document shows it in the app")
        tab = min(words_at("002-TECHNICAL-DESIGN.md"), key=lambda point: point[1])
        run(["xdotool", "mousemove", str(tab[0]), str(tab[1]), "click", "2"], env=env)  # a middle click closes a tab
        time.sleep(3)
        step("08b-panel-again", "Workspace" in wait_for(("Workspace",), 20) and "Document Control" not in text(), "closing it brings the panel back")

        # --- approvals: the technical design, from the panel, with a typed confirmation -------------------------------------
        def design() -> dict:
            return json.loads(run([str(dridh), "ui", "state", "--json", "--project", str(project)], env=env).stdout)["documents"]["design"]

        review = design()["review"]
        for item in review["items"]:
            if not item["checked"]:
                run([str(dridh), "reviews", "checklist", review["id"], item["item"], "--checked", "--json", "--project", str(project)], env=env)
        ticked = design()["review"]
        step("09-checklist-complete", ticked["ticked"] == ticked["total"] == 3, f"{ticked['ticked']} of {ticked['total']} ticked")

        # The panel's Approve: no dialog and no typed answer. The approval waits in the chat (a form, one click), so the panel
        # says so and records nothing itself.
        time.sleep(4)  # the panel redraws after the ticks
        said = ""
        for _ in range(3):  # a toast or a slow redraw can swallow a click
            row = word_at("technical", left_of=700)
            click((row[0] + 240, row[1]), 1)  # the Approve button on the design's row, after Open: OCR cannot read the light button
            said = notice(("your chat", "form in"))
            if "chat" in said.lower():
                break
        step("10-approval-in-the-chat", "chat" in said.lower() and "approve the technical" not in dialog_text("480x420+460+250").lower(),
             "Approve opens no dialog: it says the approval waits in the chat")
        step("11-nothing-recorded-from-the-panel", design()["status"] != "APPROVED" and design()["review"].get("approved_by") is None,
             "pressing Approve in the panel recorded nothing")

        # The approval as the chat's form records it: the same command, with its one confirmation answered (tests/e2e covers
        # the form itself against a real OpenCode server). The panel then shows the design approved.
        sys.path.insert(0, str(repo / "tests" / "e2e"))
        from pty_confirm import run_with_typed_confirmation

        approve = [str(dridh), *design()["approve"], "--reviewer", REVIEWER, "--project", str(project)]
        recorded = run_with_typed_confirmation(approve, timeout=120, env=env)
        done = design()
        step("12-approved-as-the-chat-records-it", recorded.exit_code == 0 and done["status"] == "APPROVED" and done["review"].get("approved_by") == REVIEWER,
             f"status {done['status']}, approved by {done['review'].get('approved_by')}")
        # "approved" on the technical design's own row (the use cases above it are approved already)
        on_row = False
        for _ in range(30):
            try:
                on_row = "approved" in row_text("technical")
            except Failed:
                on_row = False
            if on_row:
                break
            time.sleep(1)
        step("13-panel-shows-approved", on_row, "the panel redraws with the technical design approved, on its own row")

        # Seeded only now: the steps above read a panel and a chat in which nothing waits but the design.
        researched = run([python, str(repo / "tests" / "e2e" / "research_fixture.py"), "report", str(project)], env=env, timeout=120)
        if researched.returncode != 0:
            raise Failed(f"seeding the research failed: {researched.stderr[-600:]}")
        # as long as a real one: a page of fourteen sub-questions does not fit the panel
        with sqlite3.connect(project / ".opencode" / "dridh" / "state" / "dridh.sqlite") as state_db:
            found = state_db.execute("SELECT * FROM research_plan ORDER BY rowid DESC LIMIT 1")
            plan = dict(zip([column[0] for column in found.description], found.fetchone(), strict=True))
            longer = json.loads(plan["plan_json"])
            longer["questions"] += [f"Sub-question {n}: what does each part of the refund flow do when a call is repeated, and which records show that it "
                                    "happened, how often, for which orders and at what cost to the shop and its customers?" for n in range(3, 15)]
            plan.update(plan_json=json.dumps(longer), revision=plan["revision"] + 1)  # a plan is never changed: the next revision
            state_db.execute(f"INSERT INTO research_plan({', '.join(plan)}) VALUES({', '.join('?' * len(plan))})", tuple(plan.values()))  # noqa: S608
        time.sleep(8)  # the panel reads the new state

        # The Research tab: a session's page is longer than the panel, so it scrolls; and its report opens from there.
        def scroll(clicks: int) -> None:
            run(["xdotool", "mousemove", "930", "500", "click", "--repeat", str(abs(clicks)), "--delay", "60", "5" if clicks > 0 else "4"], env=env)
            time.sleep(2)

        def panel_words() -> str:
            return dialog_text("790x680+540+150")

        click(PLUS_WITH_TAB, 1)
        step("14a-launcher", "Research" in text(), "the + menu lists the Research panel")
        click(LAUNCHER_RESEARCH, 6)
        listed = panel_words()
        step("14-research-tab", "RS-001" in listed and "Open report" in listed, f"the Research tab lists the session, with its report (read: {listed[:120]!r})")
        click(OPEN_SESSION, 6)
        top = panel_words()
        step("15-research-page", "guard against a repeated call" in top and "Raise budget" not in top, f"the session's page is longer than the panel (read: {top[:120]!r})")
        scroll(60)
        bottom = panel_words()
        step("16-research-page-scrolls", "Raise budget" in bottom and "guard against a repeated call" not in bottom, "its end is reached by scrolling")
        scroll(-60)
        click(OPEN_REPORT, 8)
        opened = panel_words()
        step("17-report-opens", "Refunds can repeat" in opened and "# Refunds" not in opened, f"Open report draws the readable report in the tab (read: {opened[:120]!r})")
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
