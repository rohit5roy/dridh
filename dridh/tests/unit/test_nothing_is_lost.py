"""What a person said, and what an agent already finished, is never silently lost between two versions of a document."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from dridh.common.errors import DridhError
from dridh.designer.service import DesignerService
from dridh.ideator.service import _continued, added_answer
from dridh.orchestration.repair import call_with_repair
from dridh.orchestration.steps import StepStore
from dridh.state.usecases import validated_model
from tests.unit.test_designer_service import FIXTURES, StubWorkers, approved_ideator, complete_designer, workspace

GENERATOR, REVIEWER = "dridh/workers/designer-doc-generator", "dridh/reviewer"


class Recording(StubWorkers):
    """The usual workers, with every prompt kept and one agent's reply changed."""

    def __init__(self, agent: str = "", change=lambda reply: reply, *, fail: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.agent, self.change, self.fail = agent, change, fail

    def run_sync(self, *, agent: str, prompt: str, model=None, title=None, session_id=None):
        self.calls.append((agent, prompt))
        if agent == self.agent and self.fail is not None:
            raise self.fail
        reply = json.loads(super().run_sync(agent=agent, prompt=prompt).text)
        return SimpleNamespace(text=json.dumps(self.change(reply) if agent == self.agent else reply), session_id="ses_1")

    def count(self, agent: str) -> int:
        return sum(1 for name, _ in self.calls if name == agent)


# ---------------------------------------------------------------- answers

def test_a_second_answer_is_added_to_the_first_and_only_replaces_it_when_asked(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    service, session_id = complete_designer(info)
    service.answer(session_id, topic="boundaries", answer="Orders are owned by the intake service.")
    before = _answer(service, session_id, "boundaries")
    service.answer(session_id, topic="boundaries", answer="The archive is owned by finance.")
    both = _answer(service, session_id, "boundaries")
    assert both.startswith(before) and both.endswith("Later: The archive is owned by finance.")
    service.answer(session_id, topic="boundaries", answer="The archive is owned by finance.")
    assert _answer(service, session_id, "boundaries") == both  # said twice: kept once
    service.answer(session_id, topic="boundaries", answer="Only this.", replace=True)
    assert _answer(service, session_id, "boundaries") == "Only this."


def _answer(service: DesignerService, session_id: str, topic: str) -> str:
    return next(q["answer"] for q in service._load(session_id)["questions"] if q["topic"] == topic)


def test_an_answer_that_does_not_fit_is_refused_and_nothing_changes() -> None:
    with pytest.raises(DridhError, match="no longer fit") as error:
        added_answer("a" * 5000, "b" * 5000, replace=False, topic="scope")
    assert "replace: true" in error.value.recovery
    assert added_answer("kept", "", replace=False, topic="scope") == "kept"


# ---------------------------------------------------------------- the same design, sent back

def test_a_design_sent_back_is_continued_in_its_own_session_with_what_the_person_wrote(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    service, session_id = complete_designer(info)
    service.generate(session_id)
    first = service._load(session_id)["generated"]
    ideator_id = service._load(session_id)["ideator_session_id"]
    service.request_changes(session_id, reviewer="Asha", reason="Keep the archive for seven years.")
    again = service.start(ideator_id, feature="order-intake")
    assert again["session_id"] == session_id and again["continued"] is True
    assert len(list((info.root / "artifacts" / "designer").glob("designer-*"))) == 1
    workers = Recording()
    service = DesignerService(info, runner=workers)
    service.generate(session_id)  # no question has to be answered again
    prompt = next(text for agent, text in workers.calls if agent == GENERATOR)
    assert "CHANGES THE PERSON ASKED FOR" in prompt and "seven years" in prompt
    second = service._load(session_id)["generated"]
    assert second["component_ids"] == first["component_ids"] and second["risk_ids"] == first["risk_ids"]  # same names, same numbers


# ---------------------------------------------------------------- finished steps

def test_a_step_that_finished_is_not_done_again_after_a_crash(tmp_path: Path, monkeypatch) -> None:
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    workers = Recording()
    service = DesignerService(info, runner=workers)
    monkeypatch.setattr("dridh.designer.service._atomic_write", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    with pytest.raises(OSError):
        service.generate(session_id)
    monkeypatch.undo()
    assert workers.count(GENERATOR) == 1
    service.generate(session_id)
    assert workers.count(GENERATOR) == 1  # the finished text was still there
    assert not (info.root / "artifacts" / "designer" / session_id / "steps").exists()


def test_a_step_is_only_reused_for_the_same_input(tmp_path: Path) -> None:
    steps = StepStore(tmp_path)
    steps.put("agent", "one", {"a": 1})
    assert steps.get("agent", "one") == {"a": 1} and steps.get("agent", "two") is None and steps.get("other", "one") is None
    next((tmp_path / "steps").iterdir()).write_text("{half")
    assert steps.get("agent", "one") is None


def test_a_bad_line_is_corrected_without_writing_the_rest_again() -> None:
    replies = iter([{"sections": {"a": "good", "b": "bad"}, "risks": [1]}, {"sections": {"b": "fixed"}}])
    prompts = []

    def run(prompt, session_id=None):
        prompts.append(prompt)
        return SimpleNamespace(text=json.dumps(next(replies)), session_id="s")

    def validate(value):
        if value["sections"]["b"] == "bad":
            from dridh.common.errors import ErrorCode

            raise DridhError(ErrorCode.VALIDATION_FAILED, "b is wrong")
        return copy.deepcopy(value)

    outcome = call_with_repair(run, "write it", label="x", validate=validate)
    assert outcome.value == {"sections": {"a": "good", "b": "fixed"}, "risks": [1]}
    assert "just the top-level keys you correct" in prompts[1]


def test_a_broken_table_in_the_design_goes_back_to_the_worker_that_wrote_it(tmp_path: Path) -> None:
    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    seen = []

    def break_once(reply):
        seen.append(1)
        if len(seen) == 1:
            reply["sections"]["architecture_rules"] = ("### Layers\n\n| Order | Layer | Purpose |\n|---|---|---|\n| 1 | domain | Rules |\n\n"
                                                       "### Component Placement\n\n| Component | Layer | Context |\n|---|---|---|\n| CMP-99 | domain | BC-01 |")
        else:
            reply = {"sections": {"architecture_rules": None}}  # corrected alone: the entry is taken out, the rest stays
        return reply

    workers = Recording(GENERATOR, break_once)
    DesignerService(info, runner=workers).generate(session_id)
    assert workers.count(GENERATOR) == 2


# ---------------------------------------------------------------- approved rules

class _Model:
    flows = [SimpleNamespace(flow_id="BR-01.1", flow_type="BUSINESS_RULE", action_text="Limit an order", result_text="At most 50 items"),
             SimpleNamespace(flow_id="SF-01.1", flow_type="SUCCESS", action_text="Submit", result_text="Accepted")]


def test_every_approved_rule_says_how_it_is_met_and_cannot_be_left_open() -> None:
    check = DesignerService._check_rules
    good = {"flow_id": "BR-01.1", "how_met": "Order Intake counts the items before saving.", "example": "51 items -> refused, nothing saved"}
    assert check([good], _Model) == [good]
    for wrong, said in (([], "do not say how"), ([{**good, "how_met": "OPEN: to be decided"}], "cannot leave it open"),
                        ([{**good, "example": ""}], "example"), ([{**good, "flow_id": "SF-01.1"}], "not an approved rule"), (None, "business_rules")):
        with pytest.raises(DridhError) as error:
            check(wrong, _Model)
        assert said in error.value.message + " ".join(error.value.details)
    _Model2 = type("M", (), {"flows": _Model.flows[1:]})
    assert check(None, _Model2) == []  # a feature without rules needs none


def test_what_the_reviewer_still_finds_wrong_is_shown_first_on_the_card(tmp_path: Path) -> None:
    from dridh.approvals.documents import card

    _, info = workspace(tmp_path)
    _, session_id = complete_designer(info)
    said = "The rule allows 50 items; section API Design says 100."
    service = DesignerService(info, runner=Recording(REVIEWER, lambda reply: {**reply, "must_fix": [{"where": "API Design", "what": said, "why": "The rule was approved"}]}))
    service.generate(session_id)
    assert service._load(session_id)["handoff"]["conflicts"] == [f"API Design: {said} (because: The rule was approved)"]
    text = card("design", {"label": "Technical design", "review": {"ticked": 0, "total": 3}, "conflicts": [said], "concerns": ["Later."]})
    assert text.index(said) < text.index("Later.")
    many = card("design", {"label": "Technical design", "review": {"ticked": 0, "total": 3}, "conflicts": [said, "A second one."]})
    assert "(and 1 more)" in many and "- A second one." in many


# ---------------------------------------------------------------- numbers of use cases

def _earlier() -> dict:
    return {"actors": [{"id": "ACT-01", "name": "Customer"}], "use_cases": [
        {"id": "UC-01", "title": "Submit an order", "flows": [
            {"id": "SF-01.1", "type": "SUCCESS", "subject": "Order", "action": "fills it in", "result": "it is valid"},
            {"id": "SF-01.2", "type": "SUCCESS", "subject": "Order", "action": "sends it", "result": "it is accepted"},
            {"id": "EF-01.1", "type": "EXCEPTION", "subject": "Order", "action": "sends an empty one", "result": "it is refused"}]},
        {"id": "UC-02", "title": "Cancel an order", "flows": [
            {"id": "SF-02.1", "type": "SUCCESS", "subject": "Order", "action": "cancels", "result": "it is cancelled"}]}]}


def _flow(kind: str, action: str, result: str, **extra) -> dict:
    return {"type": kind, "subject": "Order", "action": action, "result": result, **extra}


def test_what_a_new_version_continues_keeps_its_number_and_what_it_drops_is_listed() -> None:
    proposal = {"use_cases": [
        {"title": "See my orders", "flows": [_flow("SUCCESS", "opens the list", "sees them")]},
        {"title": "Send in an order", "id": "UC-01", "flows": [
            _flow("SUCCESS", "Fills it in", "it is valid"), _flow("SUCCESS", "sends it online", "it is accepted", id="SF-01.2")]}]}
    kept = _continued(proposal, _earlier())
    assert kept.use_cases == {1: "UC-01"} and kept.flows == {(1, 1): "SF-01.1", (1, 2): "SF-01.2"}
    assert kept.removed == ["UC-02 Cancel an order", "EF-01.1 Order: sends an empty one"]


def test_a_step_put_in_between_gives_the_following_steps_new_numbers_in_order() -> None:
    proposal = {"use_cases": [{"title": "Submit an order", "flows": [
        _flow("SUCCESS", "fills it in", "it is valid"), _flow("SUCCESS", "checks the price", "it is right"), _flow("SUCCESS", "sends it", "it is accepted")]}]}
    assert _continued(proposal, _earlier()).flows == {(0, 1): "SF-01.1"}


def test_a_regenerated_document_is_valid_and_names_the_dropped_flow(tmp_path: Path) -> None:
    from dridh.ideator.service import IdeatorService

    project, info = workspace(tmp_path)
    session_id = approved_ideator(info)
    service = IdeatorService(info, runner=StubWorkers())
    earlier = service._earlier_version("docs/dridh/000-UNASSIGNED/001-USE-CASES.md")
    proposal = json.loads((FIXTURES / "valid-proposal.json").read_text(encoding="utf-8"))
    dropped = proposal["use_cases"][0]["flows"].pop()
    document, allocated = service._render_document(proposal, earlier=earlier)
    model = validated_model(document, "001-USE-CASES.md")
    assert [item.use_case_id for item in model.use_cases] == ["UC-01"]
    assert len(allocated["removed"]) == 1 and dropped["action"] in allocated["removed"][0]
    assert session_id and project
