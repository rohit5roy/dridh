"""OpenCode 2.6 or later: `dridh install` wires the native panel in, refuses an older OpenCode, and says what to do."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.install import installer


def _fake_opencode(tmp_path: Path, version: str) -> Path:
    script = tmp_path / "opencode"
    script.write_text(f"#!/bin/sh\necho {version}\n")
    script.chmod(0o755)
    return script


@pytest.mark.parametrize("version", ["2.6.0", "2.6.4", "2.7.0"])
def test_the_native_panel_is_always_the_desktop_export(tmp_path, monkeypatch, version) -> None:
    _fake_opencode(tmp_path, version)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    assert installer.desktop_export() == installer.RUNE_EXPORT


def test_without_opencode_the_native_layout_is_used(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    assert installer.desktop_export() == installer.RUNE_EXPORT


@pytest.mark.parametrize("version", ["2.5.1", "2.2.5"])
def test_installing_on_an_older_opencode_is_refused_with_what_to_do(tmp_path, monkeypatch, version) -> None:
    _fake_opencode(tmp_path, version)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    source = tmp_path / "plugin"  # never the packaged folder: a wheel built after the tests would ship this empty plugin
    (source / "dist").mkdir(parents=True)
    (source / "dist" / "index.js").write_text("export default {}\n")
    (source / "package.json").write_text(json.dumps({"name": "@dridh/opencode", "exports": {".": "./dist/index.js"}}))
    with pytest.raises(DridhError) as raised:
        installer.plan_install(installer.resolve_layout(tmp_path / "cfg"), plugin_source=source, agent_source=source)
    assert "Update OpenCode to 2.6 or later" in (raised.value.recovery or "")


def test_the_packaged_export_and_files_are_the_native_ones(tmp_path) -> None:
    source = Path(installer.__file__).resolve().parents[1] / "assets" / "plugin" / "dridh-bridge"
    if not (source / "dist" / "index.js").is_file():
        pytest.skip("Category B (local-only): needs the built assets (uv run python scripts/build_assets.py)")
    files = installer._plugin_files(source)
    assert json.loads(files["package.json"])["exports"]["./gui-experimental"] == "./rune/plugin.toml"
    assert {"rune/plugin.toml", "rune/init.js", "rune/model.js"} <= set(files)
    assert "rune/dridh-bin.json" not in files  # written per machine by the installer
    assert not any(name.startswith("gui/") for name in files)
