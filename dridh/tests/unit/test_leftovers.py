"""What was taken out stays out: limits on time, tokens or cost, a person's approval of the dossier, and the parts of research that were replaced."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
PLACES = ("dridh/src/dridh", "dridh/opencode/agents", "dridh/opencode/plugins/dridh-bridge/src", "dridh/opencode/plugins/dridh-bridge/tui", "dridh/opencode/plugins/dridh-bridge/rune",
          "docs", "README.md", "dridh/README.md")
SKIP = ("/assets/", "/dist/", "/node_modules/", "/document_contracts/", "/__pycache__/", "/benchmarks/", "/state/migrations.py", "/config/dridh_yaml.py", "/benchmark_corpus/", "CHANGELOG")
GONE = {
    "a limit on time, tokens or cost": r"\bbudgets?\b",
    "approving the dossier": r"(?:approv\w*|reject\w*|decid\w* on) (?:the|a|this|that) (?:research )?dossier|dossier (?:approval|in review)",
    "the brief a person agreed": r"\bresearch\.brief\b|\bagree the (?:brief|plan)\b|BRIEFING",
    "the file of collected data": r"COLLECTED-DATA",
    "the two small checkers": r"(?:ideator|designer)-handoff",
    "commands that no longer exist": r"dridh research (?:agree|confirm|continue|wrap-up|reject|owner|cancel)\b",
}
FINE = {"dridh/src/dridh/jev/client.py": "answer budget"}  # a model's own limit on its answer


def _texts() -> list[tuple[str, str]]:
    found = []
    for place in PLACES:
        top = ROOT / place
        for path in [top] if top.is_file() else sorted(top.rglob("*")):
            name = path.relative_to(ROOT).as_posix()
            if path.is_file() and path.suffix in (".py", ".md", ".ts", ".tsx", ".js", ".html", ".toml") and not any(part in f"/{name}" for part in SKIP):
                found.append((name, path.read_text(encoding="utf-8")))
    return found


@pytest.mark.parametrize("what", GONE)
def test_nothing_names_what_was_taken_out(what: str) -> None:
    left = [f"{name}:{number}: {line.strip()[:140]}" for name, text in _texts() for number, line in enumerate(text.splitlines(), start=1)
            if re.search(GONE[what], line, re.IGNORECASE) and FINE.get(name, "\0") not in line]
    assert left == [], f"{what}:\n" + "\n".join(left)


def test_no_agent_is_named_that_is_not_installed() -> None:
    from dridh.orchestration.roster import PROFILES

    named = {match for _, text in _texts() for match in re.findall(r"dridh/workers/[a-z-]+[a-z]", text)}
    assert named <= set(PROFILES)
