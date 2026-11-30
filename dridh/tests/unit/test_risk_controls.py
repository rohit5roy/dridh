"""Table 16, Automation Risk Controls (TABLE-STANDARDS 12.4): required from 2.3.0, every flag answered YES or NO."""

from __future__ import annotations

from pathlib import Path

import pytest

from dridh.document_contracts.validator import validate_tdd
from dridh.risk.flags import RISK_FLAGS, parse_risk_flags

FIXTURE = Path(__file__).resolve().parents[1] / "e2e" / "fixtures" / "planner-feature-tdd.md"


def _rows(values: dict[str, str] | None = None) -> list[str]:
    values = values or {}
    return [f"| {flag} | {values.get(flag, 'NO')} | Not part of this slice. |" for flag in RISK_FLAGS]


def _doc(rows: list[str] | None, *, version: str = "2.3.0") -> str:
    text = FIXTURE.read_text(encoding="utf-8").replace("2.1.0", version, 1)
    if rows is None:
        return text
    table = "\n".join(["### Automation Risk Controls", "", "| Flag | Value | Rationale |", "|---|---|---|", *rows, ""])
    return text.replace("## Risks\n", "## Risks\n\n" + table + "\n", 1)


def _codes(text: str) -> list[str]:
    return [f.code for f in validate_tdd(text).findings]


def test_a_complete_table_is_valid_and_parsed():
    text = _doc(_rows({"changes_public_api": "YES"}))
    assert _codes(text) == []
    flags = parse_risk_flags(text)
    assert flags is not None and set(flags) == set(RISK_FLAGS)
    assert flags["changes_public_api"] is True and flags["security_sensitive"] is False


def test_older_documents_need_no_table_and_parse_as_unknown():
    text = _doc(None, version="2.2.0")
    assert "RISK_CONTROLS_MISSING" not in _codes(text)
    assert parse_risk_flags(text) is None  # unknown, never "no risk"


@pytest.mark.parametrize(("rows", "code"), [
    (None, "RISK_CONTROLS_MISSING"),
    (_rows()[1:], "RISK_FLAG_MISSING"),
    (_rows() + ["| made_up_flag | NO | x |"], "RISK_FLAG_UNKNOWN"),
    (_rows() + [_rows()[0]], "DUPLICATE_DEFINITION"),
    (["| security_sensitive | MAYBE | x |", *_rows()[1:]], "ENUM_INVALID"),
    (["| security_sensitive | NO | — |", *_rows()[1:]], "REQUIRED_FIELD_MISSING"),
])
def test_table_rules(rows, code):
    assert code in _codes(_doc(rows))
