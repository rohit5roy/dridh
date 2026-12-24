"""CI runs the Python suite and the terminal journey in parts: together the parts are the whole, and nothing runs twice."""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / ".github" / "scripts" / "test_shard.py"
pytestmark = pytest.mark.skipif(not SCRIPT.is_file(), reason="Local-only: the repository's .github folder is not here")


def _load(path: Path):
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[path.stem] = module
    spec.loader.exec_module(module)
    return module


def test_every_test_file_is_in_exactly_one_part() -> None:
    shard = _load(SCRIPT)
    names = shard.files()
    assert "tests/unit/test_ci_parts.py" in names
    for parts in (1, 3, 4, 7):
        shared = [name for number in range(1, parts + 1) for name in shard.part(names, number, parts)]
        assert sorted(shared) == names


def test_the_slow_files_named_exist() -> None:
    shard = _load(SCRIPT)
    assert [name for name in shard.SECONDS if not (shard.PROJECT / "tests" / name).is_file()] == []


def test_ci_runs_every_part_and_the_gate_waits_for_every_job() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    listed = re.search(r"part: \[([\d, ]+)\]", workflow)
    parts = int(re.search(r'PARTS: "(\d+)"', workflow).group(1))
    assert [int(number) for number in listed.group(1).split(",")] == list(range(1, parts + 1))
    jobs = re.findall(r"^  ([a-z][a-z0-9-]*):\n    name:", workflow, re.M)
    needs = re.search(r"  gate:\n    name: CI gate\n    needs: \[([^\]]+)\]", workflow).group(1).split(", ")
    assert sorted(needs) == sorted(set(jobs) - {"gate"})
    results = workflow[workflow.index("RESULTS:"):]
    assert [job for job in needs if f"{job}=${{{{ needs.{job}.result }}}}" not in results] == []


def test_the_terminal_journeys_parts_are_the_whole_contract() -> None:
    contract = _load(ROOT / "dridh" / "tests" / "e2e" / "tui_smoke_contract.py")
    lifecycle, research = contract.LIFECYCLE_REQUIRED_SCREENSHOTS, contract.RESEARCH_REQUIRED_SCREENSHOTS
    assert sorted((*lifecycle, *research)) == sorted(contract.FULL_REQUIRED_SCREENSHOTS)
    assert "8-error-message" in lifecycle and "39-jev-decision-path" in research
