"""Finding Docker's CLI when the app does not inherit the shell's PATH (a desktop-launched app)."""

from __future__ import annotations

import asyncio
from pathlib import Path

from dridh.common import docker
from dridh.executor import containers


def _fake(tmp_path: Path, body: str = "echo 29.9.2\n") -> Path:
    binary = tmp_path / "docker"
    binary.write_text("#!/bin/sh\n" + body)
    binary.chmod(0o755)
    return binary


def test_the_cli_is_found_in_its_usual_folder_when_path_has_none(tmp_path: Path, monkeypatch) -> None:
    fake = _fake(tmp_path)
    monkeypatch.setattr(docker.shutil, "which", lambda name: None)  # a Finder-like PATH
    monkeypatch.setattr(docker, "CANDIDATES", (str(fake),))
    assert docker.docker_binary() == str(fake)
    ok, detail = asyncio.run(containers.docker_available())  # the real fake executable runs
    assert ok and detail == "29.9.2"


def test_a_missing_cli_says_so_precisely(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(docker.shutil, "which", lambda name: None)
    monkeypatch.setattr(docker, "CANDIDATES", ())
    assert docker.docker_binary() is None
    ok, detail = asyncio.run(containers.docker_available())
    assert not ok and "not installed" in detail and "native SearXNG" in detail


def test_an_unreachable_daemon_is_not_reported_as_missing_installed(tmp_path: Path, monkeypatch) -> None:
    fake = _fake(tmp_path, "echo 'Cannot connect to the Docker daemon' >&2\nexit 1\n")
    monkeypatch.setattr(docker.shutil, "which", lambda name: str(fake))
    ok, detail = asyncio.run(containers.docker_available())
    assert not ok and "daemon is not reachable" in detail and "not installed" not in detail
