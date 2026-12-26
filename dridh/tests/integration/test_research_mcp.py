"""MCP servers and the browser as research sources: OpenCode's servers are reused;
the agreed brief names which ones a session uses; only tools that read run, enforced by Dridh; results become evidence
the Researcher quotes. Synthetic data only."""
from __future__ import annotations

import json
import subprocess
import uuid
from pathlib import Path

import pytest
from research_driver import AGENTS, CODE_PLAN, MODELS, Driver

from dridh.common.protocol import handle_request
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

OPENCODE_SESSION = "ses_investigator_0001"


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode-config"))
    monkeypatch.setenv("DRIDH_SITE_RANKS", "off")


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


def call(info, operation: str, payload: dict | None = None, *, agent: str = "dridh/investigator") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": payload or {},
               "caller": {"source": "plugin", "agent": agent, "session_id": OPENCODE_SESSION}}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


def check(info, tool: str) -> dict:
    return ok(call(info, "hook.mcp_check", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION, "tool": tool}))


def plan_for(info, sources: list[dict]) -> Driver:
    """A research whose plan names these sources and waits for the person."""
    def write(send, task):
        send("dossier")
        if any(source["kind"] == "browser" for source in sources):  # Dridh wants to see it work before a plan counts on it
            for hook, more in (("mcp_check", {}), ("mcp_capture", {"output": "a page"})):
                driver.hook(hook, task["agent"], task["chat"], tool="browse_snapshot", arguments={"tab": 1}, **more)
        send("plan", {**CODE_PLAN, "sources": sources})

    (info.root / "models-live.json").write_text(json.dumps(MODELS))
    driver = Driver(info, {**AGENTS, "plan": write})
    driver.start(parts={"decide": "if we fix it or replace it", "area": "our queue", "change": "fix it or replace it", "limits": "need to know"})
    driver.run()
    return driver


def looking(info, sources: list[dict]) -> str:
    """The research runs, and an Investigator works in the conversation OPENCODE_SESSION."""
    driver = plan_for(info, sources)
    driver.answer("start")
    task = driver.hook("research_next", "dridh/coordinator", owner="w")["start"][0]
    assert task["agent"] == "dridh/investigator"
    driver.hook("research_began", task["agent"], OPENCODE_SESSION, task=task["task"])
    return "RS-001"


NOTES = [{"kind": "mcp", "name": "team notes", "why": "the team's notes"}, {"kind": "browser", "why": "pages behind the login"}]


@pytest.fixture
def agreed(project):
    return project, looking(project, NOTES)


def test_capabilities_list_opencodes_mcp_servers_and_the_browser(project) -> None:
    servers = {s["name"]: s for s in ok(call(project, "research.capabilities", agent="dridh/researcher"))["mcp_servers"]}
    assert set(servers) == {"browse", "team notes", "tickets"}
    assert servers["browse"]["browser"]


def test_only_an_agent_dridh_started_may_use_one(project) -> None:
    plan_for(project, NOTES)
    verdict = check(project, "team_notes_search")
    assert verdict["allowed"] is False and "only an agent that Dridh started" in verdict["reason"]


def test_only_named_servers_and_only_tools_that_read(agreed) -> None:
    project, session = agreed
    assert check(project, "team_notes_search")["allowed"] is True  # named, and listed as read-only
    assert check(project, "browse_navigate")["allowed"] is True and check(project, "browse_snapshot")["allowed"] is True
    for tool, reason in (("team_notes_delete_note", "not known to only read"), ("browse_click", "does not allow actions on a page"),
                         ("browse_fill", "does not allow actions on a page"), ("browse_eval", "not known to only read"), ("browse_screenshot", "research.mcp.deny"),
                         ("tickets_search", "does not name the MCP server tickets"), ("unknown_tool", "no MCP server")):
        verdict = check(project, tool)
        assert verdict["allowed"] is False and reason in verdict["reason"], (tool, verdict)


def test_a_result_becomes_evidence_the_agent_quotes(agreed) -> None:
    project, session = agreed
    page = "Refunds over 100 need a second approval. Refunds are paid within 5 days."
    captured = ok(call(project, "hook.mcp_capture", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION,
                                                     "tool": "browse_snapshot", "arguments": {"tab": "t1"}, "output": page}))
    assert captured["captured"] and captured["type"] == "BROWSER"
    finding = {"claim": "Refunds over 100 need a second approval.", "proves": "Who may pay out", "about": "other", "classification": "VERIFIED"}
    refused = call(project, "research.finding", {**finding, "quotes": [{"source": captured["evidence_id"], "words": "Refunds are instant."}]})
    assert not refused["ok"] and "prove nothing" in refused["error"]["message"]
    kept = ok(call(project, "research.finding", {**finding, "quotes": [{"source": captured["evidence_id"], "words": "Refunds over 100 need a second approval."}]}))
    assert kept["finding"] == "Q1-F1"
    with StateStore(project.state_db, project.workspace_id) as store:
        source = json.loads(store.read().execute("SELECT source_json FROM research_evidence_revision WHERE evidence_id=?",
                                                 (captured["evidence_id"],)).fetchone()[0])
    assert source["browser"] == "OpenCode Browse" and source["server"] == "browse"


def test_a_refused_tool_is_never_captured(agreed) -> None:
    project, session = agreed
    result = ok(call(project, "hook.mcp_capture", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION,
                                                   "tool": "tickets_search", "arguments": {}, "output": "a ticket"}))
    assert result == {"captured": False}


# ----------------------------------------------- Browse is one exact server; other browser-like servers are plain MCP servers

@pytest.fixture
def other_server(project):
    config = json.loads((project.root.parents[1] / "opencode.json").read_text())
    config["mcp"]["docs-search"] = {"type": "local", "command": ["docs-search-mcp"]}
    (project.root.parents[1] / "opencode.json").write_text(json.dumps(config))
    return project


def test_a_plan_with_source_browser_does_not_authorise_another_server(other_server) -> None:
    looking(other_server, [{"kind": "browser", "why": "OpenCode Browse"}])
    assert check(other_server, "browse_navigate")["allowed"] is True  # Browse itself
    verdict = check(other_server, "docs-search_navigate")
    assert verdict["allowed"] is False and "does not name the MCP server docs-search" in verdict["reason"]


def test_another_servers_tool_needs_its_name_in_the_plan_and_a_read_only_listing(other_server) -> None:
    looking(other_server, [{"kind": "browser", "why": "Browse"}, {"kind": "mcp", "name": "docs-search", "why": "named"}])
    # Named in the plan, but `navigate` is only known to read for Browse: a plain MCP server needs research.mcp.read_only.
    verdict = check(other_server, "docs-search_navigate")
    assert verdict["allowed"] is False and "not known to only read" in verdict["reason"]
    with open(other_server.root / "dridh.yaml", "a", encoding="utf-8") as handle:
        handle.write("\nresearch:\n  mcp:\n    read_only: [docs-search.navigate]\n")
    assert check(other_server, "docs-search_navigate")["allowed"] is True  # named and listed as read-only
    assert check(other_server, "docs-search_click")["allowed"] is False


def test_servers_are_read_where_opencode_writes_them_and_where_it_used_to(project) -> None:
    """`opencode mcp add` and Browse's installer write "mcp": {"servers": {...}}; older configs have them directly under "mcp"."""
    from dridh.research import mcp

    config = project.project_root / "opencode.json"
    config.write_text(json.dumps({"mcp": {
        "servers": {"browse": {"type": "local", "command": ["browse", "mcp"]}, "off": {"type": "remote", "url": "https://off.example/mcp", "disabled": True}},
        "older": {"type": "remote", "url": "https://older.example/mcp"}, "timeout": {"startup": 1000}}}))
    notices: list[str] = []
    found = {server["name"]: server for server in mcp.servers(project.project_root, notices)}
    assert sorted(found) == ["browse", "off", "older"]
    assert found["browse"]["browser"] is True and found["browse"]["enabled"] is True and found["off"]["enabled"] is False
    assert notices == ["not an MCP server entry: timeout"]
    config.write_text(json.dumps({"mcp": {"servers": {"type": "remote", "url": "https://named-servers.example/mcp"}}}))
    assert [server["name"] for server in mcp.servers(project.project_root)] == ["servers"]  # an old entry that has this name


def test_browse_added_the_way_opencode_does_it_reads_pages_for_research(agreed) -> None:
    info, session = agreed
    (info.project_root / "opencode.json").write_text(json.dumps({"mcp": {"servers": {"browse": {"type": "local", "command": ["browse", "mcp"]}}}}))
    assert check(info, "browse_navigate")["allowed"] is True
    assert check(info, "browse_snapshot")["allowed"] is True
    for acts in ("browse_click", "browse_fill", "browse_eval", "browse_handoff", "browse_upload"):  # Browse's real tools that act
        assert check(info, acts)["allowed"] is False, acts


def test_a_server_opencode_reports_connected_counts_even_when_no_file_here_names_it(agreed) -> None:
    import os
    import time

    from dridh.research import mcp

    info, session = agreed
    (info.project_root / "opencode.json").write_text("{}")
    refused = check(info, "browse_navigate")
    assert refused["allowed"] is False and "no MCP server" in refused["reason"]
    folder = info.project_root / ".opencode" / "dridh"
    (folder / "mcp-live.json").write_text(json.dumps([{"name": "browse", "status": {"status": "connected"}}, {"name": "x", "status": {"status": "failed"}}]))
    (folder / "mcp-live.alive").write_text("1")
    assert [s["name"] for s in mcp.servers(info.project_root)] == ["browse"]
    assert check(info, "browse_navigate")["allowed"] is True
    assert check(info, "browse_click")["allowed"] is False
    old = time.time() - 600
    os.utime(folder / "mcp-live.alive", (old, old))
    assert mcp.servers(info.project_root) == []  # a stale list says nothing about now


def test_the_next_agents_conversation_may_open_the_browser_and_the_ended_one_no_more(agreed) -> None:
    info, _ = agreed
    driver = Driver(info, AGENTS)
    driver.hook("research_ended", "dridh/investigator", OPENCODE_SESSION, outcome="failed")
    assert check(info, "browse_navigate")["allowed"] is False


PAGE = ('- dialog "Cookies"\n  - p "We use cookies."\n  - button "Reject all" [ref=e1]\n  - button "Accept all" [ref=e2]\n- searchbox "Search reviews" [ref=e3]\n'
        '- textbox "Message" [ref=e4]\n- button "Load more" [ref=e6]\n- button "Delete account" [ref=e7]')


@pytest.fixture
def acting(project):
    """A plan that allows page actions, and what the plugin sends before and after a browser call."""
    session = looking(project, [{"kind": "browser", "why": "review pages", "page_actions": True}])

    def ask(tool: str, **arguments) -> dict:
        return ok(call(project, "hook.mcp_check", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION, "tool": f"browse_{tool}", "arguments": arguments}))

    def outline(tab: int = 5, text: str = PAGE) -> dict:
        assert ask("snapshot", tab=tab)["allowed"]
        return result("snapshot", text, tab=tab)

    def result(tool: str, text: str, **arguments) -> dict:
        return ok(call(project, "hook.mcp_capture", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION, "tool": f"browse_{tool}",
                                                     "arguments": arguments, "output": text}))
    return project, session, ask, outline, result


def test_a_page_is_expanded_searched_and_cleared_of_cookies_and_nothing_else(acting) -> None:
    project, session, ask, outline, result = acting
    assert "new snapshot" in ask("click", tab=5, ref="e6")["recovery"]  # no outline yet
    outline()
    for ref, why in (("e7", "Delete account"), ("e2", "Accept all"), ("e4", "Message"), ("e99", "no named control")):
        refused = ask("click", tab=5, ref=ref)
        assert refused["allowed"] is False and why in refused["reason"], refused
    assert ask("click", tab=6, ref="e6")["allowed"] is False  # another tab has no outline
    pressed = ask("click", tab=5, ref="e6")
    assert pressed["allowed"] is True
    assert result("click", '{"clicked": true}', tab=5, ref="e6")["captured"] is False  # an action is no evidence
    assert "may have changed" in ask("click", tab=5, ref="e6")["reason"]  # each action needs a fresh outline
    outline()  # the very same text again: it still counts as new
    assert ask("click", tab=5, ref="e1")["allowed"] is True
    outline()
    assert ask("fill", tab=5, ref="e4", value="hello")["allowed"] is False
    assert ask("fill", tab=5, ref="e3", value="a\nb")["allowed"] is False
    assert ask("fill", tab=5, ref="e3", value="delivery", submit=True)["allowed"] is True

    from dridh.research import view

    with StateStore(project.state_db, project.workspace_id) as store:
        said = [item["text"] for item in view._activity(store.read(), session)]
    assert 'Pressed button "Load more" on a page' in said and 'Searched on a page: "delivery"' in said
    assert not any("Browser page" in text for text in said)


def test_a_control_is_named_only_by_its_ref_and_other_tools_stay_refused(acting) -> None:
    _project, _session, ask, outline, _result = acting
    outline()
    for extra in ({"selector": "button"}, {"x": 1, "y": 2}, {"button": "right"}, {"force": True}, {"modifiers": ["Shift"]}):
        assert ask("click", tab=5, ref="e6", **extra)["allowed"] is False, extra
    assert ask("fill", tab=5, fields=[{"ref": "e4", "value": "x"}])["allowed"] is False
    for tool in ("type", "press", "eval", "upload", "handoff", "dialog", "select", "drag"):
        assert ask(tool, tab=5, ref="e6")["allowed"] is False, tool
    assert ask("click", tab=5, ref="e6")["allowed"] is True


def test_an_outline_from_before_the_tab_moved_on_never_counts(acting) -> None:
    _project, _session, ask, outline, result = acting
    outline()
    assert ask("navigate", tab=5, url="https://example.com/other")["allowed"] is True
    assert "may have changed" in ask("click", tab=5, ref="e6")["reason"]
    assert ask("snapshot", tab=5)["allowed"] is True  # asked for...
    assert ask("navigate", tab=5, url="https://example.com/third")["allowed"] is True  # ...and the tab moves on before it is back
    result("snapshot", PAGE, tab=5)
    assert "may have changed" in ask("click", tab=5, ref="e6")["reason"]


def test_the_form_the_person_starts_says_what_may_be_pressed(project) -> None:
    driver = plan_for(project, [{"kind": "browser", "why": "review pages", "page_actions": True}])
    assert "expand pages, close cookie notices and use search boxes" in driver.waiting()["detail"]


def test_a_plan_without_page_actions_allows_no_click(agreed) -> None:
    project, session = agreed
    refused = ok(call(project, "hook.mcp_check", {"agent": "dridh/investigator", "session_id": OPENCODE_SESSION, "tool": "browse_click", "arguments": {"tab": 5, "ref": "e6"}}))
    assert refused["allowed"] is False and "aria" in refused["recovery"]
