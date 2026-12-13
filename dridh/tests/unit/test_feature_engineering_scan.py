"""The feature-wide engineering scan: what parallel stories only show once they are merged."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dridh.code_reacher.indexer import CodeIndexer
from dridh.delivery.feature_scan import scan_feature
from dridh.engineering import EngineeringRules
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

HELPER = '''def normalise_sku(raw):
    text = raw.strip().upper()
    text = text.replace(" ", "-")
    if not text:
        return "UNKNOWN"
    return text
'''


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "catalog"
    (root / "src").mkdir(parents=True)
    (root / "src" / "pricing.py").write_text(HELPER)
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    CodeIndexer(info).index(embed=False)
    return info, root


RULES = EngineeringRules.from_json({
    "layers": [{"layer_id": "LAY-01", "order": 1, "name": "domain", "purpose": ""}],
    "placements": [{"component_id": "CMP-01", "layer": "domain", "context": "BC-01"},
                   {"component_id": "CMP-02", "layer": "domain", "context": "BC-01"}],
    "contexts": [{"context_id": "BC-01", "name": "Catalog", "components": ["CMP-01", "CMP-02"],
                  "contract_kind": "API", "contract": "catalog-api"}],
})


def test_two_stories_that_wrote_the_same_helper_are_a_blocking_feature_finding(project):
    info, root = project
    (root / "src" / "shipping.py").write_text(HELPER.replace("normalise_sku", "normalise_sku_shipping"))
    with StateStore(info.state_db, info.workspace_id) as store:
        first = scan_feature(connection=store.read(), workspace_id=info.workspace_id, project_root=root, root=root,
                             changed=["src/pricing.py", "src/shipping.py"], rules=RULES,
                             file_components=[["src/pricing.py", "CMP-01"], ["src/shipping.py", "CMP-02"]],
                             standards={"duplicate_blocking": 0.95, "duplicate_warning": 0.9})
        blocking = [f for f in first["findings"] if f["blocking"]]
        assert blocking, first
        assert all(f["id"].startswith("ENG-") for f in blocking)
        accepted = {f["id"]: {"reviewer": "Rohit", "expires": "2099-01-01", "reason": "Two repos need their own copy."} for f in blocking}
        second = scan_feature(connection=store.read(), workspace_id=info.workspace_id, project_root=root, root=root,
                              changed=["src/pricing.py", "src/shipping.py"], rules=RULES,
                              file_components=[["src/pricing.py", "CMP-01"], ["src/shipping.py", "CMP-02"]],
                              standards={"duplicate_blocking": 0.95, "duplicate_warning": 0.9}, accepted=accepted)
    assert second["blocking"] == 0
    assert all(f.get("exception", {}).get("reviewer") == "Rohit" for f in second["findings"] if not f["blocking"])


def test_a_dependency_that_breaks_a_forbidden_rule_is_found_across_stories(project):
    info, root = project
    (root / "src" / "sender.py").write_text("from pricing import normalise_sku\n\ndef send(order):\n    return normalise_sku(order)\n")
    rules = EngineeringRules.from_json({
        **RULES.to_json(),
        "forbidden": [{"rule_id": "AR-01", "source": "CMP-02", "target": "CMP-01", "contract": "-", "reason": "The domain never knows the sender",
                       "forbidden": True}],
    })
    with StateStore(info.state_db, info.workspace_id) as store:
        result = scan_feature(connection=store.read(), workspace_id=info.workspace_id, project_root=root, root=root,
                              changed=["src/pricing.py", "src/sender.py"], rules=rules,
                              file_components=[["src/pricing.py", "CMP-01"], ["src/sender.py", "CMP-02"]],
                              standards={"duplicate_blocking": 2.0, "duplicate_warning": 1.0})
    assert any(f["rule"] == "AR-01" for f in result["findings"]), result


def test_the_delivery_gate_is_pass_with_warnings_and_fail_only_when_blocking():
    from dridh.delivery.engine import feature_gate_status

    assert feature_gate_status({"blocking": 0, "warnings": 3}) == "PASS"  # a warning is not a gate status
    assert feature_gate_status({"blocking": 1, "warnings": 0}) == "FAIL"


def test_a_findings_id_does_not_change_when_its_lines_move(project):
    info, root = project
    copy = HELPER.replace("normalise_sku", "normalise_sku_shipping")
    (root / "src" / "shipping.py").write_text(copy)

    def ids() -> set[str]:
        with StateStore(info.state_db, info.workspace_id) as store:
            result = scan_feature(connection=store.read(), workspace_id=info.workspace_id, project_root=root, root=root,
                                  changed=["src/pricing.py", "src/shipping.py"], rules=RULES,
                                  file_components=[["src/pricing.py", "CMP-01"], ["src/shipping.py", "CMP-02"]],
                                  standards={"duplicate_blocking": 0.95, "duplicate_warning": 0.9})
        return {finding["id"] for finding in result["findings"]}

    first = ids()
    (root / "src" / "shipping.py").write_text("\n\n" + copy)  # the same code, two lines lower
    assert first and ids() == first


def test_old_duplication_in_a_touched_file_is_not_the_features(project):
    info, root = project
    (root / "src" / "legacy.py").write_text(HELPER)  # pre-existing copy, already indexed
    # Both files are "changed" by the feature, but the diff adds only an unrelated line in pricing.py.
    (root / "src" / "pricing.py").write_text(HELPER + "\nVERSION = 2\n")
    diff = "+++ b/src/pricing.py\n@@ -9,0 +10,1 @@\n+VERSION = 2\n"
    with StateStore(info.state_db, info.workspace_id) as store:
        result = scan_feature(connection=store.read(), workspace_id=info.workspace_id, project_root=root, root=root,
                              changed=["src/pricing.py", "src/legacy.py"], rules=RULES,
                              file_components=[["src/pricing.py", "CMP-01"], ["src/legacy.py", "CMP-02"]],
                              standards={"duplicate_blocking": 0.95, "duplicate_warning": 0.9}, diff_text=diff)
    assert not [f for f in result["findings"] if f["check"] == "duplicate"], result
