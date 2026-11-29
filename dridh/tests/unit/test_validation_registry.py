"""Every document kind routes to a validator; unknown kinds and documents fail closed."""

from __future__ import annotations

from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.document_contracts import validator as validator_module
from dridh.document_contracts.registry import supported_contract_versions
from dridh.validation.registry import REGISTRY, inventory, kind_of, validator_for
from dridh.workspace.documents_layout import LEGACY, DocumentLayout

ROOT = Path(__file__).resolve().parents[2]


def test_registry_matches_the_validator_dispatch_and_supported_standards():
    assert set(REGISTRY) == set(validator_module._VALIDATORS)
    for kind, entry in REGISTRY.items():
        assert validator_for(kind) is validator_module._VALIDATORS[kind]
        assert set(entry.standards) == set(supported_contract_versions())
        assert all((ROOT / fixture).is_file() for fixture in entry.fixtures)
        assert all(source in REGISTRY for source in entry.sources)


@pytest.mark.parametrize("layout", [LEGACY, DocumentLayout("docs/dridh/001-ORDER-INTAKE")], ids=["legacy", "numbered"])
def test_every_layout_path_routes_to_its_kind(layout):
    paths = {
        "use_cases": layout.use_cases(), "tdd": layout.design("order-intake"), "central_plan": layout.central_plan(),
        "test_plan": layout.test_plan(), "ledger": layout.ledger(), "component_master": layout.component_master("CMP-01"),
        "phase_file": layout.phase_file("CMP-01", 0, 1, "Order Service"),
    }
    for kind, path in paths.items():
        assert kind_of(Path(path).name) == kind


def test_unknown_kinds_and_documents_fail_closed():
    with pytest.raises(DridhError):
        validator_for("made-up")
    with pytest.raises(DridhError):
        kind_of("NOTES.md")
    assert inventory()["kinds"]["tdd"]["validator"] == "validate_tdd"
