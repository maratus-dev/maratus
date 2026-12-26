"""A wall-clock time in a zone as the wall clock in UTC of the instant it names there, written from conversions of
instants only (Dialect.utc_of_local; SEMANTICS section 15).

A database that converts a wall clock to an instant by its own rule may read a time the clocks skip or repeat otherwise
than DuckDB and PostgreSQL (Oracle's FROM_TZ refuses a skipped time, ORA-01878; Java's rule, which Trino follows, takes
the earlier of a repeated time). This writes the rule of DuckDB and PostgreSQL from the zone's offsets a day before and
a day after (as if the time were in UTC: a zone is at most 14 hours from it): the time less the offset after, when that
instant shows the time in the zone (a repeated time: the later), else the time less the offset before (a skipped time:
read with the offset before the change, as PostgreSQL reads it as standard time). Only conversions from UTC, which
never fail, are used.
"""
from __future__ import annotations

from collections.abc import Callable

from sqlglot import exp


def utc_by_offsets(x: exp.Expr, wall_of_utc: Callable[[exp.Expr], exp.Expr], timestamp: exp.DataType) -> exp.Expr:
    """x (a wall-clock time in the zone, a date at its midnight) as the wall clock in UTC of the instant it names there.
    `wall_of_utc(t)`: the wall clock in the zone of the instant whose wall clock in UTC is the timestamp t; `timestamp`:
    the database's timestamp without a zone. A timestamp minus a timestamp is an interval, a timestamp minus an interval
    a timestamp (Oracle, Trino)."""
    w = exp.Cast(this=x, to=timestamp)
    day = exp.Interval(this=exp.Literal.string("1"), unit=exp.Var(this="DAY"))

    def offset(t: exp.Expr) -> exp.Expr:        # the zone's offset at the instant whose wall clock in UTC is t
        return exp.Paren(this=exp.Sub(this=wall_of_utc(t.copy()), expression=exp.Paren(this=t)))

    after = offset(exp.Add(this=w.copy(), expression=day.copy()))
    before = offset(exp.Sub(this=w.copy(), expression=day.copy()))
    later = exp.Sub(this=w.copy(), expression=after)
    shows = exp.EQ(this=wall_of_utc(later.copy()), expression=w.copy())
    return exp.Case(ifs=[exp.If(this=shows, true=later)], default=exp.Sub(this=w.copy(), expression=before))
