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
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import dridh

REPO = "rohit5roy/dridh"
MANIFEST = "release.json"
CHECK_EVERY_SECONDS = 24 * 3600
BUSY_RETRIES = 10
BUSY_WAIT_SECONDS = 30.0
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
    from dridh.state.store import STATE_SCHEMA_VERSION

    return {"version": dridh.__version__, "schema_version": STATE_SCHEMA_VERSION, "bridge_protocol": dridh.BRIDGE_PROTOCOL_VERSION}


def compatibility(manifest: dict[str, Any] | None) -> tuple[str, str]:
    """Whether a release can replace this install without stranding the person's projects."""
    if not manifest or "schema_version" not in manifest or "bridge_protocol" not in manifest:
        return UNKNOWN, "it does not say which projects it can open"
    here = this_release()
    if manifest.get("schema_version") != here["schema_version"]:
        return BREAKING, (f"it cannot open projects made with Dridh {here['version']} "
                          f"(project database version {here['schema_version']} → {manifest.get('schema_version')})")
    if manifest.get("bridge_protocol") != here["bridge_protocol"]:
        return BREAKING, f"its OpenCode plugin speaks another bridge protocol ({here['bridge_protocol']} → {manifest.get('bridge_protocol')})"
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
        return "automatic updates are off (dridh update on turns them back on)"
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
        if re.search(r"\bdridh\s+update\b", args):
            continue
        found.append(args[:160])
    return found


# -------------------------------------------------------------------------------------------------- installing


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
        args = ["bash", str(path), "--release", tag, "--no-glow", "--config-dir", str(base)]
        if not _has_embeddings(runtime):
            args.append("--no-embeddings")
        try:
            result = runtime.run(args, capture_output=True, text=True, timeout=INSTALL_TIMEOUT_SECONDS, check=False,
                                 stdin=subprocess.DEVNULL, cwd=work)
        except (OSError, subprocess.SubprocessError) as exc:
            log.write_text(f"{type(exc).__name__}: {exc}\n", encoding="utf-8")
            return {"ok": False, "error": f"install.sh could not run ({type(exc).__name__})"}
        log.write_text(f"$ {' '.join(args)}\n{result.stdout}{result.stderr}\nexit {result.returncode}\n", encoding="utf-8")
    command = Path(runtime.prefix) / "bin" / "dridh"
    check = runtime.run([str(command), "--version"], capture_output=True, text=True, timeout=60, check=False)
    first = (check.stdout or "").splitlines()[:1]
    if check.returncode == 0 and first and first[0].strip() == f"dridh {version}":
        return {"ok": True, "log": str(log)}
    return {"ok": False, "error": f"install.sh exited {result.returncode}; dridh does not report {version} (see {log})", "log": str(log)}


def _record(state: dict[str, Any], base: Path, **values: Any) -> dict[str, Any]:
    state.update(values)
    save_state(state, base)
    return state


def _wait_until_idle(runtime: Runtime, retries: int) -> list[str]:
    for attempt in range(retries + 1):
        running = runtime.processes()
        if not running:
            return []
        if attempt < retries:
            runtime.sleep(BUSY_WAIT_SECONDS)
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
        return {"action": "updated", "from": current, "version": latest}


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
    with exclusive(base) as mine:
        if not mine:
            return {"ok": False, "action": "skipped", "version": current, "reason": "another update is running"}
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
            return {"ok": False, "action": "busy", "version": current, "latest": latest,
                    "reason": "Dridh work is running; try again when it finishes", "running": running}
        outcome = install_release(latest, base, runtime)
        if not outcome["ok"]:
            _record(state, base, last_error={"version": latest, "error": outcome["error"], "at": _now()})
            return {"ok": False, "action": "failed", "version": current, "latest": latest, "reason": outcome["error"]}
        _record(state, base, last_check=_now(), latest=latest, previous=current, current=latest, updated_at=_now(),
                pending=None, last_error=None, held_back=None)
        return {"ok": True, "action": "updated", "from": current, "version": latest}


def rollback(base: Path | None = None, runtime: Runtime | None = None) -> dict[str, Any]:
    """Put back the version the last update replaced, and hold the newer one back from automatic updates."""
    runtime = runtime or Runtime()
    base = base or config_dir()
    state = load_state(base)
    current = dridh.__version__
    previous = state.get("previous")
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
        outcome = install_release(previous, base, runtime)
        if not outcome["ok"]:
            return {"ok": False, "action": "failed", "version": current, "reason": outcome["error"]}
        _record(state, base, held_back=current, current=previous, previous=None, updated_at=_now(), pending=None, last_error=None)
        return {"ok": True, "action": "rolled_back", "from": current, "version": previous,
                "reason": f"{current} is held back from automatic updates; dridh update installs it again"}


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
                "Finish or back up your current work, then run `dridh update` (it asks first).")
    if error and newer(error.get("version", ""), version):
        return ("warn", f"Updating to Dridh {error['version']} failed: {error.get('error', 'unknown error')}.",
                "Run `dridh update` to try again; the log is in the OpenCode configuration under dridh/update.log.")
    if not info["automatic"]:
        return ("info", f"Dridh {version}; {info['off_reason']}.", "")
    updated = f", updated {info['updated_at'][:10]}" if info.get("updated_at") else ""
    return ("ok", f"Dridh {version}{updated}; updates install automatically.", "")
