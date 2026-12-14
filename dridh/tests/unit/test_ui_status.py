"""The compact status both panels show: real config files, the real SearXNG state reading, no network."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.ui.state import STATUS_SYMBOLS, status_view
from dridh.workspace.layout import init_workspace


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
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
    assert items["browse"]["state"] == "off"
    assert items["search"]["state"] == "off"  # DRIDH_SEARXNG=off is a deliberate choice in this test run, not a fault
    assert "DRIDH_SEARXNG" in items["search"]["reason"] or "turned off" in items["search"]["reason"]
    assert view["rule"].startswith("off: optional and not used")
    assert [entry["state"] for entry in view["legend"]] == ["ok", "attention", "off", "unknown"]
    assert "Jev ▲" not in view["summary"].replace("Jev ○", "")


def test_a_listed_browser_mcp_server_makes_browse_ok_and_says_when_it_is_used(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _root = _project(tmp_path)
    config = tmp_path / "opencode" / "opencode.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"mcp": {"browse": {"type": "remote", "url": "https://browse.example/mcp"},
                                          "docs": {"type": "local", "command": ["docs-mcp"]}}}))
    items = _items(info)
    assert items["browse"]["state"] == "ok"
    assert "browse" in items["browse"]["reason"] and "only in research, after the brief is agreed" in items["browse"]["reason"]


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
    assert items["search"]["action"]["command"] == ["searxng", "install"]


def test_jev_missing_a_key_says_which_variable_and_offers_it(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    info, _root = _project(tmp_path)
    settings = tmp_path / "config" / "dridh" / "dridh.yaml"
    settings.parent.mkdir(parents=True)
    settings.write_text("jev:\n  providers:\n    - name: opencode\n      kind: systemone\n      base_url: https://opencode.ai\n"
                        "      model: jev-1.13-free\n      key_env: OPENCODE_PROVIDER_CREDENTIAL\n")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.delenv("OPENCODE_PROVIDER_CREDENTIAL", raising=False)
    items = _items(info)
    assert items["jev"]["state"] == "attention"
    assert "OPENCODE_PROVIDER_CREDENTIAL" in items["jev"]["reason"]
    assert items["jev"]["action"] == {"label": "Set the key", "command": ["jev", "key", "opencode"]}
