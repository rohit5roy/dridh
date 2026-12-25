"""The research view (RESEARCH-GAPS.md items 6, 11, 12, 13): everything both panels show about one session, built once
by Dridh so the terminal panel and the desktop app show the same thing and offer the same next step.

* ``needs_you``: what waits for the person, most urgent first, each with the one action that answers it (the panels
  draw that action; neither invents its own). ``next_action`` is the first of them.
* ``now``: what the Researcher did last, in words; ``activity``: the last events, newest first.
* ``progress``: each brief question with its state and how many findings answer it.
* ``findings`` grouped by question, each with its excerpts and source; ``sources``: every capture and search.
* ``budget``: used and limit for each measure, with a tone at 75% and 90%; ``files``: what the session produced.
* ``stamp``: changes whenever anything above can change, so a panel can check it cheaply and reload only then.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from dridh.workspace.layout import WorkspaceInfo

CLASS_WORDS = {"VERIFIED": "the source says this", "CORROBORATED": "independent sources agree",
               "INFERRED": "our conclusion from the evidence", "CONTESTED": "sources disagree", "UNVERIFIED": "not confirmed"}
RESOLVING = ("VERIFIED", "CORROBORATED", "INFERRED")
ACTIVITY_LIMIT = 20


def stamp(connection: sqlite3.Connection) -> str:
    """A short value that changes whenever research or the ledger changes (cheap: maxima of indexed keys)."""
    parts = [connection.execute(query).fetchone()[0] for query in (
        "SELECT COALESCE(MAX(seq), 0) FROM ledger",
        "SELECT COALESCE(MAX(id), 0) FROM research_session_event",
        "SELECT COUNT(*) FROM research_evidence_revision",
        "SELECT COUNT(*) FROM research_finding",
        "SELECT COUNT(*) FROM research_discovery",
        "SELECT COALESCE(MAX(updated_at), '') FROM research_session",
    )]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def _latest_sources(records: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Each source once, at its latest revision (a page captured again for more quotes is one source), newest first.
    Older revisions stay readable through the findings that cite them."""
    latest: dict[str, tuple[int, dict[str, Any]]] = {}
    counts: dict[str, int] = {}
    for key, source in records.items():
        evidence_id, _, revision = key.partition("@")
        counts[evidence_id] = counts.get(evidence_id, 0) + 1
        if evidence_id not in latest or int(revision or 0) > latest[evidence_id][0]:
            latest[evidence_id] = (int(revision or 0), source)
    shown = [{**source, "revision": revision, "revisions": counts[evidence_id]} for evidence_id, (revision, source) in latest.items()]
    return sorted(shown, key=lambda s: s.get("captured_at") or "", reverse=True)


def _source(record: dict[str, Any]) -> dict[str, Any]:
    source = record.get("source") or {}
    kind = record.get("type")
    if kind == "CODE":
        lines = source.get("lines")
        span = f" lines {lines[0]}-{lines[1]}" if isinstance(lines, list) and len(lines) == 2 else ""
        title, where = f"{source.get('path', '')}{span}", source.get("repository") or "this repository"
    else:
        title = source.get("title") or source.get("final_url") or source.get("url") or record["evidence_id"]
        where = (source.get("publisher") or source.get("registered_domain") or source.get("domain") or source.get("server")
                 or source.get("url") or "")
    return {"evidence_id": record["evidence_id"], "revision": record["revision"], "kind": (kind or "").lower(),
            "title": str(title)[:200], "where": str(where)[:120],
            "owner": None if source.get("owner") in (None, "unknown") else source.get("owner"),
            "url": source.get("final_url") or source.get("url"), "private": bool(source.get("private")),
            "domain": source.get("registered_domain"),
            "captured_at": record.get("captured_at"), "freshness": (record.get("freshness") or {}).get("freshness"),
            "excerpts": [{"id": e["id"], "text": e["text"][:600]} for e in record.get("excerpts", [])]}


def _needs_you(status: dict[str, Any], comparison_waiting: bool) -> list[dict[str, Any]]:
    """What the person must do, most urgent first; each item carries the one action that answers it."""
    session, state, items = status["session_id"], status["state"], []
    brief = status.get("brief")
    if state == "BRIEFING" and brief:
        changes = (brief.get("decision") or {}).get("decision") == "CHANGES_ASKED" and \
            (brief.get("decision") or {}).get("revision") == brief["revision"]
        if not changes:
            items.append({"kind": "brief", "title": "Agree the research brief",
                          "detail": f"Revision {brief['revision']}: {len(brief.get('questions', []))} sub-questions. "
                                    "Nothing is gathered until you agree.",
                          "action": {"verb": "agree", "label": "Start research", "typed": False,
                                     "args": ["research", "agree", session, "--revision", str(brief["revision"])]},
                          "also": [{"verb": "change", "label": "Change…", "needs_note": True,
                                    "args": ["research", "change", session, "--revision", str(brief["revision"])]},
                                   {"verb": "cancel", "label": "Cancel", "args": ["research", "cancel", session]}]})
    if comparison_waiting:
        items.append({"kind": "comparison", "title": "Confirm how the options will be compared",
                      "detail": "The options, criteria, weights and assumptions are proposed. Nothing is scored until you "
                                "confirm them: the weights are yours, not the model's.",
                      "action": {"verb": "confirm", "label": "Review and confirm…", "typed": True,
                                 "args": ["research", "confirm", session]}})
    dossier = status.get("dossier") or {}
    if dossier.get("status") == "IN_REVIEW":
        items.append({"kind": "dossier", "title": "Decide on the dossier",
                      "detail": "Approval is disabled while cited evidence is stale." if dossier.get("stale")
                      else f"Revision {dossier.get('revision')} is ready for your decision.",
                      "action": {"verb": "approve", "label": "Approve…", "typed": True, "disabled": bool(dossier.get("stale")),
                                 "args": ["research", "approve", session]},
                      "also": [{"verb": "request-changes", "label": "Request changes…", "typed": True,
                                "args": ["research", "request-changes", session]},
                               {"verb": "reject", "label": "Reject…", "typed": True, "args": ["research", "reject", session]}]})
    if state == "PAUSED":
        items.append({"kind": "paused", "title": status.get("explanation") or "Research is paused",
                      "detail": status.get("next") or "", "action": {"verb": "resume", "label": "Resume", "typed": False,
                                                                     "args": ["research", "resume", session]}})
    return items


def _activity(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    events: list[tuple[str, str]] = []
    words = {"opened": "Research opened", "brief": "Brief proposed", "brief_agreed": "Brief agreed: research started",
             "brief_changes_asked": "Changes to the brief asked", "checkpoint": "Progress note", "paused": "Paused",
             "dossier_generated": "Dossier written", "report_written": "Report written",
             "resumed": "Resumed", "closed": "Closed", "disclosed": "Recipients shown"}
    for row in connection.execute("SELECT event, detail_json, created_at FROM research_session_event WHERE session_id=? "
                                  "AND (event != 'browser_page' OR json_extract(detail_json,'$.did') IS NOT NULL) ORDER BY id DESC LIMIT 40", (session_id,)):
        detail = json.loads(row["detail_json"] or "{}")
        text = words.get(row["event"], row["event"].replace("_", " ").capitalize())
        if row["event"] == "browser_page":
            text = f"Searched on a page: \"{detail.get('value', '')}\"" if detail["did"] == "search" else f"Pressed {detail.get('control', '')} on a page"
        if row["event"] == "checkpoint":
            text += f": {detail.get('found', '')}"
        if row["event"] == "brief_changes_asked" and detail.get("note"):
            text += f": {detail['note']}"
        events.append((row["created_at"], text))
    for row in connection.execute("SELECT query, provider, results_json, searched_at FROM research_discovery WHERE session_id=? "
                                  "ORDER BY id DESC LIMIT 20", (session_id,)):
        events.append((row["searched_at"], f"Searched the web: \"{row['query']}\" ({len(json.loads(row['results_json']))} results)"))
    for row in connection.execute("SELECT type, source_json, captured_at FROM research_evidence_revision WHERE session_id=? "
                                  "ORDER BY captured_at DESC LIMIT 20", (session_id,)):
        source = json.loads(row["source_json"])
        what = source.get("path") or source.get("title") or source.get("url") or "a source"
        events.append((row["captured_at"], f"Captured {'code' if row['type'] == 'CODE' else 'a page' if row['type'] == 'WEB' else row['type'].lower()}: {what}"))
    for row in connection.execute("SELECT id, question, recorded_at FROM research_finding WHERE session_id=? "
                                  "ORDER BY recorded_at DESC LIMIT 20", (session_id,)):
        events.append((row["recorded_at"], f"Recorded finding {row['id']}" + (f" for {row['question']}" if row["question"] else "")))
    for row in connection.execute("SELECT id, record_json, recorded_at FROM research_calculation WHERE session_id=? "
                                  "ORDER BY recorded_at DESC LIMIT 10", (session_id,)):
        events.append((row["recorded_at"], f"Calculated {json.loads(row['record_json']).get('metric', row['id'])}"))
    events.sort(key=lambda item: item[0], reverse=True)
    return [{"at": at, "text": text[:240]} for at, text in events[:ACTIVITY_LIMIT]]


def _files(workspace: WorkspaceInfo, status: dict[str, Any]) -> list[dict[str, Any]]:
    from dridh.workspace.documents_layout import DOCS_ROOT

    folder = workspace.project_root / DOCS_ROOT / "research" / status["folder"]
    out = []
    if folder.is_dir():
        for path in sorted(folder.rglob("*")):
            if path.is_file() and not path.name.startswith("."):
                out.append({"name": path.name, "path": str(path.relative_to(workspace.project_root)),
                            "kind": "report" if "REPORT" in path.name else "dossier" if "DOSSIER" in path.name else "file"})
    return out


def _number(value: Any) -> str:
    from dridh.research.sessions import number

    return number(value)


UNPRICED = "Cost: your model's provider reports none (a subscription or a free model)."


def _budget(status: dict[str, Any]) -> list[dict[str, Any]]:
    labels = {"operations": "operations", "duration_minutes": "minutes", "captures": "captures", "total_tokens": "tokens",
              "model_cost_usd": "USD", "captured_bytes": "bytes captured"}
    out = []
    for name, value in (status.get("budget") or {}).items():
        limit = value.get("limit")
        used = value.get("used") or 0
        share = (float(used) / float(limit)) if isinstance(limit, int | float) and limit else None
        state = value.get("completeness")
        if state == "unavailable":  # the provider never reported it: unknown, not zero
            out.append({"name": name, "label": labels.get(name, name), "used": None, "limit": limit, "share": None, "tone": None,
                        "completeness": state, "text": f"{labels.get(name, name)}: not reported by the model provider"})
            continue
        if state in ("partial", "gap"):  # a lower bound: shown as "at least", with why
            from dridh.research.sessions import COMPLETENESS_TEXT, number

            out.append({"name": name, "label": labels.get(name, name), "used": used, "limit": limit,
                        "share": None if share is None else round(min(share, 1.0), 3), "tone": "attention",
                        "completeness": state, "text": f"{labels.get(name, name)}: at least {number(used)}"
                        f"{'' if limit is None else f' of {number(limit)}'} ({COMPLETENESS_TEXT[state]})"})
            continue
        if value.get("unpriced"):  # a subscription or a free model: the limit is set and measures nothing
            out.append({"name": name, "label": labels.get(name, name), "used": None, "limit": limit, "share": None, "tone": "attention",
                        "completeness": state, "text": UNPRICED + ("" if limit is None else f" The ${_number(limit)} limit cannot stop this research.")})
            continue
        cache = value.get("cache_reads")
        out.append({"name": name, "label": labels.get(name, name), "used": used, "limit": limit,
                    "share": None if share is None else round(min(share, 1.0), 3),
                    "tone": None if share is None else "danger" if share >= 0.9 else "attention" if share >= 0.75 else "neutral",
                    **({"cache_reads": cache or 0} if name == "total_tokens" else {}),
                    **({"text": f"{labels.get(name, name)}: {_number(used)} of {_number(limit)} · cache reads {_number(cache)} (not counted)"}
                       if name == "total_tokens" and cache else {})})
    return out


def build(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    from dridh.research import evidence, findings, report, search, sessions

    status = sessions.status(connection, session_id, workspace)
    plan = sessions.current_plan(connection, session_id) or {}
    brief = status.get("brief") or {}
    questions = brief.get("questions") or [{"id": f"Q{i}", "text": t} for i, t in enumerate(plan.get("questions") or [], start=1)]
    found = findings.list_findings(connection, session_id)
    records = {}
    try:
        for record in evidence.list_evidence(connection, workspace, session_id):
            records[f"{record['evidence_id']}@{record['revision']}"] = _source(record)
    except Exception:  # noqa: BLE001 - a missing capture file must never blank the page; validation reports it
        records = {}
    excerpt_text = {e["id"]: (source, e["text"]) for source in records.values() for e in source["excerpts"]}

    def shown(finding: dict[str, Any]) -> dict[str, Any]:
        cited = []
        for ref in finding["evidence"]:
            excerpt_id = ref["ref"].split("@")[0]
            source, text = excerpt_text.get(excerpt_id, (None, None))
            cited.append({"ref": ref["ref"], "text": text, "title": source["title"] if source else None,
                          "where": source["where"] if source else None, "url": source.get("url") if source else None})
        return {"finding_id": finding["finding_id"], "claim": finding["claim"], "classification": finding["classification"],
                "sure": CLASS_WORDS.get(finding["classification"], finding["classification"].lower()),
                "question": finding["question"], "reasoning": finding.get("reasoning"), "cited": cited}

    def belongs(finding: dict[str, Any], index: int, question: dict[str, Any]) -> bool:
        return finding.get("question") in (question["id"], question["text"], f"Q{index}")

    paused_unanswered = (status.get("pause_detail") or "") if status["state"] == "PAUSED" else ""
    progress, grouped, placed = [], [], set()
    for index, question in enumerate(questions, start=1):
        mine = [f for f in found if belongs(f, index, question)]
        placed.update(f["finding_id"] for f in mine)
        resolved = any(f["classification"] in RESOLVING for f in mine)
        state = ("answered" if resolved else "could not be answered" if question["text"] in paused_unanswered
                 else "in progress" if mine else "not started")
        progress.append({"id": question["id"], "text": question["text"], "state": state, "findings": len(mine),
                         "symbol": {"answered": "●", "in progress": "◐", "not started": "○"}.get(state, "✕")})
        grouped.append({"question": question, "findings": [shown(f) for f in mine]})
    others = [shown(f) for f in found if f["finding_id"] not in placed]
    if others:
        grouped.append({"question": {"id": None, "text": "Not tied to a sub-question"}, "findings": others})
    comparison_waiting = False
    if "comparison" in plan:
        from dridh.research import comparison

        try:
            comparison_waiting = comparison.confirmation(connection, session_id) is None
        except Exception:  # noqa: BLE001 - an unreadable comparison is reported by validation, not here
            comparison_waiting = False
    needs = _needs_you(status, comparison_waiting)
    activity = _activity(connection, session_id)
    now = ("Waiting for you: " + needs[0]["title"].lower()) if needs else (
        activity[0]["text"] if activity and status["state"] == "OPEN" else status.get("shown_as") or status["state"].title())
    searches = [{"discovery_id": d["discovery_id"], "query": d["query"], "provider": d["provider"], "results": len(d["results"]),
                 "searched_at": d["searched_at"], "warning": (d.get("diagnostics") or {}).get("warning") or None}
                for d in search.discoveries(connection, session_id)]
    return {
        "session_id": session_id, "title": status.get("title") or status["question"][:80], "question": status["question"],
        "mode": status["mode"], "state": status["state"], "stage": status.get("step"), "shown_as": status.get("shown_as"),
        "running": status.get("running"), "created_at": status.get("created_at"),
        "needs_you": needs, "next_action": needs[0]["action"] if needs else None, "now": now,
        "brief": brief or None, "checkpoint": status.get("checkpoint"), "progress": progress, "findings": grouped,
        "sources": _latest_sources(records), "searches": searches,
        "budget": _budget(status), "activity": activity, "files": _files(workspace, status),
        "controls": status.get("controls") or [], "disclosure": status.get("disclosure"), "dossier": status.get("dossier"),
        # the readable report to open: the one for the current dossier, else the last one written
        "report": report.latest(connection, session_id, (status.get("dossier") or {}).get("revision")) or report.latest(connection, session_id),
        "review": status.get("review"), "counts": status.get("counts"), "stamp": stamp(connection),
    }


def report_path(workspace: WorkspaceInfo, relative: str) -> Path:
    return workspace.project_root / relative
