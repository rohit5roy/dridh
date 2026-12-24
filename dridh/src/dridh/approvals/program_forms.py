"""The form for updating Dridh in a folder that has no Dridh workspace.

An update changes the program, not a project, so its form must not need one. There is no project database to hold a job
or the form's id: like a repair (repair_forms.py), the id is kept in the person's own state folder and the CLI's own
command runs at once, in the form's confirmed scope. Only the plugin's form handler, with its secret, reaches it.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from dridh.approvals import actions, repair_forms
from dridh.approvals.decisions import Decision
from dridh.common.errors import DridhError, ErrorCode

KIND = "update.run"


def _decision() -> Decision:
    return actions._update_offers(None, {})[0]  # noqa: SLF001 - the same form as in a project, never a second wording


def pending() -> dict[str, Any]:
    from dridh.approvals import decisions as service
    from dridh.approvals.pending import _bound

    offer = _decision()
    name = service.remembered()
    # nothing runs in the background here (there is no job record), so no answer is announced as "started"
    return {"decisions": [{**_bound(offer, None), "offer": True, "long": []}], "reviewer": name or "", "reviewer_known": bool(name)}


def record(project_root: Path, payload: dict[str, Any], caller: Any) -> dict[str, Any]:
    from dridh.approvals import decisions as service
    from dridh.approvals.jobs import run_command
    from dridh.approvals.pending import check_form_handler

    check_form_handler(payload, caller)
    answer, reviewer = str(payload.get("answer") or ""), str(payload.get("reviewer") or "").strip()
    if not reviewer:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "A decision needs the person's name (asked once, then remembered).")
    if answer == "change-name":
        service.remember(reviewer)
        return {"recorded": False, "renamed": True, "reviewer": reviewer}
    now = _decision()
    if answer not in {item.value for item in now.answers}:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "That answer is not offered.", details=(answer[:40],))
    form_id = str(payload.get("form_id") or "")
    if not form_id:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The form's id is missing.")
    repair_forms._use_once(form_id)  # noqa: SLF001 - one replay record for the forms without a project database
    service.remember(reviewer)
    if answer == actions.NOT_NOW:
        return {"recorded": True, "kind": KIND, "subject": now.subject, "answer": answer, "nothing": True}
    result = run_command(SimpleNamespace(project_root=Path(project_root)), list(now.extra["argv"][answer]))
    return {"recorded": True, "kind": KIND, "subject": now.subject, "answer": answer, "reviewer": reviewer, "result": result}
