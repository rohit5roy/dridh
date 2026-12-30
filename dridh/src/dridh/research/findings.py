"""Findings and disagreements: the rows of each question's evidence table.

=============  ============================================================================================
VERIFIED       the quoted words of a saved source say it
CORROBORATED   the quoted words of two or more independent sources say it
INFERRED       our conclusion from the quotes, with the reasoning
CONTESTED      sources disagree; it names the recorded disagreement
UNVERIFIED     not enough evidence, and why
=============  ============================================================================================

No claim without a quote: a quote is found word for word in what Dridh itself saved, or the finding is refused.
"""

from __future__ import annotations

import itertools
import json
import re
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import evidence as evidence_store
from dridh.research.relationships import independence
from dridh.research.schema import ABOUT, CLAIM_KINDS, CLASSIFICATIONS, SUPPORT
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

_REF = re.compile(r"^(EV-\d{3,})\.(\d+)(?:@(\d+))?$")
PRUNE_AFTER_DAYS = 30


def _invalid(message: str, *details: str, recovery: str | None = None) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details)


def _require_writable(connection: sqlite3.Connection, session_id: str) -> None:
    row = connection.execute("SELECT state FROM research_session WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise _invalid("No such research session.", session_id)
    if row["state"] != "RUNNING":
        raise DridhError(ErrorCode.INVALID_TRANSITION, "Findings are recorded only while the research runs.", details=(f"{session_id} is {row['state'].lower()}",))


def _next_id(connection: sqlite3.Connection, table: str, session_id: str, prefix: str) -> str:
    rows = connection.execute(f"SELECT id FROM {table} WHERE session_id=?", (session_id,)).fetchall()  # noqa: S608
    return f"{prefix}-{max((int(r[0].split('-')[1]) for r in rows), default=0) + 1:03d}"


def resolve_ref(connection: sqlite3.Connection, workspace: WorkspaceInfo, ref: str) -> dict[str, Any]:
    """``EV-007.1`` (the excerpt in the evidence's current revision) or ``EV-007.1@2`` (in revision 2). The capture is
    re-read and re-hashed; the excerpt must be in it verbatim."""
    match = _REF.match(ref.strip())
    if not match:
        raise _invalid("An evidence reference must name an excerpt, like EV-007.1 (or EV-007.1@2 for revision 2).", ref)
    evidence_id, ordinal, revision = match.group(1), int(match.group(2)), match.group(3)
    record = evidence_store.get(connection, workspace, evidence_id, int(revision) if revision else None, with_text=True)
    excerpt = next((e for e in record["excerpts"] if e["id"] == f"{evidence_id}.{ordinal}"), None)
    if excerpt is None:
        raise _invalid("No such excerpt.", ref)
    if excerpt["text"] not in record["text"]:  # get() already checks; kept explicit as the VERIFIED rule
        raise DridhError(ErrorCode.STATE_CORRUPT, "The excerpt is not in its capture.", details=(ref,))
    return {"ref": f"{evidence_id}.{ordinal}@{record['revision']}", "evidence_id": evidence_id,
            "revision": record["revision"], "excerpt_id": excerpt["id"], "uncommitted": record["uncommitted"],
            "type": record["type"]}


def record_contradiction(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str,
                         description: str, sides: list[list[str]], actor: str) -> dict[str, Any]:
    """A contradiction names the opposing evidence: two or more sides, each with at least one excerpt reference."""
    _require_writable(connection, session_id)
    if not description.strip():
        raise _invalid("A contradiction needs a description.")
    if len(sides) < 2 or any(not side for side in sides):
        raise _invalid("A contradiction needs at least two sides, each citing evidence.")
    resolved = [[resolve_ref(connection, workspace, ref)["ref"] for ref in side] for side in sides]
    contradiction_id = _next_id(connection, "research_contradiction", session_id, "C")
    connection.execute("INSERT INTO research_contradiction (session_id, id, description, sides_json, recorded_by, "
                       "recorded_at) VALUES (?, ?, ?, ?, ?, ?)",
                       (session_id, contradiction_id, description.strip(), canonical_json(resolved), actor, utc_now()))
    append_ledger(connection, "RESEARCH_CONTRADICTION_RECORDED", actor,
                  {"session_id": session_id, "contradiction_id": contradiction_id, "sides": resolved})
    return {"contradiction_id": contradiction_id, "session_id": session_id, "description": description.strip(),
            "sides": resolved}


def _corroboration(connection: sqlite3.Connection, cited: list[dict[str, Any]], claim_kind: str) -> dict[str, Any]:
    """The pairwise independence analysis of the cited sources; qualifies when two of them are independent."""
    sources = sorted({(c["evidence_id"], c["revision"]) for c in cited})
    pairs = []
    for a, b in itertools.combinations(sources, 2):
        verdict = independence(connection, a, b, claim_kind)
        pairs.append({"a": f"{a[0]}@{a[1]}", "b": f"{b[0]}@{b[1]}", **verdict})
    qualifying = [p for p in pairs if p["independent"] is True]
    return {"claim_kind": claim_kind, "pairs": pairs, "qualifies": bool(qualifying),
            "qualified_by": qualifying[0] if qualifying else None}


def _own_id(connection: sqlite3.Connection, session_id: str, question: str) -> str:
    """Q1-F1, Q1-F2, ...: a finding is numbered within its question."""
    rows = connection.execute("SELECT id FROM research_finding WHERE session_id=? AND question=?", (session_id, question)).fetchall()
    return f"{question}-F{max((int(r[0].split('-F')[1]) for r in rows), default=0) + 1}"


def record_finding(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, question: str, claim: str, proves: str,
                   about: str, classification: str, quotes: list[dict[str, Any]], claim_kind: str = "FACT", notes: str = "",
                   reasoning: str | None = None, why_unverified: str | None = None, contradiction_id: str | None = None,
                   limitations: list[str] | None = None, assumptions: list[str] | None = None, numbers: list[dict[str, Any]] | None = None,
                   support: str | None = None, scope: str | None = None, actor: str) -> dict[str, Any]:
    """One row of a question's evidence table, checked when it is written: what was found, what it proves, and the exact words of the
    saved source for it (``quotes``: ``[{source: EV-012, words: "..."}]``)."""
    from dridh.research import plan

    _require_writable(connection, session_id)
    plan.find(connection, session_id, question)
    classification, claim_kind, about = classification.upper(), claim_kind.upper(), about.lower()
    for what, given, allowed in (("classification", classification, CLASSIFICATIONS), ("claim_kind", claim_kind, CLAIM_KINDS), ("about", about, ABOUT)):
        if given not in allowed:
            raise _invalid(f"Unknown {what}.", given, f"one of {', '.join(allowed)}")
    if not claim.strip():
        raise _invalid("A finding needs its claim: one plain sentence.")
    if re.search(r"\bparaphrased\s+from\s+(?:the\s+)?source\b", f"{claim} {notes}", re.IGNORECASE):
        raise _invalid("A finding must cite exact words from the source, never a paraphrase labeled as a quote.", claim.strip()[:200],
                       recovery="Copy the exact sentence from the saved source via research.read and state your claim plainly.")
    if re.search(
        r"\bQ\d+(?:'s)?\s+(?:#\d+|answer|finding|MVP|in/out|rationale|headline|table|section|claim|model|channel|gates?|must|should|needs?\s+to)\b"
        r"|\b(?:must|should)\s+be\s+(?:reworded|rewritten|aligned\s+with|reconciled\s+with|removed\s+from\s+the\s+(?:report|dossier))\b"
        r"|\b(?:CAL|EV|EST|D)-\d{2,}\b",
        claim,
        re.IGNORECASE,
    ):
        raise _invalid("A finding states a fact about the subject, not an internal edit instruction or record ID.", claim.strip()[:200],
                       recovery="Record the corrected factual claim plainly (without Q/CAL/EV IDs or 'must be reworded' directives) and withdraw any superseded finding via research.withdraw.")
    if not proves.strip():
        raise _invalid("A finding says what it proves: what follows from it for the question.")
    support = _support(classification, support)
    if claim_kind == "ABSENCE" and not (scope or "").strip():
        raise _invalid("A claim that something is absent states where was searched (`scope`): the files, folders, pages or searches, so the "
                       "reader knows how far the absence is established.")
    if claim_kind != "ABSENCE" and classification != "UNVERIFIED" and _ABSENT.search(claim):
        raise _invalid("This says that something is not there. No quote can prove that: say where you looked.", claim.strip()[:200],
                       recovery='Send it again with claim_kind "ABSENCE" and `scope`: the files, pages or searches you went through. Quote the place where it would stand (the file or page you read), so that anyone can check.')
    cited: list[dict[str, Any]] = []
    for item in quotes:
        found = evidence_store.quote(connection, workspace, str(item.get("source") or ""), str(item.get("words") or ""))
        if found["ref"] not in {c["ref"] for c in cited}:
            cited.append(found)
    if claim_kind == "ABSENCE" and not cited and classification != "UNVERIFIED":
        raise _invalid("Quote the place where it would stand if it were there: the file or page you read.", 'quotes: [{"source": "EV-012", "words": "..."}]',
                       recovery="Send it again with some of its words (research.read shows them). The claim, claim_kind and scope can stay as they are.")
    if classification in ("VERIFIED", "INFERRED", "CORROBORATED") and not cited:
        raise _invalid("No claim without a quote: give the source and its exact words.", 'quotes: [{"source": "EV-012", "words": "..."}]')
    analysis, instead = None, ""
    if classification == "CORROBORATED":
        if len({(c["evidence_id"], c["revision"]) for c in cited}) < 2:
            raise _invalid("CORROBORATED needs the words of two or more sources.")
        analysis = _corroboration(connection, cited, claim_kind)
        if not analysis["qualifies"]:
            instead = "VERIFIED, because these sources are not independent and count as one: " + "; ".join(f"{p['a']} and {p['b']}: {p['reason']}" for p in analysis["pairs"])
            classification, analysis = "VERIFIED", None  # together they count as one source: kept as what it is, instead of asking for the same thing again
    if classification == "INFERRED" and not (reasoning or "").strip():
        raise _invalid("An INFERRED finding gives its reasoning: how it follows from the quotes.")
    if classification == "CONTESTED" and (not contradiction_id or connection.execute(
            "SELECT 1 FROM research_contradiction WHERE session_id=? AND id=?", (session_id, contradiction_id)).fetchone() is None):
        raise _invalid("A CONTESTED finding names the disagreement (research.disagree gives its C number).", str(contradiction_id))
    if classification == "UNVERIFIED" and not (why_unverified or "").strip():
        raise _invalid("An UNVERIFIED finding says why the evidence is not enough.")
    checked_numbers = _check_numbers(connection, session_id, numbers or [], cited)
    if classification != "UNVERIFIED" and not (about == "code" and classification == "INFERRED"):  # what was counted in the code is no quote
        _stated(claim, cited, checked_numbers)
    same = " ".join(claim.split()).casefold()
    for existing in list_findings(connection, session_id):
        if existing["question"] == question and " ".join(existing["claim"].split()).casefold() == same:
            if existing["classification"] == classification and {(e["evidence_id"], e["ref"].split("@")[0]) for e in existing["evidence"]} == {(c["evidence_id"], c["excerpt_id"]) for c in cited}:
                return existing  # sent twice: it stands already
            raise _invalid(f"This is recorded already as {existing['finding_id']}. To change it, withdraw {existing['finding_id']} and record it again.")
    finding_id = _own_id(connection, session_id, question)
    connection.execute(
        "INSERT INTO research_finding (session_id, id, question, claim, proves, about, notes, claim_kind, classification, reasoning, why_unverified, "
        "contradiction_id, limitations_json, assumptions_json, numbers_json, independence_json, support, scope, recorded_by, recorded_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, finding_id, question, claim.strip(), proves.strip(), about, " ".join(notes.split()), claim_kind, classification,
         (reasoning or "").strip() or None, (why_unverified or "").strip() or None, contradiction_id if classification == "CONTESTED" else None,
         canonical_json(_texts(limitations)), canonical_json(_texts(assumptions)), canonical_json(checked_numbers),
         canonical_json(analysis) if analysis else None, support, (scope or "").strip() or None, actor, utc_now()))
    for ordinal, ref in enumerate(cited, start=1):
        connection.execute("INSERT INTO research_finding_evidence (session_id, finding_id, ordinal, evidence_id, revision, "
                           "excerpt_id) VALUES (?, ?, ?, ?, ?, ?)",
                           (session_id, finding_id, ordinal, ref["evidence_id"], ref["revision"], ref["excerpt_id"]))
    append_ledger(connection, "RESEARCH_FINDING_RECORDED", actor,
                  {"session_id": session_id, "finding_id": finding_id, "classification": classification, "evidence": [c["ref"] for c in cited]})
    return {**get_finding(connection, session_id, finding_id), **({"kept_as": instead} if instead else {})}


def withdraw_finding(connection: sqlite3.Connection, *, session_id: str, finding_id: str, reason: str,
                     actor: str) -> dict[str, Any]:
    """Withdraw a wrong finding: it stays in the record with its reason, and no longer counts anywhere (validation,
    the dossier's findings, hand-off). Findings themselves are never edited or deleted."""
    _require_writable(connection, session_id)
    if not (reason or "").strip():
        raise _invalid("A withdrawal says why the finding is withdrawn.")
    finding = get_finding(connection, session_id, finding_id)
    if finding["withdrawn"]:
        raise _invalid(f"{finding_id} is already withdrawn.")
    connection.execute("INSERT INTO research_finding_withdrawal (session_id, finding_id, reason, withdrawn_by, "
                       "withdrawn_at) VALUES (?, ?, ?, ?, ?)", (session_id, finding_id, reason.strip(), actor, utc_now()))
    append_ledger(connection, "RESEARCH_FINDING_WITHDRAWN", actor,
                  {"session_id": session_id, "finding_id": finding_id, "reason": reason.strip()})
    return get_finding(connection, session_id, finding_id)


_SUPPORT_FOR = {  # how well the cited evidence must support a claim of each classification, the default first
    "VERIFIED": ("DIRECT",), "CORROBORATED": ("DIRECT",), "INFERRED": ("INDIRECT", "PARTIAL"),
    "CONTESTED": ("CONTRADICTORY",), "UNVERIFIED": ("NONE", "PARTIAL"),
}


def _support(classification: str, support: str | None) -> str:
    """Support says how well the cited evidence substantiates the claim, apart from what kind of knowledge it is. A
    claim the evidence only partly or indirectly supports cannot be VERIFIED or CORROBORATED."""
    allowed = _SUPPORT_FOR[classification]
    if support is None:
        return allowed[0]
    support = support.upper()
    if support not in SUPPORT:
        raise _invalid("Unknown support.", support, f"one of {', '.join(SUPPORT)}")
    if support not in allowed:
        hint = ("record it INFERRED, with the reasoning" if classification in ("VERIFIED", "CORROBORATED")
                else f"use {' or '.join(allowed)}")
        raise _invalid(f"A {classification} finding cannot have {support} support: {hint}.")
    return support


def _texts(value: Any) -> list[str]:
    """A list of texts; one text given on its own is one item, never split into characters."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(item) for item in value]


def _check_numbers(connection: sqlite3.Connection, session_id: str, numbers: list[dict[str, Any]],
                   cited: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every number cites a captured observation among the finding's excerpts, or a calculation of this session."""
    from dridh.research.calculator import written_out

    checked = []
    refs = {c["ref"] for c in cited} | {c["ref"].split("@")[0] for c in cited}
    for number in numbers:
        if not isinstance(number, dict) or "value" not in number or "unit" not in number:
            raise _invalid("Every number states its value and unit.")
        written_out(str(number["unit"]))
        observation, calculation = number.get("observation"), number.get("calculation")
        if bool(observation) == bool(calculation):
            raise _invalid("Every number cites exactly one source: a captured observation or a calculation.",
                           json.dumps(number, default=str),
                           'Write it as {"value": ..., "unit": ..., "observation": 1} (the first quote of this finding) or '
                           '{"value": ..., "unit": ..., "calculation": "CAL-NNN"} (from research.calculate).')
        if observation and str(observation).isdigit() and 1 <= int(observation) <= len(cited):
            observation = cited[int(observation) - 1]["ref"]
            number = {**number, "observation": observation}
        if observation and observation not in refs:
            raise _invalid("A number's observation must be one of the finding's quotes.", str(observation))
        if calculation:
            from dridh.research.calculator import check_number_against_calculation

            check_number_against_calculation(connection, session_id, number)
        checked.append(number)
    return checked


def get_finding(connection: sqlite3.Connection, session_id: str, finding_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT * FROM research_finding WHERE session_id=? AND id=?", (session_id, finding_id)).fetchone()
    if row is None:
        raise _invalid("No such finding.", f"{session_id} {finding_id}")
    withdrawn = connection.execute("SELECT reason, withdrawn_by, withdrawn_at FROM research_finding_withdrawal "
                                   "WHERE session_id=? AND finding_id=?", (session_id, finding_id)).fetchone()
    refs = connection.execute("SELECT evidence_id, revision, excerpt_id FROM research_finding_evidence WHERE session_id=? "
                              "AND finding_id=? ORDER BY ordinal", (session_id, finding_id)).fetchall()
    return _finding(row, refs, withdrawn)


def _finding(row: sqlite3.Row, refs: list[sqlite3.Row], withdrawn: sqlite3.Row | None) -> dict[str, Any]:
    return {
        "finding_id": row["id"], "session_id": row["session_id"], "question": row["question"], "claim": row["claim"], "proves": row["proves"],
        "about": row["about"], "notes": row["notes"], "claim_kind": row["claim_kind"],
        "classification": row["classification"], "reasoning": row["reasoning"], "why_unverified": row["why_unverified"],
        "contradiction_id": row["contradiction_id"], "limitations": json.loads(row["limitations_json"]),
        "assumptions": json.loads(row["assumptions_json"]), "numbers": json.loads(row["numbers_json"]),
        "independence": json.loads(row["independence_json"]) if row["independence_json"] else None,
        "support": row["support"], "scope": row["scope"], "recorded_by": row["recorded_by"], "recorded_at": row["recorded_at"],
        "evidence": [{"ref": f"{r['excerpt_id']}@{r['revision']}", "evidence_id": r["evidence_id"],
                      "revision": r["revision"]} for r in refs],
        "withdrawn": {k: withdrawn[k] for k in ("reason", "withdrawn_by", "withdrawn_at")} if withdrawn else None,
    }


def list_findings(connection: sqlite3.Connection, session_id: str, *, question: str = "", withdrawn: bool = False) -> list[dict[str, Any]]:
    """The session's findings that count, or those of one question; with `withdrawn=True`, only the withdrawn ones."""
    gone = {r["finding_id"]: r for r in connection.execute("SELECT finding_id, reason, withdrawn_by, withdrawn_at FROM research_finding_withdrawal WHERE session_id=?", (session_id,))}
    refs: dict[str, list[sqlite3.Row]] = {}
    for r in connection.execute("SELECT e.finding_id, e.evidence_id, e.revision, e.excerpt_id FROM research_finding_evidence e JOIN research_finding f ON f.session_id=e.session_id "
                                "AND f.id=e.finding_id WHERE e.session_id=? AND (?='' OR f.question=?) ORDER BY e.finding_id, e.ordinal", (session_id, question, question)):
        refs.setdefault(r["finding_id"], []).append(r)
    return [_finding(row, refs.get(row["id"], []), gone.get(row["id"])) for row in connection.execute(
        "SELECT * FROM research_finding WHERE session_id=? AND (?='' OR question=?) ORDER BY rowid", (session_id, question, question)) if (row["id"] in gone) == withdrawn]


def list_contradictions(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [{"contradiction_id": r["id"], "description": r["description"], "sides": json.loads(r["sides_json"]),
             "recorded_at": r["recorded_at"]}
            for r in connection.execute("SELECT * FROM research_contradiction WHERE session_id=? ORDER BY id", (session_id,))]


_ABSENT = re.compile(r"^(?:no|none|nothing|nobody|nowhere)\b|\bthere (?:is|are) (?:no|none|nothing)\b|\bno other\b|\bonly caller", re.IGNORECASE)  # "refund() takes no key" is seen in its words
_QUANTITY = re.compile(r"(?<![A-Za-z_\-./])\d+(?:[.,]\d+)?\s*(?:%|percent|ms|s\b|seconds|minutes|hours|days|times|x\b|"
                       r"users|requests|rows|bytes|KB|MB|GB)", re.IGNORECASE)
# A currency code is three capital letters (USD, EUR): matched with case, so "version 2 was" or "in 2024 the" is no quantity.
_CURRENCY = re.compile(r"(?<![A-Za-z_\-./])\d+(?:[.,]\d+)?\s*[A-Z]{3}\b")


def _stated(claim: str, cited: list[dict[str, Any]], numbers: list[dict[str, Any]]) -> None:
    """An amount in the claim ("300 ms", "40 USD") is in its quotes, or Dridh calculated it."""
    words = {_digits(found) for item in cited for found in re.findall(r"\d[\d.,]*", item["text"])}
    known = words | {_digits(str(n["value"])) for n in numbers} | {_digits(f"{float(word) * 100:.6f}") for word in words if re.fullmatch(r"0\.\d+", word)}  # 0.029 is 2.9 percent
    missing = [m.group(0).strip() for pattern in (_QUANTITY, _CURRENCY) for m in pattern.finditer(claim) if _digits(re.findall(r"\d[\d.,]*", m.group(0))[0]) not in known]
    if missing:
        raise _invalid("An amount in the claim is not in its quotes.", *missing, recovery="Quote the words that state it, or let Dridh work it out (research.calculate) and name the calculation in `numbers`.")


def _digits(number: str) -> str:
    plain = number.rstrip(".,").replace(",", "")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


# ----------------------------------------------------------------------------------------------------- prune


def prune_candidates(connection: sqlite3.Connection, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Captures eligible for removal: never cited by any finding, and their session closed more than 30 days
    ago. A capture shared by an ineligible revision is kept."""
    cutoff = (now or datetime.now(UTC)) - timedelta(days=PRUNE_AFTER_DAYS)
    pruned = {r[0] for r in connection.execute("SELECT content_sha256 FROM research_capture_pruned")}
    by_digest: dict[str, list[tuple[str, int, bool]]] = {}
    for row in connection.execute(
            "SELECT r.evidence_id, r.revision, r.content_sha256, s.state, s.closed_at, "
            "EXISTS (SELECT 1 FROM research_finding_evidence f WHERE f.evidence_id = r.evidence_id) AS cited "
            "FROM research_evidence_revision r JOIN research_session s ON s.id = r.session_id"):
        closed = row["closed_at"] and row["state"] == "CLOSED" and datetime.fromisoformat(row["closed_at"]) < cutoff
        by_digest.setdefault(row["content_sha256"], []).append(
            (row["evidence_id"], row["revision"], bool(closed) and not row["cited"]))
    return [{"content_sha256": digest, "revisions": [f"{e}@{r}" for e, r, _ in entries]}
            for digest, entries in sorted(by_digest.items())
            if digest not in pruned and all(eligible for _, _, eligible in entries)]


def prune(connection: sqlite3.Connection, workspace: WorkspaceInfo, candidates: list[dict[str, Any]], actor: str) -> dict[str, Any]:
    """Record the listed captures as pruned. Call inside a transaction, then :func:`remove_pruned` after it commits:
    the stored text goes only once the record of its removal is durable. Evidence records stay (immutable history)."""
    eligible = {c["content_sha256"] for c in prune_candidates(connection)}
    removed = []
    for candidate in candidates:
        digest = candidate["content_sha256"]
        if digest not in eligible:
            raise _invalid("A capture is no longer eligible for pruning; nothing was removed.", digest)
    for candidate in candidates:
        digest = candidate["content_sha256"]
        connection.execute("INSERT INTO research_capture_pruned (content_sha256, pruned_by, pruned_at) VALUES (?, ?, ?)",
                           (digest, actor, utc_now()))
        removed.append(digest)
    if removed:
        append_ledger(connection, "RESEARCH_CAPTURES_PRUNED", actor, {"content_sha256": removed})
    return {"removed": removed}


def remove_pruned(workspace: WorkspaceInfo, digests: list[str]) -> None:
    for digest in digests:
        Path(evidence_store.blobs_dir(workspace) / digest).unlink(missing_ok=True)
    from dridh.research import dossier

    dossier.remove_texts(workspace, digests)
