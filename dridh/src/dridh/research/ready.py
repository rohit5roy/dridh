"""Jev, the search service and the browser: checked for real, repaired, replaced or waited for. Never skipped without saying so.

``check`` makes one real question, one real search; the browser is checked by the first page the Researcher opens with it while planning. It is
called with no database open. What it found and did is recorded, shown on "Start this research", and stands in the dossier and the report.
A failure during the research never uses up a try: ``wait_for`` puts the question back.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from typing import Any

from dridh.common.errors import DridhError
from dridh.state.store import utc_now

NAMES = {"jev": "Jev", "search": "Search", "browser": "Browse"}
TEST_SEARCH = "open source software"
RECONNECTS = 3


def record(connection: sqlite3.Connection, session_id: str, service: str, ok: bool, detail: str, *, did: str = "") -> None:
    connection.execute("INSERT INTO research_service_check (session_id, service, ok, detail, did, checked_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (session_id, service, int(ok), " ".join(detail.split())[:400], did, utc_now()))


def latest(connection: sqlite3.Connection, session_id: str) -> dict[str, dict[str, Any]]:
    return {r["service"]: {"ok": bool(r["ok"]), "detail": r["detail"], "did": r["did"], "at": r["checked_at"]}
            for r in connection.execute("SELECT * FROM research_service_check WHERE session_id=? ORDER BY id", (session_id,))}


def lines(connection: sqlite3.Connection, session_id: str) -> list[str]:
    """One line for each service, as "Start this research" shows it."""
    return [f"{'✅' if c['ok'] else '⚠️'} {NAMES[name]}" + ("" if c["ok"] and not c["did"] else f": {c['did'] or c['detail']}")
            for name, c in latest(connection, session_id).items()]


def troubles(connection: sqlite3.Connection, session_id: str) -> list[str]:
    """What failed or was replaced during the research, consolidated per service so warnings never repeat (D63)."""
    import re

    grouped: dict[tuple[str, str], tuple[str, str, list[str]]] = {}
    refused_engines: set[str] = set()
    refusal_seen = False
    for r in connection.execute("SELECT * FROM research_service_check WHERE session_id=? AND (ok=0 OR did<>'') ORDER BY id", (session_id,)):
        detail = str(r["detail"] or "").rstrip(".")
        did = str(r["did"] or "").strip().rstrip(".")
        if r["service"] == "search":
            match = re.search(r"these engines refuse now:\s*(.+)$", detail, re.IGNORECASE)
            if match:
                refusal_seen = True
                for eng in re.split(r",\s*", match.group(1)):
                    clean = re.sub(r":\s*Suspended:\s*", ": ", eng.strip(), flags=re.IGNORECASE)
                    if clean:
                        refused_engines.add(clean)
                continue
        key = (str(r["service"]), detail.casefold())
        if key not in grouped:
            grouped[key] = (str(r["service"]), detail, [])
        dids = grouped[key][2]
        if did and did.casefold() not in {d.casefold() for d in dids}:
            dids.append(did)
    out: list[str] = []
    for service, detail, dids in grouped.values():
        did_text = "; ".join(f"{d[:1].upper() if i == 0 else d[:1].lower()}{d[1:]}" for i, d in enumerate(dids))
        out.append(f"{NAMES[service]}: {detail}" + (f". {did_text}" if did_text else "") + ".")
    if refusal_seen:
        engines = ", ".join(sorted(refused_engines))
        out.append(f"Search: works, but these engines refused during the research: {engines}. Fewer engines answered, so less may have been found.")
    return out


# ------------------------------------------------------------------------------------------------ the checks


def check(workspace: Any, sources: set[str], *, jev: Callable[..., Any] | None = None, search: Callable[..., Any] | None = None) -> dict[str, dict[str, Any]]:
    """What the plan needs, tried for real. Jev is always needed; the search only for the web."""
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(jev or jev_ready, workspace)
        second = pool.submit(search or search_ready, workspace) if "web" in sources else None
        return {"jev": first.result(), **({"search": second.result()} if second else {})}


def jev_ready(workspace: Any) -> dict[str, Any]:
    from dridh.jev import providers

    failed = []
    for spec in providers.specs(workspace):
        if not spec.chosen:
            continue
        result = providers.probe(spec)
        if result["ok"]:
            return {"ok": True, "detail": f"{spec.name} answers", "did": f"{'; '.join(failed)}, so {spec.name} is used" if failed else ""}
        failed.append(f"{spec.name} does not answer")
    return {"ok": False, "detail": "; ".join(failed) or "no Jev provider is set up", "did": "your strong model gives the second opinion instead"}


def search_ready(workspace: Any) -> dict[str, Any]:
    """One real search. Dridh's own service is started again, and set up without Docker when there is no Docker."""
    from dridh.research import searxng_local, sessions

    listed, why = sessions.search_providers(workspace)
    did = ""
    if not listed and sessions.research_config(workspace).search.dridh_searxng:
        try:
            searxng_local.install(native=True)
            listed, did = [searxng_local.provider()], "Docker is not running, so Dridh set up its own copy without it"
        except DridhError as failed:
            why = failed.message
    if not listed:
        return {"ok": False, "detail": why, "did": "the browser is used to search, when the plan has it"}
    detail = ""
    for attempt in range(3):
        try:
            if _one_search(workspace, listed[0]):
                return {"ok": True, "detail": f"{listed[0].name} answers", "did": did}
            detail = "it answered without a single result"
        except (DridhError, OSError, ValueError) as failed:
            detail = getattr(failed, "message", str(failed))
        if attempt == 0 and searxng_local.is_managed(listed[0]):
            searxng_local.stop()
            did = did or "it was started again"
        time.sleep(1 + attempt)
    return {"ok": False, "detail": detail, "did": "the browser is used to search, when the plan has it"}


def _one_search(workspace: Any, provider: Any) -> list[Any]:
    from dridh.research import search, searxng_local

    return search.run([searxng_local.resolve(provider)], fallback=False, query=TEST_SEARCH, limit=5)["results"]


# ------------------------------------------------------------------------------------------------ the browser


def browser_worked(connection: sqlite3.Connection, session_id: str) -> None:
    if not latest(connection, session_id).get("browser", {}).get("ok"):
        record(connection, session_id, "browser", True, "a page was opened")


def browser_failed(connection: sqlite3.Connection, session_id: str, detail: str) -> dict[str, Any]:
    """A browser call failed. The plugin connects it again, at most three times in a row; then only the person can help."""
    failures = 0
    for row in connection.execute("SELECT ok FROM research_service_check WHERE session_id=? AND service='browser' ORDER BY id DESC", (session_id,)):
        if row["ok"]:
            break
        failures += 1
    again = failures < RECONNECTS
    record(connection, session_id, "browser", False, detail, did="connected again" if again else "open your browser and check that OpenCode Browse is connected")
    return {"reconnect": again}


def wait_for(connection: sqlite3.Connection, task: dict[str, Any], service: str, detail: str) -> dict[str, Any]:
    """The Investigator cannot go on without a service: its question waits and comes back as the same try."""
    from dridh.research import flow

    record(connection, task["session_id"], service, False, detail, did="its question waits and is taken up again")
    return flow.put_back(connection, task, detail)
