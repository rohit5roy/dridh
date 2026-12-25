"""What the panels and the plugin watch to see that Dridh's state changed: the stamp, never the database.

Reading the state opens the database, and SQLite then makes and removes its write-ahead log. A watcher of those files takes its
own read for a change and reads again, for as long as OpenCode is open."""

from __future__ import annotations

import re
from pathlib import Path

from dridh.state.stamp import STAMP_FILE

PLUGIN = Path(__file__).resolve().parents[2] / "opencode" / "plugins" / "dridh-bridge"


def test_no_watcher_looks_at_the_database() -> None:
    native = dict(re.findall(r'^\s+(\w+): "(\.opencode/dridh/[^"]+)",$', (PLUGIN / "rune/model.js").read_text(encoding="utf-8"), re.M))
    assert native["stamp"].endswith("/" + STAMP_FILE) and not [path for path in native.values() if "sqlite" in path]
    terminal = (PLUGIN / "tui/index.tsx").read_text(encoding="utf-8")
    assert f'join(dir, "{STAMP_FILE}")' in terminal and "dridh.sqlite" not in terminal
    server = (PLUGIN / "src/index.ts").read_text(encoding="utf-8")
    assert f'".opencode", "dridh", "{STAMP_FILE}")' in server and "-wal" not in server
