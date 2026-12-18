"""What makes an idle panel cheap on the Python side: the stamp is a file Dridh writes, ``ui state`` walks the repository at
most once a minute, and the live MCP state is read from the file the server plugin keeps."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.code_reacher import discovery, indexer
from dridh.state import stamp as stamp_file
from dridh.state.store import StateStore
from dridh.ui.state import workspace_state
from dridh.workspace.layout import init_workspace


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("DRIDH_SEARXNG", "off")


def project(tmp_path: Path):
    root = tmp_path / "service"
    root.mkdir()
    (root / "queue.py").write_text("def enqueue(job):\n    return job\n")
    return init_workspace(root, mode="new")[0]


def test_the_stamp_file_changes_with_workspace_writes_and_research_events(tmp_path: Path) -> None:
    info = project(tmp_path)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("INSERT INTO meta(key, value) VALUES ('probe', '1') ON CONFLICT(key) DO UPDATE SET value='1'")
        from dridh.state.store import append_ledger

        append_ledger(connection, "TEST_EVENT", "test", {"n": 1})
    first = stamp_file.read(info.root)
    assert first
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        append_ledger(connection, "TEST_EVENT", "test", {"n": 2})
    second = stamp_file.read(info.root)
    assert second and second != first
    assert (info.root / "stamp").is_file() and not list(info.root.glob(".stamp.*"))  # written atomically, no leftovers
    out = subprocess.run([sys.executable, "-m", "dridh", "ui", "stamp", "--workspace", str(info.project_root)], capture_output=True, text=True, timeout=120)
    assert json.loads(out.stdout) == {"stamp": second}  # the compatibility command reads the same file


def test_ui_state_twice_within_a_minute_walks_the_repository_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = project(tmp_path)
    # an index exists (so freshness is checked at all): one real run
    from dridh.code_reacher.indexer import CodeIndexer

    CodeIndexer(info).index()
    walks = {"count": 0}
    real = discovery.change_fingerprint

    def counted(root):  # the real function, counted
        walks["count"] += 1
        return real(root)

    monkeypatch.setattr(indexer, "change_fingerprint", counted)
    first = workspace_state(info)["code_index"]
    second = workspace_state(info)["code_index"]
    assert walks["count"] == 1, walks
    assert first["fingerprint"] == second["fingerprint"] and first["fingerprint_at"] == second["fingerprint_at"]
    (info.root / "state" / indexer.FINGERPRINT_CACHE_FILE).unlink()  # the minute is up (or the index changed): walk again
    workspace_state(info)
    assert walks["count"] == 2


def test_a_changed_file_is_seen_once_the_minute_is_up_and_not_before(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = project(tmp_path)
    from dridh.code_reacher.indexer import CodeIndexer

    CodeIndexer(info).index()
    assert workspace_state(info)["code_index"]["code_changed"] is False
    (info.project_root / "queue.py").write_text("def enqueue(job, retries=3):\n    return job\n")
    assert workspace_state(info)["code_index"]["code_changed"] is False  # cached for a minute
    (info.root / "state" / indexer.FINGERPRINT_CACHE_FILE).unlink()  # the minute is up
    assert workspace_state(info)["code_index"]["code_changed"] is True
    # and a caller that must see a change at once (indexing, delivery) never uses the cache
    assert indexer.index_freshness(info)["changed"] is True


def test_ui_state_reads_the_live_mcp_file_the_server_plugin_keeps(tmp_path: Path) -> None:
    info = project(tmp_path)
    (info.project_root / "opencode.json").write_text(json.dumps({"mcp": {"browse": {"type": "local", "command": ["browse", "mcp"]}}}))
    (info.root / "mcp-live.json").write_text(json.dumps([{"name": "browse", "status": {"status": "connected"}}]))
    out = subprocess.run([sys.executable, "-m", "dridh", "ui", "state", "--workspace", str(info.project_root)], capture_output=True, text=True, timeout=120)
    browse = next(i for i in json.loads(out.stdout)["status"]["items"] if i["id"] == "browse")
    assert browse["state"] == "ok"
