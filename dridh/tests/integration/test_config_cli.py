"""`dridh config`: show what is in force, read one setting, and edit the file with validation."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.workspace.layout import init_workspace


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    root = tmp_path / "orders"
    root.mkdir()
    init_workspace(root, mode="new")
    return root


def cli(project: Path, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    clean = {k: v for k, v in os.environ.items() if k != "DRIDH_AGENT_SESSION"}
    return subprocess.run([sys.executable, "-m", "dridh", *args, "--project", str(project)], capture_output=True,
                          text=True, timeout=120, env={**clean, "DRIDH_NO_COLOR": "1", **env})


def test_show_and_get_read_the_settings_in_force(project: Path) -> None:
    got = json.loads(cli(project, "config", "get", "delivery.max_ci_repairs").stdout)
    assert got == {"key": "delivery.max_ci_repairs", "value": 2}
    shown = json.loads(cli(project, "config", "show").stdout)
    assert shown["project_file_exists"] is True and shown["project_file"].endswith(".opencode/dridh/dridh.yaml")
    assert shown["settings"]["delivery"]["max_ci_repairs"] == 2
    # every value with where it comes from and what the schema allows (what a settings view shows)
    values = {item["key"]: item for item in shown["values"]}
    assert values["delivery.max_ci_repairs"]["value"] == 2
    assert values["delivery.max_ci_repairs"]["minimum"] == 0
    # init_workspace writes every value to the file, but none of them was changed: all are the schema's default
    assert values["delivery.max_ci_repairs"]["source"] == "default"
    assert {item["source"] for item in shown["values"] if not item["key"].startswith("workspace.")} == {"default"}
    assert values["workspace.mode"]["source"] == "project"  # the project's own identity has no default
    assert values["standards.duplicate_blocking"]["minimum"] == 0.9 and values["standards.duplicate_blocking"]["maximum"] == 1.0
    assert values["execution.max_parallel_stories"]["maximum"] == 5
    assert shown["settings"]["standards"]["duplicate_blocking"] == 0.95
    missing = cli(project, "config", "get", "research.no_such_thing")
    assert missing.returncode != 0 and "No setting named research.no_such_thing" in (missing.stdout + missing.stderr)


def test_edit_validates_and_keeps_the_invalid_file_with_its_backup(project: Path, tmp_path: Path) -> None:
    original = (project / ".opencode" / "dridh" / "dridh.yaml").read_text()
    good = cli(project, "config", "edit", EDITOR="true")  # an editor that changes nothing
    assert good.returncode == 0 and json.loads(good.stdout)["validated"] is True
    backup = project / ".opencode" / "dridh" / "dridh.yaml.bak"
    assert backup.read_text() == original

    bad_editor = tmp_path / "bad-editor.sh"
    bad_editor.write_text("#!/bin/sh\nprintf 'execution:\\n  max_parallel_stories: 99\\n' > \"$1\"\n")
    bad_editor.chmod(0o755)
    bad = cli(project, "config", "edit", EDITOR=str(bad_editor))
    assert bad.returncode != 0 and "not valid" in (bad.stdout + bad.stderr)
    assert "VALIDATION_FAILED" in (bad.stdout + bad.stderr)  # Dridh names the error, not a crash
    assert backup.read_text() == original  # the previous one is beside it


def test_a_value_is_project_or_user_only_when_it_was_changed(project: Path, tmp_path: Path) -> None:
    file = project / ".opencode" / "dridh" / "dridh.yaml"
    import yaml

    data = yaml.safe_load(file.read_text())
    data["delivery"]["max_ci_repairs"] = 3
    file.write_text(yaml.safe_dump(data))
    shown = {item["key"]: item for item in json.loads(cli(project, "config", "show").stdout)["values"]}
    assert shown["delivery.max_ci_repairs"]["source"] == "project"
    assert shown["delivery.poll_seconds"]["source"] == "default"  # in the file, unchanged
    # a value set in the user's file that equals the default is still the default
    user = tmp_path / "xdg" / "dridh"
    user.mkdir(parents=True)
    (user / "dridh.yaml").write_text("delivery:\n  poll_seconds: 30.0\n")
    again = {item["key"]: item for item in json.loads(cli(project, "config", "show", XDG_CONFIG_HOME=str(tmp_path / "xdg")).stdout)["values"]}
    assert again["delivery.poll_seconds"]["source"] == "default"


def test_limits_an_earlier_version_wrote_for_research_are_no_error_and_mean_nothing(project: Path) -> None:
    file = project / ".opencode" / "dridh" / "dridh.yaml"
    import yaml

    data = yaml.safe_load(file.read_text())
    data["research"]["budget"] = {"max_total_tokens": 1000, "max_duration_minutes": 1}
    file.write_text(yaml.safe_dump(data))
    shown = json.loads(cli(project, "config", "show").stdout)
    assert "budget" not in shown["settings"]["research"] and not [v for v in shown["values"] if v["key"].startswith("research.budget")]
