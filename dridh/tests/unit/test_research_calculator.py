"""The research calculator: Dridh does the sums, never a model."""
from __future__ import annotations

import ast
import builtins
import inspect
from decimal import Decimal
from pathlib import Path

import pytest

from dridh.common.errors import DridhError
from dridh.research import calculator
from dridh.research.calculator import compute, convert, parse_unit


def record(formula: str, unit: str, **inputs) -> dict:
    return {"formula": formula, "unit": unit,
            "inputs": [{"name": n, "value": v[0], "unit": v[1], "finding": "Q1-F1", **(v[2] if len(v) > 2 else {})}
                       for n, v in inputs.items()]}


def out(formula: str, unit: str, **inputs) -> dict:
    return compute(record(formula, unit, **inputs))["output"]


def test_the_market_value_example() -> None:
    result = out("potential_customers * annual_spend", "INR/year",
                 potential_customers=("100000", "person"), annual_spend=("1200", "INR/person/year"))
    assert result == {"value": "120000000", "unit": "INR/year"}


@pytest.mark.parametrize("formula", [
    "a.real", "a[0]", "'a'", '"a"', "a ** 2", "a ^ 2", "round(a, n=2)", "abs(a)", "__import__('os')", "eval(a)",
    "a if a else a", "a == a", "a; a", "lambda: a", "a % 2", "[a]", "{a}", "a @ a", "open('x')", "sum(a for a in a)",
])
def test_unsupported_expressions_are_refused_at_parse_time(formula: str) -> None:
    with pytest.raises(DridhError):
        out(formula, "1", a=("2", "1"))


@pytest.mark.parametrize("formula", ["b + 1", "min(a)", "max(a)", "round(a)", "round(a, 13)", "round(a, 1.5)",
                                     "round(a, b)", "sum()", "min", "a +", "(a", "a)", ""])
def test_unknown_names_and_wrong_argument_counts_or_types_are_refused(formula: str) -> None:
    with pytest.raises(DridhError):
        out(formula, "1", a=("2", "1"))


def test_decimal_precision_and_half_to_even_rounding() -> None:
    assert out("a + b", "1", a=("0.1", "1"), b=("0.2", "1"))["value"] == "0.3"  # never 0.30000000000000004
    assert out("round(a, 0)", "1", a=("2.5", "1"))["value"] == "2"
    assert out("round(a, 0)", "1", a=("3.5", "1"))["value"] == "4"
    assert out("round(a, 2)", "1", a=("1.005", "1"))["value"] == "1.00"
    assert out("a / b", "1", a=("1", "1"), b=("3", "1"))["value"] == str(Decimal(1) / Decimal(3))  # 28 digits
    assert len(out("a / b", "1", a=("1", "1"), b=("3", "1"))["value"].replace("0.", "")) == 28


def test_a_decimal_is_taken_as_it_is_written_and_nothing_else_counts_as_a_number():
    assert str(calculator.parse_value(24.95)[0]) == "24.95" and str(calculator.parse_value("24.95")[0]) == "24.95"
    for wrong in (True, None, [1], "many"):
        with pytest.raises(DridhError):
            calculator._decimal(wrong)


@pytest.mark.parametrize(("said", "unit"), [("USD per month", "USD/month"), ("jobs a day", "jobs/day"), ("% delivered", "%"), ("score (1-5)", "score"), ("USD per 1,000 jobs", None)])
def test_a_unit_may_be_written_as_people_write_it(said, unit):
    if unit is None:
        with pytest.raises(DridhError):
            calculator.parse_unit(said)
    else:
        assert calculator.format_unit(calculator.parse_unit(said)) == unit


@pytest.mark.parametrize(("formula", "b"), [("a / b", ("0", "1")), ("a / (b - b)", ("2", "1")), ("a / b", (["-1", "1"], "1"))])
def test_division_by_zero_or_a_range_containing_zero_is_refused(formula: str, b) -> None:
    with pytest.raises(DridhError, match="Division by zero"):
        out(formula, "1", a=("1", "1"), b=b)


def test_ranges_use_interval_arithmetic_and_say_the_bounds_are_conservative() -> None:
    assert out("a + b", "1", a=(["1", "2"], "1"), b=(["10", "20"], "1"))["value"] == ["11", "22"]
    assert out("a - b", "1", a=(["1", "2"], "1"), b=(["10", "20"], "1"))["value"] == ["-19", "-8"]
    assert out("a * b", "1", a=(["-1", "2"], "1"), b=(["3", "4"], "1"))["value"] == ["-4", "8"]
    assert out("-a", "1", a=(["1", "2"], "1"))["value"] == ["-2", "-1"]
    assert out("a - a", "1", a=(["1", "2"], "1"))["value"] == ["-1", "1"]  # conservative, not 0
    assert out("min(a, b)", "1", a=(["1", "5"], "1"), b=(["2", "3"], "1"))["value"] == ["1", "3"]
    assert out("max(a, b)", "1", a=(["1", "5"], "1"), b=(["2", "3"], "1"))["value"] == ["2", "5"]
    assert compute(record("a + b", "1", a=(["1", "2"], "1"), b=("3", "1")))["conservative_bounds"] is True
    with pytest.raises(DridhError):
        out("a", "1", a=(["2", "1"], "1"))


def test_units_follow_the_rules_and_the_declared_unit_is_verified() -> None:
    assert parse_unit("INR/person/year") == {"INR": 1, "person": -1, "year": -1}
    assert parse_unit("m^2") == {"m": 2} and parse_unit("1") == {}
    with pytest.raises(DridhError, match="same unit"):
        out("a + b", "INR", a=("1", "INR"), b=("1", "USD"))
    with pytest.raises(DridhError, match="same unit"):
        out("max(a, b)", "INR", a=("1", "INR"), b=("1", "person"))
    with pytest.raises(DridhError, match="declared unit"):
        out("a * b", "INR", a=("1", "INR/person"), b=("2", "1"))
    assert out("a * b", "INR", a=("3", "INR/person"), b=("2", "person"))["unit"] == "INR"
    assert out("round(a, 1)", "s", a=("1.25", "s"))["unit"] == "s"


def test_conversions_only_through_the_fixed_table_and_never_between_currencies() -> None:
    assert out("a", "s", a=("1500", "ms", {"convert_to": "s"}))["value"] == "1.500"
    assert out("a", "year", a=("24", "month", {"convert_to": "year"}))["value"] == "2"
    assert convert(Decimal(1), parse_unit("MB"), parse_unit("KB")) == Decimal(1000)
    with pytest.raises(DridhError, match="currencies"):
        out("a", "INR", a=("1", "USD", {"convert_to": "INR"}))
    with pytest.raises(DridhError):
        out("a", "s", a=("1", "MB", {"convert_to": "s"}))
    rate = {"assumption": True, "rationale": "RBI reference rate, 2026-12-01", "finding": None}
    assert out("price * rate", "INR", price=("10", "USD"), rate=("83", "INR/USD", rate)) == {"value": "830", "unit": "INR"}


def test_inputs_cite_evidence_or_are_assumptions_with_a_rationale() -> None:
    with pytest.raises(DridhError):
        compute({"formula": "a", "unit": "1", "inputs": [{"name": "a", "value": "1", "unit": "1"}]})
    with pytest.raises(DridhError, match="rationale"):
        compute({"formula": "a", "unit": "1", "inputs": [{"name": "a", "value": "1", "unit": "1", "assumption": True}]})
    marked = compute({"formula": "a", "unit": "1",
                      "inputs": [{"name": "a", "value": "1", "unit": "1", "assumption": True, "rationale": "estimate"}]})
    assert marked["uses_assumption"] is True and marked["engine_version"] == calculator.ENGINE_VERSION


def test_formulas_are_parsed_never_executed() -> None:
    source = Path(inspect.getfile(calculator)).read_text()
    tree = ast.parse(source)
    called = {node.func.id for node in ast.walk(tree) if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
    assert not called & {"eval", "exec", "compile", "getattr", "__import__"}
    original_eval, original_exec = builtins.eval, builtins.exec

    def forbidden(*_a, **_k):
        raise AssertionError("eval or exec was reached")

    builtins.eval, builtins.exec = forbidden, forbidden  # type: ignore[assignment]
    try:
        assert out("round(sum(a, b) * 2 / (b - 1), 3)", "1", a=("1", "1"), b=("3", "1"))["value"] == "4.000"
    finally:
        builtins.eval, builtins.exec = original_eval, original_exec
