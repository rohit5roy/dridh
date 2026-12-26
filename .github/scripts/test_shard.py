#!/usr/bin/env python3
"""The test files of one part of the Python suite, one per line: ``test_shard.py PART PARTS`` (PART counts from 1).

Every ``test_*.py`` under dridh/tests is in exactly one part, so a new file is always tested. The parts are balanced by the time
the slow files take (SECONDS, measured in CI; a stale number only makes the parts uneven) and a small amount for the others.
"""

from __future__ import annotations

import sys
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[2] / "dridh"
# Files that take 9 seconds or more, from the `python-evidence` artifact's JUnit times.
SECONDS = {
    "integration/test_research_routing.py": 67,
    "integration/test_approval_operations.py": 62,
    "integration/test_story_containers.py": 46,
    "integration/test_research_whole.py": 60,
    "integration/test_delivery_engine.py": 31,
    "integration/test_multi_repo_end_to_end.py": 23,
    "unit/test_migrations.py": 23,
    "integration/test_sqlite_contention.py": 21,
    "unit/test_rollback_projects.py": 21,
    "unit/test_repair_loop.py": 19,
    "integration/test_planning_cli.py": 17,
    "integration/test_chat_actions.py": 17,
    "integration/test_executor_controller.py": 16,
    "integration/test_jev_cli.py": 12,
    "integration/test_finished_program.py": 12,
    "unit/test_jev_kinds_and_keys.py": 10,
    "unit/test_research_findings.py": 45,
    "integration/test_research_trust.py": 25,
    "integration/test_searxng_container.py": 10,
    "unit/test_health.py": 9,
}
OTHERS = 1.3


def files(project: Path = PROJECT) -> list[str]:
    return sorted(path.relative_to(project).as_posix() for path in (project / "tests").rglob("test_*.py"))


def part(names: list[str], number: int, parts: int) -> list[str]:
    """The slowest file first, each to the part with the least time so far."""
    def cost(name: str) -> float:
        return SECONDS.get(name.removeprefix("tests/"), OTHERS)

    shares: list[list[str]] = [[] for _ in range(parts)]
    totals = [0.0] * parts
    for name in sorted(names, key=lambda item: (-cost(item), item)):
        least = totals.index(min(totals))
        shares[least].append(name)
        totals[least] += cost(name)
    return sorted(shares[number - 1])


def main(argv: list[str]) -> int:
    number, parts = int(argv[0]), int(argv[1])
    if not 1 <= number <= parts:
        print(f"part {number} of {parts} does not exist", file=sys.stderr)
        return 2
    chosen = part(files(), number, parts)
    if not chosen:
        print("no test files found", file=sys.stderr)
        return 1
    print("\n".join(chosen))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
