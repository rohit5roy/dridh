"""The validation inventory: every document kind Dridh writes, the validator it routes to, and fail-closed lookup.

Paths come from ``workspace.documents_layout`` (the one path authority) and kinds from the validator's own
``classify_document``; this module only records which validator, standards and gates own each kind, so a kind without
a validator, or a document Dridh cannot classify, is an error rather than a silent pass.

Two generated documents are not validated as contracts (``REFERENCE_ONLY``): the project-structure plan and the
planning-review checklist are derived from validated records and approved with the plan, never parsed as input.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

VALIDATOR_REGISTRY_VERSION = "1.0"


@dataclass(frozen=True)
class ValidatorEntry:
    kind: str
    validator: str  # function name in dridh.document_contracts.validator
    standards: tuple[str, ...]
    sources: tuple[str, ...]  # documents this one must agree with
    gates: tuple[str, ...]  # where a failing result stops the workflow
    fixtures: tuple[str, ...]


_ALL = ("2.1.0", "2.2.0", "2.3.0", "2.4.0")
REGISTRY: dict[str, ValidatorEntry] = {entry.kind: entry for entry in (
    ValidatorEntry("use_cases", "validate_use_cases", _ALL, (), ("ideator approval", "designer start"),
                   ("tests/e2e/fixtures/planner-use-cases.md",)),
    ValidatorEntry("tdd", "validate_tdd", _ALL, ("use_cases",), ("designer approval", "planner start", "risk flags"),
                   ("tests/e2e/fixtures/planner-feature-tdd.md",)),
    ValidatorEntry("central_plan", "validate_central_plan", _ALL, ("use_cases", "tdd"), ("planner gate", "plan readiness"), ()),
    ValidatorEntry("component_master", "validate_component_master", _ALL, ("tdd", "central_plan"), ("planner gate",), ()),
    ValidatorEntry("phase_file", "validate_phase_file", _ALL, ("component_master",), ("planner gate",), ()),
    ValidatorEntry("test_plan", "validate_test_plan", _ALL, ("use_cases", "tdd"), ("planner gate", "plan readiness"), ()),
    ValidatorEntry("ledger", "validate_ledger", _ALL, ("tdd",), ("exception approval",), ()),
    ValidatorEntry("coordinator", "validate_coordinator", _ALL, (), ("coordinator query",), ()),
    ValidatorEntry("qa_log", "validate_qa_log", _ALL, (), ("coordinator query",), ()),
)}
REFERENCE_ONLY = ("project_structure", "planning_checklist")


def validator_for(kind: str) -> Callable[..., Any]:
    """The validator function of a kind; an unknown kind or a missing function is an error (fail closed)."""
    from dridh.document_contracts import validator as module

    entry = REGISTRY.get(kind)
    function = getattr(module, entry.validator, None) if entry else None
    if not callable(function):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No validator is registered for document kind {kind!r}.",
                         details=("registered: " + ", ".join(sorted(REGISTRY)),))
    return function


def kind_of(name: str, content: str = "") -> str:
    """The registered kind of a document file name, or an error when Dridh cannot classify it."""
    from dridh.document_contracts.validator import classify_document

    kind = classify_document(name, content)
    if kind is None or kind not in REGISTRY:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{name} is not a supported Dridh document; it is never accepted unvalidated.")
    return kind


def validate(name: str, content: str) -> Any:
    return validator_for(kind_of(name, content))(content, file=name)


def inventory() -> dict[str, Any]:
    """The machine-readable inventory (``dridh validate inventory``)."""
    return {"version": VALIDATOR_REGISTRY_VERSION, "reference_only": list(REFERENCE_ONLY),
            "kinds": {kind: {"validator": e.validator, "standards": list(e.standards), "sources": list(e.sources),
                             "gates": list(e.gates), "fixtures": list(e.fixtures)} for kind, e in sorted(REGISTRY.items())}}
