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
