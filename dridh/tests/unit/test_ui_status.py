"""The compact status both panels show: real config files, the real SearXNG state reading, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.ui.state import STATUS_SYMBOLS, status_view, workspace_state
from dridh.workspace.layout import init_workspace


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))  # never the person's own Jev keys
    monkeypatch.setenv("OPENCODE_CONFIG_DIR", str(tmp_path / "opencode"))
    monkeypatch.setenv("DRIDH_SEARXNG", "off")  # no Docker, no network: the test suite's rule


def _project(tmp_path: Path) -> tuple[object, Path]:
    root = tmp_path / "orders"
    root.mkdir()
    info, _ = init_workspace(root, mode="new")
    return info, root


def _items(info) -> dict[str, dict]:
    view = status_view(info)
    assert view["summary"] == "   ".join(f"{i['label']} {STATUS_SYMBOLS[i['state']]}" for i in view["items"])
    return {item["id"]: item for item in view["items"]}


def test_every_item_has_a_state_a_reason_and_its_fix(tmp_path: Path) -> None:
    """The state rule: off = optional and not used; attention = something a feature needs is missing; unknown =
    not checked yet. Nothing is ok without having been checked."""
    info, _root = _project(tmp_path)
    view = status_view(info)
    items = {item["id"]: item for item in view["items"]}
    assert list(items) == ["jev", "search", "browse", "docker", "workspace"]
    assert all(item["state"] in ("ok", "attention", "off", "unknown") for item in items.values())
    assert all(item["reason"] and item["word"] for item in items.values())
    assert items["workspace"]["state"] == "ok"
    assert items["jev"]["state"] == "off"  # Jev is optional: reviews use the fixed fallback
    assert items["jev"]["reason"] == "Not chosen yet: Set up Jev to use OpenCode's free model (no key needed)."  # agrees with the evaluator row
    assert items["browse"]["state"] == "off"
    assert items["search"]["state"] == "off"  # DRIDH_SEARXNG=off is a deliberate choice in this test run, not a fault
    assert "DRIDH_SEARXNG" in items["search"]["reason"] or "turned off" in items["search"]["reason"]
    assert view["rule"].startswith("off: optional and not used")
    assert [entry["state"] for entry in view["legend"]] == ["ok", "attention", "off", "unknown"]
    assert "Jev ▲" not in view["summary"].replace("Jev ○", "")


def test_a_listed_browser_mcp_server_is_unknown_until_opencode_reports_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _root = _project(tmp_path)
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcp": {"browse": {"type": "remote", "url": "https://browse.example/mcp"},
                                          "docs": {"type": "local", "command": ["docs-mcp"]}}}))
    items = _items(info)
    # Configured is not connected: the connection lives in OpenCode's runtime, which this read-only view does not
    # reach, so it says configured-and-unchecked, never ok.
    assert items["browse"]["state"] == "unknown"
    assert "browse" in items["browse"]["reason"] and "has not reported whether it is connected" in items["browse"]["reason"]


def test_a_listed_search_provider_is_ok_and_search_off_when_switched_off(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _root = _project(tmp_path)
    import yaml

    path = info.root / "dridh.yaml"
    settings = yaml.safe_load(path.read_text())
    settings.setdefault("research", {}).setdefault("search", {})["dridh_searxng"] = False
    path.write_text(yaml.safe_dump(settings))
    items = _items(info)
    assert items["search"]["state"] == "off"  # switched off by choice: optional, not used
    assert "dridh_searxng is false" in items["search"]["reason"]
    assert items["search"]["action"]["command"] == ["searxng", "first-run"]


def test_jev_missing_a_key_says_which_variable_and_offers_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _root = _project(tmp_path)
    settings = tmp_path / "config" / "dridh" / "dridh.yaml"
    settings.parent.mkdir(parents=True)
    settings.write_text("jev:\n  providers:\n    - name: opencode\n      kind: systemone\n      base_url: https://opencode.ai\n"
                        "      model: jev-1.13\n      key_env: OPENCODE_PROVIDER_CREDENTIAL\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("OPENCODE_PROVIDER_CREDENTIAL", raising=False)
    items = _items(info)
    assert items["jev"]["state"] == "attention"
    assert "needs a key" in items["jev"]["reason"] and "key screen" in items["jev"]["reason"]
    assert items["jev"]["action"] == {"label": "Set the key", "command": ["jev", "key", "opencode"]}


def test_a_new_workspace_with_no_feature_has_the_status_row_too(tmp_path: Path) -> None:
    """Setup is a state the row must be in: the original screenshots were exactly this, before any feature."""
    from dridh.approvals import decisions
    from dridh.coordinator.lifecycle import FeatureLifecycle

    info, _root = _project(tmp_path)
    state = workspace_state(info)
    assert state["feature"] is None
    assert [item["id"] for item in state["status"]["items"]] == ["jev", "search", "browse", "docker", "workspace"]
    assert state["status"]["summary"]

    assert state["person"] == {"name": ""}
    decisions.remember("Rohit Roy")  # remembered once, in the person's own settings
    assert workspace_state(info)["person"] == {"name": "Rohit Roy"}  # still the setup state
    FeatureLifecycle(info).create_feature("Add farewell", actor="test")
    after = workspace_state(info)
    assert after["feature"] is not None
    assert after["person"] == {"name": "Rohit Roy"}
    assert [item["id"] for item in after["status"]["items"]] == ["jev", "search", "browse", "docker", "workspace"]


def test_the_search_states_without_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """off / not prepared / prepared but stopped / running, from controlled local state: no Docker, no search,
    no network (the suite's DRIDH_SEARXNG=off stays)."""
    from dridh.research import searxng_local

    info, _root = _project(tmp_path)
    monkeypatch.delenv("DRIDH_SEARXNG", raising=False)  # on, but the runtime is controlled below
    monkeypatch.setattr(searxng_local, "docker_usable", lambda run=None: True)
    monkeypatch.setattr(searxng_local, "native_installed", lambda: False)
    monkeypatch.setattr(searxng_local, "_healthy", lambda url, timeout=3.0: False)
    monkeypatch.setattr(searxng_local, "_image_present", lambda run=None: False)  # this machine may have the image

    monkeypatch.setattr(searxng_local, "_read_state", lambda: {})  # enabled, nothing prepared yet
    items = {item["id"]: item for item in status_view(info)["items"]}
    assert items["search"]["state"] == "attention" and "not prepared" in items["search"]["reason"]

    monkeypatch.setattr(searxng_local, "_read_state", lambda: {"image": searxng_local.IMAGE})  # prepared, stopped
    items = {item["id"]: item for item in status_view(info)["items"]}
    assert items["search"]["state"] == "ok" and "prepared" in items["search"]["reason"] and "stopped" in items["search"]["reason"]

    monkeypatch.setattr(searxng_local, "_healthy", lambda url, timeout=3.0: True)  # running
    monkeypatch.setattr(searxng_local, "_read_state", lambda: {"image": searxng_local.IMAGE, "url": "http://127.0.0.1:8080"})
    items = {item["id"]: item for item in status_view(info)["items"]}
    assert items["search"]["state"] == "ok" and "running" in items["search"]["reason"]

    monkeypatch.setenv("DRIDH_SEARXNG", "off")  # deliberately disabled wins over everything
    items = {item["id"]: item for item in status_view(info)["items"]}
    assert items["search"]["state"] == "off"


def test_a_replaced_plugin_is_announced_not_claimed_reloaded(tmp_path: Path) -> None:
    """The marker the plugin writes when an update replaced its code under the running one: the panels say
    "/reload (or restart OpenCode)", in the setup state and after a feature."""
    from dridh.coordinator.lifecycle import FeatureLifecycle

    info, _root = _project(tmp_path)
    assert workspace_state(info)["reload_needed"] is False
    (info.root / "state" / "panel-reload-needed").parent.mkdir(parents=True, exist_ok=True)
    (info.root / "state" / "panel-reload-needed").write_text("now\n")
    assert workspace_state(info)["reload_needed"] is True
    FeatureLifecycle(info).create_feature("Add farewell", actor="test")
    assert workspace_state(info)["reload_needed"] is True


def test_a_missing_search_provider_is_one_sentence_with_one_full_stop(monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.research import searxng_local

    monkeypatch.delenv("DRIDH_SEARXNG", raising=False)
    monkeypatch.setattr(searxng_local, "docker_usable", lambda run=None: False)
    monkeypatch.setattr(searxng_local, "native_installed", lambda: False)
    ok, why = searxng_local.available()
    assert not ok and why.endswith("/dridh-actions")  # its callers write "...: {why}."
