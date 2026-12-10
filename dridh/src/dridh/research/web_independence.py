"""Independence of web sources (RESEARCH.md §5.4).

Two web sources are independent only when their publishers have **different owners** and neither copies or
syndicates the other. A different registered domain is necessary but not sufficient: one company owns many domains.
The owner comes only from a recorded basis (a legal notice recorded by a person, the bundled ownership list, or the
person's confirmation); when it cannot be established for either source, independence is **unknown**, and unknown
never counts towards CORROBORATED. Near-identical text can only disqualify: a low similarity never establishes
independence.
"""

from __future__ import annotations

import sqlite3
from typing import Any


def similar(a: str, b: str) -> bool:
    """Near copies (90 or more on a token-set comparison); without RapidFuzz, identical normalised text only."""
    left, right = " ".join(a.lower().split()), " ".join(b.lower().split())
    if not left or not right:
        return False
    try:
        from rapidfuzz import fuzz

        return fuzz.token_set_ratio(left, right) >= 90
    except ImportError:
        return left == right


def web_independence(connection: sqlite3.Connection, a: tuple[str, int], b: tuple[str, int],
                     found: list[dict[str, str]]) -> dict[str, Any]:
    from dridh.research.relationships import facts_of

    left, right = facts_of(connection, *a) or {}, facts_of(connection, *b) or {}
    if left.get("kind") != "web" or right.get("kind") != "web":
        return {"independent": True, "reason": "a web source and code from a repository, with no recorded relationship",
                "relationships": found}
    from dridh.research.web_evidence import owner_of

    # The owner as established now (a person may confirm it after the capture), else as recorded at capture.
    owners = tuple(owner_of(connection, f.get("domain") or "")[0] or f.get("owner") for f in (left, right))
    if "unknown" in owners or None in owners:
        return {"independent": None, "relationships": found,
                "reason": "the owner of a publisher is not established, so independence is unknown"}
    if owners[0] == owners[1]:
        return {"independent": False, "relationships": found,
                "reason": f"both publishers are owned by {owners[0]} ({left.get('domain')}, {right.get('domain')})"}
    return {"independent": True, "relationships": found,
            "reason": f"different owners ({owners[0]}, {owners[1]}) and no copied text"}
