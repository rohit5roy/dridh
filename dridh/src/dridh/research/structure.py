"""What arranges the readable report (RESEARCH-REPORT-FORMATS.md, "What Dridh needs to record"): what a finding is about,
how findings relate, estimates with named scenarios, and what kind of source a capture is.

All are records like the rest of research: immutable rows, checked on write. None of them is evidence or changes what a
finding says; they only say where it belongs in the report.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research.schema import FINDING_RELATIONS, FINDING_TAG_KINDS, SOURCE_TIERS
from dridh.state.store import append_ledger, canonical_json, utc_now

SCENARIOS = ("low", "mid", "high")


def _invalid(message: str, *details: str) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details)


def _finding_exists(connection: sqlite3.Connection, session_id: str, finding_id: str) -> None:
    if connection.execute("SELECT 1 FROM research_finding WHERE session_id=? AND id=?", (session_id, finding_id)).fetchone() is None:
        raise _invalid("No such finding in this session.", finding_id)


def tag(connection: sqlite3.Connection, session_id: str, finding_id: str, tags: list[dict[str, Any]], actor: str) -> dict[str, Any]:
    """``research.finding.tag``: what a finding is about (an option, a criterion, a component, a step, a theme)."""
    _finding_exists(connection, session_id, finding_id)
    added = []
    for item in tags:
        kind, value = str(item.get("kind", "")), str(item.get("value", "")).strip()
        if kind not in FINDING_TAG_KINDS or not value:
            raise _invalid("Each tag has a kind and a value.", f"kinds: {', '.join(FINDING_TAG_KINDS)}")
        connection.execute("INSERT OR IGNORE INTO research_finding_tag (session_id, finding_id, kind, value) VALUES (?, ?, ?, ?)",
                           (session_id, finding_id, kind, value[:120]))
        added.append({"kind": kind, "value": value[:120]})
    append_ledger(connection, "RESEARCH_FINDING_TAGGED", actor, {"session_id": session_id, "finding_id": finding_id, "tags": len(added)})
    return {"finding_id": finding_id, "tags": tags_of(connection, session_id).get(finding_id, [])}


def link(connection: sqlite3.Connection, session_id: str, source: str, target: str, relation: str, actor: str) -> dict[str, Any]:
    """``research.finding.link``: one finding causes, contradicts, supports or supersedes another."""
    if relation not in FINDING_RELATIONS:
        raise _invalid("Unknown relation.", f"one of {', '.join(FINDING_RELATIONS)}")
    if source == target:
        raise _invalid("A finding cannot be linked to itself.")
    _finding_exists(connection, session_id, source)
    _finding_exists(connection, session_id, target)
    connection.execute("INSERT OR IGNORE INTO research_finding_link (session_id, from_finding, to_finding, relation, recorded_by, "
                       "recorded_at) VALUES (?, ?, ?, ?, ?, ?)", (session_id, source, target, relation, actor, utc_now()))
    append_ledger(connection, "RESEARCH_FINDING_LINKED", actor, {"session_id": session_id, "from": source, "to": target, "relation": relation})
    return {"from": source, "to": target, "relation": relation}


def estimate(connection: sqlite3.Connection, session_id: str, record: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.estimate``: one metric with named scenarios (low, mid, high), each a calculation of this session in the
    same unit. A later estimate of the same thing supersedes an earlier one, with the reason, so two inconsistent sets
    of numbers are never both shown as current."""
    from dridh.research.calculator import get_calculation, parse_unit
    from dridh.research.findings import _next_id

    metric, unit = str(record.get("metric", "")).strip(), str(record.get("unit", "")).strip()
    scenarios = record.get("scenarios") or {}
    if not metric or not unit:
        raise _invalid("An estimate names its metric and unit.")
    if not isinstance(scenarios, dict) or not scenarios or set(scenarios) - set(SCENARIOS):
        raise _invalid("An estimate's scenarios are low, mid and/or high, each a calculation (CAL-NNN).")
    for name, calculation_id in scenarios.items():
        stored = get_calculation(connection, session_id, str(calculation_id))
        if parse_unit(str(stored["output"]["unit"])) != parse_unit(unit):
            raise _invalid("Every scenario of an estimate is in its unit.", f"{name}: {calculation_id} is in {stored['output']['unit']}")
    supersedes = record.get("supersedes")
    if supersedes:
        if connection.execute("SELECT 1 FROM research_estimate WHERE session_id=? AND id=?", (session_id, supersedes)).fetchone() is None:
            raise _invalid("No such estimate to supersede.", str(supersedes))
        if not str(record.get("reason", "")).strip():
            raise _invalid("Say why the earlier estimate is superseded (reason).")
    estimate_id = _next_id(connection, "research_estimate", session_id, "EST")
    connection.execute("INSERT INTO research_estimate (session_id, id, metric, unit, scenarios_json, supersedes, reason, recorded_by, "
                       "recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (session_id, estimate_id, metric[:200], unit, canonical_json({k: str(v) for k, v in scenarios.items()}),
                        supersedes, str(record.get("reason") or "").strip() or None, actor, utc_now()))
    append_ledger(connection, "RESEARCH_ESTIMATE_RECORDED", actor, {"session_id": session_id, "estimate_id": estimate_id})
    return {"estimate_id": estimate_id, "metric": metric, "unit": unit, "scenarios": scenarios, "supersedes": supersedes}


def tier(connection: sqlite3.Connection, session_id: str, evidence_id: str, value: str, actor: str) -> dict[str, Any]:
    """``research.source.tier``: what kind of source a capture is, as judged by the Researcher (the latest record wins)."""
    if value not in SOURCE_TIERS:
        raise _invalid("Unknown source tier.", f"one of {', '.join(SOURCE_TIERS)}")
    base = evidence_id.split("@")[0].split(".")[0]
    if connection.execute("SELECT 1 FROM research_evidence_revision WHERE evidence_id=?", (base,)).fetchone() is None:
        raise _invalid("No such evidence.", evidence_id)
    connection.execute("INSERT INTO research_source_tier (session_id, evidence_id, tier, recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?)",
                       (session_id, base, value, actor, utc_now()))
    return {"evidence_id": base, "tier": value}


def tags_of(connection: sqlite3.Connection, session_id: str) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {}
    for row in connection.execute("SELECT finding_id, kind, value FROM research_finding_tag WHERE session_id=? ORDER BY finding_id, kind, value",
                                  (session_id,)):
        out.setdefault(row[0], []).append({"kind": row[1], "value": row[2]})
    return out


def links_of(connection: sqlite3.Connection, session_id: str) -> list[dict[str, str]]:
    return [{"from": r[0], "to": r[1], "relation": r[2]} for r in connection.execute(
        "SELECT from_finding, to_finding, relation FROM research_finding_link WHERE session_id=? ORDER BY from_finding, to_finding",
        (session_id,))]


def estimates_of(connection: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """Current estimates (not superseded), each with its scenarios' calculations."""
    from dridh.research.calculator import get_calculation

    rows = connection.execute("SELECT * FROM research_estimate WHERE session_id=? ORDER BY id", (session_id,)).fetchall()
    superseded = {r["supersedes"] for r in rows if r["supersedes"]}
    out = []
    for row in rows:
        stored = json.loads(row["scenarios_json"])
        scenarios = {name: stored[name] for name in SCENARIOS if name in stored}  # low, mid, high: in reading order
        out.append({"estimate_id": row["id"], "metric": row["metric"], "unit": row["unit"], "supersedes": row["supersedes"],
                    "reason": row["reason"], "current": row["id"] not in superseded,
                    "scenarios": {name: {"calculation": cal, "output": get_calculation(connection, session_id, cal)["output"]}
                                  for name, cal in scenarios.items()}})
    return out


def tiers_of(connection: sqlite3.Connection, session_id: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for row in connection.execute("SELECT evidence_id, tier FROM research_source_tier WHERE session_id=? ORDER BY id", (session_id,)):
        out[row[0]] = row[1]
    return out


def snapshot(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    """All of it, for the dossier JSON (and from there the report)."""
    return {"tags": tags_of(connection, session_id), "links": links_of(connection, session_id),
            "estimates": estimates_of(connection, session_id), "tiers": tiers_of(connection, session_id)}
