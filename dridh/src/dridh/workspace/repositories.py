"""The repositories a project's features may change: the anchor (this project) and the repositories it lists.

The anchor is the repository the person started in. It keeps the feature documents (``docs/dridh/``), Dridh's records
(``.opencode/dridh/``) and the list of other repositories (``repositories:`` in ``dridh.yaml``). The other repositories
get nothing from Dridh but its story branches and pull requests; their worktrees live under the anchor.

A repository is known by its name and remote URL, not its folder: the folders need no common parent, and a moved
folder only needs its new path. A repository missing on this machine is cloned from its URL into a folder the person
confirms; Dridh never picks the folder silently.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.config.dridh_yaml import CONFIG_FILENAME, DridhConfig, RepositoryConfig, load_config, save_config
from dridh.workspace.layout import WorkspaceInfo

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
_URL = re.compile(r"^(?:[a-z][a-z0-9+.-]*://\S+|[\w.-]+@[\w.-]+:\S+)$", re.IGNORECASE)
ACCESS_TIMEOUT = 60
CLONE_TIMEOUT = 1800


@dataclass(frozen=True)
class Repository:
    name: str
    root: Path
    url: str | None
    base_branch: str
    remote: str = "origin"
    test_command: tuple[str, ...] | None = None
    anchor: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "path": str(self.root), "url": self.url, "base_branch": self.base_branch, "remote": self.remote,
                "test_command": list(self.test_command) if self.test_command else None, "anchor": self.anchor}


def _git(args: list[str], cwd: Path | None = None, timeout: float = ACCESS_TIMEOUT) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0"}  # never wait for a password: no access is a plain answer
    try:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=False, timeout=timeout, env=env)  # noqa: S603
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess(["git", *args], 124, "", f"{type(exc).__name__}: {exc}")


def _config_path(workspace: WorkspaceInfo) -> Path:
    return workspace.root / CONFIG_FILENAME


def _config(workspace: WorkspaceInfo) -> DridhConfig:
    path = _config_path(workspace)
    if not path.is_file():
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, f"{CONFIG_FILENAME} is missing.", recovery="Run `dridh init` in the project.")
    return load_config(path)


def anchor_name(workspace: WorkspaceInfo) -> str:
    """The anchor's name: its folder name as a slug (``Order Service`` -> ``order-service``)."""
    slug = re.sub(r"[^a-z0-9]+", "-", Path(workspace.project_root).name.lower()).strip("-")[:40]
    return slug or "anchor"


def _remote_url(root: Path, remote: str) -> str | None:
    """The remote's URL as configured (before any `insteadOf` rewrite): the repository's identity, not its transport."""
    done = _git(["config", "--get", f"remote.{remote}.url"], cwd=root)
    return done.stdout.strip() or None if done.returncode == 0 else None


def _same_remote(left: str | None, right: str | None) -> bool:
    """Whether two remote URLs name the same repository (https and SSH forms of one GitHub repository are the same)."""
    def key(url: str) -> str:
        url = url.strip().removesuffix("/").removesuffix(".git").lower()
        url = re.sub(r"^[a-z][a-z0-9+.-]*://(?:[^@/]+@)?", "", url)  # scheme and user
        url = re.sub(r"^[^@/]+@", "", url)                             # scp-like user@
        return url.replace(":", "/", 1) if "/" not in url.split(":", 1)[0] else url
    return bool(left and right) and key(left) == key(right)  # type: ignore[arg-type]


def _resolve(workspace: WorkspaceInfo, path: str) -> Path:
    candidate = Path(path).expanduser()
    return (candidate if candidate.is_absolute() else Path(workspace.project_root) / candidate).resolve()


def _stored_path(workspace: WorkspaceInfo, folder: Path) -> str:
    """Relative to the anchor when it can be (so a checkout moved together keeps working), else absolute."""
    try:
        return os.path.relpath(folder, Path(workspace.project_root).resolve())
    except ValueError:  # another drive on Windows
        return str(folder)


def repositories(workspace: WorkspaceInfo, config: DridhConfig | None = None) -> list[Repository]:
    """The anchor first, then the listed repositories in the order they were added."""
    config = config or (_config(workspace) if _config_path(workspace).is_file() else None)
    delivery = config.delivery if config else None
    root = Path(workspace.project_root)
    remote = delivery.remote if delivery else "origin"
    anchor = Repository(anchor_name(workspace), root, _remote_url(root, remote), delivery.target_branch if delivery else "main",
                        remote, tuple(config.execution.test_command) if config and config.execution.test_command else None, True)
    members = [Repository(item.name, _resolve(workspace, item.path), item.url, item.base_branch, item.remote,
                          tuple(item.test_command) if item.test_command else None) for item in (config.repositories if config else [])]
    return [anchor, *members]


def is_multi_repository(workspace: WorkspaceInfo, config: DridhConfig | None = None) -> bool:
    try:
        return len(repositories(workspace, config)) > 1
    except DridhError:
        return False


def get(workspace: WorkspaceInfo, name: str | None, config: DridhConfig | None = None) -> Repository:
    """The named repository; ``None`` (stories from before repositories) is the anchor."""
    found = repositories(workspace, config)
    if name is None:
        return found[0]
    for item in found:
        if item.name == name:
            return item
    raise DridhError(ErrorCode.VALIDATION_FAILED, f"No repository is named '{name}'.",
                     details=("known: " + ", ".join(item.name for item in found),), recovery="See `dridh repo list`.")


def status(repository: Repository) -> dict[str, Any]:
    """Whether the repository is usable on this machine: ``ready``, ``missing``, ``not_git`` or ``different_remote``."""
    info: dict[str, Any] = {**repository.to_dict(), "state": "ready", "reason": ""}
    if not repository.root.exists():
        return {**info, "state": "missing", "reason": f"{repository.root} does not exist on this machine."}
    top = _git(["rev-parse", "--show-toplevel"], cwd=repository.root)
    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != repository.root.resolve():
        if repository.anchor:  # a new project may have no Git yet; it only matters once stories run
            return {**info, "reason": "No Git repository yet."}
        return {**info, "state": "not_git", "reason": f"{repository.root} is not the top folder of a Git repository."}
    actual = _remote_url(repository.root, repository.remote)
    if repository.url and actual and not _same_remote(actual, repository.url):
        return {**info, "state": "different_remote", "reason": f"Its remote '{repository.remote}' is {actual}, not {repository.url}."}
    branch = _git(["branch", "--show-current"], cwd=repository.root).stdout.strip()
    return {**info, "branch": branch, "remote_url": actual}


def describe(workspace: WorkspaceInfo) -> dict[str, Any]:
    """Every repository with its state, and for a missing one the folder Dridh proposes to clone it into."""
    items = []
    for repository in repositories(workspace):
        item = status(repository)
        if item["state"] == "missing":
            item["proposed_location"] = str(proposed_location(workspace, repository.name))
            item["can_clone"] = bool(repository.url)
        items.append(item)
    return {"anchor": items[0]["name"], "repositories": items, "multi_repository": len(items) > 1}


def proposed_location(workspace: WorkspaceInfo, name: str) -> Path:
    """Next to the anchor: ``<anchor's parent>/<name>``. Only a proposal; the person confirms or picks another."""
    return Path(workspace.project_root).resolve().parent / name


def is_url(source: str) -> bool:
    return bool(_URL.match(source.strip()))


def check_access(url: str) -> tuple[bool, str]:
    """Whether this machine can read ``url`` with the person's normal Git access (SSH keys, credential helper)."""
    done = _git(["ls-remote", "--heads", url])
    if done.returncode == 0:
        return True, ""
    text = (done.stderr or done.stdout).strip().splitlines()
    return False, (text[-1] if text else f"git ls-remote exited {done.returncode}")[:300]


def _default_branch(root: Path, remote: str) -> str:
    head = _git(["symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD"], cwd=root)
    if head.returncode == 0 and "/" in head.stdout:
        return head.stdout.strip().split("/", 1)[1]
    current = _git(["branch", "--show-current"], cwd=root).stdout.strip()
    return current or "main"


def _check_name(workspace: WorkspaceInfo, config: DridhConfig, name: str) -> None:
    if not NAME.match(name):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A repository name is lowercase letters, digits and hyphens (up to 40).", details=(name,))
    if name == anchor_name(workspace) or any(item.name == name for item in config.repositories):
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"A repository named '{name}' is already listed.", recovery="Pick another name.")


def _check_folder(workspace: WorkspaceInfo, folder: Path) -> None:
    anchor = Path(workspace.project_root).resolve()
    if folder == anchor or anchor in folder.parents:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A repository cannot live inside the anchor's folder.", details=(str(folder),),
                         recovery=f"Use a folder outside {anchor}, for example {proposed_location(workspace, folder.name)}.")


def _clone(url: str, folder: Path) -> None:
    if folder.exists() and any(folder.iterdir()):
        existing = _remote_url(folder, "origin") if (folder / ".git").exists() else None
        if _same_remote(existing, url):
            return  # already cloned there: use it
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"{folder} already exists and is not a clone of {url}.",
                         recovery="Choose an empty or new folder.")
    reachable, reason = check_access(url)
    if not reachable:
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"This machine cannot read {url}.", details=(reason,),
                         recovery="Check your Git access to it (SSH key or credentials), or clone it yourself and add the folder.")
    folder.parent.mkdir(parents=True, exist_ok=True)
    done = _git(["clone", "--quiet", url, str(folder)], timeout=CLONE_TIMEOUT)
    if done.returncode != 0:
        raise DridhError(ErrorCode.PROCESS_EXECUTION_FAILED, f"Cloning {url} failed.", details=(done.stderr.strip()[-300:],))


def add(workspace: WorkspaceInfo, name: str, source: str, *, into: str | None = None, base_branch: str | None = None) -> dict[str, Any]:
    """List a repository. ``source`` is a folder that is already a Git repository, or a URL to clone into ``into``.

    A URL without ``into`` is refused with the proposed folder: the caller asks the person to confirm it.
    """
    config = _config(workspace)
    _check_name(workspace, config, name)
    cloned = False
    if is_url(source):
        if not into:
            raise DridhError(ErrorCode.APPROVAL_REQUIRED, "Confirm the folder to clone into.",
                             details=(f"proposed: {proposed_location(workspace, name)}",),
                             recovery="Run it again with --into <folder> (the proposed folder or another).")
        folder = Path(into).expanduser().resolve()
        _check_folder(workspace, folder)
        _clone(source, folder)
        url: str | None = source.strip()
        cloned = True
    else:
        folder = Path(source).expanduser().resolve()
        _check_folder(workspace, folder)
        top = _git(["rev-parse", "--show-toplevel"], cwd=folder) if folder.is_dir() else None
        if top is None or top.returncode != 0 or Path(top.stdout.strip()).resolve() != folder:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{folder} is not the top folder of a Git repository.",
                             recovery="Give the repository's own folder, or its URL to clone it.")
        url = _remote_url(folder, "origin")
    if any(_same_remote(url, item.url) for item in config.repositories) or (url and _same_remote(url, repositories(workspace, config)[0].url)):
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"{url} is already listed.")
    entry = RepositoryConfig(name=name, url=url, path=_stored_path(workspace, folder), base_branch=base_branch or _default_branch(folder, "origin"))
    save_config(_config_path(workspace), config.model_copy(update={"repositories": [*config.repositories, entry]}))
    return {"added": name, "cloned": cloned, **status(get(workspace, name))}


def clone(workspace: WorkspaceInfo, name: str, into: str) -> dict[str, Any]:
    """Clone a listed repository that is missing on this machine into the folder the person confirmed, and record it."""
    config = _config(workspace)
    entry = next((item for item in config.repositories if item.name == name), None)
    if entry is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No repository is named '{name}'.", recovery="See `dridh repo list`.")
    if not entry.url:
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"'{name}' has no URL to clone from.", recovery="Add its folder with `dridh repo move`.")
    folder = Path(into).expanduser().resolve()
    _check_folder(workspace, folder)
    _clone(entry.url, folder)
    return move(workspace, name, str(folder), _config_loaded=config) | {"cloned": True}


def move(workspace: WorkspaceInfo, name: str, path: str, *, _config_loaded: DridhConfig | None = None) -> dict[str, Any]:
    """Record a new folder for a listed repository (it was moved, or cloned elsewhere). Its remote must still match."""
    config = _config_loaded or _config(workspace)
    folder = Path(path).expanduser().resolve()
    _check_folder(workspace, folder)
    entries = []
    for item in config.repositories:
        if item.name == name:
            actual = _remote_url(folder, item.remote)
            if item.url and actual and not _same_remote(actual, item.url):
                raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"{folder} is a clone of {actual}, not {item.url}.")
            item = item.model_copy(update={"path": _stored_path(workspace, folder)})
        entries.append(item)
    if not any(item.name == name for item in config.repositories):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No repository is named '{name}'.")
    save_config(_config_path(workspace), config.model_copy(update={"repositories": entries}))
    return status(get(workspace, name))


def worktree_root(workspace: WorkspaceInfo, repository: Repository) -> Path | None:
    """Where the worktrees of a listed repository live: under the anchor, so the repository itself stays clean."""
    return None if repository.anchor else workspace.root / "worktrees" / "repos" / repository.name


def remove(workspace: WorkspaceInfo, name: str) -> dict[str, Any]:
    """Take a repository off the list. Its folder is left as it is. Refused while Dridh has work in progress there."""
    config = _config(workspace)
    if not any(item.name == name for item in config.repositories):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No repository is named '{name}'.")
    managed = worktree_root(workspace, get(workspace, name, config))
    busy = sorted(p.name for p in managed.iterdir() if p.is_dir()) if managed and managed.is_dir() else []
    if busy:
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, f"Dridh has work in progress in '{name}'.", details=tuple(busy[:5]),
                         recovery="Finish or discard those stories first.")
    save_config(_config_path(workspace), config.model_copy(update={"repositories": [i for i in config.repositories if i.name != name]}))
    return {"removed": name}
