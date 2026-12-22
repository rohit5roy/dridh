"""research.report.context pages a large dossier: a table of contents and parts that each fit under a tool answer's limit."""
from __future__ import annotations

import json

from dridh.research import report


def _generic_dossier(findings: int = 300, evidence: int = 120) -> dict:
    return {
        "schema": "dridh.research.dossier/1",
        "session": {"id": "RS-001", "mode": "technology", "question": "Which job queue libraries suit a small Python service?"},
        "sections": {"brief": "A generic question. " * 40, "method": "Read the documentation of each option. " * 30,
                     "analysis": "Option notes. " * 200, "conclusions": [f"Conclusion {n}: it depends on the load." for n in range(20)]},
        "findings": [{"finding_id": f"F-{n:03d}", "claim": f"Library {n % 7} documents feature {n} in its guide. " * 4,
                      "classification": "VERIFIED", "evidence": [{"evidence_id": f"EV-{n % evidence:03d}", "ref": f"EV-{n % evidence:03d}.1@1"}],
                      "reasoning": "The guide states it. " * 6} for n in range(1, findings + 1)],
        "evidence": [{"evidence_id": f"EV-{n:03d}", "source": {"url": f"https://example.invalid/docs/{n}"},
                      "excerpts": [{"id": f"EV-{n:03d}.1", "text": "An excerpt from a generic documentation page. " * 14}]} for n in range(1, evidence + 1)],
        "limitations": [], "calculations": [], "contradictions": [],
    }


def _size(value) -> int:
    return len(json.dumps(value, sort_keys=True))


def test_a_150_kb_dossier_is_paged_under_the_limit_with_a_table_of_contents() -> None:
    dossier = _generic_dossier()
    assert _size(dossier) > 150_000
    pages = report.pages(dossier)
    assert len(pages) >= 5
    assert all(_size(page["content"]) <= report.PAGE_CHARS for page in pages), [_size(p["content"]) for p in pages]
    assert all(page["what"] for page in pages)                                   # the table of contents names each page
    # nothing is lost: the pages, put back together, are the dossier
    rebuilt: dict = {}
    for page in pages:
        for key, value in page["content"].items():
            if isinstance(value, list) and isinstance(rebuilt.get(key), list):
                rebuilt[key].extend(value)
            elif isinstance(value, dict) and isinstance(rebuilt.get(key), dict):
                rebuilt[key].update(value)
            else:
                rebuilt[key] = value
    assert rebuilt == dossier


def test_a_small_dossier_is_one_page_and_one_huge_text_is_split_in_order() -> None:
    small = _generic_dossier(findings=3, evidence=2)
    assert len(report.pages(small)) == 1
    huge = {"evidence": [{"evidence_id": "EV-001", "excerpts": [{"id": "EV-001.1", "text": "word " * 20_000}]}]}
    pages = report.pages(huge)
    assert len(pages) >= 4 and all(_size(p["content"]) <= report.PAGE_CHARS for p in pages)
    assert all(p["content"]["evidence"][0]["evidence_id"] == "EV-001" for p in pages)   # every part says whom it belongs to
    text = "".join(p["content"]["evidence"][0]["excerpts"][0]["text"].split("] ", 1)[1] for p in pages)
    assert text == "word " * 20_000                                              # the chunks, in order, are the original text
