"""The research calculator.

Formulas are **parsed by Dridh and never passed to eval**::

    expression := term (("+" | "-") term)*
    term       := factor (("*" | "/") factor)*
    factor     := number | name | "(" expression ")" | "-" factor | call
    call       := ("min" | "max") "(" expression "," expression ("," expression)* ")"
                | "sum" "(" expression ("," expression)* ")"
                | "round" "(" expression "," integer ")"           integer: 0 to 12
    name       := an input declared in the same record

Anything else (attributes, indexing, strings, exponentiation, other functions, keyword arguments) is refused at parse
time. Arithmetic is ``Decimal`` with 28 significant digits; intermediate results are never rounded. Every value is a
range ``[lo, hi]`` (a plain value ``v`` is ``[v, v]``) carried with interval arithmetic, so uncertain inputs give
conservative bounds. Units are maps from base symbol to integer exponent; ``+``, ``-``, ``min``, ``max`` and ``sum``
need equal units, ``*`` adds exponents, ``/`` subtracts them. Conversions happen only on an input, through a fixed
table of exact factors within one dimension, and **never between currencies**.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, localcontext
from typing import Any

from dridh.common.errors import DridhError, ErrorCode
from dridh.state.store import append_ledger, canonical_json, utc_now
from dridh.workspace.layout import WorkspaceInfo

ENGINE_VERSION = "dridh-calculator-1.0"
PRECISION = 28
FUNCTIONS = ("min", "max", "sum", "round")

Unit = dict[str, int]

# Exact factors to a base symbol, within one dimension. Currencies are deliberately absent.
CONVERSIONS: dict[str, tuple[str, Decimal]] = {
    "ms": ("s", Decimal("0.001")), "s": ("s", Decimal(1)), "min": ("s", Decimal(60)), "h": ("s", Decimal(3600)),
    "day": ("s", Decimal(86400)), "week": ("s", Decimal(604800)),
    "month": ("month", Decimal(1)), "year": ("month", Decimal(12)),
    "B": ("B", Decimal(1)), "KB": ("B", Decimal(1000)), "MB": ("B", Decimal(10) ** 6), "GB": ("B", Decimal(10) ** 9),
    "TB": ("B", Decimal(10) ** 12), "KiB": ("B", Decimal(1024)), "MiB": ("B", Decimal(1024) ** 2),
    "GiB": ("B", Decimal(1024) ** 3),
    "thousand": ("count", Decimal(1000)), "million": ("count", Decimal(10) ** 6), "count": ("count", Decimal(1)),
}


def _error(message: str, *details: str) -> DridhError:
    return DridhError(ErrorCode.VALIDATION_FAILED, message, details=details)


# --------------------------------------------------------------------------------------------------- units


_UNIT_TOKEN = re.compile(r"^([A-Za-z%][A-Za-z0-9_%]*)(?:\^(-?\d+))?$")


_NO_UNIT = frozenset({"ratio", "rate", "fraction", "share", "factor", "multiple", "times"})  # said of a bare number: USD times a ratio is USD


def parse_unit(text: str) -> Unit:
    """``INR/person/year`` → ``{INR: 1, person: -1, year: -1}``; ``m^2`` → ``{m: 2}``; ``1`` → ``{}``."""
    # As people write it: "USD per month", "% delivered", "score (1-5)", "jobs a day".
    text = re.sub(r"\s*\([^)]*\)", "", text.strip())
    text = re.sub(r"\s+(?:per|a|an|each)\s+", "/", re.sub(r"^%\s+.+$", "%", text))
    text = re.sub(r"(?<=[A-Za-z])-(?=[A-Za-z])", "_", re.sub(r"(?<=\w)\s+(?=\w)", "_", text))  # person-week
    if text in ("", "1"):
        return {}
    unit: Unit = {}
    for index, segment in enumerate(text.split("/")):
        if not segment:
            raise _error("A unit has an empty part.", text)
        sign = 1 if index == 0 else -1
        for factor in segment.split("*"):
            factor = factor.strip()
            if factor == "1" and index == 0:
                continue
            match = _UNIT_TOKEN.match(factor)
            if not match:
                raise _error("A unit is symbols with optional integer exponents, joined by * and /.", text)
            unit[match.group(1)] = unit.get(match.group(1), 0) + sign * int(match.group(2) or 1)
    return {symbol: power for symbol, power in sorted(unit.items()) if power != 0 and symbol.lower() not in _NO_UNIT}


_KNOWN_SHORT = {"KB", "MB", "GB", "TB", "PB", "KW", "MW", "GW", "HP", "AH", "WH"}


def written_out(text: str) -> None:
    """Refuse a unit only its writer understands ("PW" for person-weeks): it stands in the report as it is recorded."""
    odd = [token for token in re.findall(r"(?<![A-Za-z])[A-Z]{2}(?![A-Za-z])", text) if token not in _KNOWN_SHORT]
    if odd:
        raise _error("Write the unit out: the person reads it in the report.", ", ".join(odd), "for example person_week, person_month or job/s")


def format_unit(unit: Unit) -> str:
    if not unit:
        return "1"
    up = [s if p == 1 else f"{s}^{p}" for s, p in sorted(unit.items()) if p > 0]
    down = [s if p == -1 else f"{s}^{-p}" for s, p in sorted(unit.items()) if p < 0]
    return ("*".join(up) or "1") + "".join(f"/{d}" for d in down)


def _combine(a: Unit, b: Unit, sign: int) -> Unit:
    out = dict(a)
    for symbol, power in b.items():
        out[symbol] = out.get(symbol, 0) + sign * power
    return {s: p for s, p in sorted(out.items()) if p != 0}


def convert(value: Decimal, source: Unit, target: Unit) -> Decimal:
    """Convert an input between units of one dimension through the fixed table; never between currencies."""
    if source == target:
        return value
    numerator, denominator = Decimal(1), Decimal(1)  # kept apart so 24 month → 2 year stays exact
    remaining_source, remaining_target = dict(source), dict(target)
    for unit_map, sign in ((remaining_source, 1), (remaining_target, -1)):
        for symbol, power in list(unit_map.items()):
            if symbol in CONVERSIONS:
                base, scale = CONVERSIONS[symbol]
                if sign * power > 0:
                    numerator *= scale ** (sign * power)
                else:
                    denominator *= scale ** (-sign * power)
                del unit_map[symbol]
                unit_map[f"[{base}]"] = unit_map.get(f"[{base}]", 0) + power
    clean = lambda m: {s: p for s, p in sorted(m.items()) if p != 0}  # noqa: E731
    if clean(remaining_source) != clean(remaining_target):
        raise _error("These units cannot be converted into each other (currencies never are; an exchange rate is an "
                     "explicit assumption input).", format_unit(source), format_unit(target))
    with localcontext(Context(prec=PRECISION)):
        return value * numerator / denominator


# --------------------------------------------------------------------------------------------------- values


@dataclass(frozen=True)
class Quantity:
    lo: Decimal
    hi: Decimal
    unit: Unit

    @property
    def is_range(self) -> bool:
        return self.lo != self.hi

    def to_json(self) -> dict[str, Any]:
        value: Any = str(self.lo) if not self.is_range else [str(self.lo), str(self.hi)]
        return {"value": value, "unit": format_unit(self.unit)}


def _decimal(text: Any) -> Decimal:
    if isinstance(text, bool) or not isinstance(text, str | int | float):
        raise _error("A number is written as 24.95 or \"24.95\".", repr(text))
    try:
        value = Decimal(str(text).strip())
    except InvalidOperation:
        raise _error("Not a number.", str(text)) from None
    if not value.is_finite():
        raise _error("Not a finite number.", str(text))
    return value


def parse_value(value: Any) -> tuple[Decimal, Decimal]:
    if isinstance(value, list):
        if len(value) != 2:
            raise _error("A range is [low, high].", json.dumps(value))
        lo, hi = _decimal(value[0]), _decimal(value[1])
        if lo > hi:
            raise _error("A range's low end must not exceed its high end.", json.dumps(value))
        return lo, hi
    point = _decimal(value)
    return point, point


# --------------------------------------------------------------------------------------------------- parser


_TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([A-Za-z_][A-Za-z0-9_]*)|([-+*/(),]))")


def _tokens(formula: str) -> list[tuple[str, str]]:
    tokens, position = [], 0
    while position < len(formula):
        if formula[position:].strip() == "":
            break
        match = _TOKEN.match(formula, position)
        if not match or match.end() == position:
            raise _error("The formula contains something the grammar does not allow.",
                         f"at position {position}: {formula[position:position + 12]!r}")
        number, name, symbol = match.groups()
        tokens.append(("number", number) if number else ("name", name) if name else ("op", symbol))
        position = match.end()
    return tokens


class _Parser:
    """Recursive descent over the grammar; produces a small tuple tree."""

    def __init__(self, formula: str, names: set[str]) -> None:
        self.tokens = _tokens(formula)
        self.names = names
        self.index = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.index] if self.index < len(self.tokens) else None

    def take(self, kind: str, value: str | None = None) -> str:
        token = self.peek()
        if token is None or token[0] != kind or (value is not None and token[1] != value):
            raise _error("The formula does not follow the grammar.", f"expected {value or kind} at token {self.index + 1}")
        self.index += 1
        return token[1]

    def parse(self) -> tuple:
        if not self.tokens:
            raise _error("The formula is empty.")
        tree = self.expression()
        if self.peek() is not None:
            raise _error("The formula does not follow the grammar.", f"unexpected {self.peek()[1]!r}")
        return tree

    def expression(self) -> tuple:
        node = self.term()
        while (token := self.peek()) in (("op", "+"), ("op", "-")):
            self.index += 1
            node = (token[1], node, self.term())
        return node

    def term(self) -> tuple:
        node = self.factor()
        while (token := self.peek()) in (("op", "*"), ("op", "/")):
            self.index += 1
            node = (token[1], node, self.factor())
        return node

    def factor(self) -> tuple:
        token = self.peek()
        if token is None:
            raise _error("The formula ends too early.")
        kind, value = token
        if kind == "number":
            self.index += 1
            return ("num", Decimal(value))
        if kind == "op" and value == "(":
            self.index += 1
            node = self.expression()
            self.take("op", ")")
            return node
        if kind == "op" and value == "-":
            self.index += 1
            return ("neg", self.factor())
        if kind == "name":
            self.index += 1
            if self.peek() == ("op", "("):
                return self.call(value)
            if value in FUNCTIONS:
                raise _error("A function must be called with parentheses.", value)
            if value not in self.names:
                raise _error("The formula uses a name that is not one of the record's inputs.", value)
            return ("name", value)
        raise _error("The formula does not follow the grammar.", f"unexpected {value!r}")

    def call(self, name: str) -> tuple:
        if name not in FUNCTIONS:
            raise _error("Only min, max, sum and round may be called.", name)
        self.take("op", "(")
        args = [self.expression()]
        while self.peek() == ("op", ","):
            self.index += 1
            args.append(self.expression())
        self.take("op", ")")
        if name in ("min", "max") and len(args) < 2:
            raise _error(f"{name} takes two or more arguments.")
        if name == "round":
            if len(args) != 2 or args[1][0] != "num" or args[1][1] != args[1][1].to_integral_value() \
                    or not 0 <= args[1][1] <= 12:
                raise _error("round takes an expression and a literal integer from 0 to 12.")
        return ("call", name, args)


def parse_formula(formula: str, names: set[str]) -> tuple:
    """The tokenizer accepts only numbers, names, + - * / ( and ,: attributes, indexing, strings, ``**`` and keyword
    arguments cannot even be tokenized or parsed, so they are refused before anything is evaluated."""
    return _Parser(formula, names).parse()


# -------------------------------------------------------------------------------------------------- evaluate


def _round(value: Decimal, places: int) -> Decimal:
    return value.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_EVEN)


def evaluate(tree: tuple, inputs: dict[str, Quantity]) -> Quantity:
    with localcontext(Context(prec=PRECISION)):
        return _eval(tree, inputs)


def _same_unit(values: list[Quantity], what: str) -> Unit:
    units = {format_unit(v.unit) for v in values}
    if len(units) != 1:
        raise _error(f"{what} needs operands with the same unit.", ", ".join(sorted(units)))
    return values[0].unit


def _eval(node: tuple, inputs: dict[str, Quantity]) -> Quantity:
    kind = node[0]
    if kind == "num":
        return Quantity(node[1], node[1], {})
    if kind == "name":
        return inputs[node[1]]
    if kind == "neg":
        v = _eval(node[1], inputs)
        return Quantity(-v.hi, -v.lo, v.unit)
    if kind in ("+", "-"):
        a, b = _eval(node[1], inputs), _eval(node[2], inputs)
        unit = _same_unit([a, b], "Adding or subtracting")
        return Quantity(a.lo + b.lo, a.hi + b.hi, unit) if kind == "+" else Quantity(a.lo - b.hi, a.hi - b.lo, unit)
    if kind == "*":
        a, b = _eval(node[1], inputs), _eval(node[2], inputs)
        products = [a.lo * b.lo, a.lo * b.hi, a.hi * b.lo, a.hi * b.hi]
        return Quantity(min(products), max(products), _combine(a.unit, b.unit, 1))
    if kind == "/":
        a, b = _eval(node[1], inputs), _eval(node[2], inputs)
        if b.lo <= 0 <= b.hi:
            raise _error("Division by zero (or by a range that contains zero) is refused.")
        quotients = [a.lo / b.lo, a.lo / b.hi, a.hi / b.lo, a.hi / b.hi]
        return Quantity(min(quotients), max(quotients), _combine(a.unit, b.unit, -1))
    if kind == "call":
        name, args = node[1], node[2]
        if name == "round":
            v = _eval(args[0], inputs)
            places = int(args[1][1])
            return Quantity(_round(v.lo, places), _round(v.hi, places), v.unit)
        values = [_eval(arg, inputs) for arg in args]
        unit = _same_unit(values, name)
        if name == "min":
            return Quantity(min(v.lo for v in values), min(v.hi for v in values), unit)
        if name == "max":
            return Quantity(max(v.lo for v in values), max(v.hi for v in values), unit)
        return Quantity(sum((v.lo for v in values), Decimal(0)), sum((v.hi for v in values), Decimal(0)), unit)
    raise _error("Unknown formula node.", kind)  # pragma: no cover


# -------------------------------------------------------------------------------------------------- records


def compute(record: dict[str, Any]) -> dict[str, Any]:
    """Validate and compute a calculation record (pure; no evidence resolution). Returns inputs as used and the output."""
    inputs_in = record.get("inputs")
    if not isinstance(inputs_in, list) or not inputs_in:
        raise _error("A calculation declares its inputs.")
    inputs: dict[str, Quantity] = {}
    used = []
    for item in inputs_in:
        name = item.get("name", "")
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) or name in FUNCTIONS or name in inputs:
            raise _error("Each input has a unique name (letters, digits, underscore; not a function name).", name)
        if bool(item.get("finding")) == bool(item.get("assumption")):
            raise _error("Each input names the finding its number is in, or is marked as an assumption; not both.", name)
        if item.get("assumption") and not str(item.get("rationale", "")).strip():
            raise _error("An assumption input gives its rationale.", name)
        lo, hi = parse_value(item.get("value"))
        unit = parse_unit(str(item.get("unit", "")))
        if item.get("convert_to") is not None:
            target = parse_unit(str(item["convert_to"]))
            lo, hi, unit = convert(lo, unit, target), convert(hi, unit, target), target
        inputs[name] = Quantity(lo, hi, unit)
        used.append({**item, "used": inputs[name].to_json()})
    formula = str(record.get("formula", ""))
    output = evaluate(parse_formula(formula, set(inputs)), inputs)
    written_out(str(record.get("unit", "")))
    declared = parse_unit(str(record.get("unit", "")))
    if output.unit != declared:
        raise _error("The result's unit is not the declared unit.",
                     f"computed {format_unit(output.unit)}, declared {format_unit(declared)}")
    uses_assumption = any(item.get("assumption") for item in inputs_in)
    return {"inputs": used, "formula": formula, "output": output.to_json(), "uses_assumption": uses_assumption,
            "engine_version": ENGINE_VERSION, "conservative_bounds": output.is_range}


def _stated(connection: sqlite3.Connection, session_id: str, item: dict[str, Any]) -> None:
    """An input that names a finding is a number that finding records, in the same unit."""
    from dridh.research.findings import get_finding

    finding = get_finding(connection, session_id, str(item["finding"]))
    for number in finding["numbers"]:
        if parse_value(number["value"]) == parse_value(item["value"]) and parse_unit(str(number["unit"])) == parse_unit(str(item["unit"])):
            return
    recorded = "; ".join(f"{n['value']} {n['unit']}" for n in finding["numbers"]) or "no number"
    raise _error(f"{item['finding']} does not record {item['value']} {item['unit']}.", f"it records {recorded}")


def record_calculation(connection: sqlite3.Connection, workspace: WorkspaceInfo, *, session_id: str,
                       record: dict[str, Any], actor: str) -> dict[str, Any]:
    """`research.calculate`: Dridh computes the output; the model never supplies it. Evidence inputs must resolve."""
    from dridh.research.findings import _next_id, _require_writable

    _require_writable(connection, session_id)
    if "output" in record or "result" in record:
        raise _error("Do not supply the result: Dridh computes it from the inputs and the formula.")
    for item in record.get("inputs") or []:
        if item.get("finding"):
            _stated(connection, session_id, item)
    computed = compute(record)
    calculation_id = _next_id(connection, "research_calculation", session_id, "CAL")
    full = {"calculation_id": calculation_id, "metric": str(record.get("metric", "")), "unit": str(record.get("unit")),
            "assumptions": list(record.get("assumptions") or []), **computed}
    connection.execute("INSERT INTO research_calculation (session_id, id, record_json, uses_assumption, engine_version, "
                       "recorded_by, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                       (session_id, calculation_id, canonical_json(full), int(computed["uses_assumption"]), ENGINE_VERSION,
                        actor, utc_now()))
    append_ledger(connection, "RESEARCH_CALCULATION_RECORDED", actor,
                  {"session_id": session_id, "calculation_id": calculation_id, "output": computed["output"]})
    return full


def get_calculation(connection: sqlite3.Connection, session_id: str, calculation_id: str) -> dict[str, Any]:
    row = connection.execute("SELECT record_json FROM research_calculation WHERE session_id=? AND id=?",
                             (session_id, calculation_id)).fetchone()
    if row is None:
        raise _error("No such calculation in this session.", calculation_id)
    return json.loads(row[0])


def check_number_against_calculation(connection: sqlite3.Connection, session_id: str, number: dict[str, Any]) -> None:
    """A finding's number that cites a calculation must equal its output, value and unit."""
    stored = get_calculation(connection, session_id, str(number["calculation"]))
    lo, hi = parse_value(number["value"])
    out_lo, out_hi = parse_value(stored["output"]["value"])
    if (lo, hi) != (out_lo, out_hi) or parse_unit(str(number["unit"])) != parse_unit(stored["output"]["unit"]):
        raise _error("The number does not match its calculation's output.",
                     f"stated {number['value']} {number['unit']}, computed {stored['output']['value']} {stored['output']['unit']}")
