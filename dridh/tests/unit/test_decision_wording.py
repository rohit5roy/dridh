"""No surface asks a person to type a phrase.

A decision is one ``[y/N]`` on a terminal, one button in a panel, or one click in a chat form. The sources, the
agent prompts and the user-facing docs must not promise (or ask for) a typed phrase any more.
"""

from __future__ import annotations

import re
from pathlib import Path

import dridh

ROOT = Path(dridh.__file__).resolve().parents[2]  # the repository's dridh/ package
OLD = re.compile(r"Type exactly|typed confirmation", re.IGNORECASE)
DOCS = ("RESEARCH-USE.md", "ENGINEERING-STANDARDS.md", "POST-APPROVAL-AUTOMATION.md", "UPDATES.md", "STORY-CARDS.md")


def files() -> list[Path]:
    found = [*ROOT.glob("src/dridh/**/*.py"), *ROOT.glob("opencode/**/*.md"),
             ROOT / "opencode" / "plugins" / "dridh-bridge" / "gui" / "src" / "confirm.py",
             ROOT / "opencode" / "plugins" / "dridh-bridge" / "rune" / "helper.js"]
    found += [ROOT.parent / "docs" / "architecture" / name for name in DOCS]
    found.append(ROOT.parent / "CONTRIBUTING.md")
    return [path for path in found if path.is_file() and "__pycache__" not in path.parts and "node_modules" not in path.parts]


def test_no_source_prompt_or_doc_asks_to_type_a_confirmation() -> None:
    offenders = [str(path.relative_to(ROOT.parent)) for path in files() if OLD.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert offenders == [], "one [y/N] on a terminal, one button or one form click instead: " + ", ".join(offenders)
