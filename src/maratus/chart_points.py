"""The statement of an answer thinned to the points of a line chart (chart.py): windows over the rows of the answer, once every
formula, `having` and total row is computed (M4)."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence

from sqlglot import exp

from . import sqltree as t
from .chart import along_of, chart_note
from .dialect import DuckDB
from .model import CLOCK_MINUTES, CLOCK_OF, Model
from .notes import Note
from .orphans import Hoisted
from .request import CHART_ROWS, OTHER, Key, Query, interval_names, key_of
from .totals import _order, _total_order

A_COLUMN = 4                   # rows of a measure a pixel column needs: first, last, smallest, largest
MONDAY = dt.date(2001, 1, 1)   # the day the place of a row on the axis is counted from


def pointed(model: Model, q: Query, d: DuckDB, answer: exp.Expr, hoisted: Hoisted | None, columns: tuple[str, ...], merge: bool,
            flags: tuple[str, ...]) -> tuple[exp.Expr, tuple[str, ...], Note]:
    """(the statement, its columns, its note) of an answer with `chart`: the answer's tree and the piece of it `run` sends apart from
    its CTEs (`hoisted`), each thinned to its points. CHART_ROWS stands after the answer's columns, before the flags of the total rows."""
    assert q.chart is not None
    width, keys = q.chart, [key_of(model, n) for n in q.by]
    values = [c for c in (*q.measures, *interval_names(q.measures)) if c in columns]
    said = (*columns[:len(columns) - len(flags)], CHART_ROWS, *flags)

    def points(tree: exp.Expr) -> exp.Select:
        return points_t(d, tree, keys, width, said, values, [*([OTHER] if merge else []), *flags], _total_order(q, merge) if flags else _order(q, merge))
    if hoisted is not None and hoisted.main is not None:
        hoisted.main = points(hoisted.main)
    return points(answer), said, chart_note(width)


def _c(name: str, table: str = "a") -> exp.Expr:
    return t.col(name, table)


def _mine(name: str) -> exp.Expr:
    return t.col(f"__c_{name}", "a", quoted=False)


def _place_t(d: DuckDB, key: Key, name: str) -> exp.Expr:
    """SQL: the row's place on the axis, a whole number: the days, or the minutes, since a Monday. NULL for a row without a date."""
    day = d.as_date_t(_c(name))
    days = d.days_t(day, d.date_t(MONDAY))
    if key.kind != "clock":
        return days
    minutes = t.cast(t.func("floor", t.div(d.seconds_t(_c(name), day.copy()), t.lit(60.0))), "INTEGER")
    return t.plus(t.times(t.cast(days, "BIGINT"), t.lit(24 * 60 // CLOCK_MINUTES[CLOCK_OF[key.name]])),
                  minutes if CLOCK_MINUTES[CLOCK_OF[key.name]] == 1 else t.cast(t.func("floor", t.div(minutes, t.lit(60.0))), "INTEGER"))


def points_t(d: DuckDB, answer: exp.Expr, keys: Sequence[Key], width: int, columns: Sequence[str], values: Sequence[str], levels: Sequence[str],
              order: Sequence[exp.Ordered]) -> exp.Select:
    """The answer (its tree, taken over) thinned to the points a chart `width` pixels wide needs, in `order`, with the columns
    `columns`, CHART_ROWS (how many rows the answer has) among them. `values`: the columns drawn (the measures and the ends of
    their intervals); `levels`: the flags that tell the total rows and the merged groups from the others, each a line of its own.
    A row without a place on the axis (a total over it, a row without a date) is no point and is kept."""
    withs = answer.args.pop("with_", None)
    answer.set("order", None)
    along = along_of(keys)
    others = [k.name for j, k in enumerate(keys) if j != along]

    def line() -> list[exp.Expr]:              # a node stands in one place of a tree: written anew for each window
        return [_c(n) for n in (*others, *levels)]
    placed = t.select([t.star("a"), t.alias(_place_t(d, keys[along], keys[along].name), "__c_x", quoted=False)], t.subquery(answer, "a"))
    ranged = t.select([t.star("a"), t.alias(t.window(t.func("min", _mine("x"))), "__c_lo", quoted=False), t.alias(t.window(t.func("max", _mine("x"))), "__c_hi", quoted=False),
                       t.alias(t.window(t.func("count", _mine("x")), partition=line()), "__c_n", quoted=False),
                       t.alias(t.window(t.agg("count")), "__c_rows", quoted=False)], t.subquery(placed, "a"))
    # the pixel column of a row: its part of the way from the first row of the answer to the last, times the width; the last row is in the last column
    # (a width of 0, one place alone, is the first case; it stands as 1 here: ClickHouse divides in the rows a CASE leaves out too, and has no INTEGER for a nan)
    wide = t.minus(_mine("hi"), _mine("lo"))
    part = t.div(t.times(t.cast(t.paren(t.minus(_mine("x"), _mine("lo"))), "BIGINT"), t.lit(width)), t.case([(t.compare(wide, ">", t.lit(0)), t.fresh(wide))], t.lit(1)))
    column = t.case([(t.compare(_mine("x"), "=", _mine("hi")), t.lit(width - 1))], t.cast(t.func("floor", part), "INTEGER"))
    pixels = t.select([t.star("a"), t.alias(column, "__c_px", quoted=False)], t.subquery(ranged, "a"))

    def nth(*by: exp.Ordered) -> exp.Expr:
        return t.window(t.func("row_number"), partition=[*line(), _mine("px")], order=[*by, t.ordered(_mine("x"))])
    ranks = [t.alias(nth(), "__c_first", quoted=False), t.alias(t.window(t.func("row_number"), partition=[*line(), _mine("px")], order=[t.ordered(_mine("x"), desc=True)]),
                                                               "__c_last", quoted=False)]
    for n, v in enumerate(values):              # an empty value is neither: sorted last by every database alike
        for end, desc in (("lo", False), ("hi", True)):
            empty = t.case([(t.is_null(_c(v)), t.lit(1))], t.lit(0))
            ranks.append(t.alias(nth(t.ordered(empty), t.ordered(_c(v), desc=desc)), f"__c_{end}{n}", quoted=False))
    ranked = t.select([t.star("a"), *ranks], t.subquery(pixels, "a"))
    kept = [t.is_null(_mine("x")), t.compare(_mine("n"), "<=", t.lit(A_COLUMN * width)),
            *(t.compare(_mine(x), "=", t.lit(1)) for x in ("first", "last", *(f"{end}{n}" for n in range(len(values)) for end in ("lo", "hi"))))]
    out = t.select([t.alias(_mine("rows") if c == CHART_ROWS else _c(c), c) for c in columns], t.subquery(ranked, "a"), where=t.or_(*kept), order_by=order)
    if withs is not None:
        out.set("with_", withs)
    return out
