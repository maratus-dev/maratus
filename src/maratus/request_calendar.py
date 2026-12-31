"""Filters of a request on a calendar key of the rows' date (`month: ["2026-01", "2026-03"]`; SEMANTICS section 5): each
value read as the first day of its period, so that the filter is one on the key's value."""
from __future__ import annotations

import datetime as dt
import re
from typing import Any

from .allowed import ISO_DAY, Allowed, _allowed
from .dates import _periods, _start
from .errors import QueryError
from .key_labels import period_labels
from .model import UNIT_OF, Calendar, Unit
from .request_periods import RELATIVE, relative_span

SHORT: dict[Unit, tuple[str, re.Pattern[str]]] = {     # the short form of a period: how it is written, and read
    "month": ("2026-03", re.compile(r"(\d{4})-(\d{2})")),
    "quarter": ("2026-Q1", re.compile(r"(\d{4})-[Qq]([1-4])")),
    "year": ("2026", re.compile(r"(\d{4})")),
}


def on_period(d: str, unit: Unit, spec: Any, as_of: dt.date, cal: Calendar) -> Allowed:
    """What a filter on the calendar key `d` allows of the first day of a row's period: a list, `in`, `not`, `between`,
    `gt`, `gte`, `lt`, `lte` and `empty`; no part of a text and no `every` (a row has one date)."""
    shaped = dict(spec) if isinstance(spec, dict) else {"in": spec}
    for key in ("in", "not"):
        if key in shaped:
            vs = shaped[key] if isinstance(shaped[key], list) else [shaped[key]]
            shaped[key] = [day for v in vs for day in _days_of(d, unit, v, as_of, cal, several=True)]

    def one(v: Any) -> Any:
        return v if v is None or isinstance(v, (list, dict)) else _days_of(d, unit, v, as_of, cal, several=False)[0]
    if isinstance(b := shaped.get("between"), list):
        shaped["between"] = [one(v) for v in b]
    for key in ("gt", "gte", "lt", "lte"):
        if key in shaped:
            shaped[key] = one(shaped[key])
    a = _allowed(d, shaped)
    if odd := a.of_text:
        raise QueryError(f"filters.{d}: a period of a date: in, not, between, gt, gte, lt, lte or empty, not {odd}")
    return a


def _days_of(d: str, unit: Unit, v: Any, as_of: dt.date, cal: Calendar, several: bool) -> list[Any]:
    """The first days of the periods a value names: one, or the periods of a relative value ('last 3 months'), which only
    `in`, `not` and a plain list take (`several`)."""
    if v is None or v == "":
        return [v]                  # refused by _allowed, as any empty value
    short, named = SHORT.get(unit), period_labels(unit, cal)
    forms = f"its first day (YYYY-MM-DD){f', {short[0]}' if short else f', its label ({named.label(_start(unit, as_of, cal))})' if named else ''} or a period counted back from as_of ('this {unit}', 'last 3 {unit}s')"
    refused = QueryError(f"filters.{d}: a {d} is written as {forms.replace('_', ' ')}, not {v!r}")
    if unit == "year" and isinstance(v, int) and not isinstance(v, bool):
        v = str(v)
    day: dt.date | None = None
    if isinstance(v, dt.date) and not isinstance(v, dt.datetime):
        day = v
    elif isinstance(v, str):
        try:
            if ISO_DAY.fullmatch(v):
                day = dt.date.fromisoformat(v)
            elif named is not None and (first := named.first_day(v)) is not None:
                day = first
            elif short and (m := short[1].fullmatch(v)):
                month = int(m[2]) if unit == "month" else 3 * int(m[2]) - 2 if unit == "quarter" else 1
                day = dt.date(int(m[1]), month, 1)
        except ValueError:
            raise refused from None
        if day is None and (words := RELATIVE.fullmatch(v)) and UNIT_OF.get(words[4].lower().replace(" ", "_")) == unit:
            if not several:
                raise QueryError(f"filters.{d}: {v!r} counts periods back from as_of: give it in a list, `in` or `not`, not as a bound")
            try:
                return list(_periods(unit, relative_span(v, as_of, cal), cal))
            except ValueError:
                raise refused from None
    if day is None:
        raise refused
    if (first := _start(unit, day, cal)) != day:
        raise QueryError(f"filters.{d}: {v} is inside a {d.replace('_', ' ')}, not one: write its first day, {first}; `period` cuts by days")
    return [day]
