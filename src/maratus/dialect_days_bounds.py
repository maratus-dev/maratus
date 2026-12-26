"""A bound of days asked of what a date is made from, for DuckDB (docs/design/fewer-passes.md).

A model writes the date of a month kept as text as `last_day(CAST(strptime(month, '%Y%m') AS DATE))`. Asked of that date, `>= 2026-07-01` computes the last
day of the month of every row of the table; asked of the time the text says, it is one comparison. The functions such a date is made of never go down as their
argument goes up, so a bound on the date is a bound on the argument, exactly:

    CAST(x AS DATE) >= day   is   x >= day            (x a time without a zone)
    last_day(x) >= day       is   x >= the first day of the month of day
    last_day(x + n months)   is   the same, n months before

and the same for `<`, as day is then the first day that is out. A text that is no date still stops the statement: the text is still parsed."""
from __future__ import annotations

import datetime as dt
from typing import Literal, TypeAlias

from sqlglot import exp

from . import sqltree as t
from .savings import saves
from .sqltree import Piece

Bound: TypeAlias = Literal[">=", "<"]

MONTHS = {"MONTH": 1, "QUARTER": 3, "YEAR": 12}


def bound_of(x: Piece, day: dt.date) -> tuple[exp.Expr, dt.date]:
    """What to compare instead of the date x, and with which day, for `x >= day` and for `x < day` alike; x and the day themselves where
    nothing cheaper says it."""
    whole = t.tree_of(t.fresh(x))
    found = _made_of(whole) if saves("text_days") else None
    if found is None:
        return t.piece(x), day
    leaf, last_day, months = found
    return leaf, _months_before(day, months) if last_day else day


def least_of(x: Piece) -> exp.Expr:
    """`min(x)`, taken of what the date x is made from where that is cheaper: the date is made once."""
    whole = t.tree_of(t.fresh(x))
    if not saves("text_days") or (found := _made_of(whole)) is None:
        return t.agg("min", x)
    leaf = found[0]
    if leaf is whole:
        return t.agg("min", x)
    leaf.replace(t.agg("min", leaf.copy()))
    return whole


def of_days(x: Piece) -> bool:
    """Whether the date x is made of a text that says a day or a month and no time: as many values as days at most."""
    found = _made_of(t.tree_of(x))
    return found is not None and not any(c in found[0].text("format") for c in ("%H", "%I", "%M", "%S", "%f", "%g", "%n", "%c", "%X", "%s"))


def _made_of(x: exp.Expr) -> tuple[exp.Expr, bool, int] | None:
    """The time a text says that the date x is made from, whether x is the last day of its month, and the months added to it before that was
    taken; None for a date made otherwise."""
    last_day, months = False, 0
    while True:
        match x:
            case exp.Paren() | exp.Cast(to=exp.DataType(this=exp.DType.DATE)) if not isinstance(x, exp.TryCast):
                x = x.this
            case exp.LastDay():
                x, last_day = x.this, True
                while isinstance(x, exp.Paren):
                    x = x.this
                if isinstance(x, exp.Add):
                    if (n := _months(x.expression)) is None:
                        return None
                    x, months = x.this, months + n
            case exp.StrToTime() if "z" not in x.text("format").lower():        # %z gives a time with a zone
                return x, last_day, months
            case _:
                return None


def _months(x: exp.Expr) -> int | None:
    """The months of `INTERVAL n MONTH` (quarters, years), None for another length."""
    if not isinstance(x, exp.Interval) or not isinstance(x.this, exp.Literal) or not x.this.name.isdecimal():
        return None
    each = MONTHS.get(x.text("unit").upper())
    return None if each is None else int(x.this.name) * each


def _months_before(day: dt.date, n: int) -> dt.date:
    """The first day of the month n months before the day's."""
    months = day.year * 12 + day.month - 1 - n
    return dt.date(months // 12, months % 12 + 1, 1)
