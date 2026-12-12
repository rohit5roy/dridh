"""Typed research operations (RESEARCH-GAPS.md item 14): one schema per operation, refusals that name the field and show
a valid example, a dry run that records nothing, and a count of refusals."""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import operations
from dridh.research.bridge_ops import ALLOWED
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ROOT = Path(__file__).resolve().parents[2]
RESEARCHER = "dridh/researcher"


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    fee = 2\n    return amount - fee\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def call(info, operation: str, payload: dict | None = None) -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": {**(payload or {}), "observation": {"state": "unset"}},
               "caller": {"source": "plugin", "agent": RESEARCHER, "session_id": "ses_researcher_0001"}}
    return handle_request(json.dumps(request)).model_dump()


def started(info) -> str:
    data = call(info, "research.start", {"question": "What does refund subtract?", "mode": "codebase"})
    assert data["ok"], data
    session = data["data"]["session_id"]
    assert call(info, "research.plan", {"session_id": session, "plan": {"questions": ["What is subtracted?"], "method": "Read it."}})["ok"]
    return session


def test_every_research_operation_has_a_schema_and_a_valid_example() -> None:
    assert set(operations.OPERATIONS) == set(ALLOWED)
    for name, spec in operations.OPERATIONS.items():
        assert operations.problems(spec["example"], spec["schema"]) == [], name
        assert spec["schema"]["additionalProperties"] is False, name


def test_the_tool_schema_offers_one_typed_branch_per_operation() -> None:
    schema = operations.tool_schema()
    branches = schema["properties"]["payload"]["anyOf"]
    assert [b["title"] for b in branches] == sorted(operations.OPERATIONS)
    assert schema["properties"]["operation"]["enum"] == sorted(operations.OPERATIONS)


def test_a_guessed_field_name_is_refused_with_its_path_and_a_valid_example(project) -> None:
    session = started(project)
    response = call(project, "research.capture_code", {"session_id": session, "file": "orders/payments.py", "excerpts": [[2, 2]]})
    assert not response["ok"]
    error = response["error"]
    text = json.dumps(error)
    assert "payload.file: is not a field of this operation" in text and "payload.path: is required" in text
    assert "A valid payload looks like" in error["recovery"] and '"path": "app/refunds.py"' in error["recovery"]


def test_a_nested_problem_names_its_full_path(project) -> None:
    session = started(project)
    response = call(project, "research.calculate", {"session_id": session, "record": {
        "metric": "fee", "formula": "a - b", "unit": "USD", "inputs": [{"name": "a", "value": "5"}]}})
    assert not response["ok"] and "payload.record.inputs[0].unit: is required" in json.dumps(response["error"])


def test_a_refused_payload_is_counted_in_the_ledger(project) -> None:
    session = started(project)
    call(project, "research.finding.record", {"session_id": session, "claim": "x", "classification": "TRUE"})
    with StateStore(project.state_db, project.workspace_id) as store:
        rows = store.read().execute("SELECT payload FROM ledger WHERE event_type='RESEARCH_PAYLOAD_REFUSED'").fetchall()
    assert rows and json.loads(rows[-1][0])["operation"] == "research.finding.record"


def test_a_dry_run_checks_and_computes_but_records_nothing(project) -> None:
    session = started(project)
    record = {"metric": "Net refund", "formula": "amount - fee", "unit": "USD",
              "inputs": [{"name": "amount", "value": "10", "unit": "USD", "assumption": True, "rationale": "an example amount"},
                         {"name": "fee", "value": "2", "unit": "USD", "assumption": True, "rationale": "the fee in the code"}]}
    dry = call(project, "research.calculate", {"session_id": session, "record": record, "dry_run": True})
    assert dry["ok"] and dry["data"]["dry_run"] is True and dry["data"]["recorded"] is False
    assert dry["data"]["would_record"]["output"]["value"] in ("8", "8.0", "8.00")
    with StateStore(project.state_db, project.workspace_id) as store:
        assert store.read().execute("SELECT COUNT(*) FROM research_calculation").fetchone()[0] == 0
    real = call(project, "research.calculate", {"session_id": session, "record": record})
    assert real["ok"] and real["data"]["calculation_id"] == "CAL-001"  # the dry run used no ID


def test_dry_run_is_not_a_field_of_operations_that_do_not_offer_it(project) -> None:
    session = started(project)
    response = call(project, "research.generate", {"session_id": session, "sections": {}, "dry_run": True})
    assert not response["ok"] and "payload.dry_run: is not a field" in json.dumps(response["error"])


def _generated() -> str:
    import importlib.util

    spec = importlib.util.spec_from_file_location("build_research_schema", ROOT / "scripts" / "build_research_schema.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module.render()


def test_the_plugins_schema_file_matches_the_python_schemas() -> None:
    target = ROOT / "opencode" / "plugins" / "dridh-bridge" / "src" / "research-schema.ts"
    assert target.read_text(encoding="utf-8") == _generated(), "run: python scripts/build_research_schema.py"
