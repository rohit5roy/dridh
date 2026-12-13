"""What the Executor may run and how.

Only test commands from a short allow-list run, always as an argument list (no shell), inside the story's
worktree, with a scrubbed environment (no credentials), a timeout and bounded redacted output. Network access
is allowed because real-dependency tests (Testcontainers, package downloads) need it.
"""

from __future__ import annotations

import re
import shlex
import time
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.common.subprocess import ProcessExecutionError, run_process

# Command prefixes that may run. Anything after the prefix is checked by ``_ARGUMENT``.
ALLOWED_PREFIXES: tuple[tuple[str, ...], ...] = (
    ("python3", "-m", "pytest"),
    ("python3", "-m", "unittest"),
    ("pytest",),
    ("npm", "test"),
    ("npm", "run", "test"),
    ("yarn", "test"),
    ("mvn", "test"),
    ("mvn", "-q", "test"),
    ("gradle", "test"),
    ("./gradlew", "test"),
    ("go", "test"),
)
_ARGUMENT = re.compile(r"^[A-Za-z0-9_@%+=:,.\-/\[\]]+$")
MAX_ARGUMENTS = 30
MAX_OUTPUT_CHARS = 4000
TEST_ENV = {"CI": "1", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1"}


def validate_command(argv: list[str]) -> list[str]:
    """Return ``argv`` if it is an allowed test command, else raise ``VALIDATION_FAILED``."""
    if not argv or not all(isinstance(item, str) for item in argv) or len(argv) > MAX_ARGUMENTS:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A test command must be a non-empty list of at most 30 strings.")
    if not any(tuple(argv[: len(prefix)]) == prefix for prefix in ALLOWED_PREFIXES):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{' '.join(argv[:3])}' is not an allowed test command.",
                         details=tuple(" ".join(prefix) for prefix in ALLOWED_PREFIXES))
    for item in argv:
        if not _ARGUMENT.match(item) or ".." in Path(item).parts or item.startswith("/"):
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Test command argument {item!r} is not allowed.")
    return list(argv)


def parse_command(text: str) -> list[str]:
    """Split a free-text command (for example a Table 15 execution command) and validate it."""
    try:
        return validate_command(shlex.split(text))
    except ValueError as exc:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The test command could not be parsed.", details=(str(exc),)) from None


def detect_test_command(root: Path) -> list[str] | None:
    """The conventional test command for the project in ``root``, or ``None`` if none is recognised."""
    if (root / "pom.xml").is_file():
        return ["mvn", "-q", "test"]
    if (root / "gradlew").is_file():
        return ["./gradlew", "test"]
    if (root / "build.gradle").is_file() or (root / "build.gradle.kts").is_file():
        return ["gradle", "test"]
    if (root / "package.json").is_file():
        return ["npm", "test"]
    if (root / "go.mod").is_file():
        return ["go", "test", "-v", "./..."]  # -v names each test, so flows can be proven per test
    if any((root / name).is_file() for name in ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini")) or (root / "tests").is_dir():
        return ["python3", "-m", "pytest", "-q", "-rA"]  # -rA lists every test with its outcome
    return None


async def run_test_command(argv: list[str], cwd: Path, *, timeout: float) -> dict[str, Any]:
    """Run one validated test command and return its evidence."""
    argv = validate_command(argv)
    started = time.time()
    try:
        process = await run_process(
            argv[0], argv[1:], cwd=cwd, allowed_roots=(cwd,), env=TEST_ENV, timeout=timeout, clean_env=True,
        )
    except ProcessExecutionError as exc:
        return {"command": argv, "passed": False, "exit_code": None, "timed_out": exc.timed_out,
                "output": str(redact(exc.message))[:MAX_OUTPUT_CHARS]}
    full = (process.stdout + "\n" + process.stderr).strip()
    output = str(redact(full))[-MAX_OUTPUT_CHARS:]
    return {"command": argv, "passed": process.exit_code == 0, "exit_code": process.exit_code, "timed_out": False, "output": output,
            "test_results": per_test_results(full, cwd, started)}


def per_test_results(output: str, root: Path, since: float) -> list[dict[str, Any]] | None:
    """Each test's name and outcome, read from the whole output (before it is shortened) and fresh JUnit reports."""
    from dridh.executor.flow_coverage import parse_results

    results = parse_results(output, root, since)
    return None if results is None else [{"name": r.name[:300], "passed": r.passed, "skipped": r.skipped} for r in results]


MOCK_PATTERNS = (
    re.compile(r"\bunittest\.mock\b|\bMagicMock\b|\bmock\.patch\b|\bmonkeypatch\.\w+|\bpytest_mock\b|\bmocker\b"),
    re.compile(r"\bjest\.(?:mock|fn|spyOn)\b|\bsinon\.(?:stub|mock|spy)\b|\bvi\.(?:mock|fn)\b"),
    re.compile(r"\bMockito\b|@Mock\b|@MockBean\b|\bmock\("),
    re.compile(r"\bgomock\b|\bhttpmock\b"),
)
# WireMock is judged apart: an approved WIREMOCK_EXCEPTION test phase may allow it for a named dependency.
WIREMOCK = re.compile(r"wiremock", re.IGNORECASE)  # WireMock, WireMockServer, @WireMockTest, the wiremock import
# Changing the environment or the directory is not faking a dependency; patching code still is.
ALLOWED_MONKEYPATCH = re.compile(r"\bmonkeypatch\.(?:setenv|delenv|chdir)\b")
_COMMENT_ONLY = re.compile(r"^\s*(?:#|//|/\*|\*(?!/)|<!--)")
_TRIPLE = re.compile(r'"""|\'\'\'')
_BLOCK_OPEN, _BLOCK_CLOSE = "/*", "*/"


@dataclass(frozen=True)
class WireMockException:
    """An approved Table 15 WIREMOCK_EXCEPTION, as its environment text documents it."""
    test_phase_id: str
    dependency: str
    expires: str  # ISO date (YYYY-MM-DD); anything else is treated as expired
    owner: str = ""
    contract: str = ""

    def active(self, today: date) -> bool:
        try:
            return date.fromisoformat(self.expires[:10]) >= today
        except ValueError:
            return False


def _names_line(line: str, dependency: str) -> bool:
    """Whether a line is about ``dependency``: its most specific word (``orders-api`` -> ``orders``) appears in it."""
    words = [w for w in re.split(r"[^a-z0-9]+", dependency.lower()) if w]
    return bool(words) and max(words, key=len) in line.lower()


def _added_code_lines(diff_text: str) -> Iterator[tuple[str | None, str]]:
    """Added lines that are code: pure comments, block comments and docstrings are left out (per file), so a comment
    that merely mentions a mock is never a finding."""
    path: str | None = None
    doc: str | None = None  # the open docstring marker, if any
    block = False
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].strip()
            path, doc, block = (name[2:] if name.startswith("b/") else name), None, False
            continue
        if not raw.startswith("+") or raw.startswith("+++"):
            continue
        text = raw[1:]
        stripped = text.strip()
        if doc:
            if stripped.count(doc) % 2 == 1:
                doc = None
            continue
        if block:
            if _BLOCK_CLOSE in stripped:
                block = False
            continue
        if _COMMENT_ONLY.match(stripped):
            continue
        marker = next((m for m in ('"""', "'''") if stripped.count(m) % 2 == 1), None)
        if marker:
            doc = marker
            continue
        if _BLOCK_OPEN in stripped and _BLOCK_CLOSE not in stripped:
            block = True
        yield path, text


def scan_new_mocks(diff_text: str, *, wiremock_exceptions: Sequence[WireMockException] = (),
                   today: date | None = None, file_texts: dict[str, str] | None = None) -> dict[str, Any]:
    """Added code lines that introduce a mock, stub or fake dependency, and the WireMock lines an approved,
    unexpired exception allowed. An exception approves a dependency for a whole file: the import, the server setup
    and the stubs all count, matched against everything the file shows. ``file_texts`` is the file as it is in the
    worktree (the diff only carries context lines); when a file cannot be read, the diff text is the fallback."""
    today = today or date.today()
    added = list(_added_code_lines(diff_text))
    whole: dict[str | None, list[str]] = {}
    path: str | None = None
    for raw in diff_text.splitlines():
        if raw.startswith("+++ "):
            name = raw[4:].strip()
            path = name[2:] if name.startswith("b/") else name
        elif path and raw[:1] in ("+", " "):
            whole.setdefault(path, []).append(raw[1:])
    live_by_file = {}
    for name, lines in whole.items():
        text = (file_texts or {}).get(name) if name is not None else None
        text = text if text is not None else "\n".join(lines)
        named = [e for e in wiremock_exceptions if e.dependency and _names_line(text, e.dependency)]
        if named:
            live_by_file[name] = {"live": [e for e in named if e.active(today)], "named": named}
    findings: list[str] = []
    allowed: list[dict[str, str]] = []
    for name, text in added:
        if WIREMOCK.search(text):
            exceptions = live_by_file.get(name) or {"live": [], "named": []}
            if exceptions["live"]:
                chosen = exceptions["live"][0]
                allowed.append({"line": text.strip()[:160], "test_phase_id": chosen.test_phase_id,
                                "dependency": chosen.dependency, "expires": chosen.expires})
                continue
            if exceptions["named"]:
                expired = exceptions["named"][0]
                findings.append(f"{text.strip()[:120]} (WireMock: the WIREMOCK_EXCEPTION for {expired.dependency} "
                                f"expired on {expired.expires})")
            else:
                known = ", ".join(sorted({e.dependency for e in wiremock_exceptions})) or "none"
                findings.append(f"{text.strip()[:120]} (WireMock: no approved WIREMOCK_EXCEPTION names this file's "
                                f"dependency; approved: {known})")
            continue
        cleaned = ALLOWED_MONKEYPATCH.sub("", text)
        if any(p.search(cleaned) for p in MOCK_PATTERNS):
            findings.append(text.strip()[:160])
    return {"findings": findings, "wiremock_allowed": allowed}


def wiremock_added_files(diff_text: str) -> list[str]:
    """The files whose added code lines mention WireMock: the ones whose whole text an exception check must read."""
    return sorted({path for path, text in _added_code_lines(diff_text) if path and WIREMOCK.search(text)})


def new_mocks(diff_text: str) -> list[str]:
    """Added lines in a unified diff that introduce a mock, stub or fake dependency (no WireMock exception)."""
    return scan_new_mocks(diff_text)["findings"]


_SKIPPED = (re.compile(r"\bOK \((?:[^)]*?)skipped=(\d+)"), re.compile(r"FAILED \((?:[^)]*?)skipped=(\d+)"),  # unittest
            re.compile(r"\b(\d+) skipped\b"),  # pytest
            re.compile(r"#\s*skip\s+(\d+)"), re.compile(r"\bTests:.*?(\d+) skipped"))  # node --test, jest


def skipped_tests(output: str) -> int:
    """How many tests the runner reports as skipped (0 when it does not say). Found in a real run: a story's
    acceptance test skipped itself where the container could not download a build tool, and "OK (skipped=1)" passed."""
    counts = [int(m.group(1)) for pattern in _SKIPPED for m in pattern.finditer(output)]
    return max(counts, default=0)


# The test-quality auditor: warnings only (a person or, in post_approval, the lot-release check reads them; a warning
# holds automatic release). It looks at what an attempt added to test files, not at the whole suite.
_TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]+\.py$|_test\.(py|go)$|\.(test|spec)\.[jt]sx?$|Test\.(java|kt)$")
_ASSERTION = re.compile(r"\bassert\w*\b|\bexpect\s*\(|\bshould\b|\bverify\s*\(|\bassertThat\b|\bt\.(Error|Fatal)")
_TEST_SKIP = re.compile(r"@pytest\.mark\.(skip|xfail)\b|@unittest\.(skip\w*|expectedFailure)\b|\bpytest\.skip\(|\b(it|test|describe)\.skip\(|\bx(it|describe)\(|@Disabled\b|@Ignore\b|\bt\.Skip\(")
_TRIVIAL = re.compile(r"^\s*assert\s+(True|1|not\s+False)\s*(#.*)?$|expect\(\s*true\s*\)\.toBe\(\s*true\s*\)")


def test_quality_warnings(diff_text: str) -> list[str]:
    """Warnings about the tests an attempt added: no assertion, new skips, trivially true assertions."""
    added: dict[str, list[str]] = {}
    current: str | None = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            name = line[4:].strip()
            current = name[2:] if name.startswith("b/") else None
            continue
        if current and _TEST_FILE.search(current) and line.startswith("+") and not line.startswith("+++"):
            added.setdefault(current, []).append(line[1:])
    warnings: list[str] = []
    for path, lines in sorted(added.items()):
        if not any(_ASSERTION.search(line) for line in lines):
            warnings.append(f"Test quality: {path} gained test code with no assertion.")
        skips = [line.strip()[:120] for line in lines if _TEST_SKIP.search(line)]
        if skips:
            warnings.append(f"Test quality: {path} adds a skipped or expected-to-fail test: {skips[0]}")
        trivial = [line.strip()[:120] for line in lines if _TRIVIAL.search(line)]
        if trivial:
            warnings.append(f"Test quality: {path} asserts something always true: {trivial[0]}")
    return warnings
