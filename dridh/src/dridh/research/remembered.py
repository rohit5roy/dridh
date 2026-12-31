"""What was weighed once is not weighed again until something it rests on changed.

Every step asks how well every finding is proven: the dossier, the next task, the panels. With hundreds of findings that took seconds for each
saved one. ``weighed`` keeps a result together with the state of all it was made from: the verdicts on the finding, the quotes of its sources,
what is known about their sites, which pages link to those, and the options of the comparison. It is used again only while all of that is the same.

It lives in memory only. Another process that writes to the database is noticed too, because the state is read from the database each time.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

AT_MOST = 20_000  # results kept; beyond that it starts anew

# The newest row of every table a weighing reads. An id can come back after a transaction was undone, so its moment belongs to it.
_NEWEST = " UNION ALL ".join(
    f"SELECT * FROM (SELECT {number}, {row}, {moment} FROM {table} ORDER BY {row} DESC LIMIT 1)"  # noqa: S608 - only the names below
    for number, (table, row, moment) in enumerate((
        ("research_verdict", "id", "recorded_at"), ("research_site_fact", "id", "recorded_at"), ("research_site_record", "id", "recorded_at"),
        ("research_evidence_revision", "rowid", "captured_at"), ("research_excerpt", "rowid", "sha256"), ("research_candidate", "rowid", "recorded_at"),
        ("research_session_event", "id", "created_at"), ("research_evidence_fact", "rowid", "evidence_id"))))

_states: dict[str, State] = {}
_results: dict[tuple[Any, ...], tuple[tuple[str, ...], bool, tuple[Any, ...], dict[str, Any]]] = {}
_named: dict[tuple[str, str, str], tuple[int, tuple[str, str], tuple[tuple[str, str], ...]]] = {}
_pages: dict[tuple[Any, ...], tuple[str, frozenset[str]]] = {}


def _place(connection: sqlite3.Connection) -> str:
    return str(connection.execute("PRAGMA database_list").fetchone()[2] or "")


class State:
    """What stood in the database when it was last read, by what a finding may rest on."""

    def __init__(self, connection: sqlite3.Connection, place: str, newest: tuple[Any, ...]) -> None:
        self.newest = newest
        rows = connection.execute
        self.verdicts = {(r[0], r[1]): (r[2], r[3]) for r in rows("SELECT session_id, finding_id, MAX(id), recorded_at FROM research_verdict GROUP BY 1, 2")}
        self.facts = {r[0]: (r[1], r[2]) for r in rows("SELECT domain, MAX(id), recorded_at FROM research_site_fact GROUP BY 1")}
        self.official = tuple(rows("SELECT MAX(id), recorded_at FROM research_site_fact WHERE fact='official'").fetchone())
        self.records = {r[0]: (r[1], r[2]) for r in rows("SELECT domain, MAX(id), recorded_at FROM research_site_record GROUP BY 1")}
        self.quotes = {(r[0], r[1]): r[2] for r in rows("SELECT evidence_id, revision, group_concat(sha256) FROM research_excerpt GROUP BY 1, 2")}
        self.public = {r[0]: (r[1], r[2]) for r in rows("SELECT json_extract(detail_json, '$.evidence'), MAX(id), created_at FROM research_session_event "
                                                         "WHERE event='public_check' GROUP BY 1")}
        options = defaultdict(list)
        for r in rows("SELECT session_id, name, url FROM research_candidate ORDER BY rowid"):
            options[r[0]].append((r[1], r[2]))
        self.options = {session: tuple(listed) for session, listed in options.items()}
        self.links = self._links(connection, place)

    @staticmethod
    def _links(connection: sqlite3.Connection, place: str) -> dict[tuple[str, str], tuple[str, ...]]:
        """(research, site): the addresses of the saved pages that link to the site. A saved page never changes, so each is read once."""
        from dridh.research import trust

        found: dict[tuple[str, str], list[str]] = defaultdict(list)
        listed = connection.execute("SELECT r.session_id, r.evidence_id, r.revision, r.captured_at, r.content_sha256 FROM research_evidence_revision r "
                                    "JOIN research_evidence_fact f ON f.evidence_id=r.evidence_id AND f.revision=r.revision ORDER BY r.rowid").fetchall()
        for session, evidence, revision, moment, digest in listed:
            key = (place, evidence, revision, moment, digest)
            page = _pages.get(key)
            if page is None:
                kept = json.loads(connection.execute("SELECT facts_json FROM research_evidence_fact WHERE evidence_id=? AND revision=?", (evidence, revision)).fetchone()[0])
                where = str(kept.get("path") or "")
                own = trust.site_of(where)
                page = _pages[key] = (where, frozenset(s for s in (kept["links"] if "links" in kept else trust.links_of(str(kept.get("start") or ""), where)) if s != own))
            for site in page[1]:
                found[session, site].append(page[0])
        return {key: tuple(pages) for key, pages in found.items()}


def state(connection: sqlite3.Connection) -> State:
    place, newest = _place(connection), tuple(tuple(r) for r in connection.execute(_NEWEST))
    now = _states.get(place) if place else None
    if now is None or now.newest != newest:
        now = State(connection, place, newest)
        if place:
            _states[place] = now
    return now


def fingerprint(connection: sqlite3.Connection) -> str:
    """Changes whenever a record of any research does, and with the day (some sources are old tomorrow). Counting rows is enough for most tables:
    they are only ever added to. The three that change in place are looked at more closely."""
    tables = [r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'research_*' AND name NOT IN ('research_tip', 'research_usage') ORDER BY name")]
    parts = [tuple(r) for r in connection.execute(" UNION ALL ".join(f"SELECT '{name}', COUNT(*), MAX(rowid) FROM {name}" for name in tables))]  # noqa: S608 - names of the schema
    for query in ("SELECT COUNT(*) FROM research_concern WHERE solved_by IS NULL", "SELECT state, COUNT(*), MAX(ended_at) FROM research_task GROUP BY 1",
                  "SELECT id, state, updated_at, models_json FROM research_session"):
        parts += [tuple(r) for r in connection.execute(query)]
    return hashlib.sha256(json.dumps([datetime.now(UTC).date().isoformat(), _place(connection), parts], default=str).encode()).hexdigest()


def _options_in(place: str, session: str, claim: str, options: tuple[tuple[str, str], ...]) -> tuple[tuple[str, str], ...]:
    """The options a claim names: only those matter for it. Options are only ever added, so just the new ones are looked at; otherwise each of
    hundreds of new names would have every finding weighed again."""
    from dridh.research import trust

    if not options:
        return ()
    seen, last, found = _named.get((place, session, claim), (0, ("", ""), ()))
    if seen > len(options) or (seen and options[seen - 1] != last):
        seen, found = 0, ()
    if seen < len(options):
        found = (*found, *(o for o in options[seen:] if trust.named(o[0], claim) >= 0))
        if len(_named) >= AT_MOST:
            _named.clear()
        _named[place, session, claim] = (len(options), options[-1], found)
    return found


def weighed(connection: sqlite3.Connection, finding: dict[str, Any], weigh: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    from dridh.research import trust
    from dridh.research.relationships import facts_of

    place = _place(connection)
    if not place:
        return weigh()
    now, day = state(connection), datetime.now(UTC).date().isoformat()
    session, pages = finding["session_id"], [(e["evidence_id"], e["revision"]) for e in finding["evidence"]]
    key = (place, session, finding["finding_id"], finding["recorded_at"], finding["claim"], finding["about"], finding["classification"], tuple(pages))

    def rests_on(sites: tuple[str, ...], little_known: bool) -> tuple[Any, ...]:
        return (day, _options_in(place, session, finding["claim"], now.options.get(session, ())), now.verdicts.get((session, finding["finding_id"])), now.official if little_known else None,
                tuple((now.facts.get(s), now.records.get(s), now.links.get((session, s))) for s in sites),
                tuple((now.quotes.get(p) if len(pages) > 1 else None, now.public.get(f"{p[0]}@{p[1]}")) for p in pages))

    kept = _results.get(key)
    if kept is None or kept[2] != rests_on(kept[0], kept[1]):
        result = weigh()
        sites = {str(s["site"]) for s in result["sources"]} | {str((facts_of(connection, *p) or {}).get("site") or "") for p in pages}
        known = [trust.facts(connection, s) for s in sites]
        little_known = any("official" not in k and not k.get("rank", {}).get("value", "").isdigit() for k in known)  # it may look like an official site
        listed = tuple(sorted(sites))
        if len(_results) >= AT_MOST:
            _results.clear()
        kept = _results[key] = (listed, little_known, rests_on(listed, little_known), result)
    return {**kept[3], "sources": [dict(s) for s in kept[3]["sources"]]}
