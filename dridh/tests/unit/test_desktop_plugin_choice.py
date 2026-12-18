"""Which desktop plugin `dridh install` wires into the package: the folder for OpenCode 2.6+, the bundle before it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.install import installer


def _fake_opencode(tmp_path: Path, version: str) -> Path:
    script = tmp_path / "opencode"
    script.write_text(f"#!/bin/sh\necho {version}\n")
    script.chmod(0o755)
    return script


@pytest.mark.parametrize(
    ("version", "expected"),
    [("2.6.3", installer.RUNE_EXPORT), ("2.7.0", installer.RUNE_EXPORT), ("2.5.1", installer.ELECTRON_EXPORT), ("2.2.5", installer.ELECTRON_EXPORT)],
)
def test_the_installed_opencode_decides(tmp_path, monkeypatch, version, expected):
    _fake_opencode(tmp_path, version)
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.delenv("DRIDH_DESKTOP_PLUGIN", raising=False)
    assert installer.desktop_export() == expected


def test_without_opencode_the_newest_layout_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("DRIDH_DESKTOP_PLUGIN", raising=False)
    assert installer.desktop_export() == installer.RUNE_EXPORT


def test_an_explicit_choice_wins(tmp_path, monkeypatch):
    _fake_opencode(tmp_path, "2.6.3")
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    monkeypatch.setenv("DRIDH_DESKTOP_PLUGIN", "electron")
    assert installer.desktop_export() == installer.ELECTRON_EXPORT


def test_the_packaged_export_and_files_follow_the_choice(tmp_path, monkeypatch):
    source = Path(installer.__file__).resolve().parents[1] / "assets" / "plugin" / "dridh-bridge"
    if not (source / "dist" / "index.js").is_file():
        pytest.skip("Category B (local-only): needs the built assets (uv run python scripts/build_assets.py)")
    monkeypatch.setenv("DRIDH_DESKTOP_PLUGIN", "rune")
    files = installer._plugin_files(source)
    assert json.loads(files["package.json"])["exports"]["./gui-experimental"] == "./rune/plugin.toml"
    assert {"rune/plugin.toml", "rune/init.js", "rune/helper.js"} <= set(files)
    assert "rune/dridh-bin.json" not in files  # written per machine by the installer
