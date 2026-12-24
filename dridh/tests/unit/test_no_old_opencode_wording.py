"""OpenCode 2.6 or later is the only supported line: the README, the docs and the workflows say so.

The exceptions are the 0.19 breaking-change note (which has to name what was dropped) and the changelog.
"""

from __future__ import annotations

import re
from pathlib import Path

import dridh

ROOT = Path(dridh.__file__).resolve().parents[2]  # the repository's dridh/ package
REPO = ROOT.parent
OLD = re.compile(r"\b2\.2\.[56]\b|\bElectron\b")
ALLOWED = ("UPDATES.md", "CHANGELOG.md")  # the breaking-change note and the changelog


def scanned() -> list[Path]:
    found = [REPO / "README.md", REPO / "CONTRIBUTING.md"]
    found += [path for path in (REPO / "docs").rglob("*.md")]
    found += [path for path in (REPO / "docs" / "site").rglob("*") if path.suffix in (".html", ".md")]
    found += [path for path in (REPO / ".github" / "workflows").glob("*.yml")]
    return [path for path in found if path.is_file() and "pr-evidence" not in path.parts and path.name not in ALLOWED]


def test_no_old_opencode_version_or_electron_instructions_remain() -> None:
    offenders = []
    for path in scanned():
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
            if OLD.search(line):
                offenders.append(f"{path.relative_to(REPO)}:{number}: {line.strip()[:100]}")
    assert offenders == [], "OpenCode 2.6 or later: remove these\n" + "\n".join(offenders)
