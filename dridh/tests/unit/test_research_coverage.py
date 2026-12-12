"""How well each agreed question is answered, read from the records; the writer can lower it, never raise it."""

from __future__ import annotations

from dridh.research import coverage


def finding(fid: str, question: str, classification: str, excerpt: str = "EV-001.1") -> dict:
    return {"finding_id": fid, "question": question, "classification": classification, "evidence": [{"ref": f"{excerpt}@1"}]}


def dossier(*findings: dict, links: list | None = None, contradictions: list | None = None) -> dict:
    return {"plan": {"questions": ["What happens?", "Why?", "How often?", "Since when?"], "question_ids": ["Q1", "Q2", "Q3", "Q4"]},
            "findings": list(findings), "contradictions": contradictions or [], "structure": {"links": links or []}}


def states(record: dict) -> dict[str, str]:
    return {row["id"]: row["state"] for row in coverage.of_records(record)}


def test_one_finding_is_not_always_an_answer() -> None:
    record = dossier(finding("F-001", "Q1", "VERIFIED"),
                     finding("F-002", "Q2", "INFERRED"),
                     finding("F-003", "Q3", "CORROBORATED"), finding("F-004", "Q3", "UNVERIFIED"),
                     finding("F-005", "Q4", "UNVERIFIED"))
    assert states(record) == {"Q1": "ANSWERED", "Q2": "PARTIAL", "Q3": "PARTIAL", "Q4": "UNANSWERED"}
    why = {row["id"]: row["why"] for row in coverage.of_records(record)}
    assert why["Q2"] == "it rests only on inferred findings" and "F-004" in why["Q3"] and "F-005" in why["Q4"]


def test_a_question_is_contradicted_by_a_contested_finding_a_link_or_a_recorded_contradiction() -> None:
    contested = dossier(finding("F-001", "Q1", "VERIFIED"), finding("F-002", "Q1", "CONTESTED"))
    linked = dossier(finding("F-001", "Q1", "VERIFIED"), finding("F-002", "Q1", "VERIFIED"),
                     links=[{"from": "F-001", "to": "F-002", "relation": "contradicts"}])
    recorded = dossier(finding("F-001", "Q1", "VERIFIED", "EV-003.2"),
                       contradictions=[{"contradiction_id": "C-001", "sides": [["EV-003.2@1"], ["EV-004.1@1"]]}])
    for record in (contested, linked, recorded):
        assert states(record)["Q1"] == "CONTRADICTED"
    assert states(dossier(finding("F-001", "Q1", "VERIFIED"), links=[{"from": "F-001", "to": "F-009", "relation": "supports"}]))["Q1"] == "ANSWERED"


def test_the_writer_may_lower_coverage_but_never_raise_it() -> None:
    records = coverage.of_records(dossier(finding("F-001", "Q1", "VERIFIED"), finding("F-002", "Q2", "VERIFIED"),
                                          finding("F-003", "Q3", "CONTESTED")))
    final, problems = coverage.declared(records, [{"question": "Q1", "state": "partial", "missing": "the second case"},
                                                  {"question": "Q4", "state": "blocked", "why": "the logs were not reachable"}])
    assert problems == [] and {r["id"]: r["state"] for r in final} == {"Q1": "PARTIAL", "Q2": "ANSWERED", "Q3": "CONTRADICTED", "Q4": "BLOCKED"}
    _, problems = coverage.declared(records, [{"question": "Q3", "state": "partial", "missing": "x"},
                                              {"question": "Q2", "state": "partial"},
                                              {"question": "Q4", "state": "unanswered"},
                                              {"question": "Q2", "state": "answered"}])
    assert "the records show Q3 as contradicted" in problems[0]
    assert problems[1] == "coverage[1].missing: say what part of Q2 is not answered"
    assert problems[2] == "coverage[2].why: say why Q4 could not be answered"
    assert problems[3] == "coverage[3].state: partial, unanswered or blocked"
