#!/usr/bin/env python3
"""A stand-in for the GitHub CLI (`gh api ...`) that serves Dridh's delivery calls from local bare repositories.

Only the calls Dridh makes are answered: open a PR, read one, find one by head, move its base, list a commit's check
runs (always one passing `ci` run) and merge it. A merge is a real `git merge --no-ff` into the base branch of the
bare repository, refused like GitHub's when the head is no longer the SHA given. Used by the E2E tests in place of
GitHub; installed on PATH as `gh`.

State: the JSON file named by FAKE_GH_STATE, {"repos": {"owner/name": "/path/to/bare.git"}, "prs": {...}}.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def git(bare: str, *args: str) -> str:
    return subprocess.run(["git", "--git-dir", bare, *args], capture_output=True, text=True, check=True).stdout.strip()


def fail(message: str, code: int = 1) -> None:
    sys.stderr.write(f"gh: {message} (HTTP 405)\n")
    sys.exit(code)


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "api":
        fail(f"fake gh only answers `gh api`, not {argv[:1]}")
    method, fields, path = "GET", [], ""
    rest = argv[1:]
    while rest:
        item = rest.pop(0)
        if item == "-X":
            method = rest.pop(0)
        elif item == "--input":
            rest.pop(0)
        elif not path:
            path = item
        else:
            fields.append(item)
    body = json.loads(sys.stdin.read() or "{}") if method in ("POST", "PATCH", "PUT") else {}
    state_path = Path(os.environ["FAKE_GH_STATE"])
    state = json.loads(state_path.read_text())
    match = re.match(r"repos/([^/]+/[^/]+)/(.*)$", path)
    if not match or match.group(1) not in state["repos"]:
        fail(f"unknown repository in {path}")
    name, rest_path = match.group(1), match.group(2)
    bare, prs = state["repos"][name], state.setdefault("prs", {}).setdefault(name, {})

    def view(number: str) -> dict:
        pr = prs[number]
        head = git(bare, "rev-parse", f"refs/heads/{pr['head']}")
        return {"number": int(number), "html_url": f"https://github.com/{name}/pull/{number}", "state": "closed" if pr.get("merged") else "open",
                "merged": bool(pr.get("merged")), "merged_at": pr.get("merged_at"), "head": {"sha": head, "ref": pr["head"]},
                "base": {"ref": pr["base"], "sha": git(bare, "rev-parse", f"refs/heads/{pr['base']}")}}

    out: object
    if method == "POST" and rest_path == "pulls":
        number = str(len(prs) + 1)
        prs[number] = {"head": body["head"], "base": body["base"], "title": body["title"]}
        out = view(number)
    elif method == "GET" and rest_path.startswith("pulls?"):
        head = re.search(r"head=[^:&]+:([^&]+)", rest_path).group(1)
        out = [view(n) for n, pr in prs.items() if pr["head"] == head][:1]
    elif re.fullmatch(r"pulls/\d+", rest_path):
        number = rest_path.split("/")[1]
        if method == "PATCH":
            prs[number]["base"] = body["base"]
        out = view(number)
    elif method == "PUT" and re.fullmatch(r"pulls/\d+/merge", rest_path):
        number = rest_path.split("/")[1]
        current = view(number)
        if current["merged"]:
            fail("Pull Request is not mergeable")
        if body.get("sha") != current["head"]["sha"]:
            fail("Head branch was modified. Review and try the merge again.")
        pr = prs[number]
        with tempfile.TemporaryDirectory() as work:
            subprocess.run(["git", "clone", "-q", "-b", pr["base"], bare, work], check=True)
            identity = ["-c", "user.name=GitHub", "-c", "user.email=noreply@github.com"]
            subprocess.run(["git", "-C", work, "fetch", "-q", "origin", pr["head"]], check=True)
            merged = subprocess.run(["git", "-C", work, *identity, "merge", "--no-ff", "-q", "-m", body.get("commit_title") or f"Merge #{number}", "FETCH_HEAD"],
                                    capture_output=True, text=True, check=False)
            if merged.returncode != 0:
                fail("Pull Request is not mergeable: merge conflict")
            subprocess.run(["git", "-C", work, "push", "-q", "origin", pr["base"]], check=True)
            sha = subprocess.run(["git", "-C", work, "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        pr.update(merged=True, merged_at="2026-01-01T00:00:00Z", merge_sha=sha, method=body.get("merge_method"))
        state.setdefault("merged", []).append({"repo": name, "number": int(number), "head": pr["head"]})
        out = {"merged": True, "sha": sha, "message": "Pull Request successfully merged"}
    elif method == "GET" and re.fullmatch(r"commits/[0-9a-f]{7,40}/check-runs.*", rest_path):
        out = {"total_count": 1, "check_runs": [{"id": 1, "name": "ci", "status": "completed", "conclusion": "success",
                                                 "html_url": "", "started_at": None, "completed_at": None, "output": {}}]}
    else:
        fail(f"fake gh does not answer {method} {path}")
    state_path.write_text(json.dumps(state, indent=2))
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
