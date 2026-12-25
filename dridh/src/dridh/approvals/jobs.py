"""An action a person chose in a chat form, run once in the background with the command line's own code.

The form handler (approval.record, with its secret) queues a row in ``approval_action_job`` and starts a runner process. The
runner reads the job's id on its stdin (never an argument or a variable), claims the row once (QUEUED -> RUNNING), runs the
command the CLI has inside the form's scope (its "Proceed? [y/N]" is the person's answer in the form) and keeps the result,
which the chat shows on a card. The plugin reads the result with ``approval.job``.

An agent cannot queue a job: only approval.record writes the table. A process that claims an existing job only runs what the
person already chose, once.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import subprocess
import sys
import uuid
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import StateStore, utc_now
from dridh.workspace.layout import WorkspaceInfo

RESULT_CHARS = 4000


def queue(info: WorkspaceInfo, *, form_id: str, kind: str, subject: str, answer: str, argv: list[str], then: list[str] | None,
          reviewer: str, title: str) -> dict[str, Any]:
    """Keep the chosen action and start its runner. Returns the job's id (the chat polls it for the result)."""
    job_id = str(uuid.uuid4())
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute(
            "INSERT INTO approval_action_job (id, workspace_id, form_id, kind, subject, answer, argv_json, reviewer, title, status, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'QUEUED', ?)",
            (job_id, info.workspace_id, form_id, kind, subject, answer, json.dumps({"argv": argv, "then": then}), reviewer, title, utc_now()))
    start_runner(info, job_id)
    return {"job": job_id, "status": "QUEUED"}


def start_runner(info: WorkspaceInfo, job_id: str) -> None:
    """A process of its own, so a run or a delivery that takes minutes never holds the bridge call that queued it."""
    log = (info.root / "logs" / f"action-{job_id[:8]}.log")
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as out:
        child = subprocess.Popen([sys.executable, "-m", "dridh.approvals.jobs", str(info.project_root)],  # noqa: S603
                                 stdin=subprocess.PIPE, stdout=out, stderr=subprocess.STDOUT, cwd=info.project_root,
                                 start_new_session=True, env={**os.environ, "DRIDH_OUTPUT": "json"})
    assert child.stdin is not None
    child.stdin.write(job_id.encode() + b"\n")
    child.stdin.close()


def status(info: WorkspaceInfo, job_id: str) -> dict[str, Any]:
    """The job as the chat shows it: queued, running, done or failed, with the command's own result."""
    with StateStore(info.state_db, info.workspace_id) as store:
        row = store.read().execute("SELECT * FROM approval_action_job WHERE id=? AND workspace_id=?", (job_id, info.workspace_id)).fetchone()
    if row is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "There is no such action.", details=(job_id,))
    result = json.loads(row["result_json"]) if row["result_json"] else None
    return {"job": row["id"], "kind": row["kind"], "subject": row["subject"], "answer": row["answer"], "title": row["title"],
            "status": row["status"], "result": result, "started_at": row["started_at"], "finished_at": row["finished_at"]}


def _claim(info: WorkspaceInfo, job_id: str) -> dict[str, Any] | None:
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        claimed = connection.execute("UPDATE approval_action_job SET status='RUNNING', started_at=? WHERE id=? AND workspace_id=? "
                                     "AND status='QUEUED'", (utc_now(), job_id, info.workspace_id)).rowcount
        if claimed != 1:
            return None
        row = connection.execute("SELECT * FROM approval_action_job WHERE id=?", (job_id,)).fetchone()
    return dict(row)


def _finish(info: WorkspaceInfo, job_id: str, status_value: str, result: dict[str, Any]) -> None:
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        connection.execute("UPDATE approval_action_job SET status=?, result_json=?, finished_at=? WHERE id=?",
                           (status_value, json.dumps(result)[:200_000], utc_now(), job_id))


def _update_said(data: Any) -> dict[str, Any]:
    """What an update answered, with the sentence a person reads. Nothing installed is never "done": not newer, work
    running, offline and failed each say so."""
    from dridh.cli.render import _update

    if not isinstance(data, dict) or not data.get("action"):  # switching updates on or off answers with the settings
        return {"ok": True, "data": data}
    said = " ".join(_update(data))
    if data.get("ok") is False:
        return {"ok": False, "data": data, "error": {"code": "EXIT", "message": said}}
    return {"ok": True, "data": data, "said": said}


def run_command(info: WorkspaceInfo, argv: list[str]) -> dict[str, Any]:
    """Run one `dridh` command in this process, inside the form's scope, and return what it printed (JSON) or its error."""
    from typer._click.exceptions import ClickException  # Typer bundles its own click

    from dridh.approvals.human_approval import form_confirmed_scope
    from dridh.cli import render
    from dridh.cli.main import app

    command = typer_command(argv)
    args = list(argv)
    if command is not None and any("--project" in getattr(param, "opts", []) for param in command.params):
        at = args.index("--") if "--" in args else len(args)  # before "--": after it every word is an argument
        args[at:at] = ["--project", str(info.project_root)]
    out = io.StringIO()
    forced = getattr(render, "_FORCED_JSON", False)
    render._FORCED_JSON = True  # noqa: SLF001 - the result is read back, never shown in a terminal
    try:
        with form_confirmed_scope(), contextlib.redirect_stdout(out):
            app(args=args, prog_name="dridh", standalone_mode=False)
        text = out.getvalue().strip()
        try:
            data = json.loads(text) if text else None
            return _update_said(data) if argv[:1] == ["update"] else {"ok": True, "data": data}
        except ValueError:
            return {"ok": True, "text": text[-RESULT_CHARS:]}
    except DridhError as error:
        return {"ok": False, "error": {"code": error.code.value, "message": error.message, "details": list(error.details or ()),
                                       "recovery": error.recovery}}
    except ClickException as error:
        return {"ok": False, "error": {"code": "USAGE", "message": error.format_message()}}
    except SystemExit as exit_:
        text = out.getvalue().strip()
        if not exit_.code:
            return {"ok": True, "text": text[-RESULT_CHARS:]}
        if argv[:1] == ["update"]:
            with contextlib.suppress(ValueError):
                return _update_said(json.loads(text))
        try:
            parsed = json.loads(text.splitlines()[-1]) if text else None
        except ValueError:
            parsed = None
        error = parsed.get("error") if isinstance(parsed, dict) else None
        return {"ok": False, "error": error or {"code": "EXIT", "message": text[-RESULT_CHARS:] or f"exited with {exit_.code}"}}
    finally:
        render._FORCED_JSON = forced  # noqa: SLF001


def typer_command(argv: list[str]) -> Any:
    """The click command the argv names (`execute start` -> the start command of the execute group), or None."""
    import typer

    from dridh.cli.main import app

    command: Any = typer.main.get_command(app)
    for word in argv:
        commands = getattr(command, "commands", None)
        if not commands or word not in commands:
            break
        command = commands[word]
    return None if getattr(command, "commands", None) else command


def run(info: WorkspaceInfo, job_id: str) -> dict[str, Any] | None:
    """Claim the job once and run its command (then the one after it, if the first succeeded). Returns the result, or None
    when the job was not waiting (already claimed or done)."""
    row = _claim(info, job_id)
    if row is None:
        return None
    plan = json.loads(row["argv_json"])
    try:
        result = run_command(info, plan["argv"])
        if result.get("ok") and plan.get("then"):
            result = {"ok": True, "data": result.get("data"), "then": run_command(info, plan["then"])}
            if not result["then"].get("ok"):
                result["ok"] = False
                result["error"] = result["then"].get("error")
    except Exception as error:  # noqa: BLE001 - the card says it failed, with the reason
        result = {"ok": False, "error": {"code": "INTERNAL_ERROR", "message": str(error)[:RESULT_CHARS]}}
    _finish(info, job_id, "DONE" if result.get("ok") else "FAILED", result)
    return result


def main() -> int:
    from dridh.workspace.layout import open_workspace

    project = sys.argv[1] if len(sys.argv) > 1 else os.getcwd()
    job_id = sys.stdin.readline().strip()
    if not job_id:
        return 2
    info = open_workspace(project)
    run(info, job_id)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
