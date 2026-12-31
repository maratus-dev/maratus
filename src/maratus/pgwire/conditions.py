"""WHERE and HAVING of a SELECT over the model's table: conditions on dimensions become the request's `filters` (SQL's
three-valued logic kept), conditions on the dates of calendar keys narrow `period` or `cohort`, conditions on measures
become `having`."""
from __future__ import annotations

import datetime as dt
import itertools
from collections.abc import Callable
from typing import Any, cast

from sqlglot import exp

from ..dates import _next_start, _start
from ..model import Calendar, Unit
from .reading import FIRST, LAST, Build, Refused, as_date, coerce, column, day_of, value
from .table import Column, date_key


def conjuncts(x: exp.Expr) -> list[exp.Expr]:
    """The parts of a chain of ANDs, without recursion (a BI tool writes a thousand of them)."""
    x = x.unnest()
    return list(x.flatten()) if isinstance(x, exp.And) else [x]


def where(x: exp.Expr, b: Build) -> dict[str, Any]:
    """WHERE: the conditions on dates of calendar keys become `period` and `cohort`, the others `filters`: under `and`, as two may be on one dimension."""
    parts = []
    for c in conjuncts(x):
        if _true(c):
            continue
        if is_false(c):
            b.empty = True
            continue
        if _span(c, b):
            continue
        parts.append(_cond(c, b, False))
    if not parts:
        return {}
    return {"filters": {"and": parts}}


def _true(x: exp.Expr) -> bool:
    x = x.unnest()
    return (isinstance(x, exp.Boolean) and x.this is True) or (isinstance(x, exp.EQ) and _same_literals(x))


def is_false(x: exp.Expr) -> bool:
    x = x.unnest()
    return (isinstance(x, exp.Boolean) and x.this is False) or (isinstance(x, exp.EQ) and _literal_pair(x) is not None and not _same_literals(x))


def _literal_pair(x: exp.EQ) -> tuple[Any, Any] | None:
    try:
        return value(x.this), value(x.expression)
    except Refused:
        return None


def _same_literals(x: exp.EQ) -> bool:
    pair = _literal_pair(x)
    return pair is not None and pair[0] == pair[1]


def _sides(x: exp.Expr, b: Build) -> tuple[Column, Any, bool]:
    """(column, value, flipped) of a comparison between a column and a value."""
    left, right = x.this, x.expression
    c = column(left, b)
    if c is not None:
        return c, value(right), False
    c = column(right, b)
    if c is not None:
        return c, value(left), True
    raise Refused(f"{x.sql(dialect='postgres')}: a condition compares a dimension with a value")


FLIP = {"gt": "lt", "lt": "gt", "gte": "lte", "lte": "gte", "eq": "eq", "neq": "neq"}
OPS: dict[type, str] = {exp.EQ: "eq", exp.NEQ: "neq", exp.GT: "gt", exp.GTE: "gte", exp.LT: "lt", exp.LTE: "lte"}
NOT_OP = {"eq": "neq", "neq": "eq", "gt": "lte", "lte": "gt", "lt": "gte", "gte": "lt"}


def _cond(x: exp.Expr, b: Build, neg: bool) -> dict[str, Any]:
    """A condition on dimensions as `filters` writes it, NOT pushed down to the comparisons; SQL's three-valued logic kept:
    a row without a value passes neither `country <> 'DE'` nor its negation."""
    x = x.unnest()
    match x:
        case exp.Not():
            return _cond(x.this, b, not neg)
        case exp.And() | exp.Or():          # a chain of one of them as one list: `a = 1 OR a = 2 OR ...` nests no deeper with each value
            word = "and" if isinstance(x, exp.And) != neg else "or"
            return {word: [_cond(p, b, neg) for p in x.flatten()]}
        case exp.EQ() | exp.NEQ() | exp.GT() | exp.GTE() | exp.LT() | exp.LTE():
            c, v, flipped = _sides(x, b)
            op = OPS[type(x)]
            op = FLIP[op] if flipped else op
            return _leaf(_dimension(c), NOT_OP[op] if neg else op, coerce(c, v))
        case exp.In():
            c = _dimension(column(x.this, b))
            if x.args.get("query") is not None:
                raise Refused("IN (SELECT ...) is not supported: list the values")
            vs = [coerce(c, value(v)) for v in x.expressions]
            return {c.name: {"not": vs, "empty": False} if neg else vs}
        case exp.Between():
            c = _dimension(column(x.this, b))
            lo, hi = coerce(c, value(x.args["low"])), coerce(c, value(x.args["high"]))
            return {"or": [{c.name: {"lt": lo}}, {c.name: {"gt": hi}}]} if neg else {c.name: {"between": [lo, hi]}}
        case exp.Is():
            c = _dimension(column(x.this, b))
            if not isinstance(x.expression, exp.Null):
                raise Refused("IS takes NULL or NOT NULL here")
            return {c.name: {"empty": bool(x.args.get("negate")) == neg}}
        case exp.Like() | exp.ILike() | exp.Escape():
            return _like(x, b, neg)
        case exp.Column():
            c = _dimension(column(x, b))
            return {c.name: [not neg]}
    raise Refused(f"{x.sql(dialect='postgres')}: not a condition the endpoint reads (=, <>, <, >, IN, BETWEEN, IS NULL, LIKE, ILIKE, AND, OR, NOT)")


def _like(x: exp.Expr, b: Build, neg: bool) -> dict[str, Any]:
    """LIKE and ILIKE whose pattern is a text with % at its ends: the words of a filter. A wildcard after the escape (the backslash, or ESCAPE's) is a letter."""
    escape: Any = "\\"
    if isinstance(x, exp.Escape):
        x, escape = x.this.unnest(), value(x.expression)
    if not isinstance(x, (exp.Like, exp.ILike)):
        raise Refused("ESCAPE is read after LIKE and ILIKE")
    c = _dimension(column(x.this, b))
    pattern = value(x.expression)
    if neg or x.args.get("negate"):
        raise Refused("NOT LIKE is not supported: a filter has no word for a text without a part; list the values (NOT IN)")
    if not isinstance(pattern, str) or not isinstance(escape, str) or len(escape) > 1:
        raise Refused("LIKE takes a text: 'text%', '%text' or '%text%'")
    parts: list[str | None] = []            # the letters, and None for each %
    letters = iter(pattern)
    for ch in letters:
        if ch == escape:
            if (after := next(letters, None)) is None:
                raise Refused("LIKE: the pattern ends with its escape character")
            parts.append(after)
        elif ch == "_":
            raise Refused("LIKE: _ (any one letter) is not supported; as a letter it is written \\_")
        else:
            parts.append(None if ch == "%" else ch)
    first, last = bool(parts) and parts[0] is None, bool(parts) and parts[-1] is None
    while parts and parts[0] is None:
        parts.pop(0)
    while parts and parts[-1] is None:
        parts.pop()
    if None in parts:
        raise Refused("LIKE is supported as 'text%', '%text' and '%text%': no % inside the text")
    text = "".join(p for p in parts if p is not None)
    if not text and (first or last):
        return {c.name: {"empty": False}}                 # LIKE '%': any value
    word = "contains" if first and last else "ends_with" if first else "starts_with" if last else "in"
    return {c.name: {word: text, **({"case_sensitive": False} if isinstance(x, exp.ILike) else {})}}


def _dimension(c: Column | None) -> Column:
    if c is None:
        raise Refused("a condition compares a dimension with a value")
    if c.kind == "measure":
        raise Refused(f'"{c.name}" is a measure: a condition on a measure goes in HAVING (HAVING SUM({c.name}) > 100)', "42803")
    if c.kind == "calendar":
        raise Refused(f'"{c.name}": a calendar key takes one range of dates, joined to the other conditions by AND (>=, <=, BETWEEN, =)')
    return c


def _leaf(c: Column, op: str, v: Any) -> dict[str, Any]:
    if v is None:
        raise Refused(f'"{c.name}" compared with NULL: write IS NULL or IS NOT NULL')
    match op:
        case "eq":
            return {c.name: [v]}
        case "neq":
            return {c.name: {"not": [v], "empty": False}}
        case "gt" | "lt":
            return {c.name: {op: v}}
        case "gte":
            return {c.name: {"between": [v, None]}}
        case "lte":
            return {c.name: {"between": [None, v]}}
    raise AssertionError(op)


def _span(x: exp.Expr, b: Build) -> bool:
    """A condition on the dates of a calendar key: narrows `period` (or `cohort`) to the days whose period passes it."""
    x = x.unnest()
    if isinstance(x, tuple(OPS)):
        col = column(x.this, b) or column(x.expression, b)
    elif isinstance(x, (exp.Between, exp.In, exp.Is)):
        col = column(x.this, b)
    else:
        return False
    if col is None or col.kind != "calendar":
        return False
    if not date_key(col):
        raise Refused(f'"{col.name}": conditions on this key are not supported, only on dates of calendar keys and on dimensions')
    assert col.period is not None
    kind, unit = col.period[0], cast(Unit, col.period[1])
    cal = b.calendar
    match x:
        case exp.Is() if x.args.get("negate"):
            return True                                   # a calendar key is never empty
        case exp.Between():
            for op, v in (("gte", x.args["low"]), ("lte", x.args["high"])):
                _narrow(b, kind, *_bound(op, as_date(value(v)), unit, cal))
            return True
        case exp.In() if not x.args.get("query"):
            days = sorted(day_of(as_date(value(v))) for v in x.expressions)
            starts = [_start(unit, d, cal) == d for d in days]
            if not all(starts) or any(_next_start(a, unit, cal) != c for a, c in itertools.pairwise(days)):
                raise Refused(f'"{col.name}" IN (...): the periods must follow each other (one range of dates)')
            _narrow(b, kind, days[0], _next_start(days[-1], unit, cal) - dt.timedelta(days=1))
            return True
        case exp.EQ() | exp.GT() | exp.GTE() | exp.LT() | exp.LTE():
            _, v, flipped = _sides(x, b)
            op = OPS[type(x)]
            _narrow(b, kind, *_bound(FLIP[op] if flipped else op, as_date(v), unit, cal))
            return True
    raise Refused(f'"{col.name}": a calendar key takes one range of dates, joined to the other conditions by AND (>=, <=, BETWEEN, =)')


def _bound(op: str, v: dt.datetime | dt.date, unit: Unit, cal: Calendar) -> tuple[dt.date, dt.date]:
    """The days whose period of `unit` compares so with v."""
    day = day_of(v)
    if isinstance(v, dt.datetime) and v.time() != dt.time():      # a moment inside the day: after it means the next day
        op = {"gte": "gt", "lt": "lte", "eq": "never"}.get(op, op)
    start = _start(unit, day, cal)
    after = _next_start(day, unit, cal)
    one = dt.timedelta(days=1)
    match op:
        case "eq":
            return (day, after - one) if start == day else (LAST, FIRST)
        case "gte":
            return (day if start == day else after), LAST
        case "gt":
            return after, LAST
        case "lte":
            return FIRST, after - one
        case "lt":
            return FIRST, (day - one if start == day else after - one)
        case "never":
            return LAST, FIRST
    raise Refused(f"<> on a calendar key is not supported: {op}")


def _narrow(b: Build, kind: str, lo: dt.date, hi: dt.date) -> None:
    old = b.spans.get(kind, (FIRST, LAST))
    lo, hi = max(old[0], lo), min(old[1], hi)
    if lo > hi:
        b.empty = True
        return
    b.spans[kind] = (lo, hi)


def having(x: exp.Expr, b: Build, measure: Callable[[exp.Expr, Build], str | None]) -> dict[str, Any]:
    """HAVING: comparisons of measures (in MEASURE() or their aggregate) with numbers, joined by AND."""
    out: dict[str, dict[str, Any]] = {}
    for c in conjuncts(x):
        c = c.unnest()
        if not isinstance(c, tuple(OPS)):
            raise Refused("HAVING takes comparisons of measures with numbers, joined by AND")
        op = OPS[type(c)]
        ref, other = measure(c.this, b), c.expression
        if ref is None:
            ref, other, op = measure(c.expression, b), c.this, FLIP[op]
        if ref is None:
            raise Refused("HAVING compares a measure (in MEASURE() or its aggregate) with a number")
        v = value(other)
        spec = {"eq": {"in": [v]}, "neq": {"not": [v]}, "gt": {"gt": v}, "lt": {"lt": v}, "gte": {"between": [v, None]}, "lte": {"between": [None, v]}}[op]
        if set(spec) & set(out.get(ref, {})):
            raise Refused(f"HAVING: two conditions of the same kind on {ref}")
        out[ref] = out.get(ref, {}) | spec
    return out
