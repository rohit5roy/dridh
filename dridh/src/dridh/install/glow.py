"""glow, which renders Dridh documents in the OpenCode terminal panel: found, or installed, and recorded.

Without glow the panel's reader shows raw Markdown, so `dridh install` makes sure it is there, whatever route installed
Dridh (install.sh, pip, a wheel): an existing glow is used; otherwise the pinned release is downloaded from GitHub,
checked against the release's checksums, and placed in Dridh's own directory. The absolute path is recorded beside
dridh-bin (glow-bin), because OpenCode does not necessarily inherit the PATH of the shell that installed it.

Standard library only: the Docker images run this file directly, before Dridh is installed.

    python3 glow.py --into /usr/local/bin      # install the pinned glow there (used by the Dockerfiles)
"""

from __future__ import annotations

import hashlib
import http.client
import io
import os
import platform
import shutil
import socket
import ssl
import stat
import sys
import tarfile
import tempfile
import urllib.request
from collections.abc import Callable, Mapping
from pathlib import Path
from urllib.parse import urlsplit

GLOW_VERSION = "2.1.1"  # the same pin as install.sh
RELEASE = f"https://github.com/charmbracelet/glow/releases/download/v{GLOW_VERSION}"
RECORD_FILE = "glow-bin"
MAX_BYTES = 64 << 20
SYSTEM_DIRS = (Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path("/home/linuxbrew/.linuxbrew/bin"))  # Homebrew

Fetch = Callable[[str], bytes]


class GlowUnavailable(RuntimeError):
    """glow is not installed and could not be installed."""


def managed_dir(env: Mapping[str, str] = os.environ) -> Path:
    """Where Dridh keeps the glow it installs itself: $XDG_DATA_HOME/dridh/bin, or ~/.local/share/dridh/bin."""
    data = env.get("XDG_DATA_HOME") or str(Path(env.get("HOME") or Path.home()) / ".local" / "share")
    return Path(data) / "dridh" / "bin"


def _executable(path: str | Path | None) -> str | None:
    if not path:
        return None
    candidate = Path(path)
    return str(candidate.absolute()) if candidate.is_file() and os.access(candidate, os.X_OK) else None


def find(env: Mapping[str, str] = os.environ) -> str | None:
    """An installed glow, as an absolute path: DRIDH_GLOW, PATH, then the usual install places and Dridh's own."""
    if named := env.get("DRIDH_GLOW", "").strip():
        return _executable(named)
    if on_path := shutil.which("glow", path=env.get("PATH")):
        return str(Path(on_path).absolute())
    home = Path(env.get("HOME") or Path.home())
    for directory in (home / ".local" / "bin", *SYSTEM_DIRS, managed_dir(env)):
        if found := _executable(directory / "glow"):
            return found
    return None


def asset_name(system: str | None = None, machine: str | None = None) -> str:
    os_name = {"Linux": "Linux", "Darwin": "Darwin"}.get(system or platform.system())
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "AMD64": "x86_64", "arm64": "arm64", "aarch64": "arm64"}.get(
        machine or platform.machine())
    if not os_name or not arch:
        raise GlowUnavailable(f"No glow {GLOW_VERSION} build for {system or platform.system()} {machine or platform.machine()}; "
                              "install glow yourself and set DRIDH_GLOW to its path.")
    return f"glow_{GLOW_VERSION}_{os_name}_{arch}"


class _Pinned(http.client.HTTPSConnection):
    """HTTPS to one resolved address of the host, with the host's name for TLS (SNI and certificate checks)."""

    def __init__(self, host: str, address: str, timeout: float) -> None:
        super().__init__(host, timeout=timeout, context=ssl.create_default_context())
        self._address = address

    def connect(self) -> None:
        sock = socket.create_connection((self._address, self.port or 443), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)  # type: ignore[attr-defined]


def _read(response, url: str) -> bytes:  # noqa: ANN001
    body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise GlowUnavailable(f"{url} is larger than expected; nothing was installed.")
    return body


def fetch(url: str, *, timeout: float = 20) -> bytes:
    """GET over HTTPS, following redirects. The system route (proxies included) first; when it cannot connect and no
    proxy is configured, each address of the host in turn, since one unreachable address of a host serving from
    several (GitHub's release downloads) would otherwise fail the whole download."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310 - https URLs built here
            return _read(response, url)
    except (OSError, http.client.HTTPException) as first:
        if any(os.environ.get(k) for k in ("HTTPS_PROXY", "https_proxy", "ALL_PROXY", "all_proxy")):
            raise GlowUnavailable(f"Could not download {url}: {first}") from first
        error: Exception = first
    for _ in range(5):  # redirects
        parts = urlsplit(url)
        host, path = parts.hostname or "", parts.path + (f"?{parts.query}" if parts.query else "")
        try:
            addresses = list(dict.fromkeys(a[4][0] for a in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)))
        except OSError as exc:
            raise GlowUnavailable(f"Could not resolve {host}: {exc}") from exc
        for address in addresses:
            connection = _Pinned(host, address, timeout=min(timeout, 10))
            try:
                connection.request("GET", path, headers={"User-Agent": "dridh-install"})
                response = connection.getresponse()
                if response.status in (301, 302, 303, 307, 308) and response.getheader("Location"):
                    url = response.getheader("Location") or ""
                    break
                if response.status != 200:
                    raise GlowUnavailable(f"{url} answered HTTP {response.status}")
                return _read(response, url)
            except (OSError, http.client.HTTPException) as exc:
                error = exc
            finally:
                connection.close()
        else:
            raise GlowUnavailable(f"Could not download {url} from any address of {host}: {error}")
    raise GlowUnavailable(f"Too many redirects downloading {url}")


def download(into: Path, *, get: Fetch = fetch, system: str | None = None, machine: str | None = None) -> str:
    """The pinned glow release for this machine, checksum-verified, installed as ``into/glow``."""
    name = asset_name(system, machine)
    sums = get(f"{RELEASE}/checksums.txt").decode("utf-8", "replace")
    expected = next((line.split()[0] for line in sums.splitlines() if line.strip().endswith(f" {name}.tar.gz")), None)
    if not expected:
        raise GlowUnavailable(f"{name}.tar.gz is not in glow {GLOW_VERSION}'s checksums; nothing was installed.")
    archive = get(f"{RELEASE}/{name}.tar.gz")
    if hashlib.sha256(archive).hexdigest() != expected:
        raise GlowUnavailable("glow checksum mismatch; nothing was installed.")
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
        member = next((m for m in tar.getmembers() if m.isfile() and Path(m.name).name == "glow"), None)
        handle = tar.extractfile(member) if member else None
        if handle is None:
            raise GlowUnavailable(f"{name}.tar.gz holds no glow binary; nothing was installed.")
        binary = handle.read()
    into.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=into, delete=False) as part:
        part.write(binary)
    os.chmod(part.name, stat.S_IRWXU | stat.S_IRGRP | stat.S_IXGRP | stat.S_IROTH | stat.S_IXOTH)
    os.replace(part.name, into / "glow")
    return str((into / "glow").absolute())


def ensure(env: Mapping[str, str] = os.environ, *, get: Fetch = fetch) -> tuple[str, bool]:
    """(absolute path, installed now): an existing glow, or the pinned release installed in Dridh's directory."""
    if found := find(env):
        return found, False
    if env.get("DRIDH_GLOW", "").strip():
        raise GlowUnavailable(f"DRIDH_GLOW names {env['DRIDH_GLOW']}, which is not an executable file.")
    return download(managed_dir(env), get=get), True


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "--into":
        print(__doc__.strip().splitlines()[-1].strip(), file=sys.stderr)
        return 2
    try:
        print(download(Path(argv[1])))
    except GlowUnavailable as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
