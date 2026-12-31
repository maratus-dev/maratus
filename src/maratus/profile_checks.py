"""The SQL of the data profile's checks that read the rows for their sanity (data_profile.py): intervals that end before
they start or overlap, rows repeated whole, and rows whose key finds no row of the joined table over all the history.
Written in DuckDB's SQL; the dialect's `finish` translates it."""
from __future__ import annotations

import datetime as dt
from collections.abc import Callable, Iterator
from dataclasses import replace
from typing import Any

from .formula import qualify
from .model import Fact, Hop, Model
from .orphans import counted_as, told_of
from .row_order import after_t
from .sqltree import duckdb_text


def instants_of(f: Fact) -> tuple[str | None, str | None]:
    """The start and the end of a row in UTC where both are instants: which is earlier is not told by a clock that shows an hour twice."""
    a, b = f.utc(f.table, f.date), f.ended(f.table)
    return (a, b) if a is not None and b is not None else (None, None)


def ends_early_sql(f: Fact, rel: str) -> str:
    """Rows of a fact of intervals that end before they start (the open end's marker day is not an end)."""
    t, start = f.table, f.start(f.table)
    end = qualify(f.end, t)
    a, b = instants_of(f)
    before = f"{b or end} < {a or start}" if f.until == "to" else f"CAST({end} AS DATE) < CAST({start} AS DATE)"
    opened = f" AND CAST({end} AS DATE) <> DATE '{f.open.isoformat()}'" if f.open else ""
    return f"SELECT count(*) FROM {rel} AS {t} WHERE {before}{opened}"


def last_end_columns(f: Fact, rows: str = "1") -> list[str]:
    """Of the rows of a fact of intervals that start: how many are open, and the latest end of the others (`last_held`). A row without an end
    of its own, or that holds until the next, is open: the last of each key is. A `latest_end` is not read: it may stop a row before.
    `rows`: how many rows of the fact a row read stands for."""
    t, start = f.table, f.start(f.table)
    if f.until not in ("to", "last_day") or not f.end:
        return [f"count({start})" if rows == "1" else f"sum(CASE WHEN {start} IS NOT NULL THEN {rows} ELSE 0 END)", "CAST(NULL AS TIMESTAMP)"]
    end = qualify(f.end, t)
    opened = f"{end} IS NULL" + (f" OR CAST({end} AS DATE) = DATE '{f.open.isoformat()}'" if f.open else "")
    after = f"CAST(CAST({end} AS DATE) + INTERVAL 1 DAY AS TIMESTAMP)" if f.until == "last_day" else f"CAST({end} AS TIMESTAMP)"
    return [f"sum(CASE WHEN {start} IS NOT NULL AND ({opened}) THEN {rows} ELSE 0 END)", f"max(CASE WHEN {start} IS NOT NULL AND NOT ({opened}) THEN {after} END)"]


def last_held(opened: Any, end: Any) -> dt.date | None:
    """The last day a row of the fact holds: `date.max` while one is open, else the day the latest end is on, the day before at its midnight."""
    if opened:
        return dt.date.max
    if end is None:
        return None
    at = end if isinstance(end, dt.datetime) else dt.datetime.fromisoformat(str(end))
    return (at - dt.timedelta(microseconds=1)).date()


def overlaps_sql(f: Fact, value: str, table: str, by_day: bool) -> str:
    """SQL: the rows of a fact of intervals that start while an earlier row of the same value still holds (`by_day`: on
    a day an earlier row touches). A row holds from `from` until `to` (not included), to the end of its `last_day`, or
    until the next row of its `until_next` key; an open row holds on; a row that ends when it starts holds at no time."""
    t, start = f.table, f.start(f.table)
    end = f.end and (f"{f.table}.{f.end}" if f.until == "until_next" else qualify(f.end, t))
    if f.until == "until_next":
        s, e = start, duckdb_text(after_t(f, t, start))
    else:
        opened = f"{end} IS NULL" + (f" OR CAST({end} AS DATE) = DATE '{f.open.isoformat()}'" if f.open else "")
        if f.until == "last_day":       # whole days: from the first day to the end of the last
            s, e = f"CAST({start} AS DATE)", f"CASE WHEN {opened} THEN NULL ELSE CAST(CAST({end} AS DATE) + INTERVAL 1 DAY AS DATE) END"
        else:
            a, b = (None, None) if by_day else instants_of(f)
            s, e = a or start, f"CASE WHEN {opened} THEN NULL ELSE {b or end} END"
    rows = f"SELECT {value} AS v, {s} AS s, {e} AS e FROM {table} AS {t} WHERE {start} IS NOT NULL"
    if by_day:                      # the days touched: from the first, up to the day of the end (not that day if it ends at midnight)
        rows = (f"SELECT r.v AS v, CAST(r.s AS DATE) AS s, CASE WHEN r.e IS NULL THEN NULL WHEN date_trunc('day', r.e) = r.e THEN CAST(r.e AS DATE) "
                f"ELSE CAST(CAST(r.e AS DATE) + INTERVAL 1 DAY AS DATE) END AS e FROM ({rows}) AS r")
    frame = "OVER (PARTITION BY r.v ORDER BY r.s ROWS BETWEEN UNBOUNDED PRECEDING AND 1 PRECEDING)"
    held = (f"SELECT r.s AS s, max(CASE WHEN r.e IS NULL THEN 1 ELSE 0 END) {frame} AS o, max(r.e) {frame} AS e "
            f"FROM ({rows}) AS r WHERE r.v IS NOT NULL AND (r.e IS NULL OR r.e > r.s)")
    return f"SELECT count(*) FROM ({held}) AS h WHERE h.o = 1 OR h.e > h.s"


def entity_overlaps_sql(f: Fact, rel: str) -> str:
    """Rows that start while an earlier row of the same entity still holds (a `to` or `last_day` fact with an entity)."""
    return overlaps_sql(f, f"{f.table}.{f.entity}", rel, by_day=False)


def owner_checks(model: Model, rel: Callable[[str], str]) -> Iterator[tuple[str, Fact, tuple[str, ...], str]]:
    """(entity, fact, the tables read, SQL) of each fact that names one of the model's `entities`: its rows without one, and its rows
    with one the entity's table does not hold (empty where the table is the entity's own, or one the engine makes)."""
    for name, m in model.entities.items():
        for f in m.facts.values():
            if m.entity is None or f.entity is None or f.of is not None or m.is_derived(f.table):
                continue
            t, ent, column = f.table, m.entity, f"{f.table}.{f.entity}"
            if ent.table == t or m.is_derived(ent.table):
                yield name, f, (t,), f"SELECT count(*) - count({column}), CAST(NULL AS BIGINT) FROM {rel(t)} AS {t}"
            else:
                yield name, f, (t, ent.table), (f"SELECT count(*) - count({column}), coalesce(sum(CASE WHEN {column} IS NOT NULL AND __e.{ent.key} IS NULL THEN 1 ELSE 0 END), 0) FROM {rel(t)} AS {t} "
                                                f"LEFT JOIN {rel(ent.table)} AS __e ON __e.{ent.key} = {column}")


def early_checks(model: Model, rel: Callable[[str], str]) -> Iterator[tuple[Fact, tuple[str, ...], tuple[str, ...], str]]:
    """(fact, the anchors' columns, the tables of the database read, SQL) of each fact with an entity: for each anchor of the model's own entity the rows dated before
    their entity's day of it, and those of an entity without one; of a fact of intervals the rows that end before it, as a measure of its ends counts them (its starts are counted on the day the
    entity arrives). A join of its own, not a column of the one that finds the entities the table does not hold: that one reads the key alone, and over Parquet the
    dates made it five times as long."""
    ent = model.entity
    if ent is None or model.is_derived(ent.table):
        return
    for f in model.facts.values():
        t = f.table
        anchors = tuple(dict.fromkeys(a for a in (ent.anchor, *ent.anchors.values()) if a is not None and (t, f.date) != (ent.table, a)))     # not the anchor itself
        if not anchors or not f.entity or not f.date or (f.of is not None and model.redated(f) is None) or (day := _end_day(f) if f.interval else f"CAST({f.start(t)} AS DATE)") is None:
            continue
        early = [f"{day} < coalesce(CAST({replace(ent, anchor=a).anchor_at('__e')} AS DATE), DATE '9999-12-31')" for a in anchors]      # one who never came: every row
        counts = ", ".join(f"sum(CASE WHEN {x} THEN 1 ELSE 0 END)" for x in early)
        yield f, anchors, (model.log_of(f).table, ent.table), (f"SELECT {counts} FROM {rel(t)} AS {t} JOIN {rel(ent.table)} AS __e ON __e.{ent.key} = {t}.{f.entity} "
                                                               f"WHERE {' OR '.join(early)}")


def _end_day(f: Fact) -> str | None:
    """The day a row of a fact of intervals is counted as ended on, empty for an open one: that of `to`, the one after its `last_day` or its `latest_end`, not before it
    starts. None where the rows alone do not say it: a row held until the next, a `latest_end` read of a dimension."""
    if f.until not in ("to", "last_day") or not f.end or (f.latest_end and "{" in f.latest_end):
        return None
    t, end = f.table, f"CAST({qualify(f.end, f.table)} AS DATE)"
    day = f"CAST({end} + INTERVAL 1 DAY AS DATE)" if f.until == "last_day" else end
    day = f"CASE WHEN {end} <> DATE '{f.open.isoformat()}' THEN {day} END" if f.open else day
    if f.latest_end:
        cap = f"CAST(CAST({qualify(f.latest_end, t)} AS DATE) + INTERVAL 1 DAY AS DATE)"
        day = f"CASE WHEN {day} <= {cap} THEN {day} ELSE coalesce({cap}, {day}) END"
    start = f"CAST({f.start(t)} AS DATE)"
    return f"CASE WHEN {day} < {start} THEN {start} ELSE {day} END"


def date_checks(model: Model, rel: Callable[[str], str]) -> Iterator[tuple[str, tuple[str, ...], str, str]]:
    """(table, facts, the table of the database read, SQL) of the facts whose empty dates the pass over a fact's rows does not count: a
    fact read by another of its dates, a fact on a table of groups by any. The rows without the date of each, all of a table in one pass."""
    dates: dict[str, dict[str, str]] = {}
    for f in model.facts.values():
        if f.date and (model.redated(f) is not None or (f.of is None and model.grouped(f.table) is not None)):
            dates.setdefault(f.table, {})[f.name] = f"count(*) - count({f.start(f.table)})"
    for table, counts in dates.items():
        log = model.log_of(model.facts[next(iter(counts))]).table
        yield table, tuple(counts), log, f"SELECT {', '.join(counts.values())} FROM {rel(table)} AS {table}"


def repeated_sql(rel: str) -> str:
    """Rows that repeat another row in every column (dbt-utils' unique_combination_of_columns over all of them)."""
    return f"SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT * FROM {rel} AS __d) AS __g) FROM {rel} AS __r"


def fact_hops(model: Model) -> list[tuple[Fact, Hop]]:
    """Each join a fact's rows make on the way to a dimension whose value is read through it, whose orphans the model
    does not accept (the joins whose orphans an answer counts, orphans.told_of), bridges and derived tables aside."""
    out: dict[tuple[str, Hop], tuple[Fact, Hop]] = {}
    for f in model.facts.values():
        if (f.of and f.via is None) or model.is_derived(f.table):
            continue
        for d in model.dimensions.values():
            if d.measure or d.state or d.take or d.over or d.of_facts:
                continue
            for h in model.route(f, d.table) or ():
                if told_of(model, f, h) and not model.is_derived(h.to) and counted_as(model, f, h) == f.name:
                    out.setdefault((f.name, h), (f, h))
    return list(out.values())


def orphans_sql(model: Model, f: Fact, hop: Hop, rel: Callable[[str], str], joined: Callable[[Hop], str] | None = None) -> str:
    """The rows of the fact, over all its history, whose `hop.column` (on the table before the join) finds no row of `hop.to`. `joined`: what stands in FROM for the table
    of a join, where it is not the table's rows."""
    joined = joined or (lambda h: rel(h.to))
    t = f.table
    route = model.route(f, hop.to) or ()
    joins = "".join(f" LEFT JOIN {joined(h)} AS {h.to} ON {h.to}.{h.key} = {h.frm}.{h.column}" for h in route[:route.index(hop) + 1])
    return f"SELECT count(*) FROM {rel(t)} AS {t}{joins} WHERE {hop.frm}.{hop.column} IS NOT NULL AND {hop.to}.{hop.key} IS NULL"
