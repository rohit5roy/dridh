"""Web and GitHub evidence (RESEARCH.md §5.1, §5.4, §16.2).

A web capture records the URL, the final URL after redirects, the publisher's **registered domain**, the publisher's
**owner** when it can be established (and how) or ``unknown``, the publication date when stated, the retrieval time,
the content type, whether a proxy was used, the discovery record it came from, and the hash of the **normalised
captured text**, never of the live page. Excerpts are quotes that must appear verbatim in that text.

Ownership is established only from a recorded basis: the organisation named in a page's legal notice (recorded by a
person), a known ownership list bundled with Dridh, or the person's confirmation (``dridh research owner``).

GitHub metadata comes from the public REST API without credentials by default; a token is used only when
``research.web.github_token_env`` names one, and the evidence says so.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence
from dridh.research.web_capture import Fetched, ProxySettings, extract, fetch, normalise, registered_domain
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

OWNERSHIP_LIST = Path(__file__).with_name("ownership.json")


def bundled_owners() -> dict[str, str]:
    try:
        return {k.lower(): v for k, v in json.loads(OWNERSHIP_LIST.read_text(encoding="utf-8")).items()}
    except (OSError, ValueError):
        return {}


def owner_of(connection: sqlite3.Connection, domain: str) -> tuple[str | None, str | None]:
    """(owner, basis) for a registered domain: a recorded record wins over the bundled list; otherwise unknown."""
    row = connection.execute("SELECT owner, basis FROM research_owner WHERE domain=? ORDER BY id DESC LIMIT 1",
                             (domain.lower(),)).fetchone()
    if row is not None:
        return row["owner"], row["basis"]
    listed = bundled_owners().get(domain.lower())
    return (listed, "ownership_list") if listed else (None, None)


def record_owner(connection: sqlite3.Connection, domain: str, owner: str, basis: str, actor: str, detail: str = "") -> dict[str, Any]:
    if basis not in ("legal_notice", "person"):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "An owner is recorded from a legal notice or by a person.")
    domain = registered_domain(domain.strip().lower())
    connection.execute("INSERT INTO research_owner (domain, owner, basis, detail, recorded_by, recorded_at) VALUES "
                       "(?, ?, ?, ?, ?, ?)", (domain, owner.strip(), basis, detail, actor, utc_now()))
    return {"domain": domain, "owner": owner.strip(), "basis": basis}


def _quote_locators(text: str, quotes: list[str]) -> list[dict[str, Any]]:
    out = []
    for quote in quotes:
        wanted = normalise(quote).strip()
        if not wanted:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "An excerpt must contain text.")
        at = text.find(wanted)
        if at < 0:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "An excerpt is not in the captured text, word for word.",
                             details=(wanted[:200],))
        out.append({"locator": {"offset": at, "length": len(wanted)}, "text": wanted,
                    "sha256": hashlib.sha256(wanted.encode()).hexdigest()})
    return out


def _store(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, source_key: str,
           source: dict[str, Any], text: str, excerpts: list[dict[str, Any]], facts: dict[str, Any], actor: str) -> dict[str, Any]:
    from dridh.research import relationships

    existing = connection.execute("SELECT id FROM research_evidence WHERE source_key=?", (source_key,)).fetchone()
    digest = hashlib.sha256(text.encode()).hexdigest()
    if existing is not None:
        latest = evidence.get(connection, workspace, existing["id"], verify=False)
        if latest["content_sha256"] == digest and [e["sha256"] for e in latest["excerpts"]] == [e["sha256"] for e in excerpts]:
            return {**latest, "unchanged": True}
        evidence_id, revision = existing["id"], latest["revision"] + 1
    else:
        evidence_id, number = evidence._next_evidence_id(connection)
        revision = 1
        connection.execute("INSERT INTO research_evidence (id, workspace_id, number, type, source_key, created_at) "
                           "VALUES (?, ?, ?, 'WEB', ?, ?)", (evidence_id, workspace.workspace_id, number, source_key, utc_now()))
    evidence.write_blob(workspace, text)
    connection.execute(
        "INSERT INTO research_evidence_revision (evidence_id, revision, type, session_id, source_json, content_sha256, "
        "byte_size, uncommitted, captured_by, captured_at) VALUES (?, ?, 'WEB', ?, ?, ?, ?, 0, ?, ?)",
        (evidence_id, revision, session_id, canonical_json(source), digest, len(text.encode()), actor, utc_now()))
    for ordinal, excerpt in enumerate(excerpts, start=1):
        connection.execute("INSERT INTO research_excerpt (id, evidence_id, revision, ordinal, locator_json, text, sha256) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)", (f"{evidence_id}.{ordinal}", evidence_id, revision, ordinal,
                                                           canonical_json(excerpt["locator"]), excerpt["text"], excerpt["sha256"]))
    relationships.record(connection, evidence_id, revision, session_id, facts)
    append_ledger(connection, "RESEARCH_EVIDENCE_CAPTURED", actor, {"evidence_id": evidence_id, "revision": revision,
                                                                     "session_id": session_id, "content_sha256": digest,
                                                                     "source": source})
    return evidence.get(connection, workspace, evidence_id, revision, verify=False)


def _web_facts(source: dict[str, Any], excerpts: list[dict[str, Any]]) -> dict[str, Any]:
    return {"repository": "", "path": source["final_url"], "file_sha256": "", "blame_commits": [], "generated": False,
            "vendored": False, "origin": None, "defines": [], "mentions": [], "file_defines": [], "file_mentions": [],
            "is_test": False, "is_doc": False, "kind": "web", "domain": source["registered_domain"],
            "owner": source["owner"], "excerpts": [e["text"] for e in excerpts]}


def capture_page(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, url: str,
                 quotes: list[str], actor: str, discovery_id: str | None = None, fetcher=fetch,
                 proxy: ProxySettings | None = None, limits: dict[str, Any] | None = None) -> dict[str, Any]:
    """`research.capture`: fetch a public page through the safe capture service and store its normalised text."""
    evidence._require_open_session(connection, session_id)
    if discovery_id and connection.execute("SELECT 1 FROM research_discovery WHERE session_id=? AND id=?",
                                           (session_id, discovery_id)).fetchone() is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such discovery record in this session.", details=(discovery_id,))
    fetched: Fetched = fetcher(url, proxy=proxy, **(limits or {}))
    text, meta = extract(fetched)
    if not text.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The page has no readable text.", details=(url,))
    host = urlparse(fetched.final_url).hostname or ""
    domain = registered_domain(host)
    owner, basis = owner_of(connection, domain)
    source = {"url": url, "final_url": fetched.final_url, "redirects": fetched.redirects, "registered_domain": domain,
              "publisher": meta.get("site") or domain, "owner": owner or "unknown", "owner_basis": basis,
              "title": meta.get("title"), "published": meta.get("published"), "retrieved_at": utc_now(),
              "content_type": fetched.content_type, "extractor": meta.get("extractor"), "via_proxy": fetched.via_proxy,
              "discovery_id": discovery_id}
    excerpts = _quote_locators(text, quotes)
    return _store(connection, workspace, session_id=session_id, source_key=f"WEB:{fetched.final_url}", source=source,
                  text=text, excerpts=excerpts, facts=_web_facts(source, excerpts), actor=actor)


def github_metadata(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, repo: str, actor: str,
                    token_env: str | None = None, transport=None) -> dict[str, Any]:
    """Public facts about a GitHub repository (licence, stars, last push, archived), as WEB evidence."""
    evidence._require_open_session(connection, session_id)
    owner_name = repo.strip().removeprefix("https://github.com/").strip("/")
    if owner_name.count("/") != 1 or not all(part and part.replace("-", "").replace("_", "").replace(".", "").isalnum()
                                             for part in owner_name.split("/")):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Name the repository as owner/name.", details=(repo,))
    url = f"https://api.github.com/repos/{owner_name}"
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "dridh-research"}
    token = os.environ.get(token_env) if token_env else None  # never a gh login or GITHUB_TOKEN unless configured
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        raw = (transport or (lambda r: urllib.request.urlopen(r, timeout=20).read(1_000_000)))(request)  # noqa: S310
        data = json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "GitHub did not answer.", details=(type(exc).__name__,)) from None
    lines = [f"repository: {data.get('full_name')}", f"description: {data.get('description') or ''}",
             f"licence: {(data.get('license') or {}).get('spdx_id') or 'none stated'}",
             f"stars: {data.get('stargazers_count')}", f"forks: {data.get('forks_count')}",
             f"open issues: {data.get('open_issues_count')}", f"archived: {data.get('archived')}",
             f"last push: {data.get('pushed_at')}", f"created: {data.get('created_at')}",
             f"default branch: {data.get('default_branch')}", f"homepage: {data.get('homepage') or ''}"]
    text = normalise("\n".join(lines))
    source = {"url": url, "final_url": url, "redirects": [], "registered_domain": "github.com", "publisher": "GitHub API",
              "owner": str(owner_name.split("/")[0]), "owner_basis": "ownership_list", "title": data.get("full_name"),
              "published": None, "retrieved_at": utc_now(), "content_type": "application/json", "extractor": "github",
              "via_proxy": False, "discovery_id": None, "authenticated": bool(token)}
    excerpts = _quote_locators(text, [line for line in text.splitlines() if line.startswith(("licence:", "last push:", "archived:"))])
    return _store(connection, workspace, session_id=session_id, source_key=f"GITHUB:{owner_name.lower()}", source=source,
                  text=text, excerpts=excerpts, facts=_web_facts(source, excerpts), actor=actor)
