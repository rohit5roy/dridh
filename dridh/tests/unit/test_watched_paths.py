"""Every panel's reader watches the files the workspace layout really writes, so a write that skipped the stamp still shows."""

from __future__ import annotations

import re
from pathlib import Path

from dridh.state.stamp import STAMP_FILE
from dridh.workspace.layout import init_workspace

PLUGIN = Path(__file__).resolve().parents[2] / "opencode" / "plugins" / "dridh-bridge"


def test_the_rune_reader_watches_the_layouts_own_database_paths(tmp_path: Path) -> None:
    info = init_workspace(tmp_path, mode="new")[0]
    database = info.state_db
    source = (PLUGIN / "rune" / "model.js").read_text(encoding="utf-8")
    watched = dict(re.findall(r'^\s+(\w+): "(\.opencode/dridh/[^"]+)",$', source, re.M))
    root = tmp_path.resolve()
    assert (root / watched["database"]).resolve() == database.resolve()
    assert (root / watched["wal"]).name == database.name + "-wal" and (root / watched["wal"]).parent == database.parent
    assert watched["stamp"].endswith("/" + STAMP_FILE)


def test_the_terminal_and_native_readers_use_the_same_paths() -> None:
    """The terminal panel builds them with join(dir, …), the native one lists them relative to the project: both
    must name the same files (the database and its WAL), or one panel would watch something else."""
    tui = (PLUGIN / "tui/index.tsx").read_text(encoding="utf-8")
    native = (PLUGIN / "rune/model.js").read_text(encoding="utf-8")
    for name in ("dridh.sqlite", "dridh.sqlite-wal"):
        assert name in tui and name in native, name
