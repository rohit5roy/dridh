"""Every shipped agent profile is in the roster, and every roster entry ships: no orphan or legacy profile."""

from __future__ import annotations

from pathlib import Path

from dridh.orchestration.roster import ROSTER

AGENTS = Path(__file__).resolve().parents[2] / "opencode" / "agents"


def test_shipped_profiles_match_the_roster_exactly():
    shipped = {path.relative_to(AGENTS).with_suffix("").as_posix() for path in AGENTS.rglob("*.md")}
    assert shipped == {profile.id for profile in ROSTER}


def test_each_profile_names_its_own_role():
    for profile in ROSTER:
        text = (AGENTS / f"{profile.id}.md").read_text(encoding="utf-8")
        assert f"Role identifier: {profile.id}" in text, profile.id
