"""What arranges the readable report (RESEARCH-REPORT-FORMATS.md, "What Dridh needs to record"): what a finding is about,
how findings relate, estimates with named scenarios, and what kind of source a capture is.

All are records like the rest of research: immutable rows, checked on write. None of them is evidence or changes what a
finding says; they only say where it belongs in the report.
"""

from __future__ import annotations

import json
import re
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
    estimate_detail(connection, session_id, estimate_id, record, unit, actor, scenarios=scenarios)
    return {"estimate_id": estimate_id, "metric": metric, "unit": unit, "scenarios": scenarios, "supersedes": supersedes,
            "parts": record.get("parts") or None, "years": record.get("years") or None}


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
            "estimates": estimates_of(connection, session_id), "tiers": tiers_of(connection, session_id),
            "charts": charts_of(connection, session_id)}


# ---------------------------------------------------------------------------------------------- what further charts need

DATE = re.compile(r"^\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$")


def _claim(connection: sqlite3.Connection, session_id: str, finding_id: str) -> str:
    row = connection.execute("SELECT claim FROM research_finding WHERE session_id=? AND id=?", (session_id, finding_id)).fetchone()
    if row is None:
        raise _invalid("No such finding in this session.", finding_id)
    return str(row[0])


def _cited(connection: sqlite3.Connection, session_id: str, item: dict[str, Any], where: str, *, required: bool = True) -> list[str]:
    found = [str(f) for f in (item.get("findings") or [])]
    if required and not found:
        raise _invalid(f"{where} cites the findings it rests on (findings: [F-001, ...]).")
    for finding_id in found:
        _finding_exists(connection, session_id, finding_id)
    return found


def _store(connection: sqlite3.Connection, session_id: str, kind: str, data: dict[str, Any], actor: str, subject: str = "") -> dict[str, Any]:
    row = connection.execute("SELECT MAX(revision) FROM research_chart_record WHERE session_id=? AND kind=? AND subject=?",
                             (session_id, kind, subject)).fetchone()
    revision = int(row[0] or 0) + 1
    connection.execute("INSERT INTO research_chart_record (session_id, kind, subject, revision, data_json, recorded_by, recorded_at) "
                       "VALUES (?, ?, ?, ?, ?, ?, ?)", (session_id, kind, subject, revision, canonical_json(data), actor, utc_now()))
    append_ledger(connection, "RESEARCH_CHART_RECORDED", actor, {"session_id": session_id, "kind": kind, "subject": subject,
                                                                 "revision": revision})
    return {"session_id": session_id, "kind": kind, "subject": subject or None, "revision": revision}


def phases(connection: sqlite3.Connection, session_id: str, record: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.phases``: the phases of a plan or roadmap, each with dates or a length in days and the phases it follows.
    Drawn as a Gantt chart and a dependency diagram. Phases the research proposes are marked as a proposal; phases a
    source states cite the findings that say so."""
    items = record.get("phases") or []
    if not isinstance(items, list) or not items:
        raise _invalid("Record at least one phase.")
    ids: list[str] = []
    out = []
    for index, phase in enumerate(items):
        where = f"phases[{index}]"
        pid, name = str(phase.get("id") or f"P{index + 1}").strip(), str(phase.get("name") or "").strip()
        if not name:
            raise _invalid(f"{where} has a name.")
        if pid in ids:
            raise _invalid(f"{where}: the id {pid} is used twice.")
        start, end, days = phase.get("start"), phase.get("end"), phase.get("days")
        if start is not None and not DATE.match(str(start)) or end is not None and not DATE.match(str(end)):
            raise _invalid(f"{where}: dates are YYYY-MM-DD.")
        if days is not None and (not isinstance(days, int) or isinstance(days, bool) or days < 1):
            raise _invalid(f"{where}: days is a whole number of days, 1 or more.")
        if not ((start and end) or days):
            raise _invalid(f"{where} has a start and an end date, or a length in days.")
        after = [str(a) for a in (phase.get("after") or [])]
        unknown = [a for a in after if a not in ids]
        if unknown:
            raise _invalid(f"{where}: it follows phases recorded before it, by id.", *unknown)
        ids.append(pid)
        out.append({"id": pid, "name": name[:80], "start": start, "end": end, "days": days, "after": after,
                    "findings": _cited(connection, session_id, phase, where, required=False)})
    proposal = bool(record.get("proposal"))
    if not proposal and not any(p["findings"] for p in out):
        raise _invalid("Phases a source states cite the findings that say so; phases the research proposes set proposal: true.")
    return _store(connection, session_id, "phases", {"title": str(record.get("title") or "Phases")[:80], "proposal": proposal,
                                                     "phases": out}, actor)


def events(connection: sqlite3.Connection, session_id: str, record: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.events``: dated events, each citing a finding whose claim states its year. Drawn as a timeline."""
    items = record.get("events") or []
    if not isinstance(items, list) or len(items) < 2:
        raise _invalid("A timeline has two or more events.")
    out = []
    for index, event in enumerate(items):
        where = f"events[{index}]"
        date, text = str(event.get("date") or ""), str(event.get("text") or "").strip()
        if not DATE.match(date):
            raise _invalid(f"{where}: the date is YYYY, YYYY-MM or YYYY-MM-DD.")
        if not text:
            raise _invalid(f"{where} says what happened (text).")
        cited = _cited(connection, session_id, event, where)
        if not any(date[:4] in _claim(connection, session_id, f) for f in cited):
            raise _invalid(f"{where}: none of its findings states the year {date[:4]}: a date is drawn only from what a "
                           "finding says.")
        out.append({"date": date, "text": text[:120], "findings": cited})
    out.sort(key=lambda e: e["date"])
    return _store(connection, session_id, "events", {"title": str(record.get("title") or "Timeline")[:80], "events": out}, actor)


def positions(connection: sqlite3.Connection, session_id: str, record: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.positions``: items placed on two named axes (0 to 1), each placement citing its findings. Drawn as a
    quadrant chart; the report says the placement is the research's judgement from those findings."""
    axes = {}
    for axis in ("x", "y"):
        value = record.get(axis) or {}
        name, low, high = (str(value.get(k) or "").strip() for k in ("name", "low", "high"))
        if not (name and low and high):
            raise _invalid(f"The {axis} axis has a name and what its low and high ends mean.")
        axes[axis] = {"name": name[:40], "low": low[:30], "high": high[:30]}
    items = record.get("items") or []
    if not isinstance(items, list) or len(items) < 2:
        raise _invalid("Place two or more items.")
    out = []
    for index, item in enumerate(items):
        where = f"items[{index}]"
        name = str(item.get("name") or "").strip()
        values = [item.get("x"), item.get("y")]
        if not name or not all(isinstance(v, int | float) and not isinstance(v, bool) and 0 <= v <= 1 for v in values):
            raise _invalid(f"{where} has a name, and x and y from 0 to 1.")
        out.append({"name": name[:40], "x": float(values[0]), "y": float(values[1]),
                    "findings": _cited(connection, session_id, item, where)})
    quadrants = [str(q)[:30] for q in (record.get("quadrants") or [])][:4]
    return _store(connection, session_id, "positions", {"title": str(record.get("title") or "Positions")[:80], **axes,
                                                        "quadrants": quadrants, "items": out}, actor)


def walkthrough(connection: sqlite3.Connection, session_id: str, record: dict[str, Any], actor: str) -> dict[str, Any]:
    """``research.walkthrough``: who calls whom, step by step (a request through the code, a flow between systems), each
    step citing its findings. Drawn as a sequence diagram."""
    steps = record.get("steps") or []
    if not isinstance(steps, list) or len(steps) < 2:
        raise _invalid("A walk-through has two or more steps.")
    out = []
    for index, step in enumerate(steps):
        where = f"steps[{index}]"
        source, target, text = (str(step.get(k) or "").strip() for k in ("from", "to", "text"))
        if not (source and target and text):
            raise _invalid(f"{where} says who acts (from), on whom (to) and what happens (text).")
        out.append({"from": source[:30], "to": target[:30], "text": text[:80], "findings": _cited(connection, session_id, step, where)})
    return _store(connection, session_id, "walkthrough", {"title": str(record.get("title") or "Walk-through")[:80], "steps": out}, actor)


def estimate_detail(connection: sqlite3.Connection, session_id: str, estimate_id: str, record: dict[str, Any], unit: str, actor: str,
                    *, scenarios: dict[str, Any] | None = None) -> None:
    """An estimate's parts (what its mid value is made of) and years (its value per year), each a calculation in its
    unit. Drawn as a pie and as bars with a running total, so each is checked to make an honest chart: no part or year
    is negative, and the parts add up to the estimate's mid value (or its only one)."""
    from decimal import Decimal

    from dridh.research.calculator import get_calculation, parse_unit

    def checked(calculation_id: Any, where: str) -> Decimal:
        stored = get_calculation(connection, session_id, str(calculation_id))
        if parse_unit(str(stored["output"]["unit"])) != parse_unit(unit):
            raise _invalid(f"{where} is in the estimate's unit.", f"{calculation_id} is in {stored['output']['unit']}")
        value = stored["output"]["value"]
        return Decimal(str(value[0] if isinstance(value, list) else value))

    parts = record.get("parts") or {}
    years = record.get("years") or []
    if not parts and not years:
        return
    if parts and (not isinstance(parts, dict) or len(parts) < 2):
        raise _invalid("parts names two or more parts, each a calculation (CAL-NNN).")
    shares = {name: checked(calculation_id, f"parts.{name}") for name, calculation_id in parts.items()}
    for name, share in shares.items():
        if share < 0:
            raise _invalid(f"parts.{name} is negative: a pie shows shares of a whole.", f"{parts[name]} is {share}")
    whole_name = "mid" if scenarios and "mid" in scenarios else (next(iter(scenarios)) if scenarios and len(scenarios) == 1 else None)
    if shares and not whole_name:
        raise _invalid("parts need a value to add up to: the estimate has no mid scenario (or one only).",
                       f"scenarios: {', '.join(scenarios or {}) or 'none'}; add a mid scenario, or leave parts out")
    if shares and whole_name:
        whole = checked(scenarios[whole_name], f"scenarios.{whole_name}")
        total = sum(shares.values(), Decimal(0))
        if abs(total - whole) > max(Decimal("0.01"), abs(whole) * Decimal("0.005")):
            raise _invalid(f"The parts add up to {total.normalize():f}, not the estimate's {whole_name} value {whole.normalize():f}.",
                           "parts are what that value is made of: record them so they add up, or leave parts out")
    if years and (not isinstance(years, list) or len(years) < 2 or not all(isinstance(y, dict) and y.get("label") and y.get("calculation") for y in years)):
        raise _invalid("years lists two or more years, each {label, calculation}.")
    labels = [str(y["label"]) for y in years]
    if len(set(labels)) != len(labels):
        raise _invalid("Each year has its own label.", ", ".join(labels))
    for index, year in enumerate(years):
        if checked(year["calculation"], f"years[{index}]") < 0:
            raise _invalid(f"years[{index}] is negative: record what is spent or earned each year as a positive amount.")
    _store(connection, session_id, "estimate_detail", {"parts": {str(k)[:30]: str(v) for k, v in parts.items()},
                                                       "years": [{"label": str(y["label"])[:20], "calculation": str(y["calculation"])} for y in years]},
           actor, subject=estimate_id)


def charts_of(connection: sqlite3.Connection, session_id: str) -> dict[str, Any]:
    """The latest record of each kind; an estimate's parts and years under estimate_detail, by estimate id, with each
    calculation's output."""
    from dridh.research.calculator import get_calculation

    out: dict[str, Any] = {"estimate_detail": {}}
    try:
        rows = connection.execute("SELECT kind, subject, data_json FROM research_chart_record WHERE session_id=? "
                                  "ORDER BY kind, subject, revision", (session_id,)).fetchall()
    except sqlite3.OperationalError:  # a workspace made before the table: nothing recorded
        return out
    for row in rows:
        data = json.loads(row["data_json"])
        if row["kind"] == "estimate_detail":
            output = lambda cal: get_calculation(connection, session_id, cal)["output"]  # noqa: E731
            data = {"parts": {k: {"calculation": v, "output": output(v)} for k, v in data["parts"].items()},
                    "years": [{**y, "output": output(y["calculation"])} for y in data["years"]]}
            out["estimate_detail"][row["subject"]] = data
        else:
            out[row["kind"]] = data
    return out
