"""The calendars: the start and the end of a period, moving a day, the spans a request names."""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from typing import Any

from maratus.model import Model

from .values import NotCovered, _add_months, _to_date


@dataclass(frozen=True, slots=True)
class _Calendar:
    week_start: int
    fiscal_start: int | None
    has_retail: bool

    @classmethod
    def of(cls, m: Model) -> _Calendar:
        c = m.calendar
        return cls(c.week_start, c.fiscal_start, c.retail is not None)


def _start_of(grain: str, d: dt.date, cal: _Calendar) -> dt.date:
    if grain == "day":
        return d
    if grain == "week":
        return d - dt.timedelta(days=(d.weekday() - cal.week_start) % 7)
    if grain == "month":
        return d.replace(day=1)
    if grain == "quarter":
        return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    if grain == "year":
        return d.replace(month=1, day=1)
    if grain in ("fiscal_quarter", "fiscal_year"):
        if cal.fiscal_start is None:
            raise NotCovered(f"calendar key {grain}: the model has no fiscal year")
        f = cal.fiscal_start
        y = d.year if d.month >= f else d.year - 1
        fy = dt.date(y, f, 1)
        if grain == "fiscal_year":
            return fy
        months = (d.year - fy.year) * 12 + d.month - f
        return _add_months(fy, months // 3 * 3)
    if grain.startswith("retail_"):
        if not cal.has_retail:
            raise NotCovered(f"calendar key {grain}: the model has no retail calendar")
        raise NotCovered(f"calendar key {grain}")
    raise NotCovered(f"calendar key {grain}")


def _end_of(grain: str, d: dt.date, cal: _Calendar) -> dt.date:
    s = _start_of(grain, d, cal)
    if grain == "day":
        return s
    if grain == "week":
        return s + dt.timedelta(days=6)
    if grain == "month":
        return _add_months(s, 1) - dt.timedelta(days=1)
    if grain == "quarter":
        return _add_months(s, 3) - dt.timedelta(days=1)
    if grain == "year":
        return dt.date(s.year, 12, 31)
    if grain == "fiscal_quarter":
        return _add_months(s, 3) - dt.timedelta(days=1)
    if grain == "fiscal_year":
        return _add_months(s, 12) - dt.timedelta(days=1)
    if grain.startswith("retail_"):
        raise NotCovered(f"calendar key {grain}")
    raise NotCovered(f"calendar key {grain}")


def _move(d: dt.date | None, n: int, unit: str) -> dt.date | None:
    if d is None or n == 0:
        return d
    if unit == "day":
        return d + dt.timedelta(days=n)
    if unit in ("week", "retail_week"):
        return d + dt.timedelta(days=7 * n)
    if unit in ("month", "quarter", "year", "fiscal_quarter", "fiscal_year"):
        k = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}[unit]
        return _add_months(d, n * k)
    if unit.startswith("retail"):
        raise NotCovered(f"shift unit {unit}")
    raise NotCovered(f"shift unit {unit}")


def _period_units(unit: str) -> str:
    u = unit.strip().lower().replace(" ", "_")
    if u in ("day", "days"):
        return "day"
    if u in ("week", "weeks"):
        return "week"
    if u in ("month", "months"):
        return "month"
    if u in ("quarter", "quarters"):
        return "quarter"
    if u in ("year", "years"):
        return "year"
    if u in ("fiscal_quarter", "fiscal_quarters"):
        return "fiscal_quarter"
    if u in ("fiscal_year", "fiscal_years"):
        return "fiscal_year"
    if u in ("retail_week", "retail_weeks"):
        return "retail_week"
    if u in ("retail_month", "retail_months", "retail_quarter", "retail_quarters", "retail_year", "retail_years"):
        return u
    raise NotCovered(f"calendar unit {unit}")


def _parse_span(value: Any, as_of: dt.date, cal: _Calendar) -> tuple[dt.date, dt.date] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)) and len(value) == 2:
        a, b = _to_date(value[0]), _to_date(value[1])
        if a is None or b is None:
            raise NotCovered(f"period {value!r}")
        if b < a:
            raise NotCovered(f"period {value!r} ends before it starts")
        return a, b
    if isinstance(value, str):
        s = value.strip()
        m = re.match(r"(?i)^last(?:\s+(\d+))?\s+(.+)$", s)
        if m:
            n = int(m.group(1)) if m.group(1) else 1
            unit = _period_units(m.group(2))
            if n < 1:
                raise NotCovered(f"period {s!r}")
            if unit == "day":
                return as_of - dt.timedelta(days=n - 1), as_of
            return _periods_back(n, unit, as_of, cal)
        m = re.match(r"(?i)^this\s+(.+)$", s)
        if m:
            unit = _period_units(m.group(1))
            return _start_of(unit, as_of, cal), as_of
        raise NotCovered(f"period {s!r}")
    raise NotCovered(f"period {value!r}")


def _periods_back(n: int, unit: str, as_of: dt.date, cal: _Calendar) -> tuple[dt.date, dt.date]:
    end = _end_of(unit, as_of, cal)
    if end > as_of:
        end = _start_of(unit, as_of, cal) - dt.timedelta(days=1)
    start = _start_of(unit, end, cal)
    if unit == "day":
        start = end - dt.timedelta(days=n - 1)
    elif unit == "week" or unit == "retail_week":
        start = start - dt.timedelta(days=7 * (n - 1))
    elif unit in ("month", "quarter", "year", "fiscal_quarter", "fiscal_year"):
        k = {"month": 1, "quarter": 3, "year": 12, "fiscal_quarter": 3, "fiscal_year": 12}[unit]
        start = _add_months(start, -k * (n - 1))
    else:
        raise NotCovered(f"calendar unit {unit}")
    return start, end
