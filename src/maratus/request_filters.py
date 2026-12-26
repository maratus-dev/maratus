"""The raw `filters` of a request taken apart (the filters of one key each, and those that `or` and `and` join: filter_tree.py), and the filters that
are not on a dimension's values: the model's parameters, keys of the axes, parts of a date, lifecycle keys."""
from __future__ import annotations

from typing import Any, Literal

from .allowed import Allowed, _allowed, _value
from .errors import QueryError
from .model import PART_RANGE, DatePart, Model, Parameter
from .request_query import Query

Join = Literal["and", "or"]
JOINS: tuple[Join, ...] = ("and", "or")       # the keys of `filters` that join conditions; any other names what is filtered


def plain_filters(filters: Any) -> dict[str, Any]:
    """The entries of a raw `filters` that are each on one key; none of what is no mapping (parse refuses it)."""
    return {d: v for d, v in filters.items() if d not in JOINS} if isinstance(filters, dict) else {}


def joined_filters(filters: Any) -> dict[str, Any]:
    """The `or` and `and` of a raw `filters`, as they stand."""
    return {k: v for k, v in filters.items() if k in JOINS} if isinstance(filters, dict) else {}


def filter_names(filters: Any) -> list[str]:
    """Every name a raw `filters` cuts by, under `or` and `and` at any depth; a malformed one gives what it can, parse refuses it."""
    if isinstance(filters, list):
        return [d for x in filters for d in filter_names(x)]
    return [d for k, v in filters.items() for d in (filter_names(v) if k in JOINS else [k] if isinstance(k, str) else [])] if isinstance(filters, dict) else []


def _chosen(d: str, spec: Any, p: Parameter) -> Any:
    """The value a request chooses for a parameter: one value (or a list of one), as Looker's parameter takes one; one
    of its `values` when the model lists them, of the default's kind when it has no `of`."""
    v = spec[0] if isinstance(spec, list) and len(spec) == 1 else spec
    if isinstance(v, (list, dict)):
        raise QueryError(f"filters.{d}: a parameter of the model takes one value, not {spec!r}: it chooses, it keeps no rows")
    _value(f"filters.{d}", v)
    if not allowed_value(p, v):
        raise QueryError(f"filters.{d}: {v!r} is not a value of the parameter {d}: "
                         + (f"one of {', '.join(map(repr, p.values))}" if p.values else f"{'a number' if _number_kind(p.default) else 'a text'}"
                            f" as its default {p.default!r}" if not isinstance(p.default, bool) else "true or false"))
    return v


def _number_kind(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def allowed_value(p: Parameter, v: Any) -> bool:
    """Whether a request may choose v for the parameter p: one of its `values` (Looker's `allowed_value`) when it lists
    them; of the default's kind when it reads no dimension's values (`of`); any value of `of` else."""
    if p.values:
        return any(v == x and isinstance(v, bool) == isinstance(x, bool) for x in p.values)
    if p.of is not None:
        return True
    return isinstance(v, bool) == isinstance(p.default, bool) and _number_kind(v) == _number_kind(p.default) and isinstance(v, str) == isinstance(p.default, str)


def chosen(model: Model, q: Query, name: str) -> Any:
    """The value of a parameter for the request: its own, else the model's default."""
    return dict(q.params).get(name, model.parameters[name].default)


MAX_AXIS = 10_000_000          # the largest whole number a filter on an axis key takes (hours of a thousand years)


def _on_axis(d: str, spec: Any) -> Allowed:
    """A filter on a key of an axis (`course_week: {between: [-3, 0]}`): whole numbers, as the key's values are; a list
    is the values kept, as for any filter. No `starts_with` (a number) and no `every` (a row has one place on an axis)."""
    def whole(at: str, v: Any) -> None:
        if isinstance(v, bool) or not isinstance(v, int) or abs(v) > MAX_AXIS:
            raise QueryError(f"{at}: a key of an axis is a whole number of its units (-3: the third week before its date), not {v!r}")
    a = _allowed(d, spec, check=whole)
    if a.prefix is not None or a.every:
        raise QueryError(f"filters.{d}: a key of an axis is a whole number: in, not, between, gt, lt or empty, not "
                         f"{'starts_with' if a.prefix is not None else 'every'}")
    return a


def _on_part(part: DatePart, spec: Any) -> Allowed:
    """A filter on a part of a date (`day_of_week: [6, 7]`): whole numbers of the part's range, as the key's values are
    (1 Monday .. 7 Sunday; 0 .. 23 for the hour): a value outside it is refused, not read as no rows (a Sunday written 0,
    as other tools number it, would keep nothing). No `starts_with` and no `every` (a row has one date)."""
    lo, hi = PART_RANGE[part]
    def whole(at: str, v: Any) -> None:
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            raise QueryError(f"{at}: {part} is a whole number from {lo} to {hi}{PART_WORDS.get(part, '')}, not {v!r}")
    a = _allowed(part, spec, check=whole)
    if a.prefix is not None or a.every:
        raise QueryError(f"filters.{part}: a part of a date is a whole number: in, not, between, gt, lt or empty, not "
                         f"{'starts_with' if a.prefix is not None else 'every'}")
    return a


PART_WORDS = {"day_of_week": " (1 Monday .. 7 Sunday, as ISO 8601)", "month_of_year": " (1 January .. 12 December)"}
LIFECYCLE_VALUES = ("new", "returning", "resurrecting", "dormant")


def _on_lifecycle(d: str, spec: Any) -> Allowed:
    """A filter on a lifecycle key (`lifecycle_month: {in: ["returning", "dormant"]}`): one of the four values of the key,
    as a list, `in`, `not` or `empty`; no `between`, `gt`, `lt`, `starts_with` or `every` (a row has one). A filter that
    lets `dormant` through asks for the rows of the entities dormant in a period (SEMANTICS section 5: they need the
    period's date key next to the lifecycle key in `by`)."""
    def word(at: str, v: Any) -> None:
        if not isinstance(v, str) or v not in LIFECYCLE_VALUES:
            raise QueryError(f"{at}: {d} is one of {', '.join(LIFECYCLE_VALUES)}, not {v!r}")
    a = _allowed(d, spec, check=word)
    if a.ranged or a.prefix is not None or a.every:
        raise QueryError(f"filters.{d}: a lifecycle key is one of {', '.join(LIFECYCLE_VALUES)}: in, not or empty, not "
                         f"{'starts_with' if a.prefix is not None else 'every' if a.every else 'between, gt or lt'}")
    return a
