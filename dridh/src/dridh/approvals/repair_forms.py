"""When the workspace cannot be opened: the repair it needs, as one form in the chat.

The usual decision path keeps its records in the project's database, which is exactly what cannot be opened here. So
this path reads only the read-only diagnosis (``workspace.repair.diagnose``), records the form's use in the person's
own state folder (replay protection without the project database), and runs the CLI's own repair command in the
form's confirmed scope, at once: the result is the form's answer. Only the plugin's form handler, with its secret,
reaches it, as for every decision.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dridh.approvals.decisions import Answer, Decision
from dridh.common.errors import DridhError, ErrorCode

KIND = "workspace.repair"
NOT_NOW = "not-now"
BROKEN = ("corrupt_descriptor", "root_mismatch", "corrupt_database", "too_old", "too_new")


def needed(project_root: Path) -> dict[str, Any] | None:
    """The diagnosis when the workspace needs a person's repair (None when it opens, or there is none to repair)."""
    from dridh.workspace import repair

    found = repair.diagnose(project_root)
    if found["verdict"] in BROKEN or (found["verdict"] == "no_workspace" and found.get("next") == "dridh workspace recreate"):
        return found
    try:
        from dridh.state.migrations import read_intent

        database = Path(found["workspace_dir"]) / "state" / "dridh.sqlite"
        if database.is_file() and read_intent(database):
            return {**found, "verdict": "interrupted_upgrade", "why": "An upgrade of this workspace was interrupted after its "
                    "database changed."}
    except Exception:  # noqa: BLE001 - no intent readable is no interrupted upgrade
        pass
    return None


def decision(found: dict[str, Any]) -> Decision:
    verdict = found["verdict"]
    answers, argv = [], {}
    if verdict == "root_mismatch":
        answers += [Answer("relocate", "It is the same project, moved here: point the workspace at this folder")]
        argv["relocate"] = ["workspace", "relocate"]
        answers += [Answer("relocate-unverified", "Move it although Dridh cannot confirm it is the same project")]
        argv["relocate-unverified"] = ["workspace", "relocate", "--accept-unverified"]
    if verdict == "interrupted_upgrade":
        answers += [Answer("continue", "Accept the database as it is now and finish the upgrade")]
        argv["continue"] = ["recovery", "migration", "--continue"]
    if verdict == "too_new":
        answers += [Answer("update", "Update Dridh now (a safe release only)")]
        argv["update"] = ["update"]
    if verdict in ("corrupt_descriptor", "corrupt_database", "too_old", "no_workspace", "root_mismatch", "interrupted_upgrade"):
        answers += [Answer("recreate", "Rebuild the workspace (the old one is backed up and archived, never deleted)")]
        argv["recreate"] = ["workspace", "recreate", "--force"]
    problems = "\n".join(f"- {item}" for item in (found.get("problems") or [])[:4])
    return Decision(KIND, str(found.get("workspace_dir") or "workspace"), "This project's workspace needs a repair",
                    detail=f"**This project's workspace needs a repair**\n\n{found.get('why')}\n\n{problems}".strip(),
                    answers=(*answers, Answer(NOT_NOW, "Not now")), extra={"argv": argv, "offer": False})


def pending(project_root: Path) -> dict[str, Any] | None:
    found = needed(project_root)
    if found is None:
        return None
    from dridh.approvals.pending import _bound

    return {"decisions": [_bound(decision(found), None)], "repair": found["verdict"]}


def _used_path() -> Path:
    base = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    return base / "dridh" / "repair-forms.json"


def _use_once(form_id: str) -> None:
    path = _used_path()
    try:
        used = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        used = []
    if form_id in used:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "This form was already answered.", recovery="Answer the form posted now.")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps([*used[-199:], form_id]), encoding="utf-8")
    os.chmod(temporary, 0o600)
    os.replace(temporary, path)


def record(project_root: Path, payload: dict[str, Any], caller: Any) -> dict[str, Any]:
    from dridh.approvals.pending import check_form_handler

    check_form_handler(payload, caller)
    found = needed(project_root)
    if found is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The workspace no longer needs a repair.", recovery="Nothing to do.")
    now = decision(found)
    answer = str(payload.get("answer") or "")
    if answer not in {item.value for item in now.answers}:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That answer is not offered for this repair.", details=(answer[:40],))
    form_id = str(payload.get("form_id") or "")
    if not form_id:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The form's id is missing.")
    _use_once(form_id)
    if answer == NOT_NOW:
        return {"recorded": False, "kind": KIND}
    from dridh.approvals.jobs import run_command

    result = run_command(SimpleNamespace(project_root=Path(project_root)), list(now.extra["argv"][answer]))
    return {"recorded": True, "kind": KIND, "result": result}
