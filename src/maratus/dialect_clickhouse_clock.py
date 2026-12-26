"""One clock in ClickHouse's SQL. A column of ClickHouse is an instant that knows a zone to be shown in: its own (DateTime('UTC')), or the
server's or session's (DateTime). The engine reads a time without a declared zone as DuckDB reads a TIMESTAMP, as it is written (SEMANTICS section
15: the columns not in `zoned` are read as they are), so by the clock the column shows: its day, its hour, the seconds between two of them.
That clock is kept in a DateTime64(6, 'UTC'), which has no hour twice and none left out: `wall`. Read as an instant in UTC instead, the hours of a
DateTime on a server in Budapest were an hour or two off its days. A column of `zoned` does not come here: the engine moves it to a zone itself
(ClickHouse.local_time), and the time between two of its moments is the time that passed."""
from __future__ import annotations

import re

from sqlglot import exp

from .walks import on, rewritten

WALL = "__wall"         # __wall(x): x as its own clock shows it, in a DateTime64(6, 'UTC'); written out here
DAY = re.compile(r"(\d{4})-\d\d-\d\d")
MOMENT = re.compile(r"(\d{4}-\d\d-\d\d)(?:[ T](\d\d:\d\d)(:\d\d)?(\.\d+)?)?")
MOVED = ("addSeconds", "addMinutes", "addDays", "toTimeZone", "parseDateTime64")     # what gives a clock in UTC already, as the dialect writes it
TIMES = (exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ, exp.DType.DATETIME)


def _f(name: str, *args: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this=name, expressions=list(args))


def _utc() -> exp.Expr:
    return exp.Literal.string("UTC")


def _six() -> exp.Expr:
    return exp.Literal.number(6)


def _bare(e: exp.Expr) -> exp.Expr:
    while isinstance(e, exp.Paren):
        e = e.this
    return e


def in_utc(e: exp.Expr) -> bool:
    """Whether an expression is a clock in UTC, or a day (its midnight), by the look of it."""
    e = _bare(e)
    if isinstance(e, (exp.Add, exp.Sub)):
        return in_utc(e.this)
    if isinstance(e, exp.Cast):
        return e.to.is_type(exp.DType.DATE, *TIMES) or str(e.to.args.get("kind")) == "Date"
    return isinstance(e, (exp.Literal, exp.StrToTime)) or _started(e) or isinstance(e, exp.Anonymous) and (
        e.name in (*MOVED, WALL) or e.name == "toDateTime64" and len(e.expressions) == 3)


def _started(e: exp.Expr) -> bool:
    """The start of a day or an hour of such a clock: date_trunc as dialect_parts_tables.py writes it."""
    return isinstance(e, exp.Anonymous) and e.name == "dateTrunc" and in_utc(e.expressions[1])


def is_clock(e: exp.Expr) -> bool:
    """Whether it is a time on such a clock that the statement computes: not a day, not a time written out, not an instant (toDateTime64(..., 'UTC'))."""
    e = _bare(e)
    if isinstance(e, (exp.Add, exp.Sub)):
        return is_clock(e.this)
    if isinstance(e, exp.Cast):
        return e.to.is_type(*TIMES) and not isinstance(e.this, (exp.Literal, exp.Null))
    return isinstance(e, exp.StrToTime) or _started(e) or isinstance(e, exp.Anonymous) and e.name in ("addSeconds", "addMinutes", WALL)


def wall(x: exp.Expr) -> exp.Expr:
    """x as its own clock shows it: the instant shown in UTC, moved by the offset of the column's zone at that instant."""
    if in_utc(x):
        return _f("toDateTime64", x.copy(), _six(), _utc())
    own = _f("toDateTime64", x.copy(), _six())                     # keeps the zone of x
    return _f("addSeconds", _f("toTimeZone", own, _utc()), _f("timeZoneOffset", own.copy()))


@on(exp.Anonymous, exp.Cast)
def clocks_of_calls(node: exp.Expr) -> exp.Expr:
    """__wall(x) (epoch(x) and the microseconds of a time are written over it, dialect_parts_tables.py) and CAST(x AS TIMESTAMP) of a time or a day. A text is cast as it is: it may name an hour the server's zone leaves out."""
    if isinstance(node, exp.Anonymous) and node.name == WALL:
        return wall(rewritten(node.expressions[0].copy(), clocks_of_calls))
    if isinstance(node, exp.Cast) and node.to.is_type(*TIMES) and not in_utc(node.this) and not isinstance(node.this, (exp.Null, exp.Case, exp.If)):
        x = rewritten(node.this.copy(), clocks_of_calls)
        text = exp.GT(this=_f("position", _f("toTypeName", x.copy()), exp.Literal.string("String")), expression=exp.Literal.number(0))
        plain = node.copy()
        plain.set("this", x.copy())
        out = node.copy()                       # a cast around it: is_clock knows it by that, and it costs nothing
        out.set("this", exp.Case(ifs=[exp.If(this=text, true=plain)], default=wall(x)))
        return out
    return node


CHOOSING = (exp.Least, exp.Greatest, exp.Coalesce, exp.Case, exp.Union)


@on(*CHOOSING)
def clocks_together(node: exp.Expr) -> exp.Expr:
    """A column beside a clock in one CASE, coalesce, least or greatest, or in one column of a UNION, by its own clock too."""
    if isinstance(node, exp.Union):
        if isinstance(node.parent, exp.Union):
            return node
        parts, todo = list[exp.Select](), [node.expression, node.this]
        while todo:
            q = todo.pop()
            if isinstance(q, exp.Union):
                todo += [q.expression, q.this]
            elif isinstance(q, exp.Select):
                parts.append(q)
        for row in zip(*(q.expressions for q in parts)):
            _same_clock([e.this if isinstance(e, exp.Alias) else e for e in row], name=True)
    elif isinstance(node, exp.Case):
        _same_clock([*(i.args["true"] for i in node.args["ifs"]), *([d] if (d := node.args.get("default")) is not None else [])])
    elif isinstance(node, CHOOSING):
        _same_clock([node.this, *node.expressions])
    return node


def _same_clock(values: list[exp.Expr], name: bool = False) -> None:
    if any(map(is_clock, values)):
        for v in values:
            if isinstance(c := _bare(v), exp.Column) and not isinstance(c.this, exp.Star):
                x = wall(c)
                c.replace(exp.alias_(x, c.this.copy()) if name and isinstance(c.parent, exp.Select) else x)


@on(exp.Cast)
def plain_days(node: exp.Expr) -> exp.Expr:
    """A day written out, DATE '2026-03-31', as a Date, not a Date32, where a Date holds it: beside a DateTime with a zone of its own
    ClickHouse 26.11 reads a Date as midnight in that zone, and a Date32 as midnight in the server's. On a server in Budapest
    `event_time < DATE '2026-03-31'` lost the last two hours of the 30th of a DateTime('UTC')."""
    if (isinstance(node, exp.Cast) and node.to.is_type(exp.DType.DATE) and isinstance(node.this, exp.Literal) and node.this.is_string
            and (day := DAY.match(node.this.this)) and 1970 <= int(day[1]) < 2149):
        node.set("to", exp.DataType(this=exp.DType.USERDEFINED, kind="Date"))
    return node


COMPARED = (exp.LT, exp.LTE, exp.GT, exp.GTE, exp.EQ, exp.NEQ, exp.Between)


@on(*COMPARED)
def times_beside_days(node: exp.Expr) -> exp.Expr:
    """`t < CAST(x AS DATE)` as `toDateTime64(t, 6) < ...` for a column t of the model: a day that is computed is a Date32, and beside a
    DateTime with a zone of its own ClickHouse 26.11 reads it as midnight in the server's zone (plain_days). A DateTime64 keeps the
    column's zone and is compared with midnight there; the index is read as before. The start or end of a state (`__s_rate.__f`, `__t`) and the
    moment it is read at may each be a time in any zone or a day, and nothing in the statement tells which: both are on their own clocks."""
    if not isinstance(node, COMPARED):
        return node
    sides = [k for k in ("this", "expression", "low", "high") if node.args.get(k) is not None]
    if any(isinstance(c := node.args[k], exp.Column) and c.name in ("__f", "__t") and c.table.startswith("__s") for k in sides):
        for k in sides:
            if not in_utc(node.args[k]):
                node.set(k, wall(node.args[k]))
        return node
    if any(_computed_day(node.args[k]) for k in sides):
        for k in sides:
            c = node.args[k]
            if isinstance(c, exp.Column) and not c.name.startswith("__"):
                node.set(k, exp.Anonymous(this="toDateTime64", expressions=[c.copy(), exp.Literal.number(6)]))
    return node


def _computed_day(e: exp.Expr) -> bool:
    """A Date32: a cast to a date that is not a day written out, or such a day moved."""
    while isinstance(e, (exp.Paren, exp.Add, exp.Sub)):
        e = e.this
    return isinstance(e, exp.Cast) and e.to.is_type(exp.DType.DATE)


@on(*COMPARED)
def times_beside_clocks(node: exp.Expr) -> exp.Expr:
    """`t >= TIMESTAMP '2026-03-01 09:00:00'` as `toDateTime64(t, 6) >= '2026-03-01 09:00:00.0'` for a column t: a time written out has no zone,
    ClickHouse reads a text beside a time on that time's clock, and the index is read as before. Beside a clock the statement
    computes, the column is on its own clock too."""
    if not isinstance(node, COMPARED):
        return node
    sides = [k for k in ("this", "expression", "low", "high") if node.args.get(k) is not None]
    columns = [k for k in sides if isinstance(node.args[k], exp.Column)]
    others = [k for k in sides if k not in columns]
    if not columns or not others:
        return node
    written = {k: m for k in others if (m := _moment(node.args[k])) is not None}
    if len(written) == len(others):
        for k, m in written.items():
            node.set(k, exp.Literal.string(m))
        for k in columns:
            node.set(k, _f("toDateTime64", node.args[k].copy(), _six()))
    elif any(is_clock(node.args[k]) for k in others):
        for k in columns:
            node.set(k, wall(node.args[k]))
    return node


def _moment(e: exp.Expr) -> str | None:
    """The text of a time written out without a zone, whole to the second."""
    e = _bare(e)
    if not (isinstance(e, exp.Cast) and e.to.is_type(*TIMES) and isinstance(e.this, exp.Literal) and (m := MOMENT.fullmatch(e.this.this))):
        return None
    return f"{m[1]} {m[2] or '00:00'}{m[3] or ':00'}{m[4] or ''}"


CLOCK_RULES = (clocks_of_calls, clocks_together, plain_days, times_beside_days, times_beside_clocks)
