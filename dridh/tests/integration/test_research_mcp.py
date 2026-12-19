"""MCP servers and the browser as research sources (RESEARCH-GAPS.md items 2 and 7): OpenCode's servers are reused;
the agreed brief names which ones a session uses; only tools that read run, enforced by Dridh; results become evidence
the Researcher quotes. Synthetic data only."""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import brief
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

OPENCODE_SESSION = "ses_researcher_0001"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode-config"))
    monkeypatch.setenv("DRIDH_RESEARCH_BRIEF", "wait")


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "shop"
    root.mkdir()
    (root / "opencode.json").write_text(json.dumps({"mcp": {
        "browse": {"type": "local", "command": ["browse", "mcp"]},
        "team notes": {"type": "remote", "url": "https://notes.example/mcp"},
        "tickets": {"type": "remote", "url": "https://tickets.example/mcp"}}}))
    subprocess.run(["git", "-C", str(root), "init", "-q"], check=True)
    info, _ = init_workspace(root, mode="new")
    with open(root / ".opencode" / "dridh" / "dridh.yaml", "a", encoding="utf-8") as handle:
        handle.write("research:\n  mcp:\n    read_only: [team notes.search]\n    deny: [browse.screenshot]\n")
    return info


def call(info, operation: str, payload: dict | None = None, *, agent: str = "dridh/researcher") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": {**(payload or {}), **({} if operation.startswith("hook.") else {"observation": {"state": "unset"}})},
               "caller": {"source": "plugin", "agent": agent, "session_id": OPENCODE_SESSION}}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


def check(info, tool: str) -> dict:
    return ok(call(info, "hook.mcp_check", {"agent": "dridh/researcher", "session_id": OPENCODE_SESSION, "tool": tool}))


@pytest.fixture
def agreed(project):
    session = ok(call(project, "research.start", {"question": "Which notes mention refunds?", "mode": "technology", "sources": ["provided"]}))["session_id"]
    ok(call(project, "research.brief", {"session_id": session, "brief": {
        "title": "Refund notes", "restated": "Find what the team notes say about refunds.", "questions": ["What do the notes say?"],
        "sources": [{"kind": "mcp", "name": "team notes", "why": "the team's notes"}, {"kind": "browser", "why": "pages behind the login"}],
        "deliverables": ["a summary"], "method": "Search the notes, read the pages."}}))
    return project, session


def test_capabilities_list_opencodes_mcp_servers_and_the_browser(project) -> None:
    servers = {s["name"]: s for s in ok(call(project, "research.capabilities"))["mcp_servers"]}
    assert set(servers) == {"browse", "team notes", "tickets"}
    assert servers["browse"]["browser"] and servers["team notes"]["tool_prefix"] == "team_notes_"


def test_nothing_runs_before_the_brief_is_agreed(agreed) -> None:
    project, _ = agreed
    verdict = check(project, "team_notes_search")
    assert verdict["allowed"] is False and "after the brief is agreed" in verdict["reason"]


def test_only_named_servers_and_only_tools_that_read(agreed) -> None:
    project, session = agreed
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, session, "AGREED", actor="human:test", source="TEST")
    assert check(project, "team_notes_search")["allowed"] is True  # named, and listed as read-only
    assert check(project, "browse_navigate")["allowed"] is True and check(project, "browse_snapshot")["allowed"] is True
    for tool, reason in (("team_notes_delete_note", "not known to only read"), ("browse_click", "not known to only read"),
                         ("browse_fill", "not known to only read"), ("browse_screenshot", "research.mcp.deny"),
                         ("tickets_search", "does not name the MCP server tickets"), ("unknown_tool", "no MCP server")):
        verdict = check(project, tool)
        assert verdict["allowed"] is False and reason in verdict["reason"], (tool, verdict)


def test_a_result_becomes_evidence_the_researcher_quotes_and_cites(agreed) -> None:
    project, session = agreed
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, session, "AGREED", actor="human:test", source="TEST")
    page = "Refunds over 100 need a second approval. Refunds are paid within 5 days."
    captured = ok(call(project, "hook.mcp_capture", {"agent": "dridh/researcher", "session_id": OPENCODE_SESSION,
                                                     "tool": "browse_snapshot", "arguments": {"tab": "t1"}, "output": page}))
    assert captured["captured"] and captured["type"] == "BROWSER"
    refused = call(project, "research.excerpt", {"session_id": session, "evidence_id": captured["evidence_id"],
                                                 "excerpts": ["Refunds are instant."]})
    assert not refused["ok"] and "word for word" in refused["error"]["message"]
    quoted = ok(call(project, "research.excerpt", {"session_id": session, "evidence_id": captured["evidence_id"],
                                                   "excerpts": ["Refunds over 100 need a second approval."]}))
    finding = ok(call(project, "research.finding.record", {"session_id": session, "claim": "Refunds over 100 need a second approval.",
                                                           "classification": "VERIFIED", "evidence": quoted["excerpts"], "question": "Q1"}))
    assert finding["finding_id"] == "F-001"
    with StateStore(project.state_db, project.workspace_id) as store:
        source = json.loads(store.read().execute("SELECT source_json FROM research_evidence_revision WHERE evidence_id=?",
                                                 (captured["evidence_id"],)).fetchone()[0])
    assert source["private"] is True and source["server"] == "browse"  # marked as the person's signed-in browser


def test_a_refused_tool_is_never_captured(agreed) -> None:
    project, session = agreed
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, session, "AGREED", actor="human:test", source="TEST")
    result = ok(call(project, "hook.mcp_capture", {"agent": "dridh/researcher", "session_id": OPENCODE_SESSION,
                                                   "tool": "tickets_search", "arguments": {}, "output": "a ticket"}))
    assert result == {"captured": False}


# ----------------------------------------------- Browse is one exact server; other browser-like servers are plain MCP servers

@pytest.fixture
def other_server(project):
    config = json.loads((project.root.parents[1] / "opencode.json").read_text())
    config["mcp"]["docs-search"] = {"type": "local", "command": ["docs-search-mcp"]}
    (project.root.parents[1] / "opencode.json").write_text(json.dumps(config))
    return project


def _agree(info, sources: list[dict], question: str = "What do the pages say about refunds?") -> str:
    session = ok(call(info, "research.start", {"question": question, "mode": "technology", "sources": ["provided"]}))["session_id"]
    ok(call(info, "research.brief", {"session_id": session, "brief": {
        "title": "Pages", "restated": "Read pages.", "questions": ["What do they say?"], "sources": sources,
        "deliverables": ["a summary"], "method": "Read."}}))
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        brief.decide(connection, session, "AGREED", actor="human:test", source="TEST")
    return session


def test_a_brief_with_source_browser_does_not_authorise_another_server(other_server) -> None:
    _agree(other_server, [{"kind": "browser", "why": "OpenCode Browse"}])
    assert check(other_server, "browse_navigate")["allowed"] is True  # Browse itself
    verdict = check(other_server, "docs-search_navigate")
    assert verdict["allowed"] is False and "does not name the MCP server docs-search" in verdict["reason"]


def test_a_another_servers_tool_needs_its_name_in_the_brief_and_a_read_only_listing(other_server) -> None:
    _agree(other_server, [{"kind": "browser", "why": "Browse"}, {"kind": "mcp", "name": "docs-search", "why": "named"}])
    # Named in the brief, but `navigate` is only known to read for Browse: a plain MCP server needs research.mcp.read_only.
    verdict = check(other_server, "docs-search_navigate")
    assert verdict["allowed"] is False and "not known to only read" in verdict["reason"]
    with open(other_server.root / "dridh.yaml", "a", encoding="utf-8") as handle:
        handle.write("\nresearch:\n  mcp:\n    read_only: [docs-search.navigate]\n")
    assert check(other_server, "docs-search_navigate")["allowed"] is True  # named and listed as read-only
    assert check(other_server, "docs-search_click")["allowed"] is False


def test_a_nested_block_is_not_a_server_named_servers(project) -> None:
    """A config with "mcp": {"servers": {...}} must not list a server called "servers": only entries with type,
    command or url are servers, and the rest is reported once."""
    from dridh.research import mcp

    config = project.project_root / "opencode.json"
    config.write_text(json.dumps({"mcp": {
        "servers": {"inner": {"type": "remote", "url": "https://inner.example/mcp"}},
        "browse": {"type": "local", "command": ["browse", "mcp"]}}}))
    notices: list[str] = []
    found = mcp.servers(project.project_root, notices)
    assert [server["name"] for server in found] == ["browse"]
    assert notices == ["not an MCP server entry: servers"]
    again: list[str] = []
    mcp.servers(project.project_root, again)
    assert again == ["not an MCP server entry: servers"]  # told once per read, never listed as a server
