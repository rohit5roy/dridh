"""Can a source be trusted, for the kind of claim it is quoted for?

What counts as first-hand depends on the claim: the owner of a product is right about what it does and costs, not about how good it is. So a
source is judged together with what the finding is ``about``.

Dridh remembers each site in the project: who owns it, whether it is the official one, how old and how well known it is, and its record.
The record goes up when an independent source confirmed the site, and down when one proved it wrong; being opened again changes nothing.
How well known a site is never proves a claim and never rejects an official site.

``look_up`` asks outside services and is called with no database open; ``learn`` keeps what it found.
"""

from __future__ import annotations

import difflib
import functools
import json
import re
import sqlite3
import urllib.parse
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from dridh.research import ranks
from dridh.research.web_capture import registered_domain
from dridh.state.store import utc_now

HIGH, MEDIUM, LOW = "high", "medium", "low"
MARKS = {HIGH: "🟢", MEDIUM: "🟡", LOW: "🔴"}
ABOUT_WORDS = {"product": "what a product does or costs", "quality": "how good something is", "opinion": "what users think",
               "code": "what the code does", "rule": "a law or standard", "market": "a market figure", "other": "something else"}
ANYONE_WRITES = {"reddit.com", "quora.com", "stackoverflow.com", "stackexchange.com", "medium.com", "dev.to", "youtube.com", "x.com", "twitter.com",
                 "facebook.com", "linkedin.com", "hashnode.dev", "substack.com", "blogspot.com", "wordpress.com", "ycombinator.com", "tumblr.com"}
HOSTS_OTHERS = {"github.com", "gitlab.com", "bitbucket.org", "github.io", "gitlab.io", "readthedocs.io", "netlify.app", "vercel.app", "pages.dev",
                "blogspot.com", "wordpress.com", "medium.com", "substack.com", "notion.site", "sourceforge.net", "npmjs.com", "pypi.org"}
STANDARDS = {"iso.org", "ietf.org", "rfc-editor.org", "w3.org", "nist.gov", "iec.ch", "itu.int", "ecma-international.org", "unicode.org", "oasis-open.org"}
IR_HOSTS = {"q4cdn.com", "businesswire.com", "globenewswire.com", "prnewswire.com", "accesswire.com"}
_STATE = re.compile(r"(^|\.)(gov|gob|gouv|govt|mil|europa|admin)(\.[a-z]{2})?$|\.(gov|mil|int)$|(^|\.)europa\.eu$")
NEW_DAYS = 180
KEPT_DAYS = 30
Get = Callable[[str], Any]


# ------------------------------------------------------------------------------------------------- what is remembered


@functools.lru_cache(maxsize=4096)
def site_of(url: str) -> str:
    """Whose page it is: the registered domain, or on a host for others the part that is theirs (github.com/owner, name.github.io)."""
    parsed = urllib.parse.urlparse(url if "//" in url else f"//{url}")
    host = (parsed.hostname or "").lower().removeprefix("www.")
    domain = registered_domain(host)
    first = next((part for part in parsed.path.split("/") if part), "")
    if domain in ("github.com", "gitlab.com", "bitbucket.org") and first:
        return f"{domain}/{first.lower()}"
    if host == "raw.githubusercontent.com" and first:
        return f"github.com/{first.lower()}"
    if host == "api.github.com" and parsed.path.startswith("/repos/"):
        return f"github.com/{parsed.path.split('/')[2].lower()}"
    if domain == "q4cdn.com" and first:
        return f"{host}/{first}"
    if host != domain and domain in HOSTS_OTHERS:
        return host
    return host if host.endswith((".github.io", ".gitlab.io", ".readthedocs.io", ".netlify.app", ".vercel.app", ".pages.dev")) else domain


def links_of(raw: str, url: str) -> list[str]:
    """The other sites a page links to, as far as a script can read them from its text."""
    own = site_of(url)
    return list(dict.fromkeys(s for link in re.findall(r"https?://[^\s\"'`<>()\[\]\\]+", raw) if (s := site_of(link)) and s != own))[:300]


def facts(connection: sqlite3.Connection, site: str) -> dict[str, dict[str, Any]]:
    out = {}
    for row in connection.execute("SELECT * FROM research_site_fact WHERE domain=? ORDER BY id", (site,)):
        # the site's own legal page (or the person) says who owns it; what a directory says is a hint and never replaces that
        if row["fact"] == "owner" and row["basis"] == "directory" and out.get("owner", {}).get("basis") not in (None, "directory"):
            continue
        out[row["fact"]] = {"value": row["value"], "basis": row["basis"], "detail": row["detail"], "at": row["recorded_at"]}
    return out


def learn(connection: sqlite3.Connection, site: str, found: list[dict[str, Any]]) -> None:
    known = facts(connection, site)
    for item in found:
        old = known.get(item["fact"])
        if old and old["value"] == item["value"] and old["basis"] == item["basis"] and not _old(old["at"], KEPT_DAYS):
            continue
        connection.execute("INSERT INTO research_site_fact (domain, fact, value, basis, detail, recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                           (site, item["fact"], str(item["value"]), item["basis"], str(item.get("detail") or ""), utc_now()))


def _old(moment: str, days: int) -> bool:
    return datetime.now(UTC) - datetime.fromisoformat(moment.replace("Z", "+00:00")) > timedelta(days=days)


def to_look_up(connection: sqlite3.Connection, url: str) -> bool:
    """Whether the outside services were not asked about this site yet, or a month ago."""
    age = facts(connection, site_of(url)).get("age")
    return age is None or _old(age["at"], KEPT_DAYS)


def owner(connection: sqlite3.Connection, site: str) -> str | None:
    """Who is behind the site, when that is established: said on its own legal page, or by the person."""
    domain = registered_domain(urllib.parse.urlparse(f"//{site}").hostname or "")
    if domain in IR_HOSTS and "/" not in site:
        return None  # wire services carry press releases for many issuers; never cache one company as the host owner
    known = facts(connection, site).get("owner")
    if known and known["basis"] != "directory":
        return known["value"]
    if domain in IR_HOSTS:
        return None
    return site if "/" in site else None  # github.com/owner is its owner's


def judged(connection: sqlite3.Connection, site: str, change: int, why: str, subject: str) -> None:
    """Another, independent source confirmed (+1) or disproved (-1) a claim of this site. The same case counts once."""
    connection.execute("INSERT OR IGNORE INTO research_site_record (domain, change, why, subject, recorded_at) VALUES (?, ?, ?, ?, ?)",
                       (site, change, why, subject, utc_now()))


def record(connection: sqlite3.Connection, site: str) -> dict[str, int]:
    up, down = connection.execute("SELECT COALESCE(SUM(change=1), 0), COALESCE(SUM(change=-1), 0) FROM research_site_record WHERE domain=?", (site,)).fetchone()
    return {"confirmed": up, "wrong": down}


# --------------------------------------------------------------------------------------------- what outside services say


def _get(proxy: Any = None) -> Get:
    def ask(url: str) -> Any:
        from dridh.research.web_capture import fetch

        try:
            return json.loads(fetch(url, timeout=12.0, max_bytes=2_000_000, proxy=proxy).body)
        except Exception:  # noqa: BLE001 - a service that does not answer never stops research
            return None

    return ask


def look_up(url: str, get: Get | None = None, *, proxy: Any = None) -> list[dict[str, Any]]:
    """What is known about the site of this address: its age (RDAP), its rank (on this machine), whose it is (Wikidata). Only the
    site's name is sent. Whatever does not answer is said to be not known."""
    ask, site = get or _get(proxy), site_of(url)
    out: list[dict[str, Any]] = []
    domain = registered_domain(urllib.parse.urlparse(f"//{site}").hostname or "")
    place = ranks.rank(domain) if site == domain else None
    out.append({"fact": "rank", "value": place if place else ("not among the first million" if site == domain and ranks.known() else "not known"), "basis": "majestic"})
    registered = _registered(ask(f"https://rdap.org/domain/{domain}")) if site == domain else None
    out.append({"fact": "age", "value": registered or "not known", "basis": "rdap"})
    if site == domain and site not in ANYONE_WRITES:
        named = _wikidata(ask, _BY_SITE.format(sites=" ".join(f"<{s}://{w}{site}{e}>" for s in ("https", "http") for w in ("", "www.") for e in ("", "/"))))
        for item in named[:1]:
            out.append({"fact": "official", "value": item["name"], "basis": "wikidata"})
            if item.get("owner"):
                out.append({"fact": "owner", "value": item["owner"], "basis": "directory", "detail": "Wikidata; can be out of date"})
    return out


def official(name: str, package: str = "", get: Get | None = None, *, proxy: Any = None) -> list[dict[str, Any]]:
    """The official places of a product, by a second source: Wikidata, or the registry of its package (``npm/bullmq``)."""
    ask, out = get or _get(proxy), []
    if package and "/" in package:
        system, _, rest = package.partition("/")
        quoted = urllib.parse.quote(rest, safe="")
        versions = (ask(f"https://api.deps.dev/v3/systems/{urllib.parse.quote(system)}/packages/{quoted}") or {}).get("versions") or []
        latest = next((v for v in versions if v.get("isDefault")), versions[-1] if versions else None)
        if latest:
            number = urllib.parse.quote(str((latest.get("versionKey") or {}).get("version") or ""), safe="")
            for link in (ask(f"https://api.deps.dev/v3/systems/{urllib.parse.quote(system)}/packages/{quoted}/versions/{number}") or {}).get("links") or []:
                if link.get("label") in ("HOMEPAGE", "SOURCE_REPO", "DOCUMENTATION"):
                    out.append({"url": re.sub(r"^git\+|\.git$", "", str(link["url"])), "basis": f"{system} package registry", "name": name or rest})
    if name:
        safe = re.sub(r'["\\\n]', " ", name)
        for item in _wikidata(ask, _BY_NAME.format(name=safe)):
            out.append({"url": item["site"], "basis": "wikidata", "name": name, "owner": item.get("owner")})
    seen: set[str] = set()
    return [item for item in out if not (site_of(item["url"]) in seen or seen.add(site_of(item["url"])))]


_BY_SITE = ("SELECT ?itemLabel ?site ?ownerLabel WHERE {{ VALUES ?site {{ {sites} }} ?item wdt:P856 ?site. OPTIONAL {{ ?item p:P127 ?o. ?o ps:P127 ?owner. "
            "FILTER NOT EXISTS {{ ?o pq:P582 ?end }} }} SERVICE wikibase:label {{ bd:serviceParam wikibase:language \"en\". }} }} LIMIT 5")
_BY_NAME = ("SELECT ?itemLabel ?site ?ownerLabel WHERE {{ ?item rdfs:label \"{name}\"@en; wdt:P856 ?site. OPTIONAL {{ ?item p:P127 ?o. ?o ps:P127 ?owner. "
            "FILTER NOT EXISTS {{ ?o pq:P582 ?end }} }} SERVICE wikibase:label {{ bd:serviceParam wikibase:language \"en\". }} }} LIMIT 5")


def _wikidata(ask: Get, query: str) -> list[dict[str, Any]]:
    data = ask("https://query.wikidata.org/sparql?format=json&query=" + urllib.parse.quote(query))
    rows = ((data or {}).get("results") or {}).get("bindings") or [] if isinstance(data, dict) else []
    return [{"name": (r.get("itemLabel") or {}).get("value", ""), "site": (r.get("site") or {}).get("value", ""),
             "owner": (r.get("ownerLabel") or {}).get("value")} for r in rows if (r.get("site") or {}).get("value")]


def _registered(data: Any) -> str | None:
    events = data.get("events") or [] if isinstance(data, dict) else []
    return next((str(e.get("eventDate"))[:10] for e in events if e.get("eventAction") == "registration"), None)


# -------------------------------------------------------------------------------------------------------- the judgement


def repository_of(url: str) -> str:
    """owner/name of the code repository this page belongs to; empty for any other page."""
    parsed = urllib.parse.urlparse(url)
    host, parts = (parsed.hostname or "").lower().removeprefix("www."), [p for p in parsed.path.lower().split("/") if p]
    if host == "api.github.com":
        parts = parts[1:]
    elif host not in ("github.com", "gitlab.com", "bitbucket.org", "raw.githubusercontent.com"):
        return ""
    return "/".join(parts[:2]).removesuffix(".git") if len(parts) > 1 else ""


@functools.lru_cache(maxsize=4096)
def _words(text: str) -> tuple[str, ...]:
    return tuple(w for w in re.split(r"[^a-z0-9]+", text.casefold()) if w)


def named(name: str, text: str) -> int:
    """Where a text names a product, or -1. "RQ (Redis Queue)" is also called by either of its two names."""
    said, found = _words(text), []
    for called in [name.split("(")[0], *re.findall(r"\(([^)]+)\)", name)]:
        if (words := _words(called)) and all(w in said for w in words):
            found.append(min(said.index(w) for w in words))
    return min(found, default=-1)


def _carries(url: str, name: str) -> bool:
    """Whether an address has the product's name in its host, or first in its path."""
    parsed = urllib.parse.urlparse(url)
    place = f"{parsed.hostname or ''} {next((p for p in parsed.path.split('/') if p), '')}"
    words = _words(name.split("(")[0])
    return bool(words) and all(w in _words(place) or (len(w) >= 4 and w in "".join(_words(place))) for w in words)


def own_place(connection: sqlite3.Connection, session_id: str, url: str, claim: str | None = None) -> str:
    """Why this page is the own one of the product the claim is about, or empty. A product is right about itself only: the claim has to name
    it, before any other option. A site is not believed to be the product's because of its name alone: it is the page the option was
    recorded with and no new site, or the product's own page links to it."""
    options = [(r[0], r[1]) for r in connection.execute("SELECT name, url FROM research_candidate WHERE session_id=?", (session_id,)) if r[1]]
    if claim is not None:
        at = sorted((place, name, link) for name, link in options if (place := named(name, claim)) >= 0)
        options = [(name, link) for place, name, link in at if place == at[0][0]]
    site, repository = site_of(url), repository_of(url)
    parsed = urllib.parse.urlparse(url)
    for name, link in options:
        if repository and repository == repository_of(link):
            return f"{name}'s own code repository"
        if repository:
            continue
        if registered_domain(parsed.hostname or "") in ("pypi.org", "npmjs.com"):
            if _words(" ".join(parsed.path.split("/")[2:3])) == _words(name.split("(")[0]):
                return f"{name}'s own page in the package registry"
            continue
        known = facts(connection, site)
        if site == site_of(link) and site not in ANYONE_WRITES and any(w in "".join(_words(site)) for w in _words(name) if len(w) > 2):
            age = known.get("age", {}).get("value", "not known")
            if known.get("rank", {}).get("value", "").isdigit() or (age[:4].isdigit() and _older_than(age, NEW_DAYS)) or _linked(connection, session_id, site, None):
                return f"{name}'s own site"
        elif _carries(url, name) and _linked(connection, session_id, site, link):
            return f"{name}'s own documentation, named on its own page"
    if repository and claim is not None and not options and named(repository.split("/")[1], claim) >= 0:
        return f"the code repository of {repository}"
    return ""


def _linked(connection: sqlite3.Connection, session_id: str, site: str, by: str | None) -> bool:
    """Whether a saved page links to this site: the product's own page (``by``), or any page of another site."""
    from dridh.research import remembered

    return any(by is None or (repository_of(where) == repository_of(by) if repository_of(by) else site_of(where) == site_of(by))
               for where in remembered.state(connection).links.get((session_id, site), ()))


def judge(connection: sqlite3.Connection, source: dict[str, Any], about: str, own: str = "") -> dict[str, Any]:
    """How far a saved source can be trusted for a claim about this: ``level``, ``why`` in one line, whether it is ``first_hand``, and the
    ``site`` it counts as. ``own``: why it is the own page of the product the claim is about (``own_place``)."""
    kind = source["type"]
    if kind == "CODE":
        if about in ("code", "other") or about == "quality":
            return _said(HIGH, "our own code", True, "code")
        return _said(MEDIUM, "our own code, which says nothing about others", False, "code")
    body = source["source"]
    url = str(body.get("final_url") or body.get("url") or (body.get("arguments") or {}).get("url") or "")
    if not url:
        return _said(MEDIUM, f"a connected tool ({body.get('server') or 'unknown'})", False, f"tool:{body.get('server')}")
    site = site_of(url)
    known, kept = facts(connection, site), record(connection, site)
    domain = registered_domain(urllib.parse.urlparse(f"//{site}").hostname or "")
    is_official = "official" in known
    notes = []
    if own and about == "product":
        return _said(HIGH, own, True, site)
    if own and about in ("quality", "opinion"):
        return _said(LOW, f"{own}: its own advertising", False, site)
    if known.get("sponsored") or body.get("sponsored"):
        return _said(LOW, "it earns from the answer (sponsored or affiliate)", False, site)
    if kept["wrong"] > kept["confirmed"] and not (is_official and about == "product"):
        return _said(LOW, f"another source proved it wrong {kept['wrong']} time{'' if kept['wrong'] == 1 else 's'}", False, site)
    if _STATE.search(domain) or domain in STANDARDS:
        return _said(HIGH, "an official body", True, site)
    if domain in ANYONE_WRITES and site == domain:
        return _said(MEDIUM, "users' own words", False, site) if about == "opinion" else _said(LOW, "anyone can write there", False, site)
    if is_official:
        name, basis = known["official"]["value"], known["official"]["basis"]
        if about in ("quality", "opinion"):
            return _said(LOW, f"{name}'s own advertising", False, site)
        if about == "product":
            return _said(HIGH, f"official site of {name} ({basis})", True, site)
        notes.append(f"official site of {name}")
    fake = _lookalike(connection, site, known)
    if fake:
        return _said(LOW, f"looks like {fake}, but is another site", False, site)
    registered = known.get("age", {}).get("value", "not known")
    if registered[:4].isdigit() and not _older_than(registered, NEW_DAYS):
        return _said(LOW, f"a very new site (since {registered})", False, site)
    who = owner(connection, site)
    if who:
        notes.append(f"by {who}")
    elif domain in IR_HOSTS:
        notes.append("investor-relations filing host")
    else:
        notes.append("owner not established")
    place = known.get("rank", {}).get("value", "")
    if place.isdigit():
        notes.append(f"number {int(place):,} of the best known sites")
    if kept["confirmed"]:
        notes.append(f"confirmed by others {kept['confirmed']} time{'' if kept['confirmed'] == 1 else 's'}")
    if body.get("needs_login"):
        notes.append("visible after login")
    trusted = kept["confirmed"] >= 2 and bool(who)
    return _said(HIGH if trusted else MEDIUM, "; ".join(notes), False, site)


def _said(level: str, why: str, first_hand: bool, site: str) -> dict[str, Any]:
    return {"level": level, "why": why, "first_hand": first_hand, "site": site}


def _older_than(date: str, days: int) -> bool:
    try:
        return datetime.now(UTC) - datetime.fromisoformat(date).replace(tzinfo=UTC) > timedelta(days=days)
    except ValueError:
        return True


def _lookalike(connection: sqlite3.Connection, site: str, known: dict[str, Any]) -> str | None:
    """An official site of this project that this little known one looks almost like."""
    if "official" in known or "/" in site or known.get("rank", {}).get("value", "").isdigit():
        return None
    for (other,) in connection.execute("SELECT DISTINCT domain FROM research_site_fact WHERE fact='official' AND domain<>? AND instr(domain, '/')=0", (site,)):
        if difflib.SequenceMatcher(None, site, other).ratio() >= 0.88 or (site.split(".")[0] == other.split(".")[0] and len(site.split(".")[0]) > 4):
            return str(other)
    return None


def same_origin(connection: sqlite3.Connection, a: tuple[str, int], b: tuple[str, int]) -> tuple[bool | None, str]:
    """Whether two saved pages are really one source: the same owner, or one text copied. None: it is not known who is behind them."""
    from dridh.research.relationships import facts_of

    left, right = facts_of(connection, *a) or {}, facts_of(connection, *b) or {}
    if left.get("site") and left.get("site") == right.get("site"):
        return True, f"the same site ({left['site']})"
    quoted = [[r[0] for r in connection.execute("SELECT text FROM research_excerpt WHERE evidence_id=? AND revision=?", key)] for key in (a, b)]
    if similar(left.get("start", ""), right.get("start", "")) or any(similar(x, y) for x in quoted[0] for y in quoted[1]):
        return True, "the same text in both places"
    sites = tuple(str(f.get("site") or "") for f in (left, right))
    if not all(sites):
        return None, "it is not known where one of them is from"
    if sites[0] == sites[1]:
        return True, f"the same site ({sites[0]})"
    owners = tuple(owner(connection, s) for s in sites)
    if None in owners:
        return None, "it is not established who is behind " + " and ".join(s for s, who in zip(sites, owners, strict=True) if who is None)
    if owners[0].casefold() == owners[1].casefold():
        return True, f"both belong to {owners[0]}"
    return False, f"different owners ({owners[0]}, {owners[1]}) and no copied text"


@functools.lru_cache(maxsize=65536)
def similar(a: str, b: str) -> bool:
    """Near copies. A low similarity never shows that two sources are independent."""
    left, right = " ".join(a.lower().split()), " ".join(b.lower().split())
    if len(left) < 40 or len(right) < 40:
        return False
    try:
        from rapidfuzz import fuzz

        return fuzz.token_set_ratio(left, right) >= 92
    except ImportError:
        return left == right
