"""Web search through the configured provider, recorded as a discovery record (RESEARCH.md §16.3).

* One interface, interchangeable providers: SearXNG (self-hosted, JSON API enabled), Brave Search API, Tavily, Exa.
* **No silent fallback.** A query can reveal commercially sensitive plans, so only the first provider ever receives it,
  unless ``research.search.fallback: true`` is set; a fallback used is recorded.
* Keys are never stored: only the name of the environment variable that holds one.
* A **discovery record** (query, provider, time, filters, the returned links, titles and snippets in order, fallback
  used) is untrusted discovery data. It helps choose what to capture and nothing else: it can never be evidence or be
  cited by a finding, and it appears in the dossier's method section so a reader can repeat the search.
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.config.dridh_yaml import ResearchSearchProviderConfig
from dridh.state.store import append_ledger, canonical_json, utc_now

MAX_RESULTS = 20
TIMEOUT_SECONDS = 20.0
DEFAULT_URLS = {"brave": "https://api.search.brave.com/res/v1/web/search", "tavily": "https://api.tavily.com/search",
                "exa": "https://api.exa.ai/search"}

Transport = Callable[[urllib.request.Request, float], bytes]


def _transport(request: urllib.request.Request, timeout: float) -> bytes:
    # The search service is the one the person configured; environment proxies apply as for any configured service.
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - https/http URL from dridh.yaml
        return response.read(2_000_000)


def _key(provider: ResearchSearchProviderConfig) -> str | None:
    if not provider.key_env:
        return None
    value = os.environ.get(provider.key_env)
    if not value:
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, f"The search key variable {provider.key_env} is not set.",
                         recovery=f"Set {provider.key_env} in the environment OpenCode starts from.")
    return value


def _request(provider: ResearchSearchProviderConfig, query: str, limit: int) -> urllib.request.Request:
    key = _key(provider)
    headers = {"Accept": "application/json", "User-Agent": "dridh-research"}
    if provider.kind == "searxng":
        if not provider.base_url:
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, "A SearXNG provider needs base_url.")
        url = provider.base_url.rstrip("/") + "/search?" + urllib.parse.urlencode({"q": query, "format": "json"})
        return urllib.request.Request(url, headers=headers)
    base = provider.base_url or DEFAULT_URLS[provider.kind]
    if provider.kind == "brave":
        return urllib.request.Request(base + "?" + urllib.parse.urlencode({"q": query, "count": limit}),
                                      headers={**headers, **({"X-Subscription-Token": key} if key else {})})
    body = {"query": query, "max_results": limit} if provider.kind == "tavily" else {"query": query, "numResults": limit}
    auth = ({"Authorization": f"Bearer {key}"} if provider.kind == "tavily" else {"x-api-key": key}) if key else {}
    return urllib.request.Request(base, data=json.dumps(body).encode(), method="POST",
                                  headers={**headers, "Content-Type": "application/json", **auth})


def _results(provider: ResearchSearchProviderConfig, data: dict[str, Any]) -> list[dict[str, str]]:
    if provider.kind == "searxng":
        items = data.get("results") or []
        rows = [(i.get("url"), i.get("title"), i.get("content")) for i in items]
    elif provider.kind == "brave":
        items = ((data.get("web") or {}).get("results")) or []
        rows = [(i.get("url"), i.get("title"), i.get("description")) for i in items]
    elif provider.kind == "tavily":
        items = data.get("results") or []
        rows = [(i.get("url"), i.get("title"), i.get("content")) for i in items]
    else:
        items = data.get("results") or []
        rows = [(i.get("url"), i.get("title"), i.get("text") or i.get("summary")) for i in items]
    return [{"rank": n, "url": str(u), "title": str(t or "")[:300], "snippet": str(s or "")[:600]}
            for n, (u, t, s) in enumerate(rows[:MAX_RESULTS], start=1) if isinstance(u, str) and u.startswith(("http://", "https://"))]


def search(connection: sqlite3.Connection, *, session_id: str, query: str, providers: list[ResearchSearchProviderConfig],
           fallback: bool, actor: str, limit: int = 10, filters: dict[str, Any] | None = None,
           transport: Transport = _transport) -> dict[str, Any]:
    """Run one query and record the discovery record. Only the first provider is asked unless fallback is on."""
    if not providers:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "No web search provider is configured.",
                         recovery="Add one under research.search.providers in dridh.yaml.")
    if not query.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A search needs a query.")
    tried: list[str] = []
    for index, provider in enumerate(providers if fallback else providers[:1]):
        tried.append(provider.name)
        try:
            raw = transport(_request(provider, query, max(1, min(limit, MAX_RESULTS))), TIMEOUT_SECONDS)
            results = _results(provider, json.loads(raw))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            if fallback and index + 1 < len(providers):
                continue
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, f"The search provider {provider.name} did not answer.",
                             details=(type(exc).__name__,),
                             recovery="Retry later." + ("" if fallback else " Dridh never asks another provider unless "
                                                                            "research.search.fallback is true.")) from None
        rows = connection.execute("SELECT id FROM research_discovery WHERE session_id=?", (session_id,)).fetchall()
        discovery_id = f"D-{max((int(r[0].split('-')[1]) for r in rows), default=0) + 1:03d}"
        record = {"discovery_id": discovery_id, "query": query, "provider": provider.name, "kind": provider.kind,
                  "filters": filters or {}, "results": results, "fallback_used": index > 0, "tried": tried,
                  "searched_at": utc_now(),
                  "note": "Discovery data, not evidence: capture a result with research.capture to rely on it."}
        connection.execute("INSERT INTO research_discovery (session_id, id, query, provider, filters_json, results_json, "
                           "fallback_used, searched_by, searched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                           (session_id, discovery_id, query, provider.name, canonical_json(filters or {}),
                            canonical_json(results), int(index > 0), actor, record["searched_at"]))
        append_ledger(connection, "RESEARCH_SEARCHED", actor, {"session_id": session_id, "discovery_id": discovery_id,
                                                                "provider": provider.name, "results": len(results)})
        return record
    raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "No search provider answered.", details=tuple(tried))


def discoveries(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [{"discovery_id": r["id"], "query": r["query"], "provider": r["provider"], "filters": json.loads(r["filters_json"]),
             "results": json.loads(r["results_json"]), "fallback_used": bool(r["fallback_used"]), "searched_at": r["searched_at"]}
            for r in connection.execute("SELECT * FROM research_discovery WHERE session_id=? ORDER BY id", (session_id,))]
