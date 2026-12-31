"""What the reader makes of a statement of the log: the Query with its joins, grouping keys, measures and conditions."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlglot import exp

from ..model.refs import Grain
from .anchors import Life
from .answer import Calc, Having, Sort
from .exprs import Agg, Bound, Col, as_filter
from .log import Entry

PLACE = "__m"                            # an aggregate's place in a measure's formula: __m0, __m1, ...


@dataclass(frozen=True, slots=True)
class Edge:
    """A join of the query: each row of `many`'s table reaches at most one row of `one`'s (`one` is unique in the data);
    `left`: the query keeps rows of `many` that find none; `bridge`: `one` repeats in its table (a semi-join's table,
    the model's bridge)."""
    many: Col
    one: Col
    left: bool
    bridge: bool = False


@dataclass(frozen=True, slots=True)
class Key:
    """A grouping item of the select list: `expr`, DuckDB SQL over the columns of `table` (unqualified); `column` the
    column when it is one, or the date column of which it is the calendar `grain` (date_trunc('month', d))."""
    position: int
    alias: str | None
    table: str
    expr: str
    column: str | None
    grain: Grain | None


@dataclass(frozen=True, slots=True)
class Out:
    """A measure item of the select list: `formula` is DuckDB SQL over the places __m0, __m1 ... of `aggs`. Not `shown`:
    an aggregate the query reads in HAVING, ORDER BY or a window function only (its position past the select list)."""
    position: int
    alias: str | None
    formula: str
    aggs: tuple[Agg, ...]
    shown: bool = True
    lives: tuple[Life | None, ...] = ()          # the life window of each aggregate (read with `extended`), () for none


@dataclass(frozen=True, slots=True)
class Cond:
    """A condition of WHERE (split at its top AND): `sql`, its columns written table.column (the same condition in two
    queries has the same text); `tree` with resolved columns; a whole-day bound of a date column when it is one;
    `filter`, the request's filters it is (a semi-join's, which no SQL over the model's dimensions writes) when given."""
    sql: str
    tree: exp.Expr = field(compare=False, hash=False)
    columns: tuple[Col, ...]
    bound: Bound | None
    filter: tuple[tuple[Col, Any], ...] = field(default=(), compare=False, hash=False)


@dataclass(frozen=True, slots=True)
class Query:
    entry: Entry
    fact: str
    edges: tuple[Edge, ...]
    keys: tuple[Key, ...]
    outs: tuple[Out, ...]
    conds: tuple[Cond, ...]
    tables: tuple[str, ...]
    calcs: tuple[Calc, ...] = ()                 # select items with window functions (read with `extended`)
    having: tuple[Having, ...] = ()
    sort: tuple[Sort, ...] = ()                  # the select positions ORDER BY sorts by, asc or desc, the first deciding first
    limit: int | None = None
    notes: tuple[str, ...] = ()                  # how the query was read (views written in, ...)

    @property
    def width(self) -> int:
        """The columns of the query's answer."""
        return len(self.keys) + sum(1 for o in self.outs if o.shown) + len(self.calcs)


def filters_of(c: Cond) -> list[tuple[Col, Any]]:
    """The request's filters a condition is: a semi-join's, or one column against literals; [] for none."""
    if c.filter:
        return list(c.filter)
    f = as_filter(c.tree)
    return [f] if f is not None else []
