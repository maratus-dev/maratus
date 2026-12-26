"""The SQL of a table the engine derives: a fact of changes (model/changes.py), one row per key and moment where the
values seen on another fact's rows change; a hierarchy (hierarchy.py), a table of groups (derived_groups.py), a union (derived_union.py), a table
given by SQL (model/queries.py), the sessions of a fact's rows beside its columns (derived_sessions.py), the values of the tables they join (joined_sql.py). It stands in FROM wherever the model's table is read (the builder, `check`,
controls, contracts), as a subquery over the source fact's table, read as that table is read (a file, a snapshot).

Every piece is standard SQL that each of the seven databases takes: ROW_NUMBER with ORDER BY, the value of the row
before as the maximum over a one-row frame (NULL where there is none, on every database, where ClickHouse's lag gives a
default), the dialect's `same_t` for two values equal or both empty, a CASE that sorts empty values last."""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar

from .derived_groups import groups_sql, made_groups, read_whole
from .derived_sessions import made, sessions_sql
from .derived_union import union_sql
from .dialect import DuckDB
from .errors import Conflict
from .formula import fill_tables, qualify
from .hierarchy import closure_sql
from .joined_sql import has_joined, joined_rows_sql
from .model import CHANGED_AT, Experiment, Fact, Groups, Hop, Model
from .model.experiments import names
from .model.facts import written_at
from .model.own_columns import has_own_columns, own_columns_sql
from .model.sources import relation as physical_relation
from .one_row import one_of_each
from .row_order import ties_t
from .row_zones_sql import has_zones, zoned_rows_sql
from .sqltree import duckdb_text

_AS_IS: ContextVar[frozenset[str]] = ContextVar("_AS_IS", default=frozenset())     # tables read as they are inside their own cut
_BARE: ContextVar[frozenset[str]] = ContextVar("_BARE", default=frozenset())       # tables read without the columns the engine adds to their rows

_UNJOINED: ContextVar[frozenset[str]] = ContextVar("_UNJOINED", default=frozenset())   # ... or without those they have through joins alone


@contextmanager
def bare(table: str) -> Iterator[None]:
    """Within it the table is read without the columns the engine adds to its rows: sessions, values of the tables they join, the moments of columns on clocks of their own."""
    token = _BARE.set(_BARE.get() | {table})
    try:
        yield
    finally:
        _BARE.reset(token)


def standing(model: Model, table: str, tables: Mapping[str, str] | None, d: DuckDB, at: Callable[[str], str] = str) -> str:
    """What stands in FROM for a model table outside a statement's builder: a table the engine derives, else that of the
    database (`tables`, `source`), `at` a snapshot of it."""
    def rel(x: str) -> str:
        return standing(model, x, tables, d, at)
    derived = relation(model, table, rel, d, tables) if model.is_derived(table) or model.inputs(table) is not None or model.adds_to(table) else None
    return at(physical_relation(model, table, tables)) if derived is None else derived


def relation(model: Model, table: str, rel: Callable[[str], str], d: DuckDB, tables: Mapping[str, str] | None = None) -> str | None:
    """What stands in FROM for `table` when the engine derives it, None for a table of the database. `rel` reads the
    source fact's table. A union or a table given by SQL some of whose rows alone are read (a contract's, those
    known by a moment) is in `tables`."""
    if model.trial is not None and (out := trial_relation(model, model.trial, table, rel, d)) is not None:
        return out
    if model.adds_to(table) and table not in _BARE.get():      # of every row, whatever a request or an experiment cuts
        joined, zones, sessions = () if table in _UNJOINED.get() else model.joined.get(table, ()), model.zones_in(table), model.sessions_in(table)
        with bare(table):
            rows = rel(table)
        if (own := model.columns_of(table)) and not has_own_columns(rows, table, own):
            rows = own_columns_sql(table, rows, own)
        if joined and not has_joined(rows, table, joined):
            token = _AS_IS.set(_AS_IS.get() | {h.to for x in joined for h in x.hops})      # what an experiment cuts of a table is not cut from the rows that join it
            try:
                rows = joined_rows_sql(table, rows, joined, lambda h: _on_the_way(model, h, rel))
            finally:
                _AS_IS.reset(token)
        if not has_zones(rows, zones):                 # below the sessions, made by the moments of the rows
            rows = zoned_rows_sql(model.source(table), rows, zones, lambda h: one_of_each(model, h, rel))
        return rows if made(rows, sessions) else f"({sessions_sql(model, rows, sessions, d)})"
    if (h := model.hierarchies.get(table)) is not None:
        return closure_sql(h, rel, d)
    if (g := model.grouped(table)) is not None:
        def write(g: Groups) -> str:
            token = _AS_IS.set(_AS_IS.get() | {model.facts[g.of].table})      # its source whole: what an experiment cuts of a fact is its measures'
            try:
                return f"({groups_sql(model, g, rel, d)})"
            finally:
                _AS_IS.reset(token)
        return made_groups(g, write)
    if (inputs := model.inputs(table)) is not None:
        if tables and (table in tables or model.source(table) in tables):
            return None
        token = _AS_IS.set(_AS_IS.get() | set(inputs))     # an experiment cuts the table's rows, not those of what it is made from
        try:
            if (q := model.queried(table)) is not None:
                read_whole(model.behind(table))
            return f"({fill_tables(q.sql, rel) if q is not None else union_sql(model.unions[model.source(table)], rel)})"
        finally:
            _AS_IS.reset(token)
    f = model.derived(table)
    if f is None or f.changes is None:
        return None
    return f"({changes_sql(f, model.facts[f.changes.of], rel(model.facts[f.changes.of].table), d)})"


def _on_the_way(model: Model, h: Hop, rel: Callable[[str], str]) -> str:
    """The table a row's column through joins is read by, one row per key: without the columns its own rows have through joins, which nothing there reads."""
    if h.to in model.repeats or h.to in model.rewritten or model.sessions_in(h.to):         # its rows name every column, a session may be made by one
        return one_of_each(model, h, rel)
    token = _UNJOINED.set(_UNJOINED.get() | {h.to})
    try:
        return one_of_each(model, h, rel)
    finally:
        _UNJOINED.reset(token)


def changes_sql(f: Fact, src: Fact, source: str, d: DuckDB) -> str:
    """The rows of the fact of changes `f` read from `source`, the table of the fact `src`: per key, its rows that pass
    `where`, have a key and a time, one per moment (`ties`), kept where the values differ from the key's row before."""
    ch = f.changes
    assert ch is not None
    t, key = src.table, ch.key
    moment = src.instant(t, src.clock) if src.own_zone(src.clock) is None and src.utc(t, src.clock) is not None else src.moment(t)          # an instant stays one: the day and the hour are read where the table is
    names = [n for n, _ in ch.values]
    direction = "ASC" if ch.pick == "min" else "DESC"
    tie = ", ".join(f"CASE WHEN ({qualify(sql, t)}) IS NULL THEN 1 ELSE 0 END, ({qualify(sql, t)}) {direction}" for _, sql in ch.values)
    if ch.pick is None:         # the last in the order the source states, then the greatest values
        tie = ", ".join([*(duckdb_text(o) for o in ties_t(src, t, last=True)), tie])
    conds = carrying(f, src)
    if ch.pick == "avg":        # the mean of the moment's values, rounded: equal means compare equal on every database
        (n, sql), = ch.values
        seen = (f"SELECT {t}.{key} AS {key}, {moment} AS {CHANGED_AT}, round(avg(CAST(({qualify(sql, t)}) AS DOUBLE)), 9) AS {n}, 1 AS __r "
                f"FROM {source} AS {t} WHERE {' AND '.join(conds)} GROUP BY {t}.{key}, {moment}")
    else:
        seen = (f"SELECT {t}.{key} AS {key}, {moment} AS {CHANGED_AT}, {', '.join(f'({qualify(sql, t)}) AS {n}' for n, sql in ch.values)}, "
                f"row_number() OVER (PARTITION BY {t}.{key}, {moment} ORDER BY {tie}) AS __r "
                f"FROM {source} AS {t} WHERE {' AND '.join(conds)}")
    order = f"PARTITION BY __t.{key} ORDER BY __t.{CHANGED_AT}"
    before = ", ".join(f"max(__t.{n}) OVER ({order} ROWS BETWEEN 1 PRECEDING AND 1 PRECEDING) AS __b_{n}" for n in names)
    ordered = f"SELECT __t.*, {before}, row_number() OVER ({order}) AS __n FROM ({seen}) __t WHERE __t.__r = 1"
    same = " AND ".join(duckdb_text(d.same_t(f"__c.{n}", f"__c.__b_{n}")) for n in names)
    return f"SELECT __c.{key}, __c.{CHANGED_AT}, {', '.join(f'__c.{n}' for n in names)} FROM ({ordered}) __c WHERE __c.__n = 1 OR NOT ({same})"


def carrying(f: Fact, src: Fact) -> list[str]:
    """The conditions of the rows of `src` the fact of changes `f` is derived from: they pass `where` and have a key and a
    time. The first of each key's starts a row, so the first of their moments is the first day of the fact's data."""
    ch = f.changes
    assert ch is not None
    t = src.table
    return [f"{t}.{ch.key} IS NOT NULL", f"{src.moment(t)} IS NOT NULL", *([f"({qualify(ch.where, t)})"] if ch.where else [])]


def trial_relation(model: Model, x: Experiment, table: str, rel: Callable[[str], str], d: DuckDB) -> str | None:
    """In the model of an experiment's request (model/experiments.py): its table of units, and the entity's rows with each
    one's variant and first exposure; None for another table."""
    n = names(x.name)
    ent = model.entity
    assert ent is not None
    if table == n["table"]:
        return f"({units_sql(x, rel(x.table), rel(n['raw']), ent.key, d)})"
    if table == ent.table and table in _AS_IS.get():        # read for another table's rows, maybe the exposures': as it is
        return rel(n["raw"])
    if table == ent.table:
        units = units_sql(x, rel(x.table), rel(n["raw"]), ent.key, d)
        return (f"(SELECT __e.*, __x.variant AS {n['variant']}, __x.exposed AS {n['at']} FROM {rel(n['raw'])} AS __e "
                f"LEFT JOIN ({units}) AS __x ON __x.unit = __e.{ent.key})")
    fact = cutting_fact(model, x, table)
    if fact is not None and table not in _AS_IS.get():
        # a fact that says the moment of its rows: those before a unit's exposure are not read on the exposure day or a later
        # one, by the row's date, which its life counts (they would be the variant's effect, a sale of the evening before booked
        # on the exposure day too); those dated before that day stay, whatever their time (CUPED's covariate)
        units = units_sql(x, rel(x.table), rel(n["raw"]), ent.key, d)
        t, at = written_at("__f", str(fact.time)), "__u.exposed"
        before = f"CASE WHEN {at} IS NOT NULL AND {t} < {at} AND {_day(fact.start('__f'), d)} >= {_day(at, d)} THEN 0 ELSE 1 END = 1"
        token = _AS_IS.set(_AS_IS.get() | {table})        # the table itself, read as the engine reads it (a file, a snapshot)
        try:
            own = rel(table)
        finally:
            _AS_IS.reset(token)
        return f"(SELECT __f.* FROM {own} AS __f LEFT JOIN ({units}) AS __u ON __u.unit = __f.{fact.entity} WHERE {before})"
    return None


def cutting_fact(model: Model, x: Experiment, table: str) -> Fact | None:
    """The fact whose `date` and `time` cut the rows of `table` at a unit's exposure: the one the request's measures read (an order is before
    the exposure by the time it was made, its refund by the time of the refund); of a table none of them reads, its first fact with a `time`. None:
    the rows are not cut (the fact read has dates only). Two that cut the rows apart are refused: the table is read once (section 16)."""
    on = [f for f in model.facts.values() if f.table == table and f.date]
    read = [f for f in on if f.name in x.reads] or on
    timed = [f for f in read if f.time and f.entity]
    if len({(f.date, f.entity, f.time if f.entity and f.time else None) for f in read if f.name in x.reads}) > 1 and timed:
        names_ = " and ".join(f"{f.name} (by {f.time or f.date})" for f in read)
        raise Conflict(f"{x.name}: {names_} are the same rows of {table}, and which of them are before a unit's exposure is not the same by each: "
                       "ask for their measures in requests of their own")
    if timed and (own := timed[0].own_zone(timed[0].time)) is not None and own.held == "wall":
        raise Conflict(f"{x.name}: {timed[0].name} is timed by {timed[0].time}, the clock of each row's own place (`zone` of {table}), and whether that is before a unit's "
                       "exposure is not built: name a column that holds instants (`zoned`) as its `time`")
    return timed[0] if timed else None


def units_sql(x: Experiment, source: str, entities: str, key: str, d: DuckDB) -> str:
    """One row per entity the experiment's rows name up to `x.upto`: its key `unit`, its variant `variant` and first
    exposure `exposed` (both empty when its rows name two variants: it is counted in none), `mixed` 1 then, `first_exposed` its
    first exposure to any, `unknown` 1 when the entity table does not hold it. Every database: count(DISTINCT), min,
    a CASE, a LEFT JOIN on the entity table's key."""
    t = "__a"
    conds = [f"{t}.{x.entity} IS NOT NULL", f"{t}.{x.variant} IS NOT NULL", f"{t}.{x.exposed} IS NOT NULL"]
    if x.upto is not None:
        conds.append(f"{_day(f'{t}.{x.exposed}', d)} <= {duckdb_text(d.date_t(x.upto))}")
    if x.where:
        conds.append(f"({qualify(x.where, t)})")
    one = f"count(DISTINCT {t}.{x.variant}) = 1"
    return (f"SELECT {t}.{x.entity} AS unit, CASE WHEN {one} THEN min({t}.{x.variant}) END AS variant, "
            f"CASE WHEN {one} THEN min({t}.{x.exposed}) END AS exposed, CASE WHEN {one} THEN 0 ELSE 1 END AS mixed, "
            f"min({t}.{x.exposed}) AS first_exposed, CASE WHEN max(__e.{key}) IS NULL THEN 1 ELSE 0 END AS unknown "
            f"FROM {source} AS {t} LEFT JOIN {entities} AS __e ON __e.{key} = {t}.{x.entity} "
            f"WHERE {' AND '.join(conds)} GROUP BY {t}.{x.entity}")


def _day(x: str, d: DuckDB) -> str:
    """The day of a time of the model's."""
    return duckdb_text(d.as_date_t(x))
