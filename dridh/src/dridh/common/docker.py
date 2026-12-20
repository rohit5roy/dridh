"""Finding Docker's CLI, and saying why it cannot be used.

An app launched from the desktop (Finder, the Dock, a .app bundle) does not inherit the shell's
PATH, so ``docker`` is often installed but not found: on macOS it lives in /usr/local/bin,
/opt/homebrew/bin, ~/.docker/bin or inside Docker.app. A daemon that is running is therefore not
enough, and "Docker is not running" is the wrong message when the CLI is merely missing from PATH.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

# Where the CLI is installed when it is not on PATH (macOS first, then Linux and Windows).
CANDIDATES: tuple[str, ...] = (
    "/usr/local/bin/docker",
    "/opt/homebrew/bin/docker",
    str(Path.home() / ".docker" / "bin" / "docker"),
    "/Applications/Docker.app/Contents/Resources/bin/docker",
    "/usr/bin/docker",
    "/snap/bin/docker",
    r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
)

NOT_INSTALLED = ("Docker's command is not installed: not on PATH, and not in its usual folders "
                 "(/usr/local/bin, /opt/homebrew/bin, ~/.docker/bin, Docker.app). Install Docker Desktop, or use a native SearXNG install.")


def docker_binary() -> str | None:
    """The docker executable: the one on PATH, else the first in its usual folders. None when it is absent."""
    found = shutil.which("docker")
    if found:
        return found
    for candidate in CANDIDATES:
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    return None


def docker_env() -> dict[str, str]:
    """The environment for the CLI: ours, with Docker's hints off, and a PATH that includes its folder (so the
    CLI finds its own helpers, such as the credential store, even in a desktop-launched app)."""
    binary = docker_binary()
    env = {**os.environ, "DOCKER_CLI_HINTS": "false"}
    if binary:
        folder = str(Path(binary).parent)
        env["PATH"] = folder + os.pathsep + env.get("PATH", "")
    return env
