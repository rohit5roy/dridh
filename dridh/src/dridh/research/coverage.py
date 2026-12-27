"""When a question has enough evidence: the checks a script can do. Whether the quotes really prove the claims, and whether everything in
"done when" is covered, is for the Reviewer and Jev (review.py).

1. every finding quotes words that are on the saved page (findings.py refuses anything else)
2. the source is good enough for this kind of claim (trust.py)
3. one first-hand source, or two independent ones; where the owners are not known, three separate sites
4. no open disagreement
5. recent enough: what a product costs or does, and market figures, within a year
"""

from __future__ import annotations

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


def prepare(store: Any, workspace: Any, session_id: str, question: str = "") -> None:
    """Weigh what is not weighed yet (remembered.py keeps it), before the database is locked for a step that needs it: others go on working meanwhile."""
    with store.reading() as connection:
        for finding in findings.list_findings(connection, session_id, question=question):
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
    if of_options is not None:
        missing += of_options
        if question["aspect"] == "deep":
            missing += [f"Something newer than {w['old']} for {row['finding_id']}" for row, w in weighed if w["old"]]
        solid = bool(proven) or bool(comparison.candidates(connection, session_id))
    else:
        solid = bool(proven)
        if not rows:
            missing.append(f"Everything: nothing is recorded yet. Done when: {question['done_when']}")
        elif not proven:
            missing += [f"{row['finding_id']}: {w['missing']}" for row, w in weighed if w["missing"]] or ["Proof that can be trusted"]
        elif all(w["old"] for row, w in weighed if w["proof"] != "weak"):
            missing.append(f"Something newer: the sources are from {max(w['old'] for _, w in weighed if w['old'])}")
    return {"ok": not missing, "solid": solid, "missing": missing, "findings": len(rows)}


def _options(connection: sqlite3.Connection, session_id: str, question: dict[str, Any]) -> list[str] | None:
    """The finish line of the steps of a comparison (and of finding every competitor); None for any other question."""
    listed, aspect = comparison.candidates(connection, session_id), question["aspect"]
    from dridh.research.question import COMPARES, WIDE

    if aspect == "wide" and question["kind"] in WIDE:
        if len(listed) < 2:
            return [f"Candidates: {len(listed)} found so far (research.candidate for each)"]
        if connection.execute("SELECT 1 FROM research_task WHERE session_id=? AND question=? AND role='review' AND state='DONE'", (session_id, question["id"])).fetchone():
            return []  # the list was complete and was reviewed: a name that others come across later is added, and opens nothing again
        quiet = comparison.quiet_searches(connection, session_id)
        return [] if quiet >= comparison.QUIET_SEARCHES else [
            f"Is the list complete? {comparison.QUIET_SEARCHES} different searches in a row have to bring no new name; now it is {quiet}. Search again in other words "
            "(another kind of source, another language, \"alternatives to …\"), and add every new name (research.candidate)"]
    if question["kind"] not in COMPARES or aspect not in ("must", "deep"):
        return None
    if aspect == "must":
        undecided = [c["name"] for c in listed if c["stage"] == "new"]
        if len(comparison.to_sort(connection, session_id)) > 0:
            return [f"Which of the {len(listed)} options to look into: the best {comparison.BEST} are chosen first"]
        left = [f"In or out, with the reason (research.decide): {', '.join(undecided)}"] if undecided else []
        if not undecided and not comparison.short_list(connection, session_id) and any(c["stage"] == "in" for c in listed):
            left.append("The short list: the few that fit the person's case best (research.decide with stage short)")
        return left
    if not comparison.short_list(connection, session_id):
        return ["An option on the short list to look at closely: none met every must-have"]
    empty = comparison.missing_cells(connection, session_id)
    return [f"A value, or why there is none (research.cell): {'; '.join(empty[:12])}" + (f" and {len(empty) - 12} more" if len(empty) > 12 else "")] if empty else []
