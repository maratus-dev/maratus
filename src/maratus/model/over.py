"""A dimension over dimensions (`segment: {expr: "CASE WHEN {frequency} >= 10 THEN 'frequent' ELSE 'other' END"}`): no
table of its own, its value computed on each row of a fact from the values the dimensions it reads have there
(docs/design/dimension-over-dimensions.md)."""
from __future__ import annotations

from typing import Any

from ..formula import AS_OF, FormulaError, columns_in, dimensions_of, fill, qualify
from .objects import Dimension, ModelError


def _over_dimension(name: str, v: dict[str, Any]) -> Dimension:
    """`{expr: "... {d} ..."}` without `table`: the dimensions read, checked once every dimension is known (_check_over)."""
    expr = str(v.get("expr", ""))
    try:
        bare = columns_in(fill(expr, lambda _: "NULL"))
        qualify(fill(expr, lambda d: f'"__d_{d}"'), "__x")       # refuse an expression that is not valid SQL now
    except FormulaError as e:
        raise ModelError(f"dimension {name}: {e}") from e
    if bare:
        raise ModelError(f"dimension {name}: expr reads the column {bare[0]}: a dimension over dimensions reads {{dimensions}} only (and "
                         "{as_of}); a column of a table is a dimension of that table first")
    return Dimension(name, "", expr, str(v.get("description", "")), over=tuple(d for d in dimensions_of(expr) if d != AS_OF), caveat=str(v.get("caveat") or ""))


def _check_over(dimensions: dict[str, Dimension]) -> None:
    """What a dimension over dimensions may read: a dimension of a table (through the fact's joins), a dimension from a
    measure, a first or last value, a dimension of facts, another dimension over dimensions, and {as_of}; not a
    dimension of a state (read at a row's time, and at its end), nor itself through others (a circle)."""
    for name, dim in dimensions.items():
        for d in dim.over:
            x = dimensions.get(d)
            if x is None:
                raise ModelError(f"dimension {name}: expr reads {{{d}}}, which is no dimension of the model")
            if x.state:
                raise ModelError(f"dimension {name}: expr reads {{{d}}}, a dimension of a state (the row in force at a row's time); a "
                                 "dimension over a state is not built: read the state in a modifier's `where`")
            if x.pick:
                raise ModelError(f"dimension {name}: expr reads {{{d}}}, a state per a parameter; not built over dimensions")

    def visit(d: str, path: tuple[str, ...]) -> None:
        if d in path:
            circle = path[path.index(d):] + (d,)
            raise ModelError(f"dimension {circle[0]}: reads itself through {' -> '.join(circle)}: a dimension over dimensions "
                             "reads others, never itself")
        for x in dimensions[d].over:
            visit(x, (*path, d))
    for name, dim in dimensions.items():
        if dim.over:
            visit(name, ())


def inputs(dimensions: dict[str, Dimension], names: list[str]) -> list[str]:
    """The dimensions that the named ones read through dimensions over dimensions, at every depth, in order, without
    those over dimensions themselves (they have no table, no lookup: their inputs do)."""
    out: list[str] = []

    def add(d: str) -> None:
        x = dimensions[d]
        for y in x.over:
            add(y)
        if not x.over and d not in out:
            out.append(d)
    for d in names:
        if dimensions[d].over:
            add(d)
    return out


def with_as_of(dimensions: dict[str, Dimension], d: str) -> bool:
    """Does the dimension's value change with as_of: a dimension from a measure, a first or last value, or one over
    dimensions that reads one of those or {as_of}? A rollup holds such a value as of the day it is built."""
    x = dimensions[d]
    return bool(x.measure or x.take or (x.over and (AS_OF in dimensions_of(x.expr) or any(with_as_of(dimensions, y) for y in x.over))))
