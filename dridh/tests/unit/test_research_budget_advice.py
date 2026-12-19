"""One source of advice about a budget pause: the `dridh research budget` command or the panel action, since
dridh.yaml only sets limits for new sessions."""

from __future__ import annotations

import re
from pathlib import Path

import dridh

ROOT = Path(dridh.__file__).resolve().parents[2]  # the repository's dridh/ package
OLD = re.compile(r"raise the limit in dridh\.yaml", re.IGNORECASE)


def files() -> list[Path]:
    found = [*ROOT.rglob("*.py"), *ROOT.rglob("*.md"), *(ROOT / "opencode" / "agents").rglob("*.md")]
    docs = ROOT.parent / "docs"
    found += [*docs.rglob("*.md")] if docs.is_dir() else []
    return [path for path in found if "__pycache__" not in path.parts and ".venv" not in path.parts]


def test_no_source_prompt_or_doc_says_to_raise_the_limit_in_dridh_yaml() -> None:
    offenders = [str(path.relative_to(ROOT.parent)) for path in files() if OLD.search(path.read_text(encoding="utf-8", errors="replace"))]
    assert offenders == [], "say `dridh research budget RS-N --max-total-tokens N` (or Raise budget… in the panel) instead: " + ", ".join(offenders)


def test_the_advice_says_that_dridh_yaml_only_sets_limits_for_new_sessions() -> None:
    text = (ROOT / "src" / "dridh" / "research" / "sessions.py").read_text(encoding="utf-8")
    assert "dridh.yaml only sets limits for new sessions" in text
