"""Typed JSON bridge protocol v1."""

from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

import dridh
from dridh.common.errors import DridhError, ErrorCode
from dridh.common.redaction import redact
from dridh.workspace.paths import validate_workspace_root

PROTOCOL_VERSION = dridh.BRIDGE_PROTOCOL_VERSION
RUNTIME_OPERATIONS = frozenset({"runtime.ping", "runtime.info", "runtime.health"})
# jev.status reads; jev.select reorders providers a person already configured (it can never add an address or a key).
JEV_OPERATIONS = frozenset({"jev.decide", "jev.status", "jev.select", "jev.check"})
IDEATOR_OPERATIONS = frozenset({"ideator.start", "ideator.answer", "ideator.status", "ideator.generate", "ideator.parity", "ideator.gate"})
DESIGNER_OPERATIONS = frozenset({"designer.start", "designer.answer", "designer.status", "designer.generate", "designer.parity", "designer.gate"})
PLANNER_OPERATIONS = frozenset({"planner.start", "planner.clarify", "planner.status", "planner.generate", "planner.sync", "planner.gate"})
# Feature lifecycle. There is deliberately no operation that completes a feature or approves anything: those are human-only CLI commands.
COORDINATOR_OPERATIONS = frozenset({
    "coordinator.create_feature", "coordinator.status", "coordinator.sync", "coordinator.transition",
    "coordinator.get_context", "coordinator.query", "coordinator.validate", "coordinator.list_reviews", "coordinator.review_checklist",  # read-only
})
# Code Reacher: queries are open to Dridh agents; indexing is Coordinator-only (enforced in the dispatcher).
CODE_REACHER_OPERATIONS = frozenset({
    "code_reacher.lookup", "code_reacher.symbol", "code_reacher.dependencies", "code_reacher.index_status", "code_reacher.index",
    "code_reacher.code_for", "code_reacher.owners",
})
WORKSPACE_OPERATIONS = frozenset({"workspace.init", "workspace.status"})
ORCHESTRATION_OPERATIONS = WORKSPACE_OPERATIONS | IDEATOR_OPERATIONS | DESIGNER_OPERATIONS | PLANNER_OPERATIONS | COORDINATOR_OPERATIONS
# Called by the plugin's OpenCode hooks only (not in the agent tool's allow-list); see dridh.hooks.
HOOK_OPERATIONS = frozenset({"hook.context", "hook.tool_call", "hook.session_event", "hook.model", "hook.research_next", "hook.research_began",
                             "hook.research_ended", "hook.mcp_check", "hook.mcp_capture", "hook.mcp_failed"})
from dridh.approvals.pending import APPROVAL_OPERATIONS  # noqa: E402
from dridh.research.operations import RESEARCH_OPERATIONS  # noqa: E402

ALLOWED_OPERATIONS = (RUNTIME_OPERATIONS | JEV_OPERATIONS | ORCHESTRATION_OPERATIONS | CODE_REACHER_OPERATIONS | HOOK_OPERATIONS
                      | RESEARCH_OPERATIONS | APPROVAL_OPERATIONS)
_UNAVAILABLE_REQUEST_ID = "unavailable"


class CallerContext(BaseModel):
    """Who asked. Supplied by the plugin from OpenCode's own session context."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    source: Literal["plugin", "cli", "plugin-form"]  # plugin-form: the server plugin's form handler, never a tool
    agent: str | None = None
    session_id: str | None = None

    @field_validator("agent")
    @classmethod
    def _bounded_agent(cls, value: str | None) -> str | None:
        if value is not None and (not value or len(value) > 100):
            raise ValueError("agent must be a non-empty identifier of at most 100 characters")
        return value


class BridgeRequest(BaseModel):
    """One bridge request envelope. Unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: int
    request_id: str
    workspace_root: str
    operation: str
    payload: dict[str, Any] = Field(default_factory=dict)
    caller: CallerContext | None = None

    @field_validator("protocol_version")
    @classmethod
    def _supported_version(cls, value: int) -> int:
        if value != PROTOCOL_VERSION:
            raise ValueError(f"unsupported protocol_version: {value}")
        return value

    @field_validator("request_id")
    @classmethod
    def _uuid_request_id(cls, value: str) -> str:
        try:
            return str(uuid.UUID(value))
        except (ValueError, AttributeError, TypeError) as exc:
            raise ValueError("request_id must be a UUID") from exc

    @field_validator("workspace_root")
    @classmethod
    def _absolute_workspace(cls, value: str) -> str:
        if not Path(value).is_absolute():
            raise ValueError("workspace_root must be an absolute path")
        return value

    @field_validator("operation")
    @classmethod
    def _non_empty_operation(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("operation must not be empty")
        return value


class BridgeError(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    code: str
    message: str
    details: list[str] = Field(default_factory=list)
    retryable: bool = False
    recovery: str


class BridgeSuccess(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal[1] = 1
    request_id: str
    ok: Literal[True] = True
    data: dict[str, Any]


class BridgeFailure(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    protocol_version: Literal[1] = 1
    request_id: str
    ok: Literal[False] = False
    error: BridgeError


class BridgeRequestError(DridhError):
    """A request error that still carries a safe request ID for the failure envelope."""

    def __init__(
        self,
        code: ErrorCode,
        message: str,
        *,
        request_id: str = _UNAVAILABLE_REQUEST_ID,
        details: list[str] | tuple[str, ...] | None = None,
    ) -> None:
        super().__init__(code, message, details=details)
        self.request_id = request_id


def decode_request(raw: str | bytes) -> BridgeRequest:
    """Parse and validate exactly one request object.

    JSON/syntax, protocol version and malformed-envelope failures are
    ``PROTOCOL_ERROR``; semantic field failures (bad request ID, relative
    workspace, unknown operation) are ``VALIDATION_FAILED``.
    """

    if isinstance(raw, bytes):
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise BridgeRequestError(
                ErrorCode.PROTOCOL_ERROR,
                "request must be UTF-8 encoded JSON.",
                details=(f"decode error at byte {exc.start}",),
            ) from None
    else:
        text = raw

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError as exc:
        raise BridgeRequestError(
            ErrorCode.PROTOCOL_ERROR,
            "request must be valid JSON.",
            details=(f"line {exc.lineno}, column {exc.colno}",),
        ) from None

    if not isinstance(parsed, dict):
        raise BridgeRequestError(
            ErrorCode.PROTOCOL_ERROR,
            "request must be a JSON object.",
            details=(f"received: {type(parsed).__name__}",),
        )

    raw_request_id = parsed.get("request_id")
    request_id = (
        str(redact(raw_request_id))[:200]
        if isinstance(raw_request_id, str)
        else _UNAVAILABLE_REQUEST_ID
    )

    try:
        request = BridgeRequest.model_validate(parsed)
    except ValidationError as exc:
        locations = {str(part) for error in exc.errors() for part in error.get("loc", ())}
        code = ErrorCode.PROTOCOL_ERROR if "protocol_version" in locations else ErrorCode.VALIDATION_FAILED
        details = [
            f"{'.'.join(str(part) for part in error.get('loc', ())) or 'request'}: {error.get('msg', 'invalid')}"
            for error in exc.errors()
        ]
        raise BridgeRequestError(code, "Invalid bridge request.", request_id=request_id, details=details) from None

    if request.operation not in ALLOWED_OPERATIONS:
        raise BridgeRequestError(
            ErrorCode.VALIDATION_FAILED,
            "Unknown bridge operation.",
            request_id=request.request_id,
            details=(f"operation: {request.operation}", f"allowed: {', '.join(sorted(ALLOWED_OPERATIONS))}"),
        )
    return request


def _runtime_info(workspace_root: Path) -> dict[str, Any]:
    package_root = Path(dridh.__file__).resolve().parent
    return {
        "package": "dridh",
        "package_version": dridh.__version__,
        "python_version": sys.version.split()[0],
        "python_executable": sys.executable,
        "bridge_protocol_version": PROTOCOL_VERSION,
        "runtime_location": str(package_root),
        "workspace_root": str(workspace_root),
        "operations": sorted(ALLOWED_OPERATIONS),
        "heavy_dependencies_loaded": any(
            name in sys.modules
            for name in ("fastembed", "onnxruntime", "tree_sitter", "sqlite_vec", "graphqlite")
        ),
    }


# What the plugin asks again and again to know what waits. These change nothing, and their own audit row would change the
# database the plugin watches: it would then ask again, every three seconds, for as long as a form is open.
PLUGIN_READS = frozenset({"approval.pending", "approval.job"})
RESEARCH_READS = frozenset({"research.dossier", "research.read", "research.report.context", "research.report.read"})  # they never take the database's lock


def _audit_invocation(request: BridgeRequest, ok: bool, error_code: str | None, started: float) -> None:
    """Best-effort audit row. The record never changes the outcome of the request it describes."""

    if request.operation.startswith(("runtime.", "hook.")):  # hook.* records its own, more precise rows
        return
    if ok and request.operation in PLUGIN_READS and request.caller.source == "plugin" and not request.caller.agent:
        return  # an agent's question is recorded like every other
    try:
        from dridh.state.invocations import InvocationRepository
        from dridh.state.store import StateStore
        from dridh.workspace.layout import open_workspace

        info = open_workspace(validate_workspace_root(request.workspace_root))
        with StateStore(info.state_db, info.workspace_id) as store:
            if ok and request.operation in RESEARCH_READS:  # its answer is ready: while another one writes for long, it goes out without this row
                store.read().execute("PRAGMA busy_timeout = 250")
            with store.transaction(audit=True) as connection:
                InvocationRepository(connection, info.workspace_id).record(
                    request_id=request.request_id, operation=request.operation, caller=request.caller, payload=request.payload,
                    ok=ok, error_code=error_code, started=started)
    except Exception:  # noqa: BLE001 - auditing must never break a request (no workspace yet, older schema, locked database)
        return


def dispatch(request: BridgeRequest) -> BridgeSuccess:
    """Validate the workspace, run one allow-listed operation and audit it."""

    started = time.monotonic()
    try:
        success = _dispatch(request)
    except DridhError as exc:
        _audit_invocation(request, False, exc.code.value, started)
        raise
    _audit_invocation(request, True, None, started)
    return success


def _dispatch(request: BridgeRequest) -> BridgeSuccess:
    workspace_root = validate_workspace_root(request.workspace_root)
    from dridh.research.operations import refuse_elsewhere

    refuse_elsewhere(request.operation, request.caller.agent if request.caller else None)
    if request.operation == "runtime.ping":
        data: dict[str, Any] = {
            "status": "healthy",
            "bridge_protocol_version": PROTOCOL_VERSION,
            "workspace_root": str(workspace_root),
        }
    elif request.operation == "runtime.info":
        data = _runtime_info(workspace_root)
    elif request.operation == "runtime.health":
        from dridh.health import health
        from dridh.workspace.layout import open_workspace, workspace_exists

        if workspace_exists(workspace_root):
            data = health(open_workspace(workspace_root), full=False, live=request.payload.get("live") is True)
        else:
            from dridh.hooks import SETUP_QUESTION

            data = {"healthy": False, "workspace": False, "summary": "Dridh is not set up in this project yet.", "checks": [], "discovery_ready": False,
                    "problems": ["Workspace: this project is not set up yet."],
                    "setup": {"needed": True, "ask": SETUP_QUESTION, "modes": ["new", "existing"], "then": "workspace.init {mode}",
                              "existing_then": "code_reacher.index"}}
    elif request.operation in RESEARCH_OPERATIONS:
        from dridh.research.bridge_ops import dispatch_research
        from dridh.workspace.layout import open_workspace

        data = dispatch_research(request, open_workspace(workspace_root))
    elif request.operation in APPROVAL_OPERATIONS:
        from dridh.approvals import pending as approvals
        from dridh.workspace.layout import open_workspace, workspace_exists

        agent = request.caller.agent if request.caller else None
        source = request.caller.source if request.caller else None
        approvals._check_caller(request.operation, agent, source)
        # First, and without a workspace: OpenCode starts before the project is set up, and the secret is the person's, kept in
        # their state folder. Refused here, no answer could be recorded until OpenCode was started again.
        if request.operation == approvals.SECRET:
            approvals.set_form_secret(str(request.payload.get("secret") or ""))
            return BridgeSuccess(request_id=request.request_id, data={"stored": True})
        if not workspace_exists(workspace_root):
            # Updating Dridh is about the program, not the project: its form works in any folder.
            from dridh.approvals import program_forms

            if request.operation == approvals.PENDING and request.payload.get("offers") is True:
                return BridgeSuccess(request_id=request.request_id, data=program_forms.pending())
            if request.operation == approvals.RECORD and request.payload.get("kind") == program_forms.KIND:
                return BridgeSuccess(request_id=request.request_id, data=program_forms.record(workspace_root, request.payload, request.caller))
            raise DridhError(ErrorCode.WORKSPACE_NOT_FOUND, "The project has no Dridh workspace.",
                             details=(str(workspace_root / ".opencode" / "dridh"),),
                             recovery="Run dridh init in the project root first.")
        from dridh.approvals import repair_forms

        # A workspace that cannot be opened still has one decision: its repair, answered in the chat like any other.
        broken = repair_forms.needed(workspace_root) if request.operation in (approvals.PENDING, approvals.RECORD) else None
        if broken is not None and request.operation == approvals.PENDING:
            return BridgeSuccess(request_id=request.request_id, data=repair_forms.pending(workspace_root))
        if broken is not None and request.operation == approvals.RECORD:
            return BridgeSuccess(request_id=request.request_id, data=repair_forms.record(workspace_root, request.payload, request.caller))
        info = open_workspace(workspace_root)
        if request.operation == approvals.KEY:
            data = approvals.store_key(info, request.payload, request.caller)
        else:
            from dridh.approvals import jobs as action_jobs

            ended = request.payload.get("writer_ended")
            if request.operation == approvals.PENDING and agent is None and isinstance(ended, dict):
                approvals.report_writer_ended(info, str(ended.get("session_id") or ""), str(ended.get("writer") or ""))
            data = (approvals.pending(info, agent, offers=request.payload.get("offers") is True) if request.operation == approvals.PENDING
                    else action_jobs.status(info, str(request.payload.get("job") or "")) if request.operation == approvals.JOB
                    else approvals.card(info, str(request.payload.get("which") or "status"), str(request.payload.get("subject") or ""), int(request.payload.get("index") or 0)) if request.operation == approvals.CARD
                    else approvals.record(info, request.payload, request.caller))
    elif request.operation in ORCHESTRATION_OPERATIONS:
        from dridh.orchestration.bridge_ops import dispatch_orchestration

        data = dispatch_orchestration(request)
    elif request.operation in CODE_REACHER_OPERATIONS:
        from dridh.code_reacher.bridge_ops import dispatch_code_reacher

        data = dispatch_code_reacher(request)
    elif request.operation in HOOK_OPERATIONS:
        from dridh.hooks import dispatch_hook

        data = dispatch_hook(request)
    elif request.operation in JEV_OPERATIONS:
        from dridh.jev.bridge_ops import dispatch_jev

        data = dispatch_jev(request)
    else:  # defensive: decode_request already rejected unknown operations
        raise DridhError(
            ErrorCode.VALIDATION_FAILED,
            "Unknown bridge operation.",
            details=(f"operation: {request.operation}",),
        )
    return BridgeSuccess(request_id=request.request_id, data=data)


def failure_envelope(error: DridhError, request_id: str = _UNAVAILABLE_REQUEST_ID) -> BridgeFailure:
    return BridgeFailure(
        request_id=request_id,
        error=BridgeError(
            code=error.code.value,
            message=error.message,
            details=list(error.details),
            retryable=error.retryable,
            recovery=error.recovery,
        ),
    )


def handle_request(raw: str | bytes) -> BridgeSuccess | BridgeFailure:
    """Convert one raw request into exactly one response model."""

    try:
        request = decode_request(raw)
    except BridgeRequestError as exc:
        return failure_envelope(exc, exc.request_id)
    except DridhError as exc:
        return failure_envelope(exc)
    except Exception as exc:  # noqa: BLE001
        from dridh.common.errors import internal_error

        return failure_envelope(internal_error(exc))

    try:
        return dispatch(request)
    except DridhError as exc:
        return failure_envelope(exc, request.request_id)
    except Exception as exc:  # noqa: BLE001
        from dridh.common.errors import internal_error

        return failure_envelope(internal_error(exc), request.request_id)


def serialise_response(response: BridgeSuccess | BridgeFailure) -> str:
    """Serialise exactly one compact JSON line."""

    return json.dumps(response.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=False)
