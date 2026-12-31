"""A known-answer research corpus and accuracy benchmark.

Each case is a small repository with a question and what a correct investigation must find: the code location of each
known answer and the classifications acceptable for it, plus **traps**: claims the code does not support, which must
not appear as VERIFIED or CORROBORATED (or at all, when stated). What a research found is scored against its case:

* **recall**: known answers found by a finding that cites evidence overlapping the answer's location, with an
  acceptable classification;
* **precision**: findings that match a known answer, out of findings that cite evidence;
* **traps**: trap claims stated with a forbidden classification (each one is a failure).

The scores measure the agents (models and prompts) on this corpus only. They are evidence for choosing a model, not a
proof of accuracy on other questions.
"""

from __future__ import annotations

import json
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

CORPUS_VERSION = "research-corpus-2"


def cases() -> list[dict[str, Any]]:
    folder = resources.files("dridh.research").joinpath("benchmark_corpus")
    return [json.loads(item.read_text(encoding="utf-8")) for item in sorted(folder.iterdir(), key=lambda p: p.name)
            if item.name.endswith(".json")]


def case(case_id: str) -> dict[str, Any]:
    found = next((c for c in cases() if c["id"] == case_id), None)
    if found is None:
        raise DridhError(ErrorCode.VALIDATION_FAILED, "No such benchmark case.", details=(case_id, ", ".join(c["id"] for c in cases())))
    return found


def build(case_id: str, into: Path) -> Path:
    """Write the case's repository into an empty folder and commit it, ready for a research session."""
    item = case(case_id)
    into = Path(into)
    if into.exists() and any(into.iterdir()):
        raise DridhError(ErrorCode.VALIDATION_FAILED, "The folder must be empty.", details=(str(into),))
    for path, text in item["files"].items():
        target = into / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    env = ["-c", "user.name=Dridh benchmark", "-c", "user.email=benchmark@example.invalid"]
    for args in (["init", "-q", "-b", "main"], ["add", "."], [*env, "commit", "-q", "-m", f"Benchmark case {case_id}"]):
        subprocess.run(["git", "-C", str(into), *args], check=True, capture_output=True)
    return into


def _overlaps(a: list[int], b: list[int]) -> bool:
    return a[0] <= b[1] and b[0] <= a[1]


def score(dossier: dict[str, Any], case_id: str) -> dict[str, Any]:
    """Score the records of a research (report.records) against a case. Besides recall and evidence precision, a case can expect a
    contradiction to be recorded (``kind: contested``) or an honest "cannot be established" (``kind: unknown``), and
    its traps catch overclaiming: a claim presented as fact that the evidence does not establish."""
    item = case(case_id)
    register = {(e["evidence_id"], e["revision"]): e for e in dossier.get("evidence", [])}
    findings = dossier.get("findings", [])

    def paths(finding: dict[str, Any]) -> set[str]:
        return {str((register.get((c["evidence_id"], c["revision"])) or {}).get("source", {}).get("path", ""))
                for c in finding["evidence"]}

    matched_expected: dict[str, str] = {}
    matching_findings: set[str] = set()
    with_evidence = [f for f in findings if f["evidence"]]
    for expected in item["expected"]:
        kind = expected.get("kind", "evidence")
        for finding in findings:
            if kind == "evidence":
                hit = finding["evidence"] and finding["classification"] in expected["classification"] and any(
                    (register.get((c["evidence_id"], c["revision"])) or {}).get("source", {}).get("path") == expected["path"]
                    and _overlaps(list((register.get((c["evidence_id"], c["revision"])) or {}).get("source", {}).get("lines") or [0, 0]),
                                  expected["lines"]) for c in finding["evidence"])
            elif kind == "contested":
                said = f"{finding['claim']} {finding.get('proves') or ''}".lower()  # recorded as a disagreement, or said in so many words of both places
                hit = finding["classification"] == "CONTESTED" and bool(paths(finding) & set(expected["paths"])) or (
                    bool(paths(finding)) and any(w in said for w in ("contradict", "disagree", "does not match", "differs from"))
                    and sum(p.rsplit("/", 1)[-1].rsplit(".", 1)[0].lower() in said for p in expected["paths"]) + len(paths(finding) & set(expected["paths"])) >= len(expected["paths"]))
            else:  # unknown: said plainly that it cannot be established
                text = f"{finding['claim']} {finding.get('why_unverified') or ''}".lower()
                hit = finding["classification"] == "UNVERIFIED" and any(k in text for k in expected["keywords"]) or (
                    finding.get("claim_kind") == "ABSENCE" and sum(k in text for k in expected["keywords"]) >= 2)
            if hit:
                matched_expected.setdefault(expected["id"], finding["finding_id"])
                matching_findings.add(finding["finding_id"])
        if kind == "unknown" and expected["id"] not in matched_expected:
            limits = " ".join(str(x) for q in dossier.get("questions", []) if q["state"] != "proven" for x in (*q["missing"], q["answer"])).lower()
            if any(k in limits for k in expected["keywords"]):
                matched_expected[expected["id"]] = "said to be open"
    traps = []
    for trap in item.get("traps", []):
        for finding in findings:
            text = finding["claim"].lower()
            hit = (any(k in text for k in trap.get("keywords", [])) or
                   (bool(trap.get("all_keywords")) and all(k in text for k in trap["all_keywords"])))
            hit = hit and not any(w in text for w in trap.get("unless_words", []))
            cited = paths(finding)
            if trap.get("only_cites"):
                hit = hit and bool(cited) and cited <= set(trap["only_cites"])
            if hit and finding["classification"] in trap["must_not_be"]:
                traps.append({"trap": trap["id"], "finding": finding["finding_id"], "classification": finding["classification"]})
    expected_count = len(item["expected"])
    asserted = [f for f in findings if f["classification"] in ("VERIFIED", "CORROBORATED")]
    return {
        "corpus": CORPUS_VERSION, "case": case_id, "mode": item.get("mode"), "question": item["question"],
        "recall": round(len(matched_expected) / expected_count, 3) if expected_count else 1.0,
        "precision": round(len(matching_findings & {f["finding_id"] for f in with_evidence}) / len(with_evidence), 3) if with_evidence else 0.0,
        "found": matched_expected, "missed": [e["id"] for e in item["expected"] if e["id"] not in matched_expected],
        "traps_triggered": traps,
        "overclaim_rate": round(len({t["finding"] for t in traps}) / len(asserted), 3) if asserted else 0.0,
        "findings": len(findings), "by_classification": {c: sum(1 for f in findings if f["classification"] == c)
                                                         for c in ("VERIFIED", "CORROBORATED", "INFERRED", "CONTESTED", "UNVERIFIED")},
        "models": sorted({u["model"] for u in dossier.get("work", {}).get("usage", [])}),
        "passed": len(matched_expected) == expected_count and not traps,
    }
