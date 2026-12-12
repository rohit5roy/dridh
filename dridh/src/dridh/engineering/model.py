"""The engineering rules of an approved Technical Design, read from its Markdown.

Standards 2.4.0 adds these sections to the TDD; a design written with an older template has none of
them and defines nothing (the checks then say "not defined in the design"). The tables are read by
their subsection heading and header, never from prose, so the same document always gives the same rules.

IDs are stable: ``LAY-NN`` (layers), ``AR-NN`` (architecture rules, allowed or forbidden),
``BC-NN`` (bounded contexts), ``AGG-NN`` (aggregates), ``INV-NN`` (invariants) and ``IF-NN``
(interfaces). A CMP belongs to one layer and one context; an edge between contexts is allowed only
through the target context's public contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from dridh.document_contracts.markdown import Heading, Table, parse_headings, parse_tables, plain

_CMP = re.compile(r"CMP-\d{2}")
_LAY = re.compile(r"LAY-\d{2}")
_AR = re.compile(r"AR-\d{2}")
_BC = re.compile(r"BC-\d{2}")
_AGG = re.compile(r"AGG-\d{2}")
_INV = re.compile(r"INV-\d{2}")
_IF = re.compile(r"IF-\d{2}")

# The sections of the design this module reads (level-2 headings), and their tables (level-3 headings).
ARCHITECTURE = "architecture rules"
CONTEXTS = "bounded contexts"
DOMAIN = "domain model"
INTERFACES = "interfaces"
GLOSSARY = "glossary"
ENGINEERING = "engineering standards"

_HEADINGS = {
    "layers": "layers", "component placement": "placement", "allowed dependencies": "allowed",
    "forbidden dependencies": "forbidden", "layer exceptions": "exceptions",
}
_DOMAIN_HEADINGS = {"aggregates": "aggregates", "invariants": "invariants"}


def _norm(text: str) -> str:
    return " ".join(plain(text).lower().split())


def _header(table: Table) -> tuple[str, ...]:
    return tuple(_norm(cell) for cell in table.header)


def _cell(row: Any, index: int) -> str:
    return plain(row.cells[index]).strip() if index < len(row.cells) else ""


def _first(text: str, pattern: re.Pattern[str], fallback: str = "") -> str:
    match = pattern.search(text)
    return match.group(0) if match else fallback


def _sections(content: str) -> list[tuple[Heading, str]]:
    """Each heading with the text under it, up to the next heading of the same or a higher level."""
    lines = content.splitlines()
    headings = parse_headings(content)
    out: list[tuple[Heading, str]] = []
    for index, heading in enumerate(headings):
        end = next((h.line - 1 for h in headings[index + 1:] if h.level <= heading.level), len(lines))
        out.append((heading, "\n".join(lines[heading.line:end]).strip()))
    return out


def _by_title(content: str, titles: dict[str, str], level: int = 3) -> dict[str, str]:
    """Subsection bodies by their role, from their heading title (``### Allowed Dependencies``)."""
    found: dict[str, str] = {}
    for heading, body in _sections(content):
        if heading.level != level:
            continue
        role = titles.get(_norm(heading.title))
        if role and role not in found:
            found[role] = body
    return found


@dataclass(frozen=True)
class LayerRule:
    layer_id: str
    order: int
    name: str
    purpose: str = ""


@dataclass(frozen=True)
class ComponentPlacement:
    component_id: str
    layer: str
    context: str


@dataclass(frozen=True)
class EdgeRule:
    rule_id: str
    source: str
    target: str
    contract: str = "-"
    reason: str = ""
    forbidden: bool = False


@dataclass(frozen=True)
class LayerException:
    rule_id: str
    from_layer: str
    to_layer: str
    reason: str = ""


@dataclass(frozen=True)
class ContextRule:
    context_id: str
    name: str
    components: tuple[str, ...] = ()
    contract_kind: str = ""
    contract: str = ""


@dataclass(frozen=True)
class AggregateRule:
    aggregate_id: str
    name: str
    context: str
    invariants: tuple[str, ...] = ()


@dataclass(frozen=True)
class InvariantRule:
    invariant_id: str
    statement: str
    aggregate: str | None = None


@dataclass(frozen=True)
class InterfaceRule:
    interface_id: str
    port: str
    implementations: tuple[str, ...] = ()
    contract_suite: str = ""


@dataclass(frozen=True)
class EngineeringRules:
    layers: tuple[LayerRule, ...] = ()
    placements: tuple[ComponentPlacement, ...] = ()
    allowed: tuple[EdgeRule, ...] = ()
    forbidden: tuple[EdgeRule, ...] = ()
    exceptions: tuple[LayerException, ...] = ()
    contexts: tuple[ContextRule, ...] = ()
    aggregates: tuple[AggregateRule, ...] = ()
    invariants: tuple[InvariantRule, ...] = ()
    interfaces: tuple[InterfaceRule, ...] = ()
    glossary: tuple[tuple[str, str], ...] = ()
    standards: dict[str, str] = field(default_factory=dict)

    # ----------------------------------------------------------------------------------------------- lookups
    @property
    def defined(self) -> bool:
        return bool(self.layers or self.placements or self.contexts or self.aggregates or self.interfaces)

    def layer_names(self) -> tuple[str, ...]:
        """Layer names, and their IDs, as they may be written in a placement or rule."""
        return tuple(name for layer in self.layers for name in (layer.name, layer.layer_id))

    def layer_order(self, name: str) -> int | None:
        for layer in self.layers:
            if name in (layer.name, layer.layer_id):
                return layer.order
        return None

    def placement(self, component_id: str) -> ComponentPlacement | None:
        return next((p for p in self.placements if p.component_id == component_id), None)

    def context(self, context_id: str) -> ContextRule | None:
        return next((c for c in self.contexts if c.context_id == context_id), None)

    def context_of(self, component_id: str) -> str | None:
        placed = self.placement(component_id)
        return placed.context if placed else None

    def layer_of(self, component_id: str) -> str | None:
        placed = self.placement(component_id)
        return placed.layer if placed else None

    def invariants_of(self, aggregate_id: str) -> tuple[InvariantRule, ...]:
        return tuple(i for i in self.invariants if i.aggregate == aggregate_id)

    def exceptions_between(self, from_layer: str, to_layer: str) -> list[LayerException]:
        return [e for e in self.exceptions if {e.from_layer, e.to_layer} == {from_layer, to_layer}]

    # ----------------------------------------------------------------------------------------------- records
    def to_json(self) -> dict[str, Any]:
        """The rules as plain data (stored with the plan; no Markdown is kept twice)."""
        from dataclasses import asdict

        return {key: [asdict(item) for item in value] if isinstance(value, tuple) else
                ({k: list(v) for k, v in value.items()} if key == "standards" else dict(value))
                for key, value in (("layers", self.layers), ("placements", self.placements), ("allowed", self.allowed),
                                   ("forbidden", self.forbidden), ("exceptions", self.exceptions), ("contexts", self.contexts),
                                   ("aggregates", self.aggregates), ("invariants", self.invariants), ("interfaces", self.interfaces),
                                   ("glossary", self.glossary), ("standards", self.standards))}

    @classmethod
    def from_json(cls, data: dict[str, Any] | None) -> EngineeringRules:
        if not data:
            return cls()
        return cls(
            layers=tuple(LayerRule(**item) for item in data.get("layers") or []),
            placements=tuple(ComponentPlacement(**item) for item in data.get("placements") or []),
            allowed=tuple(EdgeRule(**item) for item in data.get("allowed") or []),
            forbidden=tuple(EdgeRule(**item) for item in data.get("forbidden") or []),
            exceptions=tuple(LayerException(**item) for item in data.get("exceptions") or []),
            contexts=tuple(ContextRule(**{**item, "components": tuple(item.get("components") or ())}) for item in data.get("contexts") or []),
            aggregates=tuple(AggregateRule(**{**item, "invariants": tuple(item.get("invariants") or ())}) for item in data.get("aggregates") or []),
            invariants=tuple(InvariantRule(**item) for item in data.get("invariants") or []),
            interfaces=tuple(InterfaceRule(**{**item, "implementations": tuple(item.get("implementations") or ())}) for item in data.get("interfaces") or []),
            glossary=tuple(tuple(item) for item in data.get("glossary") or []),
            standards={str(k): str(v) for k, v in (data.get("standards") or {}).items()},
        )


def _table(content: str, header_words: tuple[str, ...]) -> Table | None:
    for table in parse_tables(content):
        if all(any(word in cell for cell in _header(table)) for word in header_words):
            return table
    return None


def _rows(content: str, header_words: tuple[str, ...]) -> list[tuple[int, Any]]:
    table = _table(content, header_words)
    return [] if table is None else [(table.line, row) for row in table.rows]


def parse_rules(content: str) -> EngineeringRules:
    """Read the engineering sections of a Technical Design. Missing sections simply define nothing."""
    parts = _by_title(content, {ARCHITECTURE: "architecture", CONTEXTS: "contexts", DOMAIN: "domain",
                                INTERFACES: "interfaces", GLOSSARY: "glossary", ENGINEERING: "engineering"}, level=2)

    architecture = parts.get("architecture", "")
    subs = _by_title(architecture, _HEADINGS)

    layers: list[LayerRule] = []
    for _line, row in _rows(subs.get("layers", ""), ("order", "layer")):
        name = _cell(row, 1)
        if not name:
            continue
        order = _cell(row, 0)
        layer_id = _first(_cell(row, 2) if len(row.cells) > 2 else "", _LAY) or f"LAY-{len(layers) + 1:02d}"
        layers.append(LayerRule(layer_id, int(order) if order.isdigit() else len(layers) + 1, name, _cell(row, 2)))

    placements: list[ComponentPlacement] = []
    for _line, row in _rows(subs.get("placement", ""), ("component", "layer")):
        component = _first(_cell(row, 0), _CMP)
        if component:
            placements.append(ComponentPlacement(component, _cell(row, 1), _first(_cell(row, 2), _BC)))

    def edges(role: str, *, forbidden: bool) -> list[EdgeRule]:
        out = []
        for _line, row in _rows(subs.get(role, ""), ("from", "to")):
            rule = _first(_cell(row, 0), _AR)
            source, target = _first(_cell(row, 1), _CMP), _first(_cell(row, 2), _CMP)
            if rule and source and target:
                out.append(EdgeRule(rule, source, target, _cell(row, 3) or "-", _cell(row, 4), forbidden))
        return out

    exceptions: list[LayerException] = []
    for _line, row in _rows(subs.get("exceptions", ""), ("from", "to")):
        rule = _first(_cell(row, 0), _AR)
        if rule:
            exceptions.append(LayerException(rule, _cell(row, 1), _cell(row, 2), _cell(row, 3)))

    contexts: list[ContextRule] = []
    for _line, row in _rows(parts.get("contexts", ""), ("context",)):
        context_id = _first(_cell(row, 0), _BC)
        if context_id:
            contexts.append(ContextRule(context_id, _cell(row, 1), tuple(_CMP.findall(_cell(row, 2))),
                                        _cell(row, 3), _cell(row, 4)))

    domain = parts.get("domain", "")
    domain_subs = _by_title(domain, _DOMAIN_HEADINGS)
    aggregates: list[AggregateRule] = []
    for _line, row in _rows(domain_subs.get("aggregates", ""), ("aggregate",)):
        aggregate_id = _first(_cell(row, 0), _AGG)
        if aggregate_id:
            aggregates.append(AggregateRule(aggregate_id, _cell(row, 1), _first(_cell(row, 2), _BC),
                                            tuple(_INV.findall(_cell(row, 3)))))
    invariants: list[InvariantRule] = []
    for _line, row in _rows(domain_subs.get("invariants", ""), ("invariant",)):
        invariant_id = _first(_cell(row, 0), _INV)
        if invariant_id:
            owner = next((a.aggregate_id for a in aggregates if invariant_id in a.invariants), None)
            invariants.append(InvariantRule(invariant_id, _cell(row, 1), owner))

    interfaces: list[InterfaceRule] = []
    for _line, row in _rows(parts.get("interfaces", ""), ("interface",)):
        interface_id = _first(_cell(row, 0), _IF)
        if interface_id:
            suite = _cell(row, 3)
            interfaces.append(InterfaceRule(interface_id, _cell(row, 1), tuple(_CMP.findall(_cell(row, 2))), "" if suite in ("-", "N/A") else suite))

    glossary: list[tuple[str, str]] = []
    for _line, row in _rows(parts.get("glossary", ""), ("term",)):
        if _cell(row, 0):
            glossary.append((_cell(row, 0), _cell(row, 1)))

    standards: dict[str, str] = {}
    for _line, row in _rows(parts.get("engineering", ""), ("setting",)):
        if _cell(row, 0):
            standards[_cell(row, 0)] = _cell(row, 1)

    return EngineeringRules(tuple(layers), tuple(placements), tuple(edges("allowed", forbidden=False)),
                            tuple(edges("forbidden", forbidden=True)), tuple(exceptions), tuple(contexts),
                            tuple(aggregates), tuple(invariants), tuple(interfaces), tuple(glossary), standards)
