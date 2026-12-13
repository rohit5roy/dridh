"""The engineering rules read from a Technical Design, and the deterministic checks on them."""

from __future__ import annotations

from dridh.engineering import design_findings, edge_findings, measured_warnings, parse_rules
from dridh.engineering.checks import Edge, Entity

HEADER = "# Shipping notifications - Technical Design Document\n\n> **Standards Version:** 2.4.0  \n"

DESIGN = HEADER + """
## Architecture Rules

### Layers

| Order | Layer | Purpose |
|---|---|---|
| 1 | domain | Rules and model |
| 2 | application | Use cases |
| 3 | infrastructure | Senders and stores |

### Component Placement

| Component | Layer | Context |
|---|---|---|
| CMP-01 | domain | BC-01 |
| CMP-02 | application | BC-01 |
| CMP-03 | infrastructure | BC-01 |
| CMP-04 | domain | BC-02 |

### Allowed Dependencies

| Rule | From | To | Contract | Reason |
|---|---|---|---|---|
| AR-01 | CMP-02 | CMP-01 | - | The use case asks the domain |
| AR-02 | CMP-03 | CMP-04 | shipping-api | The sender asks the shipping rules |

### Forbidden Dependencies

| Rule | From | To | Reason |
|---|---|---|---|
| AR-03 | CMP-01 | CMP-03 | The domain never knows the sender |

### Layer Exceptions

| Rule | From layer | To layer | Reason |
|---|---|---|---|
| AR-04 | application | infrastructure | The composition root wires them |

## Bounded Contexts

| Context | Name | Components | Contract kind | Contract |
|---|---|---|---|---|
| BC-01 | Orders | CMP-01, CMP-02, CMP-03 | API | orders-api |
| BC-02 | Shipping | CMP-04 | API | shipping-api |

## Domain Model

### Aggregates

| Aggregate | Name | Context | Invariants |
|---|---|---|---|
| AGG-01 | Order | BC-01 | INV-01 |
| AGG-02 | Shipment | BC-02 | INV-02 |

### Invariants

| Invariant | Statement |
|---|---|
| INV-01 | An order has at least one line |
| INV-02 | A shipment is sent once |

## Interfaces

| Interface | Port | Implementations | Contract test suite |
|---|---|---|---|
| IF-01 | Notifier | CMP-03, CMP-02 | tests/contract/test_notifier.py |

## Glossary

| Term | Meaning |
|---|---|
| Shipment | One hand-over to a carrier |

## Engineering Standards

| Setting | Value | Why |
|---|---|---|
| style | mixed | The project's own choice |
"""

COMPONENTS = {"CMP-01", "CMP-02", "CMP-03", "CMP-04"}


def test_every_rule_is_read_with_its_stable_id():
    rules = parse_rules(DESIGN)
    assert rules.defined
    assert [layer.name for layer in rules.layers] == ["domain", "application", "infrastructure"]
    assert rules.layer_of("CMP-02") == "application" and rules.context_of("CMP-04") == "BC-02"
    assert [e.rule_id for e in rules.allowed] == ["AR-01", "AR-02"] and rules.allowed[1].contract == "shipping-api"
    assert [e.rule_id for e in rules.forbidden] == ["AR-03"]
    assert rules.exceptions[0].from_layer == "application"
    assert rules.context("BC-02").contract == "shipping-api"
    assert [i.invariant_id for i in rules.invariants_of("AGG-01")] == ["INV-01"]
    assert rules.interfaces[0].implementations == ("CMP-03", "CMP-02")
    assert rules.standards == {"style": "mixed"}


def test_a_design_that_predates_the_sections_defines_nothing_and_blocks_nothing():
    old = HEADER.replace("2.4.0", "2.3.0") + "\n## Design Summary\n\nA sender for shipping notices.\n"
    rules = parse_rules(old)
    assert not rules.defined
    assert design_findings(rules, COMPONENTS) == [] and edge_findings(rules, []) == []


def test_a_consistent_design_has_no_findings():
    assert design_findings(parse_rules(DESIGN), COMPONENTS) == []


def test_every_component_is_placed_once_in_a_listed_layer_and_context():
    broken = DESIGN.replace("| CMP-04 | domain | BC-02 |", "| CMP-04 | domain | BC-99 |")
    found = design_findings(parse_rules(broken), COMPONENTS)
    assert any("CMP-04 is placed in context 'BC-99'" in f.message for f in found)
    found = design_findings(parse_rules(DESIGN), COMPONENTS | {"CMP-05"})
    assert any("CMP-05 has no layer and bounded context" in f.message for f in found)


def test_a_dependency_that_points_outward_needs_a_reasoned_exception():
    rules = parse_rules(DESIGN.replace("| AR-01 | CMP-02 | CMP-01 | - | The use case asks the domain |",
                                       "| AR-01 | CMP-01 | CMP-02 | - | The domain calls back |"))
    found = design_findings(rules, COMPONENTS)
    assert any("points outward" in f.message for f in found)
    with_exception = parse_rules(DESIGN.replace("| AR-01 | CMP-02 | CMP-01 | - | The use case asks the domain |",
                                                "| AR-01 | CMP-01 | CMP-02 | - | The domain calls back |")
                                 .replace("| AR-04 | application | infrastructure | The composition root wires them |",
                                          "| AR-04 | domain | application | The domain calls back for one workflow |"))
    assert not any("points outward" in f.message for f in design_findings(with_exception, COMPONENTS))


def test_crossing_into_a_context_goes_through_its_contract():
    wrong = DESIGN.replace("| AR-02 | CMP-03 | CMP-04 | shipping-api |", "| AR-02 | CMP-03 | CMP-04 | orders-api |")
    found = design_findings(parse_rules(wrong), COMPONENTS)
    assert any("not through its contract 'shipping-api'" in f.message for f in found)


def test_a_pair_cannot_be_both_allowed_and_forbidden():
    both = DESIGN.replace("| AR-03 | CMP-01 | CMP-03 | The domain never knows the sender |",
                          "| AR-03 | CMP-03 | CMP-04 | The domain never knows the sender |")
    found = design_findings(parse_rules(both), COMPONENTS)
    assert any("both allowed and forbidden" in f.message for f in found)


def test_invariants_belong_to_exactly_one_aggregate_and_interfaces_name_their_suite():
    broken = DESIGN.replace("| AGG-02 | Shipment | BC-02 | INV-02 |", "| AGG-02 | Shipment | BC-02 | INV-01 |")
    broken = broken.replace("| IF-01 | Notifier | CMP-03, CMP-02 | tests/contract/test_notifier.py |",
                            "| IF-01 | Notifier | CMP-03, CMP-02 | - |")
    found = design_findings(parse_rules(broken), COMPONENTS)
    assert any("INV-01 belongs to 2 aggregate" in f.message for f in found)
    assert any("IF-01 names no contract test suite" in f.message for f in found)


def test_edges_are_checked_against_forbidden_rules_layers_and_contexts():
    rules = parse_rules(DESIGN)
    edges = [
        Edge("CMP-01", "CMP-03", "src/shipping/order.py", "src/shipping/sender.py", line=12),       # forbidden
        Edge("CMP-03", "CMP-04", "src/shipping/sender.py", "src/shipping/rules.py", line=7),       # allowed through the contract
        Edge("CMP-02", "CMP-04", "src/shipping/notify.py", "src/shipping/rules.py", line=3),       # cross-context, no rule
        Edge(None, "CMP-04", "src/mystery.py", "src/shipping/rules.py", line=1),                  # unresolved
    ]
    found = edge_findings(rules, edges)
    assert any(f.rule == "AR-03" and f.blocking for f in found)
    assert not any(f.path == "src/shipping/sender.py:7" for f in found)
    assert any("without an approved contract edge" in f.message for f in found)
    unresolved = [f for f in found if "cannot be resolved" in f.message]
    assert unresolved and not unresolved[0].blocking


def test_measured_proxies_warn_and_never_block():
    entities = [
        Entity("place_order", "function", "src/orders.py", lines=120, line=10),
        Entity("OrderService", "class", "src/orders.py", lines=80, methods=20, line=1),
        Entity("Notifier", "interface", "src/ports.py", methods=12, line=1),
        Entity("checkout", "function", "src/checkout.py", lines=10, outgoing_calls=30, line=1),
        Entity("small", "function", "src/small.py", lines=5),
    ]
    found = measured_warnings(entities)
    rules = {f.rule for f in found}
    assert {"SRP-FUNCTION", "SRP-METHODS", "ISP-INTERFACE", "COUPLING"} <= rules
    assert all(not f.blocking and f.weight == "measured" for f in found)
    assert not any(f.rule == "SRP-CLASS" for f in found)  # 400-line limit not reached
    assert measured_warnings(entities, {"max_function_lines": 200}) and not any(
        f.rule == "SRP-FUNCTION" for f in measured_warnings(entities, {"max_function_lines": 200}))
