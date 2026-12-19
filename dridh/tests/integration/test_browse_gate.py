"""A person's condition "only start research if Browse is connected", checked against the bridge answer the Coordinator reads.

``research.capabilities`` is called exactly as the plugin calls it. The live list has the shape OpenCode returns
(``McpServer[]``) and is written where the server plugin writes it; its age comes from the heartbeat file the plugin touches
on every refresh. The conversation itself (a model reading coordinator.md) is not run here: what is checked is that the
answer the Coordinator gates on says "connected" only when Browse is connected now, and that the prompt gates on it."""

from __future__ import annotations

import json
import os
import time
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import mcp
from dridh.workspace.layout import init_workspace

ROOT = Path(__file__).resolve().parents[2]
CONFIG = {"mcp": {"browse": {"type": "local", "command": ["browse", "mcp"]}, "docs-search": {"type": "local", "command": ["docs-search-mcp"]}}}


def call(root: Path, operation: str, payload: dict | None = None) -> dict:
    request = {
        "protocol_version": 1,
        "request_id": str(uuid.uuid4()),
        "workspace_root": str(root),
        "operation": operation,
        "payload": payload or {},
        "caller": {"source": "plugin", "agent": "dridh/coordinator", "session_id": "ses_gate_0001"},
    }
    return handle_request(json.dumps(request)).model_dump()


@pytest.fixture()
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("DRIDH_SEARXNG", "off")
    root = tmp_path / "service"
    root.mkdir()
    (root / "opencode.json").write_text(json.dumps(CONFIG))
    init_workspace(root, mode="new")
    return root


def publish(root: Path, servers: list[dict], *, age: float = 0.0) -> None:
    """What the server plugin leaves behind: the list, and the heartbeat it touched ``age`` seconds ago."""
    folder = root / ".opencode" / "dridh"
    (folder / "mcp-live.json").write_text(json.dumps(servers))
    alive = folder / "mcp-live.alive"
    alive.write_text("1")
    moment = time.time() - age
    os.utime(alive, (moment, moment))


def browse(root: Path) -> dict:
    response = call(root, "research.capabilities")
    assert response["ok"], response
    return response["data"]["browse"]


@pytest.mark.parametrize("status", ["connected", "pending", "failed", "needs_auth", "disabled"])
def test_each_live_state_is_reported_and_only_connected_passes(project: Path, status: str) -> None:
    publish(project, [{"name": "browse", "status": {"status": status, **({"error": "no tab"} if status == "failed" else {})}}])
    result = browse(project)
    assert result["state"] == status and result["fresh"] is True
    assert result["connected"] is (status == "connected")
    assert (result["fix"] == "") is (status == "connected")  # every other state says what to do


def test_configured_is_not_connected_when_nothing_live_is_known(project: Path) -> None:
    result = browse(project)  # Browse is in opencode.json, but OpenCode's plugin has written nothing
    assert result["configured"] is True and result["state"] == "unknown" and result["connected"] is False and result["fresh"] is False
    assert any(s["name"] == "browse" for s in call(project, "research.capabilities")["data"]["mcp_servers"])


def test_a_stale_list_is_unknown_even_if_it_once_said_connected(project: Path) -> None:
    publish(project, [{"name": "browse", "status": {"status": "connected"}}], age=mcp.LIVE_FRESH_SECONDS + 30)
    result = browse(project)
    assert result["state"] == "unknown" and result["connected"] is False and result["fresh"] is False


def test_a_list_without_the_heartbeat_is_unknown(project: Path) -> None:
    publish(project, [{"name": "browse", "status": {"status": "connected"}}])
    (project / ".opencode" / "dridh" / "mcp-live.alive").unlink()
    assert browse(project)["connected"] is False


def test_a_fresh_list_that_omits_browse_is_pending(project: Path) -> None:
    publish(project, [{"name": "docs-search", "status": {"status": "connected"}}])
    result = browse(project)
    assert result["state"] == "pending" and result["connected"] is False


def test_another_server_connecting_never_passes_the_gate(project: Path) -> None:
    publish(project, [{"name": "browse", "status": {"status": "failed"}}, {"name": "docs-search", "status": {"status": "connected"}}])
    assert browse(project)["connected"] is False


def test_a_disabled_server_is_disabled_whatever_the_list_says(project: Path) -> None:
    (project / "opencode.json").write_text(json.dumps({"mcp": {"browse": {"type": "local", "command": ["browse", "mcp"], "enabled": False}}}))
    publish(project, [{"name": "browse", "status": {"status": "connected"}}])
    result = browse(project)
    assert result["state"] == "disabled" and result["connected"] is False


def test_no_browse_configured_is_not_connected(project: Path) -> None:
    (project / "opencode.json").write_text(json.dumps({"mcp": {"docs-search": {"type": "local", "command": ["docs-search-mcp"]}}}))
    publish(project, [{"name": "docs-search", "status": {"status": "connected"}}])
    result = browse(project)
    assert result["configured"] is False and result["connected"] is False


def test_the_coordinator_gates_on_the_live_answer() -> None:
    prompt = (ROOT / "opencode" / "agents" / "dridh" / "coordinator.md").read_text(encoding="utf-8")
    assert "browse.connected" in prompt and "stale" in prompt and "configured, not connected" in prompt
    assert set(mcp.BROWSE_STATES) == {"connected", "pending", "failed", "needs_auth", "disabled", "unknown"}
