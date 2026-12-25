"""Dridh's own SearXNG: web search that works without setup (RESEARCH.md §16.3).

When a project lists no search provider, research uses a SearXNG that Dridh runs on this machine: reachable only from
127.0.0.1, with its own random secret, JSON answers on, and the engines that answered real queries when this release
was made (Brave, Yahoo, DuckDuckGo; Google, Qwant and Bing refused automated queries). It runs in Docker when Docker is
available (a pinned image), and otherwise natively from a pinned, checksum-verified source in its own Python
environment. ``install.sh`` prepares it; the first search starts it and it stops after ``IDLE_MINUTES`` unused.

Nothing here is a person's choice being made for them: a provider listed in dridh.yaml always wins, and
``research.search.dridh_searxng: false`` keeps a project to codebase research.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

VERSION = "2026.12.6-410179429"
IMAGE = f"docker.io/searxng/searxng:{VERSION}@sha256:649ac027b32c7175cd21f7dfb52d2aac208a4366d8fdb5df9861320b8c377581"
SOURCE_REVISION = "41017942909eb759cf3f0ed820d7b8001582ef0a"
SOURCE_URL = f"https://github.com/searxng/searxng/archive/{SOURCE_REVISION}.tar.gz"
SOURCE_SHA256 = "326f52e4cf86b60771c19d005a0e9b8ed921be3d62e472942259eb852edc86c3"
ENGINES = ("brave", "yahoo", "duckduckgo")  # the ones that answered automated queries; each is one independent source
CONTAINER = "dridh-searxng"
PROVIDER_NAME = "dridh-searxng"
MANAGED_URL = "dridh://searxng"  # a provider's base_url meaning "the SearXNG Dridh runs", resolved when it is used
IDLE_MINUTES = 30
START_TIMEOUT_SECONDS = 90.0

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _run(argv: list[str], timeout: float = 120.0) -> subprocess.CompletedProcess[str]:
    # Docker's folder is on PATH even when the app was launched without the shell's: docker-credential-desktop
    # (and other helpers) sit beside it and are needed during `docker pull`.
    from dridh.common.docker import docker_env

    return subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False, env=docker_env())  # noqa: S603


def home() -> Path:
    if os.environ.get("DRIDH_SEARXNG_HOME"):
        return Path(os.environ["DRIDH_SEARXNG_HOME"]).expanduser()
    data = os.environ.get("XDG_DATA_HOME")
    base = Path(data) if data and Path(data).is_absolute() else Path.home() / ".local" / "share"
    return base / "dridh" / "searxng"


def _state_file() -> Path:
    return home() / "state.json"


def _read_state() -> dict[str, Any]:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write_state(state: dict[str, Any]) -> None:
    home().mkdir(parents=True, exist_ok=True)
    _state_file().write_text(json.dumps(state, indent=2), encoding="utf-8")


# --- settings ------------------------------------------------------------------------------------------------------------

def settings_text(secret: str) -> str:
    """SearXNG's settings: its defaults, narrowed to ENGINES (two of which it ships switched off), JSON answers on, no
    public-instance features (rate limiter, image proxy), and short engine time-outs so one slow engine cannot stall."""
    engines = "".join(f"  - name: {name}\n    disabled: false\n" for name in ENGINES)
    return (
        "# Written by Dridh for its own SearXNG; Dridh rewrites it when it changes. Your own SearXNG is configured in\n"
        "# research.search.providers in a project's dridh.yaml instead.\n"
        "use_default_settings:\n"
        f"  engines:\n    keep_only: [{', '.join(ENGINES)}]\n"
        "general:\n  instance_name: dridh\n"
        f"server:\n  secret_key: \"{secret}\"\n  limiter: false\n  public_instance: false\n  image_proxy: false\n"
        "search:\n  formats: [html, json]\n  safe_search: 0\n"
        "outgoing:\n  request_timeout: 6.0\n  max_request_timeout: 10.0\n"
        f"engines:\n{engines}"
    )


def ensure_settings() -> Path:
    """The settings file, with a secret made once on this machine; readable by this user only."""
    path = home() / "settings.yml"
    secret = None
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("secret_key:"):
                secret = line.split(":", 1)[1].strip().strip('"')
    text = settings_text(secret or secrets.token_hex(32))
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    path.chmod(0o600)
    return path


# --- where it runs ------------------------------------------------------------------------------------------------------

DOCKER_CACHE_SECONDS = 60.0  # the panels read health every few seconds; Docker's answer is asked at most once a minute


def docker_usable(run: Runner = _run) -> bool:
    from dridh.common.docker import docker_binary

    binary = docker_binary()
    if binary is None:
        return False
    cache = home() / "docker-status.json"
    if run is _run:
        try:
            cached = json.loads(cache.read_text(encoding="utf-8"))
            # Asking starts Docker's own command and its helpers. "Not running" is asked again sooner: the person may just start it.
            if time.time() - float(cached["at"]) < (DOCKER_CACHE_SECONDS * 5 if cached["usable"] else DOCKER_CACHE_SECONDS):
                return bool(cached["usable"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
    try:
        usable = run([binary, "info", "--format", "{{.ServerVersion}}"], timeout=15).returncode == 0
    except (OSError, subprocess.SubprocessError):
        usable = False
    if run is _run:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps({"at": time.time(), "usable": usable}), encoding="utf-8")
        except OSError:
            pass
    return usable


def _image_present(run: Runner = _run) -> bool:
    try:
        return run(["docker", "image", "inspect", IMAGE], timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _native() -> dict[str, Path]:
    root = home() / "native"
    venv = root / f"venv-{SOURCE_REVISION[:12]}"  # one per pinned revision: an update never changes a running one
    return {"root": root, "src": root / f"searxng-{SOURCE_REVISION}", "venv": venv, "granian": venv / "bin" / "granian"}


def _running_native_pid() -> int | None:
    state = _read_state()
    if state.get("how") != "native" or not state.get("pid"):
        return None
    try:
        os.kill(int(state["pid"]), 0)
    except (OSError, ValueError):
        return None
    return int(state["pid"])


def _remove_older_native() -> None:
    """Earlier releases' native installs, once none of them is running (the next install tries again otherwise)."""
    if _running_native_pid() is not None:
        return
    paths = _native()
    for entry in paths["root"].iterdir() if paths["root"].is_dir() else ():
        if entry.is_dir() and entry not in (paths["src"], paths["venv"]) and entry.name.startswith(("searxng-", "venv")):
            shutil.rmtree(entry, ignore_errors=True)


def native_installed() -> bool:
    paths = _native()
    return (paths["src"] / "searx" / "webapp.py").is_file() and paths["granian"].is_file()


def _uv() -> str | None:
    found = shutil.which("uv")
    if found:
        return found
    for candidate in (Path.home() / ".local" / "bin" / "uv", Path.home() / ".cargo" / "bin" / "uv"):
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    return None


def status(run: Runner = _run) -> dict[str, Any]:
    """How Dridh's SearXNG would run here and whether it is ready: no network, no start."""
    docker = docker_usable(run)
    state = _read_state()
    how = "docker" if docker else "native" if native_installed() else None
    prepared = (docker and (state.get("image") == IMAGE or _image_present(run))) or (not docker and native_installed())
    if docker and prepared and state.get("image") != IMAGE:
        _write_state({**state, "image": IMAGE})  # asked once: Docker is not asked again on every health read
    url = state.get("url")
    return {"how": how, "docker": docker, "prepared": bool(prepared), "native_installed": native_installed(),
            "running": bool(url and _healthy(url)), "url": url, "home": str(home()), "image": IMAGE, "engines": list(ENGINES)}


def available(run: Runner = _run) -> tuple[bool, str]:
    """Whether a search can start it: Docker is running (the image is fetched if needed), or it is installed natively.
    DRIDH_SEARXNG=off turns it off for this process (the test suite, which must never search the web)."""
    if os.environ.get("DRIDH_SEARXNG", "").strip().lower() in ("off", "0", "false", "no"):
        return False, "Dridh's own SearXNG is turned off here (DRIDH_SEARXNG=off)"
    if docker_usable(run) or native_installed():
        return True, ""
    return False, ("Dridh's own SearXNG needs Docker running, or a native install: start Docker, or choose "
                   "“Prepare it without Docker” in /dridh-actions")  # no full stop: the callers end the sentence


# --- installing -----------------------------------------------------------------------------------------------------------

def install(*, native: bool = False, run: Runner = _run, fetch: Callable[[str], bytes] | None = None) -> dict[str, Any]:
    """Prepare it ahead of the first search: pull the pinned image (Docker), or install the pinned source natively."""
    ensure_settings()
    if not native and docker_usable(run):
        pulled = run(["docker", "pull", IMAGE], timeout=900)
        if pulled.returncode != 0:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Docker could not fetch the SearXNG image.",
                             details=((pulled.stderr or pulled.stdout).strip()[-300:],),
                             recovery="Check the network (or a registry mirror), then choose “Prepare it (with Docker)” in /dridh-actions again; "
                                      "“Prepare it without Docker” in /dridh-actions installs it without Docker.")
        _write_state({**_read_state(), "image": IMAGE})
        return {"how": "docker", "image": IMAGE, "detail": "The SearXNG image is ready; it starts with the first web search."}
    return install_native(run=run, fetch=fetch)


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - pinned https URL, checked by SHA-256 below
        return response.read(200_000_000)


def install_native(*, run: Runner = _run, fetch: Callable[[str], bytes] | None = None) -> dict[str, Any]:
    paths = _native()
    if native_installed():
        _remove_older_native()
        return {"how": "native", "detail": "SearXNG is installed natively; it starts with the first web search."}
    uv = _uv()
    if uv is None:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Installing SearXNG natively needs uv, which was not found.",
                         recovery="Install uv (install.sh does), or start Docker and choose “Prepare it (with Docker)” in /dridh-actions.")
    try:
        archive = (fetch or _download)(SOURCE_URL)
    except (urllib.error.URLError, OSError) as exc:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, f"SearXNG's source could not be downloaded ({type(exc).__name__}).",
                         recovery="Check the network, then choose “Prepare it without Docker” in /dridh-actions again.") from None
    if hashlib.sha256(archive).hexdigest() != SOURCE_SHA256:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "SearXNG's source did not match its pinned checksum; nothing was installed.",
                         recovery="Try again later; if it keeps failing, report it.")
    paths["root"].mkdir(parents=True, exist_ok=True)
    tarball = paths["root"] / "source.tar.gz"
    tarball.write_bytes(archive)
    shutil.rmtree(paths["src"], ignore_errors=True)
    with tarfile.open(tarball) as bundle:
        bundle.extractall(paths["root"], filter="data")
    tarball.unlink()
    for argv in ([uv, "venv", "--quiet", "--python", "3.13", str(paths["venv"])],
                 [uv, "pip", "install", "--quiet", "--python", str(paths["venv"] / "bin" / "python"),
                  "-r", str(paths["src"] / "requirements.txt"), "-r", str(paths["src"] / "requirements-server.txt")]):
        done = run(argv, timeout=900)
        if done.returncode != 0:
            raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "SearXNG's Python packages could not be installed.",
                             details=((done.stderr or done.stdout).strip()[-400:],),
                             recovery="Check the network, then choose “Prepare it without Docker” in /dridh-actions again.")
    _remove_older_native()
    return {"how": "native", "detail": "SearXNG is installed natively; it starts with the first web search."}


# --- running ---------------------------------------------------------------------------------------------------------------

def _healthy(url: str, timeout: float = 3.0) -> bool:
    try:
        with urllib.request.urlopen(f"{url}/healthz", timeout=timeout) as response:  # noqa: S310 - 127.0.0.1 only
            return response.status == 200
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _free_port(preferred: int | None) -> int:
    for port in ([preferred] if preferred else []) + [0]:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(("127.0.0.1", port))
            except OSError:
                continue
            return probe.getsockname()[1]
    raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "No free local port for SearXNG.")


def touch() -> None:
    """Mark it used now: the watcher stops it IDLE_MINUTES after the last use."""
    marker = home() / "last-used"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.touch()


def _start_docker(port: int, settings: Path, run: Runner) -> None:
    existing = run(["docker", "inspect", "--format", "{{.Config.Image}}", CONTAINER], timeout=30)
    if existing.returncode == 0:
        run(["docker", "rm", "-f", CONTAINER], timeout=60)  # a fresh one: the port or the pinned image may have changed
    if not _image_present(run):
        install(run=run)
    created = run(["docker", "create", "--name", CONTAINER, "--label", "dridh.searxng=1", "--memory", "512m",
                   "-p", f"127.0.0.1:{port}:8080", IMAGE], timeout=60)
    if created.returncode != 0:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Docker could not create Dridh's SearXNG container.",
                         details=((created.stderr or created.stdout).strip()[-300:],), recovery="Check that Docker is running.")
    # copied in, not mounted: this works with every Docker setup, including one running on another machine
    copied = run(["docker", "cp", str(settings), f"{CONTAINER}:/etc/searxng/settings.yml"], timeout=60)
    started = run(["docker", "start", CONTAINER], timeout=60) if copied.returncode == 0 else copied
    if started.returncode != 0:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Docker could not start Dridh's SearXNG.",
                         details=((started.stderr or started.stdout).strip()[-300:],), recovery="Check that Docker is running.")


def _start_native(port: int, settings: Path) -> int:
    paths = _native()
    env = {**os.environ, "PYTHONPATH": str(paths["src"]), "SEARXNG_SETTINGS_PATH": str(settings)}
    with (home() / "searxng.log").open("ab") as log:
        process = subprocess.Popen([str(paths["granian"]), "--interface", "wsgi", "--host", "127.0.0.1", "--port", str(port),  # noqa: S603
                                    "searx.webapp:app"], cwd=paths["src"], env=env, stdout=log, stderr=subprocess.STDOUT,
                                   stdin=subprocess.DEVNULL, start_new_session=True)
    return process.pid


def _runs(pid: object, words: str) -> bool:
    """Whether that process still runs and is the one meant: its number may belong to another program by now."""
    try:
        shown = subprocess.run(["ps", "-ww", "-o", "args=", "-p", str(int(str(pid)))], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, ValueError, subprocess.SubprocessError):
        return False
    return words in shown.stdout


def _stop_native(pid: object) -> bool:
    if not _runs(pid, "searx.webapp"):
        return False
    try:
        os.killpg(int(str(pid)), 15)
    except OSError:
        return False
    return True


def _start_watcher() -> None:
    pid_file = home() / "watcher.pid"
    with contextlib.suppress(OSError):
        if _runs(pid_file.read_text().strip(), "searxng watch"):
            return  # one watcher is enough
    process = subprocess.Popen([sys.executable, "-m", "dridh", "searxng", "watch"], stdin=subprocess.DEVNULL,  # noqa: S603
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    pid_file.write_text(str(process.pid))


def ensure_running(*, run: Runner = _run, timeout: float = START_TIMEOUT_SECONDS, watcher: bool = True) -> str:
    """Its address, starting it if needed (in Docker when available, else natively). Raises with what to do."""
    state = _read_state()
    url = state.get("url")
    if url and _healthy(url):
        touch()
        return url
    settings = ensure_settings()
    _stop_native(state.get("pid"))  # one that no longer answers: a second beside it would never be stopped
    port = _free_port(state.get("port"))
    if docker_usable(run):
        _start_docker(port, settings, run)
        how, pid = "docker", None
    elif native_installed():
        how, pid = "native", _start_native(port, settings)
    else:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Web search needs Dridh's SearXNG, which cannot start here.",
                         recovery=available(run)[1])
    url = f"http://127.0.0.1:{port}"
    _write_state({"how": how, "port": port, "url": url, "pid": pid, "version": VERSION,
                  **({"image": IMAGE} if how == "docker" else {})})
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _healthy(url, timeout=2.0):
            touch()
            if watcher:
                _start_watcher()
            return url
        time.sleep(1.0)
    if watcher:  # it may only be slow: the watcher stops it when no search uses it
        touch()
        _start_watcher()
    raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, f"Dridh's SearXNG did not answer within {timeout:g} seconds.",
                     recovery=("Look at `docker logs dridh-searxng`" if how == "docker" else f"Look at {home() / 'searxng.log'}")
                     + ", then try again; stopping it in /dridh-actions and a new search start it afresh.")


def stop(run: Runner = _run) -> dict[str, Any]:
    state = _read_state()
    stopped = False
    if state.get("how") == "docker" or docker_usable(run):
        stopped = run(["docker", "rm", "-f", CONTAINER], timeout=60).returncode == 0 or stopped
    stopped = _stop_native(state.get("pid")) or stopped
    _write_state({k: v for k, v in state.items() if k in ("port", "version", "image")})
    return {"stopped": stopped}


def watch(*, idle_minutes: float = IDLE_MINUTES, poll_seconds: float = 60.0) -> None:
    """Run by the watcher process: stop SearXNG once it has not been used for idle_minutes, then exit."""
    marker = home() / "last-used"
    while True:
        time.sleep(poll_seconds)
        state = _read_state()
        if not state.get("url"):
            break  # stopped by someone else
        try:
            idle = time.time() - marker.stat().st_mtime
        except OSError:
            idle = idle_minutes * 60
        if idle >= idle_minutes * 60:
            stop()
            break
    (home() / "watcher.pid").unlink(missing_ok=True)


# --- as a search provider --------------------------------------------------------------------------------------------------

def provider() -> Any:
    from dridh.config.dridh_yaml import ResearchSearchProviderConfig

    return ResearchSearchProviderConfig(name=PROVIDER_NAME, kind="searxng", base_url=MANAGED_URL)


def is_managed(candidate: Any) -> bool:
    return getattr(candidate, "kind", None) == "searxng" and getattr(candidate, "base_url", None) == MANAGED_URL


def resolve(candidate: Any, run: Runner = _run) -> Any:
    """A provider ready to receive a query: Dridh's own SearXNG gets its running address; any other is unchanged."""
    if not is_managed(candidate):
        return candidate
    return candidate.model_copy(update={"base_url": ensure_running(run=run)})


# --- the first health check -----------------------------------------------------------------------------------------------

FIRST_RUN_FILE = "web-search-first-run.json"


def first_run(workspace: Any, *, again: bool = False, run: Runner = _run) -> dict[str, Any]:
    """At the first health check: make sure web search really works for this project. Dridh's own SearXNG is started and
    asked one real query (nothing about the project); a listed provider is asked the same. Returns ``status``: ``ready``
    (results came back), ``failed`` (with what to do), ``off`` (no web search, and why), or ``checked`` (done before)."""
    from dridh.research import search
    from dridh.research.sessions import search_providers

    record = workspace.root / "state" / FIRST_RUN_FILE
    if record.is_file() and not again:
        try:
            return {**json.loads(record.read_text(encoding="utf-8")), "status": "checked"}
        except (OSError, ValueError):
            pass
    providers, why = search_providers(workspace)
    if not providers:
        return {"status": "off", "detail": f"Web search is off: {why}.", "fix": why}
    chosen = providers[0]
    managed = is_managed(chosen)
    try:
        ready = resolve(chosen, run=run)
    except DridhError as exc:
        return {"status": "failed", "detail": exc.message, "fix": exc.recovery or "", "managed": managed}
    result = search.probe(ready, timeout=20.0)
    outcome = {"status": "ready" if result["ok"] else "failed", "managed": managed, "detail": result["detail"],
               "fix": result.get("fix", ""), "engines": result.get("engines", {})}
    if result["ok"]:
        if managed:
            outcome["detail"] = f"Web search works: Dridh's own SearXNG ({_read_state().get('how')}) {result['detail'].split(' ', 1)[1]}"
        record.write_text(json.dumps({k: v for k, v in outcome.items() if k != "status"}), encoding="utf-8")
    return outcome
