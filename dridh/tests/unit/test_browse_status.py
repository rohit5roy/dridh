"""The Browse row from OpenCode's live MCP status, and Browse identified exactly (not by a word in a server's name).

The live fixtures have the shape OpenCode returns (``McpServer[]``). Python never connects to an MCP server."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.research import mcp
from dridh.ui.state import status_view
from dridh.workspace.layout import init_workspace

CONNECTED = {"status": "connected"}
FAILED = {"status": "failed", "error": "Browse extension not reachable on port 9222"}
CONFIG = {"mcp": {"browse": {"type": "local", "command": ["browse", "mcp"]},
                  "docs-search": {"type": "local", "command": ["docs-search-mcp"]},
                  "docs": {"type": "remote", "url": "https://docs.example/mcp"}}}


@pytest.fixture()
def info(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("DRIDH_SEARXNG", "off")
    root = tmp_path / "service"
    root.mkdir()
    (root / "opencode.json").write_text(json.dumps(CONFIG))
    return init_workspace(root, mode="new")[0]


def row(info, live, item="browse") -> dict:
    return next(i for i in status_view(info, live)["items"] if i["id"] == item)


def test_browse_connected_and_another_server_failed(info) -> None:
    item = row(info, [{"name": "browse", "status": CONNECTED}, {"name": "docs-search", "status": FAILED}])
    assert (item["state"], item["word"]) == ("ok", "ok")
    details = {d["name"]: d for d in item["details"]}
    assert details["docs-search"]["state"] == "failed" and "9222" in details["docs-search"]["note"]
    assert "browse" not in details  # Browse is the row; the others are the details


def test_browse_failed_is_check_with_opencodes_error_and_the_fix(info) -> None:
    item = row(info, [{"name": "browse", "status": FAILED}, {"name": "docs-search", "status": CONNECTED}])
    assert item["state"] == "attention" and item["word"] == "check"
    assert "9222" in item["reason"] and "reconnect" in item["reason"]


def test_browse_needs_auth_is_check(info) -> None:
    item = row(info, [{"name": "browse", "status": {"status": "needs_auth", "error": "Sign in"}}])
    assert item["state"] == "attention" and "needs auth" in item["reason"]


def test_browse_configured_with_no_live_data_is_unknown(info) -> None:
    assert row(info, None)["state"] == "unknown"
    assert row(info, "not a list")["state"] == "unknown"


def test_browse_pending_is_unknown(info) -> None:
    item = row(info, [{"name": "browse", "status": {"status": "pending"}}])
    assert item["state"] == "unknown" and "still connecting" in item["reason"]


def test_browse_disabled_or_absent_is_off(info, tmp_path: Path) -> None:
    assert row(info, [{"name": "browse", "status": {"status": "disabled"}}])["state"] == "off"
    (info.project_root / "opencode.json").write_text(json.dumps({"mcp": {"docs": CONFIG["mcp"]["docs"]}}))
    assert row(info, [{"name": "docs", "status": CONNECTED}])["state"] == "off"


def test_only_another_server_failed_is_off_never_ok(info) -> None:
    (info.project_root / "opencode.json").write_text(json.dumps({"mcp": {"docs-search": CONFIG["mcp"]["docs-search"]}}))
    item = row(info, [{"name": "docs-search", "status": FAILED}])
    assert item["state"] == "off" and item["details"][0]["name"] == "docs-search"


def test_a_failure_in_another_server_never_changes_the_browse_row(info) -> None:
    ok = row(info, [{"name": "browse", "status": CONNECTED}])
    with_failure = row(info, [{"name": "browse", "status": CONNECTED}, {"name": "docs", "status": FAILED}])
    assert ok["state"] == with_failure["state"] == "ok"


@pytest.mark.parametrize(("name", "entry", "expected"), [
    ("browse", {"command": ["whatever"]}, True),
    ("my-browser", {"command": ["browse", "mcp"]}, True),
    ("my-browser", {"command": ["/usr/local/bin/browse.exe", "mcp"]}, True),
    ("my-browser", {"command": ["npx", "-y", "@opencode/browse"]}, True),
    ("my-browser", {"url": "https://opencode.ai/browse/mcp"}, True),
    ("docs-search", {"command": ["docs-search-mcp"]}, False),
    ("webbrowse-tools", {"command": ["webbrowse"]}, False),   # a word inside a name or a command is not Browse
    ("my-browser", {"url": "https://tools.example/mcp/browser"}, False),
])
def test_browse_is_identified_by_its_launch_not_a_word_in_its_name(name, entry, expected) -> None:
    assert mcp.is_browse(name, entry) is expected
