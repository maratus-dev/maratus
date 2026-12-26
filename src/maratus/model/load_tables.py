"""Loading `tables` (keys, bridges, roles, hierarchies, joins) and `entity`."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from .choices import Entities
from .groups import groups_of
from .hierarchies import check_hierarchies, hierarchy_of
from .keys import MODEL_KEYS, _axes, _ident, _mapping, _steps
from .missing import missing_codes
from .objects import NODE, Code, Entity, Groups, Hierarchy, ModelError, Orphans, TableQuery, TableUnion
from .queries import query_of
from .samples import hash_column
from .tables import _anchors, _bridge, _joins, _orphans
from .unions import instants, union_of
from .zones import zoned_columns

TableSections = tuple[dict[str, str | None], dict[str, str], set[str], dict[str, str], dict[str, frozenset[str]], dict[str, Hierarchy],
                      dict[str, Orphans], dict[str, dict[str, str]], dict[str, Groups],
                      dict[str, dict[str, tuple[Code, ...]]], dict[str, TableUnion], dict[str, TableQuery]]


def _tables(raw: dict[str, Any]) -> TableSections:
    """`tables`: the tables' keys, the roles, the bridges and their weights, the columns of instants, the hierarchies, what
    orphan rows are, each table's joins, the tables made of the groups of a fact's rows, the unions of tables and the tables
    given by SQL."""
    tables: dict[str, str | None] = {}
    sources: dict[str, str] = {}               # a role of a table: the same rows joined by another key (acq_campaigns)
    bridges: set[str] = set()                  # several rows per key: a product's categories, a customer's segments
    bridge_weights: dict[str, str] = {}        # weighted bridges: table -> the column of each row's share
    raw_joins: dict[str, Any] = {}
    zoned: dict[str, frozenset[str]] = {}      # columns that hold instants (TIMESTAMP WITH TIME ZONE), read as local times
    hierarchies: dict[str, Hierarchy] = {}     # roles that are every node above a row's node, bridges by their NODE
    orphans: dict[str, Orphans] = {}           # what rows pointing to no row of a table are (contracts)
    groups: dict[str, Groups] = {}             # tables made of the groups of a fact's rows, keyed by what they are grouped by
    missing: dict[str, dict[str, tuple[Code, ...]]] = {}     # columns with codes of missing answers, read as empty
    unions: dict[str, TableUnion] = {}         # tables that hold the rows of several others
    queries: dict[str, TableQuery] = {}        # tables given by a SELECT over others
    for t, v in _mapping(raw.get("tables"), "tables").items():
        v = _mapping(v, f"table {t}", MODEL_KEYS["table"])
        if (said := _orphans(t, v)) is not None:
            orphans[_ident(t, "table")] = said
        if v.get("zoned") is not None:
            zoned[_ident(t, "table")] = zoned_columns(t, v["zoned"])
        if v.get("missing") is not None:
            missing[t] = missing_codes(t, v)
        if v.get("key") is not None and v.get("bridge") is not None:
            raise ModelError(f"table {t}: `key` (one row per value) or `bridge` (several rows per value), not both")
        tables[_ident(t, "table")] = None if v.get("key") is None else _ident(v["key"], f"table {t}: key")
        if v.get("groups") is not None:
            groups[t] = groups_of(t, v)
            tables[t] = groups[t].per[0] if len(groups[t].per) == 1 else None
        if v.get("union") is not None:
            unions[t] = union_of(t, v)
        if v.get("sql") is not None:
            queries[t] = query_of(t, v)
        if v.get("bridge") is not None:
            column, weight = _bridge(t, v["bridge"])
            tables[t] = column
            bridges.add(t)
            if weight is not None:
                bridge_weights[t] = weight
        if v.get("hierarchy") is not None:
            hierarchies[t] = hierarchy_of(t, v)
            tables[t] = NODE
            bridges.add(t)
        if v.get("table") is not None and (src := _ident(v["table"], f"table {t}: table")) != t:
            sources[t] = src
        if v.get("joins") is not None:
            raw_joins[t] = v["joins"]
    for u in unions.values():
        for p in u.parts:
            tables.setdefault(p.table, None)
    zoned |= instants(unions, sources, zoned)
    for t, src in sources.items():
        if src in sources:
            raise ModelError(f"table {t}: a role of {src}, which is itself a role; name the physical table")
        if tables[t] is None:
            raise ModelError(f"table {t}: a role needs `key`, it exists only to be joined")
    check_hierarchies(hierarchies, sources, tables)
    table_joins = {t: _joins(v, tables, f"table {t}") for t, v in raw_joins.items()}
    return tables, sources, bridges, bridge_weights, zoned, hierarchies, orphans, table_joins, groups, missing, unions, queries


def _entities(raw: dict[str, Any], tables: dict[str, str | None], bridges: set[str], table_joins: dict[str, dict[str, str]], chosen: str | None) -> Entities:
    """`entity` and `entities`, and the one the model is built for (`chosen`; `entity` when None); each one's table has its key
    and joins written into `tables` and `table_joins`."""
    others = _mapping(raw.get("entities"), "entities")
    for n, v in others.items():              # their keys first: one entity's table may join another's
        v = _mapping(v, f"entities: {_ident(n, 'entities')}", MODEL_KEYS["entity"])
        table, key = _ident(v.get("table"), f"entities: {n}: table"), _ident(v.get("key"), f"entities: {n}: key")
        if tables.setdefault(table, key) is None:
            tables[table] = key
        if tables[table] != key:
            raise ModelError(f"entities: {n}: key {key} is not the key of {table} in `tables` ({tables[table]})")
    main = _entity(raw, tables, bridges, table_joins)
    if main is None:
        if others:
            raise ModelError("entities: the entities beside `entity`, the one a request that names none counts: write that one in `entity`")
        return Entities({})
    every = {main.name: main}
    for n, v in others.items():
        if n in every or v["table"] in {x.table for x in every.values()}:
            raise ModelError(f"entities: {n}: " + (f"the name of `entity` is that of its table, {n}; give this one another" if n == main.name
                             else f"its table {v['table']} is another entity's; one table holds one entity"))
        try:
            e = _entity({"entity": v}, tables, bridges, table_joins)
        except ModelError as err:
            raise ModelError(f"entities: {n}: {str(err).removeprefix('entity: ')}") from err
        assert e is not None
        every[n] = replace(e, name=n)
    return Entities(every, main.name, chosen or main.name)


def _entity(raw: dict[str, Any], tables: dict[str, str | None], bridges: set[str], table_joins: dict[str, dict[str, str]]) -> Entity | None:
    """`entity`, None without one; its table's key and joins are written into `tables` and `table_joins`."""
    entity = None
    if raw.get("entity") is not None:
        e = _mapping(raw["entity"], "entity", MODEL_KEYS["entity"])
        anchors = _anchors(e)
        anchor = None if e.get("anchor") is None else _ident(e["anchor"], "entity: anchor")      # None: no life (lives.py)
        if anchor is None and (said := next((k for k in ("anchors", "steps") if e.get(k)), None)):
            raise ModelError(f"entity: {said} without `anchor`: " + ("name the one a request that chooses none counts from (`anchor: signup`)"
                             if said == "anchors" else "steps of life count from the day a life starts; write a date column of the entity's table (`anchor: signup_date`)"))
        entity = Entity(_ident(e.get("table"), "entity: table"), _ident(e.get("key"), "entity: key"), anchors.get(anchor, anchor) if anchor else None,
                        _joins(e.get("joins"), tables, "entity"), anchors, _steps(e.get("steps")), _axes(e.get("axes"), anchors),
                        None if e.get("present") is None else _ident(e["present"], "entity: present"), hash_column(e))
        entity = replace(entity, name=entity.table)
        if tables.get(entity.table) is None:      # an entry without a key (only `zoned`): the entity's key
            tables[entity.table] = entity.key
        if entity.table in table_joins:
            raise ModelError(f"table {entity.table}: the entity's table joins other tables in `entity.joins`, not in `tables`")
        if entity.table in bridges:
            raise ModelError(f"table {entity.table}: the entity's table has one row per entity, it is no bridge")
        table_joins[entity.table] = dict(entity.joins)
    return entity
