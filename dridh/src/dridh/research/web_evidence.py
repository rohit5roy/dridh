"""Web pages and GitHub facts as saved sources.

Reading a page (``read_page``, ``read_repository``) and saving it (``save``) are two steps: the first uses the network and is called with no
database open, so Investigators who work at the same time never wait for each other's page. What is saved is the page's text as Dridh itself
fetched it, with its address, date, author and publisher when the page states them. Who is behind the site is the business of trust.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import urllib.request
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence, trust
from dridh.research.web_capture import extract, fetch, normalise, proxy_from_config, registered_domain
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

_EARNS = re.compile(r"\b(affiliate (?:link|commission|program|partner)|(?:earn|receive) (?:a |an )?(?:small )?(?:affiliate )?commission|sponsored (?:post|content|article|partnership)|"
                    r"paid (?:partnership|promotion))", re.IGNORECASE)
IR_HOSTS = frozenset({"q4cdn.com", "sec.gov", "businesswire.com", "globenewswire.com", "prnewswire.com", "accesswire.com"})


@dataclass
class Page:
    key: str
    text: str
    source: dict[str, Any]
    site: list[dict[str, Any]] = field(default_factory=list)  # what outside services say about its site
    links: list[str] = field(default_factory=list)  # the sites it links to


def read_page(config: Any, url: str, *, look_up: bool, fetcher: Any = fetch) -> Page:
    """Fetch a public page through the safe capture service, and ask about its site when it is not known yet. No database."""
    proxy = proxy_from_config(config)
    fetched = fetcher(url, proxy=proxy, max_bytes=config.web.max_response_bytes, timeout=config.web.timeout_seconds, max_redirects=config.web.max_redirects)
    text, meta = extract(fetched)
    if not text.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The page has no readable text.", details=(url,),
                         recovery="It may need a browser: open it there when the plan has one, or look for another source.")
    domain = registered_domain(urlparse(fetched.final_url).hostname or "")
    earns = None if domain in IR_HOSTS else _EARNS.search(text)
    if earns and "pdf" in str(fetched.content_type or "").lower() and earns.group(0).lower() in ("affiliate program", "affiliate partner"):
        earns = None
    source = {"url": url, "final_url": fetched.final_url, "redirects": fetched.redirects, "registered_domain": domain,
              "publisher": meta.get("site"), "author": meta.get("author"), "title": meta.get("title"), "published": meta.get("published"), "retrieved_at": utc_now(),
              "content_type": fetched.content_type, "extractor": meta.get("extractor"), "via_proxy": fetched.via_proxy,
              **({"sponsored": " ".join(earns.group(0).split())} if earns else {})}
    return Page(f"WEB:{fetched.final_url}", text, source, trust.look_up(fetched.final_url, proxy=proxy) if look_up else [],
                trust.links_of(fetched.body.decode("utf-8", "replace"), fetched.final_url))



def read_repository(repo: str, token_env: str | None = None, transport: Any = None) -> Page:
    """Public facts about a GitHub repository (licence, last push, archived, stars), from GitHub itself."""
    name = re.sub(r"^https?://github\.com/", "", repo.strip()).strip("/").removesuffix(".git")
    if name.count("/") != 1 or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", name):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Name the repository as owner/name.", details=(repo,))
    url, headers = f"https://api.github.com/repos/{name}", {"Accept": "application/vnd.github+json", "User-Agent": "dridh-research"}
    token = os.environ.get(token_env) if token_env else None  # never a gh login or GITHUB_TOKEN unless configured
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        raw = (transport or (lambda r: urllib.request.urlopen(r, timeout=20).read(1_000_000)))(urllib.request.Request(url, headers=headers))  # noqa: S310
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "GitHub did not answer.", details=(type(exc).__name__,)) from None
    text = normalise("\n".join([
        f"repository: {data.get('full_name')}", f"description: {data.get('description') or ''}", f"licence: {(data.get('license') or {}).get('spdx_id') or 'none stated'}",
        f"stars: {data.get('stargazers_count')}", f"forks: {data.get('forks_count')}", f"open issues: {data.get('open_issues_count')}",
        f"archived: {data.get('archived')}", f"last push: {data.get('pushed_at')}", f"created: {data.get('created_at')}", f"homepage: {data.get('homepage') or ''}"]))
    source = {"url": f"https://github.com/{name}", "final_url": f"https://github.com/{name}", "redirects": [], "registered_domain": "github.com", "publisher": "GitHub",
              "title": f"{data.get('full_name')} on GitHub", "published": str(data.get("pushed_at") or "")[:10] or None, "retrieved_at": utc_now(),
              "content_type": "application/json", "extractor": "github", "via_proxy": False, "authenticated": bool(token)}
    return Page(f"GITHUB:{name.lower()}", text, source, links=trust.links_of(str(data.get("homepage") or ""), source["final_url"]))


def facts_for(source: dict[str, Any], text: str, links: list[str] | None = None) -> dict[str, Any]:
    """What later comparisons with other sources need: its site, and how it begins (to notice a copy)."""
    url = str(source.get("final_url") or source.get("url") or "")
    return {"repository": "", "path": url, "file_sha256": "", "blame_commits": [], "generated": False, "vendored": False, "origin": None, "defines": [], "mentions": [],
            "file_defines": [], "file_mentions": [], "is_test": False, "is_doc": False, "kind": "web", "site": trust.site_of(url), "start": text[:3000], "links": links or []}


def save(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, page: Page, actor: str, found_in: str | None = None) -> dict[str, Any]:
    """Keep a page that was read. The same page with the same text is the same source."""
    from dridh.research import relationships

    evidence.require_running(connection, session_id)
    if page.site:
        trust.learn(connection, trust.site_of(page.source["final_url"]), page.site)
    source = {**page.source, "discovery_id": found_in}
    digest = hashlib.sha256(page.text.encode()).hexdigest()
    existing = connection.execute("SELECT id FROM research_evidence WHERE source_key=?", (page.key,)).fetchone()
    if existing is not None:
        latest = evidence.get(connection, workspace, existing["id"], verify=False)
        if latest["content_sha256"] == digest and latest["session_id"] == session_id:
            return {**latest, "unchanged": True}
        evidence_id, revision = existing["id"], latest["revision"] + 1
    else:
        evidence_id, number = evidence._next_evidence_id(connection)
        revision = 1
        connection.execute("INSERT INTO research_evidence (id, workspace_id, number, type, source_key, created_at) VALUES (?, ?, ?, 'WEB', ?, ?)",
                           (evidence_id, workspace.workspace_id, number, page.key, utc_now()))
    evidence.write_blob(workspace, page.text)
    connection.execute("INSERT INTO research_evidence_revision (evidence_id, revision, type, session_id, source_json, content_sha256, byte_size, uncommitted, captured_by, "
                       "captured_at) VALUES (?, ?, 'WEB', ?, ?, ?, ?, 0, ?, ?)",
                       (evidence_id, revision, session_id, canonical_json(source), digest, len(page.text.encode()), actor, utc_now()))
    relationships.record(connection, evidence_id, revision, session_id, facts_for(source, page.text, page.links))
    append_ledger(connection, "RESEARCH_EVIDENCE_CAPTURED", actor, {"evidence_id": evidence_id, "revision": revision, "session_id": session_id,
                                                                     "content_sha256": digest, "source": source})
    return evidence.get(connection, workspace, evidence_id, revision, verify=False)
