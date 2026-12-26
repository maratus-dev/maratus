"""A parameter among the keys of `by`: a row per value it lists (Cube's `switch` dimension; docs/design/parameters.md). The answer is that of
`filters: {P: v}` for each value v, stacked: read here from the request, compiled in per_value.py."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from itertools import product
from math import prod
from typing import Any

from .errors import Conflict, QueryError
from .limits import MAX_BRANCHES
from .model import Model
from .request_filters import _chosen
from .request_query import Query

Over = tuple[tuple[str, tuple[Any, ...]], ...]


def over_values(model: Model, by: Sequence[str], filters: Mapping[str, Any]) -> Over:
    """The parameters of `by` that list their `values`, each with the values of the answer: all of them, or those its filter names."""
    over = tuple((p, _kept(p, filters[p], model) if p in filters else model.parameters[p].values)
                 for p in by if p in model.parameters and model.parameters[p].values)
    if (n := prod(len(values) for _, values in over)) > MAX_BRANCHES:
        raise QueryError(f"by: {' x '.join(p for p, _ in over)}: at most {MAX_BRANCHES} values in one answer (each is an answer of its own, stacked), not {n}: "
                         f"name fewer in filters (filters: {{{over[0][0]}: [{over[0][1][0]!r}, ...]}})")
    return over


def _kept(name: str, spec: Any, model: Model) -> tuple[Any, ...]:
    """The values a filter on a parameter of `by` keeps: one, or a list, each one of the parameter's `values`."""
    given = spec if isinstance(spec, list) else [spec]
    if not given or isinstance(spec, dict):
        raise QueryError(f"filters.{name}: {name} is a key of `by`: its filter names the values to show, one or a list of them, not {spec!r}")
    return tuple(dict.fromkeys(_chosen(name, v, model.parameters[name]) for v in given))


def refuse_with_values(over: Over, body: Mapping[str, Any]) -> None:
    """What a request with a row per value of a parameter does not take: anything that adds the values up or cuts the rows of all of them as one."""
    p = over[0][0]
    if clash := [n for n, _ in over if n in (body.get("measures") or ())]:
        raise QueryError(f"by: the parameter {clash[0]} has the name of a requested measure")
    for key in ("totals", "subtotals"):
        if body.get(key):
            raise Conflict(f"{key}, by: {p} is a parameter: each of its values counts the same rows another way, so no total adds them up; "
                           f"ask {key} with one value in filters (filters: {{{p}: {over[0][1][0]!r}}}), or leave `{key}` out")
    for key, why in (("chart", "a line's points are chosen over one answer"), ("candidates", "the largest groups are chosen for one answer"),
                     ("others", "the groups it keeps are chosen for one answer"),
                     ("experiment", "an experiment answers a row per variant")):
        if body.get(key) not in (None, False):
            raise Conflict(f"{key}, by: {p} is a parameter, a row per value; {why}: choose one value in filters (filters: {{{p}: {over[0][1][0]!r}}})")


def one_value(q: Query) -> list[tuple[tuple[Any, ...], Query]]:
    """The request of each value (of several parameters, of each combination) without the parameters in `by`: (its values, the request). Its rows
    are neither sorted nor cut: that is of the whole answer. A request without a parameter in `by` is itself."""
    if not q.over:
        return [((), q)]
    names = [p for p, _ in q.over]
    one = replace(q, by=tuple(k for k in q.by if k not in names), over=(), sort=None, limit=None)
    return [(values, replace(one, params=(*q.params, *zip(names, values, strict=True)))) for values in product(*(v for _, v in q.over))]
