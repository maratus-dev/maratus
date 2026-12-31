"""A SELECT over the rows of an answer, which the endpoint computes itself: WHERE, GROUP BY, HAVING, ORDER BY and
expressions over an inner SELECT, as Power BI (`where not "a0" is null` around every query) and Tableau write them, and
MIN, MAX and COUNT(DISTINCT ...) of a key over the key's values. PostgreSQL's meaning holds: three-valued logic, whole
numbers divide whole, a text column compared with a text, a division by zero an error. The language is small on purpose:
what is not here is refused, never read another way.

The rows are the inner SELECT's, so SUM over them adds up what they show: distinct counts of the inner groups added up
count an entity in two groups twice, and the client is told. An inner SELECT without GROUP BY is a view of the model's
table and not a list of its rows (Power BI's import): its measures are not aggregated again, its rows not counted."""
from __future__ import annotations

import datetime as dt
import operator
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from sqlglot import exp

from .messages import Field, Notice
from .pgtypes import BOOL, BY_NAME, FLOAT8, INT8, TEXT, PgType
from .reading import Refused, cast_value, value

Row = tuple[Any, ...]
Fn = Callable[[Sequence[Row]], Any]            # a value of a group of rows; of one row, a group of itself
WHOLE = ("int2", "int4", "int8")
NUMERIC = BY_NAME["numeric"]
COMPARE: dict[type[exp.Expr], Callable[[Any, Any], Any]] = {
    exp.EQ: operator.eq, exp.NEQ: operator.ne, exp.GT: operator.gt, exp.GTE: operator.ge, exp.LT: operator.lt, exp.LTE: operator.le}
ADDS: dict[type[exp.Expr], Callable[[Any, Any], Any]] = {exp.Add: operator.add, exp.Sub: operator.sub, exp.Mul: operator.mul}


@dataclass(frozen=True, slots=True)
class Value:
    """An expression read: its type, its value for a group of rows; `text`: a quoted literal, which takes the type of what it meets."""
    type: PgType
    of: Fn
    text: str | None = None
    null: bool = False


@dataclass(frozen=True, slots=True)
class Rows:
    """What an outer SELECT reads: the inner's columns; whether its rows are those SQL would give (GROUP BY, an aggregate, DISTINCT); its measures
    named without an aggregate; its columns of distinct counts."""
    fields: tuple[Field, ...]
    exact: bool
    bare: frozenset[str] = frozenset()
    distinct: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class Over:
    """How the rows of the inner answer become the outer's: the condition, the keys of the groups (None: a row is a row), the outputs, the
    condition on groups, the values ORDER BY sorts by with their direction and the place of the empty ones."""
    where: Fn | None
    keys: tuple[Fn, ...] | None
    outs: tuple[Fn, ...]
    having: Fn | None
    order: tuple[tuple[Fn, bool, bool], ...]

    def rows(self, rows: Sequence[Row]) -> list[Row]:
        """The outer's rows in its order, before DISTINCT, OFFSET and LIMIT."""
        kept = [r for r in rows if self.where is None or self.where([r]) is True]
        if self.keys is None:
            groups: list[list[Row]] = [[r] for r in kept]
        elif not self.keys:
            groups = [kept]                              # no GROUP BY: one row, also of nothing
        else:
            found: dict[Row, list[Row]] = {}
            for r in kept:
                found.setdefault(tuple(k([r]) for k in self.keys), []).append(r)
            groups = list(found.values())
        groups = [g for g in groups if self.having is None or self.having(g) is True]
        for by, desc, nulls_first in reversed(self.order):           # stable sorts, the last key first
            valued = [(by(g), g) for g in groups]
            full = sorted((v for v in valued if v[0] is not None), key=lambda v: v[0], reverse=desc)
            empty = [v for v in valued if v[0] is None]
            groups = [g for _, g in (empty + full if nulls_first else full + empty)]
        return [tuple(o(g) for o in self.outs) for g in groups]


@dataclass(slots=True)
class Reader:
    """Reads the expressions of one outer SELECT."""
    inner: Rows
    keys: list[exp.Expr] | None = None          # what GROUP BY names; None: no groups
    notices: list[Notice] = field(default_factory=list)

    def read(self, x: exp.Expr, inside: bool = False) -> Value:
        """`inside`: an aggregate's argument, a value of each row; else, of groups, a key or made of aggregates."""
        x = x.unnest()
        if self.keys is not None and not inside and x in self.keys:
            return self.read(x, inside=True)
        match x:
            case exp.Column():
                if self.keys is not None and not inside:
                    raise Refused(f'column "{x.name}" must appear in the GROUP BY clause or be used in an aggregate function', "42803")
                i = next((i for i, f in enumerate(self.inner.fields) if f.name == x.name), None)
                if i is None:
                    raise Refused(f'column "{x.name}" does not exist in the inner SELECT', "42703")
                return Value(self.inner.fields[i].type, lambda rows, i=i: rows[0][i])      # type: ignore[misc]
            case exp.Literal() if x.is_string:
                return _constant(TEXT, str(x.this), str(x.this))
            case exp.Literal() | exp.Boolean() | exp.Neg() if (known := _literal(x)) is not None:
                return known
            case exp.Null():
                return Value(TEXT, lambda rows: None, null=True)
            case exp.Neg():
                v = self._number(x.this, inside)
                return Value(v.type, _both(lambda a, _: -a, v, v))
            case exp.Count() | exp.Sum() | exp.Avg() | exp.Min() | exp.Max():
                return self._aggregate(x, inside)
            case exp.Not():
                c = self.condition(x.this, inside)
                return Value(BOOL, lambda rows: None if (v := c(rows)) is None else not v)
            case exp.And() | exp.Or():
                return Value(BOOL, _joined([self.condition(p, inside) for p in x.flatten()], isinstance(x, exp.Or)))
            case exp.EQ() | exp.NEQ() | exp.GT() | exp.GTE() | exp.LT() | exp.LTE():
                a, b = _alike(self.read(x.this, inside), self.read(x.expression, inside), x)
                return Value(BOOL, _both(COMPARE[type(x)], a, b))
            case exp.Between():
                a, low = _alike(self.read(x.this, inside), self.read(x.args["low"], inside), x)
                a, high = _alike(a, self.read(x.args["high"], inside), x)
                return Value(BOOL, _joined([_both(operator.ge, a, low), _both(operator.le, a, high)], False))
            case exp.In() if x.expressions and not x.args.get("query"):
                a = self.read(x.this, inside)
                return Value(BOOL, _joined([_both(operator.eq, *_alike(a, self.read(e, inside), x)) for e in x.expressions], True))
            case exp.Is() if isinstance(x.expression, exp.Null):
                a, wanted = self.read(x.this, inside), not x.args.get("negate")
                return Value(BOOL, lambda rows: (a.of(rows) is None) == wanted)
            case exp.Add() | exp.Sub() | exp.Mul() | exp.Div():
                return _arithmetic(x, self._number(x.this, inside), self._number(x.expression, inside))
            case exp.Case():
                return self._case(x, inside)
            case exp.Coalesce():
                parts = _one_type([self.read(e, inside) for e in (x.this, *x.expressions)], x)
                return Value(parts[0].type, lambda rows: next((v for p in parts if (v := p.of(rows)) is not None), None))
            case exp.Nullif():
                a, b = _alike(self.read(x.this, inside), self.read(x.expression, inside), x)
                return Value(a.type, lambda rows: None if (v := a.of(rows)) is not None and v == b.of(rows) else v)
            case exp.Cast():
                return self._cast(x, inside)
        raise Refused(f"{x.sql(dialect='postgres')}: not supported over a SELECT over the model's table (columns, numbers, comparisons, AND, OR, NOT, IN, "
                      "BETWEEN, IS NULL, + - * /, CASE, COALESCE, NULLIF, CAST; COUNT, SUM, AVG, MIN, MAX)")

    def condition(self, x: exp.Expr, inside: bool = False) -> Fn:
        v = self.read(x, inside)
        if v.type.name != "bool" and not v.null:
            raise Refused(f"{x.sql(dialect='postgres')}: a condition is true or false, this is a {v.type.shown}", "42804")
        return v.of

    def _number(self, x: exp.Expr, inside: bool) -> Value:
        v = self.read(x, inside)
        if v.type.name not in (*WHOLE, "float4", "float8", "numeric") and not v.null:
            raise Refused(f"{x.sql(dialect='postgres')} is a {v.type.shown}: arithmetic takes numbers", "42883")
        return v

    def _case(self, x: exp.Case, inside: bool) -> Value:
        """CASE WHEN condition THEN ..., and CASE value WHEN value THEN ..."""
        tests = []
        for i in x.args["ifs"]:
            if x.this is None:
                tests.append(self.condition(i.this, inside))
            else:
                tests.append(_both(operator.eq, *_alike(self.read(x.this, inside), self.read(i.this, inside), x)))
        last = x.args.get("default")
        *then, other = _one_type([*(self.read(i.args["true"], inside) for i in x.args["ifs"]), self.read(last if last is not None else exp.Null(), inside)], x)
        return Value(other.type, lambda rows: _chosen(tests, then, other, rows))

    def _cast(self, x: exp.Cast, inside: bool) -> Value:
        v, to = self.read(x.this, inside), x.to.this.name
        name = {"INT": "int4", "BIGINT": "int8", "SMALLINT": "int2", "DOUBLE": "float8", "FLOAT": "float4", "DECIMAL": "numeric", "TEXT": "text", "VARCHAR": "text",
                "DATE": "date", "TIMESTAMP": "timestamp", "BOOLEAN": "bool"}.get(to)
        if name is None or (x.to.expressions and name in ("text", "numeric")):          # varchar(3) cuts, numeric(9, 2) rounds
            raise Refused(f"{x.sql(dialect='postgres')}: this cast is not supported over a SELECT over the model's table")
        t = BY_NAME[name]
        if v.null:
            return Value(t, v.of)
        if v.text is not None:
            return _constant(t, cast_value(v.text, to))
        kinds = (*WHOLE, "numeric", "float4", "float8")
        if v.type.name == name or (name == "text" and v.type.category == "S"):
            return v
        if v.type.name in WHOLE and name in kinds or v.type.name in kinds and name in ("float4", "float8"):
            made: Callable[[Any], Any] = float if name.startswith("float") else Decimal if name == "numeric" else int
            return Value(t, lambda rows: None if (a := v.of(rows)) is None else made(a))
        if {v.type.name, name} == {"date", "timestamp"}:
            return Value(t, lambda rows: None if (a := v.of(rows)) is None else a.date() if name == "date" else dt.datetime.combine(a, dt.time()))
        raise Refused(f"{x.sql(dialect='postgres')}: a {v.type.shown} is not cast to a {t.shown} here")

    def _aggregate(self, x: exp.Expr, inside: bool) -> Value:
        said = x.sql(dialect="postgres")
        if inside or self.keys is None:
            raise Refused(f"{said}: an aggregate function is not allowed here", "42803")
        arg, once = x.this, isinstance(x.this, exp.Distinct)
        if once:
            if len(arg.expressions) != 1:
                raise Refused(f"{said}: DISTINCT takes one column")
            arg = arg.expressions[0]
        if x.args.get("expressions"):
            raise Refused(f"{said}: an aggregate takes one value")
        for c in arg.find_all(exp.Column):
            if c.name in self.inner.bare:
                raise Refused(f'{said}: "{c.name}" is a measure the inner SELECT names without a GROUP BY: write MEASURE({c.name}) or its aggregate there', "42803")
        if not self.inner.exact and not (once or isinstance(x, (exp.Min, exp.Max))):
            raise Refused(f"{said}: the inner SELECT gives each value of its keys once, not the table's rows: add GROUP BY there, or name a measure, as MEASURE(orders)")
        if isinstance(arg, exp.Star):
            return Value(INT8, len)
        v = self.read(arg, inside=True)

        def values(rows: Sequence[Row]) -> list[Any]:
            found = [a for r in rows if (a := v.of([r])) is not None]
            return list(dict.fromkeys(found)) if once else found
        if isinstance(x, exp.Count):
            return Value(INT8, lambda rows: len(values(rows)))
        if isinstance(x, (exp.Min, exp.Max)):
            pick: Callable[..., Any] = min if isinstance(x, exp.Min) else max
            return Value(v.type, lambda rows: pick(values(rows), default=None))
        self._number(arg, inside=True)
        if isinstance(x, exp.Sum):
            if twice := sorted({c.name for c in arg.find_all(exp.Column)} & self.inner.distinct):
                self.notices.append(Notice("01000", f"NOT_ADDITIVE: {said} adds up distinct counts of the inner SELECT's groups: whoever is in two groups counts twice; "
                                           f"for each once, ask {', '.join(twice)} by the outer keys alone", severity="NOTICE"))
            return Value(INT8 if v.type.name in WHOLE else v.type, lambda rows: _sum(a) if (a := values(rows)) else None)
        return Value(NUMERIC if v.type.name in (*WHOLE, "numeric") else FLOAT8,
                     lambda rows: (Decimal(_sum(a)) if not isinstance(a[0], float) else _sum(a)) / len(a) if (a := values(rows)) else None)


def _chosen(tests: Sequence[Fn], then: Sequence[Value], other: Value, rows: Sequence[Row]) -> Any:
    for t, v in zip(tests, then):
        if t(rows) is True:
            return v.of(rows)
    return other.of(rows)


def _sum(values: list[Any]) -> Any:
    out = values[0]
    for v in values[1:]:
        out += v
    return out


def _constant(t: PgType, v: Any, text: str | None = None) -> Value:
    return Value(t, lambda rows: v, text)


def _literal(x: exp.Expr) -> Value | None:
    """A number or a boolean as written; None: not a literal (a minus before a column)."""
    try:
        v = value(x)
    except Refused:
        return None
    return _constant(BOOL if isinstance(v, bool) else INT8 if isinstance(v, int) else FLOAT8, v) if isinstance(v, (bool, int, float)) else None


def _both(f: Callable[[Any, Any], Any], a: Value, b: Value) -> Fn:
    """f of two values, empty when either is (SQL's rule)."""
    def of(rows: Sequence[Row]) -> Any:
        x, y = a.of(rows), b.of(rows)
        return None if x is None or y is None else f(x, y)
    return of


def _joined(parts: Sequence[Fn], any_of: bool) -> Fn:
    """AND (OR) of conditions, some of which may be unknown."""
    def of(rows: Sequence[Row]) -> bool | None:
        seen = [p(rows) for p in parts]
        if any(v is any_of for v in seen):
            return any_of
        return None if any(v is None for v in seen) else not any_of
    return of


def _is_number(t: PgType) -> bool:
    return t.name in (*WHOLE, "float4", "float8", "numeric")


def _typed(v: Value, t: PgType, x: exp.Expr) -> Value:
    """A quoted literal as a value of the type it meets; an empty literal as it is."""
    if v.null:
        return Value(t, v.of, null=True)
    if v.text is None or t.category == "S":
        return v
    to = {"date": "DATE", "timestamp": "TIMESTAMP", "bool": "BOOLEAN", "numeric": "DECIMAL", "float4": "FLOAT", "float8": "DOUBLE"}.get(t.name, "BIGINT" if t.name in WHOLE else "")
    if not to:
        raise Refused(f"{x.sql(dialect='postgres')}: a {t.shown} is not compared here")
    return _constant(t, cast_value(v.text, to))


def _alike(a: Value, b: Value, x: exp.Expr) -> tuple[Value, Value]:
    """Two values that are compared: of one type, or both numbers."""
    a, b = _typed(a, b.type, x), _typed(b, a.type, x)
    if a.type.name == b.type.name or (a.type.category == b.type.category == "S") or (_is_number(a.type) and _is_number(b.type)):
        return a, b
    if {a.type.name, b.type.name} == {"date", "timestamp"}:
        return _moment(a), _moment(b)
    raise Refused(f"{x.sql(dialect='postgres')}: a {a.type.shown} is not compared with a {b.type.shown}", "42883")


def _moment(v: Value) -> Value:
    return Value(BY_NAME["timestamp"], lambda rows: dt.datetime.combine(a, dt.time()) if type(a := v.of(rows)) is dt.date else a)


def _one_type(values: list[Value], x: exp.Expr) -> list[Value]:
    """The branches of CASE or COALESCE in one type: the widest number, or the one type of all."""
    known = [v for v in values if not v.null and v.text is None] or [v for v in values if not v.null] or values
    t = known[0].type
    if all(_is_number(v.type) for v in known):
        t = FLOAT8 if any(v.type.name.startswith("float") for v in known) else NUMERIC if any(v.type.name == "numeric" for v in known) else INT8
        made: Callable[[Any], Any] = float if t is FLOAT8 else Decimal if t is NUMERIC else int
        return [Value(t, lambda rows, v=v: None if (a := v.of(rows)) is None else made(a)) for v in (_typed(v, t, x) for v in values)]      # type: ignore[misc]
    out = [_typed(v, t, x) for v in values]
    if any(v.type.name != t.name and not v.type.category == t.category == "S" for v in out):
        raise Refused(f"{x.sql(dialect='postgres')}: its branches are of several types", "42804")
    return out


def _arithmetic(x: exp.Expr, a: Value, b: Value) -> Value:
    types = {a.type.name, b.type.name}
    t = FLOAT8 if types & {"float4", "float8"} else NUMERIC if "numeric" in types else INT8
    made: Callable[[Any], Any] = float if t is FLOAT8 else Decimal if t is NUMERIC else int

    def divided(p: Any, q: Any) -> Any:
        if q == 0:
            raise Refused("division by zero", "22012")
        if t is INT8:                                # whole numbers divide whole, towards zero
            return abs(p) // abs(q) * (1 if (p < 0) == (q < 0) else -1)
        return p / q
    f = divided if isinstance(x, exp.Div) else ADDS[type(x)]
    return Value(t, _both(lambda p, q: f(made(p), made(q)), a, b))


__all__ = ["Over", "Reader", "Rows"]
