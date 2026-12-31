"""The Reviewer beside a scripted Executor: it finds nothing wrong unless it is given what it says."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

FINE = {"summary": "It does what the story asks.", "must_fix": [], "consider": []}


def reviewed(kwargs: dict[str, Any], says: dict[str, Any] | None = None) -> Any | None:
    """The Reviewer's reply when it is the one asked, else None: ``if (reply := reviewed(kwargs)) is not None: return reply``."""
    if kwargs.get("agent") != "dridh/reviewer":
        return None
    return SimpleNamespace(text=json.dumps(says or FINE), session_id="ses_reviewer")
