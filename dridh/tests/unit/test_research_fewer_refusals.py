"""What a careful agent writes is taken as it is meant: places in the code are no numbers, a rate is a percentage, a ratio has no unit."""

from decimal import Decimal

import pytest

from dridh.common.errors import DridhError
from dridh.research import benchmark, calculator, findings, question, report

DOSSIER = {"findings": [{"finding_id": "Q1-F1", "claim": "fee multiplies by 0.029 and rounds to 0.01", "numbers": [{"value": "0.029", "unit": "rate"}], "evidence": []},
                        {"finding_id": "Q1-F2", "claim": "docs/fees.md says that it charges 2.9 percent", "numbers": [], "evidence": []},
                        {"finding_id": "Q1-F3", "claim": "A seat costs 29 USD a month", "numbers": [{"value": "29", "unit": "USD/month"}], "evidence": []},
                        {"finding_id": "Q1-F4", "claim": "A call costs 0.5 USD", "numbers": [], "evidence": []}]}


def wrong(sentence, *refs):
    return report._check_numbers("answer.text", sentence, list(refs), DOSSIER, {}, [])


@pytest.mark.parametrize("sentence, ref", [
    ("It is rounded in billing/fees.py:4-5, called from tests/test_fees.py:6.", "Q1-F1"),
    ("Change line 3, or lines 7 to 9.", "Q1-F1"),
    ("The fee is 2.9% of the amount.", "Q1-F1"),  # the code says 0.029
    ("The fee is 2.9 percent.", "Q1-F2"),
    ("A seat costs 29 USD a month.", "Q1-F3"),
])
def test_right_sentences_pass(sentence, ref):
    assert wrong(sentence, ref) == []


@pytest.mark.parametrize("sentence, ref", [
    ("The fee is 3.9%.", "Q1-F1"), ("The fee is 2.9 USD.", "Q1-F2"), ("It saves 29%.", "Q1-F3"), ("It saves 2900%.", "Q1-F3"), ("It takes 50%.", "Q1-F4"), ("It takes 5 days, see fees.py:4.", "Q1-F1"),
])
def test_wrong_numbers_are_still_seen(sentence, ref):
    assert wrong(sentence, ref)


def test_an_amount_times_a_ratio_is_an_amount():
    assert calculator.parse_unit("ratio") == {} and calculator.parse_unit("USD*rate") == {"USD": 1}
    assert calculator.parse_unit("%") == {"%": 1} and calculator.parse_unit("USD/month") == {"USD": 1, "month": -1}


def scored(case, *findings):
    evidence = [{"evidence_id": f"EV-{n}", "revision": 1, "source": {"path": path, "lines": [1, 20]}} for n, path in enumerate(("README.md", "uploader/upload.py"))]
    return benchmark.score({"findings": [{"finding_id": f"Q1-F{n}", "classification": "VERIFIED", "claim_kind": "FACT", "proves": "", "evidence": [], **f} for n, f in enumerate(findings)],
                            "evidence": evidence}, case)


def test_a_case_counts_what_was_said_and_not_only_its_label():
    code = [{"evidence_id": "EV-1", "revision": 1}]
    assert scored("docs-versus-code", {"claim": "The code tries three times.", "proves": "It contradicts README.md.", "evidence": code})["found"]["K2"] == "Q1-F0"
    assert "K2" in scored("docs-versus-code", {"claim": "The code tries three times.", "evidence": code})["missed"]
    assert "K2" in scored("unanswerable-latency", {"claim": "No test looks at the latency.", "claim_kind": "ABSENCE"})["missed"]
    assert "K2" not in scored("unanswerable-latency", {"claim": "Nothing here says how the p95 latency is measured.", "claim_kind": "ABSENCE"})["missed"]
    trap = {"claim": "No test shows whether ROUND_HALF_UP rather than ROUND_HALF_EVEN is used."}
    assert scored("fee-rounding", trap)["traps_triggered"] == [] and scored("fee-rounding", {"claim": "It uses ROUND_HALF_EVEN."})["traps_triggered"]


def test_a_decimal_is_compared_as_it_is_written():
    assert report._written("at 2.9 percent")[0] | {} == {"value": Decimal("2.9"), "tolerance": Decimal("0.05"), "unit": "%", "period": None, "text": "2.9"}


def test_prices_without_a_gap_between_them_are_no_fault():
    """The cells of a table may stand on a page as "0.02500.0034": that is no number, and nothing to stumble over."""
    quote = [{"text": "Germany 0.13650.055 North America 0.02500.0034 fee 0.029"}]
    findings._stated("Germany costs 0.055 USD", quote, [{"value": "0.055", "unit": "USD"}])
    findings._stated("The fee is 2.9 percent", quote, [])
    with pytest.raises(DridhError, match="not in its quotes"):
        findings._stated("Germany costs 0.99 USD", quote, [])


@pytest.mark.parametrize("text", ["The Q1 dossier lists forty options.", "All have Q3 findings.", "A reviewer note flags one name.", "Dated evidence is not missing: it is there.",
                                  "It has no findings in these records.", "They tie at the top of the recorded scores."])
def test_words_only_an_insider_understands_are_seen(text):
    assert question.from_inside(text)


@pytest.mark.parametrize("text", ["Revenue grew in Q3 2026.", "Q3 was the best quarter.", "It keeps records of each job [Q2-F1].", "The option \u201cRecords\u201d fits.", "Nothing is missing.",
                                  "It scores 90 of 100.", "Evidence for this is weak."])
def test_ordinary_words_pass(text):
    assert question.from_inside(text) == ""


def test_a_reason_is_shown_without_its_inner_numbers():
    given = "Meets all Q2 must-haves: retries (Q2-F1, https://a.example/x), MIT licence per https://a.example/licence (Q2-F3), and v3.1 (2026-12-10). (misses M1)"
    assert question.plain_reason(given) == "Meets all must-haves: retries, MIT licence, and v3.1 (2026-12-10)."


def test_short_names_of_must_haves_are_said_in_words():
    must = {"M1": "free", "M3": "still maintained"}
    assert question.plain_reason("MIT licence. Passes M1-M5. (misses M3)", must) == "MIT licence. Passes the must-haves."
    assert question.plain_reason("Fails M3 (last commit 2019), see EV-012.", must) == "Fails \u201cstill maintained\u201d, see."
    assert question.plain_reason("Meets M1, M3 and M4", must) == "Meets several must-haves"


PROVEN = {"findings": [{**f, "classification": "VERIFIED", "proof": "first-hand", "judged": "proven"} for f in DOSSIER["findings"]]}


@pytest.mark.parametrize("text", ["It ran on version zero point seven zero [Q1-F1].", "It waits sixty seconds [Q1-F1].", "It lost nothing in nine hundred jobs [Q1-F1]."])
def test_a_number_in_words_does_not_get_around_the_check(text):
    assert any("write a number in digits" in p for p in report._check_prose("answer.text", report.FACT, text, PROVEN, {}, {"Q1-F1"}, []))


def test_small_counts_may_be_words():
    assert not any("digits" in p for p in report._check_prose("answer.text", report.FACT, "Two of the five options need one more service [Q1-F1].", PROVEN, {}, {"Q1-F1"}, []))


def compared(count=3, totals=("75", "75", "59")):
    names = [f"Option {n}" for n in range(1, count + 1)]
    return {"must_haves": [], "criteria": [{"id": "run", "name": "Little to run", "weight": "100", "why": "x", "based_on": "judgement", "kind": "categorical"}],
            "candidates": [{"key": n, "name": n, "stage": "short" if i < 3 else "out", "why": "It has no retries", "finding": ""} for i, n in enumerate(names)],
            "cells": [{"option": names[0], "criterion": "run", "state": "SUPPORTED", "value": "one_extra_service", "unit": None, "finding": "Q1-F1"},
                      {"option": names[1], "criterion": "run", "state": "MISSING", "why": "No source says it (EV-012)"}],
            "scores": {"names": {n: n for n in names}, "out_of": "75", "leader": names[0], "results": [{"option": n, "total": [t, t]} for n, t in zip(names, totals, strict=False)],
                       "sensitivity": [{"criterion": "run", "weight_change": c, "lead": "0"} for c in ("-10", "10")]}}


def test_a_tie_has_no_leader():
    tie, clear = "\n".join(report._compared("scores", compared())), "\n".join(report._compared("scores", compared(totals=("75", "70", "59"))))
    assert "Option 1 and Option 2 have the same score" in tie and "leads" not in tie and "holds" not in tie and "The other 25 points" in tie
    assert "Option 1 (leads)" in clear and "same score" not in clear
    assert report._compared("sensitivity", compared()) == [] and report._compared("sensitivity", compared(totals=("75", "70", "59")))


def test_a_long_list_of_options_stands_at_the_end():
    few, many = "\n".join(report._compared("long_list", compared())), "\n".join(report._compared("long_list", compared(40)))
    assert "| Option 1 | Looked at closely | See" in few
    assert "We found 40 options: 37 ruled out; 3 looked at closely (Option 1, Option 2, Option 3)." in many and "| Option 9 |" not in many and "Every option we found" in many
    table = "\n".join(report._compared("matrix", compared()))
    assert "one extra service" in table and "EV-012" not in table and "not known" in table


def test_what_makes_a_report_hard_to_read_is_counted():
    same = "a killed worker leaves its jobs waiting until the lease ends and the next check has run"
    fields = [("answer.text", report.FACT, "Pick Alpha. " * 60), ("risks[0].text", report.FACT, "It " + "really " * 45 + "works."),
              ("together.text", report.FACT, f"In short, {same}."), ("actions[0].text", report.JUDGEMENT, f"Remember that {same}."), ("words[0].means", report.FREE, "long " * 60)]
    found = report._plain(fields)
    assert len(found) == 3 and "answer.text: 120 words, at most 90" in found[0] and "risks[0].text: a sentence of 47 words" in found[1] and "actions[0].text: says the same as together.text" in found[2]
    assert report._plain([("answer.text", report.FACT, "Pick Alpha. It needs nothing else to run.")]) == []
