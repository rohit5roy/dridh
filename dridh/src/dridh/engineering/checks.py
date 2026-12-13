"""What can be decided about the engineering rules, and what can only be measured.

Three kinds, kept apart because they carry different weight:

* **Enforced** (blocking): a design that contradicts itself; a dependency edge that breaks a layer,
  a bounded context's contract or an explicitly forbidden edge; an invariant or interface without
  its proof; near-identical code without a recorded reason.
* **Measured** (a warning): proxies for single responsibility and interface segregation (size,
  methods, outgoing calls), and likely duplicates below the blocking threshold. A warning holds
  automatic release; a person decides.
* **Reviewed** (never here): semantic duplication, open/closed design, naming, whether the domain
  model is right. They stay with the person and Jev's advice.

Nothing in this module runs code, calls a model or writes state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from dridh.engineering.model import EngineeringRules

ENFORCED, MEASURED, REVIEWED = "enforced", "measured", "reviewed"


@dataclass(frozen=True)
class Finding:
    check: str        # architecture | context | invariant | interface | duplicate | measured
    rule: str         # AR-01, INV-02, IF-01, AGG-01, or "design"
    message: str
    path: str = ""    # file (code findings) or design section (design findings)
    lines: tuple[int, int] | None = None
    evidence: str = ""
    blocking: bool = True
    weight: str = ENFORCED
    key: str = ""     # what the finding is about (rule and match), independent of line numbers

    def to_json(self) -> dict[str, Any]:
        return {"check": self.check, "rule": self.rule, "message": self.message, "path": self.path,
                "lines": list(self.lines) if self.lines else None, "evidence": self.evidence,
                "blocking": self.blocking, "weight": self.weight}


# ------------------------------------------------------------------------------------------------- design

def design_findings(rules: EngineeringRules, components: set[str]) -> list[Finding]:
    """The design's engineering rules checked against each other and the design's own components."""
    if not rules.defined:
        return []
    out: list[Finding] = []

    def add(check: str, rule: str, message: str, section: str, evidence: str = "") -> None:
        out.append(Finding(check, rule, message, path=section, evidence=evidence))

    layers = set(rules.layer_names())
    contexts = {c.context_id for c in rules.contexts}
    placed = [p.component_id for p in rules.placements]
    for component in sorted(components - set(placed)):
        add("architecture", "design", f"{component} has no layer and bounded context.", "Architecture Rules")
    for duplicate in sorted({c for c in placed if placed.count(c) > 1}):
        add("architecture", "design", f"{duplicate} is placed more than once.", "Architecture Rules")
    for item in rules.placements:
        if item.component_id not in components:
            add("architecture", "design", f"{item.component_id} is placed but is not a component of this design.", "Architecture Rules")
        if item.layer not in layers:
            add("architecture", "design", f"{item.component_id} is placed in layer '{item.layer}', which is not listed.", "Architecture Rules")
        if item.context not in contexts:
            add("architecture", "design", f"{item.component_id} is placed in context '{item.context}', which is not listed.", "Bounded Contexts")

    seen_rules: set[str] = set()
    for edge in (*rules.allowed, *rules.forbidden):
        where = "Forbidden Dependencies" if edge.forbidden else "Allowed Dependencies"
        if edge.rule_id in seen_rules:
            add("architecture", edge.rule_id, f"{edge.rule_id} is used more than once.", "Architecture Rules")
        seen_rules.add(edge.rule_id)
        for component in (edge.source, edge.target):
            if component not in components:
                add("architecture", edge.rule_id, f"{edge.rule_id} names {component}, which is not a component of this design.", where)
        if edge.source == edge.target:
            add("architecture", edge.rule_id, f"{edge.rule_id} makes {edge.source} depend on itself.", where)
        source_order, target_order = rules.layer_order(rules.layer_of(edge.source) or ""), rules.layer_order(rules.layer_of(edge.target) or "")
        if not edge.forbidden and source_order is not None and target_order is not None and source_order < target_order:
            exceptions = rules.exceptions_between(rules.layer_of(edge.source) or "", rules.layer_of(edge.target) or "")
            if not any(e.reason.strip() for e in exceptions):
                add("architecture", edge.rule_id,
                    f"{edge.rule_id} lets {edge.source} ({rules.layer_of(edge.source)}) use {edge.target} "
                    f"({rules.layer_of(edge.target)}), which points outward in the layer order; list an exception with a reason.",
                    where)
        source_context, target_context = rules.context_of(edge.source), rules.context_of(edge.target)
        if not edge.forbidden and source_context and target_context and source_context != target_context:
            contract = rules.context(target_context)
            if contract is None or not contract.contract:
                add("context", edge.rule_id, f"{edge.rule_id} crosses into {target_context}, which declares no public contract.", "Bounded Contexts")
            elif edge.contract != contract.contract:
                add("context", edge.rule_id,
                    f"{edge.rule_id} crosses into {target_context} as '{edge.contract}', not through its contract "
                    f"'{contract.contract}'.", where)
    paired = {(a.source, a.target) for a in rules.allowed} & {(f.source, f.target) for f in rules.forbidden}
    for source, target in sorted(paired):
        add("architecture", "design", f"{source} -> {target} is both allowed and forbidden; one rule must go.", "Architecture Rules")

    for exception in rules.exceptions:
        if exception.from_layer not in layers or exception.to_layer not in layers:
            add("architecture", exception.rule_id, f"{exception.rule_id} names a layer that is not listed.", "Layer Exceptions")
        if not exception.reason.strip():
            add("architecture", exception.rule_id, f"{exception.rule_id} gives no reason for the exception.", "Layer Exceptions")

    aggregate_ids = [a.aggregate_id for a in rules.aggregates]
    for aggregate in rules.aggregates:
        if aggregate.context not in contexts:
            add("invariant", aggregate.aggregate_id, f"{aggregate.aggregate_id} belongs to context '{aggregate.context}', which is not listed.", "Domain Model")
        if not aggregate.invariants:
            add("invariant", aggregate.aggregate_id, f"{aggregate.aggregate_id} states no invariant.", "Domain Model")
        for invariant in aggregate.invariants:
            if invariant not in {i.invariant_id for i in rules.invariants}:
                add("invariant", invariant, f"{aggregate.aggregate_id} names {invariant}, which has no row stating it.", "Domain Model")
    owners: dict[str, list[str]] = {}
    for aggregate in rules.aggregates:
        for invariant in aggregate.invariants:
            owners.setdefault(invariant, []).append(aggregate.aggregate_id)
    for invariant in rules.invariants:
        if not invariant.statement.strip():
            add("invariant", invariant.invariant_id, f"{invariant.invariant_id} states nothing.", "Domain Model")
        if len(owners.get(invariant.invariant_id, [])) != 1:
            add("invariant", invariant.invariant_id,
                f"{invariant.invariant_id} belongs to {len(owners.get(invariant.invariant_id, [])) or 'no'} aggregate; exactly one is required.",
                "Domain Model")
    for aggregate_id in sorted({a for a in aggregate_ids if aggregate_ids.count(a) > 1}):
        add("invariant", aggregate_id, f"{aggregate_id} is defined more than once.", "Domain Model")

    for interface in rules.interfaces:
        if not interface.contract_suite.strip():
            add("interface", interface.interface_id, f"{interface.interface_id} names no contract test suite.", "Interfaces")
        if not interface.implementations:
            add("interface", interface.interface_id, f"{interface.interface_id} lists no implementation.", "Interfaces")
        for component in interface.implementations:
            if component not in components:
                add("interface", interface.interface_id, f"{interface.interface_id} names {component}, which is not a component.", "Interfaces")
    return out


# ------------------------------------------------------------------------------------------------- edges

@dataclass(frozen=True)
class Edge:
    """One dependency found in the code: a file and line importing, extending or calling another."""
    source_component: str | None
    target_component: str | None
    source_path: str
    target_path: str
    relation: str = "IMPORTS"
    line: int = 0
    target_name: str = ""


def edge_findings(rules: EngineeringRules, edges: list[Edge]) -> list[Finding]:
    """Dependency edges against the design: forbidden edges, layer order and context isolation."""
    if not rules.defined:
        return []
    out: list[Finding] = []
    allowed = {(e.source, e.target): e for e in rules.allowed}
    forbidden = {(e.source, e.target): e for e in rules.forbidden}
    for edge in edges:
        where = f"{edge.source_path}:{edge.line}" if edge.line else edge.source_path
        evidence = f"{edge.relation} {edge.target_name or edge.target_path} in {edge.target_path}"
        if edge.source_component is None or edge.target_component is None:
            out.append(Finding("architecture", "design", f"The dependency from {edge.source_path} to {edge.target_path} "
                                                  "cannot be resolved to components.", path=where, evidence=evidence,
                               blocking=False, weight=MEASURED))
            continue
        source, target = edge.source_component, edge.target_component
        if source == target:
            continue
        if (source, target) in forbidden:
            out.append(Finding("architecture", forbidden[(source, target)].rule_id,
                               f"{source} depends on {target}, which {forbidden[(source, target)].rule_id} forbids.", path=where, evidence=evidence,
                               key=f"{source}->{target}:{edge.relation}"))
            continue
        source_layer, target_layer = rules.layer_of(source) or "", rules.layer_of(target) or ""
        source_order, target_order = rules.layer_order(source_layer), rules.layer_order(target_layer)
        if source_order is not None and target_order is not None and source_order < target_order:
            if not any(e.reason.strip() for e in rules.exceptions_between(source_layer, target_layer)):
                out.append(Finding("architecture", "design",
                                   f"{source} ({source_layer}) depends on {target} ({target_layer}), which points outward in the layer order.",
                                   path=where, evidence=evidence, key=f"{source}->{target}:{edge.relation}"))
        source_context, target_context = rules.context_of(source), rules.context_of(target)
        if source_context and target_context and source_context != target_context:
            rule = allowed.get((source, target))
            contract = rules.context(target_context)
            if rule is None:
                out.append(Finding("context", "design",
                                   f"{source} ({source_context}) reaches {target} ({target_context}) without an approved contract edge.",
                                   path=where, evidence=evidence, key=f"{source}->{target}:{edge.relation}"))
            elif contract is None or rule.contract != contract.contract:
                out.append(Finding("context", rule.rule_id,
                                   f"{source} reaches {target} as '{rule.contract}', not through {target_context}'s contract "
                                   f"'{contract.contract if contract else 'none'}'.", path=where, evidence=evidence,
                                   key=f"{source}->{target}:{edge.relation}"))
    return out


# ------------------------------------------------------------------------------------------------ measured

DEFAULT_THRESHOLDS: dict[str, float] = {
    "max_function_lines": 80, "max_class_lines": 400, "max_methods_per_class": 15,
    "max_methods_per_interface": 10, "max_outgoing_calls": 25,
}


@dataclass(frozen=True)
class Entity:
    """One parsed entity of the changed code, for the measured proxies."""
    name: str
    kind: str          # function | class | interface | method
    path: str
    lines: int = 0
    methods: int = 0
    outgoing_calls: int = 0
    line: int = 0


def measured_warnings(entities: list[Entity], thresholds: dict[str, float] | None = None) -> list[Finding]:
    """Proxies only: long functions and large classes, many methods on an interface, many outgoing calls."""
    limits = {**DEFAULT_THRESHOLDS, **{k: float(v) for k, v in (thresholds or {}).items() if k in DEFAULT_THRESHOLDS}}
    out: list[Finding] = []

    def warn(rule: str, message: str, entity: Entity) -> None:
        out.append(Finding("measured", rule, message, path=entity.path, lines=(entity.line, entity.line + max(entity.lines, 1) - 1) if entity.line else None,
                           evidence=f"{entity.kind} {entity.name}", blocking=False, weight=MEASURED))

    for entity in entities:
        if entity.kind in ("function", "method") and entity.lines > limits["max_function_lines"]:
            warn("SRP-FUNCTION", f"{entity.name} is {entity.lines} lines (limit {limits['max_function_lines']:g}); it may do more than one thing.", entity)
        if entity.kind == "class":
            if entity.lines > limits["max_class_lines"]:
                warn("SRP-CLASS", f"{entity.name} is {entity.lines} lines (limit {limits['max_class_lines']:g}); it may hold more than one responsibility.", entity)
            if entity.methods > limits["max_methods_per_class"]:
                warn("SRP-METHODS", f"{entity.name} has {entity.methods} methods (limit {limits['max_methods_per_class']:g}); it may hold more than one responsibility.", entity)
        if entity.kind == "interface" and entity.methods > limits["max_methods_per_interface"]:
            warn("ISP-INTERFACE", f"{entity.name} declares {entity.methods} methods (limit {limits['max_methods_per_interface']:g}); callers may depend on methods they do not use.", entity)
        if entity.outgoing_calls > limits["max_outgoing_calls"]:
            warn("COUPLING", f"{entity.name} calls {entity.outgoing_calls} other entities (limit {limits['max_outgoing_calls']:g}); it may know too many collaborators.", entity)
    return out


def duplicate_finding(path: str, lines: tuple[int, int], match: dict[str, Any], *, similarity: float,
                     blocking_threshold: float, warn_threshold: float, justified: bool = False) -> Finding | None:
    """A near-identical span as a finding: blocking at or above the blocking threshold, a warning between the two.
    A justified match is a warning that holds automatic release (a person decides)."""
    if similarity < warn_threshold:
        return None
    blocking = similarity >= blocking_threshold and not justified
    message = (f"Near-identical code: {match.get('similarity')} like {match.get('qualified_name') or match.get('path')} "
               f"at {match.get('path')}:{(match.get('lines') or [0])[0]}"
               + (" (justified by the Executor; a person decides)" if justified and similarity >= blocking_threshold else ""))
    return Finding("duplicate", "DRY", message, path=path, lines=lines, evidence=re.sub(r"\s+", " ", str(match))[:400],
                   blocking=blocking, weight=ENFORCED if blocking else MEASURED,
                   key=f"{match.get('path')}:{match.get('qualified_name') or ''}")
