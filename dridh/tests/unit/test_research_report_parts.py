"""The parts of a report Dridh draws from recorded data (RESEARCH-REPORT-FORMATS.md, Charts), and the number check.
Synthetic inputs only: no dossier from real use."""
from __future__ import annotations

from decimal import Decimal

import pytest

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
                       "mid": {"calculation": "CAL-003", "output": out},
                       "high": {"calculation": "CAL-004", "output": {"value": "120.0", "unit": "USD"}}}}]}
    text = "\n".join(report._auto("cost", DOSSIER, structure))
    assert "| Build [^EST-002] | 80 USD [^CAL-002] | 100 USD [^CAL-003] | 120 USD [^CAL-004] |" in text  # 120.0 shown as 120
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


# ---------------------------------------------------------------------------------------------- the further charts

def test_score_ranges_are_charted_as_two_bars_per_option() -> None:
    text = "\n".join(report._auto("scores", DOSSIER, {}))
    assert 'x-axis ["build", "vendor_a"]' in text and "bar [70, 80]" in text and "bar [70, 20]" in text


def test_sensitivity_is_drawn_from_the_leaders_lead_and_only_when_recorded() -> None:
    assert report._auto("sensitivity", DOSSIER, {}) == []  # an older scorecard without the lead: nothing drawn
    card = {**CARD, "sensitivity": [{"criterion": "cost", "weight_change": "-10", "leader": "build", "leader_changes": False, "lead": "12.5"},
                                    {"criterion": "cost", "weight_change": "10", "leader": "vendor_a", "leader_changes": True, "lead": "-3"}]}
    text = "\n".join(report._auto("sensitivity", {**DOSSIER, "sections": {"scorecard": card}}, {}))
    assert "xychart-beta horizontal" in text and "bar [12.5]" in text and "bar [-3]" in text and 'y-axis "Lead" -3 --> 12.5' in text
    assert "| cost | 12.5 | -3 |" in text
    assert "the first is the lead with its weight 10 points lower, the second with it 10 points higher" in text  # no legend in the chart


def test_an_estimates_parts_are_a_pie_and_its_years_a_running_total() -> None:
    def cal(cid: str, value: str) -> dict:
        return {"calculation": cid, "output": {"value": value, "unit": "USD"}}
    structure = {"estimates": [{"estimate_id": "EST-001", "metric": "Three-year cost", "unit": "USD", "current": True,
                                "scenarios": {"mid": cal("CAL-001", "300")}}],
                 "charts": {"estimate_detail": {"EST-001": {"parts": {"Licences": cal("CAL-002", "200"), "Support": cal("CAL-003", "100")},
                                                            "years": [{"label": "Year 1", **cal("CAL-004", "120")},
                                                                      {"label": "Year 2", **cal("CAL-005", "90")},
                                                                      {"label": "Year 3", **cal("CAL-006", "90")}]}}}}
    text = "\n".join(report._auto("cost", DOSSIER, structure))
    assert "pie title Three-year cost in USD" in text and '"Licences" : 200' in text and "[^CAL-002]" in text
    assert "bar [120, 90, 90]" in text and "line [120, 210, 300]" in text and "[^CAL-005]" in text


def test_a_timeline_lists_its_events_in_date_order_with_their_findings() -> None:
    charts = {"events": {"title": "Releases", "events": [{"date": "2023-05", "text": "First release: beta", "findings": ["F-001"]},
                                                         {"date": "2024-02-10", "text": "Version 2", "findings": ["F-002"]}]}}
    text = "\n".join(report._auto("timeline", DOSSIER, {"charts": charts}))
    assert "timeline" in text and "    2023-05 : First release  beta" in text and "- 2024-02-10: Version 2 [^F-002]" in text


def test_phases_are_a_gantt_with_what_each_waits_for() -> None:
    charts = {"phases": {"title": "Rollout", "proposal": True, "phases": [
        {"id": "P1", "name": "Pilot", "days": 20, "after": [], "findings": []},
        {"id": "P2", "name": "Rollout", "days": 40, "after": ["P1"], "findings": ["F-003"]}]}}
    text = "\n".join(report._auto("phases", DOSSIER, {"charts": charts}))
    assert "gantt" in text and "Pilot :P1, 2000-01-01, 20d" in text and "Rollout :P2, after P1, 40d" in text
    assert "No dates were recorded" in text and "P1 --> P2" in text and "Proposed by the research" in text
    dated = {"phases": {"title": "Plan", "proposal": False, "phases": [
        {"id": "P1", "name": "Build", "start": "2026-01-05", "end": "2026-03-01", "days": None, "after": [], "findings": ["F-001"]}]}}
    text = "\n".join(report._auto("phases", DOSSIER, {"charts": dated}))
    assert "Build :P1, 2026-01-05, 2026-03-01" in text and "axisFormat %Y-%m" in text and "No dates" not in text


def test_positions_are_a_quadrant_chart_and_say_they_are_a_judgement() -> None:
    charts = {"positions": {"title": "Effort and impact", "x": {"name": "Effort", "low": "Little effort", "high": "Much effort"},
                            "y": {"name": "Impact", "low": "Small impact", "high": "Large impact"}, "quadrants": ["Big bets", "Quick wins"],
                            "items": [{"name": "Option A", "x": 0.2, "y": 0.8, "findings": ["F-001"]},
                                      {"name": "Option B", "x": 0.7, "y": 0.35, "findings": ["F-002", "F-003"]}]}}
    text = "\n".join(report._auto("positions", DOSSIER, {"charts": charts}))
    assert "quadrantChart" in text and "x-axis Little effort --> Much effort" in text and "Option A: [0.20, 0.80]" in text
    assert "quadrant-1 Big bets" in text and "the research's judgement" in text and "| Option B | 0.70 | 0.35 | [^F-002][^F-003] |" in text


def test_a_walkthrough_is_a_sequence_diagram() -> None:
    charts = {"walkthrough": {"title": "A refund", "steps": [
        {"from": "Webhook", "to": "refund()", "text": "posts the refund", "findings": ["F-002"]},
        {"from": "Queue worker", "to": "refund()", "text": "retries: on timeout", "findings": ["F-001"]}]}}
    text = "\n".join(report._auto("sequence", DOSSIER, {"charts": charts}))
    assert "sequenceDiagram" in text and "participant A2 as refund" in text and "A3->>A2: retries  on timeout" in text
    assert "2. Queue worker → refund(): retries: on timeout [^F-001]" in text


def test_nothing_is_drawn_without_records() -> None:
    for part in ("timeline", "phases", "positions", "sequence"):
        assert report._auto(part, DOSSIER, {"charts": {}}) == []


def test_pages_from_the_signed_in_browser_are_marked_private_in_the_report() -> None:
    """Evidence read with the person's logins is theirs: the report says so above the answer and beside each source."""
    browser = {"evidence_id": "EV-002", "revision": 1, "type": "BROWSER", "excerpts": [],
               "source": {"title": "Team dashboard", "url": "https://intranet.example/dash", "private": True}}
    web = {"evidence_id": "EV-001", "revision": 1, "type": "WEB", "excerpts": [], "source": {"title": "Docs", "url": "https://example.com"}}
    dossier = {"session": {"id": "RS-001", "mode": "codebase", "question": "q"}, "plan": {},
               "findings": [{"finding_id": "F-001", "claim": "Two teams use it.", "classification": "VERIFIED",
                             "evidence": [{"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.1@1"},
                                          {"evidence_id": "EV-002", "revision": 1, "ref": "EV-002.1@1"}], "numbers": []}],
               "evidence": [web, browser], "calculations": []}
    synthesis = {"title": "Usage", "answer": {"text": "Two teams use it [F-001].", "sure": "high", "why_sure": "x [F-001]."},
                 "actions": [{"text": "Keep it."}]}
    text = report.compose(dossier, {}, synthesis, revision=1, dossier_revision=1, generated_at="2026-01-01T00:00:00")
    assert "> **Private evidence:** some sources are pages from your signed-in browser" in text
    assert "- EV-002: [Team dashboard](https://intranet.example/dash) · **private: from your signed-in browser**" in text
    assert "- EV-001: [Docs](https://example.com)\n" in text + "\n"  # a public source is not marked
    public = {**dossier, "evidence": [web], "findings": [{**dossier["findings"][0], "evidence": dossier["findings"][0]["evidence"][:1]}]}
    assert "Private evidence" not in report.compose(public, {}, synthesis, revision=1, dossier_revision=1, generated_at="2026-01-01T00:00:00")



def _kind_dossier(mode: str) -> dict:
    return {"session": {"id": "RS-001", "mode": mode, "question": "q"}, "plan": {"questions": ["What happens?"], "question_ids": ["Q1"]},
            "findings": [{"finding_id": "F-001", "claim": "It happens on retry.", "classification": "VERIFIED", "question": "Q1",
                          "evidence": [], "numbers": []}], "evidence": [], "calculations": [], "sections": {}}


def _kind_synthesis(mode: str, dossier: dict) -> dict:
    parts = {}
    for pid, _title, who in report.FORMATS[mode]:
        if who == "agent":
            parts[pid] = {"paragraphs": ["It happens on retry [F-001]."]}
        elif pid not in report.OPTIONAL_PARTS.get(mode, set()) and not any(str(x).strip() for x in report._auto(pid, dossier, {})):
            parts[pid] = {"state": "not_available", "why": "Nothing was recorded for it."}
    return {"dossier_revision": 1, "title": "It happens on retry",
            "answer": {"text": "It happens on retry [F-001].", "sure": "high", "why_sure": "The code shows it [F-001]."},
            "actions": [{"text": "Guard the retry."}], "parts": parts}


@pytest.mark.parametrize("mode", sorted(report.FORMATS))
def test_every_kind_of_research_composes_a_report_with_each_required_part(mode: str) -> None:
    dossier = _kind_dossier(mode)
    synthesis = _kind_synthesis(mode, dossier)
    assert report.check(dossier, {}, synthesis) == []
    text = report.compose(dossier, {}, synthesis, revision=1, dossier_revision=1, generated_at="2026-01-01T00:00:00")
    for pid, title, _who in report.FORMATS[mode]:
        if pid not in report.OPTIONAL_PARTS.get(mode, set()):
            assert f"## {title}\n" in text, (mode, title)
    assert "| **Q1** | What happens? | Answered |" in text


@pytest.mark.parametrize("mode", sorted(report.FORMATS))
def test_every_kind_refuses_a_report_that_leaves_out_one_of_its_own_parts(mode: str) -> None:
    dossier = _kind_dossier(mode)
    synthesis = _kind_synthesis(mode, dossier)
    first = next(pid for pid, _t, who in report.FORMATS[mode] if who == "agent")
    del synthesis["parts"][first]
    assert any(p.startswith(f"parts.{first}: write") for p in report.check(dossier, {}, synthesis))
