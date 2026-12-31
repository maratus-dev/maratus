"""Days and periods: parts of a date, retail and fiscal calendars, moving a date, moments of an interval, relative periods
(SEMANTICS sections 3, 10 and 15). `CAL` is the calendar of the model being answered."""
from __future__ import annotations

import datetime as dt
import re
import zoneinfo
from dataclasses import dataclass
from typing import Any

from maratus.model import Model

from .vocabulary import FIXED, Refused


def axis_value(axis: tuple, row: dict) -> int | None:
    """Where a row lies on a second time axis: whole days (weeks: days // 7) between the row's own date (before a shift)
    and its entity's `since`, or whole hours between the moments, floored; none without one of them."""
    a, unit = axis
    since, day = row["axes"].get(a.name), row.get("date0", row["date"])
    if since is None or day is None:
        return None
    if unit == "hour":
        moment = lambda v: v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())
        if (clock := row.get("clock")) is not None and a.name in clock["axes"]:       # elapsed time: both in UTC (SEMANTICS section 15)
            at = clock["axes"][a.name]
            return None if at is None or clock["time"] is None else int((clock["time"] - at).total_seconds() // 3600)
        return int((moment(row["time"]) - moment(since)).total_seconds() // 3600)
    days = (day - as_date(since)).days
    return days if unit == "day" else days // 7


def part_value(part: str, day: dt.date | None, time: Any) -> int | dt.date | None:
    """A part of a date: the hour of the time (a date is at midnight), the ISO day of the week (1 Monday), the day of the
    month, the month; a calendar key (month, quarter ...) its period's first day; none without a date."""
    if day is None:
        return None
    if part == "hour_of_day":
        return time.hour if isinstance(time, dt.datetime) else 0
    parts = {"day_of_week": day.isoweekday(), "day_of_month": day.day, "month_of_year": day.month}
    return parts[part] if part in parts else trunc(part, day)


def clock_value(key: str, day: dt.date | None, time: Any) -> dt.datetime | None:
    """A key of the clock: the start of the hour (of the minute) of the row's time, on the row's day; none without a day."""
    if day is None:
        return None
    hour, minute = (time.hour, time.minute) if isinstance(time, dt.datetime) else (0, 0)
    return dt.datetime.combine(day, dt.time(hour, minute if key == "minute" else 0))


def times_of(day: dt.date, size: int, zone: str | None) -> list[dt.datetime]:
    """The starts of the periods of `size` minutes a day of the wall clock has; in a zone, those with a minute its clocks show
    (an hour they skip when they go forward has none): a time is shown when it comes back from UTC as it went."""
    starts = [dt.datetime.combine(day, dt.time(m // 60, m % 60)) for m in range(0, 24 * 60, size)]
    if zone in (None, "UTC"):
        return starts
    z = zoneinfo.ZoneInfo(zone)
    seen = lambda w: w.replace(tzinfo=z).astimezone(dt.UTC).astimezone(z).replace(tzinfo=None) == w
    return [s for s in starts if any(seen(s + dt.timedelta(minutes=m)) for m in range(size))]


def as_date(v: Any) -> dt.date | None:
    if v is None:
        return None
    return v.date() if isinstance(v, dt.datetime) else v


def utc_of(wall: Any, zone: str) -> dt.datetime | None:
    """A wall-clock time in the zone (a date at its midnight) as the wall clock in UTC of the instant it names there: a
    time the clocks repeat is the later one, a time they skip is read with the offset before (as DuckDB converts them)."""
    if wall is None:
        return None
    w = wall if isinstance(wall, dt.datetime) else dt.datetime.combine(wall, dt.time())
    z = zoneinfo.ZoneInfo(zone)
    a, b = w.replace(tzinfo=z, fold=0), w.replace(tzinfo=z, fold=1)
    pick = b if a.utcoffset() != b.utcoffset() and a.astimezone(dt.UTC).astimezone(z).replace(tzinfo=None) == w else a
    return pick.astimezone(dt.UTC).replace(tzinfo=None)


@dataclass(frozen=True)
class Cal:
    """The model's calendar as this module reads it: the first day of `week`, the fiscal year's first month, a retail
    calendar (the weeks of a quarter's months, the month its year ends in, the first day of its weeks, nearest or last)."""
    week_start: int = 0
    fiscal_start: int = 1
    weeks: tuple[int, int, int] | None = None
    year_end: int = 1
    retail_start: int = 6
    nearest: bool = True


CAL = Cal()               # set by Evaluator from the model it answers for (one model per evaluator, one evaluator at a time)


def use_calendar(model: Model) -> None:
    global CAL
    c, r = model.calendar, model.calendar.retail
    CAL = Cal(c.week_start, c.fiscal_start or 1, *((r.weeks, r.year_end, r.week_start, r.year_ends == "nearest") if r else ()))


def retail_years(cal: Cal) -> list[dt.date]:
    """The first days of the retail years 1990-2110, day by day: a year ends on the last day of a week (the day before
    `retail_start`) that is nearest the last day of the month `year_end` (within 3 days of it), or the last one on or
    before that day; the next year starts the day after."""
    if cal in _YEARS:
        return _YEARS[cal]
    end_day = (cal.retail_start - 1) % 7
    out = []
    for y in range(1990, 2111):
        month_end = dt.date(y + (cal.year_end == 12), cal.year_end % 12 + 1, 1) - dt.timedelta(days=1)
        near = range(-3, 4) if cal.nearest else range(-6, 1)
        out.append(next(month_end + dt.timedelta(days=k) for k in near if (month_end + dt.timedelta(days=k)).weekday() == end_day) + dt.timedelta(days=1))
    _YEARS[cal] = out
    return out


_YEARS: dict[Cal, list[dt.date]] = {}


def retail_start(grain: str, d: dt.date) -> dt.date:
    """The first day of d's retail week, month, quarter or year: the year from the list, its weeks counted from 0, a
    quarter every 13 weeks (the 53rd week in the fourth), its months at weeks 0, a and a + b of the quarter."""
    if grain == "retail_week":
        return d - dt.timedelta(days=(d.weekday() - CAL.retail_start) % 7)
    assert CAL.weeks, "a retail period of a model without a retail calendar"
    ys = max(y for y in retail_years(CAL) if y <= d)
    week = (d - ys).days // 7
    quarter = min(week // 13, 3)
    a, b, _ = CAL.weeks
    into = week - 13 * quarter
    first = {"retail_year": 0, "retail_quarter": 13 * quarter}.get(grain, 13 * quarter + (0 if into < a else a if into < a + b else a + b))
    return ys + dt.timedelta(weeks=first)


def trunc(grain: str, d: dt.date | None) -> dt.date | None:
    if d is None:
        return None
    if grain == "day":
        return d
    if grain == "week":
        return d - dt.timedelta(days=(d.weekday() - CAL.week_start) % 7)
    if grain.startswith("retail_"):
        return retail_start(grain, d)
    if grain.startswith("fiscal_"):        # the calendar quarter or year of the date moved back to January, moved forward again
        back = moved(d, -(CAL.fiscal_start - 1), "month")
        return moved(trunc(grain.removeprefix("fiscal_"), back), CAL.fiscal_start - 1, "month")
    if grain == "month":
        return d.replace(day=1)
    if grain == "quarter":
        return d.replace(month=3 * ((d.month - 1) // 3) + 1, day=1)
    return d.replace(month=1, day=1)


def stage_of(grain: str, day: dt.date, anchor: dt.date | None) -> str | None:
    """The entity's stage on a day: none before its anchor, new in the anchor's period of the grain, returning after."""
    if anchor is None or day < anchor:
        return None
    return "new" if trunc(grain, day) == trunc(grain, anchor) else "returning"


def moved(d: dt.date | None, n: int, unit: str) -> dt.date | None:
    """A date n units later; the 31st of a month moved to a shorter month is its last day."""
    if d is None:
        return None
    if unit == "day":
        return d + dt.timedelta(days=n)
    if unit in ("week", "retail_week"):
        return d + dt.timedelta(weeks=n)
    if unit == "retail_year":            # the same day of the retail year n years away, or that year's last day
        years = retail_years(CAL)
        k = years.index(trunc("retail_year", d))
        return min(years[k + n] + (d - years[k]), years[k + n + 1] - dt.timedelta(days=1))
    total = d.year * 12 + d.month - 1 + n * {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}[unit]
    y, m = divmod(total, 12)
    last = (dt.date(y + (m == 11), (m + 1) % 12 + 1, 1) - dt.timedelta(days=1)).day
    return dt.date(y, m + 1, min(d.day, last))


def whole_units(unit: str, key: str) -> bool:
    """Whether each period of `key` (2024-2028) begins and ends on a boundary of `unit`: a quarter of months, not a week."""
    if key == unit:
        return True
    d = dt.date(2024, 1, 1)
    while d < dt.date(2029, 1, 1):
        start = trunc(key, d)
        after = last_day(key, start) + dt.timedelta(days=1)
        if trunc(unit, start) != start or trunc(unit, after) != after:
            return False
        d = after
    return True


def moved_start(d: dt.date, n: int, unit: str) -> dt.date:
    """The first day of a piece moved n units: by months, quarters and years the day after the one its day before moves
    to, so a day the shift finds no day for (30 March, a month back) reads none (1 March, after 28 February)."""
    if unit in FIXED:
        return moved(d, n, unit)
    return max(moved(d, n, unit), moved(d - dt.timedelta(days=1), n, unit) + dt.timedelta(days=1))


def moved_end(d: dt.date, n: int, unit: str) -> dt.date:
    """The last day of a piece moved n units: by months, quarters and years a month's last day to the other month's last."""
    if unit in FIXED:
        return moved(d, n, unit)
    return max(moved(d, n, unit), moved(d + dt.timedelta(days=1), n, unit) - dt.timedelta(days=1))


def instant(v: Any) -> dt.datetime | None:
    """A date as its midnight, a time as itself."""
    if v is None:
        return None
    return v if isinstance(v, dt.datetime) else dt.datetime.combine(v, dt.time())


def stands(day: Any, time: Any) -> tuple:
    """Where a row stands among the others (SEMANTICS section 1): by its date, then the rows without a time before those
    with one, then by the time, whatever orders the rows of a day (a clock, a number); after all the others without a date."""
    return instant(day) or dt.datetime.max, time is not None, 0 if time is None else instant(time) if isinstance(time, dt.date) else time


def days(a: dt.date, b: dt.date) -> list[dt.date]:
    return [a + dt.timedelta(days=n) for n in range((b - a).days + 1)]


class Span(tuple):
    """(from, to, cap) of a row that holds; `moments`: its from and to in UTC where one of them is an instant, which say whether it holds at all: from
    02:30 to 02:30 of the night the clocks go back is an hour (SEMANTICS section 15)."""
    moments: tuple[dt.datetime | None, dt.datetime | None] | None = None


def touches(span: Span, d: dt.date) -> bool:
    """The row holds at some moment of day d (and d is not after its latest_end); one without a start on none."""
    f, t, cap = span
    a, b = span.moments or (f, t)
    return f is not None and f < instant(d + dt.timedelta(days=1)) and (t is None or (t > instant(d) and b > a)) and (cap is None or d <= cap)


def at_time(span: tuple, d: dt.date, minutes: int) -> bool:
    """The row holds at that time of day d: from <= the moment < its end (and d is not after its latest_end)."""
    f, t, cap = span
    m = instant(d) + dt.timedelta(minutes=minutes)
    return f is not None and f <= m and (t is None or t > m) and (cap is None or d <= cap)


def at_end(span: tuple, d: dt.date) -> bool:
    """The row holds at the last moment of day d."""
    f, t, cap = span
    return f is not None and f < instant(d + dt.timedelta(days=1)) and (t is None or t >= instant(d + dt.timedelta(days=1))) and (cap is None or d <= cap)


def relative(text: str, as_of: dt.date) -> tuple[dt.date, dt.date]:
    """'last 3 months', 'this week' as dates, day by day: the calendar period of a day is its key (Monday weeks); a
    period is complete when its last day is on or before as_of; 'last n' takes the n latest complete periods (days: the
    n days up to as_of), 'this' the days of as_of's period up to as_of."""
    words = text.lower().replace("_", " ").split()
    if words[-2] in ("fiscal", "retail"):            # last 2 fiscal quarters, this retail_month
        words[-2:] = [f"{words[-2]}_{words[-1]}"]
    unit = words[-1].rstrip("s")
    n = int(words[1]) if len(words) == 3 else 1
    key = {"day": lambda d: d, "month": lambda d: (d.year, d.month), "quarter": lambda d: (d.year, (d.month - 1) // 3),
           "year": lambda d: d.year}.get(unit, lambda d: trunc(unit, d))
    if words[0] == "this":
        days = [d for d in (as_of - dt.timedelta(days=k) for k in range(400)) if key(d) == key(as_of)]
        return min(days), as_of
    complete = as_of if key(as_of + dt.timedelta(days=1)) != key(as_of) else as_of - dt.timedelta(days=1)
    while key(complete + dt.timedelta(days=1)) == key(complete):      # back to the last day of a complete period
        complete -= dt.timedelta(days=1)
    periods, d = [], complete
    while len(periods) < n or key(d) == periods[-1]:
        if not periods or key(d) != periods[-1]:
            if len(periods) == n:
                break
            periods.append(key(d))
        d -= dt.timedelta(days=1)
    return d + dt.timedelta(days=1), complete


def period_spec(unit: str, spec: dict, as_of: dt.date) -> dict:
    """A filter on a calendar key as a filter on the first day of the period (SEMANTICS section 5): a value is that day,
    the short form of the unit (2026-03, 2026-Q1, 2026), or, in `in` and `not`, a relative period of the unit (all its
    periods)."""
    def one(v: Any) -> list:
        if unit == "year" and isinstance(v, int) and not isinstance(v, bool):
            return [dt.date(v, 1, 1)]
        if isinstance(v, dt.date):
            day = v
        elif not isinstance(v, str):
            raise Refused("not a period")
        elif v.lower().split()[0] in ("last", "this"):
            words = v.lower().split()
            if words[-1].rstrip("s") != unit.split("_")[-1] or ("_" in unit and unit.split("_")[0] not in v.lower()):
                raise Refused("a relative period of another unit")
            first, last = relative(v, as_of)
            return sorted({trunc(unit, d) for d in days(first, last)})
        else:
            short = {"month": r"(\d{4})-(\d\d)", "quarter": r"(\d{4})-[Qq]([1-4])", "year": r"(\d{4})()"}.get(unit)
            try:
                if re.fullmatch(r"\d{4}-\d\d-\d\d", v):
                    day = dt.date.fromisoformat(v)
                elif short and (m := re.fullmatch(short, v)):
                    n = int(m[2] or 1)
                    day = dt.date(int(m[1]), 3 * n - 2 if unit == "quarter" else n, 1)
                else:
                    raise Refused("not a period")
            except ValueError:
                raise Refused("not a date") from None
        if trunc(unit, day) != day:
            raise Refused("a day inside a period")
        return [day]

    def single(v: Any) -> Any:
        if v is None:
            return None
        found = one(v)
        if len(found) != 1 or (isinstance(v, str) and v.lower().split()[0] in ("last", "this")):
            raise Refused("a relative period as a bound")
        return found[0]
    out = dict(spec)
    if out.get("every") or any(k in out for k in ("starts_with", "ends_with", "contains", "case_sensitive")):
        raise Refused("a period has no letters and no every")
    for key in ("in", "not"):
        if key in out:
            out[key] = [d for v in (out[key] if isinstance(out[key], list) else [out[key]]) for d in one(v)]
    if "between" in out:
        out["between"] = [single(v) for v in out["between"]]
        if None not in out["between"] and out["between"][0] > out["between"][1]:
            raise Refused("between upside down")
    for key in ("gt", "gte", "lt", "lte"):
        if key in out:
            out[key] = single(out[key])
    return out


def last_day(grain: str, start: dt.date) -> dt.date:
    """The last day of the calendar period that starts on `start`."""
    if grain == "day":
        return start
    if grain in ("week", "retail_week"):
        return start + dt.timedelta(days=6)
    if grain.startswith("retail_"):          # 4 to 53 weeks: the day before the next period's first
        end = start + dt.timedelta(days=27)
        while trunc(grain, end + dt.timedelta(days=1)) == start:
            end += dt.timedelta(days=1)
        return end
    return moved(start, 1, grain) - dt.timedelta(days=1)
