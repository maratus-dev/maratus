"""The columns a model reads in each of its tables, and what reads them: `check` looks them up in the database; those of a
table the engine groups from a fact's rows are known when the model is loaded."""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Literal

from ..formula import columns_in, fill
from .entities import Entity
from .experiments import PREFIX
from .fits import side_of
from .joined import JOINED
from .objects import Model, ModelError

Use = Literal["value", "link", "counted", "made"]


@dataclass(frozen=True, slots=True)
class Read:
    """A column of a model table the model reads, and what reads it, in words. `use`: its value goes into an answer or decides what is in one (value), rows
    are told apart, joined or found empty by it (link), it is counted (counted), or it becomes a column of a table the engine makes (made). `sql`: the SQL
    that reads it, where it is SQL."""
    table: str
    column: str
    who: str
    use: Use = "value"
    sql: str | None = None


def columns_read(model: Model) -> dict[str, dict[str, str]]:
    """Model table -> column -> the first of the model's objects that reads it, in words."""
    readers: dict[str, dict[str, str]] = {}
    for r in reads_of(model):
        readers.setdefault(r.table, {}).setdefault(r.column, r.who)
    return readers


def reads_of(model: Model) -> Iterator[Read]:
    """Every column the model reads in its tables, once for each of its objects that reads it."""
    for t, key in model.tables.items():
        if key:
            yield Read(t, key, f"the key of {t}", "link")
    for t, weight in model.bridge_weights.items():
        yield Read(t, weight, f"table {t}: bridge.weight")
    for t, h in model.hierarchies.items():
        links: tuple[tuple[str, str | None, str | None, Use], ...] = (
            ("key", h.table, h.key, "link"), ("hierarchy.parent", h.table, h.parent, "link"), ("hierarchy.node", h.closure, h.node, "link"),
            ("hierarchy.ancestor", h.closure, h.ancestor, "link"), ("hierarchy.distance", h.closure, h.distance, "value"))
        for name, table, column, use in links:
            if table is not None and column is not None:
                yield Read(table, column, f"table {t}: {name}", use)
    for n, u in model.unions.items():
        for p in u.parts:
            for what, sql in (*p.columns, ("where", p.where)):
                for c in columns_in(sql) if sql is not None else ():
                    yield Read(p.table, c, f"table {n}: union.{p.name}.{what}", "value" if what == "where" else "made", sql)
    for t, g in model.groups.items():
        src = model.facts[g.of]
        said = f"table {t}: groups"
        for c in g.read:
            yield Read(src.table, c, f"{said}.per", "made")
        texts: list[tuple[str, str | None, Use]] = [*((f"columns.{x.name}", x.expr, "made") for x in g.columns), *((f"columns.{x.name}", x.where, "value") for x in g.columns),
                                                    ("where", g.where, "value"), *(("order", x, "value") for x, _ in g.order)]
        for what, sql, use in texts:
            for c in columns_in(sql) if sql is not None and not re.search(r"\bselect\b", sql, re.IGNORECASE) else ():      # a subquery's columns are of its tables
                if c not in src.row_values:
                    yield Read(src.table, c, f"{said}.{what}", use, sql)
    for what, ent in (("the entity", model.entity), *((f"entities.{n}", m.entity) for n, m in model.entities.items())):
        if ent is not None:
            for column, who, use, sql in _of_entity(ent, what):
                yield Read(ent.table, column, who, use, sql)
    for f in model.facts.values():
        if f.of:                    # a fact read by another of its dates: its date is in the dates of the model's fact
            continue
        for c in columns_in(f.date) if f.date else ():   # a fact may have no date
            yield Read(f.table, c, f"fact {f.name}: {'from' if f.interval else 'date'}", sql=f.date)
        for other, column in f.dates:
            for c in columns_in(column):
                yield Read(f.table, c, f"fact {f.name}: dates.{other}", sql=column)
        for c in columns_in(f.end) if f.end else ():
            yield Read(f.table, c, f"fact {f.name}: {f.until}", "link" if f.until == "until_next" else "value", f.end)
        for c in columns_in(f.time) if f.time else ():
            yield Read(f.table, c, f"fact {f.name}: time", sql=f.time)
        if f.entity:
            yield Read(f.table, f.entity, f"fact {f.name}: entity", "link")
        for c in f.not_null:
            yield Read(f.table, c, f"fact {f.name}: not_null", "link")
        for c in f.versions.columns if f.versions else ():
            yield Read(f.table, c, f"fact {f.name}: versions")
        for c in (*(x.column for x in f.stored_totals), *f.needs_one):
            yield Read(f.table, c, f"fact {f.name}: {'needs_one' if c in f.needs_one else 'stored_totals'}")
        for s in f.sessions:
            yield Read(f.table, s.per, f"fact {f.name}: sessions.{s.name}", "made")
            for c in columns_in(s.where) if s.where else ():
                yield Read(f.table, c, f"fact {f.name}: sessions.{s.name}", sql=s.where)
        for c in (c for x in f.survey for c in (x.weight, *x.replicates, *([x.waves] if x.waves else []))):
            yield Read(f.table, c, f"fact {f.name}: survey")
        for jt, c in f.joins.items():
            yield Read(f.table, c, f"fact {f.name}: joins.{jt}", "link")
    held = {e.table for e in (model.entity, *(m.entity for m in model.entities.values())) if e is not None}
    for t, js in model.joins.items():
        for jt, c in js.items() if t not in held else ():
            yield Read(t, c, f"table {t}: joins.{jt}", "link")
    for t, coded in model.missing.items():
        for c in coded:
            yield Read(t, c, f"table {t}: missing", "link")
    for d in model.dimensions.values():
        own = model.facts.get(d.take_fact or str(d.state))
        computed = own.row_values if own is not None and own.table == d.table else ()
        for c in columns_in(d.expr) if not d.measure and not d.of_facts and not d.over else ():
            if c not in computed:
                yield Read(d.table, c, f"dimension {d.name}", sql=d.expr)
        for owner, sql in d.of_facts:
            for c in columns_in(sql):
                if c not in model.facts[owner].row_values:
                    yield Read(model.facts[owner].table, c, f"dimension {d.name}: facts.{owner}", sql=sql)
    for f in model.facts.values():
        for n, sql in f.neighbours if not f.of else ():
            for c in (c for c in columns_in(sql) if c not in dict(f.row_number)):       # a number of the row beside is made with the rows
                yield Read(f.table, c, f"fact {f.name}: {'previous' if (n, sql) in f.previous else 'next'}.{n}", sql=sql)
        for n, where in f.fits if not f.of else ():
            for c in columns_in(fill(where, lambda _: "NULL")):
                yield Read(f.table, c, f"fact {f.name}: {side_of(f, n)}.{n}.where", sql=fill(where, lambda _: "NULL"))
        for pair in f.pairs if not f.of else ():
            for c in (c for text in (pair.where, pair.expr) if text for c in columns_in(text)):
                yield Read(f.table, c, f"fact {f.name}: pairs.{pair.name}")
        for c in f.previous_per if f.along and not f.of else ():
            yield Read(f.table, c, f"fact {f.name}: previous_per", "link")
        for x in f.counters if not f.of else ():
            for c in columns_in(x.of):
                yield Read(f.table, c, f"fact {f.name}: counters.{x.name}", sql=x.of)
        for n, columns in f.row_number if not f.of else ():
            for c in columns:
                yield Read(f.table, c, f"fact {f.name}: row_number.{n}", "link")
    for m in model.measures.values():
        if m.base:
            own = model.facts[str(m.fact)]
            computed = own.row_values      # a value read off the rows around it: no column of the table
            counted: Use = "counted" if m.agg in ("count", "count_distinct") else "value"
            read: tuple[tuple[str | None, Use], ...] = ((m.expr, counted), (m.where, "value"))
            for text, use in read:
                sql = fill(text, lambda _: "NULL") if text else None
                for c in columns_in(sql) if sql else ():
                    if c not in computed:
                        yield Read(own.table, c, f"measure {m.name}", use, sql)


def _of_entity(ent: Entity, what: str) -> Iterator[tuple[str, str, Use, str | None]]:
    """(column, what reads it, for what, the SQL) of an entity's own table: `what` names it, the model's `entity` or one of its `entities`."""
    key = "entity" if what == "the entity" else what
    yield ent.key, f"{what}'s key", "link", None
    if ent.anchor is not None:
        yield ent.anchor, f"{what}'s anchor", "value", None
    if ent.hash:
        yield ent.hash, f"{key}.hash", "link", None
    yield from ((c, f"{key}.anchors.{n}", "value", None) for n, c in ent.anchors.items())
    yield from ((c, f"{key}.axes.{a.name}", "value", a.since) for a in ent.axes.values() for c in columns_in(a.since))
    yield from ((c, f"{key}.joins.{jt}", "link", None) for jt, c in ent.joins.items())


def check_columns(model: Model) -> None:
    """Every column the model reads in a table of groups is one of its `per` and `columns`, in a union one of its columns, in a table
    given by SQL one the query names (unless a star leaves them to the database); but what an experiment and the joins of the rows add to them."""
    if not model.groups and not model.unions and not model.queries:
        return
    for table, read in columns_read(model).items():
        g, u, q = model.grouped(table), model.united(table), model.queried(table)
        columns = {c: who for c, who in read.items() if not c.startswith((PREFIX, JOINED))}
        for c, who in columns.items() if q is not None else ():
            if q is not None and q.columns is not None and c.lower() not in {n.lower() for n in q.columns} and c not in {s.name for _, s in model.sessions_in(table)}:
                raise ModelError(f"{who}: {c} is no column of {table}, a table given by SQL (it has {', '.join(q.columns)}); add it to the SELECT of table {q.table}")
        for c, who in columns.items() if u is not None else ():
            if u is not None and c not in u.names and c not in {s.name for _, s in model.sessions_in(table)}:
                raise ModelError(f"{who}: {c} is no column of {table}, a union of tables (it has {', '.join(u.names)}); "
                                 f"add it to `union.columns` of table {u.table}")
        for c, who in columns.items() if g is not None else ():
            if g is not None and c not in g.names:
                raise ModelError(f"{who}: {c} is no column of {table}, the groups of {g.of}'s rows (it has {', '.join(g.names)}); "
                                 f"give it one in `groups.columns` of table {g.table}")
