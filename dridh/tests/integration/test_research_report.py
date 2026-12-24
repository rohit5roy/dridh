"""The readable report (RESEARCH-REPORT-FORMATS.md): the report agent writes a synthesis from one dossier revision,
Dridh checks it (references, wording by confidence, numbers, promised deliverables) and composes it; the decision binds
the report too. Synthetic data only."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from dridh.common.protocol import handle_request
from dridh.research import dossier as dossiers
from dridh.research import report
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

BRIEF = {"title": "What refund subtracts", "restated": "Find what refund subtracts and what it costs.",
         "questions": ["What is subtracted?", "What does it cost per month?"],
         "sources": [{"kind": "code", "why": "the refund code is here"}],
         "deliverables": ["the answer with the code", "a monthly cost estimate"], "method": "Read the refund function."}


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
                   check=True, capture_output=True)


@pytest.fixture
def project(tmp_path: Path):
    root = tmp_path / "orders"
    (root / "orders").mkdir(parents=True)
    (root / "orders" / "payments.py").write_text("def refund(order_id, amount):\n    fee = 2\n    return amount - fee\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "first")
    info, _ = init_workspace(root, mode="existing")
    return info


def call(info, operation: str, payload: dict | None = None, agent: str = "dridh/researcher") -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root),
               "operation": operation, "payload": {**(payload or {}), "observation": {"state": "unset"}},
               "caller": {"source": "plugin", "agent": agent, "session_id": f"ses_{agent.split('/')[-1]}_0001"}}
    return handle_request(json.dumps(request)).model_dump()


def ok(response: dict) -> dict:
    assert response["ok"], response
    return response["data"]


@pytest.fixture
def generated(project):
    """A codebase session with a finding, two calculations as one estimate, tags and a dossier in review."""
    session = ok(call(project, "research.start", {"question": "What does refund subtract, and what does it cost?", "mode": "codebase"}))["session_id"]
    ok(call(project, "research.brief", {"session_id": session, "brief": BRIEF}))
    captured = ok(call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "lines": [1, 3],
                                                          "excerpts": [[2, 2]]}))
    ref = f"{captured['evidence_id']}.1"
    ok(call(project, "research.finding.record", {"session_id": session, "claim": "refund subtracts a fee of 2 from every refund.",
                                                 "classification": "VERIFIED", "evidence": [ref], "question": "Q1",
                                                 "claim_kind": "BEHAVIOUR", "numbers": [{"value": "2", "unit": "USD/refund", "observation": ref}]}))
    ok(call(project, "research.finding.record", {"session_id": session, "claim": "The fee is likely a processing charge.",
                                                 "classification": "INFERRED", "evidence": [ref], "question": "Q1",
                                                 "reasoning": "It is a fixed amount subtracted from the refund."}))
    for value, metric in (("1000", "low"), ("3000", "high")):
        ok(call(project, "research.calculate", {"session_id": session, "record": {
            "metric": f"Monthly fee cost ({metric})", "formula": "refunds * fee", "unit": "USD/month",
            "inputs": [{"name": "refunds", "value": value, "unit": "refund/month", "assumption": True, "rationale": "an example volume"},
                       {"name": "fee", "value": "2", "unit": "USD/refund", "evidence_ref": ref}]}}))
    estimate = ok(call(project, "research.estimate", {"session_id": session, "estimate": {
        "metric": "Monthly fee cost", "unit": "USD/month", "scenarios": {"low": "CAL-001", "high": "CAL-002"}}}))
    ok(call(project, "research.finding.tag", {"session_id": session, "finding_id": "F-001", "tags": [{"kind": "component", "value": "refunds"}]}))
    ok(call(project, "research.validate", {"session_id": session}, agent="dridh/coordinator"))
    ok(call(project, "research.generate", {"session_id": session, "sections": {
        "brief": "Refund subtracts a fixed fee of 2.", "method": "Read the code.", "analysis": "The fee is fixed.",
        "conclusions": ["Keep the fee documented."], "code_locations": [{"path": "orders/payments.py", "lines": [2, 2],
                                                                         "description": "the fee"}]}}))
    return project, session, estimate["estimate_id"]


def synthesis(revision: int, **changes) -> dict:
    base = {
        "dossier_revision": revision, "title": "Refunds lose a fixed fee",
        "answer": {"text": "Every refund is reduced by a fixed fee of 2 [F-001].", "sure": "medium",
                   "why_sure": "The code shows it directly [F-001].", "would_change": "A change to the refund function."},
        "actions": [{"text": "Document the fee for customers.", "who": "support"}],
        "key_numbers": [{"label": "Fee per refund", "value": "2", "unit": "USD", "ref": "F-001"}],
        "parts": {"overview": {"paragraphs": ["The refund function subtracts the fee before paying out [F-001]. "
                                              "This suggests the fee is a processing charge [F-002]."]},
                  "architecture": {"state": "not_available", "why": "Only one component was tagged."},
                  "flow": {"paragraphs": ["A refund passes through one function that takes the fee off [F-001]."]},
                  "change_points": {"paragraphs": ["The fee is set inside `refund` [F-001]."]},
                  "surprises": {"state": "not_applicable", "why": "Nothing unexpected was found."}},
        "deliverables": [{"for": "D1", "title": "The answer, with the code",
                          "body": "`refund` subtracts `fee = 2` [F-001]."},
                         {"for": "a monthly cost estimate", "title": "Monthly cost",
                          "body": "Between 2000 and 6000 USD a month, depending on volume [EST-001]."}],
        "open_points": [{"text": "Why the fee exists.", "why": "The code does not say.", "who": "the payments owner"},
                        {"text": "The monthly cost rests on assumed volumes [EST-001].", "why": "No volumes were recorded.",
                         "question": "Q2"}],
    }
    base.update(changes)
    return base


def test_the_report_agent_sees_the_dossier_and_writes_a_report_dridh_composes(generated) -> None:
    project, session, _ = generated
    context = ok(call(project, "research.report.context", {"session_id": session}, agent="dridh/reporter"))
    assert context["kind"] == "codebase" and context["deliverables_promised"] == [
        {"id": f"D{n}", "text": text} for n, text in enumerate(BRIEF["deliverables"], start=1)]
    assert [p["id"] for p in context["parts"]][:2] == ["overview", "architecture"]
    written = ok(call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(context["dossier_revision"])},
                      agent="dridh/reporter"))
    text = (project.project_root / written["path"]).read_text()
    assert text.startswith("# Refunds lose a fixed fee\n")
    assert "| Fee per refund | 2 USD a refund [^F-001] |" in text  # shown from the record, with its own unit
    assert "## Architecture\n\n*Not available: Only one component was tagged.*" in text and "## Surprises" in text
    assert "## Step by step" not in text  # an optional view with no records stays out
    assert "| **Q1** | What is subtracted? | Answered | [^F-001][^F-002] | – |" in text
    assert "| **Q2** | What does it cost per month? | Not answered | – | no finding answers it |" in text
    assert "- Q2: The monthly cost rests on assumed volumes [^EST-001]" in text
    order = [text.index(h) for h in ("## The answer", "## What to do", "## Key numbers", "## Overview", "## The answer, with the code",
                                     "## Monthly cost", "## What we could not confirm", "## What we were asked", "## Sources")]
    assert order == sorted(order)  # the answer first, the question as asked near the end
    rows = text.split("\n")
    assert not any(a.startswith("|") and b == "" and c.startswith("|") for a, b, c in zip(rows, rows[1:], rows[2:], strict=False))  # tables stay whole
    assert "[^F-001]" in text and "[^F-001]: F-001, the source says this: refund subtracts a fee of 2" in text
    assert "[^EST-001]: EST-001, an estimate of Monthly fee cost: low 2,000 USD a month, high 6,000 USD a month" in text  # in reading order
    again = report.compose(*_inputs(project, session), synthesis(1), revision=1, dossier_revision=1, generated_at=_at(project, session))
    assert again == text  # deterministic


def _inputs(project, session):
    with StateStore(project.state_db, project.workspace_id) as store:
        row = store.read().execute("SELECT dossier_json FROM research_dossier WHERE session_id=?", (session,)).fetchone()
    dossier = json.loads(row[0])
    return dossier, dossier["structure"]


def _at(project, session) -> str:
    with StateStore(project.state_db, project.workspace_id) as store:
        return store.read().execute("SELECT generated_at FROM research_report WHERE session_id=?", (session,)).fetchone()[0]


@pytest.mark.parametrize(("changes", "named"), [
    ({"answer": {"text": "Every refund loses a fee [F-099].", "sure": "high", "why_sure": "x [F-001]."}}, "F-099 is not in dossier revision"),
    ({"parts": {"overview": {"paragraphs": ["The fee is a processing charge [F-002]."]}}}, "rests only on inferred findings"),
    ({"parts": {"overview": {"paragraphs": ["Every refund loses 5 dollars [F-001]."]}}}, "5 is not a number in F-001"),
    ({"parts": {"overview": {"paragraphs": ["Refunds cost 9000 a month."]}}}, "states a number without citing"),
    ({"deliverables": []}, "the brief promised D1"),
    ({"deliverables": [{"for": "D9", "title": "x", "body": "y [F-001]."}]}, "use its id (D1, D2)"),
    ({"open_points": [{"text": "No estimate.", "why": "No volumes.", "deliverable": "D7"}]}, "D7 is not a promised deliverable"),
    ({"risks": [{"text": "Fees change [F-001].", "likelihood": "low", "reduce": "Watch F-777 [F-777]."}]}, "F-777 is not in dossier revision"),
    ({"open_points": [{"text": "Why the fee exists.", "why": "Only [F-888] hints at it."}]}, "F-888 is not in dossier revision"),
    ({"answer": {"text": "x", "sure": "certain", "why_sure": "y"}}, "answer.sure"),
    # Numbers are typed: a calculation's input is not its result; the currency and the period must agree with the record.
    ({"parts": {"overview": {"paragraphs": ["About 1000 refunds a month are assumed [CAL-001]."]}}}, "1000 is not a number in CAL-001"),
    ({"parts": {"overview": {"paragraphs": ["It costs 2000 EUR a month [EST-001]."]}}}, "which records 2000 USD/month"),
    ({"parts": {"overview": {"paragraphs": ["It costs 6000 USD a year [EST-001]."]}}}, "per year does not match EST-001"),
    ({"key_numbers": [{"label": "Fee", "value": "2", "ref": "F-001", "metric": "Monthly fee cost"}]}, "is not a number F-001 records"),
    ({"key_numbers": [{"label": "Monthly cost", "value": "1000", "ref": "CAL-001"}]}, "it records 2000 USD/month (Monthly fee cost (low))"),
    # Every field is checked by what it is: judgements, actions and open points too; labels cite nothing; unknown fields are refused.
    ({"actions": [{"text": "Budget 9000 USD a month for refunds."}]}, "actions[0].text: \\\"Budget 9000 USD a month for refunds.\\\" states a number"),
    ({"answer": {"text": "Refunds lose a fee [F-001].", "sure": "medium", "why_sure": "The code [F-001].",
                 "would_change": "Evidence like F-555 [F-555]."}}, "answer.would_change: F-555 is not in dossier revision"),
    ({"answer": {"text": "Refunds lose a fee.", "sure": "medium", "why_sure": "The code [F-001]."}}, "answer.text: cite what it rests on"),
    ({"open_points": [{"text": "Maybe 40 refunds fail [F-001].", "why": "x", "question": "Q2"}]}, "open_points[0].text: 40 is not a number in F-001"),
    ({"title": "Refunds lose 7 dollars"}, "title: 7 is not a number the report supports"),
    ({"actions": [{"text": "Document it.", "who": "support [F-001]"}]}, "actions[0].who: a label cites nothing"),
    ({"summary": "extra"}, "summary: not a field of the synthesis"),
    ({"answer": {"text": "A fee [F-001].", "sure": "medium", "why_sure": "x [F-001].", "confidence": "0.9"}}, "answer.confidence: not a field here"),
    # Coverage: a question not answered must be addressed; the writer can say less, never more; "high" waits for every answer.
    ({"open_points": [{"text": "Why the fee exists.", "why": "The code does not say."}]}, "coverage: Q2 is not answered in the records"),
    ({"coverage": [{"question": "Q2", "state": "partial", "missing": "the volume"}]}, "the records show Q2 as not answered"),
    ({"answer": {"text": "A fee of 2 [F-001].", "sure": "high", "why_sure": "The code [F-001]."}}, "answer.sure: high, but Q2 is not fully answered"),
    ({"coverage": [{"question": "Q9", "state": "blocked", "why": "x"}]}, "coverage[0].question: Q9 is not an agreed question"),
    # Every required part appears: written, drawn, or said why it is empty; a part with data cannot be called empty.
    ({"parts": {"overview": {"paragraphs": ["A fee [F-001]."]}}}, "parts.flow: write 'How it flows'"),
    ({"parts": {"overview": {"paragraphs": ["A fee [F-001]."]}, "flow": {"state": "not_available"}}}, "parts.flow.why"),
    ({"parts": {"overview": {"paragraphs": ["A fee [F-001]."]}, "made_up": {"paragraphs": ["x [F-001]."]}}}, "parts.made_up: not a part"),
])
def test_a_synthesis_that_breaks_a_rule_is_refused_naming_where(generated, changes: dict, named: str) -> None:
    project, session, _ = generated
    response = call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1, **changes)}, agent="dridh/reporter")
    assert not response["ok"] and named in json.dumps(response["error"]), response["error"]


def test_a_deliverable_is_named_by_id_or_full_text_or_explained_in_an_open_point(generated) -> None:
    project, session, _ = generated
    by_text = synthesis(1, deliverables=[{"for": "The answer  WITH the code", "title": "The answer, with the code",
                                          "body": "`refund` subtracts `fee = 2` [F-001]."}],
                        open_points=[{"text": "No monthly figure.", "why": "The dossier records no refund volumes.", "deliverable": "D2"}],
                        coverage=[{"question": "Q2", "state": "blocked", "why": "No refund volumes could be found."}])
    written = ok(call(project, "research.report.write", {"session_id": session, "synthesis": by_text}, agent="dridh/reporter"))
    text = (project.project_root / written["path"]).read_text()
    assert "*Promised in the brief: the answer with the code*" in text
    assert "- Not produced: a monthly cost estimate. No monthly figure. The dossier records no refund volumes." in text
    assert "| **Q2** | What does it cost per month? | Blocked | – | No refund volumes could be found; no finding answers it |" in text


def test_only_the_report_writer_may_write_a_report(generated) -> None:
    project, session, _ = generated
    for agent in ("dridh/researcher", "dridh/coordinator"):
        response = call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, agent=agent)
        assert not response["ok"] and "not available to" in response["error"]["message"]


def test_the_decision_binds_the_report_read(generated, monkeypatch: pytest.MonkeyPatch) -> None:
    project, session, _ = generated
    written = ok(call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, agent="dridh/reporter"))
    monkeypatch.delenv("DRIDH_AGENT_SESSION", raising=False)
    with StateStore(project.state_db, project.workspace_id) as store:
        current = dossiers.latest_dossier(store.read(), session)
        latest = report.latest(store.read(), session, current["revision"])
    assert dossiers.confirmation_text(session, current, "APPROVED", latest).endswith(f"report {written['markdown_sha256'][:12]}")
    path = project.project_root / written["path"]
    path.write_text(path.read_text() + "\nedited\n")
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection, \
            pytest.raises(Exception, match="report file was changed outside Dridh"):
        dossiers.decide(connection, project, session_id=session, decision="APPROVED", reviewer="Sam")
    path.write_text(path.read_text().removesuffix("\nedited\n"))
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        result = dossiers.decide(connection, project, session_id=session, decision="APPROVED", reviewer="Sam")
        bound = connection.execute("SELECT report_sha256 FROM research_decision_report WHERE decision_id=?",
                                   (result["decision_id"],)).fetchone()
    assert bound[0] == written["markdown_sha256"]


def test_estimates_never_leave_two_current_versions(generated) -> None:
    project, session, first = generated
    with StateStore(project.state_db, project.workspace_id) as store:
        assert [e["current"] for e in __import__("dridh.research.structure", fromlist=["x"]).estimates_of(store.read(), session)] == [True]
    del first


def test_further_charts_are_recorded_checked_and_drawn(project) -> None:
    session = ok(call(project, "research.start", {"question": "What does refund subtract, and what does it cost?", "mode": "codebase"}))["session_id"]
    ok(call(project, "research.brief", {"session_id": session, "brief": BRIEF}))
    captured = ok(call(project, "research.capture_code", {"session_id": session, "path": "orders/payments.py", "lines": [1, 3],
                                                          "excerpts": [[2, 2]]}))
    ref = f"{captured['evidence_id']}.1"
    ok(call(project, "research.finding.record", {"session_id": session, "claim": "refund subtracts a fee of 2 from every refund.",
                                                 "classification": "VERIFIED", "evidence": [ref], "question": "Q1", "claim_kind": "BEHAVIOUR"}))
    # A date is drawn only from what a finding says; phases follow phases recorded before them; positions stay on 0..1.
    refused = call(project, "research.events", {"session_id": session, "events": {"events": [
        {"date": "2023-05", "text": "Fee added", "findings": ["F-001"]}, {"date": "2024", "text": "Fee kept", "findings": ["F-001"]}]}})
    assert not refused["ok"] and "states the year 2023" in json.dumps(refused["error"])
    refused = call(project, "research.phases", {"session_id": session, "phases": {"proposal": True, "phases": [
        {"id": "P1", "name": "Fix", "days": 3, "after": ["P9"]}]}})
    assert not refused["ok"] and "P9" in json.dumps(refused["error"])
    refused = call(project, "research.positions", {"session_id": session, "positions": {
        "x": {"name": "Effort", "low": "little", "high": "a lot"}, "y": {"name": "Risk", "low": "low", "high": "high"},
        "items": [{"name": "A", "x": 1.5, "y": 0.2, "findings": ["F-001"]}, {"name": "B", "x": 0.1, "y": 0.2, "findings": ["F-001"]}]}})
    assert not refused["ok"] and "items[0].x" in json.dumps(refused["error"])
    ok(call(project, "research.walkthrough", {"session_id": session, "walkthrough": {"title": "A refund", "steps": [
        {"from": "Webhook", "to": "refund()", "text": "asks for the refund", "findings": ["F-001"]},
        {"from": "refund()", "to": "Ledger", "text": "posts the amount less the fee", "findings": ["F-001"]}]}}))
    ok(call(project, "research.phases", {"session_id": session, "phases": {"proposal": True, "phases": [
        {"id": "P1", "name": "Document the fee", "days": 2}, {"id": "P2", "name": "Tell support", "days": 1, "after": ["P1"]}]}}))
    ok(call(project, "research.validate", {"session_id": session}, agent="dridh/coordinator"))
    ok(call(project, "research.generate", {"session_id": session, "sections": {
        "brief": "Refund subtracts a fixed fee of 2.", "method": "Read the code.", "analysis": "The fee is fixed.",
        "conclusions": ["Keep the fee documented."], "code_locations": [{"path": "orders/payments.py", "lines": [2, 2], "description": "the fee"}]}}))
    context = ok(call(project, "research.report.context", {"session_id": session}, agent="dridh/reporter"))
    structure = {}
    for number in range(1, context["pages"] + 1):  # the dossier comes in pages: read them all, as the Report Writer does
        structure.update(ok(call(project, "research.report.context", {"session_id": session, "page": number},
                                 agent="dridh/reporter"))["content"].get("structure", {}))
    assert structure["charts"]["walkthrough"]["steps"][1]["to"] == "Ledger"
    written = ok(call(project, "research.report.write", {"session_id": session, "synthesis": {
        "dossier_revision": context["dossier_revision"], "title": "Refunds lose a fixed fee",
        "answer": {"text": "Every refund is reduced by a fixed fee of 2 [F-001].", "sure": "medium", "why_sure": "The code shows it [F-001]."},
        "actions": [{"text": "Document the fee."}], "deliverables": [{"for": "D1", "title": "The answer", "body": "`fee = 2` [F-001]."}],
        "parts": {"overview": {"paragraphs": ["Refund takes a fee off [F-001]."]}, "flow": {"paragraphs": ["One function does it [F-001]."]},
                  "change_points": {"paragraphs": ["Change `fee` in `refund` [F-001]."]},
                  "architecture": {"state": "not_available", "why": "One component."}, "surprises": {"state": "not_applicable", "why": "None."}},
        "open_points": [{"text": "No monthly figure.", "why": "No volumes recorded.", "deliverable": "D2", "question": "Q2"}]}},
        agent="dridh/reporter"))
    text = (project.project_root / written["path"]).read_text()
    assert "## Step by step" in text and "sequenceDiagram" in text and "Webhook" in text


def test_an_estimates_chart_data_must_make_an_honest_chart(generated) -> None:
    """Parts are shares of the estimate they explain, so none is negative and they add up to it; years are amounts per
    year, each labelled once (RESEARCH-REPORT-FORMATS.md: charts)."""
    project, session, _ = generated
    scenarios = {"mid": "CAL-001"}  # CAL-001 is 2000 USD/month, CAL-002 6000
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        from dridh.common.errors import DridhError
        from dridh.research import structure

        def refused(record: dict, said: str) -> None:
            with pytest.raises(DridhError) as caught:
                structure.estimate_detail(connection, session, "EST-009", record, "USD/month", "agent:dridh/researcher",
                                          scenarios=scenarios)
            assert said in str(caught.value), (said, str(caught.value))

        refused({"parts": {"a": "CAL-001", "b": "CAL-002"}}, "add up to 8000, not the estimate's mid value 2000")
        with pytest.raises(DridhError) as caught:  # low and high only: no one value the parts could add up to
            structure.estimate_detail(connection, session, "EST-009", {"parts": {"a": "CAL-001", "b": "CAL-002"}},
                                      "USD/month", "agent:dridh/researcher", scenarios={"low": "CAL-001", "high": "CAL-002"})
        assert "parts need a value to add up to" in str(caught.value)
        refused({"years": [{"label": "Year 1", "calculation": "CAL-001"}, {"label": "Year 1", "calculation": "CAL-002"}]},
                "Each year has its own label")
        structure.estimate_detail(connection, session, "EST-009", {"years": [{"label": "Year 1", "calculation": "CAL-001"},
                                                                             {"label": "Year 2", "calculation": "CAL-002"}]},
                                  "USD/month", "agent:dridh/researcher", scenarios=scenarios)


def test_a_new_dossier_revision_marks_the_old_report_stale_and_a_new_report_needs_no_new_research(generated, monkeypatch: pytest.MonkeyPatch) -> None:
    """The report belongs to one dossier revision. After changes are requested and a new revision is generated, the old
    report's copy beside the dossier says so on its first line, while the report as written (its own revision file) is
    kept byte for byte and still matches its recorded hash; the reader shows no report, saying why; the Report Writer
    then writes the next report from the new revision, with nothing researched again."""
    project, session, _ = generated
    first = ok(call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, agent="dridh/reporter"))
    monkeypatch.delenv("DRIDH_AGENT_SESSION", raising=False)
    with StateStore(project.state_db, project.workspace_id) as store, store.transaction() as connection:
        dossiers.decide(connection, project, session_id=session, decision="CHANGES_REQUESTED", reviewer="Sam", reason="Say more.")
    ok(call(project, "research.generate", {"session_id": session, "sections": {
        "brief": "Refund subtracts a fixed fee of 2.", "method": "Read the code again.", "analysis": "The fee is fixed.",
        "conclusions": ["Keep the fee documented."], "code_locations": [{"path": "orders/payments.py", "lines": [2, 2],
                                                                         "description": "the fee"}]}}))
    from dridh.research import report as reports

    assert first["path"].endswith("/reports/002-RESEARCH-REPORT-revision-1.md")
    beside = project.project_root / Path(first["path"]).parent.parent / "002-RESEARCH-REPORT.md"
    assert beside.read_text().startswith(
        "> **Stale:** report revision 1 was written from dossier revision 1; the dossier is now at revision 2.")
    as_written = (project.project_root / first["path"]).read_text()
    assert not as_written.startswith("> **Stale:**") and reports.verify_file(project, first)  # history kept as it was
    shown = subprocess.run([sys.executable, "-m", "dridh", "ui", "research-dossier", session, "--project", str(project.project_root)],
                           capture_output=True, text=True, check=True, env={**os.environ, "DRIDH_AGENT_SESSION": ""})
    payload = json.loads(shown.stdout)
    assert payload["report"] is None and payload["report_text"] == ""
    assert payload["report_note"].startswith("The report was written from dossier revision 1; none has been written for revision 2")
    researched = {table: count for table, count in (("research_finding", 0), ("research_evidence_revision", 0))}
    with StateStore(project.state_db, project.workspace_id) as store:
        for table in researched:
            researched[table] = store.read().execute(f"SELECT count(*) FROM {table} WHERE session_id=?", (session,)).fetchone()[0]  # noqa: S608
    second = ok(call(project, "research.report.write", {"session_id": session, "synthesis": synthesis(2)}, agent="dridh/reporter"))
    assert (second["revision"], second["dossier_revision"]) == (2, 2)
    assert second["path"].endswith("/reports/002-RESEARCH-REPORT-revision-2.md")
    assert beside.read_text() == (project.project_root / second["path"]).read_text()  # the copy is the new report again
    assert reports.verify_file(project, first) and reports.verify_file(project, second)  # both revisions readable as written
    with StateStore(project.state_db, project.workspace_id) as store:
        after = {t: store.read().execute(f"SELECT count(*) FROM {t} WHERE session_id=?", (session,)).fetchone()[0] for t in researched}  # noqa: S608
    assert after == researched  # the report was rewritten from the record; nothing was researched again


# ---------------------------------------------------------------- one writer, and numbers as people write them

def _as(info, operation: str, payload: dict, session: str) -> dict:
    request = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(info.project_root), "operation": operation,
               "payload": {**payload, "observation": {"state": "unset"}}, "caller": {"source": "plugin", "agent": "dridh/reporter", "session_id": session}}
    return handle_request(json.dumps(request)).model_dump()


def test_only_one_report_writer_works_at_a_time_and_the_status_says_so(generated) -> None:
    project, session, _ = generated
    status = lambda: ok(call(project, "research.status", {"session_id": session}, agent="dridh/coordinator"))["report"]  # noqa: E731
    assert status()["being_written"] is False
    ok(_as(project, "research.report.context", {"session_id": session}, "ses_one"))
    assert status()["being_written"] is True and not status()["exists"]
    refused = _as(project, "research.report.context", {"session_id": session}, "ses_two")
    assert not refused["ok"] and "already writing" in refused["error"]["message"]
    assert not _as(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, "ses_two")["ok"]
    # the first one ends without a report: the plugin says so, and the next may start at once
    ended = {"protocol_version": 1, "request_id": str(uuid.uuid4()), "workspace_root": str(project.project_root), "operation": "approval.pending",
             "payload": {"writer_ended": {"session_id": session, "writer": "ses_one"}}, "caller": {"source": "plugin"}}
    ok(handle_request(json.dumps(ended)).model_dump())
    assert status()["being_written"] is False
    ok(_as(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, "ses_two"))
    assert status()["exists"] is True


def test_an_approved_report_is_never_written_again(generated, monkeypatch: pytest.MonkeyPatch) -> None:
    from dridh.research import sessions

    project, session, _ = generated
    ok(_as(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, "ses_one"))
    real = sessions.get
    monkeypatch.setattr(sessions, "get", lambda connection, sid: {**dict(real(connection, sid)), "state": "APPROVED"})
    refused = _as(project, "research.report.write", {"session_id": session, "synthesis": synthesis(1)}, "ses_one")
    assert not refused["ok"] and "approved this report" in refused["error"]["message"]


@pytest.mark.parametrize(("text", "value", "unit"), [
    ("₹12,00,000 a year", "1200000", "INR"), ("Rs 1,23,456", "123456", "INR"), ("INR 5 lakh", "500000", "INR"), ("2.5 crore", "25000000", None),
    ("₹3 crore", "30000000", "INR"), ("1,234,567 USD", "1234567", "USD"), ("$1.8M", "1800000", "USD"), ("5 million", "5000000", None),
    ("12,000", "12000", None), ("450 crores", "4500000000", None)])
def test_numbers_are_read_as_people_write_them(text: str, value: str, unit: str | None) -> None:
    found = report._written(text)
    assert len(found) == 1 and found[0]["value"] == __import__("decimal").Decimal(value) and found[0]["unit"] == unit


@pytest.mark.parametrize(("value", "unit", "said"), [
    ("54", "customer", "54 customers"), ("1", "customer", "1 customer"), ("9126.00", "USD/month", "9,126 USD a month"), ("1.53", "1", "1.53"),
    ("53.65853658536585365853658537", "company", "53.66 companies"), ("4", "customer/month", "4 customers a month"), ("12.5", "%", "12.5%"),
    ("0.0042137", "USD", "0.00421 USD"), (["2", "6000"], "USD", "2 to 6,000 USD"), ("3", "GB", "3 GB"), ("7", "", "7"), ("120", "ms", "120 ms")])
def test_a_recorded_value_reads_like_a_sentence(value, unit: str, said: str) -> None:
    assert report.measure(value, unit) == said


def test_a_quote_is_readable_and_never_cut_inside_a_word() -> None:
    assert report._quote("a $5&#x2F;month server isn&#x27;t free") == "a $5/month server isn't free"
    cut = report._quote("word " * 60)
    assert cut.endswith("word …") and len(cut) <= 183


def test_an_inference_is_worded_once_not_in_every_sentence_and_cell(generated) -> None:
    project, session, _ = generated
    dossier, structure = _inputs(project, session)
    dossier["_revision"] = 1

    def problems(*paragraphs: str, body: str | None = None) -> list[str]:
        given = synthesis(1)
        given["parts"]["overview"]["paragraphs"] = list(paragraphs)
        if body:
            given["deliverables"][0]["body"] = body
        return [p for p in report.check(dossier, structure, given) if "inferred" in p]

    said = "We conclude the fee is a processing charge [F-002]."
    bare = "The charge is fixed [F-002]."
    assert problems(f"{said} {bare} {bare}") == []  # once per paragraph
    assert len(problems(said, bare)) == 1  # another paragraph makes its own claim
    table = "| Fee | Kind |\n|---|---|\n| Refund | Processing charge [F-002] |"
    assert problems(said, body=f"This is likely the kind.\n\n{table}") == []  # one sentence beside the table covers its rows
    assert len(problems(said, body=f"The kinds:\n\n{table}")) == 1


def test_the_chat_reads_the_report_in_parts_without_tables_marks_or_the_appendix(generated) -> None:
    from dridh.approvals import chat_cards

    project, session, _ = generated
    text = report.compose(*_inputs(project, session), synthesis(1), revision=1, dossier_revision=1, generated_at="2026-01-01T00:00:00+00:00")
    parts = chat_cards.report_parts(text)
    titles = [part["title"] for part in parts]
    assert titles[:3] == ["The answer", "What to do", "Key numbers"] and not {"Sources", "What we were asked"} & set(titles)
    whole = "\n".join(part["text"] for part in parts)
    assert "[^" not in whole and "|" not in whole and "**" not in parts[2]["text"]
    assert parts[2]["text"] == "- Fee per refund: 2 USD a refund"
    assert len(whole) < len(text) / 2


def test_every_dossier_revision_keeps_its_own_file(generated) -> None:
    project, session, _ = generated
    with StateStore(project.state_db, project.workspace_id) as store:
        relative = store.read().execute("SELECT relative_path FROM research_dossier WHERE session_id=?", (session,)).fetchone()[0]
    latest = project.project_root / relative
    kept = latest.parent / "dossiers" / f"{latest.stem}-revision-1.md"
    assert kept.read_bytes() == latest.read_bytes()
