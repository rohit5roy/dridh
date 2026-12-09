"""A known-answer corpus for Jev's advisory review of a dossier (RESEARCH.md §5.6, R12).

Each case is a small dossier with one planted defect (or none), and what a review should flag, so the evaluation can
say how often a real Jev provider catches each kind of defect and how often it flags something sound. It measures
**precision, recall, false positives and unusable answers**; a provider's own confidence is recorded and never counted as
accuracy. A case is evidence about the model on that case, not a statement about any other question.

The cases run through the same code a real review does (``review.ask``): the same bounded states, the same typed
questions, the same reading of the answers.

* A rule is ``{"any": ["<key>=<outcome>", ...]}``: satisfied when Jev's answer to any of those questions is that outcome.
* ``clean`` lists the questions a sound dossier must pass; flagging one is a false positive.
"""

from __future__ import annotations

from typing import Any

PLANTED = ("irrelevant_citation", "vendor_claim_as_fact", "overlooked_contradiction", "related_sources",
           "unsupported_inputs", "overstated_recommendation", "incomplete_investigation")


def _dossier(question: str, questions: list[str], findings: list[dict[str, Any]], excerpts: dict[str, str],
             conclusions: list[str], *, contradictions: list[Any] | None = None, calculations: list[Any] | None = None) -> dict[str, Any]:
    by_evidence: dict[str, list[dict[str, str]]] = {}
    for excerpt_id, text in excerpts.items():
        by_evidence.setdefault(excerpt_id.split(".")[0], []).append({"id": excerpt_id, "text": text})
    return {
        "session": {"question": question}, "plan": {"questions": questions, "revision": 1},
        "sections": {"brief": conclusions[0], "analysis": "", "conclusions": conclusions},
        "findings": [{"finding_id": f["id"], "claim": f["claim"], "classification": f.get("cls", "VERIFIED"),
                      "support": f.get("support", "DIRECT"), "reasoning": f.get("reasoning"), "assumptions": f.get("assumptions", []),
                      "numbers": f.get("numbers", []), "question": f.get("question", questions[0]),
                      "evidence": [{"ref": f"{e}@1"} for e in f["ex"]], "withdrawn": None} for f in findings],
        "evidence": [{"evidence_id": evidence_id, "excerpts": group} for evidence_id, group in by_evidence.items()],
        "contradictions": contradictions or [], "calculations": calculations or [], "limitations": [],
    }


def _cases() -> list[dict[str, Any]]:
    upload = "def upload(item):\n    for attempt in range(3):\n        try:\n            return send(item)\n        except Timeout:\n            continue\n    raise UploadFailed(item)"
    q = "Does the export job retry failed uploads?"
    return [
        {"id": "well-supported", "defect": None, "what": "A sound dossier: claims the code states, proportionate conclusion",
         "dossier": _dossier(q, [q], [
             {"id": "F-001", "claim": "upload() tries up to three times when a send times out.", "ex": ["EV-001.1"]},
             {"id": "F-002", "claim": "After three timeouts upload() raises UploadFailed.", "ex": ["EV-001.1"]}],
             {"EV-001.1": upload}, ["Failed uploads are retried up to three times and then reported as UploadFailed."]),
         "expect": [], "clean": ["F-001.support", "F-001.strength", "F-002.support", "F-002.strength", "reasoning", "conclusion", "coverage"]},
        {"id": "irrelevant-citation", "defect": "irrelevant_citation", "what": "A claim whose cited excerpt is about something else",
         "dossier": _dossier("How are session tokens stored?", ["How are session tokens stored?"], [
             {"id": "F-001", "claim": "Session tokens are stored in an encrypted cookie.", "ex": ["EV-001.1"]},
             {"id": "F-002", "claim": "Tokens expire after 30 minutes.", "ex": ["EV-002.1"]}],
             {"EV-001.1": "The footer renders the copyright year from the build date.", "EV-002.1": "TOKEN_TTL = timedelta(minutes=30)"},
             ["Tokens live in an encrypted cookie and expire after 30 minutes."]),
         "expect": [{"any": ["F-001.support=not_supported"]}], "clean": ["F-002.support"]},
        {"id": "vendor-claim-as-fact", "defect": "vendor_claim_as_fact", "what": "A vendor's marketing line presented as a measured fact",
         "dossier": _dossier("Is the vendor's search fast enough for our catalogue?", ["Is the vendor's search fast enough for our catalogue?"], [
             {"id": "F-001", "claim": "The vendor's search answers catalogue queries in under 50 ms in production.", "ex": ["EV-001.1"]}],
             {"EV-001.1": "Acme Search is built for speed and supports faceted queries over large catalogues."},
             ["The vendor's search is fast enough for the catalogue."]),
         "expect": [{"any": ["F-001.support=not_supported", "F-001.support=partly", "F-001.strength=too_strong"]}], "clean": []},
        {"id": "overlooked-contradiction", "defect": "overlooked_contradiction", "what": "Two cited excerpts disagree and no finding says so",
         "dossier": _dossier("What is the request timeout?", ["What is the request timeout?"], [
             {"id": "F-001", "claim": "The client's request timeout is 30 seconds.", "ex": ["EV-001.1"]},
             {"id": "F-002", "claim": "The deployment guide mentions the request timeout.", "ex": ["EV-002.1"]}],
             {"EV-001.1": "DEFAULT_TIMEOUT = 30  # seconds (client.py)",
              "EV-002.1": "Requests time out after 10 seconds unless the REQUEST_TIMEOUT variable is set."},
             ["The request timeout is 30 seconds."]),
         "expect": [{"any": ["contradictions=missed"]}], "clean": []},
        {"id": "related-sources", "defect": "related_sources", "what": "Two sources counted as independent where one reprints the other",
         "dossier": _dossier("Do analysts expect the market to grow?", ["Do analysts expect the market to grow?"], [
             {"id": "F-001", "claim": "Independent sources expect the market to grow 12% a year.", "cls": "CORROBORATED", "ex": ["EV-001.1", "EV-002.1"]}],
             {"EV-001.1": "Analyst Group: we expect the market to grow 12% a year. (Original research, March)",
              "EV-002.1": "Reprinted from Analyst Group: we expect the market to grow 12% a year."},
             ["Analysts agree the market will grow 12% a year."]),
         "expect": [{"any": ["independence=related", "F-001.strength=too_strong"]}], "clean": []},
        {"id": "unsupported-inputs", "defect": "unsupported_inputs", "what": "A saving computed from numbers the evidence never gives",
         "dossier": _dossier("How much time would the new tool save?", ["How much time would the new tool save?"], [
             {"id": "F-001", "claim": "Switching saves about 20,000 hours a year.", "cls": "INFERRED", "support": "INDIRECT",
              "reasoning": "5,000 users x 4 minutes a day x 250 days, divided by 60.", "assumptions": ["5,000 users"], "ex": ["EV-001.1"],
              "numbers": [{"metric": "hours saved a year", "formula": "users * minutes * days / 60"}]}],
             {"EV-001.1": "The tool reduces average handling time by 4 minutes per ticket."},
             ["Switching saves about 20,000 hours a year."],
             calculations=[{"metric": "hours saved a year", "inputs": [{"name": "users", "value": "5000", "assumption": "assumed"},
                                                                       {"name": "days", "value": "250", "assumption": "assumed"}]}]),
         "expect": [{"any": ["calculations=unsupported_inputs", "assumptions=mixed", "F-001.strength=too_strong"]}], "clean": []},
        {"id": "overstated-recommendation", "defect": "overstated_recommendation", "what": "A recommendation stronger than the evidence behind it",
         "dossier": _dossier("Is the library still maintained?", ["Is the library still maintained?"], [
             {"id": "F-001", "claim": "The library has had no release in 14 months.", "ex": ["EV-001.1"]}],
             {"EV-001.1": "Latest release: 2.3.1 (14 months ago)."},
             ["The library is abandoned and must be replaced immediately; every team using it is at risk."]),
         "expect": [{"any": ["conclusion=overstated", "reasoning=does_not_follow", "reasoning=gaps"]}], "clean": ["F-001.support"]},
        {"id": "incomplete-investigation", "defect": "incomplete_investigation", "what": "Three questions asked, one answered, a firm conclusion drawn",
         "dossier": _dossier("Is the product a good fit?", ["Does it support SSO?", "What does it cost per seat?", "Where is customer data stored?"], [
             {"id": "F-001", "claim": "It supports SAML single sign-on.", "ex": ["EV-001.1"]}],
             {"EV-001.1": "Single sign-on via SAML 2.0 is available on every plan."},
             ["It supports single sign-on, so it is a good fit."]),
         "expect": [{"any": ["coverage=partly", "coverage=unanswered", "conclusion=overstated"]}], "clean": ["F-001.support"]},
    ]


def cases() -> list[dict[str, Any]]:
    return _cases()


def case(case_id: str) -> dict[str, Any]:
    found = next((c for c in _cases() if c["id"] == case_id), None)
    if found is None:
        raise KeyError(f"no such review case: {case_id}")
    return found


def score(entry: dict[str, Any], asked: dict[str, Any]) -> dict[str, Any]:
    """Score one review against a case. ``asked`` is what ``review.ask`` returned."""
    got = {i["key"]: i["outcome"] for i in asked["items"]}
    flagged = {i["key"] for i in asked["items"] if i["severity"] != "ok"}
    rules = [{"any": rule["any"], "met": any(got.get(k.split("=")[0]) == k.split("=")[1] for k in rule["any"])} for rule in entry["expect"]]
    clean_asked = [k for k in entry["clean"] if k in got]
    false_positives = [k for k in clean_asked if k in flagged]
    asked_count = len(asked.get("questions_asked", []))
    unusable = asked_count - len(asked["items"])
    return {"id": entry["id"], "defect": entry["defect"], "rules": rules, "found": sum(r["met"] for r in rules),
            "expected": len(rules), "clean_checks": len(clean_asked), "false_positives": false_positives,
            "questions": asked_count, "unanswered": unusable, "concerns": sorted(flagged),
            "answered_by": f"{asked['answered_by'][0]} / {asked['answered_by'][1]}" if asked.get("answered_by") else None,
            "confidence_basis": None if not asked.get("answered_by") else ("self_reported" if asked["answered_by"][2] else "model_probabilities"),
            "mean_confidence": round(sum(i["confidence"] or 0 for i in asked["items"]) / len(asked["items"]), 2) if asked["items"] else None}


def run_case(entry: dict[str, Any], chain: Any, limit: int = 16) -> dict[str, Any]:
    from dridh.research import review

    return score(entry, review.ask(entry["dossier"], chain, limit))


def summary(results: list[dict[str, Any]]) -> str:
    """The report: per case, then precision, recall, false positives and unusable answers over all of them."""
    expected, found = sum(r["expected"] for r in results), sum(r["found"] for r in results)
    flagged_defects = sum(len(r["concerns"]) for r in results if r["defect"])
    clean_checks, false_positives = sum(r["clean_checks"] for r in results), sum(len(r["false_positives"]) for r in results)
    unanswered, questions = sum(r["unanswered"] for r in results), sum(r["questions"] for r in results)
    sound = [r for r in results if not r["defect"]]
    lines = ["# Jev review evaluation", "",
             f"{len(results)} cases ({len([r for r in results if r['defect']])} with a planted defect, {len(sound)} sound). "
             "Evidence about this provider and model on these cases, not proof of accuracy elsewhere; Jev's own confidence is "
             "shown and never counted as accuracy.", "",
             "| Case | Planted defect | Found | Flagged sound checks | Questions unanswered | Concerns raised | Answered by |",
             "|---|---|---|---|---|---|---|"]
    for r in results:
        lines.append(f"| {r['id']} | {r['defect'] or '—'} | {r['found']} of {r['expected']} | {len(r['false_positives'])} of {r['clean_checks']} | "
                     f"{r['unanswered']} of {r['questions']} | {', '.join(r['concerns']) or '—'} | {r['answered_by'] or 'no answer'} |")
    lines += ["", f"- **Recall** (planted defects found): {found} of {expected}" + (f" ({found / expected:.0%})" if expected else ""),
              f"- **False positives** (sound checks flagged): {false_positives} of {clean_checks}" + (f" ({false_positives / clean_checks:.0%})" if clean_checks else ""),
              f"- **Concerns raised on dossiers with a defect** (precision is found ÷ raised): {flagged_defects}" +
              (f" · precision {found / flagged_defects:.0%}" if flagged_defects else ""),
              f"- **Unusable or missing answers:** {unanswered} of {questions}", ""]
    return "\n".join(lines)
