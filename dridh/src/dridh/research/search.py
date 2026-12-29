"""Web search through the configured provider, recorded as a discovery record.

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
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.config.dridh_yaml import ResearchSearchProviderConfig
from dridh.state.store import append_ledger, canonical_json, utc_now

MAX_RESULTS = 20
TIMEOUT_SECONDS = 20.0
ENGINE_COOLDOWN_SECONDS = 600.0  # refusing or unresponsive engines are skipped for 10 minutes
DEFAULT_URLS = {"brave": "https://api.search.brave.com/res/v1/web/search", "tavily": "https://api.tavily.com/search",
                "exa": "https://api.exa.ai/search"}

Transport = Callable[[urllib.request.Request, float], bytes]


def engine_name(entry: str) -> str:
    """The engine name from a SearXNG unresponsive entry such as ``google: CAPTCHA``."""
    return str(entry).split(":", 1)[0].strip().lower()


def load_cooldown(path: Path) -> dict[str, dict[str, float]]:
    """Read per-provider engine cooldown timestamps (epoch seconds); missing or corrupt files start empty."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_cooldown(path: Path, state: dict[str, dict[str, float]], *, now: float | None = None) -> None:
    """Persist non-expired engine cooldown timestamps atomically."""
    at = time.time() if now is None else now
    kept = {key: {eng: float(until) for eng, until in engines.items() if isinstance(until, int | float) and until > at}
            for key, engines in state.items() if isinstance(engines, dict)}
    kept = {key: engines for key, engines in kept.items() if engines}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(kept, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def cooling(state: dict[str, dict[str, float]], provider_key: str, *, now: float | None = None) -> set[str]:
    """Engines still cooling down for this provider at ``now``."""
    at = time.time() if now is None else now
    entries = state.get(provider_key)
    if not isinstance(entries, dict):
        return set()
    return {eng for eng, until in entries.items() if isinstance(until, int | float) and until > at}


def cool(state: dict[str, dict[str, float]], provider_key: str, unresponsive: list[str], *, now: float | None = None) -> None:
    """Leave out each refusing or unresponsive engine for ``ENGINE_COOLDOWN_SECONDS``."""
    if not unresponsive:
        return
    at = time.time() if now is None else now
    bucket = state.setdefault(provider_key, {})
    for entry in unresponsive:
        name = engine_name(entry)
        if name:
            bucket[name] = at + ENGINE_COOLDOWN_SECONDS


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


SEARXNG_FILTERS: dict[str, Any] = {"language": None, "categories": None, "pageno": None,
                                   "time_range": ("day", "month", "year"), "safesearch": ("0", "1", "2")}


def applied_filters(provider: ResearchSearchProviderConfig, filters: dict[str, Any] | None) -> dict[str, str]:
    """The filters this provider actually receives. Only SearXNG's documented parameters are sent; a filter a provider
    cannot take is not sent, and the discovery record says which were applied so a reader can repeat the search."""
    if provider.kind != "searxng":
        return {}
    sent: dict[str, str] = {}
    for key, value in (filters or {}).items():
        if key not in SEARXNG_FILTERS:
            continue
        text = ",".join(map(str, value)) if isinstance(value, list | tuple) else str(value)
        allowed = SEARXNG_FILTERS[key]
        if text and (allowed is None or text in allowed):
            sent[key] = text
    return sent


def _failure(provider: ResearchSearchProviderConfig, exc: BaseException) -> tuple[str, str]:
    """(what happened, what to do) for a provider that gave no results, from the real cause."""
    if isinstance(exc, urllib.error.HTTPError):
        code = exc.code
        if provider.kind == "searxng" and code == 403:
            return (f"{provider.name} refused the JSON search (HTTP 403): its JSON format is probably disabled.",
                    "In the SearXNG settings.yml, list json under search.formats (search: formats: [html, json]) and "
                    "restart it. If it is enabled, a proxy or bot filter in front of it refused the request.")
        if code == 429:
            return f"{provider.name} is rate-limiting searches (HTTP 429).", "Wait and retry, or search less often."
        if code in (401, 403):
            return f"{provider.name} refused the key (HTTP {code}).", "Check the key in the variable named by key_env."
        if code == 404 and provider.kind == "searxng":
            return (f"{provider.name} has no /search at that address (HTTP 404).",
                    "Set base_url to the SearXNG address itself, such as http://127.0.0.1:8080, without /search.")
        return f"{provider.name} answered HTTP {code}.", "Retry later, or check the provider's own status."
    if isinstance(exc, json.JSONDecodeError):
        return (f"{provider.name} answered, but not with JSON.",
                "Something else is served at that address (a proxy, a login page, or the HTML format). Check base_url"
                + (" and that SearXNG lists json under search.formats." if provider.kind == "searxng" else "."))
    if isinstance(exc, OSError):  # URLError is an OSError
        reason = getattr(exc, "reason", exc)
        return (f"{provider.name} could not be reached ({type(reason).__name__}).",
                "Check base_url and that the service is running. From inside a container use its service name, not localhost.")
    return f"{provider.name} answered in a form Dridh does not recognise ({exc}).", "Check the provider's address and version."


def _unresponsive(data: Any) -> list[str]:
    """SearXNG names the engines that did not answer; a search with several of them down is not a healthy one."""
    rows = data.get("unresponsive_engines") if isinstance(data, dict) else None
    named = []
    for row in rows or []:
        if isinstance(row, list | tuple) and row:
            named.append(f"{row[0]}: {row[1]}" if len(row) > 1 else str(row[0]))
        elif row:
            named.append(str(row))
    return sorted(set(named))[:20]


def _request(provider: ResearchSearchProviderConfig, query: str, limit: int,
             filters: dict[str, Any] | None = None, disabled_engines: set[str] | None = None) -> urllib.request.Request:
    key = _key(provider)
    headers = {"Accept": "application/json", "User-Agent": "dridh-research"}
    if provider.kind == "searxng":
        if not provider.base_url:
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, "A SearXNG provider needs base_url.")
        params = {"q": query, "format": "json", **applied_filters(provider, filters)}
        if disabled_engines:
            params["disabled_engines"] = ",".join(sorted(disabled_engines))
        url = provider.base_url.rstrip("/") + "/search?" + urllib.parse.urlencode(params)
        return urllib.request.Request(url, headers=headers)
    base = provider.base_url or DEFAULT_URLS[provider.kind]
    if provider.kind == "brave":
        return urllib.request.Request(base + "?" + urllib.parse.urlencode({"q": query, "count": limit}),
                                      headers={**headers, **({"X-Subscription-Token": key} if key else {})})
    body = {"query": query, "max_results": limit} if provider.kind == "tavily" else {"query": query, "numResults": limit}
    auth = ({"Authorization": f"Bearer {key}"} if provider.kind == "tavily" else {"x-api-key": key}) if key else {}
    return urllib.request.Request(base, data=json.dumps(body).encode(), method="POST",
                                  headers={**headers, "Content-Type": "application/json", **auth})


PROBE_QUERY = "open source software"  # a query any working web search answers; nothing about the project


def probe(provider: ResearchSearchProviderConfig, *, timeout: float = 5.0,
          transport: Any = None, query: str = PROBE_QUERY) -> dict[str, Any]:
    """One real search, for health checks: does the provider answer with results, and (SearXNG) from which engines?
    Nothing about the project is sent and nothing is recorded."""
    import time
    from collections import Counter

    began = time.monotonic()
    try:
        data = json.loads((transport or _transport)(_request(provider, query, 5), timeout))
        found = len(_results(provider, data))
        engines = Counter(e for item in (data.get("results") or []) if isinstance(item, dict)
                          for e in (item.get("engines") or [])) if provider.kind == "searxng" else Counter()
    except DridhError as exc:
        return {"ok": False, "detail": exc.message, "fix": exc.recovery or ""}
    except Exception as exc:  # noqa: BLE001 - every failure is explained, never raised
        what, fix = _failure(provider, exc)
        return {"ok": False, "detail": what, "fix": fix}
    seconds = time.monotonic() - began
    down = _unresponsive(data) if provider.kind == "searxng" else []
    if not found:
        return {"ok": False, "detail": f"{provider.name} answered but found nothing"
                + (f": every engine failed ({'; '.join(down)})" if down else ""), "down": down,
                "fix": "The search engines may be refusing this network: try again later, or add a Brave, Tavily or Exa "
                       "key under research.search.providers in dridh.yaml." if down else "Check its engines are enabled and reachable."}
    by = f" from {', '.join(engines)}" if engines else ""
    return {"ok": True, "detail": f"{provider.name} found {found} result{'' if found == 1 else 's'}{by} in {seconds:.1f} s"
            + (f" ({'; '.join(down)} did not answer)" if down else "") + ".", "fix": "", "results": found,
            "engines": dict(engines), "down": down}


def _results(provider: ResearchSearchProviderConfig, data: Any) -> list[dict[str, str]]:
    if not isinstance(data, dict):
        raise ValueError("the answer is not a JSON object")
    if provider.kind == "searxng":
        if not isinstance(data.get("results"), list):
            raise ValueError("a SearXNG answer has no results list")
        items = data["results"]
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


def run(providers: list[ResearchSearchProviderConfig], *, fallback: bool, query: str, limit: int = 10, filters: dict[str, Any] | None = None,
        disabled_engines: set[str] | None = None, transport: Transport = _transport) -> dict[str, Any]:
    """Ask the search service. No database: Investigators search at the same time. Only the first provider is asked unless fallback is on."""
    if not providers:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "No web search provider is configured.", recovery="Add one under research.search.providers in dridh.yaml.")
    if not query.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A search needs a query.")
    for index, provider in enumerate(providers if fallback else providers[:1]):
        try:
            data = json.loads(transport(_request(provider, query, max(1, min(limit, MAX_RESULTS)), filters, disabled_engines), TIMEOUT_SECONDS))
            results = _results(provider, data)
        except (OSError, ValueError) as exc:
            if fallback and index + 1 < len(providers):
                continue
            what, todo = _failure(provider, exc)
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, what, details=(type(exc).__name__,),
                             recovery=todo + ("" if fallback else " Dridh never asks another provider unless research.search.fallback is true.")) from None
        engines = _unresponsive(data) if provider.kind == "searxng" else []
        warning = ("Some search engines did not answer: " + "; ".join(engines)) if engines else ""
        if not results:
            warning = "No results came back for this query." + (" " + warning if warning else "")
        return {"query": query, "provider": provider.name, "filters": filters or {}, "results": results, "fallback_used": index > 0,
                "diagnostics": {"filters_applied": applied_filters(provider, filters), "engines_unresponsive": engines, "warning": warning}}
    raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "No search provider answered.")


def save(connection: sqlite3.Connection, session_id: str, found: dict[str, Any], actor: str) -> dict[str, Any]:
    """Keep a search with its results. They are places to look, not evidence."""
    rows = connection.execute("SELECT id FROM research_discovery WHERE session_id=?", (session_id,)).fetchall()
    discovery_id = f"D-{max((int(r[0].split('-')[1]) for r in rows), default=0) + 1:03d}"
    connection.execute("INSERT INTO research_discovery (session_id, id, query, provider, filters_json, results_json, fallback_used, searched_by, searched_at, "
                       "diagnostics_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, discovery_id, found["query"], found["provider"], canonical_json(found["filters"]), canonical_json(found["results"]),
                        int(found["fallback_used"]), actor, utc_now(), canonical_json(found["diagnostics"])))
    append_ledger(connection, "RESEARCH_SEARCHED", actor, {"session_id": session_id, "discovery_id": discovery_id, "provider": found["provider"],
                                                            "results": len(found["results"])})
    return {"discovery_id": discovery_id, **found}


def discoveries(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [{"discovery_id": r["id"], "query": r["query"], "provider": r["provider"], "filters": json.loads(r["filters_json"]),
             "results": json.loads(r["results_json"]), "fallback_used": bool(r["fallback_used"]), "searched_at": r["searched_at"],
             "diagnostics": json.loads(r["diagnostics_json"])}
            for r in connection.execute("SELECT * FROM research_discovery WHERE session_id=? ORDER BY id", (session_id,))]
