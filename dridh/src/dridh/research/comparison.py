"""The build-versus-buy comparison (RESEARCH.md §5.7).

Six parts, all recorded: options, criteria (definition, what counts as evidence, direction, scoring rule, unit, optional
fixed bounds), weights (summing to 100), the evidence map (one cell per option and criterion: SUPPORTED, ASSUMPTION or
MISSING), the scoring rules, and the result, computed by Dridh as ranges, never by the model.

* The person confirms the exact options, criteria, rules, weights and assumptions **together**, bound by SHA-256 over
  their canonical JSON for one plan revision (``dridh research confirm``). Any change is a new plan revision with a new
  hash, and scoring refuses unless a confirmation exists whose hash equals the current one.
* Missing data is never guessed: a MISSING cell counts as 0..1 in the option's range; a criterion every option misses is
  reported unscored and totals are shown out of the scored weight, never silently re-weighted.
* Currencies are never converted: a price in another currency is MISSING unless an exchange rate is a confirmed
  assumption and the value comes from a calculation using it.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from decimal import Decimal
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.research import sessions
from dridh.research.calculator import parse_unit, parse_value
from dridh.state.store import append_ledger, canonical_json, utc_now

ENGINE_VERSION = "dridh-scorecard-1.0"
CELL_STATES = ("SUPPORTED", "ASSUMPTION", "MISSING")
SENSITIVITY_POINTS = Decimal(10)
# Reusable criterion templates (R9): a criterion may name one and override any field.
TEMPLATES: dict[str, dict[str, Any]] = {
    "price": {"kind": "numeric", "direction": "lower", "definition": "The price at the stated volume",
              "evidence": "a published price list or a quote; 'on request' is MISSING"},
    "licence": {"kind": "categorical", "direction": "higher", "mapping": {"permissive": "1", "copyleft": "0.5", "proprietary": "0.5", "none": "0"},
                "definition": "The licence terms for using it", "evidence": "the licence file or terms page"},
    "maintenance": {"kind": "categorical", "direction": "higher", "mapping": {"active": "1", "slowing": "0.5", "stale": "0"},
                    "definition": "Whether it is actively maintained", "evidence": "release history or repository activity"},
    "integration_effort": {"kind": "numeric", "direction": "lower", "unit": "person_day",
                           "definition": "Effort to integrate with our system", "evidence": "code findings or a confirmed estimate"},
    "data_location": {"kind": "categorical", "direction": "higher", "mapping": {"our_region": "1", "configurable": "0.75", "elsewhere": "0"},
                      "definition": "Where the data is stored and processed", "evidence": "documentation or the contract"},
    "lock_in": {"kind": "categorical", "direction": "higher", "mapping": {"low": "1", "medium": "0.5", "high": "0"},
                "definition": "How hard it is to leave", "evidence": "export formats, contract terms, open standards"},
}


def _error(message: str, *details: str, code: ErrorCode = ErrorCode.VALIDATION_FAILED) -> DridhError:
    return DridhError(code, message, details=details)


def summary_text(definition: dict[str, Any]) -> str:
    """What the person confirms, one line each and never cut: the options; each criterion with its direction, unit
    and weight; each assumption with its value and unit. Never raw Python lists."""
    options = definition.get("options") or []
    criteria = definition.get("criteria") or []
    weights = definition.get("weights") or {}
    assumptions = definition.get("assumptions") or []
    lines = ["Options: " + ", ".join(str(option.get("label") or option.get("id")) for option in options)]
    lines.append(f"Criteria ({len(criteria)}):")
    for criterion in criteria:
        weight = weights.get(criterion.get("id"), criterion.get("weight"))
        unit = f", in {criterion['unit']}" if criterion.get("unit") else ""
        lines.append(f"- {criterion.get('id')}: weight {weight}, {criterion.get('direction') or 'no'} is better{unit}. "
                     f"{criterion.get('definition') or ''}".rstrip())
    if assumptions:
        lines.append(f"Assumptions ({len(assumptions)}):")
        for assumption in assumptions:
            value, unit = assumption.get("value"), assumption.get("unit")
            shown = f" = {value}{(' ' + str(unit)) if unit else ''}" if value is not None else ""
            lines.append(f"- {assumption.get('id')}: {assumption.get('rationale')}{shown}")
    return "\n".join(lines)


def comparison_hash(comparison: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_json(comparison).encode()).hexdigest()


def _apply_templates(criteria: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for criterion in criteria:
        name = criterion.get("template")
        if name is not None and name not in TEMPLATES:
            raise _error("Unknown criterion template.", str(name), f"one of {', '.join(sorted(TEMPLATES))}")
        out.append({**(TEMPLATES.get(name) or {}), **criterion})
    return out


def _check_definition(definition: dict[str, Any], *, require_build: bool = True) -> dict[str, Any]:
    options = definition.get("options")
    criteria = _apply_templates(list(definition.get("criteria") or [])) or None
    weights = definition.get("weights")
    if not isinstance(options, list) or len(options) < 2 or len({o.get("id") for o in options}) != len(options):
        raise _error("A comparison has two or more options, each with its own id.")
    if require_build and not any(o.get("kind") == "build" for o in options):
        raise _error("Building in house is one of the options (kind: build).")
    if not isinstance(criteria, list) or not criteria or len({c.get("id") for c in criteria}) != len(criteria):
        raise _error("A comparison has criteria, each with its own id.")
    problems: list[DridhError] = []  # every criterion is checked before refusing: one round trip, not one per mistake
    for criterion in criteria:
        try:
            _check_criterion(criterion)
        except DridhError as problem:
            problems.append(problem)
    if len(problems) == 1:
        raise problems[0]
    if problems:
        raise _error(f"The comparison has {len(problems)} criteria to correct.",
                     *(f"{problem.message} ({'; '.join(problem.details)})" for problem in problems))
    if not isinstance(weights, dict) or set(weights) != {c["id"] for c in criteria}:
        raise _error("Every criterion has exactly one weight.")
    if sum(Decimal(str(w)) for w in weights.values()) != 100 or any(Decimal(str(w)) < 0 for w in weights.values()):
        raise _error("Weights are not negative and sum to 100.")
    for assumption in definition.get("assumptions") or []:
        if not assumption.get("id") or not str(assumption.get("rationale", "")).strip():
            raise _error("Each assumption has an id and a rationale.")
        parse_value(assumption.get("value"))
        parse_unit(str(assumption.get("unit", "")))
    return {"options": options, "criteria": criteria, "weights": {k: str(v) for k, v in weights.items()},
            "assumptions": list(definition.get("assumptions") or [])}


def _check_criterion(criterion: dict[str, Any]) -> None:
    if criterion.get("direction") not in ("higher", "lower"):
        raise _error("Each criterion says whether higher or lower is better.", str(criterion.get("id")))
    if criterion.get("kind") not in ("numeric", "categorical"):
        raise _error("Each criterion is numeric or categorical.", str(criterion.get("id")))
    if not str(criterion.get("definition", "")).strip() or not str(criterion.get("evidence", "")).strip():
        raise _error("Each criterion has a definition and says what counts as evidence for it.", str(criterion.get("id")))
    if criterion["kind"] == "numeric":
        try:
            parse_unit(str(criterion.get("unit", "")))
        except DridhError as wrong:
            raise _error(wrong.message, str(criterion.get("id")), *wrong.details, "for example percent, INR/month or USD") from None
        bounds = criterion.get("bounds")
        if bounds is not None:
            low, high = parse_value(bounds)
            if low == high:
                raise _error("Fixed bounds must differ.", str(criterion["id"]))
    else:
        mapping = criterion.get("mapping")
        if not isinstance(mapping, dict) or not mapping or not all(0 <= Decimal(str(v)) <= 1 for v in mapping.values()):
            raise _error("A categorical criterion maps each answer to a score from 0 to 1.", str(criterion["id"]))


def define(connection: sqlite3.Connection, session_id: str, definition: dict[str, Any], actor: str) -> dict[str, Any]:
    """`research.comparison.define`: a new plan revision carrying the proposed comparison; it needs confirming."""
    mode = sessions.get(connection, session_id)["mode"]
    comparison = _check_definition(definition, require_build=mode == "build_vs_buy")
    plan = sessions.current_plan(connection, session_id) or {}
    base = {k: v for k, v in plan.items() if k not in ("revision", "plan_sha256")}
    if not base.get("questions"):
        raise _error("Record the research plan first (research.plan).")
    recorded = sessions.record_plan(connection, session_id, {**base, "comparison": comparison}, actor)
    digest = comparison_hash(comparison)
    return {**recorded, "comparison_sha256": digest, "confirmed": False,
            "next": "The person confirms it on the form in their chat before anything is scored (it appears by itself; /dridh-decisions lists what waits)."}


def current(connection: sqlite3.Connection, session_id: str) -> tuple[dict[str, Any], int, str]:
    plan = sessions.current_plan(connection, session_id)
    if not plan or "comparison" not in plan:
        raise _error("This session has no comparison defined.", session_id)
    return plan["comparison"], plan["revision"], comparison_hash(plan["comparison"])


def confirmation(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    comparison, revision, digest = current(connection, session_id)
    row = connection.execute("SELECT * FROM research_confirmation WHERE session_id=? AND plan_revision=?",
                             (session_id, revision)).fetchone()
    if row is None or row["comparison_sha256"] != digest:
        return None
    return {"plan_revision": revision, "comparison_sha256": digest, "confirmed_by": row["confirmed_by"],
            "confirmed_at": row["confirmed_at"]}


def confirmation_text(session_id: str, revision: int, digest: str) -> str:
    return f"confirm {session_id} plan {revision} {digest[:12]}"


def confirm(connection: sqlite3.Connection, session_id: str, *, expected_revision: int, expected_sha256: str,
            reviewer: str) -> dict[str, Any]:
    """Human-only (the CLI takes the confirmation): record the person's confirmation of this exact comparison."""
    from dridh.approvals.human_approval import check_reviewer, refuse_agent_session

    refuse_agent_session()
    _, revision, digest = current(connection, session_id)
    if revision != expected_revision or not digest.startswith(expected_sha256):
        raise _error("The confirmation names another plan revision; nothing was recorded.", code=ErrorCode.APPROVAL_REQUIRED)
    name = check_reviewer(reviewer)
    connection.execute("INSERT INTO research_confirmation (session_id, plan_revision, comparison_sha256, confirmed_by, "
                       "confirmed_at) VALUES (?, ?, ?, ?, ?)", (session_id, revision, digest, f"human:{name}", utc_now()))
    append_ledger(connection, "RESEARCH_COMPARISON_CONFIRMED", f"human:{name}",
                  {"session_id": session_id, "plan_revision": revision, "comparison_sha256": digest})
    return confirmation(connection, session_id) or {}


def change_asked(connection: sqlite3.Connection, session_id: str, revision: int) -> bool:
    """Whether the person asked for this comparison to be changed (it then waits for the Researcher, not for them)."""
    return connection.execute("SELECT 1 FROM ledger WHERE event_type='RESEARCH_COMPARISON_CHANGE_ASKED' AND "
                              "json_extract(payload, '$.session_id')=? AND json_extract(payload, '$.plan_revision')=? LIMIT 1",
                              (session_id, revision)).fetchone() is not None


def ask_for_change(connection: sqlite3.Connection, session_id: str, *, expected_revision: int, reviewer: str, note: str) -> dict[str, Any]:
    """Human-only: the person wants other options, criteria or weights. The Researcher reads the note and proposes again."""
    from dridh.approvals.human_approval import check_reviewer, refuse_agent_session
    from dridh.research import brief

    refuse_agent_session()
    if not note.strip():
        raise _error("Say what should change in the comparison.")
    _, revision, digest = current(connection, session_id)
    if revision != expected_revision:
        raise _error("The comparison changed since it was shown; nothing was recorded.", code=ErrorCode.APPROVAL_REQUIRED)
    name = check_reviewer(reviewer)
    asked = brief.decide(connection, session_id, "CHANGES_ASKED", actor=f"human:{name}", source="CHAT", note=f"The comparison: {note.strip()}")
    append_ledger(connection, "RESEARCH_COMPARISON_CHANGE_ASKED", f"human:{name}",
                  {"session_id": session_id, "plan_revision": revision, "comparison_sha256": digest, "note": note.strip()[:2000]})
    return {"changes_asked": True, "note": note.strip(), "brief": asked}


# --------------------------------------------------------------------------------------------------- the map


def record_map(connection: sqlite3.Connection, session_id: str, cells: list[dict[str, Any]], actor: str) -> dict[str, Any]:
    """`research.comparison.map`: every option and criterion has exactly one cell in one of the three states."""
    from dridh.research.findings import get_finding

    comparison, plan_revision, _ = current(connection, session_id)
    options = {o["id"] for o in comparison["options"]}
    criteria = {c["id"]: c for c in comparison["criteria"]}
    assumptions = {a["id"]: a for a in comparison["assumptions"]}
    seen: dict[tuple[str, str], dict[str, Any]] = {}
    for cell in cells:
        key = (cell.get("option"), cell.get("criterion"))
        if key[0] not in options or key[1] not in criteria:
            raise _error("A cell names an unknown option or criterion.", json.dumps(key),
                         f"options: {', '.join(sorted(options))}", f"criteria: {', '.join(criteria)}")
        if key in seen:
            raise _error("A cell appears twice.", json.dumps(key))
        state = cell.get("state")
        if state not in CELL_STATES:
            raise _error("A cell is SUPPORTED, ASSUMPTION or MISSING.", json.dumps(key))
        criterion = criteria[key[1]]
        if state == "SUPPORTED":
            if not cell.get("findings"):
                raise _error("A supported value cites the findings it rests on.", json.dumps(key))
            for finding_id in cell["findings"]:
                get_finding(connection, session_id, finding_id)
            _check_value(connection, session_id, criterion, cell)
        elif state == "ASSUMPTION":
            if cell.get("assumption") not in assumptions:
                raise _error("An assumption cell names a confirmed assumption of the comparison.", json.dumps(key))
            assumption = assumptions[cell["assumption"]]
            cell = {**cell, "value": assumption["value"], "unit": assumption.get("unit")}
            _check_value(connection, session_id, criterion, cell)
        elif not str(cell.get("reason", "")).strip():
            raise _error("A missing cell says why there is no usable value.", json.dumps(key))
        seen[key] = cell
    absent = [f"{o}/{c}" for o in sorted(options) for c in sorted(criteria) if (o, c) not in seen]
    if absent:
        raise _error("Every option and criterion needs a cell.", *absent)
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_comparison_map WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
    ordered = [seen[k] for k in sorted(seen)]
    connection.execute("INSERT INTO research_comparison_map (session_id, revision, plan_revision, cells_json, recorded_by, "
                       "recorded_at) VALUES (?, ?, ?, ?, ?, ?)", (session_id, revision, plan_revision,
                                                                  canonical_json(ordered), actor, utc_now()))
    return {"session_id": session_id, "map_revision": revision, "plan_revision": plan_revision, "cells": len(ordered)}


def _check_value(connection: sqlite3.Connection, session_id: str, criterion: dict[str, Any], cell: dict[str, Any]) -> None:
    if criterion["kind"] == "categorical":
        if str(cell.get("value")) not in criterion["mapping"]:
            raise _error("A categorical value must be one of the criterion's answers.", str(cell.get("value")),
                         f"{criterion['id']}: {', '.join(criterion['mapping'])}")
        return
    if cell.get("calculation"):
        from dridh.research.calculator import get_calculation

        output = get_calculation(connection, session_id, cell["calculation"])["output"]
        cell["value"], cell["unit"] = output["value"], output["unit"]
    parse_value(cell.get("value"))
    if parse_unit(str(cell.get("unit", ""))) != parse_unit(str(criterion.get("unit", ""))):
        raise _error("A value's unit is not the criterion's unit (a price in another currency is MISSING unless an "
                     "exchange rate is a confirmed assumption used in a calculation).",
                     f"{cell.get('unit')} vs {criterion.get('unit')}")


# ---------------------------------------------------------------------------------------------- scoring


def _clip(value: Decimal) -> Decimal:
    return max(Decimal(0), min(Decimal(1), value))


def _score_numeric(criterion: dict[str, Any], values: dict[str, tuple[Decimal, Decimal]]) -> tuple[dict[str, tuple[Decimal, Decimal]], str]:
    higher = criterion["direction"] == "higher"
    if criterion.get("bounds") is not None:
        low, high = parse_value(criterion["bounds"])
        best, worst = (high, low) if higher else (low, high)
        note = "fixed bounds"
    else:
        ends = [v for pair in values.values() for v in pair]
        if not ends or min(ends) == max(ends):
            return {option: (Decimal(1), Decimal(1)) for option in values}, "did not separate the options"
        best, worst = (max(ends), min(ends)) if higher else (min(ends), max(ends))
        note = "scaled between the best and worst values found"

    def s(v: Decimal) -> Decimal:
        return _clip((v - worst) / (best - worst)) if higher else _clip((worst - v) / (worst - best))

    out = {}
    for option, (lo, hi) in values.items():
        out[option] = (s(lo), s(hi)) if higher else (s(hi), s(lo))
    return out, note


def score(connection: sqlite3.Connection, session_id: str, actor: str) -> dict[str, Any]:
    """`research.comparison.score`: the reproducible scorecard over the latest evidence map, only when the person's
    confirmation matches the current comparison exactly."""
    comparison, plan_revision, digest = current(connection, session_id)
    confirmed = confirmation(connection, session_id)
    if confirmed is None:
        raise _error("The comparison is not confirmed by the person (or changed since it was).",
                     f"plan revision {plan_revision}, {digest[:12]}", code=ErrorCode.APPROVAL_REQUIRED)
    row = connection.execute("SELECT * FROM research_comparison_map WHERE session_id=? AND plan_revision=? ORDER BY revision "
                             "DESC LIMIT 1", (session_id, plan_revision)).fetchone()
    if row is None:
        raise _error("Record the evidence map for this comparison first (research.comparison.map).")
    cells = {(c["option"], c["criterion"]): c for c in json.loads(row["cells_json"])}
    options = [o["id"] for o in comparison["options"]]
    weights = {k: Decimal(v) for k, v in comparison["weights"].items()}
    totals = {o: [Decimal(0), Decimal(0)] for o in options}
    per_criterion = []
    scored_weight = Decimal(0)
    for criterion in comparison["criteria"]:
        cid = criterion["id"]
        present = {o: cells[(o, cid)] for o in options if cells[(o, cid)]["state"] != "MISSING"}
        if not present:
            per_criterion.append({"criterion": cid, "unscored": True, "weight": str(weights[cid])})
            continue
        scored_weight += weights[cid]
        if criterion["kind"] == "numeric":
            scores, note = _score_numeric(criterion, {o: parse_value(c["value"]) for o, c in present.items()})
        else:
            scores = {o: (Decimal(str(criterion["mapping"][str(c["value"])])),) * 2 for o, c in present.items()}
            note = "categorical mapping"
        row_scores = {}
        for option in options:
            lo, hi = scores.get(option, (Decimal(0), Decimal(1)))  # MISSING: from worst to best, never guessed
            totals[option][0] += weights[cid] * lo
            totals[option][1] += weights[cid] * hi
            row_scores[option] = {"score": [str(lo), str(hi)], "state": cells[(option, cid)]["state"]}
        per_criterion.append({"criterion": cid, "weight": str(weights[cid]), "note": note, "scores": row_scores})
    ranked = sorted(options, key=lambda o: totals[o][0] + totals[o][1], reverse=True)
    leader = ranked[0]
    results = []
    for option in options:
        lo, hi = totals[option]
        uses_assumption = any(cells[(option, c["id"])]["state"] == "ASSUMPTION" for c in comparison["criteria"])
        results.append({"option": option, "total": [str(lo.quantize(Decimal("0.01"))), str(hi.quantize(Decimal("0.01")))],
                        "out_of": str(scored_weight), "uses_assumptions": uses_assumption,
                        "missing": [c["id"] for c in comparison["criteria"] if cells[(option, c["id"])]["state"] == "MISSING"],
                        "not_separable_from_leader": option != leader and hi >= totals[leader][0]})
    sensitivity = _sensitivity(comparison, per_criterion, options, leader)
    lead_lo = totals[leader][0]
    depends = any(r["uses_assumptions"] for r in results if r["option"] == leader) and any(
        Decimal(r["total"][1]) >= lead_lo for r in results if r["option"] != leader)
    scorecard = {"engine_version": ENGINE_VERSION, "plan_revision": plan_revision, "comparison_sha256": digest,
                 "confirmed": confirmed, "map_revision": row["revision"], "options": options, "criteria": per_criterion,
                 "results": results, "leader": leader, "lead_depends_on_assumptions": depends,
                 "scored_weight": str(scored_weight), "sensitivity": sensitivity,
                 "note": "Ranges are conservative; missing cells count from worst (0) to best (1). Scores are computed by "
                         "Dridh from the confirmed comparison, never by the model."}
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM research_scorecard WHERE session_id=?",
                                  (session_id,)).fetchone()[0]
    connection.execute("INSERT INTO research_scorecard (session_id, revision, plan_revision, map_revision, scorecard_json, "
                       "computed_by, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (session_id, revision, plan_revision, row["revision"], canonical_json(scorecard), actor, utc_now()))
    return {**scorecard, "revision": revision}


def _sensitivity(comparison: dict[str, Any], per_criterion: list[dict[str, Any]], options: list[str],
                 leader: str) -> list[dict[str, Any]]:
    """Whether the leader changes when one criterion's weight moves by 10 points either way, the other scored weights
    absorbing the difference in proportion. Compared on range midpoints; missing cells count at 0.5."""
    scored = [c for c in per_criterion if not c.get("unscored")]
    weights = {c["criterion"]: Decimal(c["weight"]) for c in scored}
    mid = {c["criterion"]: {o: (Decimal(c["scores"][o]["score"][0]) + Decimal(c["scores"][o]["score"][1])) / 2 for o in options}
           for c in scored}
    out = []
    for target in weights:
        for delta in (-SENSITIVITY_POINTS, SENSITIVITY_POINTS):
            moved = max(Decimal(0), weights[target] + delta)
            rest = sum(w for k, w in weights.items() if k != target)
            remaining = sum(weights.values()) - moved
            adjusted = {k: (moved if k == target else (w * remaining / rest if rest else Decimal(0))) for k, w in weights.items()}
            totals = {o: sum(adjusted[k] * mid[k][o] for k in weights) for o in options}
            top = max(options, key=lambda o: totals[o])
            runner_up = max((totals[o] for o in options if o != leader), default=totals[leader])
            out.append({"criterion": target, "weight_change": str(delta), "leader": top, "leader_changes": top != leader,
                        # how far the leader is ahead of the next option after the change, in points (negative: behind)
                        "lead": str((totals[leader] - runner_up).quantize(Decimal("0.01")))})
    return out


def latest_scorecard(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = connection.execute("SELECT scorecard_json, revision FROM research_scorecard WHERE session_id=? ORDER BY revision "
                             "DESC LIMIT 1", (session_id,)).fetchone()
    return None if row is None else {**json.loads(row[0]), "revision": row[1]}


def current_scorecard(connection: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    """The latest scorecard, only while it still describes the comparison: computed from the current plan revision's
    comparison, which the person confirmed, over the latest evidence map. Anything changed since needs scoring again."""
    plan = sessions.current_plan(connection, session_id)
    card = latest_scorecard(connection, session_id)
    if card is None or not plan or "comparison" not in plan or confirmation(connection, session_id) is None:
        return None
    latest_map = connection.execute("SELECT MAX(revision) FROM research_comparison_map WHERE session_id=? AND plan_revision=?",
                                    (session_id, plan["revision"])).fetchone()[0]
    fresh = (card["plan_revision"] == plan["revision"] and card["comparison_sha256"] == comparison_hash(plan["comparison"])
             and card["map_revision"] == latest_map)
    return card if fresh else None


def scorecard_markdown(card: dict[str, Any]) -> list[str]:
    """The scorecard as a Markdown table, with what the reader must know about its ranges."""
    lines = ["| Option | Score (of " + card["scored_weight"] + ") | Missing | Assumptions | |", "|---|---|---|---|---|"]
    for r in card["results"]:
        flag = "leader" if r["option"] == card["leader"] else ("not separable from the leader" if r["not_separable_from_leader"] else "")
        lines.append(f"| {r['option']} | {r['total'][0]}–{r['total'][1]} | {', '.join(r['missing']) or '–'} | "
                     f"{'yes' if r['uses_assumptions'] else 'no'} | {flag} |")
    unscored = [c["criterion"] for c in card["criteria"] if c.get("unscored")]
    lines += ["", card["note"]]
    if unscored:
        lines.append(f"Unscored (every option missing): {', '.join(unscored)}.")
    if card["lead_depends_on_assumptions"]:
        lines.append("The lead depends on assumptions.")
    flips = [f"{s['criterion']} {s['weight_change']}" for s in card.get("sensitivity", []) if s["leader_changes"]]
    lines.append("Sensitivity: the leader changes when these weights move by 10 points: " + ", ".join(flips) + "."
                 if flips else "Sensitivity: the leader holds when any single weight moves by 10 points.")
    lines.append(f"Confirmed by {card['confirmed']['confirmed_by']} for plan revision {card['plan_revision']}; "
                 f"engine {card['engine_version']}.")
    return lines
