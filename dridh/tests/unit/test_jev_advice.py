"""No advice for a missing Jev key may send a person to `dridh jev setup`: that chooses providers and takes no key. The right
steps are `dridh jev key NAME`, the panel's Set key…, or the free model (which needs no key). Searches the Python sources, the
agents' prompts and the docs."""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PLACES = [ROOT / "dridh" / "src", ROOT / "dridh" / "opencode" / "agents", ROOT / "docs", ROOT / "README.md", ROOT / "dridh" / "README.md"]
MISSING_KEY = re.compile(r"(key (is )?not set|key is missing|key missing|no key (set|found|yet)|missing key|needs a key|export [A-Z_]*(KEY|CREDENTIAL)[A-Z_]*|set the key)", re.IGNORECASE)
SETUP = re.compile(r"jev setup")
# Where a person is told, rightly, that setup chooses a provider (never that it takes a key), and quoted wrong advice in the docs.
ALLOWED = ("choose an evaluator", "choose another", "choose one", "choose where", "chooses providers", "to choose", "doesn't take keys", "takes no key")


def files():
    for place in PLACES:
        if place.is_file():
            yield place
        else:
            for path in sorted(place.rglob("*")):
                if path.is_file() and path.suffix in {".py", ".md"} and "assets" not in path.parts and "__pycache__" not in path.parts:
                    yield path


def test_a_missing_key_is_never_answered_with_jev_setup() -> None:
    offenders = []
    for path in files():
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        for index, line in enumerate(lines):
            if not SETUP.search(line):
                continue
            window = " ".join(lines[max(0, index - 1): index + 2])  # the sentence it sits in, give or take a line
            if MISSING_KEY.search(window) and not any(ok in window.lower() for ok in ALLOWED):
                offenders.append(f"{path.relative_to(ROOT)}:{index + 1}: {line.strip()[:140]}")
    assert offenders == [], "Missing-key advice must say `dridh jev key NAME`, Set key…, or the free model:\n" + "\n".join(offenders)
