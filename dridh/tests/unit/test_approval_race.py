"""An approval given while Jev still looks at the document is kept, and the form waits for what that check finds."""

from __future__ import annotations

from pathlib import Path

from dridh.designer.service import DesignerService
from dridh.ui.state import _stage_documents
from tests.e2e.planner_test_helpers import tick_review
from tests.unit.test_designer_service import complete_designer, workspace


def _approve(info, session_id: str) -> None:
    person = DesignerService(info)
    tick_review(info, person._load(session_id)["review_id"])
    challenge = person.approval_challenge(session_id)
    person.approve(session_id, reviewer="Asha", confirmation=challenge["confirmation"])


def _offered(info, session_id: str) -> list:
    from dridh.approvals.documents import decisions

    feature = {"ideator_session_id": None, "designer_session_id": session_id, "planner_session_id": None}
    return decisions(_stage_documents(info, feature), info)


def _meanwhile(monkeypatch, act) -> None:
    """Something the person does while Jev is asked about the finished document."""
    from dridh.jev import checkpoints

    monkeypatch.setattr(checkpoints, "run_checkpoint", lambda *_a, **_k: act() or {"advisory": True, "summary": "Fine."})


def test_an_approval_given_during_the_check_is_never_overwritten(tmp_path: Path, monkeypatch) -> None:
    """Found in CI: approved at .855, and the check saved its own older copy over it at .963."""
    _, info = workspace(tmp_path)
    service, session_id = complete_designer(info)
    offered = []

    def act() -> None:
        offered.append(_offered(info, session_id))
        _approve(info, session_id)  # from the command line or an older form: Dridh's own form is not there yet

    _meanwhile(monkeypatch, act)
    result = service.generate(session_id)
    assert offered == [[]]  # no form before the check is done
    after = service._load(session_id)
    assert result["status"] == after["status"] == "APPROVED" and after["approved_by"] == "Asha"
    assert after["jev_checkpoint"]["summary"] == "Fine."  # and what the check found is kept too
    assert service.gate(session_id)["unlocked"] is True


def test_changes_asked_during_the_check_are_kept(tmp_path: Path, monkeypatch) -> None:
    _, info = workspace(tmp_path)
    service, session_id = complete_designer(info)
    _meanwhile(monkeypatch, lambda: DesignerService(info).request_changes(session_id, reviewer="Asha", reason="Keep it for seven years."))
    service.generate(session_id)
    after = DesignerService(info)._load(session_id)
    assert after["status"] == "INQUIRY" and after["changes_requested"][0]["wanted"] == "Keep it for seven years."
