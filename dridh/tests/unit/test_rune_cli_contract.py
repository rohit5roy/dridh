"""The 2.6 panel calls Dridh's commands and reads their replies: the shapes it relies on are held here, against the real CLI.

Two of them were wrong on a real 2.6.4 app: `jev check` takes the provider as `--provider NAME` (a bare name is a usage error), and a
research page's `next_action` is an object (label, args, typed), not a sentence."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from dridh.research import sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

PLUGIN = Path(__file__).resolve().parents[2] / "opencode" / "plugins" / "dridh-bridge"
DRIDH = str(Path(sys.executable).with_name("dridh"))
ENV = {**{k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}, "NO_COLOR": "1", "DRIDH_NO_COLOR": "1", "TERM": "dumb"}
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([DRIDH, *args], capture_output=True, text=True, timeout=60, env=ENV, check=False)


def test_jev_check_takes_the_provider_as_an_option_and_the_panel_passes_it_so() -> None:
    assert "--provider" in ANSI.sub("", cli("jev", "check", "--help").stdout)
    refused = cli("jev", "check", "opencode")  # what the panel used to send
    assert refused.returncode != 0 and "unexpected extra argument" in ANSI.sub("", refused.stdout + refused.stderr).lower()
    source = (PLUGIN / "rune" / "init.js").read_text(encoding="utf-8")
    assert '["jev", "check", "--provider"' in source and '["jev", "check", name]' not in source and '["jev", "check", provider]' not in source


def test_a_research_pages_next_action_is_an_object_the_panel_can_press(tmp_path: Path) -> None:
    root = tmp_path / "orders"
    root.mkdir()
    subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "main"], check=True)
    info, _ = init_workspace(root, mode="new")
    store = StateStore(info.state_db, info.workspace_id)
    store.open()
    with store.transaction() as connection:
        sessions.start(connection, info, question="Why do refunds post twice?", mode="codebase", actor="agent:dridh/researcher")
        sessions.stop(connection, "RS-001", "cli:person")
    store.close()
    view = json.loads(cli("ui", "research-view", "RS-001", "--json", "--project", str(root)).stdout)
    assert isinstance(view["now"], str)
    assert isinstance(view["next_action"], dict) and {"args", "label", "typed", "verb"} <= set(view["next_action"])
    assert view["next_action"]["args"][:2] == ["research", "resume"]
    for need in view["needs_you"]:
        assert isinstance(need["title"], str) and isinstance(need["action"]["args"], list)


def test_the_research_page_finds_the_report_and_its_readable_text(tmp_path: Path) -> None:
    """Open report draws `report_reader` of `ui research-dossier`; the button is there when `ui research-view` names a report."""
    root = tmp_path / "orders"
    root.mkdir()
    seeded = subprocess.run([sys.executable, str(PLUGIN.parents[2] / "tests" / "e2e" / "research_fixture.py"), "report", str(root)],
                            capture_output=True, text=True, timeout=120, env=ENV, check=False)
    assert seeded.returncode == 0, seeded.stderr[-500:]
    view = json.loads(cli("ui", "research-view", "RS-001", "--json", "--project", str(root)).stdout)
    assert (root / view["report"]["path"]).is_file() and (root / view["dossier"]["path"]).is_file()
    read = json.loads(cli("ui", "research-dossier", "RS-001", "--json", "--project", str(root)).stdout)
    assert read["report_reader"].startswith("# ") and "[^" not in read["report_reader"] and "report_note" in read
    source = (PLUGIN / "rune" / "init.js").read_text(encoding="utf-8")
    assert '["ui", "research-dossier", session]' in source and ".report_reader" in source and ".report_note" in source
