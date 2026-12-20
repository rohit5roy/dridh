"""A status action the backend offers is one every panel can run: no button that does nothing on one surface.

The backend's commands are collected from what ``status_view`` and ``workspace_problem_view`` can really emit; each is then given to
the three panels' own routers (the 2.6 plugin's and the Electron plugin's, run with node; the terminal panel's by its source)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from unittest import mock

import pytest

from dridh.ui import state as ui_state
from dridh.workspace import repair

PLUGIN = Path(__file__).resolve().parents[2] / "opencode" / "plugins" / "dridh-bridge"
NODE = shutil.which("node")


def workspace_actions(tmp_path: Path) -> dict[str, list[str] | None]:
    out: dict[str, list[str] | None] = {}
    for verdict in repair.VERDICTS:
        with mock.patch.object(repair, "diagnose", return_value={"verdict": verdict, "why": "because"}):
            action = ui_state.workspace_problem_view(tmp_path)["status"]["items"][0]["action"]
        out[verdict] = action["command"] if action else None
    return out


def test_too_new_offers_manual_steps_not_a_button(tmp_path: Path) -> None:
    with mock.patch.object(repair, "diagnose", return_value={"verdict": "too_new", "why": "A newer Dridh wrote this workspace."}):
        item = ui_state.workspace_problem_view(tmp_path)["status"]["items"][0]
    assert item["action"] is None
    assert "`dridh update`" in item["reason"] and "reopen OpenCode" in item["reason"]


def test_no_verdict_offers_a_command_no_panel_runs(tmp_path: Path) -> None:
    commands = [c for c in workspace_actions(tmp_path).values() if c]
    assert ["workspace", "recreate"] in commands and ["workspace", "relocate"] in commands
    assert all(c[:2] in (["workspace", "recreate"], ["workspace", "relocate"]) for c in commands)


@pytest.mark.skipif(NODE is None, reason="Category B (local-only): node is not installed")
def test_every_emitted_command_is_routed_by_the_2_6_and_electron_panels(tmp_path: Path) -> None:
    emitted = [c for c in workspace_actions(tmp_path).values() if c]
    # every command literal in the status view's source (a provider name stands in for the computed one)
    source = Path(ui_state.__file__).read_text(encoding="utf-8")
    literals = [m.replace('str(first.get("name"))', '"openrouter"') for m in re.findall(r'"command": (\[[^\]]*\])', source)]
    emitted += [json.loads(m) for m in literals if m.startswith('["') and "(" not in m]
    assert {tuple(c[:2]) for c in emitted} >= {("jev", "setup"), ("jev", "key"), ("jev", "check"), ("searxng", "first-run")}, emitted
    script = (
        "const m=require(process.argv[1]);const e=import(process.argv[2]);"
        "e.then((x)=>{const c=JSON.parse(process.argv[3]);"
        "console.log(JSON.stringify(c.map((a)=>[m.statusAction(a).kind,x.statusAction(a).kind])))})"
    )
    done = subprocess.run(
        [NODE, "-e", script, str(PLUGIN / "rune" / "model.js"), str(PLUGIN / "gui" / "src" / "status-actions.ts"), json.dumps(emitted)], capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, done.stderr
    for command, (rune, electron) in zip(emitted, json.loads(done.stdout), strict=True):
        assert rune != "none" and electron != "none", f"{command}: 2.6 plugin {rune}, Electron plugin {electron}"


def test_the_terminal_panel_handles_every_command_family() -> None:
    text = (PLUGIN / "tui" / "index.tsx").read_text(encoding="utf-8")
    for family in ('action.command[0] === "jev"', 'action.command[0] === "workspace"', 'action.command[0] === "searxng"'):
        assert family in text, family
