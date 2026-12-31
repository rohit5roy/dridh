"""What every surface shows about research, made once here, so the chat, both panels and the commands say the same.

``summaries``: every research with its state in one line, how far its questions are, and what it needs from the person.
``build``: one research in full, for the panel's page.
``stamp``: changes whenever anything above can change, so a panel can check it cheaply and reload only then.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from dridh.workspace.layout import WorkspaceInfo

ACTIVITY_LIMIT = 20
STATES = {"ASKING": "waits for your answer", "PLANNING": "the plan is being written", "READY": "the plan waits for you", "RUNNING": "research goes on",
          "PAUSED": "stopped by you", "REVIEW": "the report waits for you", "APPROVED": "approved", "CLOSED": "closed"}
WORK = {"plan": "writing the plan", "investigate": "looking into {q}", "review": "checking {q}", "write": "writing the report", "review-report": "reading the report",
        "second": "giving a second opinion on {q}", "challenge": "looking for what speaks against {q}"}
AGENT_NAMES = {"plan": "Researcher", "investigate": "Investigator", "review": "Reviewer", "write": "Report Writer", "review-report": "Reviewer", "second": "Second opinion", "challenge": "Investigator"}


def stamp(connection: sqlite3.Connection) -> str:
    """A short value that changes whenever research or the ledger changes (cheap: maxima of indexed keys)."""
    parts = [connection.execute(query).fetchone()[0] for query in (
        "SELECT COALESCE(MAX(seq), 0) FROM ledger",
        "SELECT COALESCE(MAX(id), 0) FROM research_session_event",
        "SELECT COUNT(*) FROM research_evidence_revision",
        "SELECT COUNT(*) FROM research_finding",
        "SELECT COUNT(*) FROM research_discovery",
        "SELECT COALESCE(MAX(started_at), '') || COALESCE(MAX(ended_at), '') || COUNT(*) FROM research_task",
        "SELECT COALESCE(MAX(updated_at), '') FROM research_session",
    )]
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:16]


def _doing(tasks: list[dict[str, Any]]) -> str:
    """What is worked on now: "3 agents: looking into Q1 and Q3; checking Q2"."""
    from dridh.research.flow import SORTS

    out: dict[str, list[str]] = {}
    for task in tasks:
        places = out.setdefault("sorting the options of {q}" if task["told"] in SORTS else WORK[task["role"]], [])
        if (place := task["question"].replace("+", " and ") or "the whole of it") not in places:  # several may share a question
            places.append(place)
    return (f"{len(tasks)} agents: " if len(tasks) > 1 else "") + "; ".join(words.format(q=" and ".join(places)) for words, places in out.items())


def summary(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    from dridh.research import dossier, flow, plan, report, sessions
    from dridh.research import question as questions

    row = sessions.get(connection, session_id)
    state, body = row["state"], plan.current(connection, session_id) or {}
    standing = flow.standing(connection, workspace, session_id) if body else {}
    working = flow.tasks(connection, session_id, state="RUNNING")
    settled = [q for q in standing.values() if q["state"] != "open"]
    written = report.latest(connection, session_id) if state in ("REVIEW", "APPROVED", "CLOSED", "RUNNING") else None
    waits = [t for t in flow.tasks(connection, session_id, state="READY") if t["not_before"] and t["result"]]
    text = STATES[state]
    if state == "RUNNING":
        stuck = flow.provider_busy(connection, session_id, 120, "stuck")
        busy = flow.provider_busy(connection, session_id)
        again = next((t for t in flow.tasks(connection, session_id) if t["state"] in ("READY", "RUNNING", "FAILED") and flow.NO_RESULT in str(t["result"]) and t["starts"] >= flow.MAX_EMPTY_RETRIES), None)
        if full := flow.no_room(workspace):
            text = full
        elif stuck:
            text = f"a fault in Dridh stops it ({stuck[:110]}). Please report this line on Dridh's GitHub page"
        elif again:
            text = (f"{WORK[again['role']].format(q=again['question'].replace('+', ' and ') or 'the whole of it')} ended {again['starts']} times without a result and stopped"
                    if again["state"] == "FAILED" else
                    f"{WORK[again['role']].format(q=again['question'].replace('+', ' and ') or 'the whole of it')} ended {again['starts']} times without a result; it is tried again, a little later each time")
        elif busy:
            text = f"the provider says: {busy[:90]} It goes on by itself"
        else:
            text = _doing(working) or ("waits: " + waits[0]["result"][:120] if waits else "the next step starts in a moment")
    file = dossier.relative_path(connection, session_id)
    open_ids = {q["id"] for q in standing.values() if q["state"] == "open"}
    return {"session_id": session_id, "title": summary_title(connection, session_id), "question": sessions.original(connection, session_id),
            "kinds": [questions.KINDS[k] for k in json.loads(row["kinds_json"])], "state": state, "says": text, "running": bool(working), "folder": row["folder"],
            "questions": len(standing), "settled": len(settled), "reopened": flow._reopened_open(connection, session_id, open_ids),
            "agents_used": flow.agents_used(connection, session_id), "agents_max": flow.max_agents(connection, session_id) if body else 0,
            "updated_at": row["updated_at"],
            "dossier": {"path": file, "exists": (Path(workspace.project_root) / file).is_file()},
            "report": {k: written[k] for k in ("path", "revision", "markdown_sha256")} if written else None,
            "controls": _controls(state, sessions.write_up_asked(connection, session_id), bool(body)), "conversations": [t["opencode_session_id"] for t in working if t["opencode_session_id"]]}


def summary_title(connection: sqlite3.Connection, session_id: str) -> str:
    from dridh.research import plan, sessions

    return str((plan.current(connection, session_id) or {}).get("title") or " ".join(sessions.original(connection, session_id).split())[:80])


def _controls(state: str, writing_up: bool, planned: bool) -> list[str]:
    out = {"PLANNING": ["stop"], "RUNNING": ["stop"], "PAUSED": ["resume"]}.get(state, [])
    if state in ("RUNNING", "PAUSED") and not writing_up and planned:
        out = [*out, "write-up"]
    return [*out, *([] if state in ("CLOSED", "APPROVED") else ["close"])]


def summaries(connection: sqlite3.Connection, workspace: WorkspaceInfo) -> list[dict[str, Any]]:
    """Every research; what waits for the person first, then what goes on, then the rest; the newest first within each."""
    order = {"ASKING": 0, "READY": 0, "REVIEW": 0, "RUNNING": 1, "PLANNING": 1, "PAUSED": 2, "APPROVED": 3, "CLOSED": 4}
    rows = [r[0] for r in connection.execute("SELECT id FROM research_session ORDER BY number DESC")]
    return sorted((summary(connection, workspace, session_id) for session_id in rows), key=lambda s: order[s["state"]])


# ------------------------------------------------------------------------------------------------ one research in full

EVENTS = {"opened": "Your question was kept", "planning": "The question is complete", "ready": "The plan is ready", "begun": "You started it", "paused": "You stopped it", "running": "It goes on",
          "write_up": "You asked for the report now", "changes_asked": "You asked for changes", "review": "The report is ready for you", "approved": "You approved the report", "closed": "Closed"}


def _activity(connection: sqlite3.Connection, session_id: str) -> list[dict[str, str]]:
    found: list[tuple[str, str]] = []
    for row in connection.execute("SELECT event, detail_json, created_at FROM research_session_event WHERE session_id=? ORDER BY id DESC LIMIT 60", (session_id,)):
        detail = json.loads(row["detail_json"])
        if row["event"] in EVENTS:
            found.append((row["created_at"], EVENTS[row["event"]]))
        elif row["event"] == "reopened":
            n = int(detail.get("concerns") or 0)
            found.append((row["created_at"], f"{detail.get('question', '')} reopened: {n} concern{'s' if n != 1 else ''} from the Reviewer"))
        elif row["event"] == "sort_summary":
            deferred = detail.get("deferred") or []
            excluded = detail.get("excluded") or []
            parts = [f"kept {detail.get('kept', 0)}"]
            if deferred:
                parts.append(f"deferred {len(deferred)} ({', '.join(deferred[:5])}{'…' if len(deferred) > 5 else ''})")
            if excluded:
                parts.append(f"excluded {len(excluded)} as not matching")
            found.append((row["created_at"], "Options sorted: " + "; ".join(parts)))
        elif row["event"] == "options_dropped":
            cancelled = detail.get("cancelled") or []
            found.append((row["created_at"], f"Cancelled {len(cancelled)} queued option check{'s' if len(cancelled) != 1 else ''}: {detail.get('why', '')}"))
        elif row["event"] == "task_failed":
            found.append((row["created_at"], f"{AGENT_NAMES.get(detail.get('role', ''), 'Agent')} stopped after {detail.get('starts', 0)} starts: {str(detail.get('why', ''))[:120]}"))
        elif row["event"] == "agent_cap_reached":
            found.append((row["created_at"], f"Agent limit reached ({detail.get('used', 0)} of {detail.get('limit', 0)} used): moving to the report"))
        elif row["event"] == "busy":
            found.append((row["created_at"], f"The provider refused for now: {detail['why'][:140]}"))
        elif row["event"] == "waits":
            found.append((row["created_at"], f"Waits {detail['seconds']} seconds and goes on: {detail['why'][:140]}"))
        elif row["event"] == "browser_page" and detail.get("did"):
            found.append((row["created_at"], f"Searched on a page: \"{detail.get('value', '')}\"" if detail["did"] == "search" else f"Pressed {detail.get('control', '')} on a page"))
    for row in connection.execute("SELECT query, results_json, searched_at FROM research_discovery WHERE session_id=? ORDER BY searched_at DESC LIMIT 20", (session_id,)):
        found.append((row["searched_at"], f"Searched: \"{row['query']}\" ({len(json.loads(row['results_json']))} results)"))
    for row in connection.execute("SELECT id, claim, recorded_at FROM research_finding WHERE session_id=? ORDER BY recorded_at DESC LIMIT 20", (session_id,)):
        found.append((row["recorded_at"], f"Found ({row['id']}): {row['claim']}"))
    for row in connection.execute("SELECT * FROM research_task WHERE session_id=? AND ended_at IS NOT NULL AND state='DONE' ORDER BY ended_at DESC LIMIT 20", (session_id,)):
        found.append((row["ended_at"], f"{AGENT_NAMES[row['role']]}: {row['question'] + ' ' if row['question'] else ''}done"))
    return [{"at": at, "text": text} for at, text in sorted(found, reverse=True)[:ACTIVITY_LIMIT]]


def build(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    from dridh.research import comparison, coverage, dossier, evidence, findings, flow, plan, ready, report, sessions, trust

    head, body = summary(connection, workspace, session_id), plan.current(connection, session_id) or {}
    rows = []
    found = findings.list_findings(connection, session_id)
    for q in (flow.standing(connection, workspace, session_id) if body else {}).values():
        shown = []
        for f in (f for f in found if f["question"] == q["id"]):
            weighed = coverage.weigh(connection, workspace, f)
            saved = [evidence.get(connection, workspace, e["evidence_id"], e["revision"], verify=False) for e in f["evidence"]]
            shown.append({"id": f["finding_id"], "claim": f["claim"], "proves": f["proves"], "sure": coverage.SURE[f["classification"]], "proof": weighed["proof"], "judged": weighed["judged"],
                          "sources": [{"title": dossier.title_of(s), "url": dossier.address_of(s), "trust": f"{trust.MARKS[w['level']]} {w['why']}",
                                       "words": next((x["text"][:400] for x in s["excerpts"] if x["id"] == e["ref"].split("@")[0]), "")}
                                      for s, w, e in zip(saved, weighed["sources"], f["evidence"], strict=True)]})
        rows.append({"id": q["id"], "text": q["text"], "done_when": q["done_when"], "state": q["state"], "word": coverage.WORDS[q["state"]], "tries": q["tries"], "of": flow.tries_of(connection, session_id),
                     "missing": [] if q["state"] == "proven" else q["missing"], "answer": dossier.answer_so_far(connection, session_id, q["id"]), "findings": shown})
    working = [{"who": AGENT_NAMES[t["role"]], "what": WORK[t["role"]].format(q=t["question"].replace("+", " and ") or "the whole of it"), "model": t["model"], "since": t["started_at"],
                "conversation": t["opencode_session_id"]} for t in flow.tasks(connection, session_id, state="RUNNING")]
    return {**head, "stamp": stamp(connection), "standing": rows, "working": working, "activity": _activity(connection, session_id), "services": ready.lines(connection, session_id),
            "options": [{k: c[k] for k in ("name", "stage", "why")} for c in comparison.candidates(connection, session_id) if c["stage"] not in ("later", "other")], "usage": [{**u, "who": AGENT_NAMES[u["role"]], "what": report.ROLE_WORDS[u["role"]]} for u in sessions.usage(connection, session_id)],
            "sources": len(evidence.list_evidence(connection, workspace, session_id))}
