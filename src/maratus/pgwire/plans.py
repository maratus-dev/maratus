"""How a SELECT is answered: a request to the engine, what is then done to its rows, and a top N asked of the engine itself."""
from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from ..limits import MAX_LIMIT
from .messages import Field, Notice
from .over import Over
from .table import Table


@dataclass(frozen=True, slots=True)
class Order:
    source: str            # the answer's column
    desc: bool
    nulls_first: bool


@dataclass(frozen=True, slots=True)
class Plan:
    """How to answer a SELECT: a request to the engine (or the values of one dimension), then which column of the answer
    each output column is, the order, offset and limit. `request` None: no rows (WHERE false, LIMIT 0)."""
    fields: tuple[Field, ...]
    sources: tuple[str, ...]
    request: dict[str, Any] | None = None
    values_of: str | None = None
    order: tuple[Order, ...] = ()
    offset: int = 0
    limit: int | None = None
    distinct: bool = False
    inner: Plan | None = None              # an outer SELECT over this one: its columns are the inner's fields
    over: Over | None = None               # what the outer SELECT computes from the inner's rows, when it does more than pick columns
    parts: tuple[Plan, ...] = ()           # one row put together from the one row of each (MIN(day), COUNT(DISTINCT country))
    top: dict[str, Any] | None = None      # the request that gives the first rows of the order alone
    exact: bool = False                    # its rows are those SQL gives (GROUP BY, an aggregate, DISTINCT), not a view of the table
    bare: frozenset[str] = frozenset()     # its columns that are measures named without an aggregate
    counts: frozenset[str] = frozenset()   # its columns of distinct counts
    notices: tuple[Notice, ...] = ()


def with_top(p: Plan, table: Table) -> Plan:
    """The first rows of an order that a measure leads, asked of the engine (`sort` and `limit`): the database sorts, and only these rows come. The
    engine puts empty values last whatever the direction, PostgreSQL first when descending: a flag of the empty ones leads that measure then."""
    if p.limit is None or p.distinct or p.request is None:
        return p
    return replace(p, top=_first(p.request, p.order, p.offset + p.limit, table))


def through(p: Plan, inner: Plan, table: Table) -> Plan:
    """The same for an outer SELECT that only picks, orders and cuts the rows of an inner request (Power BI's top N)."""
    if p.limit is None or p.distinct or inner.request is None or inner.limit is not None or inner.offset or inner.distinct:
        return p
    source = {f.name: s for f, s in reversed(list(zip(inner.fields, inner.sources)))}
    order = tuple(replace(o, source=source[o.source]) for o in p.order)
    return replace(p, inner=replace(inner, top=_first(inner.request, order, p.offset + p.limit, table)))


def _first(request: dict[str, Any], order: tuple[Order, ...], n: int, table: Table) -> dict[str, Any] | None:
    keys = request.get("by", [])
    if not order or not keys or not 0 < n <= MAX_LIMIT or order[0].source in keys:
        return None
    formulas: dict[str, str] = dict(request.get("formulas", {}))
    sort: list[list[str]] = []
    flags: list[str] = []
    for o in order:
        if o.source in [s for s, _ in sort]:
            continue
        if o.nulls_first:
            c = table.column(o.source)
            if o.source in keys:
                return None
            if c is None or c.family not in ("count", "count_distinct"):         # a count is never empty
                flag, x = f"pgwire_empty_{len(flags) + 1}", formulas.get(o.source, o.source)
                formulas[flag] = f"CASE WHEN ({x}) = ({x}) THEN 0 ELSE 1 END"
                flags.append(flag)
                sort.append([flag, "desc"])
        sort.append([o.source, "desc" if o.desc else "asc"])
    out = request | {"measures": [*request["measures"], *flags], "sort": sort, "limit": n}
    return out | {"formulas": formulas} if formulas else out


__all__ = ["Order", "Plan", "through", "with_top"]
