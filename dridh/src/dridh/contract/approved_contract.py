"""The Approved Feature Contract: everything later stages must stay inside, built by Python from the two documents a
person approved, never by a model.

It is read from the exact Use Case and Technical Design revisions a plan is bound to (``payload["source"]`` of the
Planner session), so a later edit to either document cannot leak in: the contract a plan was checked against is the
contract it runs under. Its digest binds DRIDH-AUTO decisions to that baseline.

Contents (all canonical IDs, in document order):

* the source revisions and SHA-256 hashes, and the Standards version of each document;
* actors, use cases, flows (with branch origins) and the Journey Map (Table 1C) links;
* components, the flow-to-component mapping (Table 13) and the approved API/event references;
* the structured risk flags (Standards 2.3.0); ``None`` for a 2.2.0 design, which the risk engine treats as unknown
  (every story goes to human review) rather than as "no risk".

Story-level contracts stay in ``planner.contract`` (``story_contract``, ``approved_signatures``); this module composes
them into the feature-level view and adds no second story-contract model.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo

CONTRACT_VERSION = "1"


def _digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def build_contract(use_case_text: str, tdd_text: str, source: dict[str, Any]) -> dict[str, Any]:
    """The contract from the two approved texts and their source record. Pure: same input, same contract and digest."""
    from dridh.document_contracts.validator import document_standards_version
    from dridh.planner.contract import story_contract  # noqa: F401 - the story-level contract this composes
    from dridh.state.design import parse_tdd_model
    from dridh.state.usecases import parse_use_case_model

    use_cases = parse_use_case_model(use_case_text)
    tdd = parse_tdd_model(tdd_text)
    from dridh.risk.flags import parse_risk_flags

    body = {
        "contract_version": CONTRACT_VERSION,
        "source": {key: source.get(key) for key in ("use_case_revision_id", "use_case_sha256", "tdd_revision_id", "tdd_sha256")},
        "standards": {"use_cases": document_standards_version(use_case_text), "tdd": document_standards_version(tdd_text)},
        "actors": [a.actor_id for a in use_cases.actors],
        "use_cases": [{"id": u.use_case_id, "actor": u.primary_actor_id} for u in use_cases.use_cases],
        "flows": [{"id": f.flow_id, "use_case": f.parent_use_case_id, "type": f.flow_type, "origin": f.origin_step_flow_id}
                  for f in use_cases.flows],
        "journey": [{"use_case": link.use_case_id, "relation": link.relation, "reference": link.reference,
                     "condition": link.condition} for link in use_cases.links],
        "components": [c.component_id for c in tdd.components],
        "mapping": [{"use_case": m.use_case_id, "flow": m.flow_id, "component": m.component_id} for m in tdd.mappings],
        "api_events": [{"use_case": e.use_case_id, "flow": e.flow_id, "component": e.component_id, "kind": e.reference_kind, "name": e.reference_name}
                       for e in tdd.api_events],
        "risk_flags": parse_risk_flags(tdd_text),
    }
    return {**body, "digest": _digest(body)}


def feature_contract(workspace: WorkspaceInfo, planner_session_id: str) -> dict[str, Any]:
    """The contract the given plan is bound to, read from the stored source revisions."""
    from dridh.planner.service import PlannerService
    from dridh.state.documents import DocumentRepository
    from dridh.state.store import StateStore

    payload = PlannerService(workspace)._load(planner_session_id)  # noqa: SLF001
    source = payload.get("source") or {}
    if not source.get("use_case_revision_id") or not source.get("tdd_revision_id"):
        raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "The plan is not bound to approved Use Case and Technical Design revisions.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        documents = DocumentRepository(store.read(), workspace.workspace_id)
        use_case_text = documents.stored_content(source["use_case_revision_id"])
        tdd_text = documents.stored_content(source["tdd_revision_id"])
    if not use_case_text or not tdd_text:
        raise DridhError(ErrorCode.STATE_CORRUPT, "The approved source revisions are not stored; the contract cannot be built.")
    return build_contract(use_case_text, tdd_text, source)
