""".github/scripts/signed_commit.sh makes the "Start next rc" commit through GitHub's API so GitHub signs it.

main requires signed commits, so a commit made with `git commit` on the runner (never signed) blocked the pull request that
moves main to the next version. The test runs the real script against a local HTTP server that speaks the three calls the
script makes (create the branch, the createCommitOnBranch mutation, read the commit's verification) and records them."""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / ".github" / "scripts" / "signed_commit.sh"
WORKFLOW = Path(__file__).resolve().parents[3] / ".github" / "workflows" / "release.yml"
VERSION_FILE = "dridh/src/dridh/__init__.py"

pytestmark = pytest.mark.skipif(not all(shutil.which(tool) for tool in ("git", "bash", "curl", "jq")), reason="needs git, bash, curl and jq")


class GitHub:
    def __init__(self, *, verified: bool = True, commit_answer: dict | None = None) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                pass

            def _answer(self, code: int, body: dict) -> None:
                raw = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _body(self) -> dict:
                return json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0")) or 0) or b"{}")

            def do_POST(self) -> None:  # noqa: N802
                body = self._body()
                outer.calls.append(("POST", self.path, {"auth": self.headers.get("Authorization"), **body}))
                if self.path.endswith("/git/refs"):
                    return self._answer(201, {"ref": body["ref"]})
                self._answer(200, commit_answer or {"data": {"createCommitOnBranch": {"commit": {"oid": "c0ffee"}}}})

            def do_GET(self) -> None:  # noqa: N802
                outer.calls.append(("GET", self.path, {}))
                self._answer(200, {"commit": {"verification": {"verified": verified}}})

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()


@pytest.fixture
def checkout(tmp_path: Path):
    repo = tmp_path / "repo"
    (repo / "dridh" / "src" / "dridh").mkdir(parents=True)
    (repo / VERSION_FILE).write_text('__version__ = "0.16.0"\n')
    (repo / "README.md").write_text("hello\n")
    env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
    for args in (["init", "-q", "-b", "main"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env)  # noqa: S603, S607
    return repo, env


def run(repo: Path, env: dict, server: GitHub, *files: str):
    full = {**env, "RELEASE_BOT_TOKEN": "BOT_TOKEN", "GITHUB_REPOSITORY": "owner/repo", "GITHUB_API_URL": server.url,
            "GITHUB_GRAPHQL_URL": f"{server.url}/graphql", "SIGNED_COMMIT_WAIT": "0"}
    return subprocess.run(["bash", str(SCRIPT), "version-0.17.0rc1", "Start 0.17.0rc1 (after releasing 0.16.0)", *files], cwd=repo, env=full,  # noqa: S603, S607
                          capture_output=True, text=True, timeout=60, check=False)


def test_the_version_file_is_committed_through_the_api_and_checked_to_be_verified(checkout) -> None:
    repo, env = checkout
    (repo / VERSION_FILE).write_text('__version__ = "0.17.0rc1"\n')
    server = GitHub()
    try:
        result = run(repo, env, server, VERSION_FILE)
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "c0ffee"
        branch_call, mutation, check = server.calls[0], server.calls[1], server.calls[2]
        assert branch_call[1].endswith("/repos/owner/repo/git/refs") and branch_call[2]["ref"] == "refs/heads/version-0.17.0rc1"
        base = branch_call[2]["sha"]
        assert base == subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()  # noqa: S603, S607
        variables = mutation[2]["variables"]["input"]
        assert "createCommitOnBranch" in mutation[2]["query"] and variables["expectedHeadOid"] == base
        assert variables["branch"] == {"repositoryNameWithOwner": "owner/repo", "branchName": "version-0.17.0rc1"}
        assert variables["message"]["headline"] == "Start 0.17.0rc1 (after releasing 0.16.0)"
        additions = variables["fileChanges"]["additions"]
        assert [a["path"] for a in additions] == [VERSION_FILE]  # the version file is the only change
        assert base64.b64decode(additions[0]["contents"]) == b'__version__ = "0.17.0rc1"\n'
        assert check[0] == "GET" and check[1].endswith("/commits/c0ffee")
        assert all(call[2].get("auth") in (None, "Bearer BOT_TOKEN") for call in server.calls)
    finally:
        server.close()


def test_a_commit_that_is_not_verified_fails_the_release_step(checkout) -> None:
    repo, env = checkout
    (repo / VERSION_FILE).write_text('__version__ = "0.17.0rc1"\n')
    server = GitHub(verified=False)
    try:
        result = run(repo, env, server, VERSION_FILE)
        assert result.returncode != 0 and "is not verified" in result.stderr
        assert [c for c in server.calls if c[0] == "GET"]  # it asked more than once, then gave up
    finally:
        server.close()


def test_any_other_change_in_the_tree_is_refused_before_anything_is_sent(checkout) -> None:
    repo, env = checkout
    (repo / VERSION_FILE).write_text('__version__ = "0.17.0rc1"\n')
    (repo / "README.md").write_text("changed\n")
    server = GitHub()
    try:
        result = run(repo, env, server, VERSION_FILE)
        assert result.returncode != 0 and "expected only these files changed" in result.stderr
        assert server.calls == []
    finally:
        server.close()


def test_a_refused_mutation_fails_with_githubs_words(checkout) -> None:
    repo, env = checkout
    (repo / VERSION_FILE).write_text('__version__ = "0.17.0rc1"\n')
    server = GitHub(commit_answer={"errors": [{"message": "Expected head oid does not match"}]})
    try:
        result = run(repo, env, server, VERSION_FILE)
        assert result.returncode != 0 and "did not create the commit" in result.stderr and "Expected head oid" in result.stderr
    finally:
        server.close()


def test_the_workflow_uses_the_signed_commit_and_no_longer_commits_as_the_bot() -> None:
    text = WORKFLOW.read_text()
    step = text[text.index("Open the pull request that moves main to the next version"):]
    assert ".github/scripts/signed_commit.sh" in step and "RELEASE_PR_NO_PUSH=1" in step and ".github/scripts/release_pr.sh" in step
    assert "git commit" not in step and "git config user.name" not in step
