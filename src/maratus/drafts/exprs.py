"""Pieces of a query read for the draft: its aggregates as base measures, its conditions as period bounds, filters
and values, its grouping expressions as calendar grains. The trees here have every column resolved to its table
(`exp.column(name, table=<the table's name>)`, see parse.py)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from sqlglot import exp

from ..model.refs import GRAINS, QUANTILE, Grain
from ..osi.metrics import AGGS, REFUSED


class Unread(ValueError):
    """Why a query (or a part of it) is not read; the text says what."""


@dataclass(frozen=True, slots=True, order=True)
class Col:
    table: str
    name: str

    def sql(self) -> str:
        return f"{self.table}.{self.name}"


@dataclass(frozen=True, slots=True, order=True)
class PerKey:
    """A grouping key of a view that aggregates, which the query's aggregate goes over (a nested measure's `per`): `expr`
    over the columns of `table`, `column` the column (or the date column of the calendar `grain`)."""
    table: str
    expr: str
    column: str | None
    grain: str | None


@dataclass(frozen=True, slots=True)
class Nest:
    """What a nested measure aggregates: the view's measure item (`formula` over the places of `aggs`), per its keys
    `per`; `alias` the view's name of the item."""
    formula: str
    aggs: tuple[Agg, ...]
    per: tuple[PerKey, ...]
    alias: str | None


@dataclass(frozen=True, slots=True)
class Agg:
    """A base measure as the draft writes it: an aggregate of the rows of one table, over its columns; with `of`, a
    nested measure: `agg` over the values of a view's measure per its keys (docs/design/drafts.md, "A view that
    aggregates")."""
    fact: str
    agg: str
    expr: str | None
    where: str | None
    of: Nest | None = None

    def words(self) -> str:
        if self.of is not None:
            inner = self.of.formula
            for i in range(len(self.of.aggs) - 1, -1, -1):
                inner = inner.replace(f"__m{i}", self.of.aggs[i].words())
            return f"{self.agg} per {', '.join(p.expr for p in self.of.per)} of ({inner})"
        inner = self.expr or "*"
        text = f"count(DISTINCT {inner})" if self.agg == "count_distinct" else f"{self.agg}({inner})"
        return f"{text} of {self.fact}" + (f" where {self.where}" if self.where else "")

    def key(self) -> tuple[str, str, str, str, str]:
        """An order of base measures: by fact, aggregate, expression, condition, what a nested one aggregates."""
        return self.fact, self.agg, self.expr or "", self.where or "", repr(self.of) if self.of else ""


@dataclass(frozen=True, slots=True)
class Bound:
    """A condition that keeps whole days of a date column: from `lo`, to `hi` (both included), None for an open end."""
    col: Col
    lo: dt.date | None
    hi: dt.date | None


def cols(tree: exp.Expr) -> list[Col]:
    return sorted({Col(c.table, c.name) for c in tree.find_all(exp.Column)})


def unqualified(tree: exp.Expr) -> str:
    """DuckDB SQL of a resolved tree over one table, its columns without the table's name."""
    def strip(node: exp.Expr) -> exp.Expr:
        return exp.column(node.name) if isinstance(node, exp.Column) else node
    return tree.copy().transform(strip).sql(dialect="duckdb")


def aggregate(node: exp.Expr, fact: str, same: dict[Col, Col]) -> Agg | None:
    """The base measure an aggregate node is, None for any other node; `same` maps a column of a joined table to the
    fact's column the join makes equal to it. Unread for an aggregate the model has not."""
    where: exp.Expr | None = None
    inner = node
    if isinstance(node, exp.Filter):
        inner = node.this
        where = node.expression.this if isinstance(node.expression, exp.Where) else node.expression
    agg, arg = _kind(inner)
    if agg is None:
        if isinstance(inner, exp.AggFunc) or where is not None:
            raise Unread(f"the aggregate {inner.sql('duckdb')[:60]}, which a model has not")
        return None
    expr = None if arg is None else _on_fact(arg, fact, same)
    cond = None if where is None else _on_fact(where, fact, same)
    return Agg(fact, agg, expr, cond)


def _kind(inner: exp.Expr) -> tuple[str | None, exp.Expr | None]:
    if isinstance(inner, exp.Count):
        arg = inner.this
        if arg is None or isinstance(arg, (exp.Star, exp.Literal)):          # count(1) is count(*)
            return "count", None
        if isinstance(arg, exp.Distinct):
            if len(arg.expressions) != 1:
                raise Unread("count(DISTINCT ...) of several expressions")
            return "count_distinct", arg.expressions[0]
        return "count", arg
    if type(inner) in REFUSED:
        raise Unread(REFUSED[type(inner)])
    if type(inner) in AGGS:
        if isinstance(inner.this, exp.Distinct):
            raise Unread(f"{AGGS[type(inner)]}(DISTINCT ...): a model aggregates every row (count_distinct aside)")
        return AGGS[type(inner)], inner.this
    if isinstance(inner, exp.PercentileCont) and inner.expression is not None:        # DuckDB's quantile_cont(x, q)
        return _quantile(inner.expression), inner.this
    if isinstance(inner, exp.WithinGroup) and isinstance(inner.this, exp.PercentileCont) and isinstance(inner.expression, exp.Order):
        order = inner.expression.expressions
        if len(order) != 1 or order[0].args.get("desc"):
            raise Unread("percentile_cont ordered by other than one expression ascending")
        return _quantile(inner.this.this), order[0].this
    if isinstance(inner, exp.Quantile):
        raise Unread("quantile(x, q), a value of the data (DuckDB's quantile_disc): a model's quantiles interpolate, as quantile_cont")
    return None, None


agg_kind = _kind


def _quantile(node: Any) -> str:
    q = node.this if isinstance(node, exp.Literal) and not node.is_string else None
    agg = f"quantile({float(q)!r})" if q is not None else ""
    if q is None or not 0 < float(q) < 1 or not QUANTILE.fullmatch(agg):
        raise Unread(f"a quantile of {node.sql('duckdb') if isinstance(node, exp.Expr) else node}: a fraction from 0 to 1")
    return agg


def _on_fact(tree: exp.Expr, fact: str, same: dict[Col, Col]) -> str:
    if tree.find(exp.AggFunc):
        raise Unread(f"an aggregate inside an aggregate ({tree.sql('duckdb')[:60]})")
    for c in cols(tree):
        if c.table != fact and c not in same:
            raise Unread(f"an aggregate of {c.sql()}, a column of a table joined to {fact} (counted once per row of {fact})")

    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column):
            c = same.get(Col(node.table, node.name), Col(node.table, node.name))
            return exp.column(c.name)
        return node
    return tree.copy().transform(put).sql(dialect="duckdb")


def grain(tree: exp.Expr, is_date: Any) -> tuple[Col, Grain] | None:
    """The calendar grain a grouping expression takes of a date column: date_trunc('month', d) (a DATE or a
    TIMESTAMP), CAST(t AS DATE), DATE(t), a DATE column itself. `is_date(col, day)`: is it a date column (day: a DATE)."""
    if isinstance(tree, (exp.DateTrunc, exp.TimestampTrunc)) and isinstance(tree.this, exp.Column):
        unit = tree.args.get("unit")
        name = (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else "").lower()
        col = Col(tree.this.table, tree.this.name)
        if name in GRAINS and is_date(col, False):
            return col, _grain(name)
        return None
    if (day := _to_day(tree)) is not None:
        return (day, "day") if is_date(day, False) else None
    if isinstance(tree, exp.Column) and is_date(Col(tree.table, tree.name), True):
        return Col(tree.table, tree.name), "day"
    return None


def _grain(name: str) -> Grain:
    for g in GRAINS:
        if g == name:
            return g
    raise Unread(f"no calendar grain {name}")


def _to_day(tree: exp.Expr) -> Col | None:
    """The column of CAST(col AS DATE), col::DATE, DATE(col)."""
    if isinstance(tree, (exp.Cast, exp.TryCast)) and tree.to.this == exp.DataType.Type.DATE and isinstance(tree.this, exp.Column):
        return Col(tree.this.table, tree.this.name)
    if isinstance(tree, (exp.Date, exp.TsOrDsToDate)) and isinstance(tree.this, exp.Column) and not tree.expressions:
        return Col(tree.this.table, tree.this.name)
    return None


def literal(node: exp.Expr) -> tuple[bool, Any]:
    """(True, its value) for a literal: a text, a number, true or false, a typed date or timestamp (as its text)."""
    if isinstance(node, exp.Neg):
        ok, v = literal(node.this)
        return (True, -v) if ok and isinstance(v, (int, float)) and not isinstance(v, bool) else (False, None)
    if isinstance(node, exp.Boolean):
        return True, bool(node.this)
    if isinstance(node, exp.Literal):
        if node.is_string:
            return True, node.this
        text = str(node.this)
        try:
            return True, int(text) if text.lstrip("-").isdigit() else float(text)
        except ValueError:
            return False, None
    if (isinstance(node, (exp.Cast, exp.TryCast)) and isinstance(node.this, exp.Literal) and node.this.is_string
            and node.to.is_type(*exp.DataType.TEMPORAL_TYPES)):
        return True, node.this.this
    return False, None


def _day(node: exp.Expr) -> tuple[dt.date, bool] | None:
    """A literal day: the date, and whether it is a whole day (a date, or a timestamp at midnight)."""
    ok, v = literal(node)
    if not ok or not isinstance(v, str):
        return None
    try:
        t = dt.datetime.fromisoformat(v.strip())
    except ValueError:
        return None
    return t.date(), t.time() == dt.time(0)


def bound(tree: exp.Expr, is_date: Any) -> Bound | None:
    """The whole days a condition keeps of a date column (`d >= '2026-02-01'`, `ts < '2026-03-01'`, `CAST(ts AS DATE)
    BETWEEN ...`, `d = DATE '2026-02-03'`), None for any other condition, or one that cuts a day in two."""
    if isinstance(tree, exp.Between):
        side = _side(tree.this, is_date)
        lo, hi = _day(tree.args["low"]), _day(tree.args["high"])
        if side is None or lo is None or hi is None or not side[1] or not lo[1] or not hi[1]:
            return None
        return Bound(side[0], lo[0], hi[0])
    ops: dict[type[exp.Expr], str] = {exp.GTE: ">=", exp.GT: ">", exp.LTE: "<=", exp.LT: "<", exp.EQ: "="}
    if type(tree) not in ops:
        return None
    op = ops[type(tree)]
    left, right = tree.this, tree.expression
    if _side(left, is_date) is None:
        left, right = right, left
        op = {">=": "<=", ">": "<", "<=": ">=", "<": ">", "=": "="}[op]
    side, day = _side(left, is_date), _day(right)
    if side is None or day is None or not day[1]:
        return None
    col, whole = side
    d = day[0]
    match op:
        case ">=":
            return Bound(col, d, None)
        case "<":
            return Bound(col, None, d - dt.timedelta(days=1))
        case ">" if whole:
            return Bound(col, d + dt.timedelta(days=1), None)
        case "<=" if whole:
            return Bound(col, None, d)
        case "=" if whole:
            return Bound(col, d, d)
    return None


def _side(tree: exp.Expr, is_date: Any) -> tuple[Col, bool] | None:
    """The date column a side of a comparison is, and whether it holds whole days (a DATE, or a cast to one)."""
    if (c := _to_day(tree)) is not None:
        return (c, True) if is_date(c, False) else None
    if isinstance(tree, exp.Column):
        c = Col(tree.table, tree.name)
        if is_date(c, True):
            return c, True
        if is_date(c, False):
            return c, False
    return None


def equality(tree: exp.Expr) -> tuple[Col, frozenset[Any]] | None:
    """The column and values of `col = v` or `col IN (v, ...)`: the member a question picks."""
    if isinstance(tree, exp.EQ):
        c, v = _column_and(tree.this, [tree.expression]) or _column_and(tree.expression, [tree.this]) or (None, None)
    elif isinstance(tree, exp.In) and not tree.args.get("query"):
        c, v = _column_and(tree.this, tree.expressions) or (None, None)
    else:
        return None
    return (c, frozenset(v)) if c is not None and v is not None else None


def _column_and(col: exp.Expr, values: list[exp.Expr]) -> tuple[Col, list[Any]] | None:
    if not isinstance(col, exp.Column):
        return None
    out = []
    for v in values:
        ok, x = literal(v)
        if not ok:
            return None
        out.append(x)
    return Col(col.table, col.name), out


def as_filter(tree: exp.Expr) -> tuple[Col, dict[str, Any] | list[Any]] | None:
    """A condition on one column against literals as a request's filter, with SQL's meaning kept: `<>` and NOT IN
    leave the empty values out (`"empty": false`), as SQL does. None for any other condition."""
    if (eq := equality(tree)) is not None:
        return eq[0], sorted(eq[1], key=repr)
    negated = isinstance(tree, exp.Not)
    inner = tree.this if negated else tree
    if isinstance(inner, exp.Is) and isinstance(inner.this, exp.Column) and isinstance(inner.expression, exp.Null):
        return Col(inner.this.table, inner.this.name), {"empty": not negated}
    if negated and (eq := equality(inner)) is not None:
        return eq[0], {"not": sorted(eq[1], key=repr), "empty": False}
    if negated:
        return None
    if isinstance(inner, exp.NEQ) and (pair := _column_and(inner.this, [inner.expression]) or _column_and(inner.expression, [inner.this])):
        return pair[0], {"not": pair[1], "empty": False}
    if isinstance(inner, exp.Between) and (pair := _column_and(inner.this, [inner.args["low"], inner.args["high"]])):
        return pair[0], {"between": pair[1]}
    if isinstance(inner, exp.Like) and not inner.args.get("negate") and (pair := _column_and(inner.this, [inner.expression])):
        text = pair[1][0]
        if isinstance(text, str) and text.endswith("%") and not any(ch in text[:-1] for ch in "%_\\"):
            return pair[0], {"starts_with": text[:-1]}
        return None
    ops = {exp.GT: "gt", exp.LT: "lt"}
    for kind, word in ops.items():
        if isinstance(inner, kind):
            if pair := _column_and(inner.this, [inner.expression]):
                return pair[0], {word: pair[1][0]}
            if pair := _column_and(inner.expression, [inner.this]):
                return pair[0], {"lt" if word == "gt" else "gt": pair[1][0]}
    if isinstance(inner, exp.GTE) and (pair := _column_and(inner.this, [inner.expression])):
        return pair[0], {"between": [pair[1][0], None]}
    if isinstance(inner, exp.LTE) and (pair := _column_and(inner.this, [inner.expression])):
        return pair[0], {"between": [None, pair[1][0]]}
    return None
