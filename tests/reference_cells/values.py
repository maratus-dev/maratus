"""What is not covered, the values a filter lets through, and dates moved by months."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from decimal import Decimal
from typing import Any


class NotCovered(Exception):
    """The request uses something this evaluator does not cover; the message names it."""


@dataclass(frozen=True, slots=True)
class Allowed:
    one_of: tuple[Any, ...] | None = None
    none_of: tuple[Any, ...] | None = None
    between: tuple[Any, Any] | None = None
    empty: bool | None = None
    every: bool = False
    above: Any = None
    below: Any = None
    prefix: tuple[str, ...] | None = None


def _allowed(spec: Any) -> Allowed:
    if isinstance(spec, Allowed):
        return spec
    if hasattr(spec, "one_of") and hasattr(spec, "every"):          # the engine's Allowed (a model modifier)
        return Allowed(spec.one_of, spec.none_of, spec.between, spec.empty, bool(spec.every), spec.above, spec.below, spec.prefix)
    if isinstance(spec, (list, tuple)):
        return Allowed(one_of=tuple(spec))
    if isinstance(spec, dict):
        return Allowed(
            one_of=tuple(spec["in"]) if "in" in spec else None,
            none_of=tuple(spec["not"]) if "not" in spec else None,
            between=tuple(spec["between"]) if "between" in spec else None,
            empty=spec.get("empty"),
            every=bool(spec.get("every", False)),
            above=spec.get("gt"),
            below=spec.get("lt"),
            prefix=(spec["starts_with"],) if isinstance(spec.get("starts_with"), str) else
            (tuple(spec["starts_with"]) if "starts_with" in spec else None),
        )
    return Allowed(one_of=(spec,))


def _passes(a: Allowed, v: Any) -> bool:
    if a.one_of is not None and (v is None or v not in a.one_of):
        return False
    if a.none_of is not None and v is not None and v in a.none_of:
        return False
    if a.between is not None:
        if v is None:
            return False
        lo, hi = a.between
        if lo is not None and v < lo:
            return False
        if hi is not None and v > hi:
            return False
    if a.above is not None and (v is None or not v > a.above):
        return False
    if a.below is not None and (v is None or not v < a.below):
        return False
    if a.prefix is not None and (not isinstance(v, str) or not any(v.startswith(p) for p in a.prefix)):
        return False
    if a.empty is True and v is not None:
        return False
    return not (a.empty is False and v is None)


def _convert_allowed(a: Allowed, date_dim: bool) -> Allowed:
    if not date_dim:
        return a

    def c(v: Any) -> Any:
        if isinstance(v, str):
            try:
                return dt.date.fromisoformat(v)
            except ValueError:
                return v
        return v
    return Allowed(
        tuple(c(v) for v in a.one_of) if a.one_of is not None else None,
        tuple(c(v) for v in a.none_of) if a.none_of is not None else None,
        (c(a.between[0]), c(a.between[1])) if a.between is not None else None,
        a.empty, a.every, c(a.above), c(a.below), a.prefix,
    )


def _plain(v: Any) -> Any:
    if isinstance(v, Decimal):
        return float(v)
    return v


def _to_date(v: Any) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str):
        try:
            return dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def _days_in_month(y: int, m: int) -> int:
    return ((dt.date(y + (m == 12), m % 12 + 1, 1)) - dt.timedelta(days=1)).day


def _add_months(d: dt.date, months: int) -> dt.date:
    y, m = divmod(d.year * 12 + (d.month - 1) + months, 12)
    m += 1
    return dt.date(y, m, min(d.day, _days_in_month(y, m)))
