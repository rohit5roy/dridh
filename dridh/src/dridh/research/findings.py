"""Findings, contradictions and the mechanical validation of research (RESEARCH.md §5.3, §5.4, §5.6, §6).

A finding is one claim with a classification and the exact excerpts it relies on, checked when it is written:

=============  ============================================================================================
VERIFIED       at least one cited excerpt, found verbatim in its capture
CORROBORATED   two or more cited excerpts from sources that are independent for this kind of claim (§5.4);
               the analysis that qualified them is stored with the finding
INFERRED       cites its evidence and gives its reasoning
CONTESTED      cites a contradiction record naming the opposing evidence
UNVERIFIED     says why the evidence is insufficient
=============  ============================================================================================

VERIFIED means verified against the captured source, not proven true. Mechanical validation proves what Dridh can
prove (references resolve, excerpts are in their captures, captures match their hashes, required parts are present);
whether an excerpt supports a claim is a person's review.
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
from dridh.research.schema import CLAIM_KINDS, CLASSIFICATIONS, SUPPORT
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

_REF = re.compile(r"^(EV-\d{3,})\.(\d+)(?:@(\d+))?$")
PRUNE_AFTER_DAYS = 30


def _invalid(message: str, *details: str) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details)


def _require_writable(connection: sqlite3.Connection, session_id: str) -> None:
    row = connection.execute("SELECT state FROM research_session WHERE id=?", (session_id,)).fetchone()
    if row is None:
        raise _invalid("No such research session.", session_id)
    if row["state"] != "OPEN":
        raise DridhError(ErrorCode.INVALID_TRANSITION, "Findings can be recorded only in an open research session.",
                         details=(f"{session_id} is {row['state']}",))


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


def _question_id(connection: sqlite3.Connection, session_id: str, question: str | None) -> str | None:
    """A finding names the brief question it answers by its ID (Q1, Q2, ...). Its text is accepted and turned into the
    ID; anything else is refused with the IDs, so every finding counts towards its question."""
    if question is None or not str(question).strip():
        return None
    from dridh.research.sessions import current_plan

    plan = current_plan(connection, session_id) or {}
    ids, texts = plan.get("question_ids") or [], plan.get("questions") or []
    if not ids:  # a plan recorded without a brief: questions are named by their text, as before
        return str(question).strip()
    value = str(question).strip()
    if value in ids:
        return value
    for qid, text in zip(ids, texts, strict=False):
        if value == text:
            return qid
    raise _invalid("A finding names the brief question it answers by its ID.", f"got {value!r}",
                   "questions: " + "; ".join(f"{qid} {text}" for qid, text in zip(ids, texts, strict=False)))


def record_finding(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str, claim: str,
                   classification: str, evidence: list[str], claim_kind: str = "FACT", reasoning: str | None = None,
                   why_unverified: str | None = None, contradiction_id: str | None = None,
                   limitations: list[str] | None = None, assumptions: list[str] | None = None,
                   numbers: list[dict[str, Any]] | None = None, question: str | None = None, support: str | None = None,
                   scope: str | None = None, actor: str) -> dict[str, Any]:
    """Record one finding, checked on write (§5.3). Numbers are checked by the calculator's rules (§5.5)."""
    question = _question_id(connection, session_id, question)
    _require_writable(connection, session_id)
    classification, claim_kind = classification.upper(), claim_kind.upper()
    if classification not in CLASSIFICATIONS:
        raise _invalid("Unknown classification.", classification, f"one of {', '.join(CLASSIFICATIONS)}")
    if claim_kind not in CLAIM_KINDS:
        raise _invalid("Unknown claim kind.", claim_kind, f"one of {', '.join(CLAIM_KINDS)}")
    if not claim.strip():
        raise _invalid("A finding needs a claim.")
    support = _support(classification, support)
    if claim_kind == "ABSENCE" and not (scope or "").strip():
        raise _invalid("A claim that something is absent states where was searched (`scope`): the files, folders or "
                       "patterns, so the reader knows how far the absence is established.")
    cited = [resolve_ref(connection, workspace, ref) for ref in evidence]
    if len({c["ref"] for c in cited}) != len(cited):
        raise _invalid("An excerpt is cited twice.")
    analysis = None
    if classification == "VERIFIED" and not cited:
        raise _invalid("A VERIFIED finding cites at least one excerpt found in its capture.")
    if classification == "CORROBORATED":
        if len({(c["evidence_id"], c["revision"]) for c in cited}) < 2:
            raise _invalid("A CORROBORATED finding cites excerpts from two or more sources.")
        analysis = _corroboration(connection, cited, claim_kind)
        if not analysis["qualifies"]:
            reasons = "; ".join(f"{p['a']} and {p['b']}: {p['reason']}" for p in analysis["pairs"])
            raise _invalid("The cited sources are not independent for this claim, so it cannot be CORROBORATED. "
                           "Record it as VERIFIED (or INFERRED), or cite an independent source.", reasons)
    if classification == "INFERRED" and (not cited or not (reasoning or "").strip()):
        raise _invalid("An INFERRED finding cites its evidence and gives its reasoning.")
    if classification == "CONTESTED":
        row = None if not contradiction_id else connection.execute(
            "SELECT id FROM research_contradiction WHERE session_id=? AND id=?", (session_id, contradiction_id)).fetchone()
        if row is None:
            raise _invalid("A CONTESTED finding cites a contradiction record of this session.", str(contradiction_id))
    if classification == "UNVERIFIED" and not (why_unverified or "").strip():
        raise _invalid("An UNVERIFIED finding says why the evidence is insufficient.")
    checked_numbers = _check_numbers(connection, session_id, numbers or [], cited)
    same = " ".join(claim.split()).casefold()
    for existing in list_findings(connection, session_id):
        if " ".join(existing["claim"].split()).casefold() == same:
            raise _invalid(f"This claim is already recorded as {existing['finding_id']}. To change it, withdraw "
                           f"{existing['finding_id']} with research.finding.withdraw and record the corrected finding.")
    finding_id = _next_id(connection, "research_finding", session_id, "F")
    connection.execute(
        "INSERT INTO research_finding (session_id, id, claim, claim_kind, classification, reasoning, why_unverified, "
        "contradiction_id, limitations_json, assumptions_json, numbers_json, independence_json, question, support, scope, "
        "recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, finding_id, claim.strip(), claim_kind, classification, (reasoning or "").strip() or None,
         (why_unverified or "").strip() or None, contradiction_id if classification == "CONTESTED" else None,
         canonical_json(_texts(limitations)), canonical_json(_texts(assumptions)), canonical_json(checked_numbers),
         canonical_json(analysis) if analysis else None, question, support, (scope or "").strip() or None, actor, utc_now()))
    for ordinal, ref in enumerate(cited, start=1):
        connection.execute("INSERT INTO research_finding_evidence (session_id, finding_id, ordinal, evidence_id, revision, "
                           "excerpt_id) VALUES (?, ?, ?, ?, ?, ?)",
                           (session_id, finding_id, ordinal, ref["evidence_id"], ref["revision"], ref["excerpt_id"]))
    append_ledger(connection, "RESEARCH_FINDING_RECORDED", actor,
                  {"session_id": session_id, "finding_id": finding_id, "classification": classification,
                   "evidence": [c["ref"] for c in cited]})
    return get_finding(connection, session_id, finding_id)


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
    """Every number cites a captured observation among the finding's excerpts, or a calculation of this session (§5.5)."""
    checked = []
    refs = {c["ref"] for c in cited} | {c["ref"].split("@")[0] for c in cited}
    for number in numbers:
        if not isinstance(number, dict) or "value" not in number or "unit" not in number:
            raise _invalid("Every number states its value and unit.")
        observation, calculation = number.get("observation"), number.get("calculation")
        if bool(observation) == bool(calculation):
            raise _invalid("Every number cites exactly one source: a captured observation or a calculation.",
                           json.dumps(number, default=str),
                           'Write it as {"value": ..., "unit": ..., "observation": "EV-NNN.k"} (an excerpt this finding '
                           'cites) or {"value": ..., "unit": ..., "calculation": "CAL-NNN"} (from research.calculate).')
        if observation and observation not in refs:
            raise _invalid("A number's observation must be one of the finding's cited excerpts.", str(observation))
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
    return {
        "finding_id": row["id"], "session_id": session_id, "claim": row["claim"], "claim_kind": row["claim_kind"],
        "classification": row["classification"], "reasoning": row["reasoning"], "why_unverified": row["why_unverified"],
        "contradiction_id": row["contradiction_id"], "limitations": json.loads(row["limitations_json"]),
        "assumptions": json.loads(row["assumptions_json"]), "numbers": json.loads(row["numbers_json"]),
        "independence": json.loads(row["independence_json"]) if row["independence_json"] else None,
        "question": row["question"], "support": row["support"], "scope": row["scope"], "recorded_by": row["recorded_by"], "recorded_at": row["recorded_at"],
        "evidence": [{"ref": f"{r['excerpt_id']}@{r['revision']}", "evidence_id": r["evidence_id"],
                      "revision": r["revision"]} for r in refs],
        "withdrawn": dict(withdrawn) if withdrawn else None,
    }


def list_findings(connection: sqlite3.Connection, session_id: str, *, withdrawn: bool = False) -> list[dict[str, Any]]:
    """The session's findings that count; with `withdrawn=True`, only the withdrawn ones."""
    ids = [r[0] for r in connection.execute(
        "SELECT id FROM research_finding f WHERE session_id=? AND "
        f"{'' if withdrawn else 'NOT '}EXISTS (SELECT 1 FROM research_finding_withdrawal w "
        "WHERE w.session_id=f.session_id AND w.finding_id=f.id) ORDER BY id", (session_id,))]
    return [get_finding(connection, session_id, finding_id) for finding_id in ids]


def list_contradictions(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    return [{"contradiction_id": r["id"], "description": r["description"], "sides": json.loads(r["sides_json"]),
             "recorded_at": r["recorded_at"]}
            for r in connection.execute("SELECT * FROM research_contradiction WHERE session_id=? ORDER BY id", (session_id,))]


def citing_findings(connection: sqlite3.Connection, evidence_id: str, revision: int) -> list[dict[str, str]]:
    """The findings that cite an evidence revision: listed when it becomes SUPERSEDED or STALE (§5.2)."""
    return [{"session_id": r[0], "finding_id": r[1]} for r in connection.execute(
        "SELECT DISTINCT session_id, finding_id FROM research_finding_evidence WHERE evidence_id=? AND revision=? "
        "ORDER BY session_id, finding_id", (evidence_id, revision))]


# ------------------------------------------------------------------------------------------------ validation


def validate(connection: sqlite3.Connection, workspace: WorkspaceInfo, session_id: str) -> dict[str, Any]:
    """Mechanical validation of a session (§3 step 7, §5.6). Problems block the dossier; nothing here judges whether
    an excerpt supports its claim (that is the person's review, which Jev's advisory review may inform but never replaces)."""
    problems: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    def problem(code: str, message: str, subject: str = "") -> None:
        problems.append({"code": code, "subject": subject, "message": message})

    findings = list_findings(connection, session_id)
    if not findings:
        problem("NO_FINDINGS", "The session has no findings.")
    for finding in findings:
        subject = finding["finding_id"]
        for cited in finding["evidence"]:
            try:
                resolve_ref(connection, workspace, cited["ref"])
            except DridhError as exc:
                problem("REFERENCE", f"{cited['ref']}: {exc.message}", subject)
        if finding["classification"] in ("VERIFIED", "CORROBORATED", "INFERRED") and not finding["evidence"]:
            problem("NO_EVIDENCE", "The finding cites no evidence.", subject)
        if finding["classification"] == "CORROBORATED":
            sources = sorted({(c["evidence_id"], c["revision"]) for c in finding["evidence"]})
            again = _corroboration(connection, [{"evidence_id": e, "revision": r} for e, r in sources], finding["claim_kind"])
            if not again["qualifies"]:
                problem("NOT_INDEPENDENT", "The cited sources no longer count as independent.", subject)
        for cited in finding["evidence"]:
            record = evidence_store.get(connection, workspace, cited["evidence_id"], cited["revision"], verify=False)
            if record["uncommitted"]:
                warnings.append({"code": "UNCOMMITTED", "subject": subject,
                                 "message": f"{cited['ref']} is uncommitted code; it is listed under limitations"})
            if record["freshness"]["state"] == "STALE":
                warnings.append({"code": "STALE", "subject": subject, "message": f"{cited['ref']} is stale"})
            if record["succession"] == "SUPERSEDED":
                warnings.append({"code": "SUPERSEDED", "subject": subject,
                                 "message": f"{cited['ref']} is superseded by revision {record['superseded_by']}"})
        if re.search(r"\d", finding["claim"]) and not finding["numbers"] and _has_quantity(finding["claim"]):
            problem("NUMBER_WITHOUT_SOURCE", "The claim states a number but cites no observation or calculation.", subject)
    for contradiction in list_contradictions(connection, session_id):
        if not any(f["contradiction_id"] == contradiction["contradiction_id"] for f in findings):
            warnings.append({"code": "UNUSED_CONTRADICTION", "subject": contradiction["contradiction_id"],
                             "message": "No CONTESTED finding cites this contradiction."})
    return {"session_id": session_id, "ok": not problems, "problems": problems, "warnings": warnings,
            "findings": len(findings), "validated_at": utc_now(), "kind": "mechanical"}


_QUANTITY = re.compile(r"(?<![A-Za-z_\-./])\d+(?:[.,]\d+)?\s*(?:%|percent|ms|s\b|seconds|minutes|hours|days|times|x\b|"
                       r"users|requests|rows|bytes|KB|MB|GB)", re.IGNORECASE)
# A currency code is three capital letters (USD, EUR): matched with case, so "version 2 was" or "in 2024 the" is no quantity.
_CURRENCY = re.compile(r"(?<![A-Za-z_\-./])\d+(?:[.,]\d+)?\s*[A-Z]{3}\b")


def _has_quantity(claim: str) -> bool:
    """A number with a unit or a count in the claim (not an identifier like EV-007, a version or a line number)."""
    return bool(_QUANTITY.search(claim) or _CURRENCY.search(claim))


# ----------------------------------------------------------------------------------------------------- prune


def prune_candidates(connection: sqlite3.Connection, *, now: datetime | None = None) -> list[dict[str, Any]]:
    """Captures eligible for removal (§6): never cited by any finding, and their session closed more than 30 days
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
