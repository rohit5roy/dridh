# ruff: noqa: E701,E702,E401,F401,I001,A,B008
"""Dridh command line: installation, workspace, Coordinator sessions, workflows and the bridge.

Every command writes one JSON document to stdout. Human confirmations (approval and
rejection) write their prompt to stderr and read the typed answer from a terminal.
Structured failures are written to stderr as JSON and exit with status 1.
"""

from __future__ import annotations

import asyncio
import getpass
import json
import platform
import re
import sys
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import typer

import dridh
from dridh.assets import default_agent_source, default_plugin_source
from dridh.common.errors import DridhError, ErrorCode, from_agent_error
from dridh.common.redaction import redact
from dridh.cli.render import force_json, render, render_error, to_json, wants_json
from dridh.document_contracts.findings import Finding, ValidationResult
from dridh.document_contracts.ledger_store import load_ledger_decisions, record_ledger_decision
from dridh.document_contracts.registry import DEFAULT_CONTRACT_VERSION, ContractBundleError, load_contract_bundle
from dridh.document_contracts.markdown import parse_tables, plain
from dridh.document_contracts.validator import (
    H_LEDGER,
    LDG_ID,
    NO_APPROVER,
    LEDGER_APPROVAL_REQUIRED,
    STANDARDS_VERSION,
    LedgerDecision,
    classify_document,
    content_revision,
    ledger_entry_revision,
    sanitize_tdd,
    validate_central_plan,
    validate_component_master,
    validate_coordinator,
    validate_document,
    validate_document_collection,
    validate_ledger,
    validate_phase_file,
    validate_qa_log,
    validate_story_graph,
    validate_tdd,
    validate_test_plan,
    validate_use_cases,
)
from dridh.cli.exit_codes import exit_code_for
from dridh.designer.service import DesignerService
from dridh.ideator.service import IdeatorService
from dridh.planner.service import PlannerService
from dridh.install.installer import (
    apply_install,
    apply_uninstall,
    plan_install,
    plan_uninstall,
    resolve_layout,
)
from dridh.install.installer import (
    status as runtime_status,
)
from dridh.orchestration.sessions import SessionService
from dridh.state.design import DesignRepository, validated_master_model, validated_tdd_model
from dridh.state.documents import DocumentRepository
from dridh.state.planning import PlanningRepository, validated_central, validated_phase, validated_test_plan
from dridh.state.store import StateStore
from dridh.state.usecases import UseCaseRepository, validated_model
from dridh.workspace.layout import discover_workspace_root, init_workspace, open_workspace, workspace_exists

app = typer.Typer(
    name="dridh",
    help="Dridh harness: install the OpenCode runtime, manage project workspaces and take features from idea to delivery. "
    "Output is readable text in a terminal and JSON otherwise; add --json anywhere to force JSON.",
    add_completion=False,
    invoke_without_command=True,
    no_args_is_help=True,
)
session_app = typer.Typer(help="Start or resume Dridh Coordinator sessions through OpenCode.", no_args_is_help=True)
ideator_app = typer.Typer(help="Run resumable Ideator discovery, Use Case generation and human review.", no_args_is_help=True)
designer_app = typer.Typer(help="Run approved-baseline Technical Designer inquiry, TDD generation and review.", no_args_is_help=True)
app.add_typer(session_app, name="session")
feature_app = typer.Typer(help="Track a feature through the Dridh lifecycle (ideation to completion).", no_args_is_help=True)
app.add_typer(feature_app, name="feature")
code_app = typer.Typer(help="Query the Code Reacher codebase index.", no_args_is_help=True)
app.add_typer(code_app, name="code")
execute_app = typer.Typer(help="Run the human-approved plan's stories with the Executor.", no_args_is_help=True)
app.add_typer(execute_app, name="execute")
app.add_typer(ideator_app, name="ideator")
app.add_typer(designer_app, name="designer")

EXIT_PREREQUISITE_MISSING = 3

PROJECT_OPTION = typer.Option(
    None, "--workspace", "--project",
    help="Workspace root (the project that holds .opencode/dridh/). Default: the nearest directory at or above the current one "
         "that holds a Dridh workspace, else the nearest Git root, else the current directory.",
)
CONFIG_DIR_OPTION = typer.Option(None, "--config-dir", help="OpenCode configuration directory. Defaults to OpenCode's own: OPENCODE_CONFIG_DIR, $XDG_CONFIG_HOME/opencode or ~/.config/opencode.")
CONFIG_FILE_OPTION = typer.Option(None, "--config-file", help="opencode.json or opencode.jsonc, when both exist.")
DRY_RUN_OPTION = typer.Option(False, "--dry-run", help="Show the exact changes without writing anything.")
FORCE_OPTION = typer.Option(False, "--force", help="Replace or remove files Dridh does not manage. Originals are backed up first.")


def _emit(document: Any, view: str | None = None) -> None:
    """JSON for scripts, agents and pipes; readable text in a terminal (see dridh.cli.render)."""
    typer.echo(to_json(document) if wants_json() else render(document, view))


def _version_text() -> str:
    package_location = Path(dridh.__file__).resolve().parent
    return "\n".join(
        [
            f"dridh {dridh.__version__}",
            f"Python: {platform.python_version()}",
            f"Python executable: {sys.executable}",
            f"Bridge protocol: {dridh.BRIDGE_PROTOCOL_VERSION}",
            f"Runtime location: {package_location}",
            f"Updates: {_updates_line()}",
        ]
    )


def _updates_line() -> str:
    try:
        from dridh import updates

        info = updates.status()
    except Exception:  # noqa: BLE001 - --version must always answer
        return "unknown"
    text = "automatic" if info["automatic"] else f"not automatic ({info['off_reason']})"
    if info.get("updated_at"):
        text += f", last updated {info['updated_at'][:10]}"
    return text


def _project(value: str | None) -> Path:
    if value:
        return Path(value).expanduser().resolve()
    return discover_workspace_root(Path.cwd())


def _workspace(project: str):  # type: ignore[no-untyped-def]
    return open_workspace(_project(project))


def _operator() -> str:
    return f"cli:{getpass.getuser()}"


def _confirm(expected: str, summary: str, *, answers: tuple[str, ...] = ("yes", "no")) -> str:
    """Ask one decision: a short readable summary, then one ``[y/N]`` (an empty answer is No).

    ``expected`` names the object being decided (``RS-900 dossier revision 3``); it is shown, never typed.
    A pipe or script cannot answer; inside an agent session (``DRIDH_AGENT_SESSION``) it is refused outright.
    Both are guards on the supported interfaces, not authentication. Returns the answer value.
    """
    from dridh.approvals import decisions
    from dridh.approvals.human_approval import form_confirmed, refuse_agent_session

    refuse_agent_session()
    if form_confirmed():  # the person answered this in a chat form: the runner of that answer, nothing to ask again
        return answers[0]
    if not sys.stdin.isatty():
        raise DridhError(
            ErrorCode.AUTHORIZATION_DENIED,
            "Approval needs an interactive terminal. Scripts, pipes and agents cannot approve.",
            recovery="Run the command in a terminal and answer the question shown.",
        )
    allowed = tuple(decisions.Answer(value, value.capitalize()) for value in answers)
    # The summary already names the object and the state; a title only when there is nothing else to read.
    request = decisions.Decision(kind="cli", subject="", title="" if summary.strip() else f"Decide: {expected}",
                                 detail=summary, answers=allowed)
    try:
        answer = decisions.ask(request)
    except ValueError as exc:
        raise DridhError(ErrorCode.APPROVAL_REQUIRED, "The answer was not understood. Nothing was changed.",
                         details=(str(exc),), recovery="Run the command again and answer y or n (empty is No).") from None
    if answer != answers[0]:
        raise DridhError(
            ErrorCode.APPROVAL_REQUIRED,
            "No was answered. Nothing was changed.",
            details=(f"answer: {answer}",),
            recovery="Run the command again when you want to proceed.",
        )
    return answer


@app.callback()
def bootstrap(
    context: typer.Context,
    version: bool = typer.Option(False, "--version", "-v", help="Show package, runtime and bridge protocol versions.", is_eager=True),
) -> None:
    if version:
        typer.echo(_version_text())
        raise typer.Exit()


@app.command("bridge")
def bridge_command(serve: bool = typer.Option(False, "--serve", help="Answer one request per line until the input ends.")) -> None:
    """Read one JSON request from stdin and write exactly one JSON response (used by the OpenCode plugin)."""

    from dridh.common.bridge import run_bridge, serve_bridge

    raise typer.Exit(code=serve_bridge() if serve else run_bridge())


MODE_OPTION = typer.Option(
    None,
    "--mode",
    help="Workspace mode: 'new' (new codebase) or 'existing' (enhancing an existing repository). "
    "Asked interactively when omitted in a terminal; required for non-interactive use when creating a workspace.",
)


def _resolve_init_mode(root: Path, mode: str | None) -> tuple[str | None, str]:
    """Return (mode, source). Creating a workspace never silently guesses the mode."""

    from dridh.workspace.layout import WORKSPACE_MODES, suggest_mode, workspace_exists

    if mode is not None and mode not in WORKSPACE_MODES:
        raise typer.BadParameter(f"must be one of: {', '.join(WORKSPACE_MODES)}", param_hint="--mode")
    if workspace_exists(root):
        return mode, "existing-workspace"
    if mode is not None:
        return mode, "flag"
    if not sys.stdin.isatty():
        raise typer.BadParameter(
            "this creates a new workspace, so state whether the project is a new codebase or an existing repository: "
            "--mode new|existing",
            param_hint="--mode",
        )
    suggestion = suggest_mode(root)
    chosen = typer.prompt(
        f"Is this a new codebase or an existing repository? [{'/'.join(WORKSPACE_MODES)}] (suggested from the folder: {suggestion})",
        default=suggestion,
        value_proc=_parse_mode_answer,
    )
    return chosen, "prompt"


def _parse_mode_answer(answer: str) -> str:
    """Accept 'new'/'existing' (any case); an invalid answer makes the prompt ask again."""

    from dridh.workspace.layout import WORKSPACE_MODES

    value = str(answer).strip().lower()
    if value not in WORKSPACE_MODES:
        raise typer.BadParameter(f"answer one of: {', '.join(WORKSPACE_MODES)}")
    return value


workspace_app = typer.Typer(help="Check, rebuild or move this project's Dridh workspace.", no_args_is_help=True)
app.add_typer(workspace_app, name="workspace")


@workspace_app.command("diagnose")
def workspace_diagnose(project: str = PROJECT_OPTION) -> None:
    """Read-only: what state this project's workspace is in (ok, migratable, too_old, too_new, corrupt_descriptor,
    corrupt_database or root_mismatch) and the exact next command. Changes nothing."""
    from dridh.workspace import repair

    _emit(repair.diagnose(_project(project)), "workspace-diagnose")


@workspace_app.command("recreate")
def workspace_recreate(force: bool = typer.Option(False, "--force", help="Rebuild even a workspace that is ok or upgradable."),
                       project: str = PROJECT_OPTION) -> None:
    """Back the workspace up (verified, outside the project), MOVE it aside (never deleted) and create a fresh one at the same
    root. Needs your confirmation. Source files, .git, docs/dridh/ and your settings are not touched."""
    from dridh.workspace import repair

    _emit(repair.recreate(_project(project), _confirm, force=force), "workspace-change")


@workspace_app.command("relocate")
def workspace_relocate(accept_unverified: bool = typer.Option(False, "--accept-unverified", help="Move it although Dridh cannot confirm "
                                                              "the project is the same (no Git history to compare)."),
                       project: str = PROJECT_OPTION) -> None:
    """After a project moved or was renamed: point its workspace at the new folder, after checking it is the same project.
    Needs your confirmation. A workspace copied from a different project is refused."""
    from dridh.workspace import repair

    _emit(repair.relocate(_project(project), _confirm, accept_unverified=accept_unverified), "workspace-change")


@app.command("init")
def init_command(project: str = PROJECT_OPTION, mode: str | None = MODE_OPTION) -> None:
    """Create the project-local workspace under .opencode/dridh/ (idempotent)."""

    root = _project(project)
    resolved, source = _resolve_init_mode(root, mode)
    info, created = init_workspace(root, mode=resolved)
    if not created and mode is not None and mode != info.mode:
        raise DridhError(
            ErrorCode.CONFIGURATION_CONFLICT,
            f"This workspace was created in '{info.mode}' mode; it was not changed to '{mode}'.",
            recovery="Keep the existing mode, or remove .opencode/dridh/ deliberately and run init again.",
        )
    with StateStore(info.state_db, info.workspace_id):
        pass
    _emit({"created": created, "mode_source": source, "workspace": info.to_dict()})


COORDINATOR_AGENT = "dridh/coordinator"


@app.command("start")
def start_command(
    project: str | None = PROJECT_OPTION,
    prompt: str | None = typer.Option(None, "--prompt", help="First message for the Coordinator (for example the feature to build)."),
    config_dir: str | None = CONFIG_DIR_OPTION,
    mode: str | None = MODE_OPTION,
    dry_run: bool = typer.Option(False, "--dry-run", help="Run every check and show what would be launched, without launching OpenCode."),
) -> None:
    """Open OpenCode in this workspace with the Dridh Coordinator selected. Your OpenCode defaults are not changed."""

    import os
    import subprocess

    from dridh.diagnostics import FAIL, check_credentials, check_opencode, check_runtime

    root = _project(project)
    if not workspace_exists(root):
        if not sys.stdin.isatty():
            raise DridhError(ErrorCode.WORKSPACE_NOT_FOUND, f"{root} has no Dridh workspace.",
                             recovery="Run `dridh init --mode new|existing` there first, or run `dridh start` in a terminal to be asked.")
        if not typer.confirm(f"{root} has no Dridh workspace. Create one now?", default=True, err=True):
            raise typer.Exit(EXIT_USAGE)
        resolved, _ = _resolve_init_mode(root, mode)
        init_workspace(root, mode=resolved)
    info, store = _open_state(str(root))  # refuses a workspace from another Dridh version or an unreadable state
    store.close()

    env = dict(os.environ)
    if config_dir:
        env["OPENCODE_CONFIG_DIR"] = str(Path(config_dir).expanduser().resolve())
    checks = [check_opencode(env, _diagnostic_run), *check_runtime(env.get("OPENCODE_CONFIG_DIR"))]
    failed = [c for c in checks if c.status == FAIL]
    if failed:
        raise DridhError(ErrorCode.DEPENDENCY_UNAVAILABLE, "Dridh cannot start: " + "; ".join(f"{c.title}: {c.detail}" for c in failed),
                         recovery=next((c.remedy for c in failed if c.remedy), "Run `dridh doctor` for details."))
    credentials = check_credentials(env)

    # Select the Coordinator for this process only: OPENCODE_CONFIG_CONTENT layers over the user's configuration and is
    # never written anywhere, so the global default_agent stays as it is.
    layered: dict[str, Any] = {}
    if env.get("OPENCODE_CONFIG_CONTENT"):
        try:
            layered = json.loads(env["OPENCODE_CONFIG_CONTENT"])
        except ValueError:
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, "OPENCODE_CONFIG_CONTENT is set but is not valid JSON.",
                             recovery="Unset it or fix it, then run `dridh start` again.") from None
    layered["default_agent"] = COORDINATOR_AGENT
    models = _workspace_models(info)
    if models.get("provider"):
        layered.setdefault("model", f"{models['provider']}/{models['default']}")
    env["OPENCODE_CONFIG_CONTENT"] = json.dumps(layered, sort_keys=True)

    executable = env.get("DRIDH_OPENCODE_BIN") or "opencode"
    env["PWD"] = str(root)  # OpenCode trusts $PWD over the real working directory
    argv = [executable, str(root)] + (["--prompt", prompt] if prompt else [])
    features = _lifecycle(str(root)).list_features()
    summary = {
        "workspace": str(root),
        "mode": info.mode,
        "features": [{k: f[k] for k in ("slug", "stage", "status")} for f in features],
        "agent": COORDINATOR_AGENT,
        "model": layered.get("model") or f"{models.get('default')} (provider not set in dridh.yaml; OpenCode chooses)",
        "credentials": credentials.detail,
        "argv": argv,
        "session_id": "not recorded: the interactive OpenCode interface does not report it; use `dridh session start` for a recorded session",
    }
    if dry_run:
        _emit({"dry_run": True, **summary})
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "`dridh start` opens the interactive OpenCode interface and needs a terminal.",
                         recovery="Use `dridh session start \"<message>\"` for scripted runs, or `dridh start --dry-run` to check.")
    sys.stderr.write(f"Starting OpenCode in {root} with {COORDINATOR_AGENT} selected. Your default agent is not changed.\n")
    for f in features:
        sys.stderr.write(f"  feature {f['slug']}: {f['stage']} ({f['status']})\n")
    if not features:
        sys.stderr.write("  no features yet: tell the Coordinator what you want to build.\n")
    if credentials.status != "PASS":
        sys.stderr.write(f"  warning: {credentials.detail} {credentials.remedy}\n")
    raise typer.Exit(subprocess.run(argv, cwd=str(root), env=env, check=False).returncode)  # noqa: S603 - fixed argv, no shell


def _diagnostic_run(argv: list[str]):  # type: ignore[no-untyped-def]
    import subprocess

    return subprocess.run(argv, capture_output=True, text=True, timeout=8.0, check=False, shell=False)  # noqa: S603


def _workspace_models(info: Any) -> dict[str, Any]:
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config

    try:
        return load_config(info.root / CONFIG_FILENAME).models.model_dump()
    except (OSError, ValueError):
        return {}


def _glow(dry_run: bool) -> tuple[str | None, dict[str, Any]]:
    """glow for the terminal panel's reader: found, or installed now (never on a dry run). Without it the reader shows
    raw Markdown, so an install that cannot provide it stops here and says how to fix it."""
    from dridh.install import glow

    found = glow.find()
    if found or dry_run:
        return found, {"path": found, "installed": False} if found else {"path": None, "will_install": glow.GLOW_VERSION}
    try:
        path, installed = glow.ensure()
    except glow.GlowUnavailable as exc:
        typer.echo(json.dumps({"ok": False, "error": {
            "code": "GLOW_UNAVAILABLE", "message": f"glow (document rendering in the terminal panel) is missing: {exc}",
            "recovery": "Install glow (https://github.com/charmbracelet/glow), or set DRIDH_GLOW to its path, then run this again."}}),
            err=True)
        raise typer.Exit(EXIT_PREREQUISITE_MISSING) from exc
    return path, {"path": path, "installed": installed}


@app.command("install")
def install_command(
    config_dir: str | None = CONFIG_DIR_OPTION,
    config_file: str | None = CONFIG_FILE_OPTION,
    dry_run: bool = DRY_RUN_OPTION,
    strip_comments: bool = typer.Option(False, "--strip-comments", help="Allow a rewrite that drops JSONC comments. A backup is written first."),
    force: bool = FORCE_OPTION,
) -> None:
    """Install the Dridh plugin, agent profiles and plugins entry into the OpenCode configuration."""

    layout = resolve_layout(config_dir, config_file)
    glow_path, glow_info = _glow(dry_run)
    plan = plan_install(
        layout,
        plugin_source=default_plugin_source(),
        agent_source=default_agent_source(),
        strip_comments=strip_comments,
        glow=glow_path,
    )
    if dry_run:
        _emit({"mode": "dry-run", "changed": bool(plan.changes), "plan": plan.to_dict(), "glow": glow_info})
        return
    result = apply_install(plan, force=force)
    _emit({"mode": "apply", **result, "plan": plan.to_dict(), "glow": glow_info})


@app.command("upgrade")
def upgrade_command(
    config_dir: str | None = CONFIG_DIR_OPTION,
    config_file: str | None = CONFIG_FILE_OPTION,
    dry_run: bool = DRY_RUN_OPTION,
    strip_comments: bool = typer.Option(False, "--strip-comments", help="Allow a rewrite that drops JSONC comments. A backup is written first."),
    force: bool = FORCE_OPTION,
) -> None:
    """Update an existing Dridh installation to this version, keeping your OpenCode configuration.

    Idempotent. Only files recorded as Dridh-owned are updated or removed; a managed file you edited is
    reported as a conflict and replaced only with --force (the original is backed up first).
    """

    from dridh.install.installer import _load_manifest

    layout = resolve_layout(config_dir, config_file)
    previous = _load_manifest(layout)
    if previous is None:
        typer.echo(
            json.dumps({"ok": False, "error": {"code": "NOT_INSTALLED", "message": "Dridh is not installed in this OpenCode configuration.",
                                               "recovery": "Run `dridh install` first (use --dry-run to preview)."}}),
            err=True,
        )
        raise typer.Exit(EXIT_PREREQUISITE_MISSING)
    glow_path, glow_info = _glow(dry_run)
    plan = plan_install(
        layout,
        plugin_source=default_plugin_source(),
        agent_source=default_agent_source(),
        strip_comments=strip_comments,
        glow=glow_path,
    )
    versions = {"from_version": previous.get("dridh_version"), "to_version": dridh.__version__}
    if dry_run:
        _emit({"mode": "dry-run", **versions, "changed": bool(plan.changes), "plan": plan.to_dict(), "glow": glow_info})
        return
    result = apply_install(plan, force=force)
    _emit({"mode": "apply", **versions, **result, "plan": plan.to_dict(), "glow": glow_info})


update_app = typer.Typer(
    help="Keep Dridh up to date. Safe updates (the new version opens the same projects) install automatically once a day "
         "when OpenCode starts; one that would not open your current projects waits for you. With no subcommand: check now "
         "and install the newest release (asking first when it would not open your current projects).",
    invoke_without_command=True)
app.add_typer(update_app, name="update")
def recovery_migration(
    continue_: bool = typer.Option(False, "--continue", help="Accept the database as it is now as the upgrade's new "
                                                             "starting point, after every check passes and a typed "
                                                             "confirmation; the original backup is kept."),
    project: str = PROJECT_OPTION,
) -> None:
    """After an interrupted upgrade whose database changed since: restore the backup (`dridh restore`) or continue."""
    from dridh.state.migrations import continue_after_changed_hash, read_intent
    from dridh.workspace.layout import open_workspace as _open
    from dridh.workspace.lock import WorkspaceLock

    _update_human_only()
    info = _open(_project(project))
    intent = read_intent(info.state_db)
    if not continue_:
        _emit({"interrupted_upgrade": intent is not None, "intent": intent,
               "next": "dridh recovery migration --continue, or dridh restore <backup> <new folder>" if intent else None})
        return
    with WorkspaceLock(info.root, "exclusive"):
        result = continue_after_changed_hash(info.state_db, info.workspace_id, info.workspace_id, _confirm, _operator())
    _emit(result)


def _update_human_only() -> None:
    """Replacing Dridh on this computer is a person's step, not an agent's."""
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()


def _update_result(result: dict[str, Any]) -> None:
    _emit(result, "update")
    if result.get("ok") is False and result.get("action") in ("failed", "busy", "offline", "refused"):
        raise typer.Exit(EXIT_PREREQUISITE_MISSING)


@update_app.callback()
def update_command(
    ctx: typer.Context,
    auto: bool = typer.Option(False, "--auto", help="The background check the OpenCode plugin runs: at most once a day, installs "
                                                    "only a safe release, and only when no Dridh work is running."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Install a release that cannot open your current projects without asking."),
) -> None:
    from dridh import updates

    if ctx.invoked_subcommand is not None:
        return
    if auto:
        _emit(updates.auto(), "update")
        return
    _update_human_only()

    def confirm(question: str) -> bool:
        if yes:
            return True
        if not sys.stdin.isatty():
            return False  # a chat form never answers this one: "Install it anyway" is its own answer (--yes)
        return typer.confirm(question, default=False)

    from dridh.cli.progress import for_person

    steps = for_person()

    def ask(question: str) -> bool:
        if steps:
            steps.close()
        return confirm(question)

    ok = False
    try:
        result = updates.update_now(runtime=updates.Runtime(progress=steps), confirm=ask)
        ok = result.get("ok") is not False
    finally:
        if steps:
            steps.close(ok)
    _update_result(result)


@update_app.command("status")
def update_status() -> None:
    """The version here, whether updates are automatic, and what the last check found (no network)."""
    from dridh import updates

    _emit(updates.status(), "update-status")


@update_app.command("off")
def update_off() -> None:
    """Stop automatic updates (dridh update still works when you run it)."""
    from dridh import updates

    _update_human_only()
    _emit(updates.set_auto(False), "update-status")


@update_app.command("on")
def update_on() -> None:
    """Turn automatic updates back on."""
    from dridh import updates

    _update_human_only()
    _emit(updates.set_auto(True), "update-status")


@update_app.command("rollback")
def update_rollback(
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask first."),
    discard_changes: bool = typer.Option(False, "--discard-changes",
                                         help="Also roll back projects that changed since this version upgraded them. "
                                              "Their newer state is moved aside (state-discarded-…), never deleted, after "
                                              "a confirmation naming each project."),
) -> None:
    """Put back the version the last update replaced; the newer one is not installed again automatically.

    Projects this version upgraded are restored from their pre-migration backups as one unit, only when every one is
    unchanged since (or with --discard-changes) and every backup verifies. An interrupted rollback resumes here."""
    from dridh import updates

    _update_human_only()
    previous = updates.status().get("previous")
    resuming = updates.rollback_intent_path(updates.config_dir()).exists()
    if previous and not yes and not resuming:
        if not sys.stdin.isatty() or not typer.confirm(f"Replace Dridh {dridh.__version__} with {previous}?", default=False):
            _emit({"ok": False, "action": "cancelled", "version": dridh.__version__, "reason": "nothing was changed"}, "update")
            return
    _update_result(updates.rollback(discard_changes=discard_changes, confirm=_confirm))


@app.command("uninstall")
def uninstall_command(
    config_dir: str | None = CONFIG_DIR_OPTION,
    config_file: str | None = CONFIG_FILE_OPTION,
    dry_run: bool = DRY_RUN_OPTION,
    force: bool = FORCE_OPTION,
) -> None:
    """Remove the Dridh runtime. Restores the original configuration when it is unchanged."""

    layout = resolve_layout(config_dir, config_file)
    plan = plan_uninstall(layout)
    if dry_run:
        _emit({"mode": "dry-run", "plan": plan.to_dict()})
        return
    result = apply_uninstall(plan, force=force)
    _emit({"mode": "apply", **result})


@app.command("status")
def status_command(config_dir: str | None = CONFIG_DIR_OPTION, project: str | None = typer.Option(None, "--workspace", "--project")) -> None:
    """Report the shared runtime and, when given, the project workspace."""

    report: dict[str, Any] = {"runtime": runtime_status(resolve_layout(config_dir, None))}
    if project is not None:
        try:
            info = _workspace(project)
            report["workspace"] = {"initialised": True, **info.to_dict()}
        except DridhError as exc:
            if exc.code is not ErrorCode.WORKSPACE_NOT_FOUND:
                raise
            report["workspace"] = {"initialised": False}
    _emit(report)


@app.command("doctor")
def doctor_command(
    config_dir: str | None = CONFIG_DIR_OPTION,
    project: str | None = typer.Option(None, "--workspace", "--project", help="Also check this project's workspace."),
    as_json: bool = typer.Option(False, "--json", help="Machine-readable output."),
) -> None:
    """Check the environment and installation (read-only). Exits 3 when a mandatory prerequisite is missing."""

    from dridh.diagnostics import render_text, run_checks, summarize

    checks = run_checks(config_dir=config_dir, project=_project(project) if project is not None else None)
    summary = summarize(checks)
    if as_json:
        _emit({**summary, "checks": [check.to_dict() for check in checks]})
    else:
        typer.echo(render_text(checks))
    if not summary["ok"]:
        raise typer.Exit(EXIT_PREREQUISITE_MISSING)


@app.command("index")
def index_command(
    project: str = PROJECT_OPTION,
    status: bool = typer.Option(False, "--status", help="Show the current index instead of updating it."),
    no_embed: bool = typer.Option(False, "--no-embed", help="Skip semantic embeddings (full-text and call graph only)."),
    progress: bool = typer.Option(False, "--progress", help="Report progress on stderr as JSON lines (for the OpenCode TUI)."),
    if_changed: bool = typer.Option(False, "--if-changed", help="Only when files changed since the last index; updates the folder that index was built from."),
    repository: str = typer.Option("", "--repository", help="Index another listed repository instead (see `dridh repo list`)."),
) -> None:
    """Build or incrementally update the Code Reacher index of this project (only changed files are re-parsed)."""

    from dridh.code_reacher.indexer import CodeIndexer, index_freshness
    from dridh.code_reacher.search import CodeSearch

    from dridh.code_reacher.mapping import refresh_mapping

    workspace = _workspace(project)
    if status:
        _emit(CodeSearch(workspace).status())
        return
    if repository:
        from dridh.workspace import repositories as repos

        member = repos.get(workspace, repository)
        if not member.anchor:
            _emit(CodeIndexer(workspace).index(embed=not no_embed, root=member.root, repository=member.name,
                                               progress=_progress_reporter() if progress else None))
            return
    root = None
    if if_changed:
        freshness = index_freshness(workspace)
        if not freshness["changed"]:
            _emit({"skipped": True, "reason": "no files changed since the last index" if freshness["indexed"] else "nothing is indexed yet",
                   "files_seen": 0, "files_parsed": 0})
            return
        root = Path(freshness["folder"])
    result = CodeIndexer(workspace).index(embed=not no_embed, root=root, progress=_progress_reporter() if progress else None)
    result["story_mapping"] = refresh_mapping(workspace)
    embeddings = result.get("embeddings") or {}
    if embeddings.get("degraded"):  # never silent: the JSON says so, and so does the terminal
        sys.stderr.write(f"warning: {embeddings.get('reason')}\n")
    _emit(result)


def _progress_reporter():  # type: ignore[no-untyped-def]
    """Progress as JSON lines on stderr, at most about five a second per phase; the start and end of a phase always."""
    import json
    import time

    last: dict[str, float] = {}

    def report(phase: str, done: int, total: int) -> None:
        now = time.monotonic()
        if done not in (0, total) and now - last.get(phase, 0.0) < 0.2:
            return
        last[phase] = now
        sys.stderr.write(json.dumps({"progress": phase, "done": done, "total": total}) + "\n")
        sys.stderr.flush()

    return report


def _code_search(project: str):  # type: ignore[no-untyped-def]
    from dridh.code_reacher.search import CodeSearch

    return CodeSearch(_workspace(project))


@code_app.command("summarize")
def code_summarize_command(
    project: str = PROJECT_OPTION,
    limit: int = typer.Option(200, "--limit", min=1, max=5000, help="At most this many entities in this run (20 per worker call)."),
    model: str | None = typer.Option(None, "--model", help="Model for the Code Summarizer worker (default: as configured for it)."),
    dry_run: bool = typer.Option(False, "--dry-run", help="List the entities that would be summarised; no model is called."),
    progress: bool = typer.Option(False, "--progress", help="Report progress on stderr as JSON lines."),
) -> None:
    """Write one-sentence summaries for indexed code with few doc comments, so search finds it by what it does.

    Opt-in and bounded: it calls the Code Summarizer worker for up to --limit entities that have a body and less than
    40 characters of doc comment, most-referenced first, and skips those already summarised for the same code."""
    from dridh.code_reacher.indexer import require_index
    from dridh.code_reacher.summaries import candidates, summarize

    workspace = _workspace(project)
    if dry_run:
        with StateStore(workspace.state_db, workspace.workspace_id) as store:
            run = require_index(store.read(), workspace.workspace_id)
            rows = candidates(store.read(), workspace.workspace_id, run["id"], limit=limit)
        _emit({"dry_run": True, "candidates": len(rows), "entities": [f"{r['path']}:{r['start_line']} {r['qualified_name']}" for r in rows]})
        return
    _emit(summarize(workspace, limit=limit, model=model, progress=_progress_reporter() if progress else None))


@code_app.command("search")
def code_search_command(
    query: str,
    project: str = PROJECT_OPTION,
    limit: int = typer.Option(10, "--limit", min=1, max=50),
    no_semantic: bool = typer.Option(False, "--no-semantic", help="Full-text only."),
    repository: str = typer.Option(".", "--repository", help="Another listed repository (see `dridh repo list`); default this project."),
) -> None:
    """Find code by name, words in its name or meaning (full-text and, when available, semantic)."""

    _emit(_code_search(project).lookup(query, limit=limit, semantic=not no_semantic, repository=repository))


@code_app.command("symbol")
def code_symbol_command(name: str, project: str = PROJECT_OPTION) -> None:
    """Show a class, function or method by its (qualified) name, with parameters and endpoints."""

    _emit(_code_search(project).symbol(name))


@code_app.command("deps")
def code_deps_command(
    symbol: str,
    project: str = PROJECT_OPTION,
    direction: str = typer.Option("both", "--direction", help="callers, callees or both."),
    depth: int = typer.Option(2, "--depth", min=1, max=5),
) -> None:
    """Who calls a symbol and what it calls. Calls that cannot be matched to one definition are listed as unresolved."""

    if direction not in ("callers", "callees", "both"):
        raise typer.BadParameter("must be callers, callees or both", param_hint="--direction")
    _emit(_code_search(project).dependencies(symbol, direction=direction, depth=depth))


@code_app.command("map")
def code_map_command(project: str = PROJECT_OPTION) -> None:
    """Rebuild the story-to-code mapping from story file ownership and the files each story's passing attempt changed."""

    from dridh.code_reacher.mapping import StoryCodeMapper

    _emit(StoryCodeMapper(_workspace(project)).rebuild())


@code_app.command("for")
def code_for_command(target: str = typer.Argument(..., help="A story (ST-1.1), component (CMP-01), use case (UC-01) or flow (SF-01.1)."),
                     project: str = PROJECT_OPTION) -> None:
    """The indexed code that implements a story, component, use case or flow, with the evidence for each link."""

    from dridh.code_reacher.mapping import StoryCodeMapper

    _emit(StoryCodeMapper(_workspace(project)).code_for(target))


@code_app.command("owners")
def code_owners_command(path: str = typer.Argument(..., help="Project-relative file path."), project: str = PROJECT_OPTION) -> None:
    """Which stories, components, use cases and flows a file's code is mapped to."""

    from dridh.code_reacher.mapping import StoryCodeMapper

    _emit(StoryCodeMapper(_workspace(project)).targets_for(path))


@code_app.command("endpoints")
def code_endpoints_command(query: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """List HTTP endpoints found in the code (FastAPI, Flask, Express, NestJS, Spring)."""

    _emit(_code_search(project).endpoints(query))


def _lifecycle(project: str):  # type: ignore[no-untyped-def]
    from dridh.coordinator.lifecycle import FeatureLifecycle

    return FeatureLifecycle(_workspace(project))


def _only_feature(lifecycle, reference: str | None) -> str:  # type: ignore[no-untyped-def]
    """A feature reference, or the workspace's only feature when none is given."""

    if reference:
        return reference
    features = lifecycle.list_features()
    if len(features) == 1:
        return features[0]["slug"]
    raise typer.BadParameter(
        "name the feature (this workspace has " + ("none yet" if not features else ", ".join(item["slug"] for item in features)) + ")",
        param_hint="FEATURE",
    )


@feature_app.command("create")
def feature_create(
    name: str,
    project: str = PROJECT_OPTION,
    mode: str | None = typer.Option(None, "--mode", help="new or existing; defaults to the workspace mode."),
) -> None:
    """Create a feature at the start of the lifecycle."""

    _emit({"feature": _lifecycle(project).create_feature(name, actor=_operator(), mode=mode)})


@feature_app.command("list")
def feature_list(project: str = PROJECT_OPTION) -> None:
    """List this workspace's features and their stages."""

    _emit({"features": [{k: item[k] for k in ("slug", "name", "mode", "stage", "status")} for item in _lifecycle(project).list_features()]}, "feature-list")


@feature_app.command("check-delivery")
def feature_check_delivery(project: str = PROJECT_OPTION) -> None:
    """Can the feature leave execution? Every approved flow proven by a passing test or explained in the approved ledger."""
    from dridh.coordinator.delivery_check import delivery_readiness

    _emit(delivery_readiness(_workspace(project)))


@feature_app.command("status")
def feature_status(feature: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """Show the stage, what blocks the next step and the next valid actions."""

    lifecycle = _lifecycle(project)
    _emit(lifecycle.status(_only_feature(lifecycle, feature)), "feature-status")


@feature_app.command("sync")
def feature_sync(feature: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """Reopen any review whose approval went stale, then advance as far as the evidence allows."""

    lifecycle = _lifecycle(project)
    _emit(lifecycle.sync(_only_feature(lifecycle, feature), actor=_operator()))


@feature_app.command("advance")
def feature_advance(feature: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """Move one step forward; refused unless the current stage's exit evidence is satisfied."""

    lifecycle = _lifecycle(project)
    _emit(lifecycle.advance(_only_feature(lifecycle, feature), actor=_operator()))


@feature_app.command("reopen")
def feature_reopen(
    to: str = typer.Option(..., "--to", help="An earlier stage, for example IDEATION."),
    reason: str = typer.Option(..., "--reason"),
    feature: str | None = typer.Argument(None),
    project: str = PROJECT_OPTION,
) -> None:
    """Send a feature back to an earlier stage (recorded with the reason)."""

    lifecycle = _lifecycle(project)
    _emit({"feature": lifecycle.reopen(_only_feature(lifecycle, feature), to_stage=to.upper(), reason=reason, actor=_operator())})


@feature_app.command("block")
def feature_block(reason: str = typer.Option(..., "--reason"), feature: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """Mark a feature blocked; it cannot advance until unblocked."""

    lifecycle = _lifecycle(project)
    _emit({"feature": lifecycle.block(_only_feature(lifecycle, feature), reason=reason, actor=_operator())})


@feature_app.command("unblock")
def feature_unblock(reason: str = typer.Option("Unblocked.", "--reason"), feature: str | None = typer.Argument(None), project: str = PROJECT_OPTION) -> None:
    """Clear a block."""

    lifecycle = _lifecycle(project)
    _emit({"feature": lifecycle.unblock(_only_feature(lifecycle, feature), reason=reason, actor=_operator())})


@feature_app.command("bind")
def feature_bind(
    kind: str = typer.Option(..., "--kind", help="ideator, designer or planner."),
    session: str = typer.Option(..., "--session", help="The stage session ID."),
    feature: str | None = typer.Argument(None),
    project: str = PROJECT_OPTION,
) -> None:
    """Bind a stage session to the feature (designer and planner sessions are normally discovered)."""

    if kind not in ("ideator", "designer", "planner"):
        raise typer.BadParameter("must be ideator, designer or planner", param_hint="--kind")
    lifecycle = _lifecycle(project)
    _emit({"feature": lifecycle.bind_session(_only_feature(lifecycle, feature), f"{kind}_session_id", session, actor=_operator())})


@feature_app.command("complete")
def feature_complete(
    reviewer: str = typer.Option(..., "--reviewer", help="Your name, recorded as attribution (not authentication)."),
    feature: str | None = typer.Argument(None),
    project: str = PROJECT_OPTION,
) -> None:
    """Complete a feature in DELIVERY_REVIEW. Human only: needs an interactive terminal and a confirmation."""

    lifecycle = _lifecycle(project)
    reference = _only_feature(lifecycle, feature)
    current = lifecycle.status(reference)["feature"]
    _confirm(f"COMPLETE {current['slug']}", f"Complete feature '{current['name']}' (currently {current['stage']}). This is recorded under your name: {reviewer}.")
    _emit(lifecycle.complete(reference, reviewer=reviewer, human_confirmed=True))


@session_app.command("start")
def session_start(message: str, project: str = PROJECT_OPTION) -> None:
    """Start a new Coordinator session for this project and record it."""

    service = SessionService(_workspace(project), actor=_operator())
    _emit(asyncio.run(service.start(message)))


@session_app.command("resume")
def session_resume(
    session_id: str,
    message: str,
    project: str = PROJECT_OPTION,
    fresh_if_unsafe: bool = typer.Option(False, "--fresh-if-unsafe", help="Start a recorded fresh session when the stored session cannot safely be resumed."),
) -> None:
    """Continue a registered Coordinator session. Refuses unknown or mismatched sessions."""

    service = SessionService(_workspace(project), actor=_operator())
    _emit(asyncio.run(service.resume(session_id, message, fresh_if_unsafe=fresh_if_unsafe)))


contracts_app = typer.Typer(help="Inspect and verify packaged, versioned document contracts.", no_args_is_help=True)
validate_app = typer.Typer(help="Run deterministic validators on canonical documents. Read-only: nothing is written.", no_args_is_help=True)
ledger_app = typer.Typer(help="Record human Ledger decisions. Requires an interactive terminal.", no_args_is_help=True)
app.add_typer(contracts_app, name="contracts")
app.add_typer(validate_app, name="validate")
app.add_typer(ledger_app, name="ledger")


@contracts_app.command("verify")
def contracts_verify(
    version: str = typer.Option(DEFAULT_CONTRACT_VERSION, "--version", help="Versioned standards/template bundle to verify."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable contract metadata."),
) -> None:
    """Verify packaged standard and template hashes against their manifest."""

    try:
        bundle = load_contract_bundle(version)
    except ContractBundleError as exc:
        payload = {"ok": False, "error": str(exc), "version": version}
        if json_output:
            typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        else:
            typer.echo(f"FAIL  contract bundle {version}: {exc}")
        raise typer.Exit(code=1) from exc
    payload = {
        "standards_version": bundle.version,
        "template_version": bundle.version,
        "standards_sha256": bundle.standards_sha256,
        "template_sha256": bundle.template_sha256,
        "files": {key: value.get("file") for key, value in bundle.manifest.items() if isinstance(value, dict)},
    }
    if json_output:
        typer.echo(json.dumps({"ok": True, "contracts": payload}, indent=2, sort_keys=True))
    else:
        typer.echo(f"VERIFIED  document contracts {bundle.version}")
        typer.echo(f"  TABLE-STANDARDS.md  sha256:{bundle.standards_sha256}")
        typer.echo(f"  Tech-Design-Template.md  sha256:{bundle.template_sha256}")


@contracts_app.command("show")
def contracts_show(
    version: str = typer.Option(DEFAULT_CONTRACT_VERSION, "--version", help="Versioned standards/template bundle to display."),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable contract metadata."),
) -> None:
    """Show verified versions, provenance and hashes for the packaged contract bundle."""

    try:
        bundle = load_contract_bundle(version)
    except ContractBundleError as exc:
        payload = {"ok": False, "error": str(exc), "version": version}
        if json_output:
            typer.echo(json.dumps(payload, indent=2, sort_keys=True))
        else:
            typer.echo(f"FAIL  contract bundle {version}: {exc}")
        raise typer.Exit(code=1) from exc
    payload = {
        "manifest": bundle.manifest,
        "standards_version": bundle.version,
        "template_version": bundle.version,
        "standards_sha256": bundle.standards_sha256,
        "template_sha256": bundle.template_sha256,
    }
    if json_output:
        typer.echo(json.dumps({"ok": True, "contracts": payload}, indent=2, sort_keys=True))
    else:
        typer.echo(f"TABLE-STANDARDS.md {bundle.version}  sha256:{bundle.standards_sha256}")
        typer.echo(f"Tech-Design-Template.md {bundle.version}  sha256:{bundle.template_sha256}")

EXIT_PASS = 0
EXIT_FAIL = 1
EXIT_USAGE = 2
JSON_OPTION = typer.Option(False, "--json", help="Emit machine-readable findings as JSON.")
PATH_ARGUMENT = typer.Argument(..., help="Canonical document to validate.")
PATHS_ARGUMENT = typer.Argument(..., help="One or more canonical documents.")


def _finish_validation(
    command: str,
    paths: list[Path],
    result: ValidationResult,
    *,
    json_output: bool,
    status: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Print findings and exit: 0 PASS, 1 FAIL, 2 BLOCKED or usage error. Stable across commands."""

    resolved = status or ("PASS" if result.ok else "FAIL")
    exit_code = {"PASS": EXIT_PASS, "FAIL": EXIT_FAIL}.get(resolved, EXIT_USAGE)
    if json_output:
        document: dict[str, Any] = {
            "schema": "dridh.validation/1",
            "command": f"validate {command}",
            "paths": [str(p) for p in paths],
            "status": resolved,
            "ok": resolved == "PASS",
            "findings": [finding.to_dict() for finding in result.findings],
        }
        if details:
            document["details"] = details
        typer.echo(json.dumps(document, indent=2, sort_keys=True, default=str))
    else:
        typer.echo(f"{resolved}  dridh validate {command}  {', '.join(str(p) for p in paths)}")
        for finding in result.findings:
            typer.echo(f"  {finding.severity}  {finding.render()}")
            if finding.expected is not None:
                typer.echo(f"      expected: {finding.expected}")
            if finding.actual is not None:
                typer.echo(f"      actual:   {finding.actual}")
            if finding.repair_hint:
                typer.echo(f"      hint:     {finding.repair_hint}")
        if details and "sanitization" in details:
            typer.echo(f"  sanitisation: {len(details['sanitization'])} transformation(s) applied in memory; the file was not modified")
    raise typer.Exit(code=exit_code)


def _read_input(command: str, path: str, json_output: bool) -> str:
    target = Path(path)
    if not target.is_file():
        _finish_validation(
            command,
            [target],
            ValidationResult([Finding("FILE_NOT_FOUND", f"File not found: {target}", file=str(target))]),
            json_output=json_output,
            status="USAGE_ERROR",
        )
    return target.read_text(encoding="utf-8")


def _ledger_decisions_for(project: str) -> dict[str, LedgerDecision] | None:
    """Persisted decisions for the workspace, or None when no workspace state exists."""

    try:
        workspace = _workspace(project)
    except DridhError:
        return None
    if not workspace.state_db.exists():
        return None
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        return dict(load_ledger_decisions(store.connection))


def _single(command: str, path: str, validator: Any, json_output: bool) -> None:
    content = _read_input(command, path, json_output)
    result = validator(content, file=Path(path).name)
    _finish_validation(command, [Path(path)], result, json_output=json_output)


@validate_app.command("use-cases")
def validate_use_cases_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate 001-USE-CASES.md: Tables 1A, 1, 1B and UC sections."""

    _single("use-cases", path, validate_use_cases, json_output)


@validate_app.command("tdd")
def validate_tdd_command(
    path: str = PATH_ARGUMENT,
    sanitize: bool = typer.Option(False, "--sanitize", help="Validate the sanitised text (comments and aside callouts removed). The file is never modified."),
    json_output: bool = JSON_OPTION,
) -> None:
    """Validate a Technical Design Document against the Tech-Design-Template of its Standards Version."""

    content = _read_input("tdd", path, json_output)
    details: dict[str, Any] | None = None
    if sanitize:
        content, actions = sanitize_tdd(content)
        details = {"sanitization": actions}
    result = validate_tdd(content, file=Path(path).name)
    _finish_validation("tdd", [Path(path)], result, json_output=json_output, details=details)


@validate_app.command("central-plan")
def validate_central_plan_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate CENTRAL-PLAN-INDEX.md: Tables 2, 9 and 10 and the story graph."""

    _single("central-plan", path, validate_central_plan, json_output)


@validate_app.command("component-master")
def validate_component_master_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate COMPONENT-MASTER.md: Tables 4 and 5 and CDD definitions."""

    _single("component-master", path, validate_component_master, json_output)


@validate_app.command("phase-files")
def validate_phase_files_command(paths: list[str] = PATHS_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate phase files: every story heading needs a ten-row Table 3 story card."""

    findings: list[Finding] = []
    for path in paths:
        content = _read_input("phase-files", path, json_output)
        findings += validate_phase_file(content, file=Path(path).name).findings
    _finish_validation("phase-files", [Path(p) for p in paths], ValidationResult(findings), json_output=json_output)


@validate_app.command("coordinator")
def validate_coordinator_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate COORDINATOR.md: Tables 6, 7, 8 and 12."""

    _single("coordinator", path, validate_coordinator, json_output)


@validate_app.command("qa-log")
def validate_qa_log_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate a Q&A log (Table 11)."""

    _single("qa-log", path, validate_qa_log, json_output)


@validate_app.command("ledger")
def validate_ledger_command(
    path: str = PATH_ARGUMENT,
    project: str = PROJECT_OPTION,
    json_output: bool = JSON_OPTION,
) -> None:
    """Validate LEDGER.md (Table 14). Deviations pass only with a persisted human approval for the current entry."""

    content = _read_input("ledger", path, json_output)
    result = validate_ledger(content, file=Path(path).name, decisions=_ledger_decisions_for(project))
    _finish_validation("ledger", [Path(path)], result, json_output=json_output)


@validate_app.command("test-plan")
def validate_test_plan_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate TEST-PLAN.md (Table 15)."""

    _single("test-plan", path, validate_test_plan, json_output)


@validate_app.command("story-dag")
def validate_story_dag_command(path: str = PATH_ARGUMENT, json_output: bool = JSON_OPTION) -> None:
    """Validate only the story dependency graph in Table 2: unknown edges, cycles, order and Unlocks."""

    _single("story-dag", path, validate_story_graph, json_output)


@validate_app.command("cross-refs")
def validate_cross_refs_command(
    paths: list[str] = PATHS_ARGUMENT,
    project: str = PROJECT_OPTION,
    json_output: bool = JSON_OPTION,
) -> None:
    """Resolve references across documents. Each reference is checked against its owning document."""

    documents: dict[str, str] = {}
    for path in paths:
        name = Path(path).name
        if name in documents:
            _finish_validation(
                "cross-refs",
                [Path(p) for p in paths],
                ValidationResult([Finding("DUPLICATE_DOCUMENT", f"Two inputs share the name {name}", file=path)]),
                json_output=json_output,
                status="USAGE_ERROR",
            )
        documents[name] = _read_input("cross-refs", path, json_output)
    result = validate_document_collection(documents, ledger_decisions=_ledger_decisions_for(project))
    _finish_validation("cross-refs", [Path(p) for p in paths], result, json_output=json_output)


def _document_key(project: str, path: str) -> tuple[Path, str]:
    """Document identity: the POSIX path relative to the project root. Must not escape it."""

    root = _project(project)
    target = Path(path).expanduser().resolve()
    try:
        key = target.relative_to(root).as_posix()
    except ValueError:
        raise DridhError(
            ErrorCode.VALIDATION_FAILED,
            f"{target} is outside the project root {root}",
            recovery="Place the document inside the project that holds its workspace.",
        ) from None
    return root, key


def _open_state(project: str) -> tuple[Any, StateStore]:
    """Open the workspace state. A missing workspace or one from another Dridh version is a BLOCKED prerequisite."""

    workspace = _workspace(project)
    if not workspace.state_db.exists():
        raise DridhError(ErrorCode.WORKSPACE_NOT_FOUND, "The workspace has no state database", recovery="Run `dridh init` in the project.")
    return workspace, StateStore(workspace.state_db, workspace.workspace_id)


@validate_app.command("document-sync")
def validate_document_sync_command(
    path: str = PATH_ARGUMENT,
    project: str = PROJECT_OPTION,
    require_validation: bool = typer.Option(False, "--require-validation", help="Treat a missing or stale validation as an error instead of a warning."),
    json_output: bool = JSON_OPTION,
) -> None:
    """Compare a Markdown file with its persisted revision history. Read-only: nothing is written.

    PASS: the file matches the current persisted revision and the history is intact.
    FAIL: an inconsistency was found (changed file, corrupt record, missing record, stale standards).
    BLOCKED: a prerequisite genuinely does not exist (no workspace, or one created by another Dridh version).
    """

    target = Path(path)
    root, key = _document_key(project, path)
    try:
        workspace, store = _open_state(project)
        store.open()
    except DridhError as exc:
        if exc.code in (ErrorCode.WORKSPACE_NOT_FOUND, ErrorCode.SCHEMA_UNSUPPORTED):
            finding = Finding(
                f"PREREQUISITE_{exc.code.value}",
                exc.message,
                file=key,
                repair_hint=exc.recovery,
            )
            _finish_validation("document-sync", [target], ValidationResult([finding]), json_output=json_output, status="BLOCKED")
        if exc.code is ErrorCode.STATE_CORRUPT:
            finding = Finding("STATE_DATABASE_CORRUPT", exc.message, severity="ERROR", file=key, repair_hint=exc.recovery)
            _finish_validation("document-sync", [target], ValidationResult([finding]), json_output=json_output)
        raise
    source = target.read_text(encoding="utf-8") if target.is_file() else None
    try:
        repository = DocumentRepository(store.connection, workspace.workspace_id)
        findings = repository.synchronization_findings(
            relative_path=key,
            source_text=source,
            expected_standards_version=STANDARDS_VERSION,
            require_validation=require_validation,
        )
    finally:
        store.close()
    _finish_validation("document-sync", [target], ValidationResult(findings), json_output=json_output)


documents_app = typer.Typer(help="Persist canonical documents as immutable revisions in the workspace state.", no_args_is_help=True)
app.add_typer(documents_app, name="documents")


@documents_app.command("record")
def documents_record(
    path: str = PATH_ARGUMENT,
    project: str = PROJECT_OPTION,
    validate: bool = typer.Option(False, "--validate", help="Also persist a validation result for the recorded revision."),
) -> None:
    """Record the file as a new revision if its content changed. Identical content is a no-op."""

    target = Path(path)
    if not target.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"File not found: {target}")
    _, key = _document_key(project, path)
    content = target.read_text(encoding="utf-8")
    kind = classify_document(target.name, content)
    if kind is None:
        raise DridhError(
            ErrorCode.VALIDATION_FAILED,
            f"{target.name} is not a supported Dridh document type",
            recovery="Use a canonical filename or table schema. Unknown documents are not persisted.",
        )
    workspace, store = _open_state(project)
    standards = _standards_of(content)
    validator_version = f"dridh-{dridh.__version__}/standards-{STANDARDS_VERSION}"
    with store:
        with store.transaction() as connection:
            repository = DocumentRepository(connection, workspace.workspace_id)
            revision, created = repository.record_revision(
                relative_path=key,
                document_type=kind,
                content=content,
                standards_version=standards,
                source_path=str(target),
            )
            outcome: dict[str, Any] = {
                "ok": True,
                "document": key,
                "document_type": kind,
                "revision_number": revision.revision_number,
                "revision_id": revision.id,
                "content_sha256": revision.content_sha256,
                "created": created,
            }
            if validate:
                decisions = load_ledger_decisions(connection) if kind == "ledger" else None
                result = validate_document(target.name, content, ledger_decisions=decisions)
                validation_id = repository.record_validation(
                    revision_id=revision.id,
                    validator="validate_document",
                    validator_version=validator_version,
                    result=result,
                )
                outcome["validation"] = {
                    "id": validation_id,
                    "ok": result.ok,
                    "errors": sum(1 for f in result.findings if f.severity == "ERROR"),
                    "warnings": sum(1 for f in result.findings if f.severity == "WARNING"),
                }
    _emit(outcome)


@documents_app.command("tree")
def documents_tree(project: str = PROJECT_OPTION) -> None:
    """Every document Dridh wrote, as a tree per feature folder, with each document's status. Read-only."""
    from dridh.ui.documents import document_tree, render_tree

    data = document_tree(_workspace(project))
    typer.echo(to_json(data) if wants_json() else render_tree(data))


@documents_app.command("show")
def documents_show(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Show a document's persisted metadata, revision history and latest validations. Read-only."""

    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        repository = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = repository.document_metadata(key)
        if metadata is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} is not recorded in this workspace", recovery=f"Record it: dridh documents record {path}")
        current = repository.current_revision(key)
        _emit(
            {
                "document": key,
                "metadata": metadata,
                "current_revision": None if current is None else current.revision_number,
                "revisions": [
                    {"revision_number": r.revision_number, "content_sha256": r.content_sha256, "created_at": r.created_at, "line_count": r.line_count}
                    for r in repository.revisions(key)
                ],
                "validations": [
                    {"revision_number": v.revision_number, "validator": v.validator, "status": v.status, "error_count": v.error_count, "warning_count": v.warning_count, "validated_at": v.validated_at}
                    for v in repository.document_validations(key)
                ],
            }
        )


usecases_app = typer.Typer(help="Import and reconcile actors, use cases and flows from an approved use-case document.", no_args_is_help=True)
app.add_typer(usecases_app, name="usecases")


@usecases_app.command("import")
def usecases_import(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Replace the use-case rows with this document's content. Refused unless the document validates."""

    target = Path(path)
    if not target.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"File not found: {target}")
    _, key = _document_key(project, path)
    content = target.read_text(encoding="utf-8")
    if classify_document(target.name, content) != "use_cases":
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{target.name} is not a use-case document", recovery="Only 001-USE-CASES.md-style documents are imported.")
    model = validated_model(content, target.name)
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            documents = DocumentRepository(connection, workspace.workspace_id)
            revision, created = documents.record_revision(
                relative_path=key,
                document_type="use_cases",
                content=content,
                standards_version=_standards_of(content),
                source_path=str(target),
            )
            document_id = str(documents.document_metadata(key)["id"])  # type: ignore[index]
            repository = UseCaseRepository(connection, workspace.workspace_id)
            changed = not repository.projection_is_current(document_id=document_id, revision_id=revision.id, model=model)
            if changed:
                counts = repository.replace_projection(document_id=document_id, revision_id=revision.id, model=model)
            else:
                counts = {"actors": len(model.actors), "use_cases": len(model.use_cases), "flows": len(model.flows)}
    _emit(
        {
            "ok": True,
            "document": key,
            "revision_number": revision.revision_number,
            "revision_id": revision.id,
            "revision_created": created,
            "projection_changed": changed,
            "counts": counts,
        }
    )


@usecases_app.command("tree")
def usecases_tree(feature: str | None = typer.Option(None, "--feature"), project: str = PROJECT_OPTION) -> None:
    """The feature's use cases as journeys: each success path, and the branches that leave it at each step."""
    from dridh.ui.journeys import feature_journeys, render

    data = feature_journeys(_workspace(project), feature)
    typer.echo(to_json(data) if wants_json() else render(data))


@usecases_app.command("show")
def usecases_show(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Show the stored actors, use cases and flows for a document. Read-only."""

    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(key)
        if metadata is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} is not recorded in this workspace", recovery=f"Import it: dridh usecases import {path}")
        model = UseCaseRepository(store.connection, workspace.workspace_id).stored_model(str(metadata["id"]))
    _emit({"document": key, "actors": [asdict(a) for a in model.actors], "use_cases": [asdict(u) for u in model.use_cases], "flows": [asdict(f) for f in model.flows]})


@usecases_app.command("verify")
def usecases_verify(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION, json_output: bool = JSON_OPTION) -> None:
    """Database reconciliation only: compares the stored use-case rows with the stored revision text.

    This command does not read the Markdown file. To check whether the file has changed since its
    last recorded revision, use `dridh validate document-sync`. Read-only; exit 1 on mismatch.
    """

    target = Path(path)
    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(key)
        current = documents.current_revision(key)
        if metadata is None or current is None:
            findings = [Finding("PROJECTION_MISSING", "The document is not recorded in this workspace", file=key, repair_hint=f"Record and import it: dridh usecases import {path}")]
        else:
            current_content = documents.stored_content(current.id)
            findings = UseCaseRepository(store.connection, workspace.workspace_id).projection_findings(
                relative_path=key,
                document_id=str(metadata["id"]),
                current_revision_id=current.id,
                current_content=current_content,
            )
    _finish_validation(
        "usecases verify",
        [target],
        ValidationResult(findings),
        json_output=json_output,
        details={"compares": "stored use-case rows with the stored revision text", "reads_source_file": False},
    )


design_app = typer.Typer(help="Import and reconcile components, design decisions, traceability and API/event references.", no_args_is_help=True)
app.add_typer(design_app, name="design")


def _design_kind(target: Path, content: str) -> str:
    kind = classify_document(target.name, content)
    if kind == "tdd":
        return "TDD"
    if kind == "component_master":
        return "COMPONENT_MASTER"
    raise DridhError(ErrorCode.VALIDATION_FAILED, f"{target.name} is not a TDD or component master", recovery="Import a feature TDD or a component master.")


@design_app.command("import")
def design_import(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Replace the design rows of a TDD or component master. Refused unless the document validates.

    A TDD needs its use-case document imported first (Table 13 traceability). A component master needs
    the TDD that defines its component. An unchanged revision and identical rows write nothing.
    """

    target = Path(path)
    if not target.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"File not found: {target}")
    _, key = _document_key(project, path)
    content = target.read_text(encoding="utf-8")
    kind = _design_kind(target, content)
    model = validated_tdd_model(content, target.name) if kind == "TDD" else validated_master_model(content, target.name)
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            documents = DocumentRepository(connection, workspace.workspace_id)
            revision, created = documents.record_revision(
                relative_path=key,
                document_type="tdd" if kind == "TDD" else "component_master",
                content=content,
                standards_version=_standards_of(content),
                source_path=str(target),
            )
            document_id = str(documents.document_metadata(key)["id"])  # type: ignore[index]
            repository = DesignRepository(connection, workspace.workspace_id)
            changed = not repository.is_current(document_id=document_id, revision_id=revision.id, kind=kind, model=model)
            if changed:
                counts = repository.replace_tdd(document_id=document_id, revision_id=revision.id, model=model) if kind == "TDD" else repository.replace_component_master(document_id=document_id, revision_id=revision.id, model=model)  # type: ignore[arg-type]
            else:
                counts = {"unchanged": True}
    _emit({"ok": True, "document": key, "document_kind": kind, "revision_number": revision.revision_number, "revision_created": created, "projection_changed": changed, "counts": counts})


@design_app.command("show")
def design_show(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Show the stored components, decisions, mappings and API/event references. Read-only."""

    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(key)
        if metadata is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} is not recorded in this workspace", recovery=f"Import it: dridh design import {path}")
        repository = DesignRepository(store.connection, workspace.workspace_id)
        marker = repository.import_marker(str(metadata["id"]))
        if marker is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} has not been imported into the design domain", recovery=f"Import it: dridh design import {path}")
        if marker["document_kind"] == "TDD":
            model = repository.stored_tdd(str(metadata["id"]))
            body: dict[str, object] = {"components": [asdict(c) for c in model.components], "decisions": [asdict(d) for d in model.decisions], "mappings": [asdict(m) for m in model.mappings], "api_events": [asdict(a) for a in model.api_events]}
        else:
            master = repository.stored_master(str(metadata["id"]))
            body = {"component_id": master.component_id, "decisions": [asdict(d) for d in master.decisions]}
    _emit({"document": key, "document_kind": marker["document_kind"], **body})


@design_app.command("verify")
def design_verify(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION, json_output: bool = JSON_OPTION) -> None:
    """Database reconciliation only: compares stored design rows with the stored revision text. Read-only."""

    target = Path(path)
    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(key)
        current = documents.current_revision(key)
        if metadata is None or current is None:
            findings = [Finding("DESIGN_NEVER_IMPORTED", "The document is not recorded in this workspace", file=key, repair_hint=f"Import it: dridh design import {path}")]
        else:
            marker = DesignRepository(store.connection, workspace.workspace_id).import_marker(str(metadata["id"]))
            kind = marker["document_kind"] if marker is not None else ("TDD" if metadata["document_type"] == "tdd" else "COMPONENT_MASTER")
            findings = DesignRepository(store.connection, workspace.workspace_id).findings(
                relative_path=key,
                document_id=str(metadata["id"]),
                kind=kind,
                current_revision_id=current.id,
                current_content=documents.stored_content(current.id),
            )
    _finish_validation(
        "design verify",
        [target],
        ValidationResult(findings),
        json_output=json_output,
        details={"compares": "stored design rows with the stored revision text", "reads_source_file": False},
    )


planning_app = typer.Typer(help="Import and reconcile stories, dependencies, phases, milestones, risks, test phases and evidence.", no_args_is_help=True)
app.add_typer(planning_app, name="planning")
_KIND_OF_PLANNING = {"central_plan": "CENTRAL_PLAN", "phase_file": "PHASE_FILE", "test_plan": "TEST_PLAN"}


@planning_app.command("import")
def planning_import(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Import a central plan, phase file or test plan. Refused unless it validates; unchanged revisions write nothing."""

    target = Path(path)
    if not target.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"File not found: {target}")
    _, key = _document_key(project, path)
    content = target.read_text(encoding="utf-8")
    kind = classify_document(target.name, content)
    if kind not in _KIND_OF_PLANNING:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{target.name} is not a central plan, phase file or test plan", recovery="Import a canonical planning document.")
    planning_kind = _KIND_OF_PLANNING[kind]
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            documents = DocumentRepository(connection, workspace.workspace_id)
            revision, created = documents.record_revision(relative_path=key, document_type=kind, content=content, standards_version=_standards_of(content), source_path=str(target))
            document_id = str(documents.document_metadata(key)["id"])  # type: ignore[index]
            repository = PlanningRepository(connection, workspace.workspace_id)
            marker = repository.import_marker(document_id)
            changed = marker is None or marker["source_revision_id"] != revision.id
            if not changed:
                counts: dict[str, object] = {"unchanged": True}
            elif planning_kind == "CENTRAL_PLAN":
                counts = repository.import_central(document_id=document_id, revision_id=revision.id, model=validated_central(content, target.name))
            elif planning_kind == "PHASE_FILE":
                counts = repository.import_phase(document_id=document_id, revision_id=revision.id, model=validated_phase(content, target.name))
            else:
                counts = repository.import_test_plan(document_id=document_id, revision_id=revision.id, model=validated_test_plan(content, target.name))
    _emit({"ok": True, "document": key, "document_kind": planning_kind, "revision_number": revision.revision_number, "revision_created": created, "projection_changed": changed, "counts": counts})


@planning_app.command("verify")
def planning_verify(path: str = PATH_ARGUMENT, project: str = PROJECT_OPTION, json_output: bool = JSON_OPTION) -> None:
    """Database reconciliation only: compares stored planning rows with the stored revision text. Read-only."""

    target = Path(path)
    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        documents = DocumentRepository(store.connection, workspace.workspace_id)
        metadata = documents.document_metadata(key)
        current = documents.current_revision(key)
        if metadata is None or current is None:
            findings = [Finding("PLANNING_NEVER_IMPORTED", "The document is not recorded in this workspace", file=key, repair_hint=f"Import it: dridh planning import {path}")]
        else:
            repository = PlanningRepository(store.connection, workspace.workspace_id)
            marker = repository.import_marker(str(metadata["id"]))
            kind = marker["document_kind"] if marker is not None else _KIND_OF_PLANNING.get(str(metadata["document_type"]), "CENTRAL_PLAN")
            findings = repository.findings(relative_path=key, document_id=str(metadata["id"]), kind=kind, current_revision_id=current.id, current_content=documents.stored_content(current.id))
    _finish_validation("planning verify", [target], ValidationResult(findings), json_output=json_output, details={"compares": "stored planning rows with the stored revision text", "reads_source_file": False})


@planning_app.command("stories")
def planning_stories(story_id: str | None = typer.Option(None, "--story", help="Show one story."), project: str = PROJECT_OPTION) -> None:
    """Stories in deterministic execution order, with derived unlocks, parallel partners and ready/blocked state. Read-only."""

    workspace, store = _open_state(project)
    with store:
        repository = PlanningRepository(store.connection, workspace.workspace_id)
        views = repository.graph()
        order = repository.topological_order()
        selected = [story_id] if story_id else order
        if story_id and story_id not in views:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{story_id} is not a story in this workspace")
        _emit({"order": order, "stories": [asdict(views[sid]) for sid in selected]})


@planning_app.command("graph")
def planning_graph(project: str = PROJECT_OPTION) -> None:
    """Verify the dependency graph: acyclic, deterministic order, ready and blocked stories. Read-only."""

    workspace, store = _open_state(project)
    with store:
        repository = PlanningRepository(store.connection, workspace.workspace_id)
        order = repository.topological_order()
        views = repository.graph()
    _emit({"acyclic": True, "order": order, "ready": [s for s in order if views[s].state == "READY"], "blocked": [s for s in order if views[s].state == "BLOCKED"]})


@planning_app.command("milestones")
def planning_milestones(project: str = PROJECT_OPTION) -> None:
    """Milestones with their status and linked stories. Read-only."""

    workspace, store = _open_state(project)
    with store:
        rows = store.connection.execute(
            "SELECT milestone_id, title, status, target_date FROM milestone WHERE workspace_id = ? ORDER BY position", (workspace.workspace_id,)
        ).fetchall()
        items = []
        for row in rows:
            linked = [r[0] for r in store.connection.execute(
                "SELECT story_id FROM milestone_story WHERE workspace_id = ? AND milestone_id = ? ORDER BY story_id", (workspace.workspace_id, row["milestone_id"])
            )]
            items.append({"milestone_id": row["milestone_id"], "title": row["title"], "status": row["status"], "target_date": row["target_date"], "stories": linked})
    _emit({"milestones": items})


@planning_app.command("milestone-link")
def planning_milestone_link(milestone_id: str, story_id: str, project: str = PROJECT_OPTION) -> None:
    """Associate a story with a milestone."""

    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            PlanningRepository(connection, workspace.workspace_id).link_milestone(milestone_id, story_id)
    _emit({"ok": True, "milestone_id": milestone_id, "story_id": story_id})


@planning_app.command("group-create")
def planning_group_create(name: str, stories: str = typer.Option(..., "--stories", help="Comma-separated story IDs, mutually independent."), project: str = PROJECT_OPTION) -> None:
    """Create a parallel group. Stories must be mutually independent in the dependency graph."""

    members = [s.strip() for s in stories.split(",") if s.strip()]
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            group_id = PlanningRepository(connection, workspace.workspace_id).create_parallel_group(name, members)
    _emit({"ok": True, "group": name, "group_id": group_id, "stories": members})


@planning_app.command("evidence-record")
def planning_evidence_record(
    story_id: str,
    test_phase_id: str,
    status: str = typer.Option(..., "--status", help="NOT_STARTED, IN_PROGRESS, PASSED, FAILED, BLOCKED or NOT_APPLICABLE."),
    reference: str = typer.Option(..., "--ref", help="Evidence reference: a report path, CI run URL or log location."),
    project: str = PROJECT_OPTION,
) -> None:
    """Append a test evidence record for a story and test phase. Evidence is append-only."""

    workspace, store = _open_state(project)
    with store:
        with store.transaction() as connection:
            evidence_id = PlanningRepository(connection, workspace.workspace_id).record_evidence(
                story_id=story_id, test_phase_id=test_phase_id, status=status, reference=reference, recorded_by=_operator()
            )
    _emit({"ok": True, "evidence_id": evidence_id, "story_id": story_id, "test_phase_id": test_phase_id, "status": status})


@planning_app.command("evidence-list")
def planning_evidence_list(story_id: str | None = typer.Option(None, "--story"), project: str = PROJECT_OPTION) -> None:
    """List recorded test evidence, optionally for one story. Read-only."""

    workspace, store = _open_state(project)
    with store:
        sql = "SELECT story_id, test_phase_id, evidence_status, evidence_ref, recorded_by, recorded_at FROM story_test_evidence WHERE workspace_id = ?"
        params: tuple = (workspace.workspace_id,)
        if story_id:
            sql += " AND story_id = ?"
            params += (story_id,)
        rows = [dict(r) for r in store.connection.execute(sql + " ORDER BY recorded_at, story_id", params).fetchall()]
    _emit({"evidence": rows})


def _standards_of(content: str) -> str:
    match = re.search(r"\*\*Standards Version:\*\*\s*(\S+)", content)
    return match.group(1) if match else STANDARDS_VERSION


def _ledger_decide(ledger_id: str, decision: str, reviewer: str, reason: str, ledger_file: str, project: str) -> None:
    if not LDG_ID.fullmatch(ledger_id):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{ledger_id} is not a ledger ID", recovery="Use the form LDG-NN.")
    if not reviewer.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "--reviewer is required", recovery="Name the human reviewer.")
    if decision == "reject" and not reason.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "--reason is required to reject", recovery="Explain the rejection.")

    from dridh.ledger.drafts import ledger_file as default_ledger_file

    target = Path(ledger_file) if ledger_file else default_ledger_file(_workspace(project))
    if not target.is_file():
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Ledger file not found: {target}")
    content = target.read_text(encoding="utf-8")
    row = next((r for t in parse_tables(content) if t.header == H_LEDGER for r in t.rows if plain(r.cells[0]) == ledger_id), None)
    if row is not None and decision == "approve" and plain(row.cells[7]) in NO_APPROVER:
        # A draft Dridh wrote has no approver yet: the approving human's name goes into the entry before it is hashed.
        lines = content.split("\n")
        index = next(i for i, line in enumerate(lines) if line.startswith("|") and plain(line.strip("|").split("|")[0]) == ledger_id)
        cells = [cell.strip() for cell in lines[index].strip().strip("|").split("|")]
        cells[7] = reviewer.strip().replace("|", "/")
        proposed = "\n".join([*lines[:index], "| " + " | ".join(cells) + " |", *lines[index + 1:]])
    else:
        proposed = None
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{ledger_id} is not in the Table 14 ledger", recovery="Check the ledger ID.")
    status = plain(row.cells[2])
    if status not in LEDGER_APPROVAL_REQUIRED:
        raise DridhError(
            ErrorCode.VALIDATION_FAILED,
            f"{ledger_id} is {status}; only DEVIATED, NOT_DONE and WONT_DO entries need a human decision",
        )
    if proposed is not None:
        content = proposed
    entry_sha = ledger_entry_revision(content, ledger_id)
    document_sha = content_revision(content)

    _confirm(
        f"{decision.upper()} {ledger_id}",
        f"{decision.capitalize()} ledger entry {ledger_id} ({status}) for reviewer {reviewer}.\n"
        f"Entry SHA-256: {entry_sha}\nDocument SHA-256: {document_sha}",
    )
    workspace = _workspace(project)
    if proposed is not None:
        target.write_text(content, encoding="utf-8")
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        with store.transaction() as connection:
            if decision == "approve":
                from dridh.approvals.human_approval import record_human_decision

                record_human_decision(connection, workspace.workspace_id, decision_type="EXCEPTION_APPROVAL", reviewer=reviewer,
                                      subject_kind="LEDGER_ENTRY", subject_id=ledger_id, content_sha256=entry_sha or None,
                                      reason=reason.strip() or "Approved the ledger entry.")
            seq = record_ledger_decision(
                connection,
                ledger_id=ledger_id,
                decision=decision,
                reviewer=reviewer.strip(),
                reason=reason.strip(),
                entry_sha256=entry_sha or "",
                document_sha256=document_sha,
                actor=_operator(),
            )
    _emit(
        {
            "ok": True,
            "ledger_id": ledger_id,
            "decision": decision,
            "reviewer": reviewer.strip(),
            "entry_sha256": entry_sha,
            "document_sha256": document_sha,
            "audit_seq": seq,
        }
    )
    try:  # keep the queryable rows current; an import problem is reported by `dridh ledger reconcile`, never hidden
        from dridh.ledger.service import LedgerService

        LedgerService(workspace).import_ledger(str(target))
    except DridhError:
        pass


_REVIEWER_HELP = "Human reviewer name. This is attribution metadata, not authentication."
_LEDGER_FILE_HELP = "Path to the ledger (default: the current feature's 007-LEDGER.md, or .opencode/dridh/documents/LEDGER.md for an older feature)."


@ledger_app.command("approve")
def ledger_approve(
    ledger_id: str,
    reviewer: str = typer.Option(..., "--reviewer", help=_REVIEWER_HELP),
    ledger_file: str = typer.Option("", "--ledger-file", help=_LEDGER_FILE_HELP),
    project: str = PROJECT_OPTION,
) -> None:
    """Approve a deviation. Requires an interactive terminal and a confirmation."""

    _ledger_decide(ledger_id, "approve", reviewer, "", ledger_file, project)


@ledger_app.command("reject")
def ledger_reject(
    ledger_id: str,
    reviewer: str = typer.Option(..., "--reviewer", help=_REVIEWER_HELP),
    reason: str = typer.Option(..., "--reason", help="Why the deviation is rejected."),
    ledger_file: str = typer.Option("", "--ledger-file", help=_LEDGER_FILE_HELP),
    project: str = PROJECT_OPTION,
) -> None:
    """Reject a deviation. Requires an interactive terminal and a confirmation."""

    _ledger_decide(ledger_id, "reject", reviewer, reason, ledger_file, project)


@ledger_app.command("draft")
def ledger_draft(
    story: str = typer.Option(..., "--story", help="A BLOCKED story whose flows will not be built."),
    reason: str = typer.Option(..., "--reason", help="Why its flows are not being built."),
    project: str = PROJECT_OPTION,
) -> None:
    """Record every flow of a BLOCKED story as NOT_DONE (drafts awaiting approval). Writes LEDGER.md; approves nothing."""
    from dridh.ledger.drafts import add_drafts
    from dridh.ledger.flows import story_flows

    workspace = _workspace(project)
    if not reason.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "--reason is required", recovery="Say why the story's flows are not being built.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        connection = store.read()
        row = connection.execute("SELECT status FROM story WHERE workspace_id=? AND story_id=?", (workspace.workspace_id, story)).fetchone()
        flows = story_flows(connection, workspace.workspace_id).get(story, [])
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{story} is not a planned story.")
    if row["status"] != "BLOCKED":
        raise DridhError(ErrorCode.INVALID_TRANSITION, f"{story} is {row['status']}; only a BLOCKED story's flows can be recorded as not done.",
                         recovery="A story that completes reports its own flows; rework or block it first.")
    _emit(add_drafts(workspace, [{"flow": flow, "status": "NOT_DONE", "story": story, "actual": "Not built: the story is blocked.",
                                  "reason": reason.strip(), "source": "a human (`dridh ledger draft`)"} for flow in flows]))


@ledger_app.command("import")
def ledger_import(
    path: str = PATH_ARGUMENT,
    project: str = PROJECT_OPTION,
) -> None:
    """Import LEDGER.md as queryable rows. Missing human approvals are reported, not hidden; nothing is approved."""
    from dridh.ledger.service import LedgerService

    _emit(LedgerService(_workspace(project)).import_ledger(path))


@ledger_app.command("reconcile")
def ledger_reconcile(
    path: str = PATH_ARGUMENT,
    repair: bool = typer.Option(False, "--repair", help="Re-import the rows from the file when they drifted. Never edits Markdown or records approvals."),
    project: str = PROJECT_OPTION,
) -> None:
    """Compare the ledger file, its rows and the plan: drift, tampering, unknown references, uncovered scope, missing approvals."""
    from dridh.ledger.service import LedgerService

    report = LedgerService(_workspace(project)).reconcile(path, repair=repair)
    _emit(report)
    if not report["ok"]:
        raise typer.Exit(code=4)  # validation failure


@ledger_app.command("list")
def ledger_list(project: str = PROJECT_OPTION) -> None:
    """List the imported ledger entries."""
    from dridh.state.ledger_entries import LedgerEntryRepository

    workspace = _workspace(project)
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        _emit({"entries": LedgerEntryRepository(store.read(), workspace.workspace_id).entries()})


reviews_app = typer.Typer(help="Revision-bound reviews and human approvals.", no_args_is_help=True)
app.add_typer(reviews_app, name="reviews")


@reviews_app.command("create")
def reviews_create(
    path: str = PATH_ARGUMENT,
    reviewer: str = typer.Option(..., "--reviewer"),
    project: str = PROJECT_OPTION,
) -> None:
    """Create a review against the current persisted document revision."""
    _, key = _document_key(project, path)
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as conn:
            documents = DocumentRepository(conn, workspace.workspace_id)
            metadata = documents.document_metadata(key)
            revision = documents.current_revision(key)
            if metadata is None or revision is None:
                raise DridhError(ErrorCode.VALIDATION_FAILED, "Record the document first: dridh documents record <path>")
            from dridh.state.reviews import ReviewRepository
            review_id = ReviewRepository(conn, workspace.workspace_id).create_review(
                document_id=str(metadata["id"]), revision_id=revision.id, reviewer=reviewer, actor=_operator()
            )
    _emit({"ok": True, "review_id": review_id, "document": key, "revision_id": revision.id, "revision_number": revision.revision_number})


@reviews_app.command("show")
def reviews_show(review_id: str, project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        from dridh.state.reviews import ReviewRepository
        _emit(ReviewRepository(store.connection, workspace.workspace_id).get_review(review_id))


@reviews_app.command("checklist")
def reviews_checklist(
    review_id: str,
    item: str = typer.Argument("", help="The checklist item text (omit with --all)."),
    checked: bool = typer.Option(True, "--checked/--unchecked"),
    all_items: bool = typer.Option(False, "--all", help="Tick or untick every item after reading the list."),
    project: str = PROJECT_OPTION,
) -> None:
    """Record a human's checklist decision. Approval is refused while any item is unchecked."""
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as conn:
            from dridh.state.reviews import ReviewRepository
            repository = ReviewRepository(conn, workspace.workspace_id)
            if all_items:
                items = [row["item"] for row in repository.get_review(review_id)["checklist"]]
            elif item.strip():
                items = [item]
            else:
                raise DridhError(ErrorCode.VALIDATION_FAILED, "Name a checklist item or pass --all.")
            for text in items:
                repository.set_checklist(review_id, text, checked, actor=_operator())
    _emit({"ok": True, "review_id": review_id, "items": items, "checked": checked})


@reviews_app.command("comment")
def reviews_comment(review_id: str, comment: str, project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        with store.transaction() as conn:
            from dridh.state.reviews import ReviewRepository
            comment_id = ReviewRepository(conn, workspace.workspace_id).add_comment(
                review_id, actor=_operator(), comment=comment
            )
    _emit({"ok": True, "review_id": review_id, "comment_id": comment_id})


def _review_decide(review_id: str, decision: str, reviewer: str, reason: str, project: str) -> None:
    workspace, store = _open_state(project)
    with store:
        row = store.connection.execute(
            "SELECT revision_id FROM review WHERE id=? AND workspace_id=?", (review_id, workspace.workspace_id)
        ).fetchone()
        if row is None:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown review {review_id}")
        revision_id = row["revision_id"]
        _confirm(
            f"{decision} {review_id} {revision_id[:12]}",
            f"{decision} review {review_id} for immutable revision {revision_id}; reviewer={reviewer}",
        )
        with store.transaction() as conn:
            from dridh.state.reviews import ReviewRepository
            approval_id = ReviewRepository(conn, workspace.workspace_id).decide(
                review_id, decision=decision, reviewer=reviewer, reason=reason,
                actor=_operator(), revision_id=revision_id,
            )
    _emit({"ok": True, "review_id": review_id, "decision": decision, "approval_id": approval_id, "revision_id": revision_id})


@reviews_app.command("approve")
def reviews_approve(
    review_id: str, reviewer: str = typer.Option(..., "--reviewer"), project: str = PROJECT_OPTION
) -> None:
    """Human-only terminal approval bound to the reviewed revision."""
    _review_decide(review_id, "APPROVED", reviewer, "", project)


@reviews_app.command("reject")
def reviews_reject(
    review_id: str,
    reviewer: str = typer.Option(..., "--reviewer"),
    reason: str = typer.Option(..., "--reason"),
    project: str = PROJECT_OPTION,
) -> None:
    """Human-only terminal rejection bound to the reviewed revision."""
    _review_decide(review_id, "REJECTED", reviewer, reason, project)


def _ideator(project: str) -> IdeatorService:
    return IdeatorService(open_workspace(_project(project)))


@ideator_app.command("start")
def ideator_start(
    objective: str,
    project: str = PROJECT_OPTION,
    existing_context: str = typer.Option("", "--existing-context", help="Relevant workspace facts already known."),
    feature: str | None = typer.Option(None, "--feature", help="The feature this discovery is for (default: the only "
                                       "active feature without one). Binding it lets the feature advance as stages are approved."),
) -> None:
    """Start a resumable requirements discovery session for a feature."""
    from dridh.coordinator.lifecycle import FeatureLifecycle
    from dridh.orchestration.bridge_ops import _ideator_feature

    info = open_workspace(_project(project))
    chosen = _ideator_feature(info, feature)
    started = IdeatorService(info).start(objective, existing_context=existing_context)
    FeatureLifecycle(info).bind_session(chosen["slug"], "ideator_session_id", started["session_id"], actor=f"human:{getpass.getuser()}")
    started["feature"] = chosen["slug"]
    _emit(started)


def _advance_after_approval(project: str, column: str, session_id: str, reviewer: str, result: dict[str, Any]) -> dict[str, Any]:
    """After a stage approval, move the feature it belongs to as far as its evidence allows (what `dridh feature sync`
    does), so `dridh feature status` follows the approvals without extra commands. Best effort: the approval stands
    whatever happens here, and the reason is reported."""
    from dridh.coordinator.lifecycle import FeatureLifecycle

    try:
        info = open_workspace(_project(project))
        lifecycle = FeatureLifecycle(info)
        for feature in lifecycle.list_features():
            if feature.get("status") != "ACTIVE":
                continue
            bound = lifecycle.status(feature["slug"])["sessions"]  # binds designer/planner sessions found downstream
            if bound.get(column) == session_id:
                synced = lifecycle.sync(feature["slug"], actor=f"human:{reviewer}")
                result["feature"] = {"slug": feature["slug"], "stage": synced["status"]["feature"]["stage"],
                                     "moves": [f"{m['from']} → {m['to']}" for m in synced["moves"]]}
                return result
        result["feature"] = None
        result["feature_note"] = ("No feature is bound to this session, so no feature advanced. Bind it with "
                                  "`dridh feature bind`, then run `dridh feature sync`.")
    except DridhError as exc:
        result["feature_note"] = f"The approval is recorded; the feature did not advance: {exc.message}"
    return result


@ideator_app.command("answer")
def ideator_answer(
    session_id: str,
    topic: str = typer.Option(..., "--topic"),
    question: str = typer.Option(..., "--question"),
    answer: str = typer.Option("", "--answer"),
    source: str = typer.Option("user", "--source"),
    unresolved: bool = typer.Option(False, "--unresolved"),
    project: str = PROJECT_OPTION,
) -> None:
    """Record one answer (or explicitly unresolved question) in a discovery session."""
    _emit(_ideator(project).record_answer(
        session_id, topic=topic, question=question, answer=answer, source=source, unresolved=unresolved
    ))


@ideator_app.command("status")
def ideator_status(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Show discovery progress, Markdown/JSON parity and the Technical Designer gate."""
    _emit(_ideator(project).status(session_id))


@ideator_app.command("parity")
def ideator_parity(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Verify that INQUIRY-NOTES.md is the exact projection of inquiry.json."""
    result = _ideator(project).parity(session_id)
    _emit(result)
    if not result["ok"]:
        raise typer.Exit(code=1)


@ideator_app.command("generate")
def ideator_generate(
    session_id: str,
    project: str = PROJECT_OPTION,
    model: str | None = typer.Option(None, "--model", help="Optional OpenCode model override for the Ideator workers."),
) -> None:
    """Run discovery workers, generate and validate the canonical Use Case document."""
    _emit(_ideator(project).generate(session_id, model=model))


@ideator_app.command("approve")
def ideator_approve(
    session_id: str,
    reviewer: str = typer.Option(..., "--reviewer", help="Human reviewer name."),
    project: str = PROJECT_OPTION,
) -> None:
    """Approve the exact Use Case revision after typing its terminal confirmation."""
    service = _ideator(project)
    challenge = service.approval_challenge(session_id)
    _confirm(
        challenge["confirmation"],
        f"Approve {challenge['document']} with SHA-256 {challenge['sha256']} for review {challenge['review_id']}?",
    )
    _emit(_advance_after_approval(project, "ideator_session_id", session_id, reviewer,
                                  service.approve(session_id, reviewer=reviewer, confirmation=challenge["confirmation"])))


@ideator_app.command("gate")
def ideator_gate(
    project: str = PROJECT_OPTION,
    session_id: str | None = typer.Option(None, "--session", help="Inquiry session whose approval is being checked."),
) -> None:
    """Check whether the approved Use Case revision unlocks Technical Designer."""
    _emit(_ideator(project).gate(session_id))


def _designer(project: str) -> DesignerService:
    return DesignerService(open_workspace(_project(project)))


@designer_app.command("start")
def designer_start(
    ideator_session_id: str,
    feature: str = typer.Option(..., "--feature", help="Feature name; the design is written to the feature's 002-TECHNICAL-DESIGN.md."),
    project: str = PROJECT_OPTION,
    existing_context: str = typer.Option("", "--existing-context"),
    code_reacher_evidence: str = typer.Option("", "--code-reacher-evidence", help="Verified Code Reacher findings; do not substitute assumptions."),
    model: str | None = typer.Option(None, "--model"),
) -> None:
    """Start Technical Designer only from the exact approved Use Case revision."""
    _emit(_designer(project).start(
        ideator_session_id,
        feature=feature,
        existing_context=existing_context,
        code_reacher_evidence=code_reacher_evidence,
        model=model,
    ))


@designer_app.command("answer")
def designer_answer(
    session_id: str,
    topic: str = typer.Option(..., "--topic"),
    answer: str = typer.Option("", "--answer"),
    source: str = typer.Option("user", "--source"),
    impact: str | None = typer.Option(None, "--impact"),
    unresolved: bool = typer.Option(False, "--unresolved"),
    project: str = PROJECT_OPTION,
) -> None:
    """Record a technical answer or explicitly mark it unresolved."""
    _emit(_designer(project).answer(
        session_id,
        topic=topic,
        answer=answer,
        source=source,
        impact=impact,
        unresolved=unresolved,
    ))


@designer_app.command("status")
def designer_status(session_id: str, project: str = PROJECT_OPTION) -> None:
    _emit(_designer(project).status(session_id))


@designer_app.command("parity")
def designer_parity(session_id: str, project: str = PROJECT_OPTION) -> None:
    result = _designer(project).parity(session_id)
    _emit(result)
    if not result["ok"]:
        raise typer.Exit(code=1)


@designer_app.command("generate")
def designer_generate(
    session_id: str,
    project: str = PROJECT_OPTION,
    model: str | None = typer.Option(None, "--model"),
) -> None:
    _emit(_designer(project).generate(session_id, model=model))


@designer_app.command("gate")
def designer_gate(session_id: str, project: str = PROJECT_OPTION) -> None:
    result = _designer(project).gate(session_id)
    _emit(result)
    if not result["unlocked"]:
        raise typer.Exit(code=1)


@designer_app.command("approve")
def designer_approve(
    session_id: str,
    reviewer: str = typer.Option(..., "--reviewer"),
    project: str = PROJECT_OPTION,
) -> None:
    """Human-only terminal approval of the exact TDD revision."""
    service = _designer(project)
    challenge = service.approval_challenge(session_id)
    _confirm(
        challenge["confirmation"],
        f"Approve {challenge['document']} with SHA-256 {challenge['sha256']} for review {challenge['review_id']}?",
    )
    _emit(_advance_after_approval(project, "designer_session_id", session_id, reviewer,
                                  service.approve(session_id, reviewer=reviewer, confirmation=challenge["confirmation"])))


planner_app = typer.Typer(help="Run the approved-design Planner stage and reconcile central, component and testing plans.", no_args_is_help=True)
app.add_typer(planner_app, name="planner")


def _planner(project: str) -> PlannerService:
    return PlannerService(_workspace(project))


@planner_app.command("start")
def planner_start(designer_session_id: str, project: str = PROJECT_OPTION, model: str | None = typer.Option(None, "--model")) -> None:
    """Start or resume Planner discovery from an approved Technical Designer session."""
    _emit(_planner(project).start(designer_session_id, model=model))


@planner_app.command("clarify")
def planner_clarify(
    session_id: str,
    question: str = typer.Option(..., "--question"),
    answer: str = typer.Option(..., "--answer"),
    source: str = typer.Option("user", "--source"),
    project: str = PROJECT_OPTION,
    model: str | None = typer.Option(None, "--model"),
    rerun: bool = typer.Option(True, "--rerun/--no-rerun", help="Revise the plan now (default), or only record the answer and "
                               "apply all recorded answers in one pass with the next clarify or `dridh planner generate`."),
) -> None:
    """Record a human clarification and revise the plan in the same Planner session."""
    _emit(_planner(project).clarify(session_id, question=question, answer=answer, source=source, model=model, rerun=rerun))


@planner_app.command("status")
def planner_status(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Show persisted Planner discovery and generation progress."""
    _emit(_planner(project).status(session_id))


@planner_app.command("generate")
def planner_generate(session_id: str, project: str = PROJECT_OPTION, model: str | None = typer.Option(None, "--model")) -> None:
    """Generate and reconcile central, component and test plans with a review checklist."""
    _emit(_planner(project).generate(session_id, model=model))


@planner_app.command("sync")
def planner_sync(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Refresh central, component, phase and test status projections from SQLite."""
    _emit(_planner(project).sync(session_id))


@planner_app.command("review")
def planner_review(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Open the plan review. A human then ticks each checklist item (`dridh reviews checklist <id> --all`) and approves."""
    _emit(_planner(project).open_review(session_id))


@planner_app.command("approve")
def planner_approve(
    session_id: str,
    reviewer: str = typer.Option(..., "--reviewer"),
    project: str = PROJECT_OPTION,
) -> None:
    """Human-only terminal approval of the generated plan; this is what enables execution."""
    service = _planner(project)
    challenge = service.approval_challenge(session_id)
    _confirm(
        challenge["confirmation"],
        f"Approve {challenge['story_count']} planned stories (plan digest {challenge['plan_digest'][:12]}) in {challenge['central_plan']}?",
    )
    _emit(_advance_after_approval(project, "planner_session_id", session_id, reviewer,
                                  service.approve(session_id, reviewer=reviewer, confirmation=challenge["confirmation"])))


@planner_app.command("gate")
def planner_gate(session_id: str, project: str = PROJECT_OPTION) -> None:
    """Verify that the generated planning baseline is current and reconciled."""
    result = _planner(project).gate(session_id)
    _emit(result)
    if not result["unlocked"]:
        raise typer.Exit(code=1)


trace_app = typer.Typer(help="Workspace traceability projections.", no_args_is_help=True)
app.add_typer(trace_app, name="trace")


@trace_app.command("use-cases")
def trace_use_cases(project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        from dridh.state.traceability import TraceabilityRepository
        _emit({"ok": True, "items": TraceabilityRepository(store.connection, workspace.workspace_id).use_case_story_map()})


@trace_app.command("story")
def trace_story(story_id: str, project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        from dridh.state.traceability import TraceabilityRepository
        _emit({"ok": True, **TraceabilityRepository(store.connection, workspace.workspace_id).story_trace(story_id)})


@trace_app.command("risks")
def trace_risks(project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        from dridh.state.traceability import TraceabilityRepository
        _emit({"ok": True, "items": TraceabilityRepository(store.connection, workspace.workspace_id).risks()})


@trace_app.command("evidence")
def trace_evidence(story_id: str | None = typer.Option(None, "--story"), project: str = PROJECT_OPTION) -> None:
    workspace, store = _open_state(project)
    with store:
        from dridh.state.traceability import TraceabilityRepository
        _emit({"ok": True, "items": TraceabilityRepository(store.connection, workspace.workspace_id).test_evidence(story_id=story_id)})


@app.command("backup")
def backup_command(project: str = PROJECT_OPTION, output: Path = typer.Option(..., "--output", help="Backup ZIP path outside the project workspace.")) -> None:  # noqa: B008
    """Create a consistent, integrity-checked workspace backup."""
    from dridh.state.backup import backup_workspace
    info = _workspace(project)
    _emit(backup_workspace(workspace_root=info.project_root, db_path=info.state_db, destination=output, dridh_version=dridh.__version__))


@app.command("restore")
def restore_command(backup: Path = typer.Option(..., "--backup", help="Dridh backup ZIP."), destination: Path = typer.Option(..., "--destination", help="Empty project directory to restore into.")) -> None:  # noqa: B008
    """Restore a backup into a new or empty project directory."""
    from dridh.state.backup import restore_workspace
    _emit(restore_workspace(backup_path=backup, destination=destination))


@app.command("integrity")
def integrity_command(project: str = PROJECT_OPTION) -> None:
    """Check SQLite, foreign-key and event-ledger integrity for a workspace, and every research capture against its hash."""
    from dridh.research.evidence import verify_store
    from dridh.state.backup import integrity_check
    info = _workspace(project)
    verdict = integrity_check(info.state_db)
    if verdict["ok"]:
        with StateStore(info.state_db, info.workspace_id) as store:
            research = verify_store(store.read(), info)
        verdict = {**verdict, "research": research, "ok": research["ok"]}
    _emit(verdict)
    if not verdict["ok"]:
        raise typer.Exit(code=1)


def main() -> None:
    """Console-script wrapper that renders stable CLI errors on stderr."""

    sys.argv[1:] = _take_global_json(sys.argv[1:])
    try:
        try:
            app()
        except Exception as raw:  # a model-runner failure is reported like any Dridh error, not as a traceback
            typed = from_agent_error(raw)
            if typed is None:
                raise
            raise typed from None
    except DridhError as exc:
        error = redact(exc.to_dict())
        if sys.stderr.isatty() and not wants_json():
            sys.stderr.write(render_error(error) + "\n")
        else:
            sys.stderr.write(json.dumps({"ok": False, "error": error}, separators=(",", ":")) + "\n")
        raise SystemExit(exit_code_for(exc.code)) from None


def _take_global_json(args: list[str]) -> list[str]:
    """`--json` anywhere forces JSON output. It is left in place for commands that define their own --json option."""

    if "--json" not in args:
        return args
    force_json()
    command: Any = typer.main.get_command(app)
    for arg in args:
        if arg.startswith("-") or not hasattr(command, "commands"):
            break
        sub = command.commands.get(arg)
        if sub is None:
            break
        command = sub
    accepts = any("--json" in getattr(param, "opts", ()) for param in getattr(command, "params", ()))
    return args if accepts else [a for a in args if a != "--json"]


@app.command("coverage")
def coverage_command(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable matrix."),
    project: str = PROJECT_OPTION,
) -> None:
    """The completion matrix: every approved flow with its story, state, proof or deviation, and code."""
    from dridh.coordinator.coverage import coverage, render

    report = coverage(_workspace(project))
    typer.echo(json.dumps(report, indent=2, sort_keys=True, default=str) if json_output else render(report))


@app.command("observe")
def observe(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable report."),
    project: str = PROJECT_OPTION,
) -> None:
    """How the workspace is doing, as tables: features, execution, model usage and cost, reviews, deviations, system."""
    from dridh.observability.metrics import collect
    from dridh.observability.tables import render

    report = collect(_workspace(project))
    typer.echo(json.dumps(report, indent=2, sort_keys=True, default=str) if json_output else render(report))


def _controller(project: str, model: str | None = None):  # type: ignore[no-untyped-def]
    from dridh.executor.controller import ExecutionController

    return ExecutionController(_workspace(project), model=model)


@execute_app.command("start")
def execute_start(
    feature: str,
    confirmed_by: str = typer.Option(..., "--confirmed-by", help="Who is starting this run."),
    model: str = typer.Option("", "--model", help="Provider/model for the Executor agent."),
    first_commit: bool = typer.Option(False, "--first-commit", help="In a repository without a commit, commit the approved documents first."),
    project: str = PROJECT_OPTION,
) -> None:
    """Start an execution run (confirmation) and drive it until it completes or pauses for review."""
    controller = _controller(project, model or None)
    if first_commit:
        controller.make_first_commit(confirmed_by)
    controller.identify(confirmed_by)
    challenge = controller.challenge(feature)
    _confirm(
        challenge["confirmation"],
        f"Execute {challenge['pending']} of {challenge['stories']} stories for '{challenge['feature']}' "
        f"(up to {challenge['max_parallel']} in parallel, {challenge['max_repairs']} repairs per story). "
        "Agents edit only story worktrees; nothing is pushed.",
    )
    run = controller.start(feature, confirmed_by=confirmed_by, confirmation=challenge["confirmation"])
    _emit(asyncio.run(controller.drive(run["id"])))


@execute_app.command("resume")
def execute_resume(
    run_id: str,
    model: str = typer.Option("", "--model"),
    background: bool = typer.Option(False, "--background", help="Drive the run in a background process (its output goes to "
                                    "a log file) and return at once, as the desktop app does."),
    wait_for_driver: float = typer.Option(0, "--wait-for-driver", hidden=True,
                                          help="Seconds to wait for a driver that is stopping (a pause just asked it to) to let go."),
    project: str = PROJECT_OPTION,
) -> None:
    """Resume a paused run (paused by you, or for a review), or recover a run whose process died, and drive it again."""
    import time

    controller = _controller(project, model or None)
    if controller.status(run_id)["run"]["status"] == "COMPLETED":  # the last lot was approved: put the stories together
        _emit(asyncio.run(controller.finish(run_id, actor=_operator())))
        return
    deadline = time.monotonic() + max(0.0, wait_for_driver)
    while True:
        try:
            controller.resume(run_id, actor=_operator())
            break
        except DridhError as error:  # the paused driver finishes its current step, then lets go of the run
            if error.code != ErrorCode.CONFIGURATION_CONFLICT or time.monotonic() >= deadline:
                raise
            time.sleep(1)
    if background:
        _emit(_drive_in_background(controller, run_id, model, project))
        return
    _emit(asyncio.run(controller.drive(run_id)))


def _drive_in_background(controller: Any, run_id: str, model: str, project: str | None) -> dict[str, Any]:
    """A detached `dridh execute resume` drives the now running run; it recovers it as a run whose driver is gone. Its
    driver lock keeps a second driver out; its output goes to the workspace's logs."""
    import os
    import subprocess

    info = _workspace(project)
    log = Path(info.root) / "logs" / f"run-{run_id}.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    argv = [sys.executable, "-m", "dridh", "execute", "resume", run_id, "--project", str(info.project_root), "--wait-for-driver", "300",
            *(["--model", model] if model else [])]
    with log.open("a", encoding="utf-8") as out:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,  # noqa: S603
                         cwd=info.project_root, start_new_session=True, env={**os.environ, "DRIDH_OUTPUT": "json"})
    return {**controller.status(run_id), "driving": "background", "log": str(log)}


@execute_app.command("pause")
def execute_pause(run_id: str, project: str = PROJECT_OPTION) -> None:
    """Pause a running run: no story starts, the agents at work are interrupted within seconds (their worktrees and
    commits are kept), and `dridh execute resume` continues where it stopped. Unlike stop, nothing ends."""
    _emit(_controller(project).pause(run_id, actor=_operator()))


@execute_app.command("status")
def execute_status(run_id: str, project: str = PROJECT_OPTION) -> None:
    """Show a run, its story counts, lots and attempts."""
    _emit(_controller(project).status(run_id), "execute-status")


@execute_app.command("stop")
def execute_stop(run_id: str, project: str = PROJECT_OPTION) -> None:
    """Stop a run. Completed work and story branches are kept."""
    _emit(_controller(project).stop(run_id, actor=_operator()))


@execute_app.command("review")
def execute_review(
    run_id: str,
    lot: int = typer.Argument(..., help="The lot number shown by `dridh execute status`."),
    verdict: str = typer.Option(..., "--verdict", help="approved or rework"),
    reviewer: str = typer.Option(..., "--reviewer"),
    notes: str = typer.Option("", "--notes", help="What must change (required for rework)."),
    project: str = PROJECT_OPTION,
) -> None:
    """Human-only whole-lot verdict at a checkpoint. Approval releases every story in the lot."""
    controller = _controller(project)
    challenge = controller.review_challenge(run_id, lot, verdict)
    shown = challenge["lot"]
    _confirm(
        challenge["confirmation"],
        f"Lot {shown['ordinal']} ({shown['kind'].lower()}): {', '.join(shown['story_ids'])}. Verdict: {verdict}. "
        "The verdict applies to the whole lot.",
    )
    _emit(controller.review_lot(run_id, lot, verdict=verdict, reviewer=reviewer, notes=notes, confirmation=challenge["confirmation"]))


@execute_app.command("combine")
def execute_combine(run_id: str, model: str = typer.Option("", "--model"), project: str = PROJECT_OPTION) -> None:
    """Put the approved stories of a completed run together on one branch and run every test there (`resume` does it too)."""
    result = asyncio.run(_controller(project, model or None).finish(run_id, actor=_operator()))
    combined = result.get("combined") or {}
    if combined and not combined["passed"]:
        raise DridhError(ErrorCode.WORKER_FAILED, "The stories do not work together yet.", details=(str(combined.get("problem") or ""),),
                         recovery="Choose it again to let an agent try once more; the branch " + str(combined.get("branch")) + " holds what there is.")
    _emit(result)


@execute_app.command("hand-over")
def execute_hand_over(run_id: str, reviewer: str = typer.Option(..., "--reviewer"), project: str = PROJECT_OPTION) -> None:
    """Merge the finished, tested program into the branch checked out in your folder. Your uncommitted work is never overwritten."""
    from dridh.executor.combine import Combiner

    _confirm(f"HAND OVER {run_id[:8]}", "Merge the finished program into the branch checked out in this folder. Nothing is pushed.")
    _emit(Combiner(_controller(project)).hand_over(run_id, reviewer=reviewer))


@execute_app.command("discard")
def execute_discard(
    run_id: str,
    story_id: str,
    reviewer: str = typer.Option(..., "--reviewer"),
    project: str = PROJECT_OPTION,
) -> None:
    """Throw away one story's worktree and branch so it can start again (run must be paused or stopped)."""
    controller = _controller(project)
    _confirm(f"DISCARD {story_id}", f"Delete the worktree and local branch of {story_id}; its attempts stay on record.")
    _emit(controller.discard_story(run_id, story_id, reviewer=reviewer))


repo_app = typer.Typer(help="The repositories a feature may change: this project (the anchor) and the ones it lists.", no_args_is_help=True)
app.add_typer(repo_app, name="repo")


@repo_app.command("list")
def repo_list(project: str = PROJECT_OPTION) -> None:
    """Every repository, whether it is on this machine, and where Dridh proposes to clone a missing one."""
    from dridh.workspace import repositories as repos

    _emit(repos.describe(_workspace(project)), "repositories")


def _confirm_folder(proposed: str) -> str:
    """Ask the person where to clone: Enter accepts the proposed folder, or they type another one."""
    from dridh.approvals.human_approval import form_confirmed

    if form_confirmed():  # the chat form said where (its empty folder field is the proposed folder, as the form says)
        return proposed
    if not sys.stdin.isatty():
        raise DridhError(ErrorCode.APPROVAL_REQUIRED, "Confirm the folder to clone into.", details=(f"proposed: {proposed}",),
                         recovery="Pass --into <folder> (the proposed folder or another).")
    sys.stderr.write(f"Clone into {proposed}?\nPress Enter to confirm, or type another folder.\n> ")
    sys.stderr.flush()
    return sys.stdin.readline().strip() or proposed


@repo_app.command("add")
def repo_add(
    name: str = typer.Argument(..., help="A short name, e.g. payments (lowercase letters, digits, hyphens)."),
    source: str = typer.Argument(..., help="The repository's folder, or its URL to clone it."),
    into: str = typer.Option("", "--into", help="For a URL: the folder to clone into (asked when not given)."),
    base_branch: str = typer.Option("", "--base-branch", help="The branch its pull requests target (default: its default branch)."),
    no_index: bool = typer.Option(False, "--no-index", help="Do not index it now."),
    project: str = PROJECT_OPTION,
) -> None:
    """List another repository this project's features may change. A URL is cloned into a folder you confirm."""
    from dridh.workspace import repositories as repos

    workspace = _workspace(project)
    if repos.is_url(source) and not into:
        reachable, reason = repos.check_access(source)
        if not reachable:
            raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"This machine cannot read {source}.", details=(reason,),
                             recovery="Check your Git access to it, or clone it yourself and add its folder.")
        into = _confirm_folder(str(repos.proposed_location(workspace, name)))
    result = repos.add(workspace, name, source, into=into or None, base_branch=base_branch or None)
    if not no_index:
        result["index"] = _index_member(workspace, name)
    _emit(result)


def _index_member(workspace: Any, name: str) -> dict[str, Any]:
    """A first, full-text index of a listed repository; `dridh index --repository NAME` adds semantic search."""
    from dridh.code_reacher.indexer import CodeIndexer
    from dridh.workspace import repositories as repos

    member = repos.get(workspace, name)
    try:
        done = CodeIndexer(workspace).index(embed=False, root=member.root, repository=name)
        return {"status": done.get("status", "SUCCEEDED"), "files": done.get("files_seen")}
    except DridhError as exc:
        return {"status": "FAILED", "error": exc.message}


@repo_app.command("clone")
def repo_clone(
    name: str,
    into: str = typer.Option("", "--into", help="The folder to clone into (asked when not given)."),
    project: str = PROJECT_OPTION,
) -> None:
    """Clone a listed repository that is missing on this machine, into a folder you confirm."""
    from dridh.workspace import repositories as repos

    workspace = _workspace(project)
    entry = repos.get(workspace, name)
    if entry.url and not into:
        reachable, reason = repos.check_access(entry.url)
        if not reachable:
            raise DridhError(ErrorCode.AUTHORIZATION_DENIED, f"This machine cannot read {entry.url}.", details=(reason,),
                             recovery="Check your Git access to it, or clone it yourself and run `dridh repo move`.")
        into = _confirm_folder(str(repos.proposed_location(workspace, name)))
    result = repos.clone(workspace, name, into)
    result["index"] = _index_member(workspace, name)
    _emit(result)


@repo_app.command("move")
def repo_move(name: str, path: str, project: str = PROJECT_OPTION) -> None:
    """Record a listed repository's new folder (it was moved or cloned elsewhere)."""
    from dridh.workspace import repositories as repos

    _emit(repos.move(_workspace(project), name, path))


@repo_app.command("remove")
def repo_remove(name: str, project: str = PROJECT_OPTION) -> None:
    """Take a repository off the list (its folder is left alone)."""
    from dridh.workspace import repositories as repos

    _emit(repos.remove(_workspace(project), name))


deliver_app = typer.Typer(help="Push story branches, open PRs, evaluate checks and integrate (GitHub delivery).", no_args_is_help=True)
app.add_typer(deliver_app, name="deliver")


def _delivery(project: str):  # type: ignore[no-untyped-def]
    from dridh.config.dridh_yaml import load_config
    from dridh.delivery.engine import DeliveryEngine

    workspace = _workspace(project)
    config = load_config(workspace.root / "dridh.yaml")
    if not config.delivery.enabled:
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "Delivery is disabled.", recovery="Set delivery.enabled: true in .opencode/dridh/dridh.yaml.")
    return DeliveryEngine(workspace, config=config.delivery, execution=config.execution)


def _delivery_order(engine, run_id: str):  # type: ignore[no-untyped-def]
    from dridh.state.runs import RunRepository

    with engine._store() as store:  # noqa: SLF001
        run = RunRepository(store.read(), engine.workspace.workspace_id).get_run(run_id)
    return run, engine.planner.execution_stories(run["planner_session_id"])


@deliver_app.command("run")
def deliver_run(
    run_id: str,
    model: str = typer.Option("", "--model", help="Provider/model for CI-failure repairs by the Executor agent."),
    project: str = PROJECT_OPTION,
) -> None:
    """Push, open PRs, wait for checks (repairing failures a bounded number of times) and integrate every approved story."""
    engine = _delivery(project)
    run, stories = _delivery_order(engine, run_id)
    todo = [s for s in stories if s["status"] == "COMPLETED" and engine.gates(s["story_id"]).get("DEPENDENTS_UNLOCKED", {}).get("status") != "PASS"]
    if not todo:
        raise DridhError(ErrorCode.INVALID_TRANSITION, "No approved story is waiting for delivery.")
    remote, target = engine.config.remote, engine.config.target_branch
    _confirm(f"DELIVER {run_id[:8]} {len(todo)}",
             f"Push {len(todo)} story branch(es) and the integration branch to '{remote}', open PRs against '{target}' or stacked bases. "
             f"A failing check may trigger up to {engine.config.max_ci_repairs} Executor repair round(s) per story, pushed as ordinary commits. "
             "Nothing is force-pushed and nothing is merged (merging is `dridh deliver merge`).")
    runner = _controller(project, model or None)._story_runner_instance() if engine.config.max_ci_repairs > 0 else None  # noqa: SLF001
    results: list[dict[str, Any]] = []
    for story in todo:
        sid = story["story_id"]
        if any(engine.gates(dep).get("DEPENDENTS_UNLOCKED", {}).get("status") != "PASS" for dep in story["dependencies"]):
            results.append({"story_id": sid, "skipped": "a dependency is not integrated yet"})
            continue
        outcome = engine.deliver_story(run_id, sid, runner=runner)
        results.append(outcome)
        if not (outcome["integration"] or {}).get("unlocked"):
            break
    _emit({"run_id": run["id"], "results": results})


@deliver_app.command("merge")
def deliver_merge(
    run_id: str,
    reviewer: str = typer.Option("", "--reviewer", help="Your name, recorded with the merge decision (default: your OS user)."),
    project: str = PROJECT_OPTION,
) -> None:
    """Merge the run's story PRs on GitHub in dependency order, then the feature's documents PR. Asks for a confirmation."""
    engine = _delivery(project)
    if not engine.config.merge:
        raise DridhError(ErrorCode.CONFIGURATION_CONFLICT, "Merging is off.", recovery="Set delivery.merge: true in .opencode/dridh/dridh.yaml.")
    order = engine.merge_order(run_id)
    waiting = [item for item in order if not item["merged"]]
    if not waiting:
        raise DridhError(ErrorCode.INVALID_TRANSITION, "Every story PR of this run is merged already.")
    lines = [f"  {index}. {item['repository']} #{item['number'] or '?'} {item['story_id']}: {item['title']}"
             f" -> {engine.for_repository(item['repository']).config.target_branch}" for index, item in enumerate(waiting, 1)]
    _confirm(f"MERGE {run_id[:8]} {len(waiting)}",
             f"Merge {len(waiting)} PR(s) on GitHub with '{engine.config.merge_method}', in this order (repository, PR, target branch):\n"
             + "\n".join(lines)
             + f"\nThen a last PR with the feature's documents in '{engine.config.target_branch}' of the anchor. Each PR merges only when the PRs it depends on are merged and its "
             "required checks passed for the head Dridh checked. The first problem stops the run; nothing is reverted or force-pushed.")
    from dridh.approvals.human_approval import record_human_decision

    workspace = _workspace(project)
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        record_human_decision(connection, workspace.workspace_id, decision_type="MERGE_APPROVAL",
                              reviewer=reviewer.strip() or getpass.getuser(), subject_kind="RUN", subject_id=run_id,
                              reason=f"Confirmed merging {len(waiting)} PR(s) in order.")
    _emit(engine.merge_in_order(run_id))


@deliver_app.command("checks")
def deliver_checks(story_id: str, project: str = PROJECT_OPTION) -> None:
    """Re-evaluate the required checks for a story's PR head commit once."""
    _emit(_delivery(project).refresh_checks(story_id))


@deliver_app.command("status")
def deliver_status(run_id: str, project: str = PROJECT_OPTION) -> None:
    """Show each story's delivery gates."""
    _emit({"run_id": run_id, "stories": _delivery(project).status(run_id)}, "deliver-status")


ui_app = typer.Typer(help="Read-only views for interfaces such as the OpenCode TUI plugin (JSON).", no_args_is_help=True)
app.add_typer(ui_app, name="ui", hidden=True)


@ui_app.command("journeys")
def ui_journeys(feature: str | None = typer.Option(None, "--feature"), project: str = PROJECT_OPTION) -> None:
    """The feature's use cases as journey trees (JSON), for the panels."""
    from dridh.ui.journeys import feature_journeys
    from dridh.ui.state import dump

    typer.echo(dump(feature_journeys(_workspace(project), feature)))


@ui_app.command("repositories")
def ui_repositories(project: str = PROJECT_OPTION) -> None:
    """The repositories, their state and the proposed clone folders (JSON), for the panels."""
    from dridh.ui.state import dump
    from dridh.workspace import repositories as repos

    typer.echo(dump(repos.describe(_workspace(project))))


@ui_app.command("health")
def ui_health(live: bool = typer.Option(False, "--live"), project: str = PROJECT_OPTION) -> None:
    """The health report for the panels' Check again button: everything, with Jev tested when asked."""
    from dridh.health import health

    _emit(health(_workspace(project), full=True, live=live))


@ui_app.command("jev")
def ui_jev(project: str = PROJECT_OPTION) -> None:
    """The Jev evaluator list, and the presets a picker offers."""
    from dridh.jev import providers

    _emit({**providers.status(_workspace(project)), "presets": providers.preset_list()})


def _mcp_live(raw: str | None, project: str | None = None) -> object:
    """OpenCode's live MCP list: what a panel passed, else the file the server plugin keeps (.opencode/dridh/mcp-live.json),
    else None (nothing known). A value that is not a JSON list counts as nothing known."""
    try:
        if raw:
            value = json.loads(raw)
        else:
            value = json.loads((_project(project) / ".opencode" / "dridh" / "mcp-live.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, list) else None


@ui_app.command("state")
def ui_state(feature: str | None = typer.Option(None, "--feature"),
             mcp_live: str | None = typer.Option(None, "--mcp-live", help="OpenCode's live MCP status as JSON (McpServer[]), read by the "
                                                 "panel; Dridh never connects to an MCP server itself."),
             project: str = PROJECT_OPTION) -> None:
    """Feature, stages, documents, reviews, runs and the next human action."""
    from dridh.ui.state import dump, workspace_state

    from dridh.ui.state import workspace_problem_view

    try:
        document = workspace_state(_workspace(project), feature, _mcp_live(mcp_live, project))
    except DridhError as exc:  # a workspace that cannot be opened is shown as a status the person can act on, not an error
        if exc.code not in (ErrorCode.WORKSPACE_ROOT_MISMATCH, ErrorCode.STATE_CORRUPT, ErrorCode.SCHEMA_UNSUPPORTED):
            raise
        document = workspace_problem_view(_project(project), exc)
    typer.echo(dump(document))


@ui_app.command("ask")
def ui_ask(session: str = typer.Option(..., "--session", help="The chat the person is looking at."),
           only: str = typer.Option("", "--only", help="The one action whose form to open (update.run); without it, what waits."),
           project: str = PROJECT_OPTION) -> None:
    """A panel's button for a decision: Dridh's form opens in that chat. It decides nothing itself."""
    info = _workspace(project)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", session):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That is not a chat.")
    if only and not re.fullmatch(r"[a-z_.]{1,60}", only):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That is not an action.")
    target = info.root / "state" / "ask-forms.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".tmp")
    temporary.write_text(json.dumps({"session": session, "at": time.time(), **({"only": only} if only else {})}), encoding="utf-8")
    temporary.replace(target)
    _emit({"asked": True})


@ui_app.command("document")
def ui_document(stage: str = typer.Argument(..., help="use_cases, design or plan"), feature: str | None = typer.Option(None, "--feature"),
                width: int | None = typer.Option(None, "--width", min=20, help="columns a diagram drawn as text may take"),
                project: str = PROJECT_OPTION) -> None:
    """One reviewable document with its outline, validation, concerns, Jev and checklist."""
    from dridh.ui.state import document_view, dump

    typer.echo(dump(document_view(_workspace(project), stage, feature, width)))


@ui_app.command("documents")
def ui_documents(project: str = PROJECT_OPTION) -> None:
    """Every document as a tree per feature folder, with status, for the panels' document tree."""
    from dridh.ui.documents import document_tree
    from dridh.ui.state import dump

    typer.echo(dump(document_tree(_workspace(project))))


@ui_app.command("metrics")
def ui_metrics(project: str = PROJECT_OPTION) -> None:
    """The observability tables and a one-line summary, for the panel's Metrics tab."""
    from dridh.observability.metrics import collect
    from dridh.observability.tables import build
    from dridh.ui.state import dump

    typer.echo(dump(build(collect(_workspace(project)))))


@ui_app.command("coverage")
def ui_coverage(project: str = PROJECT_OPTION) -> None:
    """The completion matrix for the panel's Coverage tab, with column widths so the use cases line up."""
    from dridh.coordinator.coverage import coverage, widths
    from dridh.ui.state import dump

    report = coverage(_workspace(project))
    typer.echo(dump({**report, "widths": widths(report)}))


@ui_app.command("status")
def ui_status(mcp_live: str | None = typer.Option(None, "--mcp-live", help="OpenCode's live MCP status as JSON (McpServer[])."),
              project: str = PROJECT_OPTION) -> None:
    """The compact status both panels show: Jev, Search, Browse, Docker and Workspace, each with its reason and fix."""
    from dridh.ui.state import dump, status_view

    typer.echo(dump(status_view(_workspace(project), _mcp_live(mcp_live, project))))


@ui_app.command("lot")
def ui_lot(run_id: str, lot: int, project: str = PROJECT_OPTION) -> None:
    """A checkpoint lot: each story's latest attempt, evidence and diff."""
    from dridh.ui.state import dump, lot_view

    typer.echo(dump(lot_view(_workspace(project), run_id, lot)))


recovery_app = typer.Typer(help="Recover a project after an interrupted Dridh upgrade (migration), or see and restore work Dridh "
                                "saved before removing a worktree or branch (list, restore).", no_args_is_help=True)
app.add_typer(recovery_app, name="recovery")
# Two groups were both called "recovery" and the second hid the first: `dridh recovery migration` could not be reached.
recovery_app.command("migration")(recovery_migration)


@recovery_app.command("list")
def recovery_list(project: str = PROJECT_OPTION) -> None:
    """List the recovery refs (snapshots of uncommitted work and pinned branch tips)."""
    from dridh.workspace.worktree import WorktreeManager

    _emit({"snapshots": WorktreeManager(_workspace(project).project_root).recovery_snapshots()})


@recovery_app.command("restore")
def recovery_restore(
    ref: str,
    directory: str = typer.Argument(..., help="A new directory to check the snapshot out into."),
    project: str = PROJECT_OPTION,
) -> None:
    """Check a recovery ref out into a new detached worktree. The snapshot itself is kept."""
    from dridh.workspace.worktree import WorktreeManager

    path = WorktreeManager(_workspace(project).project_root).restore_snapshot(ref, Path(directory).resolve())
    _emit({"restored": ref, "directory": str(path)})


@app.command("health")
def health_command(
    live: bool = typer.Option(False, "--live", help="Also send Jev's first provider and the web search provider one tiny sample question each (no project data)."),
    quick: bool = typer.Option(False, "--quick", help="Local checks only: skip git, Docker and OpenCode."),
    project: str = PROJECT_OPTION,
) -> None:
    """Is Dridh ready here? Workspace, agent model credentials, Jev, the code index, repositories, automation, and (unless --quick) git, Docker and OpenCode."""
    from dridh.health import health

    _emit(health(_workspace(project), full=not quick, live=live), "health")


jev_app = typer.Typer(
    help="Jev, the advisory evaluator: see which provider and model answer, test them, and switch. Jev only advises; "
         "people and Dridh's own checks decide.",
    no_args_is_help=True)
app.add_typer(jev_app, name="jev")


approvals_app = typer.Typer(help="What is waiting for you, and how to answer it.", no_args_is_help=True)
app.add_typer(approvals_app, name="approvals")


@approvals_app.command("pending")
def approvals_pending(project: str = PROJECT_OPTION) -> None:
    """Every decision waiting for you, read-only: what it is, the object and its revision and hash, the answers,
    and what continues after it. The panels show the same, and the chat posts a form for each."""
    from dridh.approvals.pending import pending

    _emit(pending(_workspace(project)))


config_app = typer.Typer(help="Your Dridh settings: show what is in force, read one, or edit the file safely.",
                         no_args_is_help=True)
app.add_typer(config_app, name="config")


def _dotted(data: Any, prefix: str = "") -> dict[str, Any]:
    """Every leaf of a nested setting as "a.b.c" -> value."""
    if not isinstance(data, dict):
        return {prefix: data} if prefix else {}
    out: dict[str, Any] = {}
    for key, value in data.items():
        out.update(_dotted(value, f"{prefix}.{key}" if prefix else str(key)))
    return out


def _schema_limits(schema: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per dotted setting, what the schema allows: its minimum/maximum (or enum), from the pydantic JSON schema."""
    defs = schema.get("$defs") or {}
    out: dict[str, dict[str, Any]] = {}

    def walk(node: dict[str, Any], prefix: str, seen: frozenset[str]) -> None:
        if "$ref" in node:
            name = str(node["$ref"]).rsplit("/", 1)[-1]
            if name in seen or name not in defs:
                return
            node = defs[name]
            seen = seen | {name}
        limits = {key: node[key] for key in ("minimum", "maximum", "minItems", "maxItems", "pattern") if key in node}
        if "enum" in node:
            limits["enum"] = node["enum"]
        if limits and prefix:
            out[prefix] = limits
        for key, child in (node.get("properties") or {}).items():
            walk(child, f"{prefix}.{key}" if prefix else str(key), seen)
        if isinstance(node.get("items"), dict):
            walk(node["items"], f"{prefix}[]", seen)

    walk(schema, "", frozenset())
    return out


@config_app.command("show")
def config_show(project: str = PROJECT_OPTION) -> None:
    """Every setting in force, where each value comes from (default, or project/user when it was changed) and what the schema allows."""
    import yaml

    from dridh.config.dridh_yaml import CONFIG_FILENAME, DridhConfig, load_config, user_config_path

    workspace = _workspace(project)
    path = workspace.root / CONFIG_FILENAME
    config = load_config(path)
    project_set = set(_dotted(yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else {}))
    user_path = user_config_path()
    user_set = set(_dotted(yaml.safe_load(user_path.read_text(encoding="utf-8")) if user_path.is_file() else {}))
    limits = _schema_limits(DridhConfig.model_json_schema())
    # what the schema itself says; the workspace's own identity (name, mode...) has no default, so it is judged by its file
    defaults = _dotted(DridhConfig.model_validate({"workspace": config.workspace.model_dump(mode="json")}).model_dump(mode="json"))

    def source_of(key: str, value: Any) -> str:
        # `dridh init` writes every value to the project file, so being in a file proves nothing: a value is "project" or "user"
        # only when it differs from the schema's default and that file is where it was set.
        if not key.startswith("workspace.") and key in defaults and value == defaults[key]:
            return "default"
        if key in project_set or any(k.startswith(key + ".") for k in project_set):
            return "project"
        if key in user_set or any(k.startswith(key + ".") for k in user_set):
            return "user"
        return "default"

    from dridh.config.setting_help import help_for

    def said(key: str) -> dict[str, str]:  # what the setting is for, in words (the panels show it instead of the key)
        explained = help_for(key)
        return {"area": explained.area, "name": explained.name, "purpose": explained.purpose} if explained else {}

    values = [{"key": key, "value": value, "source": source_of(key, value), **limits.get(key, {}), **said(key)}
              for key, value in sorted(_dotted(config.model_dump(mode="json")).items())]
    _emit({"project_file": str(path), "project_file_exists": path.is_file(),
           "user_file": str(user_path), "user_file_exists": user_path.is_file(),
           "settings": config.model_dump(mode="json"), "values": values})


@config_app.command("get")
def config_get(key: str = typer.Argument(..., help="A dotted setting, for example research.budget.max_total_tokens."),
               project: str = PROJECT_OPTION) -> None:
    """One setting's value, as it is in force."""
    from dridh.config.dridh_yaml import CONFIG_FILENAME, load_config

    workspace = _workspace(project)
    value: Any = load_config(workspace.root / CONFIG_FILENAME).model_dump(mode="json")
    for part in key.split("."):
        if not isinstance(value, dict) or part not in value:
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"No setting named {key}.",
                             recovery="Run dridh config show to list every setting.")
        value = value[part]
    _emit({"key": key, "value": value})


@config_app.command("edit")
def config_edit(user: bool = typer.Option(False, "--user", help="Edit your own settings file instead of the project's."),
                project: str = PROJECT_OPTION) -> None:
    """Open the settings file in your editor ($VISUAL or $EDITOR), and validate it when you save. An invalid file is
    kept for you to fix, with the previous one beside it as .bak."""
    import os
    import shlex
    import shutil
    import subprocess

    import yaml

    from dridh.config.dridh_yaml import CONFIG_FILENAME, UserConfig, load_config, user_config_path

    workspace = _workspace(project)
    path = user_config_path() if user else workspace.root / CONFIG_FILENAME
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}\n" if user else load_config(workspace.root / CONFIG_FILENAME).model_dump_json(indent=2) + "\n", encoding="utf-8")
    backup = path.with_name(path.name + ".bak")
    shutil.copy2(path, backup)
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ("notepad" if os.name == "nt" else "vi")
    code = subprocess.run([*shlex.split(editor), str(path)], check=False).returncode
    if code != 0:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The editor exited with an error; the file was not checked.",
                         details=(editor, str(code)))
    try:
        text = path.read_text(encoding="utf-8")
        if user:
            UserConfig.model_validate(yaml.safe_load(text) or {})
        else:
            load_config(path)
    except Exception as exc:  # noqa: BLE001 - any invalid setting is reported, not raised as a crash
        raise DridhError(ErrorCode.VALIDATION_FAILED,
                         "The settings are not valid. The file was kept for you to fix; the previous one is the .bak beside it.",
                         details=(str(exc)[:600],)) from None
    _emit({"ok": True, "file": str(path), "backup": str(backup), "validated": True})


def _settings_schema() -> dict[str, dict[str, Any]]:
    """Each project setting's own JSON-schema entry, by its dotted key (nested sections followed through $ref)."""
    from dridh.config.dridh_yaml import DridhConfig

    schema = DridhConfig.model_json_schema()
    definitions = schema.get("$defs", {})
    found: dict[str, dict[str, Any]] = {}

    def walk(node: dict[str, Any], prefix: str) -> None:
        for name, spec in (node.get("properties") or {}).items():
            ref = spec.get("$ref") or ((spec.get("allOf") or [{}])[0]).get("$ref")
            if ref:
                walk(definitions[ref.split("/")[-1]], f"{prefix}{name}.")
            else:
                found[f"{prefix}{name}"] = spec

    walk(schema, "")
    return found


# Settings a person changes in the chat (\"Change a setting\"): never a key or a credential, which have their own screen.
SECRET_SETTING_PARTS = ("key", "keys", "api_key", "token", "secret", "password", "credential", "credentials", "credentials_env")


@config_app.command("set")
def config_set(key: str = typer.Argument(..., help="A dotted setting, for example research.budget.max_total_tokens."),
               value: str = typer.Argument(..., help="Its new value (a number, true/false, a word or a list as YAML)."),
               user: bool = typer.Option(False, "--user", help="Change your own settings file instead of the project's."),
               scope: str = typer.Option("project", "--scope", help="project (this project) or user (all your projects)."),
               project: str = PROJECT_OPTION) -> None:
    """Change one setting, validated by the same schema as the file. The previous file is kept as .bak, the new one written
    at once (never half). A key or a credential is never a setting here: those are set on OpenCode's own key screen."""
    import os

    import yaml

    from dridh.approvals.human_approval import refuse_agent_session
    from dridh.config.dridh_yaml import CONFIG_FILENAME, DridhConfig, UserConfig, load_config, user_config_path

    refuse_agent_session()
    if scope not in ("project", "user"):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The scope is project or user.", details=(scope,))
    user = user or scope == "user"
    parts = [part for part in key.strip().split(".") if part]
    if not parts or any(part.lower() in SECRET_SETTING_PARTS or part.lower().endswith(("_key", "_token", "_secret")) for part in parts):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} cannot be changed here.",
                         recovery="Keys are set on OpenCode's own key screen (Integrations), never as a setting.")
    if parts[0] == "workspace":
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The workspace's own identity is not a setting.")
    workspace = _workspace(project)
    path = user_config_path() if user else workspace.root / CONFIG_FILENAME
    current = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.is_file() else {}
    known = _dotted((UserConfig() if user else DridhConfig.model_validate(load_config(workspace.root / CONFIG_FILENAME).model_dump())).model_dump(mode="json"))
    if key not in known and not any(name.startswith(key + ".") for name in known):
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No setting named {key}.", recovery="/dridh-actions lists every setting you can change.")
    try:
        parsed = yaml.safe_load(value)
    except yaml.YAMLError:
        parsed = value
    spec = _settings_schema().get(key) or {}
    kinds = {item.get("type") for item in spec.get("anyOf", [])} | {spec.get("type")}
    if "array" in kinds and isinstance(parsed, str):  # "a, b" from a form: a list of its words
        parsed = [word.strip() for word in parsed.split(",") if word.strip()]
    before = known.get(key)
    node = current
    for part in parts[:-1]:
        child = node.get(part)
        if child is None:
            child = node[part] = {}
        if not isinstance(child, dict):
            raise DridhError(ErrorCode.VALIDATION_FAILED, f"{key} is inside a value that is not a section.")
        node = child
    node[parts[-1]] = parsed
    try:
        if user:
            UserConfig.model_validate(current)
        else:
            DridhConfig.model_validate(current)
    except Exception as exc:  # noqa: BLE001 - the schema's own words, nothing written
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"{value!r} is not a valid {key}. Nothing was changed.", details=(str(exc)[:600],)) from None
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = path.with_name(path.name + ".bak")
    if path.is_file():
        backup.write_bytes(path.read_bytes())
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(yaml.safe_dump(current, sort_keys=False), encoding="utf-8")
    if user:
        os.chmod(temporary, 0o600)
    os.replace(temporary, path)
    from dridh.config.setting_help import help_for

    explained = help_for(key)
    _emit({"ok": True, "key": key, "name": explained.name if explained else key, "from": before, "to": parsed, "file": str(path),
           "backup": str(backup) if backup.is_file() else None, "scope": "user" if user else "project"})


quality_app = typer.Typer(
    help="The engineering checks: what the Executor enforced, what it measured, and the exceptions a person accepts.",
    no_args_is_help=True)
app.add_typer(quality_app, name="quality")


def _engineering_finding(connection: Any, workspace_id: str, finding_id: str) -> dict[str, Any] | None:
    """One finding by its stable ID, from the recorded evidence: a story attempt's checks or the feature-wide gate."""
    import json

    for row in connection.execute("SELECT story_id, evidence_json FROM story_attempt WHERE workspace_id=? AND evidence_json LIKE ? "
                                  "ORDER BY started_at DESC LIMIT 20", (workspace_id, f"%{finding_id}%")):
        evidence = json.loads(row["evidence_json"] or "{}")
        for check, value in (evidence.get("engineering") or {}).items():
            for item in (value or {}).get("findings") or []:
                if str(item).startswith(f"{finding_id} "):
                    return {"id": finding_id, "check": check, "message": str(item)[len(finding_id) + 1:],
                            "story_id": row["story_id"], "source": "story attempt"}
    for row in connection.execute("SELECT story_id, evidence_json FROM story_gate WHERE workspace_id=? AND gate='FEATURE_ENGINEERING' "
                                  "ORDER BY recorded_at DESC LIMIT 5", (workspace_id,)):
        evidence = json.loads(row["evidence_json"] or "{}")
        for item in evidence.get("findings") or []:
            if item.get("id") == finding_id:
                return {**item, "story_id": row["story_id"], "source": "feature-wide scan"}
    return None


@quality_app.command("accept")
def quality_accept(
    finding_id: str = typer.Argument(..., help="The finding's ID (ENG-...), as the panels or `dridh quality findings` show it."),
    reviewer: str = typer.Option(..., "--reviewer", help="Your name, recorded as attribution."),
    reason: str = typer.Option(..., "--reason", help="Why this finding is accepted."),
    scope: str = typer.Option("feature", "--scope", help="story or feature: what the exception covers."),
    expires: str = typer.Option(..., "--expires", help="The date it ends (YYYY-MM-DD); after it, the finding fails again."),
    project: str = PROJECT_OPTION,
) -> None:
    """Accept one engineering finding until a date. Human only: asks for a confirmation naming it."""
    from datetime import date

    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()
    if scope not in ("story", "feature"):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The scope is story or feature.", details=(scope,))
    try:
        until = date.fromisoformat(expires)
    except ValueError:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The expiry is a date (YYYY-MM-DD).", details=(expires,)) from None
    if until <= date.today() or not reason.strip():
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The exception needs a reason and a future expiry.")
    workspace = _workspace(project)
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        finding = _engineering_finding(store.read(), workspace.workspace_id, finding_id)
    if finding is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"No recorded finding has the ID {finding_id}.",
                         recovery="Run the engineering checks first, or read the ID from the panels.")
    _confirm(f"accept {finding_id} until {expires}",
             f"Accepting {finding_id} ({finding.get('check', 'engineering')}) until {expires} · scope {scope}\n"
             f"What is accepted: {str(finding.get('message'))[:400]}\nReason: {reason.strip()}\n"
             "Other people will see this exception on the finding, and it fails again after the date.")
    with StateStore(workspace.state_db, workspace.workspace_id) as store, store.transaction() as connection:
        from dridh.engineering import exceptions

        recorded = exceptions.accept(connection, workspace.workspace_id, finding_id=finding_id, reviewer=reviewer,
                                     reason=reason, scope=scope, expires=expires, evidence_sha256=finding.get("evidence_sha256"))
    _emit(recorded)


@quality_app.command("exceptions")
def quality_exceptions(project: str = PROJECT_OPTION) -> None:
    """Every engineering exception recorded, with whether it is still in force."""
    from dridh.engineering import exceptions

    workspace = _workspace(project)
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        subjects = [row[0] for row in store.read().execute(
            "SELECT DISTINCT subject_id FROM human_decision WHERE workspace_id=? AND decision_type=? AND subject_kind=?",
            (workspace.workspace_id, exceptions.DECISION_TYPE, exceptions.SUBJECT_KIND))]
        found = [exceptions.state(store.read(), workspace.workspace_id, subject) for subject in subjects]
    _emit([item for item in found if item is not None])


@quality_app.command("findings")
def quality_findings(project: str = PROJECT_OPTION) -> None:
    """The latest feature-wide findings and the per-story findings in the recorded evidence."""
    import json

    workspace = _workspace(project)
    with StateStore(workspace.state_db, workspace.workspace_id) as store:
        gate = store.read().execute("SELECT story_id, status, evidence_json, recorded_at FROM story_gate WHERE workspace_id=? "
                                    "AND gate='FEATURE_ENGINEERING' ORDER BY recorded_at DESC LIMIT 1", (workspace.workspace_id,)).fetchone()
        stories: dict[str, list[str]] = {}
        for row in store.read().execute("SELECT story_id, evidence_json FROM story_attempt WHERE workspace_id=? ORDER BY started_at DESC LIMIT 50",
                                        (workspace.workspace_id,)):
            for check in (json.loads(row["evidence_json"] or "{}").get("engineering") or {}).values():
                for item in (check or {}).get("findings") or []:
                    stories.setdefault(row["story_id"], []).append(str(item)[:300])
    _emit({"feature": ({k: gate[k] for k in ("story_id", "status", "recorded_at")} | {"evidence": json.loads(gate["evidence_json"] or "{}")}) if gate else None,
           "stories": {key: items[:20] for key, items in stories.items()}})


searxng_app = typer.Typer(help="Dridh's own SearXNG: web search without setup (127.0.0.1 only; Docker, or a native install).",
                          no_args_is_help=True)
app.add_typer(searxng_app, name="searxng")


@searxng_app.command("install")
def searxng_install(native: bool = typer.Option(False, "--native", help="Install it natively, without Docker.")) -> None:
    """Prepare it ahead of the first web search: the pinned Docker image, or the pinned source natively."""
    from dridh.research import searxng_local

    _emit(searxng_local.install(native=native), "searxng")


@searxng_app.command("start")
def searxng_start() -> None:
    """Start it now (a web search also starts it); it stops by itself after 30 idle minutes."""
    from dridh.research import searxng_local

    url = searxng_local.ensure_running()
    _emit({**searxng_local.status(), "detail": f"Dridh's SearXNG is answering at {url}."}, "searxng")


@searxng_app.command("stop")
def searxng_stop() -> None:
    """Stop it; the next web search starts it again."""
    from dridh.research import searxng_local

    _emit({**searxng_local.stop(), "detail": "Dridh's SearXNG is stopped; the next web search starts it again."}, "searxng")


@searxng_app.command("status")
def searxng_status() -> None:
    """How it would run here (Docker or native), whether it is ready, and whether it is running."""
    from dridh.research import searxng_local

    _emit(searxng_local.status(), "searxng")


@searxng_app.command("first-run")
def searxng_first_run(again: bool = typer.Option(False, "--again", help="Check again even if it worked before."),
                      project: str = PROJECT_OPTION) -> None:
    """At the first health check: start the project's web search if needed and run one real search (nothing about the
    project), so research can search the web from the start, or say what to do."""
    from dridh.research import searxng_local

    _emit(searxng_local.first_run(_workspace(project), again=again), "searxng-first-run")


@searxng_app.command("watch", hidden=True)
def searxng_watch() -> None:
    """Run by Dridh beside its SearXNG: stops it once it has been idle, then exits."""
    from dridh.research import searxng_local

    searxng_local.watch()


def _jev_human_only() -> None:
    """Changing the provider changes where project summaries are sent, so only a person at a terminal does it."""
    from dridh.approvals.human_approval import refuse_agent_session

    refuse_agent_session()


def _jev_spec(project: str, name: str | None):  # type: ignore[no-untyped-def]
    from dridh.jev import providers

    workspace = _workspace(project)
    listed = providers.specs(workspace)
    if name is None:
        return workspace, listed
    chosen = [spec for spec in listed if spec.name == name]
    if not chosen:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"'{name}' is not a configured Jev provider.",
                         details=(f"configured: {', '.join(spec.name for spec in listed)}",))
    return workspace, chosen


@jev_app.command("status")
def jev_status(project: str = PROJECT_OPTION) -> None:
    """The providers in priority order, whether each one's key is set, and how each last answered."""
    from dridh.jev import providers

    _emit(providers.status(_workspace(project)), "jev-status")


@jev_app.command("first-run")
def jev_first_run(again: bool = typer.Option(False, "--again", help="Look again even if this project was set up or asked before."),
                  project: str = PROJECT_OPTION) -> None:
    """At the first health check: set Jev up from what already works here (a SystemOne key that answers is saved), or
    say what was found so the panel can ask the person, once. Sends only sample text, never project data."""
    from dridh.jev import providers

    _emit(providers.first_run(_workspace(project), again=again), "jev-first-run")


@jev_app.command("check")
def jev_check(provider: str | None = typer.Option(None, "--provider", help="Test only this one."), project: str = PROJECT_OPTION) -> None:
    """Send each provider a tiny sample question (no project data) and say whether it answers."""
    from dridh.jev import providers

    _workspace_value, chosen = _jev_spec(project, provider)
    results = [providers.probe(spec) for spec in chosen]
    for spec, result in zip(chosen, results, strict=True):
        providers.record_probe(_workspace_value, spec, result)  # status shows "passed" or "refused" from now on
    _emit({"ok": True, "passed": all(item["ok"] for item in results), "results": results}, "jev-check")


@jev_app.command("models")
def jev_models(
    provider: str | None = typer.Option(None, "--provider", help="A configured provider."),
    preset: str | None = typer.Option(None, "--preset", help="Or a provider not saved yet: opencode, openrouter, litellm, ollama or custom."),
    base_url: str | None = typer.Option(None, "--base-url"),
    key_env: str | None = typer.Option(None, "--key-env", help="NAME of the environment variable that holds the key."),
    no_key_env: bool = typer.Option(False, "--no-key-env", help="Use no environment variable (a saved key, or no key)."),
    contains: str = typer.Option("", "--contains", help="Only models whose name has this text."),
    project: str = PROJECT_OPTION,
) -> None:
    """The models a provider offers (OpenRouter, LiteLLM, Ollama...). SystemOne publishes no list."""
    from pydantic import ValidationError

    from dridh.jev import providers

    if preset:
        try:
            spec = providers.draft_spec(preset, base_url=base_url, key_env="" if no_key_env else key_env)
        except ValidationError as exc:
            raise DridhError(ErrorCode.CONFIGURATION_ERROR, "That provider setting is not valid.", details=(providers.describe(exc)[:300],)) from None
    else:
        spec = _jev_spec(project, provider)[1][0]
    listing = providers.list_models(spec)
    listing["models"] = [m for m in listing["models"] if contains.lower() in m["id"].lower()]
    _emit({"provider": spec.name, **listing})


@jev_app.command("setup")
def jev_setup(project: str = PROJECT_OPTION) -> None:
    """Guided setup: choose where Jev's advice comes from, pick a model, test it and save. Asks for the NAME of the key's variable, never the key."""
    from dridh.jev import wizard

    _jev_human_only()
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Guided setup needs a terminal.",
                         recovery="Use `dridh jev add --preset openrouter --model <name>` in scripts.")
    io = wizard.IO(say=typer.echo, ask=lambda prompt, default: typer.prompt(prompt, default=default if default is not None else "", show_default=bool(default)))
    _emit(wizard.run(_workspace(project), io))


JEV_KINDS = {"decision": "systemone", "chat": "openai_compatible", "auto": "auto", "systemone": "systemone",
             "openai_compatible": "openai_compatible"}


@jev_app.command("add")
def jev_add(
    preset: str = typer.Option(..., "--preset", help="opencode, openrouter, litellm, ollama or custom."),
    model: str = typer.Option(..., "--model", help="The model name (`dridh jev models` lists them)."),
    name: str | None = typer.Option(None, "--name", help="Default: the preset's name."),
    base_url: str | None = typer.Option(None, "--base-url", help="Required for custom; optional for the others. A pasted endpoint path is removed."),
    kind: str | None = typer.Option(None, "--kind", help="decision (typed answers with probabilities), chat (advice only) or auto "
                                                         "(test which it is). Default: the preset's; auto for custom."),
    path: str | None = typer.Option(None, "--path", help="Where a decision model answers under the address. "
                                                         "Default: /inference/systemone/v1/systemone. Not for chat models."),
    key_env: str | None = typer.Option(None, "--key-env", help="NAME of the environment variable that holds the key. Give an empty value (or --no-key-env) for none."),
    no_key_env: bool = typer.Option(False, "--no-key-env", help="Use no environment variable: a saved key (`dridh jev key`) or no key."),
    fallback: bool = typer.Option(False, "--fallback", help="Add as a fallback instead of the first choice."),
    test: bool = typer.Option(True, "--test/--no-test", help="Test before saving (sample text only)."),
    test_only: bool = typer.Option(False, "--test-only", help="Test and report; save nothing."),
    project: str = PROJECT_OPTION,
) -> None:
    """Add or replace a provider without prompts (for scripts). The key is set separately with `dridh jev key NAME`."""
    from pydantic import ValidationError

    from dridh.config.dridh_yaml import JevProviderConfig
    from dridh.jev import providers

    _jev_human_only()
    if no_key_env:
        key_env = ""
    if kind is not None and kind not in JEV_KINDS:
        raise DridhError(ErrorCode.VALIDATION_FAILED, f"Unknown kind '{kind}'.", details=("choose decision, chat or auto",))
    try:
        spec = providers.draft_spec(preset, base_url=base_url, model=model, key_env=key_env, name=name,
                                    kind=JEV_KINDS[kind] if kind else None, path=path)
    except ValidationError as exc:
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, "That provider setting is not valid.", details=(providers.describe(exc)[:300],)) from None
    if spec.kind == "auto" and not (test or test_only):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Without a test Dridh cannot tell whether this is a decision or a chat model.",
                         recovery="Give --kind decision or --kind chat, or let it test.")
    from dataclasses import replace as _replace

    from dridh.config.dridh_yaml import load_user_config

    known = {item.name: item for item in providers.specs(_workspace(project))}
    if spec.name in known and known[spec.name].api_key_ref and not known[spec.name].key_saved:  # a key set in dridh.yaml
        spec = _replace(spec, api_key_ref=known[spec.name].api_key_ref, key_from=known[spec.name].key_from)
    elif load_user_config().jev.keys.get(spec.name):  # the key saved for this provider name wins over key_env
        spec = _replace(spec, api_key_ref=load_user_config().jev.keys[spec.name], key_from="user", key_saved=True)
    workspace = _workspace(project)
    result = providers.probe(spec) if (test or test_only) else None
    if test_only:
        _emit({"ok": True, "passed": bool(result and result["ok"]), "saved": False, "test": result})
        return
    if result is not None and not result["ok"]:
        raise DridhError(ErrorCode.JEV_UNAVAILABLE, f"Not saved: the test failed. {result['detail']}", recovery="Fix it and run the command again, or add --no-test.")
    chosen_kind = (result or {}).get("detected_kind") or spec.kind
    try:
        config = JevProviderConfig(name=spec.name, kind=chosen_kind, base_url=spec.base_url or "", model=spec.model, key_env=spec.key_env,
                                   path=spec.path if chosen_kind == "systemone" else None)
    except ValueError as exc:
        raise DridhError(ErrorCode.CONFIGURATION_ERROR, "That provider setting is not valid.", details=(providers.describe(exc)[:300],)) from None
    saved = providers.upsert(workspace, config, first=not fallback)
    _emit({"ok": True, "test": result, "providers": [item.public() for item in saved]})


@jev_app.command("key")
def jev_key(
    name: str = typer.Argument(..., help="The provider's name."),
    env: str | None = typer.Option(None, "--env", help="Read the key from this environment variable instead of saving it."),
    file: str | None = typer.Option(None, "--file", help="Read the key from this file instead of saving it."),
    clear: bool = typer.Option(False, "--clear", help="Forget the saved key."),
) -> None:
    """Save a provider's key in your own settings file (~/.config/dridh/dridh.yaml, readable only by you), for every
    project. The key is read from the terminal without showing it, or from standard input; never from the command line."""
    import getpass

    from dridh.jev import providers

    _jev_human_only()
    if clear:
        path = providers.clear_key(name)
        _emit({"ok": True, "provider": name, "saved_in": str(path), "key": "cleared"})
        return
    if env and file:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "Give --env or --file, not both.")
    if env:
        reference = f"{{env:{env}}}"
    elif file:
        reference = f"{{file:{file}}}"
    else:
        reference = getpass.getpass(f"Key for {name} (not shown): ") if sys.stdin.isatty() else sys.stdin.readline()
        reference = reference.strip()
        if not reference:
            raise DridhError(ErrorCode.VALIDATION_FAILED, "No key was given.")
    try:
        path = providers.set_key(name, reference)
    except ValueError as exc:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That is not a usable key.", details=(providers.describe(exc)[:200],)) from None
    _emit({"ok": True, "provider": name, "saved_in": str(path),
           "key": "reference saved" if env or file else "saved (not shown)"})


@jev_app.command("use")
def jev_use(name: str, model: str | None = typer.Option(None, "--model", help="Switch to this model too."), project: str = PROJECT_OPTION) -> None:
    """Make an already-configured provider the first choice."""
    from dridh.jev import providers

    _jev_human_only()
    providers.select(_workspace(project), name, model=model)
    _emit(providers.status(_workspace(project)), "jev-status")


@jev_app.command("remove")
def jev_remove(name: str, project: str = PROJECT_OPTION) -> None:
    """Remove a provider from the list."""
    from dridh.jev import providers

    _jev_human_only()
    providers.remove(_workspace(project), name)
    _emit(providers.status(_workspace(project)), "jev-status")


automation_app = typer.Typer(
    help="Post-approval automation: after you approve the Use Cases and the Technical Design, Dridh plans, runs and "
         "releases routine work itself (workflow.automation.mode: post_approval). Off by default.",
    no_args_is_help=True)
app.add_typer(automation_app, name="automation")


REPORT_ARGUMENT = typer.Argument(..., exists=True, dir_okay=False, help="A pilot report (JSON).")
CORPUS_OPTION = typer.Option(None, "--corpus", exists=True, file_okay=False,
                             help="Prepared scenario workspaces to run instead of the shipped corpus (each with pilot-scenario.json).")
PILOT_OUTPUT_OPTION = typer.Option(Path("dridh-pilot-report.json"), "--output", help="Where to write the report.")


def _supervisor(project: str):  # type: ignore[no-untyped-def]
    from dridh.automation.supervisor import AutomationSupervisor

    return AutomationSupervisor(_workspace(project))


def _feature_id(project: str, feature: str) -> str:
    from dridh.coordinator.lifecycle import FeatureLifecycle

    return FeatureLifecycle(_workspace(project)).status(feature)["feature"]["id"]


@automation_app.command("status")
def automation_status(project: str = PROJECT_OPTION) -> None:
    """Mode, qualification, the supervisor's jobs and the latest DRIDH-AUTO decisions."""
    _emit(_supervisor(project).status())


@automation_app.command("run")
def automation_run(
    once: bool = typer.Option(False, "--once", help="Do one pass and exit (for scripts and tests)."),
    poll: float = typer.Option(30.0, "--poll", min=1.0, help="Seconds between passes."),
    project: str = PROJECT_OPTION,
) -> None:
    """Run the supervisor in the foreground (Ctrl-C stops it). It acts only in post_approval mode with a valid qualification."""
    supervisor = _supervisor(project)
    if once:
        result = supervisor.tick()
        supervisor.release_leadership()
        _emit(result)
        return
    supervisor.run_forever(poll_seconds=poll)


@automation_app.command("pause")
def automation_pause(feature: str, project: str = PROJECT_OPTION) -> None:
    """Stop launching new automatic work for a feature; running work finishes its current step."""
    _supervisor(project).control(_feature_id(project, feature), "FEATURE_PAUSED", actor=_operator())
    _emit({"ok": True, "feature": feature, "automation": "PAUSED"})


@automation_app.command("resume")
def automation_resume(feature: str, project: str = PROJECT_OPTION) -> None:
    """Resume automatic work for a paused feature (a stopped one stays stopped)."""
    supervisor = _supervisor(project)
    feature_id = _feature_id(project, feature)
    if supervisor.feature_control(feature_id) == "STOPPED":
        raise DridhError(ErrorCode.INVALID_TRANSITION, "Automation was stopped for this feature; continue it manually.")
    supervisor.control(feature_id, "FEATURE_RESUMED", actor=_operator())
    _emit({"ok": True, "feature": feature, "automation": "ACTIVE"})


@automation_app.command("stop")
def automation_stop(feature: str, project: str = PROJECT_OPTION) -> None:
    """Stop automation for a feature for good, and stop its active run. Its history and approvals are kept."""
    from dridh.executor.controller import ExecutionController

    supervisor = _supervisor(project)
    feature_id = _feature_id(project, feature)
    supervisor.control(feature_id, "FEATURE_STOPPED", actor=_operator())
    run = supervisor._latest_run(feature_id)  # noqa: SLF001
    if run and run["status"] in ("RUNNING", "PAUSED"):
        ExecutionController(_workspace(project)).stop(run["id"], actor=_operator())
    _emit({"ok": True, "feature": feature, "automation": "STOPPED"})


@automation_app.command("notifications")
def automation_notifications(
    all_: bool = typer.Option(False, "--all", help="Include acknowledged notifications."),
    acknowledge: str = typer.Option("", "--ack", help="Acknowledge one notification by ID."),
    project: str = PROJECT_OPTION,
) -> None:
    """The durable notification inbox (stops, holds and decisions automation needs from you)."""
    from dridh.notifications import inbox

    workspace = _workspace(project)
    if acknowledge:
        inbox.acknowledge(workspace, acknowledge)
    _emit({"notifications": inbox.inbox(workspace, include_acknowledged=all_)})


@automation_app.command("qualify")
def automation_qualify(report: Path = REPORT_ARGUMENT, project: str = PROJECT_OPTION) -> None:
    """Import a pilot report. A passing one waits for your sign-off (`dridh automation signoff`)."""
    from dridh.automation.qualification import import_report

    _emit(import_report(_workspace(project), json.loads(report.read_text(encoding="utf-8"))))


@automation_app.command("signoff")
def automation_signoff(
    qualification_id: str,
    reviewer: str = typer.Option(..., "--reviewer", help="Your name, recorded with the sign-off."),
    project: str = PROJECT_OPTION,
) -> None:
    """Sign off a passing qualification report (QUALIFICATION_SIGNOFF). Needs your confirmation."""
    from dridh.automation.qualification import sign_off, signoff_challenge

    workspace = _workspace(project)
    challenge = signoff_challenge(workspace, qualification_id)
    _confirm(challenge["confirmation"], challenge["summary"])
    _emit(sign_off(workspace, qualification_id, reviewer=reviewer))


@automation_app.command("dependency")
def automation_dependency(
    run_id: str,
    story_id: str,
    reviewer: str = typer.Option("", "--reviewer", help="Your name, recorded with the decision. Without it the diff is only shown."),
    reject: bool = typer.Option(False, "--reject", help="Reject the dependency change instead of approving it."),
    project: str = PROJECT_OPTION,
) -> None:
    """Show a story's pending dependency change, or decide it (DEPENDENCY_APPROVAL). Deciding needs your confirmation."""
    from dridh.automation import dependencies

    workspace = _workspace(project)
    item = dependencies.pending(workspace, run_id, story_id)
    if item is None:
        raise DridhError(ErrorCode.INVALID_TRANSITION, f"No dependency change of {story_id} is waiting for review.")
    if not reviewer:
        _emit({k: item[k] for k in ("run_id", "story_id", "paths", "diff_sha256", "diff")})
        return
    verdict = "REJECTED" if reject else "APPROVED"
    _confirm(f"{'REJECT' if reject else 'APPROVE'} {story_id} {item['diff_sha256'][:12]}",
             f"{verdict.title()} the dependency change of {story_id} ({', '.join(item['paths'][:5])}, diff SHA-256 {item['diff_sha256']}).")
    _emit(dependencies.approve(workspace, run_id, story_id, reviewer=reviewer, decision=verdict))


@automation_app.command("pilot")
def automation_pilot(
    corpus: Path | None = CORPUS_OPTION,
    output: Path = PILOT_OUTPUT_OPTION,
    project: str = PROJECT_OPTION,
) -> None:
    """Run the live-model qualification pilot over the shipped scenario corpus and write its report.

    Uses your configured models and Docker, and costs tokens (about 20-45 minutes and 60k-150k tokens; capped by
    workflow.automation.qualification). Import the report with `dridh automation qualify`, then sign it off yourself."""
    from dridh.automation.pilot import run_pilot

    _emit(run_pilot(_workspace(project), corpus, output))


from dridh.cli.research_cli import research_app  # noqa: E402

app.add_typer(research_app, name="research")


@ui_app.command("research")
def ui_research(project: str = PROJECT_OPTION) -> None:
    """Every research session's status and what this installation can research, for the panels (§8.4)."""
    from dridh.research import sessions
    from dridh.state.store import StateStore as _Store
    from dridh.ui.state import dump

    info = _workspace(project)
    with _Store(info.state_db, info.workspace_id) as store:
        typer.echo(dump({"sessions": sessions.list_sessions(store.read()), "capabilities": sessions.capabilities(info)}))


@ui_app.command("research-view")
def ui_research_view(session: str = typer.Argument(...), project: str = PROJECT_OPTION) -> None:
    """Everything both panels show about one research session, built once so they show the same thing: what needs
    the person (with the one action that answers it), what is happening now, progress by sub-question, findings,
    sources, budget, recent activity and files."""
    from dridh.research import view
    from dridh.state.store import StateStore as _Store
    from dridh.ui.state import dump

    info = _workspace(project)
    with _Store(info.state_db, info.workspace_id) as store:
        typer.echo(dump(view.build(store.read(), info, session)))


@ui_app.command("stamp")
def ui_stamp(project: str = PROJECT_OPTION) -> None:
    """A short value that changes when research or the ledger changes. The panels check it every second or two and
    reload their view only when it changed."""
    from dridh.research import view
    from dridh.state import stamp as stamp_file
    from dridh.state.store import StateStore as _Store

    info = _workspace(project)
    recorded = stamp_file.read(info.root)  # the file Dridh writes on every change: the same value, no database read
    if recorded:
        typer.echo(json.dumps({"stamp": recorded}))
        return
    with _Store(info.state_db, info.workspace_id) as store:
        value = view.stamp(store.read())
        stamp_file.write(info.root, store.read())
        typer.echo(json.dumps({"stamp": value}))


@ui_app.command("research-dossier")
def ui_research_dossier(session: str = typer.Argument(...),
                        width: int | None = typer.Option(None, "--width", min=20, help="columns a diagram drawn as text may take"),
                        project: str = PROJECT_OPTION) -> None:
    """A session's latest dossier for the panels' reader: its text, status, staleness and the decision commands."""
    from dridh.research import dossier as dossiers
    from dridh.research import sessions
    from dridh.state.store import StateStore as _Store
    from dridh.ui.state import dump

    info = _workspace(project)
    with _Store(info.state_db, info.workspace_id) as store:
        connection = store.read()
        latest = dossiers.latest_dossier(connection, session)
        status = sessions.status(connection, session, info)
        from dridh.research import report as _reports

        written = _reports.latest(connection, session, latest["revision"]) if latest else None
        older = _reports.latest(connection, session) if latest and written is None else None
    # A report written for an older dossier revision is never shown as this one's: the reader says so instead.
    report_note = (f"The report was written from dossier revision {older['dossier_revision']}; none has been written for "
                   f"revision {latest['revision']} yet, so read the dossier." if older else "")
    text = (info.project_root / latest["path"]).read_text(encoding="utf-8") if latest and (info.project_root / latest["path"]).is_file() else ""
    if text:  # Jev's advice follows the dossier as its own section; the decision still binds only the dossier file
        from dridh.research import review as _review

        text += _review.review_markdown(status.get("review"))
    sections = [{"title": line.lstrip("#").strip(), "level": len(line) - len(line.lstrip("#")), "line": number}
                for number, line in enumerate(text.splitlines(), start=1) if line.startswith("#")]
    commands = ([f"dridh research approve {session} --reviewer <your name>",
                 f"dridh research request-changes {session} --reviewer <your name> --reason \"...\"",
                 f"dridh research reject {session} --reviewer <your name> --reason \"...\""]
                if latest and latest["status"] == "IN_REVIEW" else [])
    from dridh.ui.mermaid import render_markdown

    display, drawn, kept = render_markdown(text, width)  # the terminal reader: Mermaid drawn as text, as for feature documents
    report_text = ""
    if written is not None and (info.project_root / written["path"]).is_file():
        report_text = (info.project_root / written["path"]).read_text(encoding="utf-8")
    from dridh.research.report import for_readers

    report_reader = for_readers(report_text) if report_text else ""  # the panels draw no footnotes
    report_display, _, _ = render_markdown(report_reader, width) if report_text else ("", 0, 0)
    report_sections = [{"title": line.lstrip("#").strip(), "level": len(line) - len(line.lstrip("#")), "line": number}
                       for number, line in enumerate(report_reader.splitlines(), start=1) if line.startswith("#")]
    typer.echo(dump({"session": status, "dossier": latest, "text": text, "display": display,
                     "diagrams": {"drawn": drawn, "source_only": kept}, "sections": sections, "commands": commands,
                     "report": written, "report_text": report_text, "report_reader": report_reader, "report_display": report_display,
                     "report_sections": report_sections, "report_note": report_note}))
