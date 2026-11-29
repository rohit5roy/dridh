"""The repository list: add a folder or clone a URL into a confirmed folder, find missing ones, move, remove, index."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from dridh.code_reacher.indexer import CodeIndexer
from dridh.code_reacher.search import CodeSearch
from dridh.common.errors import DridhError
from dridh.config.dridh_yaml import load_config
from dridh.workspace import repositories as repos
from tests.e2e.planner_test_helpers import seed_approved_baseline


def git(path: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=path, capture_output=True, text=True, check=True).stdout.strip()


def make_repo(folder: Path, files: dict[str, str]) -> Path:
    folder.mkdir(parents=True)
    git(folder, "init", "-q", "-b", "main")
    git(folder, "config", "user.email", "t@example.com")
    git(folder, "config", "user.name", "t")
    for name, text in files.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text)
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "base")
    return folder


@pytest.fixture()
def anchor(tmp_path):
    info, _ = seed_approved_baseline(tmp_path / "work" / "orders")
    git(info.project_root, "init", "-q", "-b", "main")
    return info


@pytest.fixture()
def payments_remote(tmp_path):
    source = make_repo(tmp_path / "src-payments", {"payments/charge.py": "def charge_card(amount):\n    return amount\n"})
    bare = tmp_path / "remotes" / "payments.git"
    subprocess.run(["git", "clone", "-q", "--bare", str(source), str(bare)], check=True)
    return f"file://{bare}"


def test_only_the_anchor_by_default(anchor):
    described = repos.describe(anchor)
    assert described["multi_repository"] is False and described["anchor"] == "orders"
    assert described["repositories"][0]["anchor"] and described["repositories"][0]["state"] == "ready"


def test_a_folder_is_added_with_its_remote_and_base_branch_and_no_common_parent_is_needed(anchor, tmp_path):
    folder = make_repo(tmp_path / "elsewhere" / "deep" / "inventory", {"inv.py": "x = 1\n"})
    git(folder, "remote", "add", "origin", "git@github.com:acme/inventory.git")
    result = repos.add(anchor, "inventory", str(folder))
    assert result["state"] == "ready" and result["base_branch"] == "main"
    assert repos._same_remote(result["url"], "https://github.com/acme/inventory")  # noqa: SLF001 - SSH and https name one repository
    entry = load_config(anchor.root / "dridh.yaml").repositories[0]
    assert entry.path == "../../elsewhere/deep/inventory"                    # stored relative to the anchor
    assert repos.get(anchor, "inventory").root == folder.resolve()
    with pytest.raises(DridhError, match="already listed"):
        repos.add(anchor, "inventory", str(folder))
    copy = make_repo(tmp_path / "copy", {"a": "b"})
    git(copy, "remote", "add", "origin", "https://github.com/acme/inventory")
    with pytest.raises(DridhError, match="already listed"):                  # the same remote in another folder and spelling
        repos.add(anchor, "inv2", str(copy))


def test_a_url_is_cloned_only_into_a_confirmed_folder(anchor, payments_remote, tmp_path):
    with pytest.raises(DridhError, match="Confirm the folder") as refused:
        repos.add(anchor, "payments", payments_remote)
    assert str(tmp_path / "work" / "payments") in refused.value.details[0]  # proposed: next to the anchor
    chosen = tmp_path / "checkouts" / "payments"
    result = repos.add(anchor, "payments", payments_remote, into=str(chosen))
    assert result["cloned"] and result["state"] == "ready" and (chosen / "payments" / "charge.py").is_file()


def test_no_access_is_a_plain_answer_and_nothing_is_recorded(anchor, tmp_path):
    with pytest.raises(DridhError, match="cannot read"):
        repos.add(anchor, "ghost", f"file://{tmp_path}/nowhere.git", into=str(tmp_path / "ghost"))
    assert load_config(anchor.root / "dridh.yaml").repositories == []


def test_a_missing_repository_is_reported_with_a_proposed_folder_and_cloned_on_confirmation(anchor, payments_remote, tmp_path):
    first = tmp_path / "first" / "payments"
    repos.add(anchor, "payments", payments_remote, into=str(first))
    subprocess.run(["rm", "-rf", str(first)], check=True)  # a teammate's machine without the checkout
    missing = repos.describe(anchor)["repositories"][1]
    assert missing["state"] == "missing" and missing["can_clone"] and missing["proposed_location"] == str(tmp_path / "work" / "payments")
    again = repos.clone(anchor, "payments", missing["proposed_location"])
    assert again["cloned"] and again["state"] == "ready"
    assert load_config(anchor.root / "dridh.yaml").repositories[0].path == "../payments"


def test_a_folder_inside_the_anchor_or_with_another_remote_is_refused(anchor, payments_remote, tmp_path):
    with pytest.raises(DridhError, match="inside the anchor"):
        repos.add(anchor, "nested", payments_remote, into=str(anchor.project_root / "vendor" / "payments"))
    repos.add(anchor, "payments", payments_remote, into=str(tmp_path / "payments"))
    other = make_repo(tmp_path / "other", {"a.py": "a = 1\n"})
    git(other, "remote", "add", "origin", "git@github.com:acme/other.git")
    with pytest.raises(DridhError, match="clone of"):
        repos.move(anchor, "payments", str(other))


def test_remove_is_refused_while_work_is_in_progress_there(anchor, payments_remote, tmp_path):
    repos.add(anchor, "payments", payments_remote, into=str(tmp_path / "payments"))
    busy = repos.worktree_root(anchor, repos.get(anchor, "payments")) / "exec-1-st-001"
    busy.mkdir(parents=True)
    with pytest.raises(DridhError, match="work in progress"):
        repos.remove(anchor, "payments")
    busy.rmdir()
    assert repos.remove(anchor, "payments") == {"removed": "payments"}
    assert (tmp_path / "payments").is_dir()  # the folder is left alone


def test_each_repository_has_its_own_index_and_search(anchor, payments_remote, tmp_path):
    (anchor.project_root / "orders.py").write_text("def place_order(items):\n    return items\n")
    CodeIndexer(anchor).index(embed=False)
    repos.add(anchor, "payments", payments_remote, into=str(tmp_path / "payments"))
    CodeIndexer(anchor).index(embed=False, root=repos.get(anchor, "payments").root, repository="payments")
    search = CodeSearch(anchor)
    found = search.lookup("charge_card", semantic=False, repository="payments")["results"]
    assert found and found[0]["repository"] == "payments" and found[0]["path"].endswith("charge.py")
    assert not search.lookup("charge_card", semantic=False)["results"]          # the project's own index is separate
    assert search.lookup("place_order", semantic=False)["results"]
    with pytest.raises(DridhError, match="has not been indexed"):
        search.lookup("x", semantic=False, repository="inventory")


def test_the_cli_lists_adds_with_into_and_refuses_to_guess_a_folder_without_a_terminal(anchor, payments_remote, tmp_path):
    def dridh(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "dridh", *args, "--project", str(anchor.project_root)],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, check=False)

    refused = dridh("repo", "add", "payments", payments_remote, "--json")
    assert refused.returncode != 0 and "Confirm the folder" in refused.stdout + refused.stderr
    added = dridh("repo", "add", "payments", payments_remote, "--into", str(tmp_path / "payments"), "--json")
    assert added.returncode == 0, added.stderr
    assert json.loads(added.stdout)["index"]["status"] == "SUCCEEDED"
    listed = json.loads(dridh("ui", "repositories").stdout)
    assert [item["name"] for item in listed["repositories"]] == ["orders", "payments"]
    from dridh.cli.render import render

    text = render(json.loads(dridh("repo", "list").stdout), "repositories")  # what a terminal shows
    assert "payments" in text and "anchor, keeps the documents" in text and "targets main" in text
