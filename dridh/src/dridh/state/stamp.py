"""The stamp file: ``.opencode/dridh/stamp``.

``stamp`` is a short value that changes whenever research or the ledger changes (the same value ``dridh ui stamp`` has always
printed); ``change`` is new after every change of the database. Dridh writes the file after every committed change, atomically, so the panels learn that something changed by reading
a file (``stat``/``readFile``), never by starting Python. ``dridh ui stamp`` stays for compatibility and reads the same file.
"""
from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path

STAMP_FILE = "stamp"


def stamp_path(workspace_dir: Path) -> Path:
    return Path(workspace_dir) / STAMP_FILE


def current(connection: sqlite3.Connection) -> str:
    from dridh.research.view import stamp

    return stamp(connection)


def write(workspace_dir: Path, connection: sqlite3.Connection) -> bool:
    """Say that the database changed. The panels and the plugin watch only this file, never the database: reading Dridh's
    state opens the database, which touches its files, so a watcher of those would take its own read for a change. Never
    raises: a stamp that cannot be written costs the panels one wait of a minute."""
    try:
        value = current(connection)
        path = stamp_path(workspace_dir)
        descriptor, temporary = tempfile.mkstemp(prefix=".stamp.", suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(json.dumps({"stamp": value, "change": time.time_ns()}))
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise
        return True
    except Exception:  # noqa: BLE001 - see above
        return False


def read(workspace_dir: Path) -> str | None:
    try:
        value = json.loads(stamp_path(workspace_dir).read_text(encoding="utf-8")).get("stamp")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None
