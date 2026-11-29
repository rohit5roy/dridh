"""Only the supervisor and the two policy services may reach the DRIDH-AUTO decision writer (plan, system path).

Static checks over the source: imports of ``dridh.automation.system_approval``, string references to it (dynamic
loading), and direct SQL writes to ``system_decision`` anywhere else.
"""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "dridh"
WRITER = "dridh.automation.system_approval"
ALLOWED = {"automation/system_approval.py", "automation/supervisor.py", "automation/plan_readiness.py", "automation/lot_release.py"}
DOC_ONLY = {"approvals/human_approval.py", "state/decisions.py"}  # name the module in prose / as the recorded source


def _modules():
    for path in sorted(SRC.rglob("*.py")):
        yield path.relative_to(SRC).as_posix(), path.read_text(encoding="utf-8")


def test_only_allow_listed_modules_import_the_system_writer():
    offenders = []
    for rel, text in _modules():
        if rel in ALLOWED:
            continue
        for node in ast.walk(ast.parse(text)):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = node.module or ""
                names = [base] + [f"{base}.{alias.name}" for alias in node.names]
            if any(name == WRITER or name.startswith(WRITER + ".") for name in names):
                offenders.append(rel)
    assert offenders == []


def test_no_dynamic_reference_or_direct_insert_elsewhere():
    offenders = []
    for rel, text in _modules():
        if rel in ALLOWED:
            continue
        if rel not in DOC_ONLY and ("system_approval" in text):
            offenders.append(f"{rel}: names the writer")
        if "INSERT INTO system_decision" in text and rel != "automation/system_approval.py":
            offenders.append(f"{rel}: writes system_decision")
    assert offenders == []


def test_no_cli_command_exposes_the_writer():
    text = (SRC / "cli" / "main.py").read_text(encoding="utf-8")
    assert "record_system_decision" not in text and "system_approval" not in text
