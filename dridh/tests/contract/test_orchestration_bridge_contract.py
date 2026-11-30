"""Bridge contract for lifecycle operations: caller authorisation, validation, lightweight imports and the closed
operation set (no generic workflow operations, nothing that records a decision)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import ALLOWED_OPERATIONS, handle_request
from tests.integration.test_cli import SOURCE_ROOT


def _request(operation: str, workspace: Path, payload: dict | None = None, caller: dict | None = None) -> str:
    body: dict = {
        "protocol_version": 1,
        "request_id": str(uuid.uuid4()),
        "workspace_root": str(workspace),
        "operation": operation,
        "payload": payload or {},
    }
    if caller is not None:
        body["caller"] = caller
    return json.dumps(body)


def _call(operation: str, workspace: Path, payload: dict | None = None, caller: dict | None = None) -> dict:
    return handle_request(_request(operation, workspace, payload, caller)).model_dump(mode="json")


COORDINATOR = {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_contract0001"}
CLI = {"source": "cli"}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    created = _call("workspace.init", root, caller=COORDINATOR)
    assert created["ok"] is True
    return root


def test_runtime_operations_do_not_import_orchestration(tmp_path: Path) -> None:
    code = (
        "import json, sys\n"
        "from dridh.common.protocol import handle_request\n"
        f"root = {str(tmp_path)!r}\n"
        "for op in ('runtime.ping', 'runtime.info'):\n"
        "    body = json.dumps({'protocol_version': 1, 'request_id': '3f0d6f1e-2f7a-4c39-9f31-2a8c2f6f2a01',"
        " 'workspace_root': root, 'operation': op, 'payload': {}})\n"
        "    assert handle_request(body).model_dump()['ok'] is True\n"
        "loaded = sorted(name for name in sys.modules if name.startswith(('dridh.orchestration', 'dridh.state', 'dridh.integrations')))\n"
        "print(json.dumps(loaded))\n"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(SOURCE_ROOT / "src")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30, env=env)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == []


@pytest.mark.parametrize(
    "caller",
    [
        None,
        {"source": "plugin", "agent": "build"},
        {"source": "plugin", "agent": "dridh/executor"},
        {"source": "plugin", "agent": "dridh/planner"},
        {"source": "plugin"},
        {"source": "cli"},
    ],
)
def test_lifecycle_operations_refuse_callers_other_than_the_coordinator(project: Path, caller: dict | None) -> None:
    response = _call("coordinator.status", project, {"feature": "anything"}, caller=caller)
    assert response["ok"] is False
    assert response["error"]["code"] in ("AUTHORIZATION_DENIED", "VALIDATION_FAILED")


def test_the_coordinator_reads_the_workspace_and_its_event_ledger(project: Path) -> None:
    response = _call("workspace.status", project, caller=COORDINATOR)
    assert response["ok"] is True
    assert response["data"]["ledger"]["ok"] is True


def test_caller_with_unknown_field_is_rejected(project: Path) -> None:
    response = _call("workspace.status", project, caller=dict(COORDINATOR, role="owner"))
    assert response["ok"] is False
    assert response["error"]["code"] == "VALIDATION_FAILED"


def test_no_generic_workflow_or_decision_operation_exists(project: Path) -> None:
    assert not [op for op in ALLOWED_OPERATIONS if op.startswith("workflow.")]
    decision_words = ("approve", "reject", "release", "signoff", "confirm", "waive", "set_state")
    assert not [op for op in ALLOWED_OPERATIONS if any(word in op for word in decision_words)]
    for operation in ("workflow.create", "workflow.execute", "workflow.approve", "planner.approve", "execution.release_lot"):
        response = _call(operation, project, caller=COORDINATOR)
        assert response["ok"] is False, operation
        assert response["error"]["code"] == "VALIDATION_FAILED", operation


def test_workspace_without_initialisation_is_refused(tmp_path: Path) -> None:
    bare = tmp_path / "bare"
    bare.mkdir()
    response = _call("workspace.status", bare, caller=COORDINATOR)
    assert response["ok"] is False
    assert response["error"]["code"] == "WORKSPACE_NOT_FOUND"
