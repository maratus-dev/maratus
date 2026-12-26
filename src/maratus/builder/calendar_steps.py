"""Steps of life by the calendar (life_calendar_month, life_calendar_quarter, life_calendar_year; docs/design/life-steps-and-windows.md):
step k is the month (quarter, year) of the calendar k after the one the anchor lies in: the number of boundaries
crossed, DAX's DATEDIFF. Everything is read from the number of a day's period, in whole numbers: no database's own
count of months between two dates (PostgreSQL's age counts complete ones)."""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlglot import exp

from .. import sqltree as t
from ..model import AgeUnit
from ..sqltree import Piece

if TYPE_CHECKING:
    from ..dialect import DuckDB

MONTHS_IN: dict[AgeUnit, int] = {"month": 1, "quarter": 3, "year": 12}


def period_t(unit: AgeUnit, day: Piece) -> exp.Expr:
    """SQL: the number of the month (quarter, year) the date lies in, one more than that of the period before it."""
    year = t.extract("YEAR", day)
    if unit == "year":
        return t.cast(year, "INTEGER")
    month = t.extract("MONTH", t.fresh(day))
    if unit == "month":
        return t.cast(t.plus(t.times(year, t.lit(12)), month), "INTEGER")
    quarter = t.func("floor", t.div(t.paren(t.plus(month, t.lit(2))), t.lit(3.0)))
    return t.cast(t.plus(t.times(year, t.lit(4)), quarter), "INTEGER")


def step_t(unit: AgeUnit, day: Piece, anchor: Piece) -> exp.Expr:
    """SQL: the step a day lies in: 0 in the anchor's own period."""
    return t.minus(period_t(unit, day), period_t(unit, anchor))


def step_lived_t(d: DuckDB, unit: AgeUnit, k: Piece, known: Piece, last: Piece) -> exp.Expr:
    """SQL: the cohort whose last day is `last` has lived the whole of step k by the end of the day `known`: the period k after
    its own ends by then, so that more than k periods end from the start of its own to the day after `known`."""
    return t.compare(k, "<", t.paren(t.minus(period_t(unit, d.shift_t(t.fresh(known), 1, "day")), period_t(unit, t.fresh(last)))))


def step_days_t(d: DuckDB, unit: AgeUnit, anchor: Piece, k: Piece) -> tuple[exp.Expr, exp.Expr]:
    """SQL: the first and the last day of the step k of a life: its first step starts on the anchor's day."""
    def start(n: Piece) -> exp.Expr:
        months = t.func("to_months", t.cast(t.times(t.paren(n), t.lit(MONTHS_IN[unit])), "INTEGER"))      # each dialect's own `units`
        return t.cast(t.plus(d.trunc_t(unit, t.fresh(anchor)), months), "DATE")
    first = t.case([(t.compare(t.fresh(k), "=", t.lit(0)), t.fresh(anchor))], start(t.fresh(k)))
    return first, d.shift_t(start(t.plus(t.fresh(k), t.lit(1))), -1, "day")
