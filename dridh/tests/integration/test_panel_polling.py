"""What makes an idle panel cheap on the Python side: the stamp is a file Dridh writes, ``ui state`` walks the repository at
most once a minute, and the live MCP state is read from the file the server plugin keeps."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dridh.code_reacher import discovery, indexer
from dridh.common.errors import DridhError
from dridh.config import dridh_yaml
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


def test_only_a_change_moves_the_stamp_never_a_question(tmp_path: Path) -> None:
    """The panels read again when the stamp moves, so reading, asking and a change taken back must leave it alone."""
    info = project(tmp_path)
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("INSERT INTO meta(key, value) VALUES ('probe', '1')")
    stamp = info.root / "stamp"
    before = stamp.read_bytes()

    workspace_state(info)
    for operation, who in (("approval.pending", {}), ("research.status", {"agent": "dridh/coordinator", "session_id": "ses_a00001"})):
        request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root), "operation": operation,
                   "payload": {}, "caller": {"source": "plugin", **who}}
        out = subprocess.run([sys.executable, "-m", "dridh", "bridge"], input=json.dumps(request) + "\n", capture_output=True, text=True, timeout=120)
        assert '"request_id":"unavailable"' not in out.stdout, out.stdout
    with pytest.raises(RuntimeError), StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE meta SET value = '2' WHERE key = 'probe'")
        raise RuntimeError
    assert stamp.read_bytes() == before

    # a change that touches neither research nor the ledger still moves it, also outside transaction()
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE meta SET value = '3' WHERE key = 'probe'")
    second = stamp.read_bytes()
    assert second != before
    with StateStore(info.state_db, info.workspace_id) as store:
        store.read().execute("UPDATE meta SET value = '4' WHERE key = 'probe'")
    assert stamp.read_bytes() != second


def test_one_reading_of_the_state_parses_the_settings_and_checks_the_database_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = project(tmp_path)
    parsed: list[Path] = []
    real = dridh_yaml._read_config
    monkeypatch.setattr(dridh_yaml, "_read_config", lambda path: (parsed.append(path), real(path))[1])
    dridh_yaml._LOADED.clear()
    workspace_state(info)
    assert len(parsed) == len(set(parsed)), parsed
    path = info.root / "dridh.yaml"
    dridh_yaml.load_config(path).research.mcp.accept_cookies = True  # a caller's own copy: the next caller's is untouched
    assert dridh_yaml.load_config(path).research.mcp.accept_cookies is False
    changed = dridh_yaml.load_config(path)
    changed.research.mcp.accept_cookies = True
    dridh_yaml.save_config(path, changed)
    assert dridh_yaml.load_config(path).research.mcp.accept_cookies is True


def test_a_damaged_database_is_still_refused_after_it_was_read_once(tmp_path: Path) -> None:
    info = project(tmp_path)
    for _ in range(2):
        with StateStore(info.state_db, info.workspace_id):
            pass
    data = bytearray(info.state_db.read_bytes())
    data[4096:] = b"\x55" * (len(data) - 4096)
    info.state_db.write_bytes(bytes(data))
    with pytest.raises(DridhError), StateStore(info.state_db, info.workspace_id):
        pass


def test_ui_state_twice_within_a_minute_walks_the_repository_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = project(tmp_path)
    # an index exists (so freshness is checked at all): one real run
    from dridh.code_reacher.indexer import CodeIndexer

    CodeIndexer(info).index()
    walks = {"count": 0}
    real = discovery.change_state

    def counted(root):  # the real function, counted
        walks["count"] += 1
        return real(root)

    monkeypatch.setattr(indexer, "change_state", counted)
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


def test_one_helper_answers_many_questions_and_ends_with_its_input(tmp_path: Path) -> None:
    info = project(tmp_path)

    def ask(operation: str) -> str:
        return json.dumps({"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root), "operation": operation,
                           "payload": {}, "caller": {"source": "plugin"}})

    lines = [ask("approval.pending"), "not json", json.dumps({"ui_state": {"project": str(info.project_root)}}),
             json.dumps({"ui_state": {"project": str(tmp_path / "nowhere")}}), ask("runtime.ping")]
    out = subprocess.run([sys.executable, "-m", "dridh", "bridge", "--serve"], input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=120)
    first, bad, state, again, last = [json.loads(line) for line in out.stdout.splitlines()]
    assert out.returncode == 0 and first["ok"] and last["ok"] and bad["error"]["code"] == "PROTOCOL_ERROR"
    alone = subprocess.run([sys.executable, "-m", "dridh", "ui", "state", "--json", "--project", str(info.project_root)], capture_output=True, text=True, timeout=120)
    assert state["state"].keys() == json.loads(alone.stdout).keys()
    assert again == {"again": True}  # the command itself says what is wrong


def test_the_helper_hands_a_question_back_after_an_update(monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.common import bridge

    files = iter([(1, 1), (1, 1), (2, 2)])
    monkeypatch.setattr(bridge, "_installed", lambda: next(files))
    out = io.StringIO()
    assert bridge.serve_bridge(stdin=io.BytesIO(b"{}\n{}\n{}\n"), stdout=out) == 0
    assert out.getvalue().splitlines()[1:] == ['{"stale":true}']


def test_an_unwritable_stamp_leaves_no_file_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info = project(tmp_path)
    with StateStore(info.state_db, info.workspace_id) as store:
        monkeypatch.setattr(stamp_file.os, "replace", lambda *_: (_ for _ in ()).throw(OSError("full")))
        assert stamp_file.write(info.root, store.read()) is False
    assert not list(info.root.glob(".stamp.*"))
