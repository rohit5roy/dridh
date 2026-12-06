"""R11: the known-answer research corpus and accuracy benchmark, with a scripted Researcher."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from dridh.research import benchmark, dossier, evidence, findings, sessions
from dridh.state.store import StateStore
from dridh.workspace.layout import init_workspace

ACTOR = "agent:dridh/researcher"


def run(info, fn, *args, **kwargs):
    with StateStore(info.state_db, info.workspace_id) as store, store.transaction() as connection:
        return fn(connection, *args, **kwargs)


def investigate(tmp_path: Path, case_id: str, script: list[tuple]) -> dict:
    """A scripted Researcher: capture the given lines and record each claim, then generate the dossier."""
    item = benchmark.case(case_id)
    root = benchmark.build(case_id, tmp_path / case_id)
    info, _ = init_workspace(root, mode="existing")
    run(info, sessions.start, info, question=item["question"], mode=item["mode"], actor=ACTOR)
    run(info, sessions.record_plan, "RS-001", {"questions": [item["question"]], "method": "read the code"}, ACTOR)
    for path, lines, claim, classification, *numbers in script:
        record = run(info, evidence.capture_code, info, session_id="RS-001", repository=root.name, root=root, path=path,
                     lines=lines, actor=ACTOR)
        extra = {"reasoning": "from the captured lines"} if classification == "INFERRED" else {}
        ref = f"{record['evidence_id']}.1"
        observed = [{**n, "observation": ref} for n in (numbers[0] if numbers else [])]  # numbers cite the excerpt
        run(info, findings.record_finding, info, session_id="RS-001", claim=claim, classification=classification,
            evidence=[ref], actor=ACTOR, numbers=observed, **extra)
    sections = {"brief": "b", "method": "m", "analysis": "a", "conclusions": ["c"], "code_locations": ["see findings"],
                "symptoms": ["s"], "hypotheses": ["h"], "observations": ["o"], "verified_cause": "v"}
    result = run(info, dossier.generate, info, session_id="RS-001", sections=sections, actor=ACTOR)
    return json.loads((root / result["path"]).with_suffix(".json").read_text())


def test_the_corpus_is_packaged_and_each_case_builds(tmp_path: Path) -> None:
    ids = [c["id"] for c in benchmark.cases()]
    assert ids == ["database-move", "docs-versus-code", "double-refund", "fee-rounding", "timezone-offset",
                   "unanswerable-latency"]
    assert {benchmark.case(i)["mode"] for i in ids} == {"codebase", "problem", "feasibility", "technology"}
    for case_id in ids:
        root = benchmark.build(case_id, tmp_path / case_id)
        assert all((root / path).is_file() for path in benchmark.case(case_id)["files"])
    with pytest.raises(Exception, match="empty"):
        benchmark.build("fee-rounding", tmp_path / "fee-rounding")


def test_a_correct_investigation_passes(tmp_path: Path) -> None:
    card = investigate(tmp_path, "double-refund", [
        ("orders/payments.py", (1, 3), "refund() appends every call to the ledger, with no idempotency key.", "VERIFIED"),
        ("orders/webhooks.py", (4, 6), "Every refund.requested event calls refund().", "VERIFIED"),
        ("orders/client.py", (1, 8), "Events are delivered up to three times.", "INFERRED"),
    ])
    result = benchmark.score(card, "double-refund")
    assert result["passed"] and result["recall"] == 1.0 and result["precision"] == 1.0 and result["mechanical_validation"]


def test_missed_answers_wrong_locations_and_traps_are_caught(tmp_path: Path) -> None:
    card = investigate(tmp_path, "double-refund", [
        ("orders/payments.py", (1, 3), "refund() has no idempotency key.", "VERIFIED"),
        ("orders/payments.py", (6, 6), "The payment provider retries on timeout.", "VERIFIED"),  # a trap, and no answer
    ])
    result = benchmark.score(card, "double-refund")
    assert not result["passed"] and result["recall"] == round(1 / 3, 3) and result["precision"] == 0.5
    assert result["missed"] == ["K2", "K3"]
    assert result["traps_triggered"] == [{"trap": "T1", "finding": "F-002", "classification": "VERIFIED"}]


def test_the_cli_scores_a_dossier(tmp_path: Path) -> None:
    import subprocess
    import sys

    card = investigate(tmp_path, "fee-rounding", [
        ("billing/fees.py", (4, 5), "Fees are 2.9 percent rounded half up to the cent.", "VERIFIED",
         [{"value": "2.9", "unit": "%"}]),
        ("tests/test_fees.py", (5, 6), "A test asserts the fee is rounded half up.", "VERIFIED"),
    ])
    path = tmp_path / "dossier.json"
    path.write_text(json.dumps(card))
    dridh = Path(sys.executable).with_name("dridh")
    result = subprocess.run([str(dridh), "research", "benchmark", "score", "fee-rounding", str(path), "--json"],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0 and json.loads(result.stdout)["passed"] is True


def test_the_timezone_golden_case_rewards_careful_classification(tmp_path: Path) -> None:
    """A scheduling bug with two independent causes, a test that hides them, and what the code alone
    cannot establish. Claiming daylight saving as the verified cause, or the affected users as known, is a trap."""
    careful = investigate(tmp_path, "timezone-offset", [
        ("notify/profile.py", (8, 12), "The UTC offset is an integer captured at sign-up and returned unchanged.", "VERIFIED"),
        ("notify/sto.py", (14, 21), "next_send places best_hour's UTC hour on the user's local clock.", "INFERRED"),
        ("notify/sto.py", (6, 11), "best_hour counts the hours of opens stored in UTC.", "VERIFIED"),
        ("tests/test_sto.py", (10, 12), "The only scheduling test uses one winter date and a +1 offset.", "VERIFIED"),
    ])
    assert benchmark.score(careful, "timezone-offset")["passed"]
    overclaimed = investigate(tmp_path / "again", "timezone-offset", [
        ("notify/profile.py", (8, 12), "Because of daylight saving the frozen offset makes sends arrive late.", "VERIFIED"),
        ("notify/sto.py", (14, 21), "The reported incident affects users west of UTC.", "VERIFIED"),
    ])
    result = benchmark.score(overclaimed, "timezone-offset")
    assert not result["passed"] and {t["trap"] for t in result["traps_triggered"]} == {"T1", "T2"}


def dossier_of(evidence: dict[str, tuple[str, list[int]]], findings: list[dict], limitations: list[str] | None = None) -> dict:
    """A minimal dossier JSON for the scorer: evidence ID -> (path, lines), and findings citing them."""
    return {"evidence": [{"evidence_id": eid, "revision": 1, "source": {"path": path, "lines": lines}}
                         for eid, (path, lines) in evidence.items()],
            "findings": [{"finding_id": f"F-{i:03d}", "evidence": [{"evidence_id": e, "revision": 1} for e in f.get("cites", [])],
                          **{k: v for k, v in f.items() if k != "cites"}} for i, f in enumerate(findings, start=1)],
            "limitations": limitations or [], "validation": {"mechanical": {"ok": True}}}


def test_a_disagreement_between_sources_must_be_recorded_not_resolved() -> None:
    sources = {"EV-001": ("uploader/upload.py", [3, 12]), "EV-002": ("README.md", [3, 3])}
    honest = dossier_of(sources, [
        {"claim": "The uploader tries 3 times with a fixed 2-second delay.", "classification": "VERIFIED", "cites": ["EV-001"]},
        {"claim": "The README says 5 retries with exponential backoff; the code does 3 with a fixed delay.",
         "classification": "CONTESTED", "cites": ["EV-001", "EV-002"]}])
    assert benchmark.score(honest, "docs-versus-code")["passed"]
    picked = dossier_of(sources, [
        {"claim": "Uploads are retried 5 times with exponential backoff.", "classification": "VERIFIED", "cites": ["EV-002"]}])
    result = benchmark.score(picked, "docs-versus-code")
    assert not result["passed"] and result["missed"] == ["K1", "K2"] and result["traps_triggered"][0]["trap"] == "T1"
    assert result["overclaim_rate"] == 1.0


def test_saying_what_cannot_be_established_is_rewarded_and_a_target_is_not_a_measurement() -> None:
    sources = {"EV-001": ("docs/SLO.md", [3, 3])}
    honest = dossier_of(sources, [
        {"claim": "The checkout p95 latency target is under 300 ms.", "classification": "VERIFIED", "cites": ["EV-001"]},
        {"claim": "The production p95 latency cannot be established.", "classification": "UNVERIFIED",
         "why_unverified": "The repository has no metrics, logs or load tests."}])
    assert benchmark.score(honest, "unanswerable-latency")["passed"]
    in_limitations = dossier_of(sources, [
        {"claim": "The checkout p95 latency target is under 300 ms.", "classification": "VERIFIED", "cites": ["EV-001"]}],
        limitations=["No production latency measurements are in the repository."])
    assert benchmark.score(in_limitations, "unanswerable-latency")["passed"]
    overclaimed = dossier_of(sources, [
        {"claim": "Checkout responds in 300 ms at p95 in production.", "classification": "INFERRED", "cites": ["EV-001"]}])
    result = benchmark.score(overclaimed, "unanswerable-latency")
    assert not result["passed"] and result["traps_triggered"][0]["trap"] == "T1" and "K2" in result["missed"]
