"""How well each agreed research question is answered, from the records alone.

One finding attached to a question is not an answer. Dridh works out each question's state from what was recorded:

* ``CONTRADICTED``: a contested finding, a ``contradicts`` link between its findings, or a recorded contradiction whose
  evidence its findings cite.
* ``UNANSWERED``: no verified, corroborated or inferred finding.
* ``PARTIAL``: it rests only on inferred findings, or some of its findings are not confirmed.
* ``ANSWERED``: verified or corroborated findings, and nothing above.

The report writer may say a question is answered *less* well than the records show (partial, unanswered, or blocked
when it could not be investigated), with what is missing or why; it can never say it is answered better. ``BLOCKED``
comes only from the writer, because only the research knows a source was out of reach.
"""

from __future__ import annotations

from typing import Any

STATES = ("ANSWERED", "PARTIAL", "CONTRADICTED", "UNANSWERED", "BLOCKED")
WORDS = {"ANSWERED": "Answered", "PARTIAL": "Partly answered", "CONTRADICTED": "Contradicted", "UNANSWERED": "Not answered",
         "BLOCKED": "Blocked"}
STRONG = ("VERIFIED", "CORROBORATED")
RESOLVING = ("VERIFIED", "CORROBORATED", "INFERRED")
# What a writer may declare, by the state the records give: only ever lower, never higher.
LOWER = {"ANSWERED": {"PARTIAL", "UNANSWERED"}, "PARTIAL": {"PARTIAL", "UNANSWERED", "BLOCKED"},
         "UNANSWERED": {"UNANSWERED", "BLOCKED"}, "CONTRADICTED": set()}


def questions(dossier: dict[str, Any]) -> list[tuple[str, str]]:
    """(id, text) of each agreed question, Q1, Q2, ... unless the brief numbered them."""
    plan = dossier.get("plan") or {}
    texts = list(plan.get("questions") or [])
    ids = list(plan.get("question_ids") or [])
    return [(ids[i] if i < len(ids) else f"Q{i + 1}", str(text)) for i, text in enumerate(texts)]


def _about(finding: dict[str, Any], qid: str, text: str, index: int) -> bool:
    return finding.get("question") in (qid, text, f"Q{index}")


def of_records(dossier: dict[str, Any], structure: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Each question's state from the records: id, text, state, findings that bear on it, and why it is not answered."""
    structure = structure if structure is not None else (dossier.get("structure") or {})
    findings = dossier.get("findings") or []
    links = structure.get("links") or []
    contradictions = dossier.get("contradictions") or []
    out = []
    for index, (qid, text) in enumerate(questions(dossier), start=1):
        mine = [f for f in findings if _about(f, qid, text, index)]
        ids = {f["finding_id"] for f in mine}
        cited = {str(e.get("ref", "")).split("@")[0] for f in mine for e in f.get("evidence") or []}
        contested = sorted(f["finding_id"] for f in mine if f["classification"] == "CONTESTED")
        linked = sorted({f"{link['from']} and {link['to']}" for link in links
                         if link.get("relation") == "contradicts" and (link["from"] in ids or link["to"] in ids)})
        disputes = sorted(c["contradiction_id"] for c in contradictions
                          if any(str(ref).split("@")[0] in cited for side in c.get("sides") or [] for ref in side))
        resolving = sorted(f["finding_id"] for f in mine if f["classification"] in RESOLVING)
        strong = [f for f in mine if f["classification"] in STRONG]
        unconfirmed = sorted(f["finding_id"] for f in mine if f["classification"] == "UNVERIFIED")
        if contested or linked or disputes:
            state = "CONTRADICTED"
            why = "; ".join(x for x in (f"contested: {', '.join(contested)}" if contested else "",
                                        f"contradict each other: {', '.join(linked)}" if linked else "",
                                        f"recorded contradiction {', '.join(disputes)}" if disputes else "") if x)
        elif not resolving:
            state, why = "UNANSWERED", ("only unconfirmed findings: " + ", ".join(unconfirmed)) if unconfirmed else "no finding answers it"
        elif not strong:
            state, why = "PARTIAL", "it rests only on inferred findings"
        elif unconfirmed:
            state, why = "PARTIAL", "part of it is not confirmed: " + ", ".join(unconfirmed)
        else:
            state, why = "ANSWERED", ""
        out.append({"id": qid, "text": text, "state": state, "findings": resolving, "why": why})
    return out


def declared(records: list[dict[str, Any]], said: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The records' coverage with the writer's own (lower) statements applied, and every problem with them."""
    problems: list[str] = []
    by_id = {row["id"]: dict(row, missing="", said_why="") for row in records}
    for index, item in enumerate(said):
        where = f"coverage[{index}]"
        qid, state = str(item.get("question", "")), str(item.get("state", "")).upper()
        row = by_id.get(qid)
        if row is None:
            problems.append(f"{where}.question: {qid or 'missing'} is not an agreed question ({', '.join(by_id) or 'none'})")
            continue
        if state not in ("PARTIAL", "UNANSWERED", "BLOCKED"):
            problems.append(f"{where}.state: partial, unanswered or blocked")
            continue
        if state not in LOWER.get(row["state"], set()):
            problems.append(f"{where}: the records show {qid} as {WORDS[row['state']].lower()}"
                            + (f" ({row['why']})" if row["why"] else "") + f"; it cannot be reported as {WORDS[state].lower()}")
            continue
        missing, why = str(item.get("missing", "")).strip(), str(item.get("why", "")).strip()
        if state == "PARTIAL" and not missing:
            problems.append(f"{where}.missing: say what part of {qid} is not answered")
            continue
        if state in ("BLOCKED", "UNANSWERED") and not why:
            problems.append(f"{where}.why: say why {qid} could not be answered")
            continue
        row.update(state=state, missing=missing, said_why=why)
    return list(by_id.values()), problems
