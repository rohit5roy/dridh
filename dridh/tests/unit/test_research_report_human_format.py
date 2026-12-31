"""Unit tests for executive-first human-friendly report layout and formatting."""

from __future__ import annotations

import re

from dridh.approvals import chat_cards
from dridh.research import question as questions
from dridh.research import report


def _sample_dossier() -> tuple[dict, dict, dict]:
    dossier = {
        "session": {
            "id": "RS-001",
            "kinds": ["market", "competitive", "feasibility"],
            "title": "Email platform study",
            "question": "Should a solo founder build an email workflow platform?",
            "said": [{"asks": "Which place?", "words": "US, EU, Australia", "known": True}],
            "wishes": [],
        },
        "questions": [
            {"id": "Q1", "text": "How large is the market?", "kind": "market", "aspect": "size", "done_when": "TAM", "state": "proven", "tries": 1, "missing": [], "findings": 1},
            {"id": "Q2", "text": "Who are the competitors?", "kind": "competitive", "aspect": "landscape", "done_when": "List", "state": "proven", "tries": 1, "missing": [], "findings": 1},
        ],
        "findings": [
            {
                "finding_id": "Q1-F1", "question": "Q1", "claim": "EU bottom-up TAM is USD 3876000000 per year.",
                "proves": "size", "about": "market", "notes": "", "claim_kind": "FACT", "classification": "VERIFIED",
                "reasoning": "", "why_unverified": "", "limitations": [], "assumptions": [],
                "numbers": [{"value": "3876000000", "unit": "USD/year"}],
                "evidence": [{"evidence_id": "EV-001", "revision": 1, "ref": "EV-001.1"}],
                "proof": "first-hand", "judged": "confirmed", "needs": "",
            },
            {
                "finding_id": "Q2-F1", "question": "Q2", "claim": "Postmark focuses on developer-first transactional email.",
                "proves": "ux", "about": "product", "notes": "", "claim_kind": "FACT", "classification": "VERIFIED",
                "reasoning": "", "why_unverified": "", "limitations": [], "assumptions": [],
                "numbers": [],
                "evidence": [{"evidence_id": "EV-002", "revision": 1, "ref": "EV-002.1"}],
                "proof": "first-hand", "judged": "confirmed", "needs": "",
            },
        ],
        "evidence": [
            {
                "evidence_id": "EV-001", "revision": 1, "type": "WEB",
                "source": {"url": "https://cppa.ca.gov/pdf/20260101_ccpa_statute.pdf", "title": "https://cppa.ca.gov/pdf/20260101_ccpa_statute.pdf", "published": None},
                "captured_at": "2026-12-31T00:00:00Z",
                "trust": {"level": "high", "why": "official site of Q17142365 (wikidata)", "site": "cppa.ca.gov"},
                "excerpts": [{"id": "EV-001.1", "text": "EU bottom-up TAM is USD 3876000000 per year.", "locator": {}}],
            },
            {
                "evidence_id": "EV-002", "revision": 1, "type": "WEB",
                "source": {"url": "https://postmarkapp.com/", "title": "Postmark", "published": "2026-01-01"},
                "captured_at": "2026-12-31T00:00:00Z",
                "trust": {"level": "high", "why": "Postmark's own site", "site": "postmarkapp.com"},
                "excerpts": [{"id": "EV-002.1", "text": "Postmark focuses on developer-first transactional email.", "locator": {}}],
            },
        ],
        "calculations": [
            {"calculation_id": "CAL-001", "metric": "MRR at 6 months by scenario", "formula": "a", "output": {"value": "2.50E+3", "unit": "USD/month"}, "inputs": []},
            {"calculation_id": "CAL-002", "metric": "MRR at 12 months by scenario", "formula": "b", "output": {"value": "9825", "unit": "USD/month"}, "inputs": []},
        ],
        "contradictions": [],
        "assumptions": [],
        "comparison": {
            "must_haves": [], "criteria": [],
            "candidates": [
                {"key": "postmark", "name": "Postmark", "url": "https://postmarkapp.com/", "line": "Developer-first transactional email", "stage": "new", "why": ""},
                {"key": "smtp2go", "name": "SMTP2GO", "url": "https://www.smtp2go.com/", "line": "Managed SMTP and API delivery", "stage": "new", "why": ""},
            ],
            "cells": [], "scores": None,
        },
        "looked": [],
        "work": {"searches": 12, "usage": [{"role": "write", "model": "m", "runs": 1, "tokens": 1000, "cost_usd": 0.0}], "troubles": []},
    }
    structure = {
        "estimates": [
            {"estimate_id": "EST-001", "metric": "MRR at 6 months by scenario", "unit": "USD/month", "current": True,
             "scenarios": {"mid": {"calculation": "CAL-001", "output": {"value": "2.50E+3", "unit": "USD/month"}}}},
            {"estimate_id": "EST-002", "metric": "MRR at 12 months by scenario", "unit": "USD/month", "current": True,
             "scenarios": {"mid": {"calculation": "CAL-002", "output": {"value": "9825", "unit": "USD/month"}}}},
        ],
        "charts": {
            "positions": {
                "title": "Usability by persona",
                "x": {"name": "Business ease", "low": "code-first", "high": "no-code"},
                "y": {"name": "Developer DX", "low": "basic", "high": "rich SDKs"},
                "quadrants": ["Both", "Dev-first", "Neither", "Biz-first"],
                "items": [{"name": "Postmark", "x": 0.35, "y": 0.95, "findings": ["Q2-F1"]}],
            }
        },
    }
    synthesis = {
        "title": "Solo email platform study",
        "answer": {"text": "EU TAM is USD 3876000000 and 9.87819 USD_billion combined [Q1-F1, Q2-F1].", "sure": "medium", "why_sure": "One source.", "would_change": "Low demand."},
        "questions": [{"question": "Q1", "text": "Market is USD 60000 SOM [Q1-F1]."}, {"question": "Q2", "text": "Postmark leads DX [Q2-F1]."}],
        "actions": [{"text": "Run 20 interviews [Q1-F1].", "who": "Founder", "when": "Week 1"}],
        "key_numbers": [],
        "parts": {
            "market.segments": {"paragraphs": ["Small software teams lead demand [Q1-F1]."]},
            "market.size": {"paragraphs": ["Combined TAM is 9.87819 USD_billion [Q1-F1]."]},
            "market.demand": {"paragraphs": ["Demand is growing [Q1-F1]."]},
            "competitive.landscape": {"paragraphs": ["Crowded across six layers [Q2-F1]."]},
            "competitive.capabilities": {"paragraphs": ["Postmark focuses on developers [Q2-F1]."]},
            "competitive.gaps": {"paragraphs": ["Self-serve pricing gap [Q2-F1]."]},
            "feasibility.verdict": {"paragraphs": ["Go with modifications [Q1-F1]."]},
            "feasibility.what_it_takes": {"paragraphs": ["MVP takes 20 weeks [Q1-F1]."]},
            "feasibility.risks": {"paragraphs": ["Deliverability risk [Q1-F1]."]},
            "feasibility.assumptions": {"paragraphs": ["Flat USD 50 plan [Q1-F1]."]},
            "feasibility.next_step": {"paragraphs": ["Run paid pilot [Q1-F1]."]},
        },
        "together": {"text": "Viable if pre-sold [Q1-F1]."},
        "asked": [
            {"part": "22. Final Decision Framework", "text": "Go with modifications [Q1-F1]."},
            {"part": "18. Final Research Deliverables", "text": "All covered [Q1-F1]."},
            {"part": "20. Final Questions", "text": "Answered [Q1-F1]."},
        ],
        "open_points": [],
        "words": [{"word": "TAM", "means": "Total addressable market."}],
    }
    return dossier, structure, synthesis


def test_executive_first_order_toc_and_appendix_question_table() -> None:
    dossier, structure, synthesis = _sample_dossier()
    md = report.compose(dossier, structure, synthesis, revision=1, generated_at="2026-12-31T00:00:00Z")
    heads = re.findall(r"^## (.*)$", md, re.M)
    # Contents + In short -> thematic chapters -> synthesis/actions -> Appendix at the end
    assert heads[:3] == ["Contents", "In short", "Market research"]
    assert heads.index("Competitive analysis") < heads.index("How it fits together") < heads.index("What to do next")
    assert heads.index("What to do next") < heads.index("What we were asked, and why") < heads.index("What we found, question by question")
    # Compact question index table
    assert "| # | Question | Status | Summary |" in md
    assert "| 1 | How large is the market? |" in md
    # Requested deliverables sorted numerically: 18 -> 20 -> 22
    assert md.index("### 18. Final Research Deliverables") < md.index("### 20. Final Questions") < md.index("### 22. Final Decision Framework")
    # Chat summary strips Contents and spaced footnotes cleanly
    chat_titles = [p["title"] for p in chat_cards.report_parts(md)]
    assert "Contents" not in chat_titles


def test_human_formatting_charts_directory_and_sources() -> None:
    dossier, structure, synthesis = _sample_dossier()
    md = report.compose(dossier, structure, synthesis, revision=1, generated_at="2026-12-31T00:00:00Z")
    body = md.split("\n---\n")[0]
    # 1. Spaced footnotes (never glued [^1][^2]) and for_readers still turns them into [1, 2]
    assert "[^1] [^2]" in body and "[^1][^2]" not in body
    assert "[1, 2]" in report.for_readers(md)
    # 2. Competitor directory rendered automatically under Competitive analysis, and Positioning under Competitive (not Market)
    comp_section = body[body.index("## Competitive analysis"):body.index("## Feasibility study")]
    assert "### Competitor directory" in comp_section
    assert "[SMTP2GO](https://www.smtp2go.com/)" in comp_section
    assert "### Positioning" in comp_section
    assert "Postmark focuses on developer-first transactional email" in comp_section
    market_section = body[body.index("## Market research"):body.index("## Competitive analysis")]
    assert "### Positioning" not in market_section
    # 3. Clean numbers: no scientific notation, no USD_billion, no raw 9-digit integers
    assert "2.50E+3" not in body and "2,500 USD a month" in body
    assert "USD_billion" not in body and "$9.88 billion" in body
    assert "3876000000" not in body and "$3.88 billion" in body
    assert "$60,000" in body
    # 4. xychart-beta strips common prefix/suffix so labels don't clip identically
    assert 'x-axis ["6 months", "12 months"]' in body
    # 5. Sources table cleans raw PDF URLs, Wikidata Q-IDs, and uses '—' for undated sources
    assert "Q17142365" not in body
    assert "official site (wikidata)" in body
    assert "[cppa.ca.gov — 20260101 ccpa statute.pdf](https://cppa.ca.gov/pdf/20260101_ccpa_statute.pdf)" in body
    assert "| — |" in body and "| not stated |" not in body
    # 6. Placeholder ref [Q13-F?] blocked by from_inside()
    assert questions.from_inside("Bought through providers [Q13-F?].")
