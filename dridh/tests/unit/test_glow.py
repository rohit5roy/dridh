"""glow is always there for the terminal panel's reader: found, or the pinned release installed and checksum-verified."""

from __future__ import annotations

import hashlib
import io
import re
import tarfile
from pathlib import Path

import pytest

from dridh.install import glow
from dridh.install.installer import GLOW_FILE, PLUGIN_NAME, desired_files, resolve_layout

ROOT = Path(__file__).resolve().parents[3]


def release(binary: bytes = b"#!/bin/sh\necho glow version 2.1.1\n", *, corrupt: bool = False):
    name = glow.asset_name("Linux", "x86_64")
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        info = tarfile.TarInfo(f"{name}/glow")
        info.size, info.mode = len(binary), 0o755
        tar.addfile(info, io.BytesIO(binary))
    archive = buffer.getvalue()
    digest = hashlib.sha256(b"tampered" if corrupt else archive).hexdigest()
    asked: list[str] = []

    def get(url: str) -> bytes:
        asked.append(url)
        return f"{digest}  {name}.tar.gz\n".encode() if url.endswith("checksums.txt") else archive
    return get, asked


@pytest.fixture(autouse=True)
def no_system_glow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(glow, "SYSTEM_DIRS", ())  # only what each test puts on PATH or HOME


def test_the_pinned_release_is_installed_only_when_its_checksum_matches(tmp_path: Path) -> None:
    get, asked = release()
    path = glow.download(tmp_path / "bin", get=get, system="Linux", machine="x86_64")
    assert Path(path).read_bytes().startswith(b"#!/bin/sh") and Path(path).stat().st_mode & 0o111
    assert asked == [f"{glow.RELEASE}/checksums.txt", f"{glow.RELEASE}/glow_{glow.GLOW_VERSION}_Linux_x86_64.tar.gz"]
    bad, _ = release(corrupt=True)
    with pytest.raises(glow.GlowUnavailable, match="checksum mismatch"):
        glow.download(tmp_path / "other", get=bad, system="Linux", machine="x86_64")
    assert not (tmp_path / "other" / "glow").exists()


def test_an_installed_glow_is_used_and_nothing_is_downloaded(tmp_path: Path) -> None:
    existing = tmp_path / "path" / "glow"
    existing.parent.mkdir()
    existing.write_text("#!/bin/sh\n")
    existing.chmod(0o755)
    path, installed = glow.ensure({"HOME": str(tmp_path / "home"), "PATH": str(existing.parent)},
                                  get=lambda url: pytest.fail(f"downloaded {url}"))
    assert (path, installed) == (str(existing), False)


def test_without_glow_it_is_installed_in_dridhs_own_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(glow.platform, "system", lambda: "Linux")
    monkeypatch.setattr(glow.platform, "machine", lambda: "x86_64")
    get, _ = release()
    env = {"HOME": str(tmp_path / "home"), "PATH": str(tmp_path / "empty")}
    path, installed = glow.ensure(env, get=get)
    assert installed and path == str(tmp_path / "home" / ".local" / "share" / "dridh" / "bin" / "glow")
    assert glow.find(env) == path  # found there next time, without downloading again


def test_dridh_glow_naming_a_missing_file_is_an_error_not_a_download(tmp_path: Path) -> None:
    with pytest.raises(glow.GlowUnavailable, match="DRIDH_GLOW"):
        glow.ensure({"HOME": str(tmp_path), "PATH": "", "DRIDH_GLOW": str(tmp_path / "nope")},
                    get=lambda url: pytest.fail(f"downloaded {url}"))


def test_the_install_records_glows_path_for_the_panel(tmp_path: Path) -> None:
    from dridh.assets import default_agent_source, default_plugin_source

    layout = resolve_layout(tmp_path / "config")
    files = desired_files(layout, default_plugin_source(), default_agent_source(), "/opt/dridh/glow")
    assert files[f"dridh/plugin/{PLUGIN_NAME}/{GLOW_FILE}"] == b"/opt/dridh/glow\n"


def test_the_pin_is_the_same_as_install_sh() -> None:
    pinned = re.search(r'^GLOW_VERSION="([^"]+)"', (ROOT / "install.sh").read_text(), re.M)
    assert pinned and pinned.group(1) == glow.GLOW_VERSION


def _install(tmp_path: Path, **env: str):  # type: ignore[no-untyped-def]
    import json
    import os
    import subprocess
    import sys

    config = tmp_path / "config"
    done = subprocess.run([sys.executable, "-m", "dridh", "install", "--config-dir", str(config)],  # noqa: S603
                          capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL,
                          env={**os.environ, "HOME": str(tmp_path), **env})
    return done, config, (json.loads(done.stdout) if done.returncode == 0 else json.loads(done.stderr))


def test_dridh_install_records_glow_beside_dridh_bin(tmp_path: Path) -> None:
    import os

    done, config, out = _install(tmp_path)
    assert done.returncode == 0, done.stderr
    assert out["glow"] == {"path": os.environ["DRIDH_GLOW"], "installed": False}
    recorded = config / "dridh" / "plugin" / PLUGIN_NAME / GLOW_FILE
    assert recorded.read_text().strip() == os.environ["DRIDH_GLOW"]


def test_dridh_install_stops_with_the_fix_when_glow_cannot_be_provided(tmp_path: Path) -> None:
    done, config, out = _install(tmp_path, DRIDH_GLOW=str(tmp_path / "missing-glow"))
    assert done.returncode == 3 and out["error"]["code"] == "GLOW_UNAVAILABLE"
    assert "DRIDH_GLOW" in out["error"]["recovery"] and not (config / "dridh").exists()  # nothing half-installed
