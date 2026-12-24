"""Technical Designer: approved-baseline inquiry, TDD generation and review."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.document_contracts.identifiers import CoordinatorIdAllocator
from dridh.document_contracts.registry import load_contract_bundle
from dridh.document_contracts.validator import (
    H_TRACE,
    STANDARDS_VERSION,
    TDD_SECTIONS,
    sanitize_tdd,
    validate_tdd,
)
from dridh.ideator.service import ANSWER_CHARS, IdeatorService, _atomic_pair, _atomic_write, added_answer
from dridh.integrations.opencode import AgentRunError, OpenCodeRunner
from dridh.orchestration.repair import call_with_repair
from dridh.orchestration.steps import StepStore
from dridh.research.handoff import research_references
from dridh.risk.flags import RISK_FLAGS
from dridh.state.design import DesignRepository, validated_tdd_model
from dridh.state.documents import DocumentRepository, content_hash
from dridh.state.reviews import ReviewRepository
from dridh.state.store import StateStore
from dridh.state.usecases import UseCaseRepository
from dridh.ui.now import doing
from dridh.workspace.documents_layout import UNASSIGNED, session_layout
from dridh.workspace.layout import WorkspaceInfo

SESSION_SCHEMA = "dridh.technical-inquiry"
SESSION_VERSION = 1
SESSION_ID = re.compile(r"^designer-[0-9a-f]{12}$")
FEATURE_SLUG = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
TDD_VALIDATOR = "designer.tdd"
TDD_VALIDATOR_VERSION = "1"
REVIEW_CHECKLIST = (  # what only a person can judge
    "It does what the approved use cases say, with their rules and numbers.",
    "I can live with the big decisions, and with the ones that are hard to undo.",
    "The open questions and risks it lists are acceptable for now.",
)
CHECKED_BY_DRIDH = (  # what the validators below establish before a design is shown at all
    "Approved Use Case revision and SHA-256 match the current source.",
    "Every approved Use Case and flow is represented in Table 13.",
    "Every CMP-NN component is defined in this TDD and has an accountable boundary.",
    "DD-N decisions include context, alternatives, rationale and reversibility.",
    "Open questions, assumptions, evidence gaps and one-way-door decisions are explicit.",
    "API and event contracts are documented or explicitly marked not applicable with a reason.",
    "Data ownership, persistence, keys, indexes and retention are addressed or marked not applicable.",
    "Security, privacy, quality, migration, rollback, monitoring, failures and cost are addressed.",
    "Every approved business rule and limit says how it is met, with a worked example.",
    "Deterministic TDD validation passes and the SQLite design projection is current.",
)
TOPICS: tuple[tuple[str, str, str], ...] = (
    ("existing_systems", "Existing systems and responsibilities", "List each relevant system/service, its current responsibility, owner and evidence."),
    ("repositories", "Repositories and implementation location", "Which repositories/services should contain this change? Supply Code Reacher evidence or confirm the repository and owning team."),
    ("components", "New and existing components", "Which components are new or existing, and what responsibilities do they own?"),
    ("boundaries", "Component boundaries and data ownership", "Where are component boundaries, system-of-record ownership and consistency boundaries?"),
    ("integrations", "Internal and external integrations", "Which systems integrate, who owns each dependency, and what are the failure/availability expectations?"),
    ("apis_events", "APIs, events and contracts", "Which API operations/events change? Include consumers, compatibility, auth, idempotency and contract evidence."),
    ("data_lifecycle", "Data persistence and lifecycle", "What data is stored, keys/indexes, retention, deletion, archival, backup and migration requirements?"),
    ("security_privacy", "Security, privacy and threat boundaries", "What are the trust boundaries, data classifications, authentication, authorisation, secrets and threat controls?"),
    ("scale_availability", "Scale, throughput and availability", "What volumes, peaks, latency, availability and recovery objectives are known? Mark estimates as assumptions."),
    ("failure_recovery", "Failure modes and recovery", "What can fail, how are retries/idempotency/dead letters/reconciliation handled, and what is the recovery owner?"),
    ("migration_rollback", "Migration and rollback", "What must be migrated, deployment ordering, compatibility, rollback triggers and recovery strategy?"),
    ("monitoring", "Monitoring and alerting", "Which service, business and security signals, dashboards, alerts and on-call responsibilities are required?"),
    ("cost_effort", "Cost and level of effort", "What are the material compute, storage, vendor and operating costs, and what effort ranges are supportable by evidence?"),
    ("test_strategy", "Test strategy and environments", "What unit, integration, contract, security, performance and journey tests run, with which real dependencies/environments?"),
    ("one_way_doors", "One-way-door architecture decisions", "Which decisions are costly to reverse, what alternatives were evaluated and who must approve them?"),
    ("dependencies_reviewers", "Team dependencies and reviewers", "Which teams, reviewers and external commitments are required, and who is accountable?"),
)

RULE_TYPES = ("BUSINESS_RULE", "BOUNDARY")  # the approved flows that state a rule or a limit

DEFAULT_SECTIONS = {
    "document_purpose": "This document specifies the technical design for the approved feature baseline and is intended for engineering, architecture, security, QA and operational review.",
    "blocking_reviewers": "OPEN — identify an accountable architecture/engineering reviewer and each impacted team before approval.",
    "problem_resources": "Derived from the approved Use Case source. See the traceability matrix and the source reference in Document Control.",
    "definitions": "N/A — no additional terminology was supplied beyond the approved requirements. Add definitions when a technical term is ambiguous.",
    "scope": "OPEN — the design scope must remain within the approved Use Case baseline and the component/flow traceability below.",
    "out_of_scope": "N/A — no additional technical exclusions were evidenced. Preserve the approved Use Case out-of-scope boundary.",
    "target_dates": "N/A — no committed dates were supplied. Do not infer delivery commitments from estimates.",
    "design_summary": "OPEN — the design generator did not supply an evidence-backed architecture summary.",
    "system_context": "OPEN — add a system/context diagram only when the system boundaries and dependencies are supported by evidence.",
    "internal_external_flow": "OPEN — describe request, persistence, event and recovery paths from verified contracts and evidence.",
    "data_ownership": "OPEN — record system-of-record ownership, keys, indexes, retention and lifecycle where applicable.",
    "scalability": "OPEN — quantify capacity and growth from evidence; do not present assumptions as measured facts.",
    "dependencies": "OPEN — confirm each dependency owner, required commitment and failure impact.",
    "api_design": "N/A — no API design was evidenced. Confirm this with the relevant owner before approval.",
    "events": "N/A — no event change was evidenced. Confirm this with the relevant owner before approval.",
    "data_model": "OPEN — document the persistence model, identifiers, constraints, indexes, retention and recovery.",
    # Standards 2.4.0: when these are not defined, every check that needs them says so; none passes silently.
    "architecture_rules": "N/A — no layers or component dependencies were stated; the architecture checks report 'not defined in the design'.",
    "bounded_contexts": "N/A — no bounded contexts were stated; the context checks report 'not defined in the design'.",
    "domain_model": "N/A — no aggregates or invariants were stated; the invariant checks report 'not defined in the design'.",
    "interfaces": "N/A — no interface with several implementations was stated; the contract checks report 'not defined in the design'.",
    "glossary": "N/A — no domain terms needed defining.",
    "engineering_standards": "N/A — the project defaults in `dridh.yaml` (`standards:`) are used.",
    "quality_approach": "OPEN — align the QA strategy to each approved success, alternate, exception and boundary flow.",
    "cost": "OPEN — estimate material infrastructure/vendor/operating cost and state all assumptions.",
    "security_privacy": "OPEN — record trust boundaries, authentication, authorisation, secret handling, encryption, privacy and threat controls.",
    "effort": "OPEN — provide evidence-based effort ranges, dependencies and confidence; do not fabricate precision.",
    "technical_alternatives": "OPEN — document credible alternatives for material technical choices and link the corresponding DD-N.",
    "migration": "N/A — no migration details were supplied. Confirm whether any state, traffic, configuration or contract migration applies.",
    "rollback": "OPEN — define rollback triggers, data consistency actions and recovery validation.",
    "feature_flags": "N/A — no feature flag was evidenced. Confirm applicability with the delivery owner.",
    "feature_logic": "OPEN — describe the implementation logic and behaviour derived from approved flows.",
    "scaling_estimate": "OPEN — quantify scale using sourced measurements or explicitly labelled assumptions.",
    "monitoring": "OPEN — identify measurable signals, alerts, dashboards and on-call ownership.",
    "failure_recovery": "OPEN — define timeouts, retries, idempotency, reconciliation, dead-letter and operator recovery behaviour.",
    "acceptance": "Every row in Table 13 must be implemented and tested; no approved flow may be silently omitted.",
    "ai_systems": "N/A — no AI system was evidenced in this design. Revisit if the design introduces model inference or automated decisions.",
    "references": "See the approved Use Case source revision and the evidence references recorded in this technical inquiry.",
}

def _now() -> str:
    return datetime.now(UTC).isoformat()

def _sha(text: str) -> str:
    return hashlib.sha256(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()

def _strings(value: Any, field: str, *, maximum: int = 100) -> list[str]:
    if not isinstance(value, list) or len(value) > maximum or any(not isinstance(item, str) or not item.strip() for item in value):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{field} must be an array of {maximum} or fewer non-empty strings.")
    return [item.strip() for item in value]

def _risk_controls(value: Any) -> list[dict[str, str]]:
    """Table 16: every risk flag exactly once, YES or NO, with a rationale (Standards 2.3.0). Missing is not NO."""
    if not isinstance(value, list):
        raise DridhError(ErrorCode.WORKER_FAILED, "risk_controls must answer every risk flag.", details=("expected: " + ", ".join(RISK_FLAGS),))
    answers: dict[str, dict[str, str]] = {}
    for index, item in enumerate(value):
        if not isinstance(item, dict) or item.get("flag") not in RISK_FLAGS:
            raise DridhError(ErrorCode.WORKER_FAILED, f"risk_controls[{index}] names an unknown flag.", details=(str(item)[:200],))
        if item["flag"] in answers:
            raise DridhError(ErrorCode.WORKER_FAILED, f"risk flag {item['flag']} is answered twice.")
        flag_value = str(item.get("value", "")).strip().upper()
        if flag_value not in ("YES", "NO"):
            raise DridhError(ErrorCode.WORKER_FAILED, f"risk flag {item['flag']} must be YES or NO.")
        answers[item["flag"]] = {"flag": item["flag"], "value": flag_value,
                                 "rationale": _required_text(item.get("rationale"), f"risk_controls[{index}].rationale", limit=400).replace("|", "/").replace("\n", " ")}
    missing = [flag for flag in RISK_FLAGS if flag not in answers]
    if missing:
        raise DridhError(ErrorCode.WORKER_FAILED, "Every risk flag must be answered; a missing flag is not NO.", details=tuple(missing))
    return [answers[flag] for flag in RISK_FLAGS]


def _required_text(value: Any, field: str, *, limit: int = 8000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{field} must be a non-empty string of at most {limit} characters.")
    return value.strip()

def _cell(value: str) -> str:
    return value.replace("|", r"\|").replace("\r", " ").replace("\n", " ").strip()

def _table(headers: tuple[str, ...], rows: list[list[str]]) -> str:
    return "\n".join([
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
        *("| " + " | ".join(_cell(value) for value in row) + " |" for row in rows),
    ])

def _approved_use_case(workspace: WorkspaceInfo, session_id: str | None) -> dict[str, Any]:
    gate = IdeatorService(workspace).gate(session_id)
    if not gate.get("unlocked"):
        raise DridhError(
            ErrorCode.DEPENDENCY_NOT_READY,
            "Technical Designer is locked because the approved Use Case baseline is not current.",
            details=(str(gate.get("reason", "Human approval and reconciliation are required.")),),
            recovery="Complete Ideator review, obtain human terminal approval and reconcile the exact Use Case revision.",
        )
    rel = str(gate.get("document") or UNASSIGNED.use_cases())
    canonical = workspace.project_root / rel
    if not canonical.is_file() or canonical.is_symlink():
        raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, f"{rel} must be a regular file before Technical Designer can start.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(rel)
        revision = documents.current_revision(rel)
        if metadata is None or revision is None:
            raise DridhError(ErrorCode.DEPENDENCY_NOT_READY, "The Use Case source has no persisted document revision.")
        disk = canonical.read_text(encoding="utf-8")
        if content_hash(disk) != revision.content_sha256:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The on-disk Use Case document differs from its persisted revision.")
        if gate.get("source_revision_id") != revision.id or gate.get("source_sha256") != revision.content_sha256:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The approved Use Case gate does not identify the current source revision.")
        validation = documents.latest_validation(revision.id, "ideator.use_cases")
        if validation is None or validation.status != "PASS":
            raise DridhError(ErrorCode.VALIDATION_FAILED, "The current Use Case revision has no passing deterministic validation.")
        repository = UseCaseRepository(store.connection, workspace.workspace_id)
        findings = repository.projection_findings(
            relative_path=rel,
            document_id=str(metadata["id"]),
            current_revision_id=revision.id,
            current_content=documents.stored_content(revision.id),
        )
        if findings:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Use Case SQLite reconciliation is not clean.", details=tuple(item.message for item in findings[:10]))
        model = repository.stored_model(str(metadata["id"]))
        return {
            "path": rel,
            "document_id": str(metadata["id"]),
            "revision_id": revision.id,
            "sha256": revision.content_sha256,
            "content": documents.stored_content(revision.id),
            "model": model,
            "gate": gate,
        }

_WORKER_LABELS = {
    "dridh/workers/designer-inquirer": "Technical Inquirer",
    "dridh/workers/designer-doc-generator": "Technical Design Document Generator",
    "dridh/workers/designer-handoff": "Designer Handoff",
}


_NUMBERED = {"component": re.compile(r"(?m)^### (CMP-\d{2}): (.+)$"), "design_decision": re.compile(r"(?m)^#### (DD-\d+): (.+)$"),
             "risk": re.compile(r"(?m)^### (R\d+): (.+)$")}


def _numbers(document: str) -> dict[tuple[str, str], str]:
    """The numbers an earlier version of a design gave its components, decisions and risks, by their names."""
    return {(family, name.strip().casefold()): number for family, pattern in _NUMBERED.items() for number, name in pattern.findall(document)}


def worked_examples(workspace: WorkspaceInfo) -> dict[str, str]:
    """``flow_id -> worked example`` of the approved rules, from the approved designs."""
    found: dict[str, str] = {}
    service, root = DesignerService(workspace), workspace.root.resolve() / "artifacts" / "designer"
    for folder in sorted(root.glob("designer-*")) if root.is_dir() else ():
        try:
            payload = service._load(folder.name)
        except DridhError:
            continue
        if payload["status"] == "APPROVED":
            found.update({row["flow_id"]: row["example"] for row in payload["generated"].get("business_rules") or []})
    return found


class DesignerService:
    def __init__(self, workspace: WorkspaceInfo, *, runner: Any | None = None) -> None:
        self.workspace = workspace
        self.project_root = workspace.project_root.resolve()
        self.state_root = workspace.root.resolve()
        self.runner = runner
        self._repair_log: list[dict[str, Any]] = []

    def _directory(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not SESSION_ID.fullmatch(session_id):
            raise DridhError(ErrorCode.VALIDATION_FAILED, "designer session_id must look like designer-0123456789ab.")
        return self.state_root / "artifacts" / "designer" / session_id

    def _paths(self, session_id: str) -> tuple[Path, Path]:
        directory = self._directory(session_id)
        return directory / "technical-inquiry.json", directory / "TECHNICAL-INQUIRY-NOTES.md"

    def _load(self, session_id: str) -> dict[str, Any]:
        json_path, notes_path = self._paths(session_id)
        try:
            payload = json.loads(json_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DridhError(ErrorCode.STATE_CORRUPT, "The Technical Designer inquiry is missing or unreadable.", details=(session_id,)) from None
        if not isinstance(payload, dict) or payload.get("schema") != SESSION_SCHEMA or payload.get("schema_version") != SESSION_VERSION:
            raise DridhError(ErrorCode.SCHEMA_UNSUPPORTED, "Unsupported Technical Designer inquiry schema.", details=(session_id,))
        if payload.get("session_id") != session_id or not notes_path.is_file():
            raise DridhError(ErrorCode.STATE_CORRUPT, "Technical Designer inquiry projections are incomplete.", details=(session_id,))
        if payload.get("status") not in {"INQUIRY", "IN_REVIEW", "APPROVED", "STALE"}:
            raise DridhError(ErrorCode.STATE_CORRUPT, "Technical Designer status is invalid.", details=(session_id,))
        if not isinstance(payload.get("questions"), list) or not isinstance(payload.get("objective"), str):
            raise DridhError(ErrorCode.STATE_CORRUPT, "Technical Designer inquiry data is invalid.", details=(session_id,))
        for index, item in enumerate(payload["questions"], start=1):
            if (
                not isinstance(item, dict)
                or item.get("question_id") != f"TQ-{index:03d}"
                or item.get("order") != index
                or item.get("topic") not in {topic[0] for topic in TOPICS}
                or not isinstance(item.get("question"), str)
                or not isinstance(item.get("answer"), str)
                or not isinstance(item.get("source"), str)
                or not isinstance(item.get("impact"), str)
                or not isinstance(item.get("unresolved"), bool)
                or not isinstance(item.get("related_use_case_ids"), list)
                or not isinstance(item.get("related_flow_ids"), list)
                or not isinstance(item.get("related_component_ids"), list)
            ):
                raise DridhError(ErrorCode.STATE_CORRUPT, "A persisted Technical Designer question is malformed.", details=(session_id, f"question {index}"))
        generated = payload.get("generated")
        if payload["status"] in {"IN_REVIEW", "APPROVED"} and (
            not isinstance(generated, dict)
            or not isinstance(generated.get("sha256"), str)
            or not re.fullmatch(r"[0-9a-f]{64}", generated["sha256"])
            or not isinstance(generated.get("revision_id"), str)
            or not isinstance(payload.get("review_id"), str)
        ):
            raise DridhError(ErrorCode.STATE_CORRUPT, "Generated TDD review metadata is invalid.", details=(session_id,))
        if payload["status"] == "APPROVED" and not isinstance(payload.get("approval_id"), str):
            raise DridhError(ErrorCode.STATE_CORRUPT, "Approved TDD has no human approval record.", details=(session_id,))
        if payload["status"] == "IN_REVIEW":
            self._recorded_approval(payload)
        return payload

    def _recorded_approval(self, payload: dict[str, Any]) -> None:
        """The person's decision is the record in the database. Up to 0.20.0rc1 the check that follows writing could save an older
        copy of the session over it, and the feature was stuck: a session whose exact revision is approved is approved."""
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            row = store.read().execute(
                "SELECT id, reviewer, created_at FROM human_approval WHERE review_id=? AND revision_id=? AND decision='APPROVED'",
                (payload["review_id"], payload["generated"]["revision_id"])).fetchone()
        if row is not None:
            payload.update(status="APPROVED", approval_id=row["id"], approved_by=row["reviewer"], approved_at=row["created_at"])

    def _render_notes(self, payload: dict[str, Any]) -> str:
        lines = [
            "# Technical Inquiry — Staging Notes",
            "",
            "> **STAGING — NOT THE CANONICAL TDD**",
            "",
            f"**Session:** {payload['session_id']}",
            f"**Approved Use Case Revision:** {payload['source']['revision_id']}",
            f"**Approved Use Case SHA-256:** {payload['source']['sha256']}",
            "",
            "## Feature and Objective",
            "",
            payload["objective"],
            "",
            "## Codebase Evidence",
            "",
            payload.get("code_reacher_evidence") or "OPEN — no Code Reacher evidence was supplied; confirm existing repository and service facts.",
            "",
            "## Inquirer Analysis",
            "",
            str(payload.get("inquirer", {}).get("summary", "OPEN")),
            "",
            "### Key Facts",
            "",
        ]
        lines.extend(f"- {item}" for item in payload.get("inquirer", {}).get("key_facts", []))
        lines.extend(["", "### Gaps", ""])
        lines.extend(f"- {item}" for item in payload.get("inquirer", {}).get("gaps", []))
        lines.extend(["", "## Technical Q&A", ""])
        lines.extend(_table(
            ("#", "Question ID", "Topic", "Question", "Answer", "Source", "Impact", "Status"),
            [[str(item["order"]), item["question_id"], item["topic"], item["question"], item["answer"] or "OPEN", item["source"], item["impact"], "OPEN" if item["unresolved"] or not item["answer"] else "ANSWERED"] for item in payload["questions"]],
        ).splitlines())
        lines.extend(["", "## Proposed Component Inventory", ""])
        components = payload.get("generated", {}).get("components", []) if isinstance(payload.get("generated"), dict) else []
        if components:
            lines.extend(_table(("Component ID", "Name", "Status", "Responsibility", "Use Cases / Flows"), [
                [item["component_id"], item["name"], item["status"], item["responsibility"], ", ".join(item.get("use_case_ids", []) + item.get("flow_ids", [])) or "N/A"]
                for item in components
            ]).splitlines())
        else:
            lines.append("OPEN — component definitions are staged by the Document Generator after inquiry completion.")
        lines.extend(["", "## UC / Flow to Component Mapping", ""])
        mappings = payload.get("generated", {}).get("traceability", []) if isinstance(payload.get("generated"), dict) else []
        if mappings:
            lines.extend(_table(("UC ID", "Flow IDs", "CMP IDs", "API / Event", "DD IDs"), [
                [item["uc_id"], ", ".join(item["flow_ids"]), ", ".join(item["component_ids"]), item["api_event"], ", ".join(item["decision_ids"]) or "N/A"]
                for item in mappings
            ]).splitlines())
        else:
            lines.append("OPEN — mapping is not generated yet.")
        lines.extend(["", "## Open Assumptions and Decision Candidates", ""])
        lines.extend(f"- {item}" for item in payload.get("inquirer", {}).get("gaps", []))
        return "\n".join(lines).rstrip() + "\n"

    def _save(self, payload: dict[str, Any]) -> None:
        json_path, notes_path = self._paths(payload["session_id"])
        payload["updated_at"] = _now()
        rendered = self._render_notes(payload)
        json_text = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        _atomic_pair(json_path, json_text, notes_path, rendered)

    def _runner(self) -> Any:
        if self.runner is not None:
            return self.runner
        env = {
            key: os.environ[key]
            for key in ("OPENCODE_CONFIG_DIR", "OPENCODE_PROVIDER_CREDENTIAL", "OPENCODE_AUTH_FILE", "OPENROUTER_API_KEY")
            if os.environ.get(key)
        }
        self.runner = OpenCodeRunner(
            executable=os.environ.get("DRIDH_OPENCODE_BIN", "opencode"),
            workspace_root=self.project_root,
            config_dir=os.environ.get("OPENCODE_CONFIG_DIR"),
            timeout=float(os.environ.get("DRIDH_DESIGNER_WORKER_TIMEOUT", "900")),
            env=env,
        )
        return self.runner

    def _worker(
        self, agent: str, prompt: str, *, model: str | None = None,
        validate: Callable[[dict[str, Any]], Any] | None = None, steps: StepStore | None = None,
    ) -> Any:
        """Run a worker until its reply passes ``validate`` (at most three repairs, plan rule 9). With ``steps``, a step that an
        earlier try finished is not done again."""
        kept = steps.get(agent, prompt) if steps else None
        if kept is not None:
            return kept

        def run(call_prompt: str, **kwargs: Any) -> Any:
            return self._runner().run_sync(
                agent=agent, prompt=call_prompt, model=model, title=f"Dridh Technical Designer: {agent}", **kwargs,
            )

        with doing(self.workspace, agent):
            outcome = call_with_repair(run, prompt, label=_WORKER_LABELS.get(agent, agent), validate=validate)
        if outcome.attempts:
            self._repair_log.append({"agent": agent, "recorded_at": _now(), "attempts": [a.to_dict() for a in outcome.attempts]})
        if steps:
            steps.put(agent, prompt, outcome.value)
        return outcome.value

    @staticmethod
    def _check_inquirer(inquirer: dict[str, Any]) -> None:
        if not isinstance(inquirer.get("summary"), str):
            raise DridhError(ErrorCode.WORKER_FAILED, "Technical Inquirer output is missing its summary.",
                             details=("required keys: summary (string), key_facts, gaps (string arrays), recommended_questions (array)",))
        _strings(inquirer.get("key_facts", []), "inquirer.key_facts")
        _strings(inquirer.get("gaps", []), "inquirer.gaps")
        if not isinstance(inquirer.get("recommended_questions", []), list):
            raise DridhError(ErrorCode.WORKER_FAILED, "Technical Inquirer recommended_questions must be an array.")

    @staticmethod
    def _check_handoff(handoff: dict[str, Any]) -> None:
        if not isinstance(handoff.get("summary"), str):
            raise DridhError(ErrorCode.WORKER_FAILED, "Designer Handoff output is missing summary.",
                             details=("required keys: summary (string), concerns and open_blockers (string arrays)",))
        _strings(handoff.get("concerns", []), "handoff.concerns")
        _strings(handoff.get("open_blockers", []), "handoff.open_blockers")
        _strings(handoff.get("conflicts", []), "handoff.conflicts")

    def _open_session(self, ideator_session_id: str) -> dict[str, Any] | None:
        """The design of these use cases that is still being worked on: it is continued, never started a second time."""
        root = self.state_root / "artifacts" / "designer"
        found = []
        for folder in root.glob("designer-*") if root.is_dir() else ():
            try:
                payload = self._load(folder.name)
                if payload["ideator_session_id"] == ideator_session_id and payload["status"] in ("INQUIRY", "IN_REVIEW"):
                    self._validate_source_current(payload)
                    found.append(payload)
            except DridhError:
                continue
        return max(found, key=lambda item: str(item.get("created_at")), default=None)

    def start(
        self,
        ideator_session_id: str,
        *,
        feature: str,
        existing_context: str = "",
        code_reacher_evidence: str = "",
        model: str | None = None,
    ) -> dict[str, Any]:
        feature = _required_text(feature, "feature", limit=200)
        if not isinstance(existing_context, str) or not isinstance(code_reacher_evidence, str):
            raise DridhError(ErrorCode.VALIDATION_FAILED, "existing_context and code_reacher_evidence must be strings.")
        existing_context = str(redact(existing_context))[:12000]
        code_reacher_evidence = str(redact(code_reacher_evidence))[:20000]
        supplied = {"existing_context": existing_context.strip(), "code_reacher_evidence": code_reacher_evidence.strip()}
        if not code_reacher_evidence.strip() and self.workspace.mode == "existing":
            # Evidence comes from Dridh's own index, not from an agent's paraphrase (found in a real-model run: the
            # Coordinator described the code in free text and the TDD had to mark every repository fact unverified).
            from dridh.code_reacher.search import CodeSearch

            code_reacher_evidence = CodeSearch(self.workspace).evidence_summary()[:20000]
        slug = feature.lower().replace(" ", "-")
        if not FEATURE_SLUG.fullmatch(slug):
            raise DridhError(ErrorCode.VALIDATION_FAILED, "feature must be a short lowercase slug or feature name containing letters, numbers and hyphens.")
        source = _approved_use_case(self.workspace, ideator_session_id)
        existing = self._open_session(ideator_session_id)
        if existing is not None:
            if existing["status"] == "INQUIRY" and any(value and value != existing[key].strip() for key, value in supplied.items()):
                existing.update({key: value for key, value in supplied.items() if value})  # what the caller found out since
                self._save(existing)
            return {**self.status(existing["session_id"]), "continued": True,
                    "note": "This design is already being worked on; continue it with designer.answer and designer.generate."}
        objective = f"Produce a technical design for {feature} strictly aligned to approved Use Cases."
        session_id = f"designer-{uuid.uuid4().hex[:12]}"
        questions = [
            {
                "question_id": f"TQ-{index:03d}",
                "topic": topic,
                "question": question,
                "order": index,
                "source": "Technical Designer Inquirer",
                "asked_at": _now(),
                "answer": "",
                "answered_at": None,
                "impact": impact,
                "unresolved": False,
                "related_use_case_ids": [],
                "related_flow_ids": [],
                "related_component_ids": [],
            }
            for index, (topic, question, impact) in enumerate(TOPICS, start=1)
        ]
        base = source["model"]
        baseline = {
            "actors": [{"id": item.actor_id, "name": item.actor_name, "description": item.description} for item in base.actors],
            "use_cases": [{"id": item.use_case_id, "title": item.title, "primary_actor_id": item.primary_actor_id, "trigger": item.trigger_text} for item in base.use_cases],
            "flows": [{"id": item.flow_id, "use_case_id": item.parent_use_case_id, "type": item.flow_type, "subject": item.subject, "actor_id": item.actor_id, "action": item.action_text, "result": item.result_text} for item in base.flows],
        }
        inquirer = self._worker(
            "dridh/workers/designer-inquirer",
            "You are the Technical Inquirer. Analyse the approved Use Case baseline, existing context and supplied Code Reacher evidence. "
            "Return JSON only with summary (string), key_facts (string array), gaps (string array), and recommended_questions "
            "(array of objects with topic and question). Do not invent repository facts. If Code Reacher evidence is absent, explicitly state that existing-codebase facts need owner confirmation. "
            "Keep all approved requirements immutable.\nAPPROVED BASELINE:\n" + json.dumps(baseline, ensure_ascii=False)
            + "\nEXISTING CONTEXT:\n" + existing_context[:12000]
            + "\nCODE REACHER EVIDENCE:\n" + (code_reacher_evidence[:20000] or "NONE — ask the owner to confirm existing systems and repository placement.")
        , model=model, validate=self._check_inquirer)
        key_facts = _strings(inquirer.get("key_facts", []), "inquirer.key_facts")
        gaps = _strings(inquirer.get("gaps", []), "inquirer.gaps")
        recommended = inquirer.get("recommended_questions", [])
        recommended_map = {
            item.get("topic"): item.get("question")
            for item in recommended
            if isinstance(item, dict) and item.get("topic") in {topic[0] for topic in TOPICS} and isinstance(item.get("question"), str) and item["question"].strip()
        }
        for item in questions:
            if item["topic"] in recommended_map:
                item["question"] = recommended_map[item["topic"]][:2000]
        payload = {
            "schema": SESSION_SCHEMA,
            "schema_version": SESSION_VERSION,
            "session_id": session_id,
            "status": "INQUIRY",
            "feature": feature,
            "feature_slug": slug,
            "objective": objective,
            "ideator_session_id": ideator_session_id,
            "source": {
                "path": source.get("path", UNASSIGNED.use_cases()),
                "document_id": source["document_id"],
                "revision_id": source["revision_id"],
                "sha256": source["sha256"],
            },
            "existing_context": existing_context[:12000],
            "code_reacher_evidence": code_reacher_evidence[:20000],
            "inquirer": {"summary": inquirer["summary"][:8000], "key_facts": key_facts, "gaps": gaps},
            "questions": questions,
            "generated": None,
            "handoff": None,
            "review_id": None,
            "created_at": _now(),
            "updated_at": _now(),
        }
        self._save(payload)
        return self.status(session_id)

    def answer(
        self,
        session_id: str,
        *,
        topic: str,
        answer: str,
        source: str = "user",
        impact: str | None = None,
        unresolved: bool = False,
        related_use_case_ids: list[str] | None = None,
        related_flow_ids: list[str] | None = None,
        related_component_ids: list[str] | None = None,
        replace: bool = False,
    ) -> dict[str, Any]:
        """Record an answer. A second answer on a topic is added to the first; ``replace`` is for a person who says it is wrong."""
        if topic not in {item[0] for item in TOPICS}:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Unknown Technical Designer topic.", details=tuple(item[0] for item in TOPICS))
        if not isinstance(unresolved, bool) or not isinstance(replace, bool) or not isinstance(answer, str) or len(answer) > ANSWER_CHARS:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"answer must be a string of at most {ANSWER_CHARS} characters; unresolved and replace must be boolean.")
        answer = str(redact(answer))
        if not answer.strip() and not unresolved:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "An empty answer must be explicitly marked unresolved.")
        source = _required_text(source, "source", limit=100)
        payload = self._load(session_id)
        self._validate_source_current(payload)
        if payload["status"] == "APPROVED":
            raise DridhError(ErrorCode.INVALID_TRANSITION, "Approved Technical Designer inquiry is immutable; start a new session for a new baseline.")
        question = next(item for item in payload["questions"] if item["topic"] == topic)
        question["answer"] = added_answer(question["answer"], answer.strip(), replace=replace, topic=topic)
        question["answered_at"] = _now()
        question["source"] = source
        question["impact"] = (impact or question["impact"])[:1000]
        question["unresolved"] = unresolved
        for field, given in (("related_use_case_ids", related_use_case_ids), ("related_flow_ids", related_flow_ids),
                             ("related_component_ids", related_component_ids)):
            kept = [] if replace else question[field]
            question[field] = list(dict.fromkeys([*kept, *_strings(given or [], field)]))
        self._reopen(payload)
        self._save(payload)
        return self.status(session_id)

    def request_changes(self, session_id: str, *, reviewer: str, reason: str) -> None:
        """The person sent the design back: the same session is open again, and what they wrote goes into the next version."""
        payload = self._load(session_id)
        if payload["status"] != "IN_REVIEW":
            return
        payload.setdefault("changes_requested", []).append({"wanted": reason[:4000], "by": reviewer, "at": _now()})
        self._reopen(payload)
        self._save(payload)

    @staticmethod
    def _reopen(payload: dict[str, Any]) -> None:
        payload["status"] = "INQUIRY"
        payload["generated"] = None
        payload["handoff"] = None
        payload["review_id"] = None
        payload.pop("approval_id", None)
        payload.pop("approved_by", None)
        payload.pop("approved_at", None)

    def _missing_topics(self, payload: dict[str, Any]) -> list[str]:
        return [item["topic"] for item in payload["questions"] if not item.get("answered_at") or (not item.get("answer") and not item.get("unresolved"))]

    def parity(self, session_id: str) -> dict[str, Any]:
        payload = self._load(session_id)
        _, notes = self._paths(session_id)
        actual = notes.read_text(encoding="utf-8")
        expected = self._render_notes(payload)
        return {
            "ok": actual == expected,
            "session_id": session_id,
            "questions": len(payload["questions"]),
            "json_sha256": _sha(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)),
            "notes_sha256": _sha(actual),
            "finding": None if actual == expected else "TECHNICAL_INQUIRY_MARKDOWN_JSON_MISMATCH",
        }

    def status(self, session_id: str) -> dict[str, Any]:
        payload = self._load(session_id)
        parity = self.parity(session_id)
        return {
            "session_id": session_id,
            "status": payload["status"],
            "feature": payload["feature"],
            "questions_recorded": sum(1 for item in payload["questions"] if item.get("answered_at")),
            "topics_missing": self._missing_topics(payload),
            "changes_requested": payload.get("changes_requested", []),
            "unresolved_questions": [item["question_id"] for item in payload["questions"] if item.get("unresolved")],
            "parity": parity,
            "source": payload["source"],
            "document": payload.get("generated"),
            "handoff": payload.get("handoff"),
            "jev_checkpoint": payload.get("jev_checkpoint"),
            "review_id": payload.get("review_id"),
            "gate": self.gate(session_id),
        }

    def _validate_source_current(self, payload: dict[str, Any]) -> dict[str, Any]:
        source = _approved_use_case(self.workspace, payload["ideator_session_id"])
        if source["revision_id"] != payload["source"]["revision_id"] or source["sha256"] != payload["source"]["sha256"]:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The approved Use Case source changed after Technical Designer discovery began.")
        return source

    def _repository_names(self) -> list[str]:
        """The repositories a component may live in, anchor first; empty for a single-repository project."""
        from dridh.workspace.repositories import is_multi_repository, repositories

        return [item.name for item in repositories(self.workspace)] if is_multi_repository(self.workspace) else []

    @staticmethod
    def _check_repositories(components: list[dict[str, Any]], names: list[str]) -> None:
        """Each component lives in one listed repository and names the contracts it uses from other repositories."""
        by_key = {item["key"]: item for item in components}
        for index, item in enumerate(components):
            if not names:
                item.pop("repository", None)
                item.pop("uses", None)
                continue
            if item.get("repository") not in names:
                raise DridhError(ErrorCode.WORKER_FAILED, "Every component must name the repository it lives in.",
                                 details=(item["name"], f"found: {item.get('repository')!r}", "valid: " + ", ".join(names)))
            uses = item.get("uses", [])
            if not isinstance(uses, list):
                raise DridhError(ErrorCode.WORKER_FAILED, f"components[{index}].uses must be an array.")
            cleaned = []
            for use in uses:
                if not isinstance(use, dict) or use.get("component_key") not in by_key or use["component_key"] == item["key"]:
                    raise DridhError(ErrorCode.WORKER_FAILED, "A used contract must name another defined component key.",
                                     details=(item["name"], str(use)[:200]))
                contract = _required_text(use.get("contract"), f"components[{index}].uses.contract", limit=400)
                cleaned.append({"component_key": use["component_key"], "contract": contract})
            item["uses"] = cleaned

    def _validate_generation(self, generated: dict[str, Any], source: dict[str, Any], repositories: list[str] | None = None) -> dict[str, Any]:
        generated = redact(generated)
        components = generated.get("components")
        decisions = generated.get("decisions")
        risks = generated.get("risks", [])
        trace = generated.get("traceability")
        sections = generated.get("sections")
        if not isinstance(components, list) or not components or not isinstance(decisions, list) or not isinstance(risks, list) or not isinstance(trace, list) or not isinstance(sections, dict):
            raise DridhError(ErrorCode.WORKER_FAILED, "Designer Document Generator must return components, decisions, risks, traceability and sections.")
        generated["risk_controls"] = _risk_controls(generated.get("risk_controls"))
        component_names: list[str] = []
        component_keys: set[str] = set()
        for index, item in enumerate(components):
            if not isinstance(item, dict):
                raise DridhError(ErrorCode.WORKER_FAILED, "Every component definition must be an object.", details=(f"index {index}",))
            key = _required_text(item.get("key"), f"components[{index}].key", limit=80)
            name = _required_text(item.get("name"), f"components[{index}].name", limit=160)
            if "\n" in key or "\n" in name or "|" in name:
                raise DridhError(ErrorCode.WORKER_FAILED, "Component keys/names must be single-line and component names cannot contain table delimiters.", details=(name,))
            if key in component_keys or name in component_names:
                raise DridhError(ErrorCode.WORKER_FAILED, "Component keys and names must be unique.", details=(key, name))
            component_keys.add(key)
            component_names.append(name)
            _required_text(item.get("responsibility"), f"components[{index}].responsibility")
            if item.get("status") not in {"EXISTING", "NEW"}:
                raise DridhError(ErrorCode.WORKER_FAILED, "Component status must be EXISTING or NEW.", details=(name,))
            item["use_case_ids"] = _strings(item.get("use_case_ids", []), f"components[{index}].use_case_ids")
            item["flow_ids"] = _strings(item.get("flow_ids", []), f"components[{index}].flow_ids")
            for optional in ("owner", "inputs_outputs", "dependencies"):
                if item.get(optional) is not None and not isinstance(item[optional], str):
                    raise DridhError(ErrorCode.WORKER_FAILED, f"components[{index}].{optional} must be a string.")
            item.setdefault("owner", "OPEN — accountable owner confirmation required")
            item.setdefault("inputs_outputs", "OPEN — interface contracts need confirmation")
            item.setdefault("dependencies", "OPEN — dependency ownership needs confirmation")
        self._check_repositories(components, repositories or [])
        decision_keys: set[str] = set()
        for index, item in enumerate(decisions):
            if not isinstance(item, dict):
                raise DridhError(ErrorCode.WORKER_FAILED, "Every design decision must be an object.", details=(f"index {index}",))
            key = _required_text(item.get("key"), f"decisions[{index}].key", limit=80)
            if key in decision_keys:
                raise DridhError(ErrorCode.WORKER_FAILED, "Decision keys must be unique.", details=(key,))
            decision_keys.add(key)
            for field in ("title", "context", "decision", "alternatives", "rationale", "consequences", "reversibility", "evidence"):
                item[field] = _required_text(item.get(field), f"decisions[{index}].{field}")
            if "\n" in item["title"]:
                raise DridhError(ErrorCode.WORKER_FAILED, "Decision titles must be single-line.", details=(key,))
            references = _strings(item.get("component_keys", []), f"decisions[{index}].component_keys")
            if any(value not in component_keys for value in references):
                raise DridhError(ErrorCode.WORKER_FAILED, "Decision references an unknown component key.", details=tuple(references))
            item["component_keys"] = references
            item["related_ids"] = _strings(item.get("related_ids", []), f"decisions[{index}].related_ids")
        for index, item in enumerate(risks):
            if not isinstance(item, dict):
                raise DridhError(ErrorCode.WORKER_FAILED, "Every risk must be an object.", details=(f"index {index}",))
            for field in ("title", "description", "mitigation"):
                item[field] = _required_text(item.get(field), f"risks[{index}].{field}")
            if "\n" in item["title"]:
                raise DridhError(ErrorCode.WORKER_FAILED, "Risk titles must be single-line.", details=(str(index),))
        rules = self._check_rules(generated.get("business_rules"), source["model"])
        usecase_model = source["model"]
        expected_ucs = {item.use_case_id for item in usecase_model.use_cases}
        expected_flows = {item.flow_id for item in usecase_model.flows}
        covered_ucs: set[str] = set()
        covered_flows: set[str] = set()
        normalised_trace: list[dict[str, Any]] = []
        for index, item in enumerate(trace):
            if not isinstance(item, dict):
                raise DridhError(ErrorCode.WORKER_FAILED, "Every traceability row must be an object.", details=(f"index {index}",))
            uc_id = _required_text(item.get("uc_id"), f"traceability[{index}].uc_id", limit=20)
            if uc_id not in expected_ucs:
                raise DridhError(ErrorCode.WORKER_FAILED, "Traceability references an unknown approved Use Case.", details=(uc_id,))
            flow_ids = _strings(item.get("flow_ids", []), f"traceability[{index}].flow_ids")
            component_refs = _strings(item.get("component_keys", []), f"traceability[{index}].component_keys")
            decision_refs = _strings(item.get("decision_keys", []), f"traceability[{index}].decision_keys")
            if not flow_ids or any(flow not in expected_flows for flow in flow_ids):
                raise DridhError(ErrorCode.WORKER_FAILED, "Traceability must name actual approved flow IDs.", details=tuple(flow_ids))
            if not component_refs or any(key not in component_keys for key in component_refs):
                raise DridhError(ErrorCode.WORKER_FAILED, "Traceability must map to at least one defined component.", details=tuple(component_refs))
            if any(key not in decision_keys for key in decision_refs):
                raise DridhError(ErrorCode.WORKER_FAILED, "Traceability references an unknown design decision.", details=tuple(decision_refs))
            if any(next(f for f in usecase_model.flows if f.flow_id == flow).parent_use_case_id != uc_id for flow in flow_ids):
                raise DridhError(ErrorCode.WORKER_FAILED, "Traceability flow is not a child of the stated Use Case.", details=(uc_id, *flow_ids))
            covered_ucs.add(uc_id)
            covered_flows.update(flow_ids)
            normalised_trace.append({
                "uc_id": uc_id,
                "flow_ids": flow_ids,
                "component_keys": component_refs,
                "decision_keys": decision_refs,
                "api_event": str(item.get("api_event", "N/A")).strip() or "N/A",
            })
        missing_ucs = expected_ucs - covered_ucs
        missing_flows = expected_flows - covered_flows
        if missing_ucs or missing_flows:
            raise DridhError(
                ErrorCode.VALIDATION_FAILED,
                "TDD traceability is incomplete; every approved Use Case and flow must be addressed.",
                details=tuple(sorted(missing_ucs | missing_flows)),
                recovery="Correct the traceability proposal. Unaddressed requirements cannot be silently omitted.",
            )
        normalised_sections = {}
        for key, value in sections.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise DridhError(ErrorCode.WORKER_FAILED, "TDD sections must map string names to string bodies.")
            if re.search(r"(?m)^##\s+", value):
                raise DridhError(ErrorCode.WORKER_FAILED, "Generated section bodies cannot introduce new level-two TDD sections.", details=(key,))
            normalised_sections[key] = str(redact(value.strip()))[:20000]
        self._check_records(normalised_sections, normalised_trace)
        return {
            "components": components,
            "decisions": decisions,
            "risks": risks,
            "traceability": normalised_trace,
            "sections": normalised_sections,
            "risk_controls": generated["risk_controls"],
            "business_rules": rules,
        }

    @staticmethod
    def _check_rules(given: Any, use_cases: Any) -> list[dict[str, str]]:
        """Every approved rule and limit says how the design meets it, with a worked example. An approved rule is settled: the
        design may not leave it open."""
        wanted = {item.flow_id: item for item in use_cases.flows if item.flow_type in RULE_TYPES}
        if not wanted:
            return []
        if not isinstance(given, list) or any(not isinstance(item, dict) for item in given):
            raise DridhError(ErrorCode.WORKER_FAILED, "business_rules must be an array with one item per approved business rule and limit.",
                             details=("each: flow_id, how_met, example", "rules: " + ", ".join(sorted(wanted))))
        rules: dict[str, dict[str, str]] = {}
        for index, item in enumerate(given):
            flow_id = str(item.get("flow_id") or "")
            if flow_id not in wanted:
                raise DridhError(ErrorCode.WORKER_FAILED, "business_rules names something that is not an approved rule or limit.", details=(flow_id[:40],))
            row = {"flow_id": flow_id, **{key: _required_text(item.get(key), f"business_rules[{index}].{key}", limit=1500) for key in ("how_met", "example")}}
            if any(re.match(r"\W*(OPEN|TBD|N/A)\b", row[key]) for key in ("how_met", "example")):
                raise DridhError(ErrorCode.WORKER_FAILED, f"{flow_id} is approved, so the design cannot leave it open.",
                                 details=(f"the rule: {wanted[flow_id].action_text}: {wanted[flow_id].result_text}"[:300],))
            rules[flow_id] = row
        missing = sorted(set(wanted) - set(rules))
        if missing:
            raise DridhError(ErrorCode.WORKER_FAILED, "Some approved rules do not say how the design meets them.",
                             details=tuple(f"{flow}: {wanted[flow].action_text}"[:200] for flow in missing))
        return [rules[flow] for flow in sorted(rules)]

    @staticmethod
    def _provisional(generated: dict[str, Any]) -> dict[str, Any]:
        """Numbers to check a proposal with, before any is given out."""
        return {"components": [{"key": item["key"], "component_id": f"CMP-{n:02d}", "name": item["name"]} for n, item in enumerate(generated["components"], 1)],
                "decisions": [{"key": item["key"], "decision_id": f"DD-{n}"} for n, item in enumerate(generated["decisions"], 1)],
                "risks": [{"risk_id": f"R{n}"} for n, _ in enumerate(generated["risks"], 1)]}

    def _validate_document(self, reply: dict[str, Any], payload: dict[str, Any], source: dict[str, Any], names: list[str]) -> dict[str, Any]:
        """The proposal, and the whole document made from it: a bad line in a table goes back to the worker that wrote it, which
        corrects that part instead of writing the design again."""
        generated = self._validate_generation(reply, source, names)
        self._check_document(self._render_tdd(payload, generated, source, allocated=self._provisional(generated)), "TDD.md")
        return generated

    @staticmethod
    def _check_document(document: str, name: str) -> tuple[Any, Any]:
        """The deterministic checks of a design; returns its validation and its model."""
        from dridh.engineering import design_findings, parse_rules

        validation = validate_tdd(document, file=name)
        if not validation.ok:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Generated TDD failed deterministic validation.", details=tuple(validation.errors[:20]))
        # Table 13 must cover every approved use case and flow, and the engineering rules (Standards 2.4.0) must agree with
        # each other and with the design's components.
        model = validated_tdd_model(document, name)
        engineering = design_findings(parse_rules(document), {item.component_id for item in model.components})
        if engineering:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Generated TDD failed deterministic validation.",
                             details=tuple(f"{finding.rule}: {finding.message}" for finding in engineering[:20]))
        return validation, model

    @staticmethod
    def _check_records(sections: dict[str, str], trace: list[dict[str, Any]]) -> None:
        """Every record the design names must list its fields, checked here so a miss goes back to the worker."""
        from dridh.document_contracts.markdown import parse_headings, parse_tables
        from dridh.document_contracts.records import record_findings

        text = "\n\n".join(f"## {'Data Model' if key == 'data_model' else key}\n\n{body}" for key, body in sections.items())
        lines = text.splitlines()
        findings = record_findings(lines, parse_headings(text), parse_tables(text), [(0, item["api_event"]) for item in trace])
        if findings:
            raise DridhError(
                ErrorCode.VALIDATION_FAILED,
                "The design names records without defining their fields.",
                details=tuple(f"{item['entity']}: {item['message']}. {item['hint']}" for item in findings[:20]),
                recovery="List each record's fields in data_model (an erDiagram with attributes, a table or a schema), "
                         "or write N/A or OPEN with the reason when there is no persistent data.",
            )

    def _render_tdd(self, payload: dict[str, Any], generated: dict[str, Any], source: dict[str, Any], *, allocated: dict[str, Any], review_status: str = "DRAFT") -> str:
        bundle = load_contract_bundle(STANDARDS_VERSION)
        template_body, _ = sanitize_tdd(bundle.template_text)
        template_sections = tuple(
            line[3:].strip()
            for line in template_body.splitlines()
            if line.startswith("## ")
        )
        if template_sections != TDD_SECTIONS:
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, "The installed TDD template headings differ from the validator's canonical section order.")
        metadata = bundle.render_metadata_block(source_revision=source["revision_id"], source_sha256=source["sha256"])
        components = generated["components"]
        decisions = generated["decisions"]
        risks = generated["risks"]
        trace = generated["traceability"]
        sections = generated["sections"]
        component_rows = allocated["components"]
        decision_rows = allocated["decisions"]
        risk_rows = allocated["risks"]
        component_ids = {item["key"]: item["component_id"] for item in component_rows}
        decision_ids = {item["key"]: item["decision_id"] for item in decision_rows}
        blocks: dict[str, str] = dict(DEFAULT_SECTIONS)
        blocks.update(sections)
        blocks["document_purpose"] = blocks.get("document_purpose") or f"Technical design for {payload['feature']}."
        blocks["design_details"] = "\n".join([
            "### System Context and Architecture",
            blocks.get("system_context", DEFAULT_SECTIONS["system_context"]),
            "",
            "### Component Responsibilities",
            *[
                "\n".join([
                    f"### {item['component_id']}: {item['name']}",
                    "",
                    f"- Status: {component['status']}.",
                    f"- Responsibility: {component['responsibility']}",
                    f"- Owner: {component.get('owner', 'OPEN — owner confirmation required')}",
                    f"- Inputs / Outputs / Contracts: {component.get('inputs_outputs', 'OPEN — contract details require confirmation')}",
                    f"- Dependencies: {component.get('dependencies', 'OPEN — dependency confirmation required')}",
                    f"- Related Use Cases / Flows: {', '.join(component.get('use_case_ids', []) + component.get('flow_ids', [])) or 'N/A'}",
                    *([f"- Repository: {component['repository']}"] if component.get("repository") else []),
                    *(["- Uses across repositories: " + "; ".join(
                        f"{component_ids[use['component_key']]} ({next(c.get('repository', '') for c in components if c['key'] == use['component_key'])}): "
                        f"{use['contract']}" for use in component["uses"])] if component.get("uses") else []),
                ])
                for item, component in zip(component_rows, components, strict=True)
            ],
            "",
            "### Internal and External Data Flow",
            blocks.get("internal_external_flow", DEFAULT_SECTIONS["internal_external_flow"]),
            "",
            "### Use Case-to-Design Traceability Matrix",
            "",
            _table(H_TRACE, [
                [
                    row["uc_id"],
                    ", ".join(row["flow_ids"]),
                    ", ".join(f"{component_ids[key]} — {next(c['name'] for c in components if c['key'] == key)}" for key in row["component_keys"]),
                    row["api_event"],
                    ", ".join(decision_ids[key] for key in row["decision_keys"]) or "N/A",
                ]
                for row in trace
            ]),
            "",
            "### Data Ownership and Persistence",
            blocks.get("data_ownership", DEFAULT_SECTIONS["data_ownership"]),
            "",
            "### Scalability and Future Evolution",
            blocks.get("scalability", DEFAULT_SECTIONS["scalability"]),
        ])
        decision_blocks: list[str] = []
        for id_row, decision in zip(decision_rows, decisions, strict=True):
            affected = []
            for key in decision.get("component_keys", []):
                component_name = next(component["name"] for component in components if component["key"] == key)
                affected.append(f"{component_ids[key]} — {component_name}")
            decision_blocks.append("\n".join([
                f"#### {id_row['decision_id']}: {decision['title']}",
                "",
                f"- **Context / Problem:** {decision['context']}",
                f"- **Decision:** {decision['decision']}",
                f"- **Alternatives Considered:** {decision['alternatives']}",
                f"- **Rationale:** {decision['rationale']}",
                f"- **Consequences / Trade-offs:** {decision['consequences']}",
                f"- **Affected Components:** {', '.join(affected) or 'N/A'}",
                f"- **Related Use Cases / Flows:** {', '.join(decision.get('related_ids', [])) or 'N/A'}",
                f"- **Reversibility:** {decision['reversibility']}",
                f"- **Evidence / References:** {decision['evidence']}",
            ]))
        blocks["design_decisions"] = "\n\n".join(decision_blocks) or "N/A — no material feature-wide decisions were proposed. Review this with the architecture owner."
        blocks["open_questions"] = "\n".join([
            "Open discovery questions remain visible below. An OPEN answer is not silently resolved by the generated TDD.",
            "",
            _table(("#", "Question", "Asked In", "Answer", "Source", "Impact"), [
                [str(item["order"]), item["question"], "Technical Designer inquiry", item["answer"] if item["answer"] else "OPEN", item["source"], item["impact"]]
                for item in payload["questions"]
            ] or [["—", "—", "—", "—", "—", "—"]]),
        ])
        risk_table = "\n".join([
            "### Automation Risk Controls", "",
            _table(("Flag", "Value", "Rationale"), [[item["flag"], item["value"], item["rationale"]] for item in generated["risk_controls"]]),
        ])
        blocks["risks"] = risk_table + "\n\n" + "\n\n".join(
            "\n".join([
                f"### {item['risk_id']}: {risk['title']}",
                "",
                risk["description"],
                "",
                f"Mitigation: {risk['mitigation']}",
            ])
            for item, risk in zip(risk_rows, risks, strict=True)
        ) or "N/A — no Stage 2 risks were identified by the current evidence; review this assertion before approval."
        ai_parts = []
        for heading, key in (
            ("### Section 1: Purpose & Accountability", "ai_purpose"),
            ("#### 1.1 AI System Type", "ai_type"),
            ("#### 1.2 Risk Tier Assessment", "ai_risk"),
            ("#### 1.3 Primary Purpose", "ai_primary_purpose"),
            ("#### 1.4 Accountable Owner", "ai_owner"),
            ("### Section 2: Risk & Impact", "ai_risk_impact"),
            ("#### 2.1 Primary Risks", "ai_primary_risks"),
            ("#### 2.2 Risk Mitigation", "ai_mitigation"),
            ("### Section 3: Data & Privacy", "ai_data"),
            ("#### 3.1 Data Sources", "ai_data_sources"),
            ("#### 3.2 PII Handling", "ai_pii"),
            ("### Section 4: Bias, Fairness & Safety", "ai_safety"),
            ("#### 4.1 Potential Issues", "ai_bias"),
            ("#### 4.2 Mitigation Steps", "ai_safety_mitigation"),
            ("### Section 5: Performance & Evaluation", "ai_performance"),
            ("#### 5.1 Pre-deployment Evaluation", "ai_eval"),
            ("#### 5.2 Production Monitoring", "ai_monitoring"),
            ("#### 5.3 Update Process", "ai_update"),
        ):
            ai_parts.extend([heading, "", blocks.get(key, "N/A — this design does not introduce an AI system; revisit if scope changes."), ""])
        blocks["ai_systems"] = "\n".join(ai_parts).strip()
        blocks["blocking_reviewers"] = blocks.get("blocking_reviewers") or "OPEN — an architecture reviewer and owners of impacted systems must be named before approval."
        blocks["scope"] = blocks.get("scope") or "Derived from the approved Use Case scope; no new functional behaviour may be introduced here."
        blocks["out_of_scope"] = blocks.get("out_of_scope") or "Preserve the approved Use Case out-of-scope requirements; no additional exclusions were approved."
        blocks["target_dates"] = blocks.get("target_dates") or "N/A — no committed dates have been supplied."
        blocks["api_design"] = blocks.get("api_design") or "N/A — no API details were supplied; confirm with the API owner before approval."
        blocks["events"] = blocks.get("events") or "N/A — no event details were supplied; confirm with the integration owner before approval."
        blocks["tdd_checklist"] = "\n".join([*(f"- [x] {item}" for item in CHECKED_BY_DRIDH), *(f"- [ ] {item}" for item in REVIEW_CHECKLIST)])
        if generated.get("business_rules"):
            approved = {item.flow_id: f"{item.action_text}: {item.result_text}" for item in source["model"].flows}
            blocks["feature_logic"] = "\n".join([
                blocks["feature_logic"], "", "### How Each Business Rule Is Met", "",
                _table(("Rule", "Approved Rule", "How The Design Meets It", "Worked Example"),
                       [[row["flow_id"], approved[row["flow_id"]], row["how_met"], row["example"]] for row in generated["business_rules"]])])
        research = research_references(self.workspace, payload["ideator_session_id"])
        if research:
            blocks["references"] = "\n".join([blocks.get("references", ""), "", "Research this design may rely on (accepted findings only):", "", *research]).strip()
        feature = payload["feature"]
        lines = [
            f"# {feature} — Technical Design Document",
            "",
            metadata,
            "",
            f"**Document Status:** {review_status}",
            f"**Last Updated:** {datetime.now(UTC).date().isoformat()}",
            f"**Feature:** {feature}",
            f"**Owner:** {blocks.get('owner', 'OPEN — owner confirmation required')}",
            f"**Source Use Case Document:** {Path(payload['source']['path']).name}",
            "",
        ]
        aliases = {
            "Document Control": ["document_purpose"],
            "Blocking Reviewers": ["blocking_reviewers"],
            "Problem Statement & Resources": ["problem_resources"],
            "Definitions": ["definitions"],
            "Scope": ["scope"],
            "Out of Scope": ["out_of_scope"],
            "Target Dates and Milestones": ["target_dates"],
            "Design Summary": ["design_summary"],
            "Design Details": ["design_details"],
            "Design Decisions": ["design_decisions"],
            "Dependencies": ["dependencies"],
            "API Design": ["api_design"],
            "Events": ["events"],
            "Data Model": ["data_model"],
            "Architecture Rules": ["architecture_rules"],
            "Bounded Contexts": ["bounded_contexts"],
            "Domain Model": ["domain_model"],
            "Interfaces": ["interfaces"],
            "Glossary": ["glossary"],
            "Engineering Standards": ["engineering_standards"],
            "Quality Approach": ["quality_approach"],
            "Well-Architected Considerations": ["cost", "security_privacy"],
            "Expected Level of Effort": ["effort"],
            "Open Questions And Assumptions": ["open_questions"],
            "OPTIONAL — Technical Overview Supporting Sections": ["technical_alternatives"],
            "Technical Justifications / Alternative Designs": ["technical_alternatives"],
            "Integration/Migration Plan": ["migration"],
            "Rollback Plan": ["rollback"],
            "Feature Flags": ["feature_flags"],
            "Feature/Service Logic": ["feature_logic"],
            "Scaling Estimate": ["scaling_estimate"],
            "Monitoring & Alerting": ["monitoring"],
            "Failure Scenarios And Recovery": ["failure_recovery"],
            "Risks": ["risks"],
            "Acceptance Criteria": ["acceptance"],
            "AI Systems": ["ai_systems"],
            "TDD Completion Checklist": ["tdd_checklist"],
            "Document References": ["references"],
        }
        for section in TDD_SECTIONS:
            lines.extend([f"## {section}", ""])
            keys = aliases.get(section, [])
            if section == "Well-Architected Considerations":
                lines.extend(["### Cost Considerations", "", blocks["cost"], "", "### Security & Privacy Considerations", "", blocks["security_privacy"], ""])
            else:
                body = "\n\n".join(blocks.get(key, DEFAULT_SECTIONS.get(key, "OPEN — requires owner confirmation.")) for key in keys) if keys else "OPEN — requires owner confirmation."
                lines.extend([body, ""])
        text = "\n".join(lines).rstrip() + "\n"
        for key, number in decision_ids.items():  # a reader knows DD-1, not the working name the generator gave it
            if re.fullmatch(r"[A-Z][A-Z0-9]*(?:[-_][A-Z0-9]+)+", key) and not re.fullmatch(r"DD-\d+", key):
                text = re.sub(rf"(?<![\w-]){re.escape(key)}(?![\w-])", number, text)
        document, _ = sanitize_tdd(text)
        return document

    def generate(self, session_id: str, *, model: str | None = None) -> dict[str, Any]:
        self._repair_log = []
        payload = self._load(session_id)
        if payload["status"] != "INQUIRY":
            raise DridhError(ErrorCode.INVALID_TRANSITION, "Only an active Technical Designer inquiry can be generated.")
        if not self.parity(session_id)["ok"]:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Technical inquiry JSON and Markdown are not in parity.")
        missing = self._missing_topics(payload)
        if missing:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "Technical inquiry is incomplete.", details=tuple(missing))
        source = self._validate_source_current(payload)
        names = self._repository_names()
        steps = StepStore(self._directory(session_id))
        changes = payload.get("changes_requested") or []
        rules = [{"flow_id": item.flow_id, "rule": f"{item.action_text}: {item.result_text}"} for item in source["model"].flows if item.flow_type in RULE_TYPES]
        generated = self._worker(
            "dridh/workers/designer-doc-generator",
            "Generate a complete technical design proposal from the approved Use Case baseline and technical inquiry. "
            "Return JSON only with sections (object mapping section keys to concise Markdown text), components, decisions, risks and traceability. "
            "When they matter, the sections Architecture Rules, Bounded Contexts, Domain Model, Interfaces, Glossary and Engineering Standards hold the "
            "engineering rules in the exact table shapes of TABLE-STANDARDS.md section 7.1; for an existing codebase describe layers and dependencies "
            "from code_reacher evidence, and never invent them (mark OPEN and ask instead). "
            "Never invent codebase facts: mark missing evidence OPEN and request confirmation. Preserve every approved Use Case and flow. "
            "Component items: key,name,status(EXISTING/NEW),responsibility,owner,inputs_outputs,dependencies,use_case_ids,flow_ids. "
            "Decision items: key,title,context,decision,alternatives,rationale,consequences,reversibility,evidence,component_keys,related_ids. "
            "Risk items: title,description,mitigation. Traceability items: uc_id,flow_ids,component_keys,decision_keys,api_event. "
            "risk_controls: one item {flag, value: YES or NO, rationale} for EVERY flag in " + json.dumps(list(RISK_FLAGS)) + "; "
            "answer YES with what is unknown when the evidence cannot settle a flag (NO is a claim that must be supported). "
            "Do not allocate CMP, DD or R IDs. Do not mark requirements approved.\n"
            + ("business_rules: one item {flow_id, how_met, example} for EVERY rule and limit below. how_met names the component and what it does; "
               "example is one worked example with real values, the input and the exact result, which becomes a test. These rules are approved: never "
               "write OPEN for them, and nothing elsewhere in the design may contradict them.\nAPPROVED RULES:\n" + json.dumps(rules, ensure_ascii=False) + "\n" if rules else "")
            + "In the inquiry, a later part of an answer (after \"Later:\") corrects an earlier part. What an answer settles is settled: do not call it OPEN.\n"
            + ("CHANGES THE PERSON ASKED FOR (make every one of them; the newest wins): " + json.dumps([c["wanted"] for c in changes], ensure_ascii=False) + "\n" if changes else "")
            + (("REPOSITORIES (this feature may change several; the first is the anchor, which keeps the documents): "
                + json.dumps(names) + ". Every component item also has repository (one of these names) and uses (an array of "
                "{component_key, contract} for each API, event or schema it uses from a component in another repository; empty when none). "
                "Search another repository's code with code_reacher.lookup and its repository name.\n") if names else "")
            + "SOURCE:\n"
            + json.dumps({"revision_id": source["revision_id"], "sha256": source["sha256"], "model": {
                "use_cases": [{"id": item.use_case_id, "title": item.title} for item in source["model"].use_cases],
                "flows": [{"id": item.flow_id, "uc": item.parent_use_case_id} for item in source["model"].flows],
                "actors": [{"id": item.actor_id, "name": item.actor_name} for item in source["model"].actors],
            }}, ensure_ascii=False)
            + "\nINQUIRY:\n" + json.dumps(payload, ensure_ascii=False),
            model=model,
            validate=lambda reply: self._validate_document(reply, payload, source, names),
            steps=steps,
        )
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            layout = session_layout(store.connection, self.workspace.workspace_id, designer=payload["session_id"], ideator=payload["ideator_session_id"])
        target_rel = (payload.get("generated") or {}).get("path") or layout.design()
        target = self.project_root / target_rel
        if target.exists() and (not target.is_file() or target.is_symlink()):
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The target TDD path is not a regular file.")
        if target.exists():
            with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
                current = DocumentRepository(store.connection, self.workspace.workspace_id).current_revision(target_rel)
                if current is None or content_hash(target.read_text(encoding="utf-8")) != current.content_sha256:
                    raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "An unmanaged or edited TDD already exists; it was not overwritten.")
        previous = target.read_bytes() if target.exists() else None
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            with store.transaction() as connection:
                allocator = CoordinatorIdAllocator(connection)
                if previous is not None:
                    allocator.reserve_document_ids(previous.decode("utf-8"), source_document=target_rel, document_type="tdd")
                earlier = _numbers(previous.decode("utf-8")) if previous is not None else {}  # what keeps its name keeps its number

                def number(family: str, name: str) -> str:
                    return earlier.pop((family, name.strip().casefold()), None) or allocator.allocate(family, source_document=target_rel)

                component_rows = [{"key": item["key"], "component_id": number("component", item["name"]), "name": item["name"]} for item in generated["components"]]
                decision_rows = [{"key": item["key"], "decision_id": number("design_decision", item["title"])} for item in generated["decisions"]]
                risk_rows = [{"risk_id": number("risk", item["title"])} for item in generated["risks"]]
                allocated = {"components": component_rows, "decisions": decision_rows, "risks": risk_rows}
                document = self._render_tdd(payload, generated, source, allocated=allocated)
                validation, tdd_model = self._check_document(document, target.name)
                revision, _ = DocumentRepository(connection, self.workspace.workspace_id).record_revision(
                    relative_path=target_rel,
                    document_type="tdd",
                    content=document,
                    standards_version=STANDARDS_VERSION,
                    source_path=target_rel,
                )
                metadata = DocumentRepository(connection, self.workspace.workspace_id).document_metadata(target_rel)
                assert metadata is not None
                validation_id = DocumentRepository(connection, self.workspace.workspace_id).record_validation(
                    revision_id=revision.id,
                    validator=TDD_VALIDATOR,
                    validator_version=TDD_VALIDATOR_VERSION,
                    result=validation,
                )
                design = DesignRepository(connection, self.workspace.workspace_id)
                counts = design.replace_tdd(document_id=str(metadata["id"]), revision_id=revision.id, model=tdd_model)
                findings = design.findings(relative_path=target_rel, document_id=str(metadata["id"]), kind="TDD", current_revision_id=revision.id, current_content=document)
                if findings:
                    raise DridhError(ErrorCode.VALIDATION_FAILED, "SQLite design reconciliation is not clean.", details=tuple(finding.message for finding in findings[:10]))
                reviews = ReviewRepository(connection, self.workspace.workspace_id)
                review_id = reviews.create_review(document_id=str(metadata["id"]), revision_id=revision.id, reviewer="Technical Designer Review", actor="coordinator:technical-designer")
                reviews.open_checklist(review_id, checked_by_dridh=CHECKED_BY_DRIDH, for_person=REVIEW_CHECKLIST)
                component_ids = {item["key"]: item["component_id"] for item in component_rows}
                decision_ids = {item["key"]: item["decision_id"] for item in decision_rows}
                payload["generated"] = {
                    "path": target_rel,
                    "sha256": content_hash(document),
                    "revision_id": revision.id,
                    "validation_id": validation_id,
                    "component_ids": [item["component_id"] for item in component_rows],
                    "decision_ids": [item["decision_id"] for item in decision_rows],
                    "risk_ids": [item["risk_id"] for item in risk_rows],
                    "components": [
                        {
                            "component_id": row["component_id"],
                            "name": component["name"],
                            "status": component["status"],
                            "responsibility": component["responsibility"],
                            "use_case_ids": component["use_case_ids"],
                            "flow_ids": component["flow_ids"],
                            **({"repository": component["repository"],
                                "uses": [{"component_id": component_ids[use["component_key"]], "contract": use["contract"]}
                                         for use in component.get("uses", [])]} if component.get("repository") else {}),
                        }
                        for row, component in zip(component_rows, generated["components"], strict=True)
                    ],
                    "traceability": [
                        {
                            "uc_id": row["uc_id"],
                            "flow_ids": row["flow_ids"],
                            "component_ids": [component_ids[key] for key in row["component_keys"]],
                            "decision_ids": [decision_ids[key] for key in row["decision_keys"]],
                            "api_event": row["api_event"],
                        }
                        for row in generated["traceability"]
                    ],
                    "business_rules": generated["business_rules"],
                    "counts": counts,
                }
                payload["review_id"] = review_id
                payload["handoff"] = None
                payload["status"] = "IN_REVIEW"
                payload["generated_at"] = _now()
                payload["checking"] = os.getpid()  # its form waits for what the check below finds, while this process lives
        try:
            _atomic_write(target, document)  # a crash mid-write leaves the previous document, never a half-written one
            self._save(payload)
        except BaseException:
            if previous is None:
                target.unlink(missing_ok=True)
            else:
                target.write_bytes(previous)
            raise
        steps.clear()
        # The document is written and recorded as IN_REVIEW. What follows is advisory (the handoff review and Jev): a
        # failure there, a provider error included, is recorded on the review and never removes the document.
        try:
            try:
                handoff = self._worker(
                    "dridh/workers/designer-handoff",
                    "Review this TDD and its traceability against the checklist. Return JSON only with summary(string), concerns(string array), open_blockers(string array) and conflicts(string array). "
                    "conflicts: every place where the PROGRAM would behave differently from an approved use case, an approved rule or an answer in the "
                    "inquiry, where two parts of the design describe different behaviour or data, or where something an answer settled is left OPEN. Each is "
                    "one plain sentence a person without technical knowledge can follow, the most serious first. Where only the document disagrees with itself "
                    "(tables, lists of IDs, sections marked N/A) and the program would be the same, say it in concerns instead, never leave it out. "
                    "Empty when there is none. "
                    "Do not approve. Deterministic validation and human review are authoritative. "
                    "Dridh has already checked and passed the format, the identifiers, the references and the validator: raise nothing about them. A concern is "
                    "something the person should know about what the document says.\nCHECKLIST:\n"
                    + json.dumps([*CHECKED_BY_DRIDH, *REVIEW_CHECKLIST])
                    + "\nAPPROVED RULES:\n" + json.dumps(rules, ensure_ascii=False)
                    + "\nAPPROVED USE CASES:\n" + json.dumps([{"id": item.flow_id, "what": f"{item.action_text}: {item.result_text}"} for item in source["model"].flows], ensure_ascii=False)
                    + "\nTDD:\n" + document
                    + "\nINQUIRY:\n" + json.dumps(payload, ensure_ascii=False),
                    model=model,
                    validate=self._check_handoff,
                )
                payload["handoff"] = {
                    "summary": handoff["summary"][:5000],
                    "concerns": _strings(handoff.get("concerns", []), "handoff.concerns"),
                    "open_blockers": _strings(handoff.get("open_blockers", []), "handoff.open_blockers"),
                    "conflicts": _strings(handoff.get("conflicts", []), "handoff.conflicts"),
                }
            except (DridhError, AgentRunError) as exc:
                reason = f"{exc.code.value if isinstance(exc, AgentRunError) else exc.code.name}: {exc.message}"
                payload["handoff"] = {
                    "summary": "Automated Handoff review did not complete; human review remains mandatory.",
                    "concerns": [reason[:500]],
                    "open_blockers": ["Handoff worker evidence unavailable; reviewers must inspect all checklist items."],
                }
            if self._repair_log:
                payload["repair_history"] = list(self._repair_log)
            from dridh.jev.checkpoints import run_checkpoint

            generated = payload.get("generated") or {}
            payload["jev_checkpoint"] = run_checkpoint(
                self.workspace, stage="designer", subject_id=session_id, agent_id="dridh/technical-designer", summary=(
                    f"Technical Design Document validated. Components: {len(generated.get('component_ids', []))}; "
                    f"decisions: {len(generated.get('decision_ids', []))}; risks: {len(generated.get('risk_ids', []))}; "
                    f"every approved Use Case and flow traced: yes."),
                metadata={"source_revision_sha": generated.get("sha256")})
        finally:
            # Whatever the advisory steps recorded, the document and its review stand, and so does what the person decided
            # meanwhile: only what the check found is added to the session as it is now.
            current = self._load(session_id)
            current.pop("checking", None)
            if (current.get("generated") or {}).get("revision_id") == payload["generated"]["revision_id"]:
                current.update({key: payload[key] for key in ("handoff", "jev_checkpoint", "repair_history") if key in payload})
            self._save(current)
        return self.status(session_id)

    def _validate_source_current(self, payload: dict[str, Any]) -> dict[str, Any]:
        return _approved_use_case(self.workspace, payload["ideator_session_id"])

    def approval_challenge(self, session_id: str) -> dict[str, Any]:
        payload = self._load(session_id)
        if payload["status"] != "IN_REVIEW" or not isinstance(payload.get("generated"), dict) or not payload.get("review_id"):
            raise DridhError(ErrorCode.INVALID_TRANSITION, "This TDD is not awaiting human review.")
        return {
            "review_id": payload["review_id"],
            "revision_id": payload["generated"]["revision_id"],
            "confirmation": f"APPROVE {payload['review_id']} {payload['generated']['revision_id'][:12]}",
            "document": payload["generated"]["path"],
            "sha256": payload["generated"]["sha256"],
        }

    def approve(self, session_id: str, *, reviewer: str, confirmation: str) -> dict[str, Any]:
        payload = self._load(session_id)
        challenge = self.approval_challenge(session_id)
        if confirmation != challenge["confirmation"]:
            raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The TDD approval confirmation did not match.")
        reviewer = _required_text(reviewer, "reviewer", limit=100)
        source = self._validate_source_current(payload)
        if source["revision_id"] != payload["source"]["revision_id"] or source["sha256"] != payload["source"]["sha256"]:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The approved Use Case source changed; TDD approval is refused.")
        target_rel = payload["generated"]["path"]
        target = self.project_root / target_rel
        if not target.is_file() or target.is_symlink():
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The TDD is missing or is not a regular file.")
        document = target.read_text(encoding="utf-8")
        if content_hash(document) != payload["generated"]["sha256"]:
            raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The TDD changed after review; approval is refused.")
        validation = validate_tdd(document, file=target.name)
        if not validation.ok:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "The current TDD no longer passes deterministic validation.", details=tuple(validation.errors[:10]))
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            with store.transaction() as connection:
                documents = DocumentRepository(connection, self.workspace.workspace_id)
                metadata = documents.document_metadata(target_rel)
                revision = documents.current_revision(target_rel)
                if metadata is None or revision is None or revision.id != challenge["revision_id"]:
                    raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The TDD revision is stale; approval is refused.")
                latest = documents.latest_validation(revision.id, TDD_VALIDATOR)
                if latest is None or latest.status != "PASS":
                    raise DridhError(ErrorCode.VALIDATION_FAILED, "The TDD revision has no passing stored validation.")
                design = DesignRepository(connection, self.workspace.workspace_id)
                findings = design.findings(relative_path=target_rel, document_id=str(metadata["id"]), kind="TDD", current_revision_id=revision.id, current_content=documents.stored_content(revision.id))
                if findings or not design.is_current(document_id=str(metadata["id"]), revision_id=revision.id, kind="TDD", model=validated_tdd_model(document, target.name)):
                    raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "The TDD design projection is stale or inconsistent.", details=tuple(item.message for item in findings[:10]))
                approval_id = ReviewRepository(connection, self.workspace.workspace_id).decide(
                    payload["review_id"],
                    decision="APPROVED",
                    reviewer=reviewer,
                    reason="Approved the exact Technical Design Document revision.",
                    actor=f"human:{reviewer}",
                    revision_id=revision.id,
                )
        payload["status"] = "APPROVED"
        payload["approval_id"] = approval_id
        payload["approved_by"] = reviewer
        payload["approved_at"] = _now()
        self._save(payload)
        result = self.gate(session_id)
        if not result["unlocked"]:
            raise DridhError(ErrorCode.STATE_CORRUPT, "TDD approval was recorded but the Planner prerequisite gate remains closed.", details=(result["reason"],))
        return {"ok": True, "session_id": session_id, "status": "APPROVED", "approval_id": approval_id, "gate": result}

    def gate(self, session_id: str | None = None) -> dict[str, Any]:
        if session_id is None:
            return {"unlocked": False, "stage": "dridh/planner", "reason": "A Technical Designer session must be bound to the current approved Use Case baseline."}
        payload = self._load(session_id)
        if payload["status"] != "APPROVED":
            return {"unlocked": False, "stage": "dridh/planner", "reason": "The TDD has not received revision-bound human approval."}
        try:
            source = self._validate_source_current(payload)
        except DridhError as exc:
            return {"unlocked": False, "stage": "dridh/planner", "reason": exc.message}
        if source["revision_id"] != payload["source"]["revision_id"] or source["sha256"] != payload["source"]["sha256"]:
            return {"unlocked": False, "stage": "dridh/planner", "reason": "The approved Use Case source revision changed; TDD approval is stale."}
        generated = payload["generated"]
        target = self.project_root / generated["path"]
        if not target.is_file() or target.is_symlink():
            return {"unlocked": False, "stage": "dridh/planner", "reason": "The approved TDD file is missing."}
        document = target.read_text(encoding="utf-8")
        if content_hash(document) != generated["sha256"]:
            return {"unlocked": False, "stage": "dridh/planner", "reason": "The on-disk TDD differs from its approved SHA-256."}
        with StateStore(self.workspace.state_db, self.workspace.workspace_id) as store:
            documents = DocumentRepository(store.connection, self.workspace.workspace_id)
            metadata = documents.document_metadata(generated["path"])
            revision = documents.current_revision(generated["path"])
            if metadata is None or revision is None or revision.id != generated["revision_id"] or revision.content_sha256 != generated["sha256"]:
                return {"unlocked": False, "stage": "dridh/planner", "reason": "The stored TDD revision is not the approved revision."}
            latest = documents.latest_validation(revision.id, TDD_VALIDATOR)
            if latest is None or latest.status != "PASS":
                return {"unlocked": False, "stage": "dridh/planner", "reason": "The approved TDD revision no longer has a passing deterministic validation."}
            review = store.connection.execute(
                "SELECT id FROM human_approval WHERE id=? AND review_id=? AND revision_id=? AND decision='APPROVED'",
                (payload.get("approval_id"), payload["review_id"], revision.id),
            ).fetchone()
            if review is None:
                return {"unlocked": False, "stage": "dridh/planner", "reason": "The exact TDD revision has no matching human approval."}
            design = DesignRepository(store.connection, self.workspace.workspace_id)
            findings = design.findings(relative_path=generated["path"], document_id=str(metadata["id"]), kind="TDD", current_revision_id=revision.id, current_content=documents.stored_content(revision.id))
            if findings or not design.is_current(document_id=str(metadata["id"]), revision_id=revision.id, kind="TDD", model=validated_tdd_model(document, generated["path"])):
                return {"unlocked": False, "stage": "dridh/planner", "reason": findings[0].message if findings else "The SQLite design projection differs from the approved TDD."}
        return {
            "unlocked": True,
            "stage": "dridh/planner",
            "session_id": session_id,
            "tdd_path": generated["path"],
            "use_case_path": payload["source"].get("path", UNASSIGNED.use_cases()),
            "tdd_revision_id": generated["revision_id"],
            "tdd_sha256": generated["sha256"],
            "source_use_case_revision_id": source["revision_id"],
            "approved_by": payload["approved_by"],
            "approved_at": payload["approved_at"],
        }
