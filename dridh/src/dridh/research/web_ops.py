"""Web research and comparison operations (RESEARCH.md §5.7, §7, §16.3), reached through ``dridh_research``."""

from __future__ import annotations

import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo


def _web_available(workspace: WorkspaceInfo) -> Any:
    from dridh.research.sessions import research_config, search_providers

    config = research_config(workspace)
    providers, why = search_providers(workspace)
    if not providers:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Web research is not available in this installation.",
                         recovery=(why or "Configure a search provider under research.search in dridh.yaml")
                         + ". Or research the codebase instead.")
    return config


def dispatch(connection: sqlite3.Connection, workspace: WorkspaceInfo, operation: str, session_id: str,
             payload: dict[str, Any], actor: str) -> dict[str, Any]:
    from dridh.research import comparison

    if operation == "research.comparison.define":
        return comparison.define(connection, session_id, dict(payload.get("comparison") or {}), actor)
    if operation == "research.comparison.map":
        return comparison.record_map(connection, session_id, [dict(c) for c in payload.get("cells") or []], actor)
    if operation == "research.comparison.score":
        return comparison.score(connection, session_id, actor)
    config = _web_available(workspace)
    if operation == "research.search":
        from dridh.research import search, searxng_local
        from dridh.research.sessions import search_providers

        # Dridh's own SearXNG is started here when it is not running (it stops by itself when idle)
        chosen = [searxng_local.resolve(p) for p in search_providers(workspace)[0]]
        return search.search(connection, session_id=session_id, query=str(payload.get("query", "")),
                             providers=chosen, fallback=config.search.fallback, actor=actor,
                             limit=int(payload.get("limit", 10)), filters=dict(payload.get("filters") or {}))
    if operation == "research.capture":
        from dridh.research import web_capture, web_evidence

        if payload.get("github"):
            return web_evidence.github_metadata(connection, workspace, session_id=session_id, repo=str(payload["github"]),
                                                actor=actor, token_env=config.web.github_token_env)
        limits = {"max_bytes": config.web.max_response_bytes, "timeout": config.web.timeout_seconds,
                  "max_redirects": config.web.max_redirects}
        return web_evidence.capture_page(connection, workspace, session_id=session_id, url=str(payload.get("url", "")),
                                         quotes=[str(q) for q in payload.get("excerpts") or []], actor=actor,
                                         discovery_id=payload.get("discovery_id"),
                                         proxy=web_capture.proxy_from_config(config), limits=limits)
    raise DridhError(ErrorCode.VALIDATION_FAILED, "Unknown web research operation.", details=(operation,))
