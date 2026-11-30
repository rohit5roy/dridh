"""Where a feature's documents live, and what they are called.

Every feature created by this version gets its own folder in the repository, committed with the feature's code:

    docs/dridh/001-ORDER-INTAKE/
      001-USE-CASES.md
      002-TECHNICAL-DESIGN.md
      003-CENTRAL-PLAN-INDEX.md
      004-TEST-PLAN.md
      005-PROJECT-STRUCTURE-PLAN.md
      006-PLANNING-REVIEW-CHECKLIST.md
      007-LEDGER.md
      components/CMP-01/
        001-COMPONENT-MASTER.md
        002-PHASE-1-ORDER-SERVICE.md

File names are upper case with a three-digit serial: the order the stages write them in (component plans are numbered
inside their own folder). Every document lives in such a folder. A stage session that no feature owns (a service used
directly, outside the lifecycle) writes to ``docs/dridh/000-UNASSIGNED/`` with the same names; the lifecycle itself
always binds its sessions to a feature.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass

DOCS_ROOT = "docs/dridh"

USE_CASES = "001-USE-CASES.md"
DESIGN = "002-TECHNICAL-DESIGN.md"
CENTRAL_PLAN = "003-CENTRAL-PLAN-INDEX.md"
TEST_PLAN = "004-TEST-PLAN.md"
PROJECT_STRUCTURE = "005-PROJECT-STRUCTURE-PLAN.md"
PLANNING_CHECKLIST = "006-PLANNING-REVIEW-CHECKLIST.md"
LEDGER = "007-LEDGER.md"
COMPONENT_MASTER = "001-COMPONENT-MASTER.md"


def upper_slug(value: str, *, fallback: str = "COMPONENT") -> str:
    """``Order service`` -> ``ORDER-SERVICE``: upper case letters and digits joined by single hyphens."""
    return re.sub(r"[^A-Z0-9]+", "-", value.upper()).strip("-")[:70] or fallback


def feature_folder(serial: int, slug: str) -> str:
    return f"{DOCS_ROOT}/{serial:03d}-{upper_slug(slug, fallback='FEATURE')}"


@dataclass(frozen=True)
class DocumentLayout:
    """The paths of one feature's documents, relative to the project root: all inside ``folder``."""

    folder: str

    @property
    def plan_dir(self) -> str:
        return self.folder

    def use_cases(self) -> str:
        return f"{self.folder}/{USE_CASES}"

    def design(self) -> str:
        return f"{self.folder}/{DESIGN}"

    def central_plan(self) -> str:
        return f"{self.folder}/{CENTRAL_PLAN}"

    def test_plan(self) -> str:
        return f"{self.folder}/{TEST_PLAN}"

    def project_structure(self) -> str:
        return f"{self.folder}/{PROJECT_STRUCTURE}"

    def planning_checklist(self) -> str:
        return f"{self.folder}/{PLANNING_CHECKLIST}"

    def ledger(self) -> str:
        return f"{self.folder}/{LEDGER}"

    def component_dir(self, component_id: str) -> str:
        return f"{self.folder}/components/{component_id}"

    def component_master(self, component_id: str) -> str:
        return f"{self.component_dir(component_id)}/{COMPONENT_MASTER}"

    def phase_name(self, position: int, phase: int, component_name: str) -> str:
        """The file name of a component's ``position``-th phase file (0-based): it follows the component master."""
        return f"{position + 2:03d}-PHASE-{phase}-{upper_slug(component_name)}.md"

    def phase_file(self, component_id: str, position: int, phase: int, component_name: str) -> str:
        return f"{self.component_dir(component_id)}/{self.phase_name(position, phase, component_name)}"


UNASSIGNED = DocumentLayout(f"{DOCS_ROOT}/000-UNASSIGNED")  # sessions that no feature owns (services used directly)


def feature_layout(connection: sqlite3.Connection, workspace_id: str, feature_id: str | None) -> DocumentLayout:
    """The folder of a feature (``UNASSIGNED`` without one). Every feature gets its folder when it is created."""
    if not feature_id:
        return UNASSIGNED
    row = connection.execute(
        "SELECT folder FROM feature_folder WHERE workspace_id=? AND feature_id=?", (workspace_id, feature_id)).fetchone()
    if row is None:
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.STATE_CORRUPT, "The feature has no documents folder recorded.", details=(feature_id,))
    return DocumentLayout(str(row[0]))


def session_layout(connection: sqlite3.Connection, workspace_id: str, **sessions: str | None) -> DocumentLayout:
    """The layout of the feature bound to any of the given stage sessions (``ideator=``, ``designer=``, ``planner=``).

    A session that belongs to no feature writes to ``UNASSIGNED``.
    """
    for stage in ("planner", "designer", "ideator"):
        session_id = sessions.get(stage)
        if not session_id:
            continue
        row = connection.execute(
            f"SELECT id FROM feature WHERE workspace_id=? AND {stage}_session_id=?",  # noqa: S608 - stage is allow-listed
            (workspace_id, session_id)).fetchone()
        if row is not None:
            return feature_layout(connection, workspace_id, str(row[0]))
    return UNASSIGNED
