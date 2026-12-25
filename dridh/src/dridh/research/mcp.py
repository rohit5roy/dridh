"""MCP servers and the browser as research sources (RESEARCH-GAPS.md items 2 and 7).

* Dridh reuses the MCP servers OpenCode has (``mcp.servers`` of the project's and the person's OpenCode config, and
  what OpenCode itself lists as connected); it
  never configures, starts or calls one itself. OpenCode Browse is an MCP server too (its tools are the browser).
* The Researcher chooses which servers a session uses, in the brief (sources of kind ``mcp`` with the server's name, or
  ``browser``). Agreeing the brief allows them for that session; a server not named there is refused.
* Read-only, enforced by Dridh: before every MCP call from the Researcher, the plugin asks ``check``. A tool runs only
  when it is known to read: OpenCode Browse's reading tools, or a tool the person listed in ``research.mcp.read_only``
  (``server.tool``). Everything else, and anything in ``research.mcp.deny``, is refused, whatever the model attempts.
  OpenCode does not give plugins a tool's MCP annotations, so a server's own read-only marks cannot be read here.
* Evidence: after the call, the plugin hands the exact result to ``capture``, which stores and hashes it as an evidence
  revision (``MCP``, or ``BROWSER`` for the browser, marked private because it is the person's signed-in browser). The
  Researcher then quotes from it with ``research.excerpt``; a finding cites those excerpts, never the conversation.
"""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

BUILTIN_TOOLS = frozenset({"dridh_research", "dridh_code", "read", "glob", "grep", "question"})
# OpenCode Browse's tools that only read (a new background tab, the page outline, scrolling, waiting, screenshots, the
# tab list, status). A few clicks and searches can be allowed by the brief (browser_actions.py); typing elsewhere,
# uploading, running scripts, dialogs and hand-offs are refused.
BROWSE_READ_ONLY = frozenset({"navigate", "snapshot", "screenshot", "scroll", "wait_for", "tabs", "status"})
MAX_CAPTURE_CHARS = 400_000


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.AUTHORIZATION_DENIED, recovery: str | None = None) -> DridhError:
    return DridhError(code, message, details=details, recovery=recovery)


def normalise(name: str) -> str:
    """OpenCode's tool name for a server: characters other than letters, digits, ``_`` and ``-`` become ``_``."""
    return re.sub(r"[^A-Za-z0-9_-]", "_", name)


def _jsonc(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    text = re.sub(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', lambda m: m.group(1) or "", text, flags=re.S)
    text = re.sub(r",(\s*[}\]])", r"\1", text)
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


BROWSE_PACKAGES = ("@opencode/browse",)  # npm package of OpenCode Browse (opencode.ai/product/browse); its CLI is `browse`
BROWSE_NAME = "browse"


def is_browse(name: str, entry: dict[str, Any]) -> bool:
    """Whether this MCP server is OpenCode Browse (the OpenCode team's own): one called exactly ``browse``, or one whose command
    runs the ``browse`` program or the @opencode/browse package, or whose address is opencode.ai/browse. Only Browse decides the
    Browse status; any other server, whatever its name contains, is a plain MCP server."""
    if name.lower() == BROWSE_NAME:
        return True
    command = entry.get("command")
    parts = [str(part) for part in command] if isinstance(command, list) else ([command] if isinstance(command, str) else [])
    for part in parts:
        base = re.split(r"[\\/]", part)[-1].lower()
        if base in (BROWSE_NAME, f"{BROWSE_NAME}.exe") or any(package in part for package in BROWSE_PACKAGES):
            return True
    return "opencode.ai/browse" in str(entry.get("url", ""))


def live_states(raw: Any) -> dict[str, dict[str, str]]:
    """OpenCode's live MCP status (``McpServer[]``: ``{name, status: {status, error?}}``) as ``{name: {state, error}}``.
    ``state`` is connected, pending, disabled, failed or needs_auth. Anything else in the input is ignored."""
    out: dict[str, dict[str, str]] = {}
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("name"), str):
            continue
        status = item.get("status")
        state = status.get("status") if isinstance(status, dict) else status
        error = status.get("error") if isinstance(status, dict) else item.get("error")
        if state in ("connected", "pending", "disabled", "failed", "needs_auth"):
            out[item["name"]] = {"state": state, "error": str(error or "")[:300]}
    return out


LIVE_FILE = ".opencode/dridh/mcp-live.json"
LIVE_ALIVE_FILE = ".opencode/dridh/mcp-live.alive"
LIVE_FRESH_SECONDS = 45.0  # the server plugin refreshes every 10 s; a file older than this is not a statement about now
BROWSE_STATES = ("connected", "pending", "failed", "needs_auth", "disabled", "unknown")


def live_snapshot(project_root: Path, now: float | None = None) -> tuple[list[Any] | None, float | None]:
    """OpenCode's live MCP list as the server plugin last wrote it, and how many seconds ago it was confirmed (None: never).

    The plugin touches ``mcp-live.alive`` on every refresh, even when nothing changed, so the age says whether the list
    still describes the present."""
    import json
    import time

    try:
        raw = json.loads((project_root / LIVE_FILE).read_text(encoding="utf-8"))
        seen = (project_root / LIVE_ALIVE_FILE).stat().st_mtime
    except (OSError, ValueError):
        return None, None
    return (raw if isinstance(raw, list) else None), max(0.0, (time.time() if now is None else now) - seen)


def browse_capability(project_root: Path, now: float | None = None) -> dict[str, Any]:
    """Whether OpenCode Browse is connected *now*, for a person's "only if Browse is connected" condition.

    ``connected`` is true only for a fresh live list that says so. Configured is not connected; a missing or stale list is
    ``unknown``, which fails a connected-only condition. Only OpenCode's own Browse counts (see :func:`is_browse`)."""
    listed = servers(project_root)
    names = [s["name"] for s in listed if s.get("browser")]
    raw, age = live_snapshot(project_root, now)
    live = live_states(raw)
    for name in live:
        if name not in names and name.lower() == BROWSE_NAME:
            names.append(name)
    fresh = raw is not None and age is not None and age <= LIVE_FRESH_SECONDS
    result: dict[str, Any] = {"configured": bool(names), "name": names[0] if names else None, "state": "unknown", "connected": False,
                              "error": "", "fresh": fresh, "age_seconds": None if age is None else round(age, 1)}
    if not names:
        result["fix"] = "OpenCode Browse is not configured in OpenCode; the Researcher still reads public pages itself."
        return result
    entry = live.get(names[0])
    configured = next((s for s in listed if s["name"] == names[0]), None)
    if configured is not None and not configured.get("enabled"):
        result["state"] = "disabled"
    elif fresh and entry:
        result["state"] = entry["state"]
        result["error"] = entry["error"]
    elif fresh:
        result["state"] = "pending"  # a fresh list that does not mention it yet: OpenCode has not connected it
    result["connected"] = result["state"] == "connected" and fresh
    result["fix"] = {
        "connected": "",
        "pending": "OpenCode is still connecting Browse: wait a moment and check again.",
        "failed": "Browse failed to connect: open OpenCode's MCP list, fix or reconnect Browse, then check again.",
        "needs_auth": "Browse needs sign-in: sign in from OpenCode's MCP list, then check again.",
        "disabled": "Browse is disabled in OpenCode: enable it, then check again.",
        "unknown": "OpenCode has not reported Browse's state recently (is OpenCode running with the Dridh plugin?): check again shortly.",
    }[result["state"]]
    return result


def servers(project_root: Path, notices: list[str] | None = None) -> list[dict[str, Any]]:
    """The MCP servers OpenCode has for this project: the person's config, then the project's (which wins by name).

    OpenCode 2 keeps them under ``mcp.servers`` (``opencode mcp add`` and Browse's own installer write them there); a config
    from before names them directly under ``mcp``. Both are read. Only a real server entry counts: one with ``type``,
    ``command`` or ``url``; anything else is reported once in ``notices`` as "not an MCP server entry: <name>".

    A server OpenCode reports as connected now but that no file here names (another config file, a managed one) is one too:
    OpenCode is right about its own servers. What research may do with it is still decided by the brief and the read-only list."""
    from dridh.observability.models import _config_dir

    found: dict[str, dict[str, Any]] = {}
    told: set[str] = set()
    for directory, where in ((_config_dir(), "user"), (project_root, "project"), (project_root / ".opencode", "project")):
        for name in ("opencode.json", "opencode.jsonc"):
            config = _jsonc(Path(directory) / name)
            section = config.get("mcp")
            section = section if isinstance(section, dict) else {}
            inner = section.get("servers")
            nested = isinstance(inner, dict) and not any(isinstance(inner.get(key), str | list) for key in ("type", "command", "url"))
            entries = {**{k: v for k, v in section.items() if not (nested and k == "servers")}, **(inner if nested else {})}
            for server, entry in entries.items():
                if not isinstance(entry, dict):
                    continue
                if not any(key in entry for key in ("type", "command", "url")):
                    if notices is not None and server not in told:
                        told.add(server)
                        notices.append(f"not an MCP server entry: {server}")
                    continue
                found[server] = {"name": server, "tool_prefix": normalise(server) + "_", "where": where,
                                 "type": entry.get("type", "local" if entry.get("command") else "remote"),
                                 "enabled": not entry.get("disabled", False) and entry.get("enabled", True) is not False,
                                 "browser": is_browse(server, entry)}
    raw, age = live_snapshot(project_root)
    if age is not None and age <= LIVE_FRESH_SECONDS:
        for server, live in live_states(raw).items():
            if server not in found and live["state"] == "connected":
                found[server] = {"name": server, "tool_prefix": normalise(server) + "_", "where": "opencode", "type": "unknown",
                                 "enabled": True, "browser": is_browse(server, {})}
    return sorted(found.values(), key=lambda s: s["name"])


def _settings(workspace: WorkspaceInfo) -> tuple[set[str], set[str], bool, bool]:
    try:
        from dridh.research.sessions import research_config

        config = research_config(workspace).mcp
        return set(config.read_only), set(config.deny), config.enabled, config.accept_cookies
    except Exception:  # noqa: BLE001 - unreadable settings: nothing extra is allowed
        return set(), set(), True, False


def _session_for(connection: sqlite3.Connection, opencode_session: str) -> str | None:
    row = connection.execute("SELECT session_id FROM research_binding WHERE opencode_session_id=? ORDER BY id DESC LIMIT 1",
                             (opencode_session,)).fetchone()
    return None if row is None else row[0]


def _split(tool: str, known: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, str]:
    """The server a tool belongs to (the longest matching prefix) and the tool's own name."""
    for server in sorted(known, key=lambda s: -len(s["tool_prefix"])):
        if tool.startswith(server["tool_prefix"]):
            return server, tool[len(server["tool_prefix"]):]
    return None, tool


def check(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, opencode_session: str, tool: str,
          arguments: Any = None, about_to_run: bool = False) -> dict[str, Any]:
    """Before an MCP call from the Researcher: allowed only for a server the agreed brief names, and a read-only tool; in the
    browser also the few page actions the brief may allow (browser_actions.py), judged by what is really pressed.
    ``about_to_run``: the call follows, so what it does to the page's outline is noted (not when its result is captured)."""
    from dridh.research import brief as briefs
    from dridh.research import browser_actions, sessions

    if tool in BUILTIN_TOOLS:
        return {"allowed": True, "builtin": True}
    read_only, deny, enabled, accept_cookies = _settings(workspace)
    if not enabled:
        raise _error("MCP servers are switched off for research in this project (research.mcp.enabled: false).", tool)
    session_id = _session_for(connection, opencode_session)
    if session_id is None:
        raise _error("This tool is not a research tool, and no research session is bound to this conversation.", tool,
                     recovery="Read your session first: research.status with its session_id. Then try again.")
    row = sessions.get(connection, session_id)
    if row["state"] != "OPEN":
        raise _error("MCP tools are used only while the research is open (after the brief is agreed).", f"{session_id} is {row['state']}")
    known = servers(workspace.project_root)
    server, name = _split(tool, known)
    if server is None:
        raise _error("This tool belongs to no MCP server OpenCode has for this project, so research cannot use it.", tool,
                     f"OpenCode's servers here: {', '.join(s['name'] for s in known) or 'none'}",
                     recovery="Use dridh_research, dridh_code, read, glob or grep.")
    brief = briefs.current(connection, session_id) or {}
    named = {s.get("name") for s in brief.get("sources") or [] if s.get("kind") == "mcp"}
    browser_allowed = any(s.get("kind") == "browser" for s in brief.get("sources") or [])
    if not (server["name"] in named or (server["browser"] and browser_allowed)):
        raise _error(f"The agreed brief does not name the MCP server {server['name']}.", tool,
                     recovery=f"Propose a brief revision that adds it (sources: [{{kind: \"{'browser' if server['browser'] else 'mcp'}\", "
                              f"name: \"{server['name']}\", why: ...}}]).")
    full = f"{server['name']}.{name}"
    if full in deny:
        raise _error(f"{full} is refused for research in this project (research.mcp.deny).", tool)
    given = arguments if isinstance(arguments, dict) else {}
    acts = server["browser"] and name in browser_actions.ACTIONS and full not in read_only
    if acts and not any(s.get("kind") == "browser" and s.get("page_actions") is True for s in brief.get("sources") or []):
        raise _error(f"The agreed brief does not allow actions on a page ({full}).", tool,
                     recovery="A link: take the snapshot with mode \"aria\", which gives its address (/url), and navigate to that. To "
                              f"{browser_actions.MAY}, propose a brief revision whose browser source has page_actions: true.")
    if acts and about_to_run:
        browser_actions.verify(connection, workspace, session_id, opencode_session, name, given, accept_cookies=accept_cookies)
    if server["browser"] and about_to_run:
        browser_actions.before(connection, session_id, opencode_session, name, given)
    if not (acts or (server["browser"] and name in BROWSE_READ_ONLY) or full in read_only):
        raise _error(f"{full} is not known to only read, so research cannot run it.", tool,
                     recovery="Research uses read-only tools only. The person can list a tool that only reads in "
                              "research.mcp.read_only (server.tool) in dridh.yaml.")
    return {"allowed": True, "session_id": session_id, "server": server["name"], "tool": name, "browser": server["browser"], "acts": acts}


def capture(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, opencode_session: str, tool: str,
            arguments: Any, output: str, actor: str) -> dict[str, Any] | None:
    """After an allowed MCP call: the exact result becomes an evidence revision (no excerpts yet). None for a call that
    is not a research MCP call."""
    from dridh.research.evidence import _next_evidence_id, _sha256, get, write_blob

    try:
        allowed = check(connection, workspace, opencode_session=opencode_session, tool=tool)
    except DridhError:
        return None
    if allowed.get("builtin") or allowed["acts"] or not str(output or "").strip():
        return None  # what was pressed or searched is in the session's record; the page it led to is captured by the next snapshot
    text = str(output)[:MAX_CAPTURE_CHARS]
    kind = "BROWSER" if allowed["browser"] else "MCP"
    args = arguments if isinstance(arguments, dict) else {}
    source = {"server": allowed["server"], "tool": allowed["tool"], "arguments": json.loads(canonical_json(args))}
    if kind == "BROWSER":
        source.update({"private": True, "browser": "the person's signed-in browser (OpenCode Browse)",
                       "url": args.get("url") if isinstance(args.get("url"), str) else None})
    digest = _sha256(text)
    source_key = f"{kind}:{allowed['server']}:{allowed['tool']}:{_sha256(canonical_json(args))[:16]}"
    existing = connection.execute("SELECT id FROM research_evidence WHERE source_key=?", (source_key,)).fetchone()
    if existing is not None:
        latest = get(connection, workspace, existing["id"], verify=False)
        if latest["content_sha256"] == digest:
            _outlined(connection, allowed, opencode_session, args, digest)
            return {**latest, "unchanged": True}
        evidence_id, revision = existing["id"], latest["revision"] + 1
    else:
        evidence_id, number = _next_evidence_id(connection)
        revision = 1
        connection.execute("INSERT INTO research_evidence (id, workspace_id, number, type, source_key, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                           (evidence_id, workspace.workspace_id, number, kind, source_key, utc_now()))
    write_blob(workspace, text)
    _outlined(connection, allowed, opencode_session, args, digest)
    connection.execute("INSERT INTO research_evidence_revision (evidence_id, revision, type, session_id, source_json, content_sha256, "
                       "byte_size, uncommitted, captured_by, captured_at) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                       (evidence_id, revision, kind, allowed["session_id"], canonical_json(source), digest,
                        len(text.encode("utf-8")), actor, utc_now()))
    append_ledger(connection, "RESEARCH_EVIDENCE_CAPTURED", actor, {"evidence_id": evidence_id, "revision": revision,
                                                                     "session_id": allowed["session_id"], "content_sha256": digest,
                                                                     "source": {"kind": kind, "server": allowed["server"], "tool": allowed["tool"]}})
    return get(connection, workspace, evidence_id, revision, verify=False)


def _outlined(connection: sqlite3.Connection, allowed: dict[str, Any], chat: str, args: dict[str, Any], digest: str) -> None:
    if allowed["browser"] and allowed["tool"] == "snapshot":
        from dridh.research import browser_actions

        browser_actions.outlined(connection, allowed["session_id"], chat, args, digest)


def add_excerpts(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, evidence_id: str,
                 excerpts: list[str], actor: str) -> dict[str, Any]:
    """``research.excerpt``: quote sentences from an MCP or browser capture, each word for word, so findings can cite them."""
    from dridh.research.evidence import _require_open_session, _sha256, get, read_blob

    _require_open_session(connection, session_id)
    base = evidence_id.split("@")[0].split(".")[0]
    record = get(connection, workspace, base, verify=True)
    if record["type"] not in ("MCP", "BROWSER"):
        raise _error("Excerpts are added this way only to MCP and browser captures; code and pages are quoted when captured.",
                     base, code=ErrorCode.VALIDATION_FAILED)
    text = read_blob(workspace, record["content_sha256"])
    start = len(record["excerpts"])
    added = []
    for offset, quote in enumerate([q.strip() for q in excerpts if q and q.strip()], start=1):
        if quote not in text:
            raise _error("An excerpt must appear in the capture word for word.", quote[:120], code=ErrorCode.VALIDATION_FAILED)
        ordinal = start + offset
        connection.execute("INSERT INTO research_excerpt (id, evidence_id, revision, ordinal, locator_json, text, sha256) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (f"{base}.{ordinal}", base, record["revision"], ordinal, canonical_json({"quote": ordinal}), quote, _sha256(quote)))
        added.append(f"{base}.{ordinal}")
    append_ledger(connection, "RESEARCH_EXCERPTS_ADDED", actor, {"evidence_id": base, "revision": record["revision"], "excerpts": added})
    return {"evidence_id": base, "revision": record["revision"], "excerpts": added}
