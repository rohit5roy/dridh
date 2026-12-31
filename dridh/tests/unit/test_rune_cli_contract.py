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

import pytest
from research_driver import make_project, running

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


@pytest.fixture
def researched(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A project with a finished report that waits for the person."""
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")
    info = make_project(tmp_path)
    running(info).run()
    return Path(info.project_root)


def test_the_research_page_has_what_the_panel_draws(researched: Path) -> None:
    view = json.loads(cli("ui", "research-view", "RS-001", "--json", "--project", str(researched)).stdout)
    assert view["state"] == "REVIEW" and view["says"] == "the report waits for you" and view["questions"]
    assert (researched / view["report"]["path"]).is_file() and (researched / view["dossier"]["path"]).is_file()
    source = (PLUGIN / "rune" / "init.js").read_text(encoding="utf-8")
    assert '["ui", "research-view", session]' in source and '["ui", "research-read", session]' in source


def test_the_panels_reader_gets_the_report_and_the_dossier_with_their_sections(researched: Path) -> None:
    read = json.loads(cli("ui", "research-read", "RS-001", "--json", "--project", str(researched)).stdout)
    for part in ("report", "dossier"):
        assert read[part]["text"].startswith("# ") and read[part]["sections"][0]["level"] == 1 and read[part]["display"]
