"""The stamp file: ``.opencode/dridh/stamp``.

A short value that changes whenever research or the workspace changes (the same value ``dridh ui stamp`` has always
printed). Dridh writes it after every committed change, atomically, so the panels learn that something changed by reading
a file (``stat``/``readFile``), never by starting Python. ``dridh ui stamp`` stays for compatibility and reads the same file.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from pathlib import Path

STAMP_FILE = "stamp"


def stamp_path(workspace_dir: Path) -> Path:
    return Path(workspace_dir) / STAMP_FILE


def current(connection: sqlite3.Connection) -> str:
    from dridh.research.view import stamp

    return stamp(connection)


def write(workspace_dir: Path, connection: sqlite3.Connection) -> bool:
    """Write the stamp when it changed. Never raises: a stamp that cannot be written costs the panels one 30-second wait."""
    try:
        value = current(connection)
        path = stamp_path(workspace_dir)
        try:
            if json.loads(path.read_text(encoding="utf-8")).get("stamp") == value:
                return False
        except (OSError, ValueError, AttributeError):
            pass
        descriptor, temporary = tempfile.mkstemp(prefix=".stamp.", suffix=".tmp", dir=path.parent)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(json.dumps({"stamp": value}))
        os.replace(temporary, path)
        return True
    except Exception:  # noqa: BLE001 - see above
        return False


def read(workspace_dir: Path) -> str | None:
    try:
        value = json.loads(stamp_path(workspace_dir).read_text(encoding="utf-8")).get("stamp")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None
