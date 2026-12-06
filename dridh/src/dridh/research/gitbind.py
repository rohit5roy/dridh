"""Read a file from a repository and bind what was read to Git (RESEARCH.md §5.1).

The record proves which content was used: the full ``HEAD`` commit, the file's blob at that commit, and whether the
content read from the working copy equals that blob (hashed as Git hashes it, with the repository's own filters). When
it does not, the content is **uncommitted**: it may be cited, and is never presented as committed.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from dridh.common.errors import DridhError, ErrorCode

GIT_TIMEOUT_SECONDS = 30
MAX_FILE_BYTES = 2 * 1024 * 1024
FORBIDDEN_PARTS = (".git",)
FORBIDDEN_PREFIXES = ((".opencode", "dridh"),)


@dataclass(frozen=True)
class CodeRead:
    repository: str
    root: Path
    path: str  # repository-relative, POSIX
    commit: str | None
    blob: str | None
    worktree_clean: bool
    worktree_sha256: str
    lines: list[str]  # every line of the file, with its line ending


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"}
    try:
        return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False,  # noqa: S603
                              timeout=GIT_TIMEOUT_SECONDS, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Git could not be run.", details=(str(exc),)) from None


def safe_path(root: Path, path: str) -> tuple[PurePosixPath, Path]:
    """A repository-relative path that stays inside the repository and outside Git's and Dridh's own folders."""
    candidate = PurePosixPath(path.replace("\\", "/"))
    if (not path or candidate.is_absolute() or any(part in ("", ".", "..") for part in candidate.parts)
            or "\x00" in path):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The path must be relative to the repository, without '..'.",
                         details=(path,))
    if any(part in FORBIDDEN_PARTS for part in candidate.parts) or any(
            candidate.parts[:len(prefix)] == prefix for prefix in FORBIDDEN_PREFIXES):
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "Research cannot read Git's or Dridh's own files.", details=(path,))
    resolved_root = root.resolve()
    absolute = (resolved_root / Path(*candidate.parts)).resolve()
    if resolved_root not in absolute.parents:
        raise DridhError(ErrorCode.AUTHORIZATION_DENIED, "The path leads outside the repository.", details=(path,))
    if not absolute.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such file in the repository.", details=(path,))
    return candidate, absolute


def read_code(repository: str, root: Path, path: str) -> CodeRead:
    relative, absolute = safe_path(root, path)
    data = absolute.read_bytes()
    if len(data) > MAX_FILE_BYTES:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The file is too large to capture.",
                         details=(path, f"{len(data)} bytes, limit {MAX_FILE_BYTES}"))
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Only text files can be captured as code evidence.",
                         details=(path,)) from None
    if _git(root, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Code evidence needs a Git repository.", details=(str(root),))
    head = _git(root, "rev-parse", "--verify", "--quiet", "HEAD^{commit}")
    commit = head.stdout.strip() if head.returncode == 0 and head.stdout.strip() else None
    blob = None
    if commit:
        found = _git(root, "rev-parse", "--verify", "--quiet", f"{commit}:{relative.as_posix()}")
        blob = found.stdout.strip() if found.returncode == 0 and found.stdout.strip() else None
    hashed = _git(root, "hash-object", "--path", relative.as_posix(), "--", str(absolute))
    worktree_blob = hashed.stdout.strip() if hashed.returncode == 0 else None
    return CodeRead(repository=repository, root=root, path=relative.as_posix(), commit=commit, blob=blob,
                    worktree_clean=bool(blob) and blob == worktree_blob,
                    worktree_sha256=hashlib.sha256(data).hexdigest(), lines=text.splitlines(keepends=True))


def line_range(read: CodeRead, start: int, end: int) -> str:
    if not 1 <= start <= end <= len(read.lines):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The line range is outside the file.",
                         details=(f"{read.path} has {len(read.lines)} lines; asked for {start}-{end}",))
    return "".join(read.lines[start - 1:end])
