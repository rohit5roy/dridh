"""Token and cost budgets for unattended work, read from Dridh's own usage log (``observability/usage.py``).

Every agent invocation Dridh starts appends its token counts and cost there. The supervisor sums the entries since a
run started and pauses the run when ``workflow.automation.budgets`` is exceeded. Tokens counted: input, output and
reasoning (cache reads are cheap re-reads and would swamp the figure). A provider that bills by subscription reports a
cost of 0, so the token cap is the one that binds there. Limits of the log: the interactive Coordinator conversation is
not in it, and a timed-out invocation's tokens are not counted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

COUNTED = ("input", "output", "reasoning")


def _when(value: object) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def entry_tokens(entry: dict[str, Any]) -> int:
    return sum(int(entry.get(key) or 0) for key in COUNTED if isinstance(entry.get(key), int | float))


def usage_since(project_root: str | Path, since: str, *, entries: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    from dridh.observability.usage import read_usage

    start = _when(since)
    chosen = [e for e in (entries if entries is not None else read_usage(project_root))
              if start is not None and (_when(e.get("at")) or start) >= start]
    return {"invocations": len(chosen), "tokens": sum(entry_tokens(e) for e in chosen),
            "cost_usd": round(sum(float(e.get("cost") or 0) for e in chosen), 6)}


def exceeded(project_root: str | Path, since: str, *, max_tokens: int, max_cost_usd: float) -> str | None:
    """Why the budget is spent, or None while it is not."""
    used = usage_since(project_root, since)
    if used["tokens"] > max_tokens:
        return f"token budget of {max_tokens} exhausted ({used['tokens']} used)"
    if used["cost_usd"] > max_cost_usd:
        return f"cost budget of ${max_cost_usd:g} exhausted (${used['cost_usd']:g} used)"
    return None
