"""The workspace lock (RESEARCH.md §2.4).

One advisory OS lock per workspace, on ``.opencode/dridh/workspace.lock``: **outside** ``state/``, so it never moves
with the state folder during a rollback. Ordinary Dridh processes hold it shared while they use the workspace database;
migration, ``dridh recovery migration --continue`` and rollback hold it exclusively. The OS releases it when the process
dies, so a crash never leaves a project locked; intent records and the rollback marker carry state across crashes.

Advisory locks belong to the open file (its inode), never to its name, so the lock file is **never** replaced, renamed
or deleted while the workspace exists. It is created once, if missing, with an exclusive create.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dridh.common.errors import DridhError, ErrorCode

try:  # POSIX only; on other platforms the lock degrades to a no-op (Dridh's panels and automation are POSIX-only)
    import fcntl
except ImportError:  # pragma: no cover - exercised on Windows only
    fcntl = None  # type: ignore[assignment]

LOCK_NAME = "workspace.lock"
ROLLBACK_MARKER = "ROLLBACK-IN-PROGRESS"
DEFAULT_EXCLUSIVE_TIMEOUT_SECONDS = 10.0
_POLL_SECONDS = 0.05


def lock_path(workspace_dir: Path) -> Path:
    """``workspace_dir`` is ``<project>/.opencode/dridh``."""
    return Path(workspace_dir) / LOCK_NAME


def _open_lock_file(path: Path) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return os.open(path, os.O_RDWR)


def in_use_error(workspace_dir: Path, waited: float) -> DridhError:
    return DridhError(
        ErrorCode.DEPENDENCY_UNAVAILABLE,
        "Another Dridh process is using this project, so it cannot be locked for an upgrade or rollback.",
        details=(str(Path(workspace_dir).parent.parent), f"waited {waited:.1f} s"),
        recovery="Nothing was changed. Close other OpenCode windows or `dridh` commands for this project and retry.",
        retryable=True,
    )


class WorkspaceLock:
    """A held lock. ``mode`` is ``"shared"`` or ``"exclusive"``; release with :meth:`release` or as a context manager."""

    def __init__(self, workspace_dir: Path, mode: str, *, timeout: float | None = None) -> None:
        if mode not in ("shared", "exclusive"):
            raise ValueError(mode)
        self.workspace_dir = Path(workspace_dir)
        self.mode = mode
        self.fd: int | None = None
        self._acquire(DEFAULT_EXCLUSIVE_TIMEOUT_SECONDS if timeout is None else timeout)

    def _acquire(self, timeout: float) -> None:
        self.fd = _open_lock_file(lock_path(self.workspace_dir))
        if fcntl is None:
            return
        flag = fcntl.LOCK_SH if self.mode == "shared" else fcntl.LOCK_EX
        started = time.monotonic()
        while True:
            try:
                fcntl.flock(self.fd, flag | fcntl.LOCK_NB)
                return
            except BlockingIOError:
                waited = time.monotonic() - started
                if waited >= timeout:
                    os.close(self.fd)
                    self.fd = None
                    raise in_use_error(self.workspace_dir, waited) from None
                time.sleep(_POLL_SECONDS)

    def release(self) -> None:
        if self.fd is None:
            return
        try:
            if fcntl is not None:
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)
            self.fd = None

    def __enter__(self) -> WorkspaceLock:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()


@contextmanager
def locked(workspace_dir: Path, mode: str, *, timeout: float | None = None) -> Iterator[WorkspaceLock]:
    lock = WorkspaceLock(workspace_dir, mode, timeout=timeout)
    try:
        yield lock
    finally:
        lock.release()


def rollback_marker(workspace_dir: Path) -> Path:
    return Path(workspace_dir) / ROLLBACK_MARKER


def refuse_during_rollback(workspace_dir: Path) -> None:
    """Every entry point refuses a workspace while a rollback marker exists (§2.3)."""
    if rollback_marker(workspace_dir).exists():
        raise DridhError(
            ErrorCode.DEPENDENCY_NOT_READY,
            "A rollback is in progress for this project.",
            details=(str(Path(workspace_dir).parent.parent),),
            recovery="Finish it: roll back from /dridh-actions (Dridh updates). Nothing was changed.",
        )
