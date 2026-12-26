"""The units of a formula (Lenz and Shoshani 1997, section 3.2, the summary attribute's unit; Simon and Amann 2021): money
plus items means nothing, money over items is a price. A base measure may say its unit (`unit: EUR`); without one the
engine knows what it counts: a count (`count`, `count_distinct`, a funnel's step) or a value (any other aggregate of an
`expr`). A formula adds, subtracts and compares (`=`, `<`, `BETWEEN`, `coalesce`, `greatest`, `least`, the branches of a
`CASE`) only equal units; a product multiplies them, a quotient divides them, a number fits any unit.

Two declared units that differ are refused (the model said what each one is); where a side has no declared unit, a count
against a value is only likely wrong (a sum of a column of ones is a count too): a note, `UNITS_MIXED`."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from sqlglot import exp

from ..formula import REF, FormulaError, parse_formula, parse_reference
from .objects import Measure, ModelError
from .refs import IDENT, compare_of, is_share

Family = Literal["count", "value"]
Base = tuple[str, Family]            # a declared unit and the family of its measure, or, undeclared, ("", the family)
SAME = ("running", "first", "previous", "next", "average", "forecast", "forecast_low", "forecast_high", "expected", "expected_low",
        "expected_high", "projected", "projected_low", "projected_high")      # calculations over the rows whose value has x's unit
RUNS = ("streak", "current_streak")            # a number of periods, of a condition
COUNTS = ("count", "count_distinct")
UNIT = re.compile(rf"{IDENT.pattern}( {IDENT.pattern})*")


@dataclass(frozen=True, slots=True)
class Units:
    """A product of powers of bases (EUR / item: (("EUR", value), 1), (("item", value), -1)); `sure` when every measure
    it is made of declares its unit."""
    powers: tuple[tuple[Base, int], ...]
    sure: bool

    def times(self, other: Units, sign: int = 1) -> Units:
        out: dict[Base, int] = dict(self.powers)
        for b, p in other.powers:
            out[b] = out.get(b, 0) + sign * p
        return Units(tuple(sorted((b, p) for b, p in out.items() if p)), self.sure and other.sure)

    def by(self, names: bool) -> dict[str, int]:
        """The powers by declared name (`names`), else by family: what two units are compared on."""
        out: dict[str, int] = {}
        for (name, fam), p in self.powers:
            key = name if names else fam
            out[key] = out.get(key, 0) + p
        return {k: p for k, p in out.items() if p}

    def show(self) -> str:
        if not self.powers:
            return "a pure number"
        def side(sign: int) -> str:
            return " * ".join(f"{name or ('a count' if fam == 'count' else 'a value')}" + (f"^{abs(p)}" if abs(p) > 1 else "")
                              for (name, fam), p in self.powers if p * sign > 0)
        up, down = side(1), side(-1)
        return f"{up or '1'} / {down}" if down else up


Value = Units | Literal["number"] | None        # a formula's part: its units, a number (fits any unit), or unknown (not checked)
PURE = Units((), True)


def measure_unit(name: str, unit: object) -> str | None:
    """`unit:` of a base measure: a word or a few (EUR, items, page views), what its values count or measure."""
    if unit is None:
        return None
    if not isinstance(unit, str) or not UNIT.fullmatch(unit.strip()):
        raise ModelError(f"measure {name}: unit must be a word or a few (EUR, items, hours): what the measure's values count or measure")
    return unit.strip()


Memo = dict[str, Value]               # the units of each measure read so far in one check (f2 = f1 + f1 reads f1 once)


def units_of(measures: dict[str, Measure], name: str, mods: tuple[str, ...] = (), seen: tuple[str, ...] = (), memo: Memo | None = None) -> Value:
    """The units of a reference: a share or a relative change is a pure number; a base measure its declared unit, else a
    count or a value; a nested measure the units of its values (its count: a count); a formula its own."""
    if any(is_share(m) or compare_of(m) == "relative_change" for m in mods):
        return PURE
    if name in seen or name not in measures:
        return None
    memo = {} if memo is None else memo
    if name not in memo:
        memo[name] = _units(measures, name, seen, memo)
    return memo[name]


def _units(measures: dict[str, Measure], name: str, seen: tuple[str, ...], memo: Memo) -> Value:
    x = measures[name]
    fam: Family = "count" if x.agg in COUNTS or _counted_days(x) else "value"
    if x.base or x.funnel:
        return Units((((x.unit or "", fam), 1),), x.unit is not None)
    if x.nested:
        if x.agg == "count":
            return Units(((("", "count"), 1),), False)
        try:
            ref = parse_reference(str(x.of), frozenset(measures))
        except FormulaError:
            return None
        return None if ref is None else units_of(measures, ref.name, tuple(ref.mods), (*seen, name), memo)
    return formula_units(measures, str(x.expr), (*seen, name), memo)[0]


def _counted_days(x: Measure) -> bool:
    """A count read on days (`read: each_day`, `average`), stored as a sum of 1 per row and day (load_measures.py)."""
    return x.on in ("each_day", "average") and x.agg == "sum" and x.expr is not None and (x.expr == "1" or x.expr.endswith("IS NOT NULL THEN 1 ELSE 0 END"))


@dataclass(frozen=True, slots=True)
class Mixed:
    """Two parts of a formula in different units: refused when both are declared (`sure`), else a note."""
    left: str
    right: str
    a: Units
    b: Units
    how: str              # adds, subtracts, compares

    @property
    def sure(self) -> bool:
        return self.a.sure and self.b.sure

    def text(self) -> str:
        return f"{self.left} ({self.a.show()}) {self.how} {self.right} ({self.b.show()})"


def formula_units(measures: dict[str, Measure], text: str, seen: tuple[str, ...] = (), memo: Memo | None = None) -> tuple[Value, list[Mixed]]:
    """The units of a formula's value and every place it mixes units."""
    memo = {} if memo is None else memo
    try:
        f = parse_formula(text, frozenset(measures))
    except FormulaError:
        return None, []
    refs = ["@".join([r.name, *r.mods]) for r in f.refs]
    found: list[Mixed] = []

    def shown(node: exp.Expr) -> str:
        return re.sub(rf"{REF}(\d+)", lambda m: refs[int(m[1])], node.sql(dialect="duckdb"))

    def same(nodes: list[exp.Expr], how: str) -> Value:
        """The parts must be in equal units: the first one known, each other checked against it."""
        vals = [(n, walk(n)) for n in nodes]
        first = next(((n, v) for n, v in vals if isinstance(v, Units)), None)
        if first is None:
            return "number" if any(v == "number" for _, v in vals) else None
        for n, v in vals:
            if isinstance(v, Units) and n is not first[0] and _differ(first[1], v):
                found.append(Mixed(shown(first[0]), shown(n), first[1], v, how))
        return first[1]

    def walk(node: exp.Expr) -> Value:
        match node:
            case exp.Paren() | exp.Neg() | exp.Abs() | exp.Round() | exp.Floor() | exp.Ceil():
                return walk(node.this)
            case exp.Column() if node.name.startswith(REF) and not node.table:
                r = f.refs[int(node.name[len(REF):])]
                return units_of(measures, r.name, tuple(r.mods), seen, memo)
            case exp.Literal():
                return None if node.is_string else "number"
            case exp.Add() | exp.Sub():
                return same([node.this, node.expression], "adds" if isinstance(node, exp.Add) else "subtracts")
            case exp.Mul() | exp.Div():
                a, b = walk(node.this), walk(node.expression)
                if a is None or b is None:
                    return None
                sign = -1 if isinstance(node, exp.Div) else 1
                if a == "number":
                    return b if b == "number" or sign == 1 else PURE.times(b, -1)
                return a if b == "number" else a.times(b, sign)
            case exp.GT() | exp.GTE() | exp.LT() | exp.LTE() | exp.EQ() | exp.NEQ():
                same([node.this, node.expression], "is compared with")
                return None
            case exp.Between():
                same([node.this, node.args["low"], node.args["high"]], "is compared with")
                return None
            case exp.And() | exp.Or() | exp.Not():
                for n in node.iter_expressions():
                    walk(n)
                return None
            case exp.Nullif():
                walk(node.expression)
                return walk(node.this)
            case exp.Coalesce() | exp.Greatest() | exp.Least():
                return same([node.this, *node.expressions], "is put beside")
            case exp.Case():
                for i in node.args.get("ifs") or []:
                    walk(i.this)
                return same([*(i.args["true"] for i in node.args.get("ifs") or []), *([node.args["default"]] if node.args.get("default") else [])],
                             "is a branch beside")
            case exp.Anonymous() if node.name.lower() in RUNS and node.expressions:
                walk(node.expressions[0])
                return None
            case exp.Anonymous() if node.name.lower() in SAME and node.expressions:
                return walk(node.expressions[0])
            case _:
                return None

    return walk(f.tree), found


def _differ(a: Units, b: Units) -> bool:
    """Whether two units differ: by name when both are declared, by family (a count, a value) otherwise."""
    sure = a.sure and b.sure
    return a.by(sure) != b.by(sure)


def mixed_units(measures: dict[str, Measure], names: list[str] | None = None) -> Iterator[tuple[str, Mixed]]:
    """(measure, a mix) for every formula and guard of these measures (every one by default) that mixes units."""
    memo: Memo = {}
    for name in measures if names is None else names:
        x = measures[name]
        texts = [*([x.expr] if not x.base and not x.nested and x.expr else []), *([x.guard] if x.guard else [])]
        for t in texts:
            for m in formula_units(measures, str(t), (name,), memo)[1]:
                yield name, m


def check_units(measures: dict[str, Measure], names: list[str] | None = None) -> None:
    """Refuses a formula or a guard that adds, subtracts or compares two declared units that differ."""
    for name, m in mixed_units(measures, names):
        if m.sure:
            raise ModelError(f"measure {name}: {m.text()}: a formula adds, subtracts and compares only equal units (a division divides "
                             f"them: EUR / items is a price); convert one side, or divide")


def units_note(measures: dict[str, Measure], name: str) -> str | None:
    """The text of the note on a formula that mixes units where a side declares none (a count, a value, a pure number); None when none does."""
    said = [m.text() for _, m in mixed_units(measures, [name]) if not m.sure]
    if not said:
        return None
    return (f"{name}: {'; '.join(dict.fromkeys(said))}: parts in different units (a count, a value, a pure number) are rarely added or compared; declare `unit:` on the measures "
            f"to have a mix of units refused, or divide")
