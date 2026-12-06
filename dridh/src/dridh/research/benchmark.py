"""A known-answer research corpus and accuracy benchmark (RESEARCH.md §12 R11).

Each case is a small repository with a question and what a correct investigation must find: the code location of each
known answer and the classifications acceptable for it, plus **traps**: claims the code does not support, which must
not appear as VERIFIED or CORROBORATED (or at all, when stated). A dossier is scored against its case:

* **recall**: known answers found by a finding that cites evidence overlapping the answer's location, with an
  acceptable classification;
* **precision**: findings that match a known answer, out of findings that cite evidence;
* **traps**: trap claims stated with a forbidden classification (each one is a failure);
* **mechanical**: whether the dossier's own mechanical validation passed.

The scores measure the Researcher (model and prompt) on this corpus only. They are evidence for choosing a model, not a
proof of accuracy on other questions.
"""

from __future__ import annotations

import json
import subprocess
from importlib import resources
from pathlib import Path
from typing import Any

from dridh.common.errors import DridhError, ErrorCode

CORPUS_VERSION = "research-corpus-1"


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
    """Score a dossier's canonical JSON against a case."""
    item = case(case_id)
    register = {(e["evidence_id"], e["revision"]): e for e in dossier.get("evidence", [])}
    matched_expected: dict[str, str] = {}
    matching_findings: set[str] = set()
    with_evidence = [f for f in dossier.get("findings", []) if f["evidence"]]
    for finding in with_evidence:
        for cited in finding["evidence"]:
            source = (register.get((cited["evidence_id"], cited["revision"])) or {}).get("source", {})
            for expected in item["expected"]:
                if (source.get("path") == expected["path"] and source.get("lines")
                        and _overlaps(list(source["lines"]), expected["lines"])
                        and finding["classification"] in expected["classification"]):
                    matched_expected.setdefault(expected["id"], finding["finding_id"])
                    matching_findings.add(finding["finding_id"])
    traps = []
    for trap in item.get("traps", []):
        for finding in dossier.get("findings", []):
            text = finding["claim"].lower()
            hit = (any(k in text for k in trap.get("keywords", [])) or
                   (bool(trap.get("all_keywords")) and all(k in text for k in trap["all_keywords"])))
            if hit and finding["classification"] in trap["must_not_be"]:
                traps.append({"trap": trap["id"], "finding": finding["finding_id"], "classification": finding["classification"]})
    expected_count = len(item["expected"])
    return {
        "corpus": CORPUS_VERSION, "case": case_id, "question": item["question"],
        "recall": round(len(matched_expected) / expected_count, 3) if expected_count else 1.0,
        "precision": round(len(matching_findings) / len(with_evidence), 3) if with_evidence else 0.0,
        "found": matched_expected, "missed": [e["id"] for e in item["expected"] if e["id"] not in matched_expected],
        "traps_triggered": traps,
        "mechanical_validation": bool(dossier.get("validation", {}).get("mechanical", {}).get("ok")),
        "researcher_model": dossier.get("reproducibility", {}).get("researcher_model", {}),
        "passed": len(matched_expected) == expected_count and not traps,
    }
