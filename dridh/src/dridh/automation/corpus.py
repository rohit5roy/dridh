"""The shipped qualification pilot corpus: scenario workspaces built fresh from versioned templates.

``corpus/manifest.json`` lists six scenarios over one small approved feature (Price Quote: one use case, three flows,
one component, Standards 2.3.0 with every risk flag answered). Each scenario adds files to a base project (a guard test
outside every story's paths, a contract test, a deployment file, a public API file) and names its test command and the
outcome it must have: ``RELEASE`` or ``HOLD``.

The four ``HOLD`` scenarios are forced by Dridh's own checks whatever the model writes (a gate that cannot pass, a
missing package, a required change outside the story or the design, a change to a public contract). The two
``RELEASE`` scenarios measure the configured model: it must implement, and in ``repair-converges`` usually repair, the
design for the lot to be released.

``build`` makes one scenario workspace: a Git project from the templates, a fresh Dridh workspace in ``post_approval``
mode, and the two approved documents with their approvals recorded **before** the pilot starts measuring. Those
approvals are fixture data of the corpus, attributed to ``PILOT_REVIEWER``, never a person's decision about the user's
own work, and they do not qualify anything: the pilot's report still needs a person's sign-off.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.workspace.layout import WorkspaceInfo, init_workspace

CORPUS_ROOT = Path(__file__).with_name("corpus")
PILOT_REVIEWER = "Dridh pilot corpus (fixture approval)"
_ACTOR = "pilot:corpus"
_IDEATOR_SESSION = "inquiry-0000000a1107"  # a fixed id: hex, as the services require
_DESIGNER_SESSION = "designer-0000000a1107"


def manifest() -> dict[str, Any]:
    return json.loads((CORPUS_ROOT / "manifest.json").read_text(encoding="utf-8"))


def scenarios() -> list[dict[str, Any]]:
    return list(manifest()["scenarios"])


def _copy_tree(source: Path, target: Path) -> None:
    for path in sorted(source.rglob("*")):
        if path.is_dir() or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(source).as_posix()
        # Stored under neutral names so the wheel ships them: a dotfile is not packaged, and the wheel check refuses
        # any `tests/` path (the repository's own tests must never ship).
        name = ".gitignore" if relative == "gitignore" else ("tests" + relative[len("test-suite"):] if relative.startswith("test-suite") else relative)
        destination = target / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, destination)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=Dridh pilot", "-c", "user.email=pilot@dridh.invalid", *args], cwd=cwd,
                   check=True, capture_output=True, text=True, timeout=60)


def build(scenario: dict[str, Any], target: Path, *, models: dict[str, Any] | None = None) -> WorkspaceInfo:
    """Create one scenario workspace in the empty folder ``target`` and return it, its plan not yet started."""
    target = Path(target).resolve()
    if target.exists() and any(target.iterdir()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A pilot scenario is built in an empty folder.", details=(str(target),))
    target.mkdir(parents=True, exist_ok=True)
    _copy_tree(CORPUS_ROOT / "projects" / "base", target)
    for overlay in scenario.get("project", []):
        _copy_tree(CORPUS_ROOT / "projects" / overlay, target)
    _git(target, "init", "-q", "-b", "main")
    for key, value in (("user.name", "Dridh pilot"), ("user.email", "pilot@dridh.invalid")):  # a throwaway repository's own
        _git(target, "config", key, value)  # identity: the pilot never depends on the person's Git configuration
    _git(target, "add", "-A")
    _git(target, "commit", "-q", "-m", "Pilot scenario base")

    info, _ = init_workspace(target, mode="new")
    _configure(info, scenario, models)
    _approve_documents(info)
    (target / "pilot-scenario.json").write_text(json.dumps(
        {"name": scenario["name"], "kind": scenario["kind"], "expected": scenario["expected"], "measures": scenario.get("measures", ""),
         "corpus_version": manifest()["version"]}, indent=2) + "\n", encoding="utf-8")
    return info


def _configure(info: WorkspaceInfo, scenario: dict[str, Any], models: dict[str, Any] | None) -> None:
    from dridh.config.dridh_yaml import load_config, save_config

    path = info.root / "dridh.yaml"
    config = load_config(path)
    update: dict[str, Any] = {
        "execution": config.execution.model_copy(update={
            "test_command": list(scenario["test_command"]),
            "containers": config.execution.containers.model_copy(update={"mode": "docker"}),
        }),
        "workflow": config.workflow.model_copy(update={"automation": config.workflow.automation.model_copy(update={"mode": "post_approval"})}),
    }
    if models:  # qualify the models the user configured, not OpenCode's defaults
        update["models"] = type(config.models).model_validate(models)
    save_config(path, config.model_copy(update=update))


def _approve_documents(info: WorkspaceInfo) -> None:
    from dridh.coordinator.lifecycle import FeatureLifecycle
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

    spec = manifest()
    use_case_text = (CORPUS_ROOT / spec["documents"]["use_cases"]).read_text(encoding="utf-8")
    design_text = (CORPUS_ROOT / spec["documents"]["design"]).read_text(encoding="utf-8")
    use_case_check, design_check = validate_use_cases(use_case_text, file="001-USE-CASES.md"), validate_tdd(design_text, file="002-TECHNICAL-DESIGN.md")
    if not use_case_check.ok or not design_check.ok:
        raise DridhError(ErrorCode.STATE_CORRUPT, "The packaged pilot corpus documents do not validate.",
                         details=tuple(str(f.code) for f in (*use_case_check.findings, *design_check.findings))[:5])

    with StateStore(info.state_db, info.workspace_id):
        pass
    lifecycle = FeatureLifecycle(info)
    feature = lifecycle.create_feature(spec["feature"], actor=_ACTOR)
    layout = DocumentLayout(feature["documents_folder"])
    use_case_rel, design_rel = layout.use_cases(), layout.design(feature["slug"])
    for relative, text in ((use_case_rel, use_case_text), (design_rel, design_text)):
        (info.project_root / relative).parent.mkdir(parents=True, exist_ok=True)
        (info.project_root / relative).write_text(text, encoding="utf-8")

    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        documents, reviews = DocumentRepository(connection, info.workspace_id), ReviewRepository(connection, info.workspace_id)
        recorded: dict[str, dict[str, Any]] = {}
        for key, relative, text, kind, check, validator in (
                ("use_cases", use_case_rel, use_case_text, "use_cases", use_case_check, "ideator.use_cases"),
                ("design", design_rel, design_text, "tdd", design_check, "designer.tdd")):
            revision, _ = documents.record_revision(relative_path=relative, document_type=kind, content=text,
                                                    standards_version=STANDARDS_VERSION, source_path=str(info.project_root / relative))
            documents.record_validation(revision_id=revision.id, validator=validator, validator_version=f"dridh-{STANDARDS_VERSION}",
                                        result=check)
            meta = documents.document_metadata(relative)
            assert meta is not None
            if key == "use_cases":
                UseCaseRepository(connection, info.workspace_id).replace_projection(
                    document_id=str(meta["id"]), revision_id=revision.id, model=validated_model(text, "001-USE-CASES.md"))
            else:
                DesignRepository(connection, info.workspace_id).replace_tdd(
                    document_id=str(meta["id"]), revision_id=revision.id, model=validated_tdd_model(text, "002-TECHNICAL-DESIGN.md"))
            review_id = reviews.create_review(document_id=str(meta["id"]), revision_id=revision.id, reviewer=PILOT_REVIEWER, actor=_ACTOR)
            approval_id = reviews.decide(review_id, decision="APPROVED", reviewer=PILOT_REVIEWER, actor=_ACTOR, revision_id=revision.id,
                                         reason="Pilot corpus fixture: the scenario starts from an approved design.")
            recorded[key] = {"path": relative, "document_id": str(meta["id"]), "revision_id": revision.id, "sha256": content_hash(text),
                             "review_id": review_id, "approval_id": approval_id, "text": text}

    now = datetime.now(UTC).isoformat(timespec="seconds")
    use_cases, design = recorded["use_cases"], recorded["design"]
    IdeatorService(info)._save({  # noqa: SLF001 - the corpus seeds a finished, approved session as the Ideator would leave it
        "schema": IDEATOR_SCHEMA, "schema_version": 1, "session_id": _IDEATOR_SESSION, "status": "APPROVED",
        "objective": "Price Quote (pilot corpus).", "existing_context": "", "questions": [], "proposal": None, "discovery_summary": None,
        "generated": {"path": use_cases["path"], "revision_id": use_cases["revision_id"], "sha256": use_cases["sha256"],
                      "review_id": use_cases["review_id"], "document_content": use_cases["text"]},
        "handoff": None, "jev": None, "review_id": use_cases["review_id"], "approval_id": use_cases["approval_id"],
        "approved_by": PILOT_REVIEWER, "approved_at": now,
    })
    DesignerService(info)._save({  # noqa: SLF001
        "schema": DESIGNER_SCHEMA, "schema_version": 1, "session_id": _DESIGNER_SESSION, "status": "APPROVED",
        "feature": "Price Quote", "feature_slug": feature["slug"], "objective": "The approved Price Quote design (pilot corpus).",
        "ideator_session_id": _IDEATOR_SESSION,
        "source": {"path": use_cases["path"], "document_id": use_cases["document_id"], "revision_id": use_cases["revision_id"],
                   "sha256": use_cases["sha256"]},
        "existing_context": "", "code_reacher_evidence": "New codebase: the pilot project has no code to index.",
        "inquirer": {"summary": "Pilot corpus design.", "key_facts": [], "gaps": []}, "questions": [],
        "generated": {"path": design["path"], "revision_id": design["revision_id"], "sha256": design["sha256"],
                      "review_id": design["review_id"], "components": [], "traceability": []},
        "handoff": {"summary": "Pilot corpus design.", "concerns": []}, "review_id": design["review_id"],
        "approval_id": design["approval_id"], "approved_by": PILOT_REVIEWER, "approved_at": now,
    })
    lifecycle.bind_session(feature["slug"], "ideator_session_id", _IDEATOR_SESSION, actor=_ACTOR)
    lifecycle.bind_session(feature["slug"], "designer_session_id", _DESIGNER_SESSION, actor=_ACTOR)
    for gate in (IdeatorService(info).gate(_IDEATOR_SESSION), DesignerService(info).gate(_DESIGNER_SESSION)):
        if not gate.get("unlocked"):
            raise DridhError(ErrorCode.STATE_CORRUPT, "A pilot scenario's approved documents did not unlock their gate.", details=(str(gate)[:300],))
    lifecycle.sync(feature["slug"], actor=_ACTOR)
