"""Moments whose zone is known (SEMANTICS section 15), as this reference holds them. A row has the time its clock shows, and that value carries the instant beside it
(`Clock`); the model's SQL is the text as the model writes it (`as_written`, not the engine's reading of it), run by DuckDB over TIMESTAMP WITH TIME ZONE values in a
session of the row's zone: what of a text is a moment and what is read off the clock is then told by the database's own types, by no form of the text. One thing it does otherwise than PostgreSQL and
SEMANTICS: a day between two of them is one of the calendar (24 hours for 23), and an hour that comes twice is no hour apart; so where DuckDB says that both sides
are such values they are subtracted as numbers (`apart`)."""
from __future__ import annotations

import datetime as dt
import zoneinfo
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

import sqlglot
from sqlglot import exp

from maratus.model import Model


class Clock(dt.datetime):
    """The time a clock shows, with the instant it shows it at (`utc`, None: not known) and its zone."""
    utc: dt.datetime | None = None
    zone: str | None = None

    @classmethod
    def at(cls, utc: dt.datetime, zone: str) -> Clock:
        """The clock of the zone at an instant (UTC, with no zone of its own)."""
        w = utc.replace(tzinfo=dt.UTC).astimezone(zoneinfo.ZoneInfo(zone))
        return cls.showing(w.replace(tzinfo=None, fold=0), utc, zone)

    @classmethod
    def showing(cls, wall: dt.datetime, utc: dt.datetime | None, zone: str | None) -> Clock:
        out = cls(wall.year, wall.month, wall.day, wall.hour, wall.minute, wall.second, wall.microsecond)
        out.utc, out.zone = utc, zone
        return out


def moment(v: Any) -> bool:
    return isinstance(v, Clock) and v.utc is not None


def ordering(v: Any) -> Any:
    """A value of a key that orders rows: a moment as its instant (none where its place is not known), as the clock shows an hour twice."""
    return v.utc if isinstance(v, Clock) else v


def wall(v: Any) -> Any:
    """A value without its instant: the time the clock shows, as a dimension's value and what is written into a table are."""
    return dt.datetime.combine(v.date(), v.time()) if isinstance(v, Clock) else v


def from_database(v: Any, zone: str) -> Any:
    """A value DuckDB gave in a session of the zone: one with a zone is a moment."""
    return Clock.at(v.astimezone(dt.UTC).replace(tzinfo=None), zone) if isinstance(v, dt.datetime) and v.tzinfo is not None else v


@contextmanager
def session(con: Any, zone: str | None) -> Iterator[None]:
    """DuckDB's session in the zone; as it was afterwards."""
    if zone is None:
        yield
        return
    before = con.execute("SELECT current_setting('TimeZone')").fetchone()[0]
    con.execute(f"SET TimeZone = '{zone}'")
    try:
        yield
    finally:
        con.execute(f"SET TimeZone = '{before}'")


def apart(con: Any, expr: str, source: str) -> str:
    """The SQL with every difference of two values that DuckDB types as TIMESTAMP WITH TIME ZONE (over `source`, a FROM clause) the time that passed."""
    tree = sqlglot.parse_one(expr, read="duckdb")

    def both(a: exp.Expr, b: exp.Expr) -> bool:
        kinds = con.execute(f"SELECT typeof({a.sql(dialect='duckdb')}), typeof({b.sql(dialect='duckdb')}) FROM {source} LIMIT 1").fetchone()
        return kinds == ("TIMESTAMP WITH TIME ZONE",) * 2

    def put(n: exp.Expr) -> exp.Expr:
        if isinstance(n, exp.Sub) and both(n.this, n.expression):
            a, b = (x.transform(put).sql(dialect="duckdb") for x in (n.this, n.expression))
            return sqlglot.parse_one(f"to_microseconds(epoch_us({a}) - epoch_us({b}))", read="duckdb")
        if isinstance(n, exp.DateDiff) and n.text("unit").lower() in ("hour", "hours") and both(n.this, n.expression):
            a, b = (x.transform(put).sql(dialect="duckdb") for x in (n.expression, n.this))
            return sqlglot.parse_one(f"date_diff('hour', timezone('UTC', {a}), timezone('UTC', {b}))", read="duckdb")
        return n
    return tree.transform(put).sql(dialect="duckdb")


def as_written(m: Model) -> Model:
    """The model with its SQL as the model writes it: that of an engine's model reads instants its own way already."""
    w = m.unzoned
    if w is None:
        return m
    dims = dict(m.dimensions)
    for n, x in dims.items():
        own = w.dimensions.get(n) or next((d for k, d in w.dimensions.items() if n == f"{x.table}__{k}"), None)      # read through another role of its table
        if own is not None:
            dims[n] = replace(x, expr=own.expr, take_where=own.take_where, ties=own.ties, of_facts=own.of_facts, per_sql=own.per_sql)
    ent = m.entity
    if ent is not None and w.entity is not None:
        ent = replace(ent, axes=w.entity.axes)
    return replace(m, unzoned=None, dimensions=dims, entity=ent, facts={n: w.facts.get(n, f) for n, f in m.facts.items()}, funnels={n: w.funnels.get(n, f) for n, f in m.funnels.items()},
                   measures={n: replace(x, expr=w.measures[n].expr, where=w.measures[n].where) if x.base and n in w.measures else x for n, x in m.measures.items()},
                   groups={n: w.groups.get(n, g) for n, g in m.groups.items()}, unions={n: w.unions.get(n, u) for n, u in m.unions.items()})
