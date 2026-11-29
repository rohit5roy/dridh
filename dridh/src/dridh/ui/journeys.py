"""The use cases as user journeys: per use case, its success path and the branches that leave it.

A use case's success flows (SF-NN.N) are its main path, in step order. Every other flow (AF alternative, EF exception,
BE boundary, BR business rule) leaves the path at one success step, its Origin Step. That is the document's own
numbering contract, enforced by the use-case validator, so the tree is read straight from the parsed document:

    Order intake · use cases             (one tree for the feature)
    ├── UC-01 Place an order             (primary actor, trigger)
    │   ├── SF-01.1 Customer submits basket
    │   │   ├── AF-01.1 Customer saves basket for later
    │   │   └── BE-01.1 Basket is empty
    │   └── SF-01.2 Payment is authorised
    │       ├── EF-01.1 Payment is declined
    │       └── BR-01.1 Order is over the review limit
    └── UC-02 Cancel an order
        └── SF-02.1 ...

Nothing is inferred or repaired. A document that does not validate still gets its tree, together with the validator's
findings, and a branch whose origin is not a success step of its use case is listed under ``unattached`` rather than
placed somewhere plausible. Read-only.
"""

from __future__ import annotations

from typing import Any

from dridh.document_contracts.validator import FLOW_ID, FLOW_TYPE_BY_PREFIX, validate_use_cases
from dridh.state.usecases import FlowRecord, UseCaseModel, parse_use_case_model

# One kind per flow type, in the order branches are listed under a step. ``kind`` names the colour in the panels.
KINDS: dict[str, dict[str, str]] = {
    "SUCCESS": {"kind": "success", "label": "Main path"},
    "ALTERNATIVE": {"kind": "alternative", "label": "Alternative"},
    "EXCEPTION": {"kind": "exception", "label": "Exception"},
    "BOUNDARY": {"kind": "boundary", "label": "Boundary"},
    "BUSINESS_RULE": {"kind": "rule", "label": "Business rule"},
}
if set(KINDS) != set(FLOW_TYPE_BY_PREFIX.values()):  # the validator owns the flow types; this module only names them
    raise RuntimeError("ui.journeys.KINDS is out of step with the validator's flow types")
_ORDER = {flow_type: index for index, flow_type in enumerate(KINDS)}


def _sequence(flow_id: str) -> int:
    match = FLOW_ID.fullmatch(flow_id)
    return int(match.group(3)) if match else 0


def _node(flow: FlowRecord, actors: dict[str, str], states: dict[str, dict[str, Any]]) -> dict[str, Any]:
    kind = KINDS.get(flow.flow_type, {"kind": "unknown", "label": flow.flow_type})
    node: dict[str, Any] = {
        "id": flow.flow_id, "type": flow.flow_type, **kind, "title": flow.subject,
        "actor": flow.actor_id, "actor_name": actors.get(flow.actor_id, ""), "action": flow.action_text,
        "result": flow.result_text, "priority": flow.priority, "origin": flow.origin_step_flow_id,
    }
    if flow.flow_id in states:
        node["state"] = states[flow.flow_id]
    return node


def journeys(model: UseCaseModel, *, states: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """``{use_cases: [{id, title, actor, trigger, category, path: [step + branches], unattached, counts}], counts, kinds}``.

    ``states``: optional per-flow execution state (flow ID -> {state, label, tone}) from the coverage matrix.
    """
    states = states or {}
    actors = {actor.actor_id: actor.actor_name for actor in model.actors}
    by_use_case: dict[str, list[FlowRecord]] = {}
    for flow in model.flows:
        by_use_case.setdefault(flow.parent_use_case_id, []).append(flow)
    totals: dict[str, int] = dict.fromkeys(KINDS, 0)
    use_cases = []
    for use_case in sorted(model.use_cases, key=lambda item: item.position):
        flows = by_use_case.get(use_case.use_case_id, [])
        steps = sorted((f for f in flows if f.flow_type == "SUCCESS"), key=lambda f: (_sequence(f.flow_id), f.step_order))
        path = [{**_node(step, actors, states), "step": index, "branches": []} for index, step in enumerate(steps, 1)]
        at_step = {node["id"]: node for node in path}
        unattached = []
        branches = sorted((f for f in flows if f.flow_type != "SUCCESS"),
                          key=lambda f: (_ORDER.get(f.flow_type, len(_ORDER)), _sequence(f.flow_id), f.step_order))
        for flow in branches:
            target = at_step.get(flow.origin_step_flow_id or "")
            (target["branches"] if target else unattached).append(_node(flow, actors, states))
        counts = dict.fromkeys(KINDS, 0)
        for flow in flows:
            if flow.flow_type in counts:
                counts[flow.flow_type] += 1
                totals[flow.flow_type] += 1
        use_cases.append({
            "id": use_case.use_case_id, "title": use_case.title, "actor": use_case.primary_actor_id,
            "actor_name": actors.get(use_case.primary_actor_id, ""), "trigger": use_case.trigger_text,
            "category": use_case.category, "path": path, "unattached": unattached, "counts": counts,
        })
    known = {use_case.use_case_id for use_case in model.use_cases}
    orphans = [_node(flow, actors, states) for flow in model.flows if flow.parent_use_case_id not in known]
    return {"use_cases": use_cases, "orphans": orphans, "counts": totals,
            "kinds": [{"type": flow_type, **kind} for flow_type, kind in KINDS.items()]}


def document_journeys(content: str, file: str, *, states: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """The journeys of one use-case document, with the validator's verdict on that same text."""
    result = validate_use_cases(content, file=file)
    return {**journeys(parse_use_case_model(content), states=states),
            "validation": {"ok": result.ok, "errors": result.errors[:50], "warnings": result.warnings[:50]}}


def feature_journeys(info: Any, feature_ref: str | None = None) -> dict[str, Any]:
    """The journeys of the feature's use-case document as it is on disk (what the reviewer reads), with its review
    status and, once stories exist, each approved flow's state from the coverage matrix."""
    from dridh.coordinator.coverage import coverage
    from dridh.ui.state import stage_document

    state, doc, path = stage_document(info, "use_cases", feature_ref)
    states = {row["flow"]: {"state": row["state"], "label": row["label"], "tone": row["tone"]}
              for group in coverage(info)["use_cases"] for row in group["rows"]
              if row["state"] != "no_story"}  # before planning there is nothing to say per flow
    return {"feature": state["feature"], "path": doc["document"], "sha256": doc.get("sha256"), "status": doc.get("status"),
            "review": doc.get("review"), "stale": bool(doc.get("stale")),
            **document_journeys(path.read_text(encoding="utf-8"), path.name, states=states)}


def render(data: dict[str, Any]) -> str:
    """All the use cases as one tree, as `tree` draws folders (for `dridh usecases tree`):
    the feature, its use cases, each one's success steps, and the branches off each step."""
    marks = {"success": "●", "alternative": "↳", "exception": "✕", "boundary": "▲", "rule": "§"}
    lines = [f"{(data.get('feature') or {}).get('name') or 'Use cases'} · use cases"]

    def flow(node: dict[str, Any]) -> str:
        state = f"   [{node['state']['label']}]" if node.get("state") else ""
        return f"{marks.get(node['kind'], '?')} {node['id']}  {node['title']}{state}"

    def walk(children: list[tuple[str, list[Any]]], prefix: str) -> None:
        for index, (text, grandchildren) in enumerate(children):
            last = index == len(children) - 1
            lines.append(f"{prefix}{'└── ' if last else '├── '}{text}")
            walk(grandchildren, prefix + ("    " if last else "│   "))

    walk([(f"{uc['id']}  {uc['title']}   ({uc['actor_name'] or uc['actor']}: {uc['trigger']})",
           [*[(flow(step), [(flow(branch), []) for branch in step["branches"]]) for step in uc["path"]],
            *[(flow(loose) + "   (origin not a success step of this use case)", []) for loose in uc["unattached"]]])
          for uc in data["use_cases"]], "")
    if data.get("orphans"):
        lines.append("Flows of a use case the document does not define: " + ", ".join(n["id"] for n in data["orphans"]))
    validation = data.get("validation") or {}
    if validation and not validation.get("ok"):
        lines.append(f"The document does not validate ({len(validation.get('errors', []))} error(s)); run `dridh validate use-cases`.")
    lines.append("● main path   ↳ alternative   ✕ exception   ▲ boundary   § business rule")
    return "\n".join(lines) + "\n"
