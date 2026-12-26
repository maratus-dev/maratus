"""ClickHouse's conversions by a zone that is a value of the row. A zone there belongs to the type of a column, so toTimeZone and toDateTime64
take a constant one; toString(time, zone) takes a zone per row, and its text read back in UTC is the wall clock of the zone (ClickHouse's own
advice, "How to convert timestamps using a time zone stored in another column"). The other way, from a wall clock to the instant, is by the
rule of dialect_zones.py, from conversions of instants only."""
from __future__ import annotations

from sqlglot import exp

from .dialect_clickhouse_clock import WALL


def _f(name: str, *args: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this=name, expressions=list(args))


def _text(x: str) -> exp.Expr:
    return exp.Literal.string(x)


def _at_utc(x: exp.Expr) -> exp.Expr:
    return _f("toDateTime64", x, exp.Literal.number(6), _text("UTC"))


def _known(zone: exp.Expr, value: exp.Expr) -> exp.Expr:
    """`value` where the row has a zone: a function's zone cannot be empty, and is computed on the rows left out too."""
    return exp.Case(ifs=[exp.If(this=exp.Not(this=exp.Is(this=zone.copy(), expression=exp.Null())), true=value)])


def _wall(x: exp.Expr, zone: exp.Expr) -> exp.Expr:
    return _at_utc(_f("toString", x.copy(), _f("coalesce", zone.copy(), _text("UTC"))))


def wall_in(x: exp.Expr, zone: exp.Expr) -> exp.Expr:
    """The instant x as the wall clock of the row's zone, a DateTime64 in UTC as every wall clock is here."""
    return _known(zone, _wall(x, zone))


def utc_in(x: exp.Expr, zone: exp.Expr) -> exp.Expr:
    """The wall clock x of the row's zone as the wall clock in UTC of the instant it names there: x less the offset a day after, when that
    instant shows x in the zone (of a time that comes twice the later), else less the offset a day before (dialect_zones.utc_by_offsets)."""
    w = _f(WALL, x)

    def less_offset(days: int) -> exp.Expr:
        t = _f("addDays", w.copy(), exp.Literal.number(days) if days > 0 else exp.Neg(this=exp.Literal.number(-days)))
        return _f("addSeconds", w.copy(), _f("dateDiff", _text("second"), _wall(t, zone), t.copy()))
    later = less_offset(1)
    return _known(zone, exp.Case(ifs=[exp.If(this=exp.EQ(this=_wall(later, zone), expression=w.copy()), true=later)], default=less_offset(-1)))
