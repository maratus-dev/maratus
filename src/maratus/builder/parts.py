"""Parts of a date as keys (hour_of_day, day_of_week, day_of_month, month_of_year): a whole number of a cycle of the date a
calendar key reads (docs/design/date-parts.md)."""
from __future__ import annotations

import datetime as dt
import itertools
from typing import TypeAlias, assert_never

from sqlglot import exp

from .. import sqltree as t
from ..allowed import Allowed
from ..dates import _end, _start
from ..dialect import DuckDB
from ..model import PART_OF, PART_RANGE, UNIT_OF, Calendar, DatePart, Unit
from ..resolve import Inst
from ..savings import saves
from ..sqltree import Piece
from .core import _Core
from .sql import LISTED, count_to_t

Span: TypeAlias = tuple[dt.date | None, dt.date | None]        # the first day and the last, an open side None

ONE = dt.timedelta(days=1)
MONDAY = dt.date(2001, 1, 1)        # a Monday: the day of the week is counted from it (ISO 8601: 1 Monday .. 7 Sunday)


def part_sql_t(d: DuckDB, part: DatePart, day: Piece, moment: Piece = "__wall") -> exp.Expr:
    """SQL: the part of the date `day` (an expression of a DATE), or of the time `moment` for the hour, written with the
    dialect's own date arithmetic (days, trunc, seconds) so that every database counts it alike: no function whose
    numbering a session changes (SQL Server's DATEPART(weekday) follows DATEFIRST, Oracle's TO_CHAR(x, 'D') the
    territory) and no EXTRACT(HOUR) of a DATE, which PostgreSQL, Oracle, Trino and SQL Server refuse."""
    match part:
        case "hour_of_day":         # whole hours from the midnight that starts the moment's day: a DATE is on hour 0
            return t.cast(t.func("floor", t.div(d.seconds_t(t.fresh(moment), d.as_date_t(moment)), t.lit(3600.0))), "INTEGER")
        case "day_of_week":         # days since a Monday, modulo 7 whatever the sign the database gives a remainder
            days = d.days_t(day, d.date_t(MONDAY))
            return t.cast(t.plus(t.mod(t.paren(t.plus(t.mod(t.paren(days), t.lit(7)), t.lit(7))), t.lit(7)), t.lit(1)), "INTEGER")
        case "day_of_month":
            return t.cast(t.plus(d.days_t(t.fresh(day), d.trunc_t("month", day)), t.lit(1)), "INTEGER")
        case "month_of_year":
            return t.cast(t.extract("MONTH", day), "INTEGER")
        case _:
            assert_never(part)


def part_of(part: DatePart, day: dt.date) -> list[int]:
    """The values of the part a day has (every hour for hour_of_day): what `fill` adds for the days of `period`."""
    match part:
        case "hour_of_day":
            lo, hi = PART_RANGE[part]
            return list(range(lo, hi + 1))
        case "day_of_week":
            return [day.isoweekday()]
        case "day_of_month":
            return [day.day]
        case "month_of_year":
            return [day.month]
        case _:
            assert_never(part)


def date_key_t(d: DuckDB, name: str, day: Piece, moment: Piece = "__wall") -> exp.Expr:
    """SQL: what a filter on `name` reads of the date `day`: its part, or the first day of its calendar period (month)."""
    part = PART_OF.get(name)
    return part_sql_t(d, part, day, moment) if part else d.trunc_t(UNIT_OF[name], day)


def date_key_values(name: str, day: dt.date, cal: Calendar) -> list[int | dt.date]:
    """date_key_t's values of a day (every hour for hour_of_day)."""
    part = PART_OF.get(name)
    return list(part_of(part, day)) if part else [_start(UNIT_OF[name], day, cal)]


def days_of(a: Allowed, unit: Unit, cal: Calendar) -> list[Span] | None:
    """The stretches of days whose period (a month) the filter allows, in order, those that follow each other as one; None where it lets in a row without
    a date, or all but some periods."""
    if a.none_of is not None or a.empty is not None or a.prefix is not None or a.listed_in is not None or not all(isinstance(v, dt.date) for v in a.values()):
        return None
    out: list[Span] = []
    for first in sorted(set(a.one_of)) if a.one_of is not None else [None]:
        if first is not None and _start(unit, first, cal) != first:         # the first day of no period
            continue
        lows, highs = [first] if first else [], [_end(unit, first, cal)] if first else []
        for x, strict in ((a.between and a.between[0], False), (a.above, True)):
            if x is not None:
                lows.append(x if not strict and _start(unit, x, cal) == x else _end(unit, x, cal) + ONE)
        for x, strict in ((a.between and a.between[1], False), (a.below, True)):
            if x is not None:
                highs.append(_start(unit, x, cal) - ONE if strict and _start(unit, x, cal) == x else _end(unit, x, cal))
        low, high = max(lows, default=None), min(highs, default=None)
        if low is not None and high is not None and low > high:
            continue
        if out and low is not None and (end := out[-1][1]) is not None and end + ONE == low:
            out[-1] = (out[-1][0], high)
        else:
            out.append((low, high))
    return out


class _Parts(_Core):
    """Parts of a date as keys: their SQL on an instance's rows, and what is refused."""

    def on_period_t(self, i: Inst, name: str, a: Allowed) -> exp.Expr | None:
        """The filter of a calendar key asked of the rows' own days, a stretch of them for each period: nothing is computed of a row's date, and a
        bound on it reaches the scan (the quarter of 26 million dates: 1.5 s, 2 threads). None where part_key_t says it."""
        if not saves("own_days") or name in PART_OF or i.life or (spans := days_of(a, UNIT_OF[name], self.m.calendar)) is None:
            return None
        some = []
        for low, high in spans:
            column, first, last = self.own_days(i, low, high)
            bounds = [*([t.compare(t.column(column), ">=", self.d.date_t(first))] if first else []), *([t.compare(t.column(column), "<=", self.d.date_t(last))] if last else [])]
            some.append(t.between(t.column(column), self.d.date_t(first), self.d.date_t(last)) if first and last else bounds[0])
        return t.paren(t.or_(*some)) if len(some) > 1 else some[0] if some else t.compare(t.lit(1), "=", t.lit(0))

    def filtered_days(self, i: Inst) -> Span | None:
        """The first and the last day the filters on calendar keys leave the instance's rows on (an open side: None); None without such a filter, or where
        its rows are not cut by their date alone."""
        if i.life or self.life_keys(i) or self.state(i) or self.on(i) == "ended" or self.arrives(i) or self.funnel_of(i):
            return None
        found = [s for k, a in self.on_parts(i) if k not in PART_OF and (s := days_of(a, UNIT_OF[k], self.m.calendar)) is not None]
        if not found:
            return None
        lows = [min(lo for lo, _ in s if lo is not None) for s in found if s and all(lo is not None for lo, _ in s)]
        highs = [max(hi for _, hi in s if hi is not None) for s in found if s and all(hi is not None for _, hi in s)]
        return max(lows, default=None), min(highs, default=None)

    def part_keys(self, i: Inst) -> list[int]:
        """Positions of the parts of a date (day_of_week) the instance is broken down by."""
        return [j for j in self.kept(i) if self.by[j].kind == "part"]

    def part_key_t(self, i: Inst, name: str) -> exp.Expr:
        """SQL: the part of the date a calendar key of the instance reads (the row's date, moved by a shift; over a life
        window the cohort date, as `month` reads it there); the hour of the row's time (`time`, else `date`). A state and
        the rows that end are read on a day, which is on hour 0 as any date (a measure of them by the hour is refused,
        parts_refused(); a trim ranked by one is labelled so, and its rows carry no time)."""
        on_a_day = self.state(i) or self.on(i) == "ended"
        return date_key_t(self.d, name, self.coh_t(i) if i.life else "__date", "__date" if on_a_day else "__wall")

    def reads_hour(self) -> bool:
        """Whether the request reads the hour (the minute) of a row's time (a key or a filter): the fact's rows carry their time."""
        return any(k.kind == "clock" or k.name == "hour_of_day" for k in self.by if k.kind in ("part", "clock")) or any(d == "hour_of_day" for d, _ in self.q.on_parts)

    def parts_refused(self, i: Inst) -> str | None:
        """Why the instance cannot be broken down by, or cut by, the request's parts of a date; None when it can."""
        parts = list(dict.fromkeys([*(self.by[j].name for j in self.part_keys(i)), *(d for d, _ in self.on_parts(i))]))
        if not parts:
            return None
        if self.state(i) and (periods := [p for p in parts if p not in PART_OF]):
            return (f"a state (read: {self.on(i)}) is read on days, and a filter on {', '.join(periods)} cuts rows by their date: not built; "
                    f"say which days with `period` instead")
        if self.state(i):
            return (f"a state (read: {self.on(i)}) holds on days, and {', '.join(parts)} is no period it is read on; a breakdown by or a filter "
                    f"on a part of a date is not built for it: break it down by day")
        if "hour_of_day" in parts and i.life:
            return ("a life window counts each cohort from the day of its anchor, which has no hour: hour_of_day of a cohort is not built "
                    "(a measure without a life window reads the hour of each row)")
        if "hour_of_day" in parts and self.on(i) == "ended":
            return "the rows that end are read on the day they end: hour_of_day of an end is not built"
        return None


def passes(a: Allowed, v: int | dt.date) -> bool:
    """Whether a filter on a part or a period of a date keeps the value v (a day always has one)."""
    lo, hi = a.between or (None, None)
    return ((a.one_of is None or v in a.one_of) and (a.none_of is None or v not in a.none_of) and (lo is None or v >= lo) and (hi is None or v <= hi)
            and (a.above is None or v > a.above) and (a.below is None or v < a.below) and a.empty is not True)


def spine_of_date_t(d: DuckDB, keys: list[tuple[int, Unit | DatePart]], span: tuple[dt.date, dt.date], cal: Calendar,
                    kept: tuple[tuple[str, Allowed], ...] = ()) -> exp.Expr:
    """A subquery of the keys of one date (calendar keys and parts of it: month and day_of_month) in the columns k{j}: the
    combinations a day of `span` makes, no other (no 31st under February), every hour of each day for hour_of_day; only
    the days (hours) the request's filters on parts keep (`kept`: weekends only, no weekday is a row of `day`). Few of
    them are written out; more are read from the days of `span`, counted from the first."""
    days = (span[1] - span[0]).days + 1
    on_day = [(p, a) for p, a in kept if p != "hour_of_day"]
    on_hour = [a for p, a in kept if p == "hour_of_day"]

    def values(key: Unit | DatePart, day: dt.date) -> list[dt.date | int]:
        if (part := PART_OF.get(key)) is None:
            return [_start(UNIT_OF[key], day, cal)]
        return [h for h in part_of(part, day) if part != "hour_of_day" or all(passes(a, h) for a in on_hour)]
    every = [span[0] + dt.timedelta(days=n) for n in range(days)]
    chosen = [x for x in every if all(passes(a, date_key_values(p, x, cal)[0]) for p, a in on_day)]
    found = sorted({combo for x in chosen for combo in itertools.product(*(values(k, x) for _, k in keys))})
    if len(found) <= LISTED:
        def node(x: dt.date | int) -> exp.Expr:
            return d.date_t(x) if isinstance(x, dt.date) else t.cast(t.lit(x), "INTEGER")
        if not found:                     # no day of `span` passes: no row (a column of each key, typed)
            return t.select([t.alias(node(span[0] if k not in PART_OF else 0), f"k{j}", quoted=False) for j, k in keys],
                            where=t.compare(t.lit(1), "=", t.lit(0)))
        return t.union_all([t.select([t.alias(node(x), f"k{j}", quoted=False) for (j, _), x in zip(keys, row)]) for row in found])
    digits = len(str(days - 1))

    def day() -> exp.Expr:
        return t.cast(t.plus(d.date_t(span[0]), t.column("n", "x")), "DATE")

    def col(key: Unit | DatePart) -> exp.Expr:
        if (part := PART_OF.get(key)) is None:
            return d.trunc_t(UNIT_OF[key], day())
        return t.cast(t.column("n", "h"), "INTEGER") if part == "hour_of_day" else part_sql_t(d, part, day())
    cols = [t.alias(col(k), f"k{j}", quoted=False) for j, k in keys]
    hourly = any(k == "hour_of_day" for _, k in keys)
    hours = [t.join(t.subquery(t.select([t.column("n", "y")], t.subquery(d.numbers_t(2) or count_to_t(2), "y"),
                                         where=t.compare(t.column("n", "y"), "<", t.lit(24))), "h"), how="CROSS")] if hourly else []
    conds = [t.compare(t.column("n", "x"), "<", t.lit(days)), *(a.sql_t(date_key_t(d, p, day()), d) for p, a in on_day),
             *((a.sql_t(t.column("n", "h"), d) for a in on_hour) if hourly else ())]
    return t.select(cols, t.subquery(d.numbers_t(digits) or count_to_t(digits), "x"), where=t.and_(*conds), joins=hours, distinct=True)
