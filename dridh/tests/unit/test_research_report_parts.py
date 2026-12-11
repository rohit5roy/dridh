"""The parts of a report Dridh draws from recorded data (RESEARCH-REPORT-FORMATS.md, Charts), and the number check.
Synthetic inputs only: no dossier from real use."""
from __future__ import annotations

from decimal import Decimal

from dridh.research import report

CARD = {
    "options": [{"id": "build"}, {"id": "vendor_a"}], "leader": "build", "scored_weight": "100",
    "lead_depends_on_assumptions": False,
    "criteria": [{"criterion": "cost", "weight": "60", "scores": {"build": {"state": "SUPPORTED"}, "vendor_a": {"state": "MISSING"}}},
                 {"criterion": "lock_in", "weight": "40", "scores": {"build": {"state": "ASSUMPTION"}, "vendor_a": {"state": "SUPPORTED"}}}],
    "results": [{"option": "build", "total": ["70.00", "70.00"]}, {"option": "vendor_a", "total": ["20.00", "80.00"]}],
    "sensitivity": [{"criterion": "cost", "weight_change": "-10", "leader": "build", "leader_changes": False}],
}
DOSSIER = {
    "session": {"id": "RS-001", "mode": "comparison", "question": "q"},
    "plan": {"comparison": {"weights": {"cost": "60", "lock_in": "40"},
                            "criteria": [{"id": "cost", "definition": "Three-year cost"}, {"id": "lock_in", "definition": "How hard to leave"}]}},
    "sections": {"scorecard": CARD}, "findings": [
        {"finding_id": "F-001", "claim": "The worker retries on timeout.", "classification": "VERIFIED", "evidence": [], "numbers": []},
        {"finding_id": "F-002", "claim": "No idempotency key is sent.", "classification": "VERIFIED", "evidence": [], "numbers": []},
        {"finding_id": "F-003", "claim": "Refunds post twice.", "classification": "VERIFIED", "evidence": [], "numbers": []}],
    "calculations": [],
}


def test_scores_are_drawn_as_ranges_with_the_leader_and_sensitivity() -> None:
    lines = "\n".join(report._auto("scores", DOSSIER, {}))
    assert "| build (leader) | 70.00–70.00 |" in lines and "| vendor_a | 20.00–80.00 |" in lines
    assert "▒" in lines  # vendor_a's range is shaded where it could move
    assert "The leader holds when any single weight moves by 10 points." in lines


def test_the_matrix_marks_supported_assumed_and_missing_cells() -> None:
    lines = report._auto("matrix", DOSSIER, {})
    assert "| cost | ✓ | ? |" in lines and "| lock_in | ~ | ✓ |" in lines


def test_the_weights_are_charted_from_the_confirmed_comparison() -> None:
    text = "\n".join(report._auto("compare", DOSSIER, {}))
    assert "xychart-beta" in text and "bar [60, 40]" in text and "| cost | Three-year cost | 60 |" in text


def test_a_cause_chain_is_drawn_only_from_recorded_causes() -> None:
    assert report._auto("cause_chain", DOSSIER, {"links": []}) == []  # nothing recorded, nothing drawn
    links = {"links": [{"from": "F-001", "to": "F-003", "relation": "causes"}, {"from": "F-002", "to": "F-003", "relation": "causes"},
                       {"from": "F-001", "to": "F-002", "relation": "supports"}]}
    text = "\n".join(report._auto("cause_chain", DOSSIER, links))
    assert "F001 --> F003" in text and "F002 --> F003" in text and "F001 --> F002" not in text


def test_cost_shows_current_estimates_and_names_superseded_ones() -> None:
    out = {"value": "100", "unit": "USD"}
    structure = {"estimates": [
        {"estimate_id": "EST-001", "metric": "Build", "unit": "USD", "current": False, "scenarios": {"mid": {"calculation": "CAL-001", "output": out}}},
        {"estimate_id": "EST-002", "metric": "Build", "unit": "USD", "current": True,
         "scenarios": {"low": {"calculation": "CAL-002", "output": {"value": "80", "unit": "USD"}},
                       "mid": {"calculation": "CAL-003", "output": out}}}]}
    text = "\n".join(report._auto("cost", DOSSIER, structure))
    assert "| Build [^EST-002] | 80 USD [^CAL-002] | 100 USD [^CAL-003] | – |" in text
    assert "EST-001" in text.split("Superseded estimates")[1]  # never shown as current


def test_architecture_needs_at_least_two_components() -> None:
    one = {"tags": {"F-001": [{"kind": "component", "value": "worker"}]}, "links": []}
    assert report._auto("architecture", DOSSIER, one) == []
    two = {"tags": {"F-001": [{"kind": "component", "value": "worker"}], "F-002": [{"kind": "component", "value": "gateway"}]},
           "links": [{"from": "F-001", "to": "F-002", "relation": "causes"}]}
    text = "\n".join(report._auto("architecture", DOSSIER, two))
    assert 'C2["worker"]' in text and "C2 -- causes --> C1" in text


def test_numbers_are_read_with_their_shown_precision() -> None:
    assert report._numbers("about 1.8M a year") == [(Decimal("1.8") * 1_000_000, Decimal("0.05") * 1_000_000)]
    assert [v for v, _ in report._numbers("between 2,000 and 6000 (Q2) [F-001]")] == [Decimal(2000), Decimal(6000)]


def test_readers_without_footnotes_get_brackets_and_a_notes_list() -> None:
    from dridh.research.report import for_readers

    text = "## The answer\n\nIt rounds [^F-001][^F-002]. Fees apply [^EST-001].\n\n---\n\n[^F-001]: F-001, the source says this: a.\n[^F-002]: F-002, b.\n[^EST-001]: EST-001, an estimate.\n"
    shown = for_readers(text)
    assert "[^" not in shown and "It rounds [F-001, F-002]. Fees apply [EST-001]." in shown
    assert shown.endswith("## Notes\n\n- **F-001**: the source says this: a.\n- **F-002**: b.\n- **EST-001**: an estimate.\n")
