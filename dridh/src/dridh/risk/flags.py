"""Structured risk flags of a Technical Design (Standards 2.3.0, Table 16 "Automation Risk Controls").

The person who approves the design approves these declarations with it. Every flag in the closed vocabulary must be
answered ``YES`` or ``NO`` with a rationale; nothing is inferred from a missing row. A 2.2.0 design has no table, and
``parse_risk_flags`` then returns ``None``: the risk engine treats that as unknown and sends every story of the
feature to human review, never as "no risk".
"""

from __future__ import annotations

RISK_TABLE_HEADING = "### Automation Risk Controls"
RISK_TABLE_HEADER = ("Flag", "Value", "Rationale")
RISK_FLAGS = (
    "security_sensitive",
    "changes_authentication",
    "changes_authorization",
    "handles_personal_data",
    "handles_financial_or_regulated_data",
    "changes_public_api",
    "changes_event_contract",
    "changes_database_schema",
    "requires_data_migration",
    "destructive_migration",
    "changes_encryption_or_key_handling",
    "changes_infrastructure_or_iam",
    "changes_secrets_or_credentials",
    "one_way_door",
    "changes_operational_recovery_or_backup",
)
RISK_VALUES = ("YES", "NO")


def risk_table(tdd_text: str):  # type: ignore[no-untyped-def]
    """The Table 16 of the text, or None when the design has none."""
    from dridh.document_contracts.markdown import parse_tables

    return next((table for table in parse_tables(tdd_text) if tuple(table.header) == RISK_TABLE_HEADER), None)


def parse_risk_flags(tdd_text: str) -> dict[str, bool] | None:
    """``{flag: True/False}`` for a valid table; ``None`` when there is no table. Assumes the document validated."""
    from dridh.document_contracts.markdown import plain

    table = risk_table(tdd_text)
    if table is None:
        return None
    flags: dict[str, bool] = {}
    for row in table.rows:
        flag, value = plain(row.cells[0]), plain(row.cells[1]).upper()
        if flag in RISK_FLAGS and value in RISK_VALUES:
            flags[flag] = value == "YES"
    return flags
