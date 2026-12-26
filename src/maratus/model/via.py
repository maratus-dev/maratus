"""A measure that reads a table of dimensions by another relationship of its fact (`via: {zones: dropoff_zone}`): the same
rows, table and date, the way to that table replaced by the way to one of its roles (DAX's USERELATIONSHIP in a measure,
USING of a metric in Snowflake's semantic views). As a fact read by another of its dates, such a reading is a fact of its
own with its own routes (`Fact.via`), so breakdowns, filters, conditions and values follow the measure's path without
knowing of it. docs/design/relationships.md."""
from __future__ import annotations

import difflib
from collections.abc import Mapping
from dataclasses import replace
from typing import Any

from ..formula import dimensions_of
from .choices import Entities
from .keys import _ident, _mapping
from .objects import Dimension, Entity, Fact, Hop, ModelError, Via
from .tables import _routes

Routes = dict[str, dict[str, tuple[Hop, ...]]]
Pairs = tuple[tuple[str, str], ...]


def pairs_of(name: str, given: Any) -> Pairs:
    """`via` of a measure as (table, the role it is read as) pairs, in the order of the tables' names; () without it."""
    if given is None:
        return ()
    what = f"measure {name}: via"
    out = tuple(sorted((_ident(t, what), _ident(r, f"{what}.{t}")) for t, r in _mapping(given, what).items()))
    if not out:
        raise ModelError(f"{what}: name a table and the role of it whose join the measure reads it by ({{zones: dropoff_zone}})")
    return out


def reading(name: str, facts: Mapping[str, Fact], fact: str, pairs: Pairs) -> str:
    """The name of the fact `fact` as a measure with `via` reads it (`fact` itself without one)."""
    if not pairs:
        return fact
    found = next((f.name for f in facts.values() if f.via == Via(fact, pairs)), None)
    if found is None:       # a measure of a request: the model's own were read by with_via
        raise ModelError(f"measure {name}: via: no measure of the model reads {fact} so; declare one in the model")
    return found


def with_via(measures: Mapping[str, Any], facts: dict[str, Fact], routes: Routes, joins: dict[str, dict[str, str]], tables: dict[str, str | None],
             sources: Mapping[str, str], bridges: set[str], entities: Entities, dimensions: Mapping[str, Dimension]) -> tuple[dict[str, Fact], Routes]:
    """The facts and their routes with one more fact for every `via` the measures say of a fact (and of its other date)."""
    facts, routes, entity = dict(facts), dict(routes), entities.entity
    for name, v in measures.items():
        if not isinstance(v, dict) or v.get("via") is None or not isinstance(v.get("fact"), str) or v.get("agg") is None:
            continue                    # refused, when it is wrong, where the measure is read
        base = facts.get(f"{v['fact']}__{v['date']}" if v.get("date") else v["fact"])
        pairs = pairs_of(name, v["via"])
        if base is None or base.via is not None or any(f.via == Via(base.name, pairs) for f in facts.values()):
            continue
        for table, role in pairs:
            _check(f"measure {name}: via", base, routes[base.name], table, role, tables, sources, bridges, entity)
        own = f"{base.name}__via_{'_'.join(role for _, role in pairs)}"
        if own in facts:                # two tables read as one role, or a fact of that name
            own = f"{base.name}__via_{'_'.join(f'{t}_{r}' for t, r in pairs)}"
        if own in facts:
            raise ModelError(f"measure {name}: via: the fact {own} exists; {base.name} read by this relationship takes that name")
        read = replace(base, name=own, of=base.of or base.name, via=Via(base.name, pairs), dates=())
        try:
            found = _routes(read, joins, tables, entity, dict(pairs), entities.tables)
        except ModelError as e:
            raise ModelError(f"measure {name}: via: {e}") from e
        for table, role in pairs:
            if table not in found:
                raise ModelError(f"measure {name}: via: {base.name} reaches {role} through {table} itself, so {table} cannot be read as {role}")
        for d in dimensions_of(base.latest_end):
            if d in dimensions and found.get(dimensions[d].table) != routes[base.name].get(dimensions[d].table):
                raise ModelError(f"measure {name}: via: the latest_end of fact {base.name} reads {{{d}}} through {dimensions[d].table}: a measure that reads "
                                 "that table by another relationship would end the rows on another day (not built)")
        facts[own], routes[own] = read, found
    return facts, routes


def _check(what: str, fact: Fact, reached: Mapping[str, tuple[Hop, ...]], table: str, role: str, tables: Mapping[str, str | None],
           sources: Mapping[str, str], bridges: set[str], entity: Entity | None) -> None:
    """Refuse a pair that names no other relationship of the fact to the table's rows."""
    def source(t: str) -> str:
        return sources.get(t, t)

    for t in (table, role):
        if t not in tables:
            close = difflib.get_close_matches(t, list(tables), n=1)
            raise ModelError(f"{what}: unknown table {t}" + (f", did you mean {close[0]}?" if close else ""))
    ways = [t for t in reached if t != table and t != fact.table and source(t) == source(table)]
    if table == role or role not in ways:
        why = ("is the table itself" if table == role else f"is another table, not a role of {source(table)}" if source(table) != source(role) else
               f"is not reached by {fact.name}")
        raise ModelError(f"{what}: {table}: {role}: {role} {why}; name a role of {source(table)} that {fact.name} joins "
                         + (f"({', '.join(ways)})" if ways else f"(it joins none: declare one in `tables` and join it in `joins` of {fact.name})"))
    if table == fact.table or (entity is not None and table == entity.table):
        raise ModelError(f"{what}: {table} is the table of {'the rows of ' + fact.name if table == fact.table else 'the entity'}, reached by no choice; "
                         f"its role {role} has its own dimensions, `{role}__<dimension>`")
    if tables[table] != tables[role] or {table, role} & bridges:
        raise ModelError(f"{what}: {table}: {role}: both are joined by one key, one row per value of it ({table} by {tables[table]}, {role} by "
                         f"{tables[role]}{', through a bridge' if {table, role} & bridges else ''})")
