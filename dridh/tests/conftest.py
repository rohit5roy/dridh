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
def no_ambient_xdg_config():  # type: ignore[no-untyped-def]
    """Tests point HOME at a temporary folder; an XDG_CONFIG_HOME from the machine (GitHub's runners set one) would send
    OpenCode's configuration elsewhere (install/installer.py follows OpenCode's rule). Tests of that rule set it."""
    import os

    saved = os.environ.pop("XDG_CONFIG_HOME", None)
    yield
    if saved is not None:
        os.environ["XDG_CONFIG_HOME"] = saved


@pytest.fixture(scope="session", autouse=True)
def searxng_home(tmp_path_factory: pytest.TempPathFactory):  # type: ignore[no-untyped-def]
    """Dridh's own SearXNG keeps its settings, secret and state under the user's data folder; tests use their own."""
    import os

    # Where Docker runs (CI), it would be available, and a test that expects no web search would search the web for
    # real: off for every test, unless a SearXNG test turns it back on.
    saved = {name: os.environ.get(name) for name in ("DRIDH_SEARXNG_HOME", "DRIDH_SEARXNG")}
    os.environ["DRIDH_SEARXNG_HOME"] = str(tmp_path_factory.mktemp("searxng"))
    os.environ["DRIDH_SEARXNG"] = "off"
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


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


@pytest.fixture(scope="session", autouse=True)
def research_brief_auto():  # type: ignore[no-untyped-def]
    """Research waits for the person to agree a brief by default. Tests written before the brief open sessions and
    gather evidence straight away, so they run with research.brief: auto; the brief's own tests set it back to wait."""
    import os

    saved = os.environ.get("DRIDH_RESEARCH_BRIEF")
    os.environ["DRIDH_RESEARCH_BRIEF"] = "auto"
    yield
    if saved is None:
        os.environ.pop("DRIDH_RESEARCH_BRIEF", None)
    else:
        os.environ["DRIDH_RESEARCH_BRIEF"] = saved


@pytest.fixture(scope="session", autouse=True)
def no_ambient_opencode_key():  # type: ignore[no-untyped-def]
    """OPENCODE_API_KEY is one of the names the built-in Jev provider reads. A key in the environment running the tests
    must not decide what they see; a test that needs one sets it itself. Restored when the session ends."""
    import os

    saved = os.environ.pop("OPENCODE_API_KEY", None)
    yield
    if saved is not None:
        os.environ["OPENCODE_API_KEY"] = saved
