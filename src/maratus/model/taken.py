"""A dimension of the first or the last value per entity (`take: first`): a column of the entity's earliest (latest) row
of a fact, read up to as_of (docs/design/first-last-value.md)."""
from __future__ import annotations

from typing import Any

from ..formula import FormulaError, dimensions_of, qualify
from .fits import row_condition
from .keys import _counted, _ident
from .neighbours import ties_of
from .objects import Dimension, Entity, Fact, Hop, ModelError
from .tables import _own_table
from .undated import no_day


def _taken_dimension(name: str, v: dict[str, Any], facts: dict[str, Fact], tables: dict[str, str | None],
                     routes: dict[str, dict[str, tuple[Hop, ...]]], bridges: set[str], entity: Entity | None) -> Dimension:
    """`{fact: titles, expr: title, take: first}`: the value of `expr` on the entity's earliest row of the fact (its date,
    then its `time`, then `ties` (the fact's when it has none of its own), then the smallest value; `last`: the latest row, the largest value), a row without a
    value skipped; with `table`, on the row of that table the fact's row reaches (the category of the first product)."""
    what = f"dimension {name}"
    if entity is None:
        raise ModelError(f"{what}: a first or last value is a value per entity, and the model has no `entity`")
    take = v.get("take")
    if take not in ("first", "last"):
        raise ModelError(f"{what}: take is first (the value of the entity's earliest row of the fact) or last (of its latest), got {take!r}")
    fact = facts.get(v.get("fact", ""))
    if fact is None or not fact.entity:
        raise ModelError(f"{what}: fact must be a fact with the entity (its rows are the entity's, in time), got {v.get('fact')!r}")
    if not fact.date:
        raise no_day(what, fact.name, "the first row is the earliest")
    table = fact.table if v.get("table") is None else _ident(v["table"], f"{what}: table")
    if table not in tables:
        raise ModelError(f"{what}: unknown table {table}")
    route = routes[fact.name].get(table)
    if route is None:
        raise ModelError(f"{what}: {fact.name} does not reach {table} through its joins")
    if any(h.to in bridges for h in route):
        raise ModelError(f"{what}: {fact.name} reaches {table} through the bridge {next(h.to for h in route if h.to in bridges)}: "
                         "the first row has several values there, not one")
    expr = str(v.get("expr", name))
    if read := dimensions_of(expr):
        raise ModelError(f"{what}: expr reads {{{read[0]}}}: it reads columns of {table} only")
    try:
        qualify(expr, table)
    except FormulaError as e:
        raise ModelError(f"{what}: {e}") from e
    _own_table(expr, table, what, "put the column on the fact's table upstream, or name its table in `table`")
    where = v.get("where")
    return Dimension(name, table, expr, str(v.get("description", "")), take=take, take_fact=fact.name,
                     take_where=None if where is None else str(where), caveat=str(v.get("caveat") or ""), ties=ties_of(v.get("ties"), fact.table, fact.name, what),
                     period=_counted(v.get("period", "as_of"), name))


def check_taken_where(dimensions: dict[str, Dimension], facts: dict[str, Fact], routes: dict[str, dict[str, tuple[Hop, ...]]],
                      bridges: set[str]) -> None:
    """Every `where` of a first or last value is checked as a measure's `where` is (valid SQL over the fact's columns and
    {dimension} placeholders of dimensions of tables it joins, not a computed dimension or one behind a bridge), and the
    dimensions it reads are joined to the fact's rows on the way."""
    for name, dim in dimensions.items():
        if not dim.take or dim.take_where is None:
            continue
        what = f"dimension {name}: where"
        fact = facts[dim.take_fact]
        row_condition(dim.take_where, fact, dimensions, routes, bridges, what, "a first or last value")
