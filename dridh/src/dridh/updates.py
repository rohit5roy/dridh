"""Dridh keeps itself up to date.

Once a day, when OpenCode starts with Dridh (the plugin runs ``dridh update --auto`` in the background), Dridh reads the
newest stable release's ``release.json``: its version, the state database version it opens and the bridge protocol it
speaks. Then:

* **safe** (same database version and bridge protocol as this install): it is installed without asking, by that
  release's own ``install.sh``, the same path a person takes by running the install command again;
* **breaking** (another database version or bridge protocol, or a release that does not say): it is not installed.
  The person is told once (``dridh health`` and the panels) and installs it when ready with ``dridh update``.

It never installs while Dridh work is running on this computer (any other process of this Dridh install), never a
release candidate, never over a checkout or development install, and not at all when automatic updates are off
(``dridh update off``, ``DRIDH_NO_AUTO_UPDATE=1``, or ``CI`` set). The version it replaced is remembered:
``dridh update rollback`` puts it back and holds the newer one back from automatic updates.

Only release metadata and the release's own files are fetched from GitHub; nothing about the person or their projects
is sent. Offline, nothing happens.
"""
from __future__ import annotations

import contextlib
import json
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import dridh

REPO = "rohit5roy/dridh"
MANIFEST = "release.json"
CHECK_EVERY_SECONDS = 24 * 3600
BUSY_RETRIES = 10
BUSY_WAIT_SECONDS = 30.0
# An update a person waits for: OpenCode's panels ask Dridh something every few seconds, and such a check ends within
# a second or two. Only what is still running after this long is work.
QUICK_RETRIES = 40
QUICK_WAIT_SECONDS = 0.5
FETCH_TIMEOUT_SECONDS = 10.0
INSTALL_TIMEOUT_SECONDS = 1800

SAFE, BREAKING, UNKNOWN = "safe", "breaking", "unknown"

_VERSION = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:rc(\d+))?$")


def parse_version(text: str) -> tuple[int, int, int, int, int]:
    """``0.13.0rc2`` < ``0.13.0``: a release candidate sorts before its final release."""
    found = _VERSION.match(text.strip())
    if not found:
        raise ValueError(f"not a Dridh version: {text!r}")
    major, minor, patch, rc = found.groups()
    return int(major), int(minor), int(patch), 0 if rc else 1, int(rc or 0)


def is_stable(text: str) -> bool:
    return bool(_VERSION.match(text.strip())) and "rc" not in text


def newer(candidate: str, current: str) -> bool:
    try:
        return parse_version(candidate) > parse_version(current)
    except ValueError:
        return False


def release_url(tag: str, name: str) -> str:
    """``latest`` follows GitHub's latest release, which is never a release candidate."""
    if tag == "latest":
        return f"https://github.com/{REPO}/releases/latest/download/{name}"
    return f"https://github.com/{REPO}/releases/download/{tag}/{name}"


def http_get(url: str, timeout: float = FETCH_TIMEOUT_SECONDS) -> bytes | None:
    """The body, or None when the file is missing or GitHub cannot be reached (offline: nothing happens)."""
    request = urllib.request.Request(url, headers={"User-Agent": "dridh-updater"})  # no personal or project data
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - fixed https GitHub URLs
            return response.read()
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def latest_version(timeout: float = FETCH_TIMEOUT_SECONDS) -> str | None:
    """The newest stable release's version, from where GitHub's latest-release link leads (None when offline)."""
    request = urllib.request.Request(f"https://github.com/{REPO}/releases/latest", headers={"User-Agent": "dridh-updater"}, method="HEAD")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - a fixed https GitHub URL
            found = re.search(r"/releases/tag/v([^/?#]+)$", response.geturl())
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None
    return found.group(1) if found else None


def this_release() -> dict[str, Any]:
    """What this install would publish in its own release.json."""
    from dridh.state.migrations import MIN_MIGRATABLE_SCHEMA
    from dridh.state.store import STATE_SCHEMA_VERSION

    return {"version": dridh.__version__, "schema_version": STATE_SCHEMA_VERSION, "bridge_protocol": dridh.BRIDGE_PROTOCOL_VERSION,
            "min_migratable_schema": MIN_MIGRATABLE_SCHEMA, "migrations": "automatic"}


MIGRATION_MODES = ("automatic", "manual")


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def compatibility(manifest: dict[str, Any] | None) -> tuple[str, str]:
    """Whether a release can replace this install without stranding the person's projects (RESEARCH.md §2.2).

    ``version``, ``schema_version`` and ``bridge_protocol`` are required. ``min_migratable_schema`` and ``migrations``
    are optional together: a release has both (it upgrades older project databases itself) or neither (a legacy
    release, judged by the exact-match rule). Anything incomplete, invalid or a downgrade waits for the person."""
    if not manifest or set(manifest) <= {"version"}:
        return UNKNOWN, "it does not say which projects it can open"
    schema, bridge = manifest.get("schema_version"), manifest.get("bridge_protocol")
    if not isinstance(manifest.get("version"), str) or not _integer(schema) or not _integer(bridge) or schema < 1:
        return UNKNOWN, "its release description is incomplete or invalid"
    here = this_release()
    if here["schema_version"] > schema:
        return BREAKING, (f"it is older than the project database version this Dridh writes "
                          f"({here['schema_version']} → {schema}), and Dridh never downgrades a project")
    has_min, has_mode = "min_migratable_schema" in manifest, "migrations" in manifest
    if not has_min and not has_mode:  # a legacy release: exact match only
        if schema != here["schema_version"]:
            return BREAKING, (f"it cannot open projects made with Dridh {here['version']} "
                              f"(project database version {here['schema_version']} → {schema})")
    else:
        low, mode = manifest.get("min_migratable_schema"), manifest.get("migrations")
        if not (has_min and has_mode) or not _integer(low) or low > schema or mode not in MIGRATION_MODES:
            return UNKNOWN, "its upgrade description (min_migratable_schema and migrations) is incomplete or invalid"
        if not low <= here["schema_version"] <= schema:
            return BREAKING, (f"it cannot upgrade projects made with Dridh {here['version']} "
                              f"(project database version {here['schema_version']}; it upgrades {low}..{schema})")
        if mode != "automatic":
            return BREAKING, "its project upgrade needs your go-ahead"
    if bridge != here["bridge_protocol"]:
        return BREAKING, f"its OpenCode plugin speaks another bridge protocol ({here['bridge_protocol']} → {bridge})"
    if schema != here["schema_version"]:
        return SAFE, (f"it upgrades your projects' database ({here['schema_version']} → {schema}) the first time it "
                      "opens each one, after a verified backup")
    return SAFE, "it opens the same projects"


# ------------------------------------------------------------------------------------------------------- state


def config_dir() -> Path:
    from dridh.install.installer import resolve_layout

    return resolve_layout().config_dir


def state_path(base: Path | None = None) -> Path:
    return (base or config_dir()) / "dridh" / "update.json"


def load_state(base: Path | None = None) -> dict[str, Any]:
    try:
        data = json.loads(state_path(base).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state: dict[str, Any], base: Path | None = None) -> None:
    path = state_path(base)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(state, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def _now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def _age_seconds(stamp: str | None, now: float) -> float:
    if not stamp:
        return float("inf")
    try:
        return now - datetime.fromisoformat(stamp).timestamp()
    except ValueError:
        return float("inf")


# ------------------------------------------------------------------------------------------------ environment


def auto_disabled(state: dict[str, Any], environ: dict[str, str] | None = None) -> str | None:
    """Why automatic updates are off, or None when they are on."""
    env = os.environ if environ is None else environ
    if state.get("auto") is False:
        return "automatic updates are off (/dridh-actions turns them back on)"
    if env.get("DRIDH_NO_AUTO_UPDATE", "").strip() not in ("", "0", "false", "no"):
        return "DRIDH_NO_AUTO_UPDATE is set"
    if env.get("CI", "").strip() not in ("", "0", "false"):
        return "running in CI"
    return None


def release_install(prefix: str | None = None, package: Path | None = None) -> str | None:
    """None when this is a released install that may update itself; otherwise why not.

    ``install.sh`` installs Dridh as a uv tool (its environment holds uv-receipt.toml). A checkout's editable or
    development install is left alone."""
    root = Path(prefix or sys.prefix)
    package_dir = (package or Path(dridh.__file__)).resolve()
    if not (root / "uv-receipt.toml").is_file():
        return "Dridh was not installed by the install command (no uv tool environment)"
    if root.resolve() not in package_dir.parents:
        return "this is a development install of Dridh"
    return None


@contextlib.contextmanager
def exclusive(base: Path) -> Iterator[bool]:
    """One updater at a time on this computer (several OpenCode windows start together)."""
    lock_path = base / "dridh" / "update.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as handle:
        try:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (ImportError, OSError):
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _ps() -> str:
    try:
        return subprocess.run(["ps", "-Ao", "pid=,ppid=,args="], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def busy(ps_output: str | None = None, prefix: str | None = None, pid: int | None = None) -> list[str]:
    """Other processes of this Dridh install that are running now (a run, an agent turn, a bridge call): never update
    under them. This process, its parents and other updaters do not count."""
    own = pid or os.getpid()
    root = str(Path(prefix or sys.prefix))
    rows: dict[int, tuple[int, str]] = {}
    for line in (_ps() if ps_output is None else ps_output).splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) == 3 and parts[0].isdigit() and parts[1].isdigit():
            rows[int(parts[0])] = (int(parts[1]), parts[2])
    ancestors, current = set(), own
    while current in rows and current not in ancestors:
        ancestors.add(current)
        current = rows[current][0]
    ancestors.add(own)
    found = []
    for process, (_parent, args) in rows.items():
        if process in ancestors or root not in args:
            continue
        # the plugin's helper only answers short questions, and hands them back once Dridh's files are new (common/bridge.py)
        if re.search(r"\bdridh\s+(update|bridge\s+--serve)\b", args):
            continue
        found.append(args[:160])
    return found


# -------------------------------------------------------------------------------------------------- installing


def prepare_searxng(prefix: str) -> bool:
    """After an update: prepare the new release's pinned SearXNG in the background (the image, or the native install),
    so the first web search does not wait for it. Only where Dridh's SearXNG was set up before (``install.sh
    --no-searxng`` is respected), with the newly installed dridh, whose pins are the new ones. Never fails the update."""
    import shutil

    from dridh.research import searxng_local

    if not (searxng_local.home() / "settings.yml").is_file():
        return False
    binary = Path(prefix) / "bin" / "dridh"
    found = str(binary) if binary.is_file() else shutil.which("dridh")
    if not found:
        return False
    try:
        with (searxng_local.home() / "after-update.log").open("ab") as log:
            subprocess.Popen([found, "searxng", "install"], stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,  # noqa: S603
                             start_new_session=True)
    except OSError:
        return False
    return True


class Progress(Protocol):
    """Someone watching the update."""

    def step(self, text: str) -> None: ...
    def tick(self, detail: str = "") -> None: ...


def _step(runtime: Runtime, text: str) -> None:
    if runtime.progress is not None:
        runtime.progress.step(text)


_QUIET = ("prerequisites", "nothing extra to install", "note:", "done.")  # said by install.sh for a first installation


def _follow(args: list[str], progress: Progress, *, timeout: float, cwd: str) -> subprocess.CompletedProcess[str]:
    """Run install.sh and pass on each step as it says it, with a tick every second so a long download is seen to be alive."""
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd)  # noqa: S603
    assert process.stdout is not None
    lines: queue.Queue[str | None] = queue.Queue()

    def read() -> None:
        for raw in process.stdout or ():
            lines.put(raw.decode("utf-8", errors="replace"))
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    said: list[str] = []
    ends = time.monotonic() + timeout
    try:
        while True:
            try:
                text = lines.get(timeout=1.0)
            except queue.Empty:
                if time.monotonic() > ends:
                    raise subprocess.TimeoutExpired(args, timeout) from None
                progress.tick()
                continue
            if text is None:
                return subprocess.CompletedProcess(args, process.wait(timeout=30), "".join(said), "")
            said.append(text)
            line = text.strip()
            if line.startswith("==> "):
                step = line[4:].strip()
                if not step.startswith(_QUIET):
                    progress.step(step[:1].upper() + step[1:])
            elif line.startswith("Downloading "):  # uv, one per package
                progress.tick(line)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


@dataclass
class Runtime:
    """What the updater touches outside itself; tests replace these."""

    fetch: Callable[[str], bytes | None] = http_get
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
    processes: Callable[[], list[str]] = busy
    sleep: Callable[[float], None] = time.sleep
    clock: Callable[[], float] = time.time
    installed: Callable[[], str | None] = release_install
    latest: Callable[[], str | None] = latest_version
    prefix: str = field(default_factory=lambda: sys.prefix)
    prepare: Callable[[str], bool] = prepare_searxng  # after a successful update, in the background
    progress: Progress | None = None  # who is told each step while a person waits; None: nobody


def fetch_manifest(tag: str, runtime: Runtime) -> dict[str, Any] | None:
    """The release's release.json; for a release published before it existed, only its version (whose compatibility
    is then unknown, so it waits for the person). None when GitHub cannot be reached."""
    raw = runtime.fetch(release_url(tag, MANIFEST))
    if raw is None:
        version = runtime.latest() if tag == "latest" else tag.removeprefix("v")
        return {"version": version} if version else None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) and isinstance(data.get("version"), str) else None


def _has_embeddings(runtime: Runtime) -> bool:
    python = Path(runtime.prefix) / "bin" / "python"
    result = runtime.run([str(python), "-c", "import importlib.util,sys; sys.exit(0 if importlib.util.find_spec('fastembed') else 1)"],
                         capture_output=True, text=True, timeout=60, check=False)
    return result.returncode == 0


def install_release(version: str, base: Path, runtime: Runtime) -> dict[str, Any]:
    """Run that release's own install.sh, exactly as a person re-running the install command would, then check the
    dridh command reports the new version. The output goes to <config>/dridh/update.log."""
    tag = f"v{version}"
    script = runtime.fetch(release_url(tag, "install.sh"))
    if not script:
        return {"ok": False, "error": f"could not download install.sh for {tag}"}
    log = base / "dridh" / "update.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="dridh-update-") as work:
        path = Path(work) / "install.sh"
        path.write_bytes(script)
        # No --no-glow: install.sh installs its prerequisites, glow among them (a no-op once present), before it replaces
        # Dridh, so a glow that cannot be installed stops the update before anything changes. dridh install needs it.
        args = ["bash", str(path), "--release", tag, "--config-dir", str(base)]
        if not _has_embeddings(runtime):
            args.append("--no-embeddings")
        if b"--no-searxng" in script:  # SearXNG is prepared after the update, in the background; an older script lacks the flag
            args.append("--no-searxng")
        try:
            if runtime.progress is not None:
                result = _follow(args, runtime.progress, timeout=INSTALL_TIMEOUT_SECONDS, cwd=work)
            else:
                result = runtime.run(args, capture_output=True, text=True, timeout=INSTALL_TIMEOUT_SECONDS, check=False,
                                     stdin=subprocess.DEVNULL, cwd=work)
        except (OSError, subprocess.SubprocessError) as exc:
            log.write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            return {"ok": False, "error": f"install.sh could not run ({type(exc).__name__})"}
        log.write_text(f"$ {' '.join(args)}\n{result.stdout}{result.stderr}\nexit {result.returncode}\n", encoding="utf-8")
    _step(runtime, "Checking the new version")
    command = Path(runtime.prefix) / "bin" / "dridh"
    check = runtime.run([str(command), "--version"], capture_output=True, text=True, timeout=60, check=False)
    first = (check.stdout or "").splitlines()[:1]
    if check.returncode == 0 and first and first[0].strip() == f"dridh {version}":
        # The command alone is half an update: the plugin and agents in OpenCode's configuration must be that version too
        # (install.sh can stop after replacing the command, before `dridh install` has run).
        from dridh.common.errors import DridhError
        from dridh.install.installer import _load_manifest, resolve_layout

        try:
            configured = (_load_manifest(resolve_layout(base)) or {}).get("dridh_version")
        except DridhError:  # an unreadable manifest is not a finished update
            configured = None
        if configured == version:
            return {"ok": True, "log": str(log)}
        return {"ok": False, "log": str(log),
                "error": f"dridh {version} is installed but OpenCode's configuration is still at {configured or 'no version'} "
                         f"(install.sh exited {result.returncode}; see {log}). Run `dridh upgrade` to finish."}
    return {"ok": False, "error": f"install.sh exited {result.returncode}; dridh does not report {version} (see {log})", "log": str(log)}


def _record(state: dict[str, Any], base: Path, **values: Any) -> dict[str, Any]:
    state.update(values)
    save_state(state, base)
    return state


def _named(process: str) -> str:
    """A process as a person recognises it: from the word dridh on, without the paths."""
    words = process.split()
    at = next((i for i, word in enumerate(words) if Path(word).name == "dridh"), None)
    return " ".join(["dridh", *words[at + 1:]])[:80] if at is not None else process[:80]


def _wait_until_idle(runtime: Runtime, retries: int, seconds: float = BUSY_WAIT_SECONDS) -> list[str]:
    for attempt in range(retries + 1):
        running = runtime.processes()
        if not running:
            return []
        if attempt < retries:
            runtime.sleep(seconds)
    return running


def auto(base: Path | None = None, runtime: Runtime | None = None, *, environ: dict[str, str] | None = None,
         retries: int = BUSY_RETRIES) -> dict[str, Any]:
    """The background check: at most once a day, installs a safe newer stable release; otherwise only records."""
    runtime = runtime or Runtime()
    base = base or config_dir()
    state = load_state(base)
    current = dridh.__version__
    off = auto_disabled(state, environ)
    if off:
        return {"action": "off", "reason": off, "version": current}
    if rollback_intent_path(base).exists():
        return {"action": "rollback_in_progress", "version": current,
                "reason": "a rollback is in progress; finish it: roll back from /dridh-actions (Dridh updates)"}
    not_release = runtime.installed()
    if not_release:
        return {"action": "skipped", "reason": not_release, "version": current}
    if not (base / "dridh" / "install-manifest.json").is_file():
        return {"action": "skipped", "reason": f"Dridh is not installed in {base}", "version": current}
    if _age_seconds(state.get("last_check"), runtime.clock()) < CHECK_EVERY_SECONDS:
        return {"action": "skipped", "reason": "checked within the last day", "version": current}
    with exclusive(base) as mine:
        if not mine:
            return {"action": "skipped", "reason": "another update check is running", "version": current}
        manifest = fetch_manifest("latest", runtime)
        if manifest is None:
            return {"action": "offline", "reason": "GitHub could not be reached; trying again next time", "version": current}
        latest = manifest["version"]
        if not is_stable(latest) or not newer(latest, current):
            _record(state, base, last_check=_now(), latest=latest, pending=None)
            return {"action": "up_to_date", "version": current, "latest": latest}
        if state.get("held_back") == latest:
            _record(state, base, last_check=_now(), latest=latest)
            return {"action": "held_back", "version": current, "latest": latest,
                    "reason": f"{latest} was rolled back; it is not installed again automatically"}
        verdict, why = compatibility(manifest)
        if verdict != SAFE:
            _record(state, base, last_check=_now(), latest=latest, pending={"version": latest, "reason": why})
            return {"action": "waiting_for_you", "version": current, "latest": latest, "reason": why}
        running = _wait_until_idle(runtime, retries)
        if running:  # not recorded as checked: the next OpenCode start tries again
            return {"action": "busy", "version": current, "latest": latest, "reason": "Dridh work is running", "running": running}
        outcome = install_release(latest, base, runtime)
        if not outcome["ok"]:
            _record(state, base, last_check=_now(), latest=latest, last_error={"version": latest, "error": outcome["error"], "at": _now()})
            return {"action": "failed", "version": current, "latest": latest, "reason": outcome["error"]}
        _record(state, base, last_check=_now(), latest=latest, previous=current, current=latest, updated_at=_now(),
                pending=None, last_error=None)
        return {"action": "updated", "from": current, "version": latest, "searxng_preparing": runtime.prepare(runtime.prefix)}


def update_now(base: Path | None = None, runtime: Runtime | None = None, *,
               confirm: Callable[[str], bool] = lambda _question: False) -> dict[str, Any]:
    """`dridh update`: check now and install the newest stable release; a breaking one only after ``confirm``."""
    runtime = runtime or Runtime()
    base = base or config_dir()
    state = load_state(base)
    current = dridh.__version__
    not_release = runtime.installed()
    if not_release:
        return {"ok": False, "action": "skipped", "version": current,
                "reason": f"{not_release}; update it the way it was installed (for a checkout: ./install.sh)"}
    if rollback_intent_path(base).exists():
        return {"ok": False, "action": "refused", "version": current,
                "reason": "a rollback is in progress; finish it: roll back from /dridh-actions (Dridh updates)"}
    with exclusive(base) as mine:
        if not mine:
            return {"ok": False, "action": "skipped", "version": current, "reason": "another update is running"}
        _step(runtime, "Checking for a newer release")
        manifest = fetch_manifest("latest", runtime)
        if manifest is None:
            return {"ok": False, "action": "offline", "version": current, "reason": "GitHub could not be reached"}
        latest = manifest["version"]
        if not newer(latest, current):
            _record(state, base, last_check=_now(), latest=latest, pending=None)
            return {"ok": True, "action": "up_to_date", "version": current, "latest": latest}
        verdict, why = compatibility(manifest)
        if verdict != SAFE and not confirm(f"Dridh {latest} {why}. Finish or back up your current work first. Install it now?"):
            _record(state, base, last_check=_now(), latest=latest, pending={"version": latest, "reason": why})
            return {"ok": False, "action": "waiting_for_you", "version": current, "latest": latest, "reason": why}
        running = runtime.processes()
        if running:
            _step(runtime, "Waiting for Dridh to be idle")
            running = _wait_until_idle(runtime, QUICK_RETRIES, QUICK_WAIT_SECONDS)
        if running:
            return {"ok": False, "action": "busy", "version": current, "latest": latest,
                    "reason": f"Dridh work is running ({_named(running[0])}); try again when it finishes", "running": running}
        _step(runtime, f"Getting Dridh {latest} (you have {current})")
        outcome = install_release(latest, base, runtime)
        if not outcome["ok"]:
            _record(state, base, last_error={"version": latest, "error": outcome["error"], "at": _now()})
            return {"ok": False, "action": "failed", "version": current, "latest": latest, "reason": outcome["error"]}
        _record(state, base, last_check=_now(), latest=latest, previous=current, current=latest, updated_at=_now(),
                pending=None, last_error=None, held_back=None)
        return {"ok": True, "action": "updated", "from": current, "version": latest,
                "searxng_preparing": runtime.prepare(runtime.prefix)}


# ------------------------------------------------------------------------------------- migrated projects


ROLLBACK_INTENT = "rollback-intent.json"
ROLLBACK_LOCK_TIMEOUT_SECONDS = 5.0


@contextlib.contextmanager
def _state_lock(base: Path) -> Iterator[None]:
    """Serialise read-modify-write of update.json between processes (a migrating project and the updater)."""
    path = base / "dridh" / "update-state.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as handle:
        try:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX)
        except ImportError:  # pragma: no cover
            pass
        yield


def record_migration(entry: dict[str, Any], base: Path | None = None) -> None:
    """Remember a project this Dridh version upgraded, with its post-migration snapshot and backup (§2.3)."""
    base = base or config_dir()
    with _state_lock(base):
        state = load_state(base)
        migrated = state.setdefault("migrated", {})
        entries = [e for e in migrated.get(entry["dridh_version"], []) if e.get("workspace_dir") != entry["workspace_dir"]]
        migrated[entry["dridh_version"]] = [*entries, entry]
        save_state(state, base)


def rollback_intent_path(base: Path) -> Path:
    return base / "dridh" / ROLLBACK_INTENT


def _read_rollback_intent(base: Path) -> dict[str, Any] | None:
    path = rollback_intent_path(base)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if not isinstance(data, dict) or not isinstance(data.get("projects"), list):
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.STATE_CORRUPT, "The rollback record is unreadable.", details=(str(path),),
                         recovery="Keep the file. Restore each project from its pre-migration backup with `dridh restore`.")
    return data


def _write_rollback_intent(base: Path, intent: dict[str, Any]) -> None:
    from dridh.state.migrations import _atomic_write_json

    rollback_intent_path(base).parent.mkdir(parents=True, exist_ok=True)
    _atomic_write_json(rollback_intent_path(base), intent)


def refuse_if_rollback_pending(workspace_dir: Path, base: Path | None = None) -> None:
    """Every entry point refuses a project named by an unfinished rollback (§2.3)."""
    try:
        base = base or config_dir()
        intent = _read_rollback_intent(base)
    except Exception:  # an unreadable updater configuration must not stop a project from opening on its own
        return
    if intent is None:
        return
    resolved = str(Path(workspace_dir).resolve())
    if any(str(Path(p["workspace_dir"]).resolve()) == resolved for p in intent["projects"]):
        from dridh.common.errors import DridhError, ErrorCode

        raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "A rollback is in progress for this project.",
                         details=(str(Path(workspace_dir).parent.parent),),
                         recovery="Finish it: roll back from /dridh-actions (Dridh updates). Nothing was changed.")


def _preflight(project: dict[str, Any]) -> dict[str, Any]:
    """Phase 1 for one project: what changed since its upgrade, whether its backup verifies, whether there is room."""
    import shutil

    from dridh.common.errors import DridhError
    from dridh.state.backup import verify_backup
    from dridh.state.migrations import state_manifest

    workspace_dir = Path(project["workspace_dir"])
    db = workspace_dir / "state" / "dridh.sqlite"
    result: dict[str, Any] = {"project": project["project"], "changed": [], "backup_ok": False, "room": False}
    if not db.is_file():
        result["changed"] = ["the project's database is missing"]
        return result
    current = state_manifest(db)
    recorded = project["manifest"]
    if current["database"] != recorded["database"]:
        result["changed"].append("the database")
    for name in sorted(set(current["files"]) | set(recorded["files"])):
        if current["files"].get(name) != recorded["files"].get(name):
            state = "appeared" if name not in recorded["files"] else "disappeared" if name not in current["files"] else "changed"
            result["changed"].append(f"state/{name} {state}")
    try:
        verified = verify_backup(Path(project["backup"]), expected_schema=int(project["from"]))
        result["backup_ok"] = verified["sha256"] == project["backup_sha256"]
        if not result["backup_ok"]:
            result["backup_error"] = "the backup archive is not the one recorded"
    except DridhError as exc:
        result["backup_error"] = exc.message
    size = Path(project["backup"]).stat().st_size if Path(project["backup"]).exists() else 0
    result["room"] = shutil.disk_usage(workspace_dir).free > size * 4 + (16 << 20)
    return result


def _extract_state(project: dict[str, Any], target: Path) -> None:
    """Extract only ``.opencode/dridh/state/`` (and the snapshot as ``state/dridh.sqlite``) from the backup into
    ``target``, then verify it against the backup's recorded hashes. Nothing outside ``state/`` is ever installed."""
    import hashlib
    import shutil
    import zipfile

    from dridh.common.errors import DridhError, ErrorCode
    from dridh.state.backup import _validated_members, integrity_check

    prefix = (".opencode", "dridh", "state")
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    with zipfile.ZipFile(project["backup"], "r") as bundle:
        recorded = json.loads(bundle.read("backup.json"))["files"]
        for info, member in _validated_members(bundle):
            if info.is_dir():
                continue
            if member.as_posix() == "state.sqlite":
                destination = target / "dridh.sqlite"
            elif member.parts[:3] == prefix and len(member.parts) > 3:
                destination = target.joinpath(*member.parts[3:])
            else:
                continue  # never installed: rollback restores state/ only
            destination.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info, "r") as source, destination.open("xb") as output:
                shutil.copyfileobj(source, output)
            if hashlib.sha256(destination.read_bytes()).hexdigest() != recorded[member.as_posix()]:
                raise DridhError(ErrorCode.STATE_CORRUPT, "A restored file does not match its backup.",
                                 details=(member.as_posix(),))
    verdict = integrity_check(target / "dridh.sqlite", full=True)
    if not verdict["ok"] or verdict["schema_version"] != int(project["from"]):
        raise DridhError(ErrorCode.STATE_CORRUPT, "The restored database failed its checks.", details=(project["project"],))


def _restore_project(base: Path, intent: dict[str, Any], index: int) -> None:
    """Phase 2 for one project, each sub-step recorded before the next starts, resumable after a crash."""
    project = intent["projects"][index]
    workspace_dir = Path(project["workspace_dir"])
    state_dir = workspace_dir / "state"
    extracted = workspace_dir / f".state-restore-{intent['id']}"
    aside = workspace_dir / project["aside_name"]

    def mark(step: str) -> None:
        project["step"] = step
        _write_rollback_intent(base, intent)

    step = project.get("step")
    if step is None:  # 2a: extract the backup beside state/ and verify it
        _extract_state(project, extracted)
        mark(step := "extracted")
    if step == "extracted":  # 2b: move state/ aside (resume: verify the extraction again by redoing it)
        if not aside.exists():
            _extract_state(project, extracted)
            os.replace(state_dir, aside)
        mark(step := "moved_aside")
    if step == "moved_aside":  # 2c: the verified extraction becomes state/
        if not state_dir.exists():
            if not extracted.exists():
                _extract_state(project, extracted)
            os.replace(extracted, state_dir)
        mark(step := "restored")
    if step == "restored":  # 2d: verify state/ against the backup, then the project is done
        from dridh.common.errors import DridhError, ErrorCode
        from dridh.state.backup import integrity_check

        verdict = integrity_check(state_dir / "dridh.sqlite", full=True)
        if not verdict["ok"] or verdict["schema_version"] != int(project["from"]):
            raise DridhError(ErrorCode.STATE_CORRUPT, "The restored project failed its checks.", details=(project["project"],))
        mark("done")


def _lock_all(projects: list[dict[str, Any]]) -> list[Any]:
    """Take every project's workspace lock exclusively, in canonical-path order; on any failure release and raise."""
    from dridh.workspace.lock import WorkspaceLock

    held: list[Any] = []
    try:
        for project in sorted(projects, key=lambda p: str(Path(p["workspace_dir"]).resolve())):
            if Path(project["workspace_dir"]).is_dir():
                held.append(WorkspaceLock(Path(project["workspace_dir"]), "exclusive", timeout=ROLLBACK_LOCK_TIMEOUT_SECONDS))
    except BaseException:
        for lock in held:
            lock.release()
        raise
    return held


def rollback(base: Path | None = None, runtime: Runtime | None = None, *, discard_changes: bool = False,
             confirm: Callable[[str, str], None] | None = None) -> dict[str, Any]:
    """Put back the version the last update replaced, and hold the newer one back from automatic updates.

    Projects that version upgraded are restored to their pre-migration state as one unit (RESEARCH.md §2.3): every
    project's lock is held through preflight, restore and the reinstall; nothing is touched unless every project is
    unchanged since its upgrade (or ``discard_changes`` after a confirmation) and every backup verifies; an
    interrupted rollback resumes from its record."""
    from dridh.common.errors import DridhError
    from dridh.workspace.lock import rollback_marker

    runtime = runtime or Runtime()
    base = base or config_dir()
    state = load_state(base)
    current = dridh.__version__
    intent = _read_rollback_intent(base)
    previous = intent["previous"] if intent else state.get("previous")
    if not previous:
        return {"ok": False, "action": "nothing_to_undo", "version": current, "reason": "no earlier update is recorded"}
    not_release = runtime.installed()
    if not_release:
        return {"ok": False, "action": "skipped", "version": current, "reason": not_release}
    with exclusive(base) as mine:
        if not mine:
            return {"ok": False, "action": "skipped", "version": current, "reason": "an update is running"}
        running = runtime.processes()
        if running:
            return {"ok": False, "action": "busy", "version": current, "reason": "Dridh work is running; try again when it finishes",
                    "running": running}
        projects = intent["projects"] if intent else [dict(p) for p in state.get("migrated", {}).get(current, [])]
        try:
            locks = _lock_all(projects)
        except DridhError as exc:
            return {"ok": False, "action": "busy", "version": current, "reason": exc.message, "projects": [exc.details[0]] if exc.details else []}
        try:
            if intent is None:
                checks = [_preflight(project) for project in projects]
                changed = [c for c in checks if c["changed"]]
                blocked = [c for c in checks if not c["backup_ok"] or not c["room"]]
                if blocked or (changed and not discard_changes):
                    return {"ok": False, "action": "refused", "version": current, "projects": checks,
                            "reason": "nothing was changed: " + ("a backup does not verify or there is no room to restore it"
                                                                 if blocked else "some projects changed since the upgrade; "
                                                                 "a rollback that keeps their newer state aside (`update rollback --discard-changes` on the command line) keeps their newer state aside")}
                if changed:
                    if confirm is None:
                        return {"ok": False, "action": "refused", "version": current, "projects": checks,
                                "reason": "discarding changes needs a confirmation in a terminal"}
                    summary = "\n".join(f"{c['project']}: {', '.join(c['changed'])}" for c in changed)
                    confirm(f"discard changes in {len(changed)} project{'s' if len(changed) != 1 else ''}",
                            "These projects changed since Dridh upgraded them. Their newer state is moved aside, not "
                            f"deleted:\n{summary}")
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                changed_names = {c["project"] for c in changed}
                intent = {"id": stamp, "from_version": current, "previous": previous, "projects": [
                    {**p, "step": None,
                     "aside_name": f"state-{'discarded' if p['project'] in changed_names else 'pre-rollback'}-{current}-{stamp}"}
                    for p in sorted(projects, key=lambda p: str(Path(p["workspace_dir"]).resolve()))]}
                _write_rollback_intent(base, intent)
                for project in intent["projects"]:
                    if Path(project["workspace_dir"]).is_dir():
                        rollback_marker(Path(project["workspace_dir"])).write_text(
                            f"Rolling back Dridh {current} to {previous}. Finish it: roll back from /dridh-actions (Dridh updates).\n", encoding="utf-8")
            for index in range(len(intent["projects"])):
                _restore_project(base, intent, index)
            outcome = install_release(previous, base, runtime)
            if not outcome["ok"]:
                return {"ok": False, "action": "failed", "version": current, "reason": outcome["error"],
                        "projects": [p["project"] for p in intent["projects"]],
                        "next": "every project is restored; roll back from /dridh-actions (Dridh updates) again to finish the reinstall"}
            for project in intent["projects"]:
                rollback_marker(Path(project["workspace_dir"])).unlink(missing_ok=True)
            rollback_intent_path(base).unlink(missing_ok=True)
        finally:
            for lock in locks:
                lock.release()
        state = load_state(base)
        state.get("migrated", {}).pop(current, None)
        _record(state, base, held_back=current, current=previous, previous=None, updated_at=_now(), pending=None, last_error=None)
        return {"ok": True, "action": "rolled_back", "from": current, "version": previous,
                "projects": [{"project": p["project"], "kept_aside": str(Path(p["workspace_dir"]) / p["aside_name"])}
                             for p in intent["projects"]],
                "reason": f"{current} is held back from automatic updates; “Update Dridh now” in /dridh-actions installs it again"}


def set_auto(enabled: bool, base: Path | None = None, environ: dict[str, str] | None = None) -> dict[str, Any]:
    base = base or config_dir()
    state = load_state(base)
    _record(state, base, auto=enabled)
    return status(base, environ)


def status(base: Path | None = None, environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Read-only: the version here, whether updates are automatic, and what the last check found. No network."""
    base = base or config_dir()
    state = load_state(base)
    off = auto_disabled(state, environ)
    return {"version": dridh.__version__, "automatic": off is None, "off_reason": off, "last_check": state.get("last_check"),
            "latest": state.get("latest"), "updated_at": state.get("updated_at"), "previous": state.get("previous"),
            "pending": state.get("pending"), "last_error": state.get("last_error"), "held_back": state.get("held_back")}


def health_check(base: Path | None = None, environ: dict[str, str] | None = None) -> tuple[str, str, str]:
    """(state, detail, fix) for dridh health and the panels: one notice when a breaking release waits."""
    info = status(base, environ)
    version = info["version"]
    pending, error = info.get("pending"), info.get("last_error")
    if pending and newer(pending.get("version", ""), version):
        return ("warn", f"Dridh {pending['version']} is out, but {pending.get('reason', 'it needs your go-ahead')}.",
                "Finish or back up your current work, then choose “Update Dridh now” in /dridh-actions (it asks first).")
    if error and newer(error.get("version", ""), version):
        return ("warn", f"Updating to Dridh {error['version']} failed: {error.get('error', 'unknown error')}.",
                "Choose “Update Dridh now” in /dridh-actions to try again; the log is in the OpenCode configuration under dridh/update.log.")
    if not info["automatic"]:
        return ("info", f"Dridh {version}; {info['off_reason']}.", "")
    updated = f", updated {info['updated_at'][:10]}" if info.get("updated_at") else ""
    return ("ok", f"Dridh {version}{updated}; updates install automatically.", "")
