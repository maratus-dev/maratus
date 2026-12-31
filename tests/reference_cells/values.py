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
    letters: tuple[tuple[str, tuple[str, ...], bool], ...] = ()       # (word, texts, case as written): starts_with, ends_with, contains; in, not whatever the case


def _letters(spec: dict[str, Any]) -> tuple[tuple[str, tuple[str, ...], bool], ...]:
    cased = spec.get("case_sensitive", True)
    words = ("starts_with", "ends_with", "contains") if cased else ("in", "not", "starts_with", "ends_with", "contains")
    return tuple((w, (spec[w],) if isinstance(spec[w], str) else tuple(spec[w]), cased) for w in words if w in spec)


def _allowed(spec: Any) -> Allowed:
    if isinstance(spec, Allowed):
        return spec
    if hasattr(spec, "one_of") and hasattr(spec, "every"):          # the engine's Allowed (a model modifier)
        return Allowed(spec.one_of, spec.none_of, spec.between, spec.empty, bool(spec.every), spec.above, spec.below, tuple((m.word, m.texts, m.cased) for m in spec.texts))
    if isinstance(spec, (list, tuple)):
        return Allowed(one_of=tuple(spec))
    if isinstance(spec, dict):
        listed = spec.get("case_sensitive", True)
        return Allowed(
            one_of=tuple(spec["in"]) if "in" in spec and listed else None,
            none_of=tuple(spec["not"]) if "not" in spec and listed else None,
            between=tuple(spec["between"]) if "between" in spec else (spec.get("gte"), spec.get("lte")) if "gte" in spec or "lte" in spec else None,
            empty=spec.get("empty"),
            every=bool(spec.get("every", False)),
            above=spec.get("gt"),
            below=spec.get("lt"),
            letters=_letters(spec),
        )
    return Allowed(one_of=(spec,))


def _reads(word: str, v: Any, texts: tuple[str, ...]) -> bool:
    if not isinstance(v, str):
        return word == "not" and v is None
    found = {"in": v in texts, "not": v not in texts, "starts_with": v.startswith(texts), "ends_with": v.endswith(texts), "contains": any(x in v for x in texts)}
    return found[word]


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
    if not all(_reads(word, v if cased or not isinstance(v, str) else v.lower(), texts if cased else tuple(x.lower() for x in texts)) for word, texts, cased in a.letters):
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
        a.empty, a.every, c(a.above), c(a.below), a.letters,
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
