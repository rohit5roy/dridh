"""When a question has enough evidence: the checks a script can do. Whether the quotes really prove the claims, and whether everything in
"done when" is covered, is for the Reviewer and Jev (review.py).

1. every finding quotes words that are on the saved page (findings.py refuses anything else)
2. the source is good enough for this kind of claim (trust.py)
3. one first-hand source, or two independent ones; where the owners are not known, three separate sites
4. no open disagreement
5. recent enough: what a product costs or does, and market figures, within a year
"""

from __future__ import annotations

import json
import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from dridh.research import comparison, findings, plan, remembered, trust
from dridh.research import evidence as store

RECENT_DAYS = 365
DATED = ("product", "market")  # claims that grow old
WORDS = {"proven": "✅ Enough evidence", "partly": "🟡 Partly answered", "unable": "⛔ Unable to find an answer", "open": "🔍 Not enough yet",
         "disputed": "⚖️ Sources disagree"}
SURE = {"VERIFIED": "The source says it", "CORROBORATED": "Several sources say it", "INFERRED": "Our conclusion", "CONTESTED": "Sources disagree",
        "UNVERIFIED": "Not confirmed"}


LOOKED_AT = "new names are being looked at"


def verdicts(connection: sqlite3.Connection, session_id: str, finding_id: str) -> dict[str, Any]:
    """What the Reviewer and Jev said last about the finding: ``proven``, ``rejected``, ``doubted`` (they differ) or ``""``."""
    said: dict[str, sqlite3.Row] = {}
    for row in connection.execute("SELECT * FROM research_verdict WHERE session_id=? AND finding_id=? ORDER BY id", (session_id, finding_id)):
        said[row["judge"]] = row
    reviewer, jev = said.get("reviewer"), said.get("jev")
    if reviewer is None:
        return {"state": "", "why": ""}
    if jev is None or bool(jev["proven"]) == bool(reviewer["proven"]):
        return {"state": "proven" if reviewer["proven"] else "rejected", "why": reviewer["why"]}
    return {"state": "doubted", "why": reviewer["why"]}


def weigh(connection: sqlite3.Connection, workspace: Any, finding: dict[str, Any]) -> dict[str, Any]:
    """How well one finding is proven: by ``first-hand`` or ``independent`` sources, or ``weak`` with what is missing."""
    return remembered.weighed(connection, finding, lambda: _weigh(connection, workspace, finding))


def prepare(store: Any, workspace: Any, session_id: str, question: str = "", *, max_seconds: float | None = None) -> None:
    """Weigh what is not weighed yet (remembered.py keeps it), before the database is locked for a step that needs it: others go on working meanwhile."""
    import time

    deadline = (time.monotonic() + max_seconds) if max_seconds is not None else None
    with store.reading() as connection:
        for finding in findings.list_findings(connection, session_id, question=question):
            if deadline is not None and time.monotonic() >= deadline:
                break
            weigh(connection, workspace, finding)


def _weigh(connection: sqlite3.Connection, workspace: Any, finding: dict[str, Any]) -> dict[str, Any]:
    sources = []
    for item in finding["evidence"]:
        saved = store.get(connection, workspace, item["evidence_id"], item["revision"], verify=False)
        address = str(saved["source"].get("final_url") or saved["source"].get("url") or "")
        own = trust.own_place(connection, finding["session_id"], address, finding["claim"]) if address and saved["type"] != "CODE" else ""
        sources.append({**trust.judge(connection, saved, finding["about"], own), "key": (item["evidence_id"], item["revision"]),
                        "published": str(saved["source"].get("published") or "")[:10]})
    result: dict[str, Any] = {"sources": sources, "proof": "weak", "missing": "", "old": ""}
    judged = verdicts(connection, finding["session_id"], finding["finding_id"])
    result["judged"] = judged["state"]
    if finding["classification"] in ("UNVERIFIED", "CONTESTED"):
        result["missing"] = "proof" if finding["classification"] == "UNVERIFIED" else "a reason to believe one side"
        return result
    if judged["state"] == "rejected":
        result["missing"] = f"a quote that really proves it ({judged['why']})"
        return result
    good = [s for s in sources if s["level"] != trust.LOW]
    if any(s["first_hand"] and s["level"] == trust.HIGH for s in good):
        result["proof"] = "first-hand"
    else:
        known, unknown = _apart(connection, good)
        if known >= 2 or unknown >= 3:
            result["proof"] = "independent"
        elif not good:
            result["missing"] = "a source that can be trusted for " + trust.ABOUT_WORDS[finding["about"]] + (f" ({sources[0]['why']})" if sources else "")
        else:
            result["missing"] = "a second, independent source, or the owner's own" if finding["about"] != "quality" else "a second, independent test"
    dates = [s["published"] for s in good if s["published"][:4].isdigit()]
    if finding["about"] in DATED and dates and max(dates) < (datetime.now(UTC) - timedelta(days=RECENT_DAYS)).date().isoformat():
        result["old"] = max(dates)
    return result


def _apart(connection: sqlite3.Connection, sources: list[dict[str, Any]]) -> tuple[int, int]:
    """(sources with different, established owners; separate sites with no text in common), each counted up to three: more decides nothing.
    Quotes from one page, or from one site, are one source."""
    one_each = list({s["site"] or s["key"]: s for s in reversed(sources)}.values())
    if len(one_each) < 2:
        return (len(one_each), len(one_each))
    known = separate = 1
    unlike: dict[tuple[int, int], bool | None] = {}
    for b in range(1, len(one_each)):
        for a in range(b):
            unlike[a, b] = trust.same_origin(connection, one_each[a]["key"], one_each[b]["key"])[0]
            known, separate = max(known, 2 if unlike[a, b] is False else 1), max(separate, 2 if unlike[a, b] is not True else 1)
            for c in range(a):
                trio = (unlike[a, b], unlike[c, a], unlike[c, b])
                known, separate = max(known, 3 if all(p is False for p in trio) else 1), max(separate, 3 if all(p is not True for p in trio) else 1)
        if known >= 2 or separate >= 3:
            break  # enough, whatever else there is
    return known, separate


def checks(connection: sqlite3.Connection, workspace: Any, session_id: str, question_id: str) -> dict[str, Any]:
    """``ok``: the scripts have nothing to add. ``solid``: at least something is proven. ``missing``: what the next try has to find."""
    question = plan.find(connection, session_id, question_id)
    rows = findings.list_findings(connection, session_id, question=question_id)
    weighed = [(row, weigh(connection, workspace, row)) for row in rows]
    proven = [row for row, w in weighed if w["proof"] != "weak"]
    missing: list[str] = []
    disputes = [row["finding_id"] for row in rows if row["classification"] == "CONTESTED"]
    if disputes:
        missing.append(f"What is right where sources disagree ({', '.join(disputes)})")
    of_options = _options(connection, session_id, question)
    open_needs = [n for n in needs(connection, workspace, session_id, question, weighed) if not n["met"]]
    if of_options is not None:
        missing += of_options
        if question["aspect"] == "deep":
            missing += [f"Something newer than {w['old']} for {row['finding_id']}" for row, w in weighed if w["old"]]
        solid = bool(proven) or bool(comparison.candidates(connection, session_id))
    else:
        solid = bool(proven)
        if rows and open_needs:
            missing += [f"{n['id']}, {n['text']}" + (f" ({n['why']})" if n["why"] else "") for n in open_needs]
        elif not rows:
            missing.append(f"Everything: nothing is recorded yet. Done when: {question['done_when']}")
        elif not proven:
            missing += [f"{row['finding_id']}: {w['missing']}" for row, w in weighed if w["missing"]] or ["Proof that can be trusted"]
        elif all(w["old"] for row, w in weighed if w["proof"] != "weak"):
            missing.append(f"Something newer: the sources are from {max(w['old'] for _, w in weighed if w['old'])}")
    return {"ok": not missing, "solid": solid, "missing": missing, "findings": len(rows)}


def serves(connection: sqlite3.Connection, session_id: str, question_id: str) -> dict[str, str]:
    """Finding: the need it answers (funnel)."""
    return {d["finding"]: d["need"] for r in connection.execute("SELECT detail_json FROM research_session_event WHERE session_id=? AND event='serves' AND json_extract(detail_json, '$.question')=?",
                                                                (session_id, question_id)) if (d := json.loads(r[0]))}


def needs(connection: sqlite3.Connection, workspace: Any, session_id: str, question: dict[str, Any], weighed: list[tuple[dict[str, Any], dict[str, Any]]] | None = None) -> list[dict[str, Any]]:
    """Each need of a question with whether it is met: one finding for it that a first-hand source, or two independent ones, prove."""
    if not question.get("needs") or not plan.funnel(connection, session_id):
        return []
    if weighed is None:
        weighed = [(row, weigh(connection, workspace, row)) for row in findings.list_findings(connection, session_id, question=question["id"])]
    told, out = serves(connection, session_id, question["id"]), []
    for need in question["needs"]:
        mine = [(row, w) for row, w in weighed if told.get(row["finding_id"]) == need["id"]]
        met = any(w["proof"] != "weak" for _, w in mine)
        out.append({**need, "met": met, "why": "" if met or not mine else f"{mine[-1][0]['finding_id']} needs {mine[-1][1]['missing'] or 'better proof'}"})
    return out


def _options(connection: sqlite3.Connection, session_id: str, question: dict[str, Any]) -> list[str] | None:
    """The finish line of the steps of a comparison (and of finding every competitor); None for any other question."""
    listed, aspect = comparison.candidates(connection, session_id), question["aspect"]
    from dridh.research.question import COMPARES, WIDE

    if aspect == "wide" and question["kind"] in WIDE:
        if len(listed) < 2:
            return [f"Candidates: {len(listed)} found so far (research.candidate for each)"]
        if plan.funnel(connection, session_id):
            if waiting := comparison.not_seen(connection, session_id):
                return [f"{len(waiting)} {LOOKED_AT}"]
            if comparison.fitting(connection, session_id) >= comparison.FITTING:
                return []
            if connection.execute("SELECT 1 FROM research_session_event WHERE session_id=? AND event='list_complete' AND json_extract(detail_json, '$.question')=?", (session_id, question["id"])).fetchone():
                return []
        if connection.execute("SELECT 1 FROM research_task WHERE session_id=? AND question=? AND role='review' AND state='DONE'", (session_id, question["id"])).fetchone():
            return []  # the list was complete and was reviewed: a name that others come across later is added, and opens nothing again
        quiet = comparison.quiet_searches(connection, session_id)
        return [] if quiet >= comparison.QUIET_SEARCHES else [
            f"Is the list complete? {comparison.QUIET_SEARCHES} different searches in a row have to bring no new name; now it is {quiet}. Search again in other words "
            "(another kind of source, another language, \"alternatives to …\"), and add every new name (research.candidate)"]
    if question["kind"] not in COMPARES or aspect not in ("must", "deep"):
        return None
    if aspect == "must":
        if not listed and plan.rounds(connection, session_id):
            return ["An option to check: none is known yet"]
        undecided = [c["name"] for c in listed if c["stage"] == "new"]
        if len(comparison.to_sort(connection, session_id)) > 0:
            return [f"Which of the {len(listed)} options to look into: the best {comparison.rules(connection, session_id)[0]} are chosen first"]
        left = [f"In or out, with the reason (research.decide): {', '.join(undecided)}"] if undecided else []
        short_now = comparison.short_list(connection, session_id)
        in_now = [c for c in listed if c["stage"] == "in"]
        if not undecided and in_now and (not short_now or (plan.funnel(connection, session_id) and len(short_now) < min(2, len(short_now) + len(in_now)))):
            left.append("The short list: the few that fit the person's case best (research.decide with stage short)")
        return left
    if not comparison.short_list(connection, session_id):
        return ["An option on the short list to look at closely: none met every must-have"]
    empty = comparison.missing_cells(connection, session_id)
    return [f"A value, or why there is none (research.cell): {'; '.join(empty[:12])}" + (f" and {len(empty) - 12} more" if len(empty) > 12 else "")] if empty else []
