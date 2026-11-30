"""Seed a fully reconciled, fixture-approved baseline for tests.

The use-case and TDD documents are deterministic contract fixtures. Their review
approvals are inserted only into isolated temporary workspaces; no production
workspace or user approval record is touched.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from dridh.designer.service import SESSION_SCHEMA as DESIGNER_SCHEMA
from dridh.designer.service import DesignerService
from dridh.document_contracts.validator import STANDARDS_VERSION, validate_tdd, validate_use_cases
from dridh.ideator.service import SESSION_SCHEMA as IDEATOR_SCHEMA
from dridh.ideator.service import IdeatorService
from dridh.state.design import DesignRepository, validated_tdd_model
from dridh.state.documents import DocumentRepository, content_hash
from dridh.state.reviews import ReviewRepository
from dridh.state.store import StateStore
from dridh.state.usecases import UseCaseRepository, validated_model
from dridh.workspace.documents_layout import DocumentLayout
from dridh.workspace.layout import WorkspaceInfo, init_workspace

IDEATOR_SESSION = "inquiry-000000000013"
DESIGNER_SESSION = "designer-000000000013"


DIAGRAMS = {
    "### System Context and Architecture\n": (
        "```mermaid\nflowchart LR\n  customer([Customer]) -->|places order| api[Order API]\n  api --> svc[CMP-01 Order Service]\n"
        "  svc -->|order.created| bus[(Event bus)]\n  bus --> notify[CMP-02 Notification Service]\n  notify -->|email| customer\n"
        "  svc --> db[(Orders DB)]\n```\n\n"),
    "### Internal and External Data Flow\n": (
        "```mermaid\nsequenceDiagram\n  participant C as Customer\n  participant O as Order Service\n  participant P as Payment provider\n"
        "  participant N as Notification Service\n  C->>O: Submit order\n  O->>P: Authorise payment (idempotency key)\n  P-->>O: Authorised\n"
        "  O-->>C: Order confirmed\n  O-)N: order.created\n  N-->>C: Confirmation email\n```\n\n"),
}


def seed_approved_baseline(project: Path, *, feature: str | None = None, design_approved: bool = True,
                           design_ticked: int = 0, diagrams: bool = False,
                           component_lines: dict[str, list[str]] | None = None) -> tuple[WorkspaceInfo, str]:
    """Create a new-codebase workspace with approved Use Case and TDD revisions.

    ``feature``: create that feature first and keep the documents in its folder (``docs/dridh/001-.../``), with the
    Ideator and Designer sessions bound to it, as the lifecycle does. Without it the fixture documents sit at fixed
    paths in the project root (approved documents may live at any path; only generated ones follow the layout).
    ``design_approved=False`` leaves the TDD waiting for review with ``design_ticked`` checklist items ticked.
    ``diagrams=True`` adds two Mermaid diagrams to the TDD (a flowchart and a sequence diagram).
    ``component_lines`` adds lines under a component, e.g. {"CMP-02": ["- Repository: notifications"]}, as a design for
    several repositories has them.
    """
    project = Path(project).resolve()
    project.mkdir(parents=True, exist_ok=True)
    fixture_dir = Path(__file__).parent / "fixtures"
    use_case_text = (fixture_dir / "planner-use-cases.md").read_text(encoding="utf-8")
    tdd_text = (fixture_dir / "planner-feature-tdd.md").read_text(encoding="utf-8")
    for component, lines in (component_lines or {}).items():
        heading = re.search(rf"(?m)^### {component}: .*\n\n(?:- .*\n)*", tdd_text)
        if heading is None:
            raise AssertionError(f"the fixture TDD has no {component}")
        tdd_text = tdd_text[:heading.end()] + "".join(f"{line}\n" for line in lines) + tdd_text[heading.end():]
    if diagrams:
        for heading, block in DIAGRAMS.items():
            tdd_text = tdd_text.replace(heading, heading + "\n" + block, 1)

    use_case_validation = validate_use_cases(use_case_text, file="001-USE-CASES.md")
    if not use_case_validation.ok:
        raise AssertionError(f"fixture Use Cases are invalid: {use_case_validation.errors[:5]}")
    tdd_validation = validate_tdd(tdd_text, file="feature_tdd.md")
    if not tdd_validation.ok:
        raise AssertionError(f"fixture TDD is invalid: {tdd_validation.errors[:5]}")

    info, _created = init_workspace(project, mode="new")
    layout, feature_row = None, None  # without a feature, the fixture keeps its documents at fixed paths (any path may hold them)
    if feature:
        from dridh.coordinator.lifecycle import FeatureLifecycle

        with StateStore(info.state_db, info.workspace_id):
            pass
        feature_row = FeatureLifecycle(info).create_feature(feature, actor="test:fixture")
        layout = DocumentLayout(feature_row["documents_folder"])
    use_case_rel = layout.use_cases() if layout else "001-USE-CASES.md"
    tdd_rel = layout.design() if layout else "feature_tdd.md"
    use_case_path = project / use_case_rel
    tdd_path = project / tdd_rel
    use_case_path.parent.mkdir(parents=True, exist_ok=True)
    use_case_path.write_text(use_case_text, encoding="utf-8")
    tdd_path.write_text(tdd_text, encoding="utf-8")
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with StateStore(info.state_db, info.workspace_id) as store:
        with store.transaction() as connection:
            documents = DocumentRepository(connection, info.workspace_id)
            use_case_revision, _ = documents.record_revision(
                relative_path=use_case_rel,
                document_type="use_cases",
                content=use_case_text,
                standards_version=STANDARDS_VERSION,
                source_path=str(use_case_path),
            )
            documents.record_validation(
                revision_id=use_case_revision.id,
                validator="ideator.use_cases",
                validator_version=f"dridh-{STANDARDS_VERSION}",
                result=use_case_validation,
            )
            use_case_meta = documents.document_metadata(use_case_rel)
            assert use_case_meta is not None
            use_case_model = validated_model(use_case_text, "001-USE-CASES.md")
            UseCaseRepository(connection, info.workspace_id).replace_projection(
                document_id=str(use_case_meta["id"]),
                revision_id=use_case_revision.id,
                model=use_case_model,
            )
            reviews = ReviewRepository(connection, info.workspace_id)
            use_case_review_id = reviews.create_review(
                document_id=str(use_case_meta["id"]),
                revision_id=use_case_revision.id,
                reviewer="isolated fixture",
                actor="test:fixture",
            )
            use_case_approval_id = reviews.decide(
                use_case_review_id,
                decision="APPROVED",
                reviewer="isolated fixture",
                reason="Fixture baseline for isolated Planner acceptance testing.",
                actor="test:fixture",
                revision_id=use_case_revision.id,
            )

            tdd_revision, _ = documents.record_revision(
                relative_path=tdd_rel,
                document_type="tdd",
                content=tdd_text,
                standards_version=STANDARDS_VERSION,
                source_path=str(tdd_path),
            )
            documents.record_validation(
                revision_id=tdd_revision.id,
                validator="designer.tdd",
                validator_version="1",
                result=tdd_validation,
            )
            tdd_meta = documents.document_metadata(tdd_rel)
            assert tdd_meta is not None
            tdd_model = validated_tdd_model(tdd_text, "feature_tdd.md")
            DesignRepository(connection, info.workspace_id).replace_tdd(
                document_id=str(tdd_meta["id"]),
                revision_id=tdd_revision.id,
                model=tdd_model,
            )
            tdd_review_id = reviews.create_review(
                document_id=str(tdd_meta["id"]),
                revision_id=tdd_revision.id,
                reviewer="isolated fixture",
                actor="test:fixture",
            )
            tdd_approval_id = None
            if design_approved:
                tdd_approval_id = reviews.decide(
                    tdd_review_id,
                    decision="APPROVED",
                    reviewer="isolated fixture",
                    reason="Fixture TDD baseline for isolated Planner acceptance testing.",
                    actor="test:fixture",
                    revision_id=tdd_revision.id,
                )
            else:
                from dridh.designer.service import REVIEW_CHECKLIST

                for index, item in enumerate(REVIEW_CHECKLIST):
                    reviews.set_checklist(tdd_review_id, item, index < design_ticked, actor="human:fixture")

    ideator = IdeatorService(info)
    ideator._save({
        "schema": IDEATOR_SCHEMA,
        "schema_version": 1,
        "session_id": IDEATOR_SESSION,
        "status": "APPROVED",
        "objective": "Order Intake approved fixture baseline.",
        "existing_context": "",
        "questions": [],
        "proposal": None,
        "discovery_summary": None,
        "generated": {
            "path": use_case_rel,
            "revision_id": use_case_revision.id,
            "sha256": content_hash(use_case_text),
            "review_id": use_case_review_id,
            "document_content": use_case_text,
        },
        "handoff": None,
        "jev": None,
        "review_id": use_case_review_id,
        "approval_id": use_case_approval_id,
        "approved_by": "isolated fixture",
        "approved_at": now,
    })

    designer = DesignerService(info)
    designer._save({
        "schema": DESIGNER_SCHEMA,
        "schema_version": 1,
        "session_id": DESIGNER_SESSION,
        "status": "APPROVED" if design_approved else "IN_REVIEW",
        "feature": "Order Intake",
        "feature_slug": "order-intake",
        "objective": "Produce the approved Order Intake technical design.",
        "ideator_session_id": IDEATOR_SESSION,
        "source": {
            "path": use_case_rel,
            "document_id": str(use_case_meta["id"]),
            "revision_id": use_case_revision.id,
            "sha256": content_hash(use_case_text),
        },
        "existing_context": "",
        "code_reacher_evidence": "New codebase fixture; no existing repository index is required.",
        "inquirer": {"summary": "Fixture technical design facts.", "key_facts": [], "gaps": []},
        "questions": [],
        "generated": {
            "path": tdd_rel,
            "revision_id": tdd_revision.id,
            "sha256": content_hash(tdd_text),
            "review_id": tdd_review_id,
            "components": [],
            "traceability": [],
        },
        "handoff": {"summary": "Fixture TDD baseline.", "concerns": []},
        "review_id": tdd_review_id,
        "approval_id": tdd_approval_id,
        "approved_by": "isolated fixture" if design_approved else None,
        "approved_at": now if design_approved else None,
    })
    if feature_row is not None:
        from dridh.coordinator.lifecycle import FeatureLifecycle

        FeatureLifecycle(info).bind_session(feature_row["slug"], "ideator_session_id", IDEATOR_SESSION, actor="test:fixture")
        FeatureLifecycle(info).bind_session(feature_row["slug"], "designer_session_id", DESIGNER_SESSION, actor="test:fixture")

    use_case_gate = ideator.gate(IDEATOR_SESSION)
    tdd_gate = designer.gate(DESIGNER_SESSION)
    if not use_case_gate.get("unlocked"):
        raise AssertionError(f"Fixture Use Case gate did not unlock: {use_case_gate}")
    if design_approved and not tdd_gate.get("unlocked"):
        raise AssertionError(f"Fixture TDD gate did not unlock: {tdd_gate}")
    return info, DESIGNER_SESSION


def tick_review(workspace: WorkspaceInfo, review_id: str) -> None:
    """Stand in for the human ticking every review checklist item (approval is refused until that is done)."""
    from dridh.state.reviews import ReviewRepository
    from dridh.state.store import StateStore

    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        repository = ReviewRepository(connection, workspace.workspace_id)
        for item in repository.get_review(review_id)["checklist"]:
            repository.set_checklist(review_id, item["item"], True, actor="human:test")
