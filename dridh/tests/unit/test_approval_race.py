"""An approval given while Dridh still looks for contradictions is kept, and the form waits for what that check finds."""

from __future__ import annotations

import json
from pathlib import Path

from dridh.designer.service import DesignerService
from dridh.ui.state import _stage_documents
from tests.e2e.planner_test_helpers import tick_review
from tests.unit.test_designer_service import complete_designer, workspace
from tests.unit.test_nothing_is_lost import HANDOFF, Recording


def _approve(info, session_id: str) -> None:
    person = DesignerService(info)
    tick_review(info, person._load(session_id)["review_id"])
    challenge = person.approval_challenge(session_id)
    person.approve(session_id, reviewer="Asha", confirmation=challenge["confirmation"])


def _offered(info, session_id: str) -> list:
    from dridh.approvals.documents import decisions

    feature = {"ideator_session_id": None, "designer_session_id": session_id, "planner_session_id": None}
    return decisions(_stage_documents(info, feature), info)


def test_an_approval_given_during_the_check_is_never_overwritten(tmp_path: Path) -> None:
    """Found in CI: approved at .855, and the check saved its own older copy over it at .963."""
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    offered = []

    def meanwhile(reply):
        offered.append(_offered(info, session_id))
        _approve(info, session_id)  # from the command line or an older form: Dridh's own form is not there yet
        return {**reply, "conflicts": ["A says 50, B says 100."]}

    service = DesignerService(info, runner=Recording(HANDOFF, meanwhile))
    result = service.generate(session_id)
    assert offered == [[]]  # no form before the contradictions are known
    after = service._load(session_id)
    assert result["status"] == after["status"] == "APPROVED" and after["approved_by"] == "Asha"
    assert after["handoff"]["conflicts"] == ["A says 50, B says 100."]  # and what the check found is kept too
    assert service.gate(session_id)["unlocked"] is True


def test_changes_asked_during_the_check_are_kept(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)

    def meanwhile(reply):
        DesignerService(info).request_changes(session_id, reviewer="Asha", reason="Keep it for seven years.")
        return reply

    DesignerService(info, runner=Recording(HANDOFF, meanwhile)).generate(session_id)
    after = DesignerService(info)._load(session_id)
    assert after["status"] == "INQUIRY" and after["changes_requested"][0]["wanted"] == "Keep it for seven years."


def test_the_form_comes_once_the_check_is_done_or_its_process_is_gone(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    service = DesignerService(info, runner=Recording())
    service.generate(session_id)
    assert [d.kind for d in _offered(info, session_id)] == ["document.design"]
    payload = service._load(session_id)
    payload["checking"] = 2**22 + 12345  # a check whose process no longer exists (the machine was switched off)
    service._save(payload)
    assert [d.kind for d in _offered(info, session_id)] == ["document.design"]


def test_a_design_stuck_by_the_old_race_is_approved_again_by_itself(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    service = DesignerService(info, runner=Recording())
    service.generate(session_id)
    before = json.loads(json.dumps(service._load(session_id)))
    _approve(info, session_id)
    service._save(before)  # what 0.19 did: the older copy over the approval
    assert json.loads(service._paths(session_id)[0].read_text())["status"] == "IN_REVIEW"
    healed = DesignerService(info)
    assert healed._load(session_id)["status"] == "APPROVED" and healed.gate(session_id)["unlocked"] is True
    assert healed._load(session_id)["approved_by"] == "Asha"
