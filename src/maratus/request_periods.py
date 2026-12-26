"""The `period` and `cohort` of a request: two dates, or a period counted back from as_of ("last 3 months")."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, assert_never

from .dates import _move, _next_start, _start
from .errors import QueryError
from .misread import two_dates
from .model import PLAIN, UNIT_OF, AroundRequest, Calendar, Counting, FixedDates, no_unit

DATA = "data"          # `as_of: data`: the last complete day of the data the request reads (as_of_data.py)
RELATIVE = re.compile(r"\s*(?:(last)\s+(?:([1-9]\d{0,3})\s+)?|(this)\s+)((?:(?:fiscal|retail)[ _])?(?:day|week|month|quarter|year))s?\s*", re.IGNORECASE)


def asks_data(request: Any) -> bool:
    """Whether the request is as of the last complete day of its data."""
    return isinstance(request, dict) and request.get("as_of") == DATA


def undated(request: Any) -> Any:
    """The request without `as_of: data`, for what checks it with no database at hand (a saved request when the model is loaded)."""
    return {k: v for k, v in request.items() if k != "as_of"} if asks_data(request) else request


def relative_span(text: str, as_of: dt.date, cal: Calendar = PLAIN) -> tuple[dt.date, dt.date]:
    """Dates of a relative period, counted back from as_of (the last complete day):
    last N days: the N days up to as_of; last N weeks, months, quarters, years: the N complete calendar periods up to
    as_of (the period of as_of counts once as_of is its last day); this week, month, quarter, year: from its start to as_of.
    Weeks start on the calendar's first day (Monday by default), as the `week` dimension; the periods of its fiscal year
    and retail calendar count the same way (last 2 fiscal quarters, this retail_month). ValueError when the text is
    none of these, a QueryError when the calendar has not the unit."""
    m = RELATIVE.fullmatch(text)
    if m is None or (m[3] and m[4].lower() == "day") or (unit := UNIT_OF.get(m[4].lower().replace(" ", "_"))) is None:
        raise ValueError(text)
    if cal.unit(unit) is None:
        raise QueryError(no_unit(unit))
    n = int(m[2] or 1)
    start = as_of if unit == "day" else _start(unit, as_of, cal)
    if m[3]:
        return start, as_of
    if unit == "day":
        return as_of - dt.timedelta(days=n - 1), as_of
    end = _next_start(as_of, unit, cal) - dt.timedelta(days=1)
    if as_of < end:                         # the period of as_of is not complete: the periods before it
        end = start - dt.timedelta(days=1)
        start = _start(unit, end, cal)
    for _ in range(n - 1):
        start = _start(unit, start - dt.timedelta(days=1), cal)
    return start, end


def _span(value: Any, what: str, as_of: dt.date | None = None, cal: Calendar = PLAIN) -> tuple[dt.date, dt.date] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            return relative_span(value, as_of or dt.date.today(), cal)
        except QueryError as e:
            raise QueryError(f"{what}: {e}") from e
        except ValueError as e:
            extra = "".join(f", {u.replace('_', ' ')}" for u in cal.units[5:])
            raise QueryError(f"{what}: expected two dates, or a period counted back from as_of: 'last 7 days', 'last 3 months' "
                             f"(complete months), 'this month' (to date), with day, week, month, quarter or year{extra}") from e
    try:
        a, b = (v if isinstance(v, dt.date) else dt.date.fromisoformat(str(v)) for v in value)
    except (TypeError, ValueError) as e:
        raise QueryError(f"{what}: expected two dates{two_dates(value)}") from e
    if a > b:
        raise QueryError(f"{what}: from is later than to")
    return a, b


def counted_days(c: Counting, period: tuple[dt.date, dt.date] | None, cal: Calendar) -> tuple[dt.date, dt.date] | None:
    """The days a dimension from a measure (a first or last value) reads its rows in, besides up to as_of: the request's `period` for `period:
    request` (None without one), its own dates, the whole units around the request's period (None without one: up to
    as_of, as `request`), none for `period: as_of`."""
    match c:
        case "request":
            return period
        case "as_of":
            return None
        case FixedDates(first, last):
            return first, last
        case AroundRequest(unit, start, end):
            if period is None:
                return None
            lo, hi = _move(period[0], start, unit, cal), _move(period[1], end, unit, cal)
            return lo if unit == "day" else _start(unit, lo, cal), _next_start(hi, unit, cal) - dt.timedelta(days=1)
        case other:
            assert_never(other)
