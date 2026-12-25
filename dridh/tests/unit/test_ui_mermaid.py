"""Mermaid diagrams drawn as text for the terminal reviewer."""

from __future__ import annotations

from dridh.ui.mermaid import render, render_markdown


def test_left_to_right_flowchart_from_the_tdd_template() -> None:
    text = render("flowchart LR\n    User[User / Client] --> Entry[Entry Point / API]\n    Entry --> A[Component A]\n")
    assert text is not None
    first_row = text.splitlines()[1]
    assert first_row.index("User / Client") < first_row.index("Entry Point / API") < first_row.index("Component A")
    assert "►" in text


def test_top_down_flowchart_with_labels_and_a_skipped_level() -> None:
    text = render(
        "flowchart TD\n  C[Caller] --> G[greet]\n  C --> F[farewell]\n  G --> V{validate}\n  F --> V\n"
        "  V -->|valid| OK[Format]\n  V -->|invalid| E[Error]\n  C --> E\n"
    )
    assert text is not None
    rows = text.splitlines()
    row_of = {label: next(i for i, r in enumerate(rows) if label in r) for label in ("Caller", "greet", "validate", "Format")}
    assert row_of["Caller"] < row_of["greet"] < row_of["validate"] < row_of["Format"]
    assert "valid" in text and "invalid" in text and text.count("▼") == 5  # one arrowhead per target box; edges into a box share it


def test_cycles_are_listed_rather_than_dropped() -> None:
    text = render("graph TD\n  A --> B\n  B --> A\n")
    assert text is not None and "↺ B → A" in text


def test_sequence_diagram_uses_aliases_and_dashed_replies() -> None:
    text = render("sequenceDiagram\n  participant F as farewell()\n  participant V\n  F->>V: name\n  V-->>F: \"Ada\"\n")
    assert text is not None
    assert "farewell()" in text and "─►" in text and "◄┄" in text


def test_er_diagram_reads_cardinality() -> None:
    assert render("erDiagram\n  ORDER ||--o{ LINE : contains\n") == "ORDER  (one) ──contains──► (zero or more)  LINE"


def test_unsupported_or_malformed_diagrams_keep_their_source() -> None:
    markdown = "x\n```mermaid\nmindmap\n  root\n```\n\n```mermaid\nflowchart LR\n  A -->\n```\n"  # pie is drawn now
    out, drawn, kept = render_markdown(markdown)
    assert (drawn, kept) == (0, 2) and out == markdown


def test_markdown_blocks_are_replaced_in_place() -> None:
    out, drawn, kept = render_markdown("# T\n\n```mermaid\nflowchart LR\n  A --> B\n```\n\nafter\n")
    assert (drawn, kept) == (1, 0)
    assert out.startswith("# T\n\n```text\n") and "```mermaid" not in out and out.endswith("\nafter\n")


_WIDE = ("flowchart LR\n  U[Customer] -->|places order| A[Order API]\n  A --> O[CMP-01 Order Service]\n  O --> D[Orders DB]\n"
         "  O -->|order.created| B[Event bus]\n  B --> N[CMP-02 Notification Service]\n")


def test_a_flowchart_wider_than_the_window_is_drawn_top_to_bottom_so_no_line_wraps() -> None:
    free = render(_WIDE)
    assert free is not None and max(map(len, free.splitlines())) > 100
    drawn = render(_WIDE, 70)
    assert drawn is not None and max(map(len, drawn.splitlines())) <= 70
    assert all(label in drawn for label in ("Customer", "Order API", "CMP-01 Order Service", "Orders DB", "Event bus", "CMP-02 Notification Service"))
    assert "▼" in drawn and "►" not in drawn
    assert render(_WIDE, 200) == free  # with room it keeps the direction it was written in


def test_a_diagram_that_fits_in_neither_direction_shows_its_source() -> None:
    markdown = f"```mermaid\n{_WIDE}```\n"
    assert render(_WIDE, 20) is None
    assert render_markdown(markdown, 20) == (markdown, 0, 1)
    assert render_markdown(markdown, 70)[1:] == (1, 0)
