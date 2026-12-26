"""Small helpers of the builder that write SQL as trees (sqltree.py): aggregates, numbers and days written out, a part's rows."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass

from sqlglot import exp

from .. import sqltree as t
from ..dates import _start
from ..dialect import DuckDB
from ..model import UNIT_OF, Calendar, Unit
from ..model.durations import COVERED
from ..sketches import Approximate, end_of, quantile_at
from ..sqltree import Piece

LISTED = 100          # periods of a spine written out one by one; more are counted from the first


def _is_calendar(name: str) -> bool:
    return name in UNIT_OF or name.startswith(("cohort_", "life_", "stage_", "lifecycle_"))


ADDITIVE_EMPTY = ("sum", "count", "count_distinct", COVERED)       # aggregates that are 0, not empty, over no rows (a sum of only empty values is empty)
DAILY = {"sum": "sum", "count": "sum", "count_distinct": "count_distinct", "min": "min", "max": "max"}   # how a day's partial adds up


REAGG: dict[str, str] = {"sum": "sum", "count": "sum", "min": "min", "max": "max"}    # a rollup's column of a measure, added up again


@dataclass(frozen=True, slots=True)
class Source:
    """What a part of the statement reads: a FROM item (alias r), and with a trim the join of its outliers and the condition
    that leaves them out."""
    rel: exp.Expr
    joins: tuple[exp.Join, ...] = ()
    where: exp.Expr | None = None

    def select(self, columns: Sequence[Piece], where: Piece | None = None, group_by: Sequence[Piece] = ()) -> exp.Select:
        """SELECT of columns over these rows (cut further by `where`), its nodes its own: a source may be read twice."""
        conds = [*([t.once(self.where)] if self.where is not None else []), *([where] if where is not None else [])]
        return t.select(columns, t.once(self.rel), joins=[t.once(j) for j in self.joins], where=t.and_(*conds) if conds else None, group_by=group_by)


def dim_col_t(d: str) -> exp.Column:
    """The column of a fact's rows that holds a dimension's value."""
    return t.col(f"__d_{d}")


def most_t(fn: str, xs: Sequence[Piece]) -> exp.Expr:
    """greatest(...) or least(...) of the expressions; the expression itself when there is one."""
    return t.piece(xs[0]) if len(xs) == 1 else t.func(fn, *xs)


def agg_t(agg: str | None, c: Piece, d: DuckDB, approximate: tuple[Approximate, ...] = ()) -> exp.Expr:
    """The aggregate of a measure's values `c`; `approximate`: what the request asked to approximate (a distinct count is
    where the database has an approximate one)."""
    if (q := quantile_at(agg)) is not None:
        return d.sketch_quantile_t(c, q) if "quantiles" in approximate else d.quantile_t(c, q)
    if (at := end_of(agg)) is not None:
        return d.sketch_quantile_t(c, at[1], at[0])
    if agg == "stddev":            # the sample standard deviation; empty with fewer than two values, in every database
        return t.case([(t.compare(t.agg("count", c), ">", t.lit(1)), t.func("stddev_samp", t.fresh(c)))])
    if agg == "max":
        return d.maximum_t(c)
    if agg == "count":
        return t.agg("count", c)
    if agg == "count_distinct":
        return d.count_distinct_t(c, "counts" in approximate)
    return t.func(str(agg), c)


def count_to_t(digits: int) -> exp.Select:
    """A query of the numbers 0 .. 10^digits - 1 in a column n, written with plain SQL for every database."""
    names = "abcde"[:digits]

    def one(c: str) -> exp.Subquery:
        return t.subquery(t.union_all([t.select([t.alias(t.lit(k), "n", quoted=False)]) for k in range(10)]), c)
    terms = [t.times(t.lit(10 ** k), t.col("n", c, quoted=False)) for k, c in enumerate(names)]
    n: exp.Expr = terms[0]
    for x in terms[1:]:
        n = t.plus(n, x)
    return t.select([t.alias(n, "n", quoted=False)], one(names[0]), joins=[t.join(one(c), how="CROSS") for c in names[1:]])


def spine_together_t(d: DuckDB, keys: list[tuple[int, Unit]], span: tuple[dt.date, dt.date], cal: Calendar) -> exp.Expr:
    """A query of the periods of several calendar keys of one date (month and week), in the columns k{j}: the
    combinations a day of `span` makes, not every period of one with every period of another (the week of 2 February is
    no week of January). Few of them are written out; more are read from the days of `span`, counted from the first."""
    days = (span[1] - span[0]).days + 1
    found = sorted({tuple(_start(g, span[0] + dt.timedelta(days=n), cal) for _, g in keys) for n in range(days)})
    if len(found) <= LISTED:
        return t.union_all([t.select([t.alias(d.date_t(x), f"k{j}", quoted=False) for (j, _), x in zip(keys, row)]) for row in found])
    digits = len(str(days - 1))

    def day() -> exp.Expr:
        return t.cast(t.plus(d.date_t(span[0]), t.col("n", "x", quoted=False)), "DATE")
    numbers = d.numbers_t(digits) or count_to_t(digits)
    return t.select([t.alias(d.trunc_t(g, day()), f"k{j}", quoted=False) for j, g in keys], t.subquery(numbers, "x"),
                    where=t.compare(t.col("n", "x", quoted=False), "<", t.lit(days)), distinct=True)


def spine_days_t(d: DuckDB, j: int, days: list[dt.date]) -> exp.Expr:
    """A query of the periods' first days in column k{j}. Days and weeks over a long span are counted from the first
    one (thousands of SELECTs of one row each made DuckDB spend seconds, by day over 17 years 11 s); months, quarters and
    years are written out."""
    step = (days[1] - days[0]).days if len(days) > 1 else 0
    if len(days) <= LISTED or step not in (1, 7):
        return t.union_all([t.select([t.alias(d.date_t(x), f"k{j}", quoted=False)]) for x in days])
    day = t.cast(t.plus(d.date_t(days[0]), t.times(t.lit(step), t.col("n", "x", quoted=False))), "DATE")
    return t.select([t.alias(day, f"k{j}", quoted=False)], t.subquery(count_to_t(len(str(len(days) - 1))), "x"),
                    where=t.compare(t.col("n", "x", quoted=False), "<", t.lit(len(days))))
