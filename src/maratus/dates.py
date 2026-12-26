"""Calendar arithmetic of the compiler: periods, their starts, dates moved by units, in Python (the SQL side is in dialect.py).
Every function takes the model's calendar: the first day of its weeks, its fiscal year, its retail calendar."""
from __future__ import annotations

import calendar
import datetime as dt
from functools import cache
from typing import assert_never

from .model import (
    FIXED,
    Calendar,
    Grain,
    Retail,
    Shift,
    Unit,
)

MAX_SPINE = 10_000          # periods of one calendar dimension the date spine writes out
LONGEST = {"retail_week": 7, "retail_month": 42, "retail_quarter": 98, "retail_year": 371}   # days: a period's start plus these is in the next one


def _year(y: int) -> int:
    """A year a date can have: one outside 1..9999 is an OverflowError, as a date moved past them by a timedelta is
    (dated() refuses the request that leads to one)."""
    if not dt.MINYEAR <= y <= dt.MAXYEAR:
        raise OverflowError(f"year {y} is out of range")
    return y


def _coarser(grain: Grain, g: Unit, cal: Calendar) -> bool:
    """Whether periods of g are whole periods of grain (a rollup's): a month of days or of months, a year of quarters, a
    fiscal quarter of months; a week is whole only in days, a retail month in days or in weeks that start on its day."""
    if grain in ("day", g):
        return True
    match grain:
        case "month":
            return g in ("quarter", "year", "fiscal_quarter", "fiscal_year")
        case "quarter":
            return g == "year" or (g in ("fiscal_quarter", "fiscal_year") and (cal.fiscal_start or 1) % 3 == 1)
        case "week":
            return g.startswith("retail_") and cal.retail is not None and cal.retail.week_start == cal.week_start
        case "year":
            return g == "fiscal_year" and cal.fiscal_start == 1
        case "day":
            return True
        case _:
            assert_never(grain)


def _next_start(d: dt.date, grain: Unit, cal: Calendar) -> dt.date:
    """The first day of the period of the grain after the one d is in."""
    if grain == "day":
        return d + dt.timedelta(days=1)
    return _after(_start(grain, d, cal), grain, cal)


def _end(unit: Unit, d: dt.date, cal: Calendar) -> dt.date:
    """The last day of the period of the unit that holds d."""
    return _next_start(d, unit, cal) - dt.timedelta(days=1)


@cache
def _whole(unit: Unit, key: Unit, cal: Calendar) -> bool:
    """Whether every period of `key` (a calendar key of an answer) is made of whole periods of `unit`: a quarter of months,
    a fiscal year of fiscal quarters, a retail year of retail weeks; not a week of months, nor a month of weeks. Told from
    the periods of 1990-2050 themselves, so that any first day of a week, fiscal year or retail calendar is right."""
    if key == unit:
        return True
    if key == "day":
        return False
    s, last = _start(key, dt.date(1990, 1, 1), cal), dt.date(2050, 1, 1)
    while s < last:
        if _start(unit, s, cal) != s:
            return False
        s = _after(s, key, cal)
    return True


def _after(start: dt.date, grain: Unit, cal: Calendar) -> dt.date:
    """The first day of the period after the one that starts on `start`."""
    if grain in LONGEST:
        return _start(grain, start + dt.timedelta(days=LONGEST[grain]), cal)
    return _move(start, 1, grain, cal)


def splits(grain: str, shift: Shift) -> bool:
    """Whether the days of one plain period of `grain` may lie in two periods once the shift moves them, or two of them in one: 28 to 31 January all
    move to 28 February, a week moved by a month lies in two weeks. Not a day or a week moved by weeks, nor a month moved by months."""
    if shift.unit in FIXED:
        days = shift.n * (1 if shift.unit == "day" else 7)
        return grain not in ("day", "week") or (grain == "week" and days % 7 != 0)
    months = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}.get(shift.unit)
    own = {"month": 1, "quarter": 3, "year": 12}.get(grain)
    return months is None or own is None or shift.n * months % own != 0


def _move(d: dt.date, n: int, unit: Unit, cal: Calendar) -> dt.date:
    """d moved by n units; a month end stays in its month, as in the databases. By a retail period: the same day of the
    period n periods away (its first day stays the first), the period's last day where that one is shorter."""
    match unit:
        case "day" | "week" | "retail_week":
            return d + dt.timedelta(days=n * (1 if unit == "day" else 7))
        case "month" | "quarter" | "year" | "fiscal_quarter" | "fiscal_year":
            months = d.month - 1 + n * {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}[unit]
            y, m = d.year + months // 12, months % 12 + 1
            return dt.date(_year(y), m, min(d.day, calendar.monthrange(y, m)[1]))
        case "retail_month" | "retail_quarter" | "retail_year":
            assert cal.retail is not None, f"a retail period ({unit}) of a model without a retail calendar"
            return _retail_move(d, n, unit, cal.retail)
        case _:
            assert_never(unit)


def _hull(spans: list[tuple[dt.date | None, dt.date | None]]) -> tuple[dt.date | None, dt.date | None]:
    """The smallest range holding every span; a side is open when one span is open there."""
    los, his = [s[0] for s in spans if s[0] is not None], [s[1] for s in spans if s[1] is not None]
    return (None if len(los) < len(spans) else min(los), None if len(his) < len(spans) else max(his))


def _periods(grain: Unit, span: tuple[dt.date, dt.date], cal: Calendar) -> list[dt.date]:
    """The first days of the periods of a grain from the one holding span[0] to the one holding span[1]."""
    first = span[0] if grain == "day" else _start(grain, span[0], cal)
    out: list[dt.date] = []
    while first <= span[1] and len(out) <= MAX_SPINE:
        out.append(first)
        first = _after(first, grain, cal) if grain != "day" else first + dt.timedelta(days=1)
    return out


def _start(unit: Unit, d: dt.date, cal: Calendar) -> dt.date:
    """The first day of the week (from the calendar's first day), month, quarter or year of a date; of its fiscal quarter
    or year; of its retail week, month, quarter or year."""
    match unit:
        case "day":
            return d
        case "week":
            return _week(d, cal.week_start)
        case "month":
            return d.replace(day=1)
        case "quarter":
            return d.replace(month=3 * ((d.month - 1) // 3) + 1, day=1)
        case "year":
            return d.replace(month=1, day=1)
        case "fiscal_quarter" | "fiscal_year":
            k = (cal.fiscal_start or 1) - 1          # months the fiscal year starts after January
            return _move(_start("quarter" if unit == "fiscal_quarter" else "year", _move(d, -k, "month", cal), cal), k, "month", cal)
        case "retail_week" | "retail_month" | "retail_quarter" | "retail_year":
            assert cal.retail is not None, f"a retail period ({unit}) of a model without a retail calendar"
            r = cal.retail
            if unit == "retail_week":
                return _week(d, r.week_start)
            ys = _retail_year(d, r)
            w = (_week(d, r.week_start) - ys).days // 7          # the week of the year, from 0 (52: a 53rd week)
            return ys + dt.timedelta(weeks=_first_week(unit, w, r))
        case _:
            assert_never(unit)


def _first_week(unit: Unit, w: int, r: Retail) -> int:
    """The first week of the year (from 0) of the retail period that holds week w."""
    if unit == "retail_year":
        return 0
    if unit == "retail_quarter":
        return 13 * min(w // 13, 3)
    return max(s for s in r.starts if s <= w)


def _week(d: dt.date, first: int) -> dt.date:
    """The first day of d's week, weeks starting on `first` (0 Monday … 6 Sunday)."""
    return d - dt.timedelta(days=(d.weekday() - first) % 7)


def _nominal(d: dt.date, r: Retail) -> dt.date:
    """The first day of the month after `year_end` that names the retail year of d: the year starts on the first day of
    a week near it (the week holding it, or the one nearest it)."""
    lead = 3 if r.year_ends == "nearest" else 0
    x = _week(d, r.week_start) + dt.timedelta(days=6 - lead)   # a year starting on or before d's week starts near a first day on or before x
    first = r.year_end % 12 + 1
    return dt.date(_year(x.year if x.month >= first else x.year - 1), first, 1)


def _year_from(nominal: dt.date, r: Retail) -> dt.date:
    """The first day of the retail year named by the first day of a month (_nominal)."""
    return _week(nominal + dt.timedelta(days=3 if r.year_ends == "nearest" else 0), r.week_start)


def _retail_year(d: dt.date, r: Retail) -> dt.date:
    """The first day of d's retail year."""
    return _year_from(_nominal(d, r), r)


def _retail_move(d: dt.date, n: int, unit: Unit, r: Retail) -> dt.date:
    """d moved by n retail months, quarters or years: the same day of the period n periods away, or its last day."""
    nominal = _nominal(d, r)
    ys = _year_from(nominal, r)
    w = (_week(d, r.week_start) - ys).days // 7
    first = _first_week(unit, w, r)
    day = (d - ys).days - 7 * first                                  # the day of the period, from 0
    starts = {"retail_month": r.starts, "retail_quarter": (0, 13, 26, 39)}.get(unit, (0,))
    per, index = len(starts), starts.index(first)
    years, to = divmod(index + n, per)
    year = _year_from(nominal.replace(year=_year(nominal.year + years)), r)
    after = _year_from(nominal.replace(year=_year(nominal.year + years + 1)), r)
    begin = year + dt.timedelta(weeks=starts[to])
    end = after - dt.timedelta(days=1) if to == per - 1 else year + dt.timedelta(weeks=starts[to + 1], days=-1)
    return min(begin + dt.timedelta(days=day), end)
