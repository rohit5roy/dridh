"""The Executor's engineering checks: architecture, duplicates, invariants, interface contracts and measured proxies.

Real files, real parsed source and a real Code Reacher index; no mocks (the project's own test rule).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dridh.code_reacher.indexer import CodeIndexer
from dridh.executor.engineering_checks import added_ranges, resolve_target, run_checks
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ORIGINAL = '''def retry_request(call, attempts):
    last = None
    for attempt in range(attempts):
        try:
            return call()
        except OSError as error:
            last = error
            continue
    raise last
'''

COPY = ORIGINAL.replace("retry_request", "retry_request_copy")


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "shipping"
    (root / "src").mkdir(parents=True)
    (root / "src" / "original.py").write_text(ORIGINAL)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    CodeIndexer(info).index(embed=False)
    return info, root


def _diff(path: str, start: int, count: int) -> str:
    return f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +{start},{count} @@\n" + "+x\n" * count


def _rules(**extra):
    return {"layers": [{"layer_id": "LAY-01", "order": 1, "name": "domain", "purpose": ""}],
            "placements": [{"component_id": "CMP-01", "layer": "domain", "context": "BC-01"}],
            "allowed": [], "forbidden": [], "exceptions": [],
            "contexts": [{"context_id": "BC-01", "name": "Shipping", "components": ["CMP-01"],
                          "contract_kind": "API", "contract": "shipping-api"}],
            "aggregates": [], "invariants": [], "interfaces": [], "glossary": [], "standards": {}, **extra}


def _story(**overrides):
    engineering = {"defined": True, "rules": _rules(), "standards": {"duplicate_blocking": 0.95, "duplicate_warning": 0.9},
                   "invariants": [], "interfaces": [], "file_components": [["src/original.py", "CMP-01"],
                                                                           ["src/copied.py", "CMP-01"]]}
    engineering.update(overrides)
    return {"story_id": "ST-1.1", "component_id": "CMP-01", "file_ownership": ["src/**"], "engineering": engineering}


def test_added_ranges_are_the_new_side_of_each_hunk():
    diff = "+++ b/src/a.py\n@@ -10,3 +10,4 @@\n+x\n+++ b/src/b.py\n@@ -1,0 +7,2 @@\n+y\n"
    assert added_ranges(diff) == {"src/a.py": [(10, 13)], "src/b.py": [(7, 8)]}


def test_a_relation_target_resolves_by_entity_or_module_path():
    names = {"orders.service.place": "src/orders/service.py"}
    files = ["src/orders/service.py", "src/orders/model.ts"]
    assert resolve_target("orders.service.place", names, files) == "src/orders/service.py"
    assert resolve_target("service.place", names, files) == "src/orders/service.py"
    assert resolve_target("orders.model", names, files) == "src/orders/model.ts"
    assert resolve_target("nowhere.at.all", names, files) is None


def test_a_design_without_engineering_rules_reports_not_defined_and_never_blocks(project):
    _info, root = project
    work = root
    (work / "src" / "plain.py").write_text("def add(a, b):\n    return a + b\n")
    with StateStore(project[0].state_db, project[0].workspace_id) as store:
        pre = run_checks(store.read(), workspace_id=project[0].workspace_id, project_root=root, worktree=work,
                         changed=["src/plain.py"], diff_text=_diff("src/plain.py", 1, 2), story={}, stage="pre")
        post = run_checks(store.read(), workspace_id=project[0].workspace_id, project_root=root, worktree=work,
                          changed=["src/plain.py"], diff_text=_diff("src/plain.py", 1, 2), story={}, stage="post")
    assert pre.findings == [] and post.findings == []
    assert pre.checks["architecture"]["state"] == "not_defined"
    assert post.checks["measured"]["state"] == "not_defined"


def test_measured_proxies_warn_from_real_parsed_files(project):
    info, root = project
    long_body = "\n".join(f"    value += {i}" for i in range(40))
    (root / "src" / "long.py").write_text(f"def too_long():\n    value = 0\n{long_body}\n    return value\n")
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/long.py"], diff_text=_diff("src/long.py", 1, 42),
                             story=_story(standards={"max_function_lines": 10, "duplicate_blocking": 0.95,
                                                     "duplicate_warning": 0.9}), stage="post", test={"passed": True})
    assert outcome.findings == []
    assert any("SRP-FUNCTION" in item for item in outcome.warnings)
    assert outcome.checks["measured"]["state"] == "warning"


def test_invariants_and_interface_contracts_must_be_proven_by_named_passing_tests(project):
    info, root = project
    (root / "src" / "plain.py").write_text("def add(a, b):\n    return a + b\n")
    interfaces = _rules(interfaces=[{"interface_id": "IF-01", "port": "Notifier", "implementations": ["CMP-01"],
                                     "contract_suite": "tests/contract/test_notifier.py"}])
    story = _story(rules=interfaces, invariants=["INV-01"], interfaces=["IF-01"])
    failing = {"passed": False, "test_results": [{"name": "test_inv_01_holds", "passed": False, "skipped": False}]}
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/plain.py"], diff_text=_diff("src/plain.py", 1, 2), story=story, stage="post", test=failing)
    assert any("INV-01" in item for item in outcome.findings)
    assert any("IF-01" in item for item in outcome.findings)

    passing = {"passed": True, "test_results": [
        {"name": "test_inv_01_holds", "passed": True, "skipped": False},
        {"name": "test_if_01_notifier_on_cmp_01", "passed": True, "skipped": False}]}
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/plain.py"], diff_text=_diff("src/plain.py", 1, 2), story=story, stage="post", test=passing)
    assert outcome.findings == []
    assert outcome.checks["invariants"]["state"] == "passed" and outcome.checks["interfaces"]["state"] == "passed"


def test_a_copied_helper_is_a_blocking_duplicate_unless_justified(project):
    info, root = project
    (root / "src" / "copied.py").write_text(COPY)
    diff = _diff("src/copied.py", 1, len(COPY.splitlines()))
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/copied.py"], diff_text=diff, story=_story(), stage="pre")
    assert any("DRY" in item for item in outcome.findings), outcome.checks
    assert outcome.checks["duplicates"]["state"] == "failed"

    justified = {**_story(), "duplicate_justifications": [{"symbol": "retry_request", "reason": "The original retries HTTP only."}]}
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/copied.py"], diff_text=diff, story=justified, stage="pre")
    assert outcome.findings == []
    assert outcome.checks["duplicates"]["state"] == "warning"


def test_editing_an_existing_function_is_not_a_duplicate_of_itself(project):
    info, root = project
    edited = ORIGINAL.replace("    raise last\n", "    raise last or OSError('retry')\n")
    (root / "src" / "original.py").write_text(edited)
    diff = _diff("src/original.py", 1, len(edited.splitlines()))
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/original.py"], diff_text=diff, story=_story(), stage="pre")
    assert not any("DRY" in item for item in outcome.findings), outcome.checks


def test_java_interfaces_are_measured_too(project):
    _info, root = project
    (root / "src" / "Notifier.java").write_text(
        "public interface Notifier {\n  void send(String to);\n  void retry(String to);\n  void cancel(String to);\n}\n")
    with StateStore(project[0].state_db, project[0].workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=project[0].workspace_id, project_root=root, worktree=root,
                             changed=["src/Notifier.java"], diff_text=_diff("src/Notifier.java", 1, 5),
                             story=_story(standards={"max_methods_per_interface": 2}), stage="post", test={"passed": True})
    assert any("ISP-INTERFACE" in item for item in outcome.warnings), outcome.warnings


def test_java_dependencies_are_checked_against_the_rules(project):
    info, root = project
    from dridh.code_reacher.indexer import CodeIndexer
    from dridh.engineering import EngineeringRules

    (root / "src" / "Order.java").write_text("package orders;\npublic class Order {\n  public int total() { return 1; }\n}\n")
    (root / "src" / "Sender.java").write_text("package shipping;\nimport orders.Order;\npublic class Sender {\n  private Order order;\n}\n")
    CodeIndexer(info).index(embed=False)
    rules = EngineeringRules.from_json({
        "layers": [{"layer_id": "LAY-01", "order": 1, "name": "domain", "purpose": ""}],
        "placements": [{"component_id": "CMP-01", "layer": "domain", "context": "BC-01"},
                       {"component_id": "CMP-02", "layer": "domain", "context": "BC-01"}],
        "contexts": [{"context_id": "BC-01", "name": "Orders", "components": ["CMP-01", "CMP-02"],
                      "contract_kind": "API", "contract": "orders-api"}],
        "forbidden": [{"rule_id": "AR-01", "source": "CMP-02", "target": "CMP-01", "reason": "The sender never reaches into orders"}]})
    story = _story(rules=rules.to_json(), file_components=[["src/Sender.java", "CMP-02"], ["src/Order.java", "CMP-01"]])
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/Sender.java"], diff_text=_diff("src/Sender.java", 1, 4), story=story, stage="pre")
    assert any("AR-01" in item for item in outcome.findings), outcome.checks


def test_an_interface_contract_is_one_test_naming_both(tmp_path):
    from dridh.executor.engineering_checks import _prove_pair

    both = {"passed": True, "test_results": [
        {"name": "test_if_01_notifier_on_cmp_01", "passed": True, "skipped": False},
        {"name": "test_if_01_contract", "passed": True, "skipped": False},
        {"name": "test_notifier_on_cmp_01", "passed": True, "skipped": False}]}
    assert _prove_pair("IF-01", "CMP-01", both, tmp_path)["proven"] is True

    split = {"passed": True, "test_results": [
        {"name": "test_if_01_contract", "passed": True, "skipped": False},
        {"name": "test_notifier_on_cmp_01", "passed": True, "skipped": False}]}
    proof = _prove_pair("IF-01", "CMP-01", split, tmp_path)
    assert not proof["proven"] and proof["reason"] == "no single test names both"

    for bad in ({"name": "test_if_01_cmp_01", "passed": False, "skipped": False},
                {"name": "test_if_01_cmp_01", "passed": True, "skipped": True}):
        proof = _prove_pair("IF-01", "CMP-01", {"passed": True, "test_results": [bad]}, tmp_path)
        assert not proof["proven"] and proof["reason"] == "the test naming both failed or was skipped"

    folder = tmp_path / "static"
    (folder / "tests").mkdir(parents=True)
    (folder / "tests" / "test_contract.py").write_text("def test_if_01_on_cmp_01():\n    assert True\n")
    assert _prove_pair("IF-01", "CMP-01", {"passed": True}, folder)["proven"] is True
    (folder / "tests" / "test_contract.py").write_text("def test_if_01():\n    assert True\n")
    assert _prove_pair("IF-01", "CMP-01", {"passed": True}, folder)["reason"] == "no test file names both"
    (folder / "tests" / "test_contract.py").write_text("def test_if_01_on_cmp_01():\n    assert True\n")
    assert _prove_pair("IF-01", "CMP-01", {"passed": False}, folder)["reason"] == "the suite did not pass cleanly"


def test_an_interface_finding_says_no_single_test_names_both(project):
    info, root = project
    (root / "src" / "plain.py").write_text("def add(a, b):\n    return a + b\n")
    rules = _rules(interfaces=[{"interface_id": "IF-01", "port": "Notifier", "implementations": ["CMP-01"],
                                "contract_suite": "tests/contract/test_notifier.py"}])
    story = _story(rules=rules, interfaces=["IF-01"])
    test = {"passed": True, "test_results": [{"name": "test_if_01_contract", "passed": True, "skipped": False},
                                             {"name": "test_notifier_on_cmp_01", "passed": True, "skipped": False}]}
    with StateStore(info.state_db, info.workspace_id) as store:
        outcome = run_checks(store.read(), workspace_id=info.workspace_id, project_root=root, worktree=root,
                             changed=["src/plain.py"], diff_text=_diff("src/plain.py", 1, 2), story=story, stage="post", test=test)
    assert any("IF-01 on CMP-01: no single test names both" in item for item in outcome.findings), outcome.findings
