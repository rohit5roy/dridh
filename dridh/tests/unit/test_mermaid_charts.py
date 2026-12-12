"""The research report's charts drawn as text for the terminal reader (dridh/ui/mermaid_charts.py). Synthetic charts."""
from __future__ import annotations

from dridh.ui.mermaid import render, render_markdown


def test_bars_and_a_line_are_drawn_with_their_values_and_a_legend() -> None:
    drawn = render('xychart-beta\n    title "Cost"\n    x-axis ["Year 1", "Year 2"]\n    y-axis "USD" 0 --> 300\n'
                   "    bar [120, 90]\n    line [120, 210]")
    assert drawn is not None
    assert drawn.splitlines()[0] == "Cost" and "Year 1 │" in drawn and " 120" in drawn and " 210" in drawn
    assert "█ bar 1" in drawn and "· line 2" in drawn


def test_negative_bars_sit_left_of_zero_and_say_so() -> None:
    drawn = render('xychart-beta horizontal\n    x-axis ["cost"]\n    bar [-3]\n    bar [12]')
    assert drawn is not None and "Bars left of the zero line are below zero." in drawn
    row = next(line for line in drawn.splitlines() if line.startswith("cost"))
    assert row.index("█") < row.index(" ", row.index("█"))  # the negative bar starts at the left


def test_a_pie_shows_shares() -> None:
    drawn = render('pie title Cost in USD\n    "Licences" : 200\n    "Support" : 100')
    assert drawn is not None and "Cost in USD" in drawn and "200 (67%)" in drawn and "100 (33%)" in drawn


def test_a_timeline_and_a_gantt_are_drawn_in_order() -> None:
    timeline = render("timeline\n    title Releases\n    2023-05 : First\n    2024-02 : Second")
    assert timeline is not None and timeline.index("First") < timeline.index("Second") and "●─" in timeline
    gantt = render("gantt\n    dateFormat YYYY-MM-DD\n    axisFormat day %j\n    section Phases\n"
                   "    Pilot :P1, 2000-01-01, 20d\n    Rollout :P2, after P1, 40d")
    assert gantt is not None and "20 days" in gantt and "40 days" in gantt and "day 60" in gantt
    pilot, rollout = (line for line in gantt.splitlines() if line.startswith(("Pilot", "Rollout")))
    assert rollout.index("█") > pilot.index("█")  # the rollout starts after the pilot


def test_a_quadrant_places_numbered_items_with_a_key() -> None:
    drawn = render("quadrantChart\n    x-axis Low --> High\n    y-axis Small --> Large\n    quadrant-1 Big bets\n"
                   "    A: [0.20, 0.80]\n    B: [0.70, 0.35]")
    assert drawn is not None and "Big bets" in drawn and "1 A (0.20, 0.80)" in drawn and "2 B (0.70, 0.35)" in drawn


def test_what_cannot_be_read_stays_as_source() -> None:
    assert render("xychart-beta\n    x-axis [a, b]\n    bar [1]") is None  # a value missing
    markdown, drawn, kept = render_markdown("```mermaid\nmindmap\n  root\n```\n")
    assert drawn == 0 and kept == 1 and "mindmap" in markdown
