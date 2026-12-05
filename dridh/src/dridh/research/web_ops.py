"""Web research and comparison operations (RESEARCH.md §5.7, §7, §16.3), built in R8."""

from __future__ import annotations

import sqlite3
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo


def dispatch(connection: sqlite3.Connection, workspace: WorkspaceInfo, operation: str, session_id: str,
             payload: dict[str, Any], actor: str) -> dict[str, Any]:
    raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Web research is not available in this installation.",
                     details=(operation,), recovery="Research the codebase instead (mode codebase or problem).")
