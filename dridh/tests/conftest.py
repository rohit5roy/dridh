from __future__ import annotations

import sys
from pathlib import Path

import pytest

SOURCE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE_ROOT / "src"))


@pytest.fixture()
def workspace(tmp_path: Path) -> Path:
    root = tmp_path / "workspace"
    root.mkdir()
    return root


@pytest.fixture(scope="session", autouse=True)
def stand_in_glow(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    """`dridh install` installs glow when it is missing (install/glow.py); tests never download it. A stand-in named by
    DRIDH_GLOW is what every install in a test finds, unless the test sets its own."""
    import os

    if os.environ.get("DRIDH_GLOW"):
        yield
        return
    stand_in = tmp_path_factory.mktemp("glow") / "glow"
    stand_in.write_text("#!/bin/sh\necho 'glow version 2.1.1 (stand-in for tests)'\n")
    stand_in.chmod(0o755)
    os.environ["DRIDH_GLOW"] = str(stand_in)
    yield
    os.environ.pop("DRIDH_GLOW", None)
