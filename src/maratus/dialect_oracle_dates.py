"""The rules of Oracle's statement for dates and times (dialect_oracle.py holds the others): TRUNC for a truncation and a cast
to DATE, a date plus months as DuckDB adds them, strftime by TO_CHAR, and the TRUNC calls that change
nothing left out; the parts of a date: dialect_parts_tables.py."""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp

from .dialect_oracle_plans import _inside
from .walks import on, rewritten

TRUNC_FORMATS = {"DAY": "DD", "WEEK": "IW", "MONTH": "MM", "QUARTER": "Q", "YEAR": "YYYY", "HOUR": "HH24", "MINUTE": "MI"}
PER_DAY = {"HOUR": 24, "MINUTE": 1440}


@on(exp.TimestampTrunc, exp.DateTrunc, exp.Cast, exp.DateDiff)
def _dates(node: exp.Expr) -> exp.Expr:
    """date_trunc as TRUNC with Oracle's format (a week from Monday: IW); a cast to DATE as the day without its time;
    a text cast to a date or a time as a literal of that type (a cast reads the session's NLS format); date_diff by days,
    hours, minutes or seconds as a difference of days (DATE - DATE is a number of days)."""
    if isinstance(node, (exp.TimestampTrunc, exp.DateTrunc)) and node.text("unit").upper() in TRUNC_FORMATS:
        return exp.Anonymous(this="TRUNC", expressions=[node.this, exp.Literal.string(TRUNC_FORMATS[node.text("unit").upper()])])
    if isinstance(node, exp.Cast) and node.args.get("format") is None and node.to.this in (exp.DType.DATE, exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ):   # DuckDB's TIMESTAMP: NTZ
        x = node.this
        if isinstance(x, exp.Literal) and x.is_string:
            return sqlglot.parse_one(f"{'DATE' if node.to.this == exp.DType.DATE else 'TIMESTAMP'} {x.sql()}", read="oracle")   # TO_DATE(x, 'YYYY-MM-DD')
        if node.to.this == exp.DType.DATE and isinstance(x, (exp.TimestampTrunc, exp.DateTrunc)) and x.text("unit").upper() in TRUNC_FORMATS:
            return _dates(x)            # TRUNC gives a DATE at midnight
        if node.to.this == exp.DType.DATE and not isinstance(x, exp.Null):
            return exp.Anonymous(this="TRUNC", expressions=[x])
    if isinstance(node, exp.DateDiff):
        unit = node.text("unit").upper() or "DAY"
        later, earlier = node.this, node.expression
        if unit == "DAY":
            return exp.Paren(this=exp.Sub(this=_f("TRUNC", later), expression=_f("TRUNC", earlier)))
        if unit == "SECOND":
            days = exp.Paren(this=exp.Sub(this=_moment(later), expression=_moment(earlier)))
            return _f("ROUND", exp.Mul(this=days, expression=exp.Literal.number(86400)))
        if unit in PER_DAY:              # the starts of the hour (minute) the two are in, as DuckDB counts them
            start = [exp.Anonymous(this="TRUNC", expressions=[x, exp.Literal.string(TRUNC_FORMATS[unit])]) for x in (later, earlier)]
            return _f("ROUND", exp.Mul(this=exp.Paren(this=exp.Sub(this=start[0], expression=start[1])), expression=exp.Literal.number(PER_DAY[unit])))
    return node


def _moment(x: exp.Expr) -> exp.Expr:
    """CAST(x AS DATE) keeping the time of day (to the second), which this rule leaves as it is: a cast to the type written
    by its name (a DATE of a cast is the day alone, above)."""
    return exp.Cast(this=x, to=exp.DataType(this=exp.DType.USERDEFINED, kind="DATE"))


@on(exp.Add, exp.Sub)
def _intervals(node: exp.Expr) -> exp.Expr:
    """A date plus or minus an interval. Days and smaller: NUMTODSINTERVAL (an INTERVAL literal holds two digits of days).
    Months and years: DuckDB's meaning, the same day of the month or the month's last day (_months)."""
    if not isinstance(node, (exp.Add, exp.Sub)):
        return node
    got = _interval(node.expression)
    if got is None:
        return node
    n, unit = got
    if isinstance(node, exp.Sub):
        n = exp.Neg(this=exp.Paren(this=n))
    x = rewritten(node.this, _inside(_intervals))    # the shifts inside first: _months tells a month's first day by them
    match unit:
        case "DAY" | "HOUR" | "MINUTE" | "SECOND":
            return exp.Add(this=x, expression=_f("NUMTODSINTERVAL", n, exp.Literal.string(unit)))
        case "WEEK":
            return exp.Add(this=x, expression=_f("NUMTODSINTERVAL", exp.Mul(this=exp.Paren(this=n), expression=exp.Literal.number(7)),
                                                       exp.Literal.string("DAY")))
        case "MONTH" | "QUARTER" | "YEAR":
            k = {"MONTH": 1, "QUARTER": 3, "YEAR": 12}[unit]
            n = n if k == 1 else exp.Mul(this=exp.Paren(this=n), expression=exp.Literal.number(k))
            if not isinstance(x.unnest(), exp.Column) or _day_read(node):
                return _months(x, n)
            # ADD_MONTHS gives a DATE, without the fraction of a second and read back as a day: a column that may be a time is moved by the days between
            day = _f("TRUNC", x.copy())
            return exp.Paren(this=exp.Add(this=x, expression=_f("NUMTODSINTERVAL", exp.Sub(this=_months(day, n), expression=day.copy()), exp.Literal.string("DAY"))))
    return node


def _day_read(node: exp.Expr) -> bool:
    """Only the day of the node is read: a cast to DATE, or TRUNC in its place (_dates)."""
    around = node.parent
    while isinstance(around, exp.Paren):
        around = around.parent
    return around is not None and (_call(around, "TRUNC") or isinstance(around, exp.Cast) and around.to.is_type(exp.DType.DATE))


def _interval(node: exp.Expr) -> tuple[exp.Expr, str] | None:
    """(number of units, unit) of an interval: a literal INTERVAL '3' DAY, or n * INTERVAL '1' MONTH (DuckDB.units)."""
    while isinstance(node, exp.Paren):
        node = node.this
    if isinstance(node, exp.Interval) and isinstance(node.this, exp.Literal):
        unit = node.text("unit").upper().rstrip("S")
        return exp.Literal.number(node.this.this), unit
    if isinstance(node, exp.Mul):
        inner = _interval(node.expression)
        if inner is not None and isinstance(inner[0], exp.Literal) and inner[0].this == "1":
            return node.this, inner[1]
    return None


def _months(x: exp.Expr, n: exp.Expr) -> exp.Expr:
    """x plus n months as DuckDB adds them: the same day of the month, or that month's last day where it is shorter.
    ADD_MONTHS alone where x is the first day of a month (a period's start: most shifts), so that x is not written three
    times: shifts nest (a retail year's), and the statement would grow threefold with each."""
    if _first_of_month(x):
        return _f("ADD_MONTHS", x, n)
    first = _f("ADD_MONTHS", exp.Anonymous(this="TRUNC", expressions=[x.copy(), exp.Literal.string("MM")]), n.copy())
    day = exp.Extract(this=exp.var("DAY"), expression=x.copy())
    return _f("LEAST", _f("ADD_MONTHS", x, n), exp.Add(this=first, expression=exp.Paren(this=exp.Sub(this=day, expression=exp.Literal.number(1)))))


def _first_of_month(x: exp.Expr) -> bool:
    """x is the first day of a month: TRUNC to a month, a quarter or a year, or that plus months."""
    while isinstance(x, exp.Paren):
        x = x.this
    if isinstance(x, exp.Anonymous) and x.name.upper() == "TRUNC" and len(x.expressions) == 2:
        return isinstance(f := x.expressions[1], exp.Literal) and f.this in ("MM", "Q", "YYYY")
    if isinstance(x, exp.Anonymous) and x.name.upper() == "TRUNC" and len(x.expressions) == 1:     # a cast to DATE
        return _first_of_month(x.expressions[0])
    if isinstance(x, exp.Anonymous) and x.name.upper() == "ADD_MONTHS" or isinstance(x, exp.AddMonths):
        return _first_of_month(x.expressions[0] if isinstance(x, exp.Anonymous) else x.this)
    return False


def _shorter(tree: exp.Expr) -> exp.Expr:
    """The same statement, shorter: Oracle's hard parse of a statement grows faster than its size (a retail calendar's
    days of subscriptions, 105 000 characters, took 13 s to parse, 2 s to run). Inner nodes first:
    - TRUNC(x) of a day is x: a cast to DATE of a TRUNC, of ADD_MONTHS of a day, of a day plus whole days;
    - TRUNC to a month, a quarter or a year of x plus months is TRUNC of ADD_MONTHS: _months's LEAST picks a day of
      the same month as ADD_MONTHS's, and only the month is kept."""
    for node in reversed(list(tree.walk())):
        if not _call(node, "TRUNC"):
            continue
        assert isinstance(node, exp.Anonymous)
        x = _bare(node.expressions[0])
        if len(node.expressions) == 1 and _day(x):
            new = exp.Paren(this=x) if isinstance(x, exp.Binary) else x      # x - TRUNC(a + b) is x - (a + b)
        elif len(node.expressions) == 2 and _first_of_month(node) and _call(x, "LEAST") and _call(m := x.expressions[0], "ADD_MONTHS"):
            new = _f("TRUNC", m, node.expressions[1])
        else:
            continue
        if node is tree:
            return new
        node.replace(new)
    return tree


def _call(x: exp.Expr, name: str) -> bool:
    return isinstance(x, exp.Anonymous) and x.name.upper() == name


def _bare(x: exp.Expr) -> exp.Expr:
    while isinstance(x, exp.Paren) or _call(x, "TRUNC") and len(x.expressions) == 1:
        x = x.this if isinstance(x, exp.Paren) else x.expressions[0]
    return x


def _day(x: exp.Expr) -> bool:
    """x is a DATE at midnight: TRUNC, ADD_MONTHS or LEAST of days, a day plus whole days."""
    while isinstance(x, exp.Paren):
        x = x.this
    if _call(x, "TRUNC"):
        return True
    if _call(x, "ADD_MONTHS"):
        return _day(x.expressions[0])
    if _call(x, "LEAST"):
        return all(_day(e) for e in x.expressions)
    if isinstance(x, (exp.Add, exp.Sub)):
        return _day(x.this) and _days(x.expression)
    return False


def _days(x: exp.Expr) -> bool:
    """x is a whole number of days: an integer, or NUMTODSINTERVAL of one in days."""
    if _call(x, "NUMTODSINTERVAL"):
        unit = x.expressions[1]
        return isinstance(unit, exp.Literal) and unit.this == "DAY" and _whole(x.expressions[0])
    return _whole(x)


def _whole(x: exp.Expr) -> bool:
    match x:
        case exp.Literal():
            return x.is_int
        case exp.Paren() | exp.Neg():
            return _whole(x.this)
        case exp.Add() | exp.Sub() | exp.Mul():
            return _whole(x.this) and _whole(x.expression)
        case exp.Cast():
            return x.to.this in exp.DataType.INTEGER_TYPES
        case exp.Extract():
            return True
    return False


def _f(name: str, *args: exp.Expr) -> exp.Expr:
    """A call of a function written as it is: Oracle's (exp.func would look each name up among sqlglot's)."""
    return exp.Anonymous(this=name, expressions=list(args))


# strftime's parts as Oracle's TO_CHAR writes them, in English (a name, Mon, as DuckDB's: Dy, not DY's MON)
STRFTIME = {"Y": "YYYY", "y": "YY", "m": "MM", "d": "DD", "H": "HH24", "I": "HH12", "M": "MI", "S": "SS", "f": "FF6", "j": "DDD",
            "V": "IW", "G": "IYYY", "a": "Dy", "A": "FMDay", "b": "Mon", "B": "FMMonth", "p": "AM"}


@on(exp.TimeToStr)
def _strftime(node: exp.Expr) -> exp.Expr:
    """strftime(x, format) as its pieces joined: each part by TO_CHAR on its own (FM in a format holds for the rest of it),
    %u (the ISO day of the week, which TO_CHAR has only by the territory's D) as a number, the text between as it is."""
    if not (isinstance(node, exp.TimeToStr) and isinstance(f := node.args.get("format"), exp.Literal)):
        return node
    x = node.this
    pieces: list[exp.Expr] = []
    for part in re.split(r"(%.)", f.this):
        if not part:
            continue
        if part == "%u":        # the days from the ISO week's Monday plus one
            monday = _f("TRUNC", x.copy(), exp.Literal.string("IW"))
            pieces.append(_f("TO_CHAR", exp.Paren(this=exp.Add(this=exp.Sub(this=_f("TRUNC", x.copy()), expression=monday), expression=exp.Literal.number(1)))))
        elif part.startswith("%") and part[1] in STRFTIME:
            pieces.append(_f("TO_CHAR", x.copy(), exp.Literal.string(STRFTIME[part[1]]), exp.Literal.string("NLS_DATE_LANGUAGE=ENGLISH")))
        else:
            pieces.append(exp.Literal.string(part.replace("%%", "%")))
    out = pieces[0] if pieces else exp.Literal.string("")
    for p in pieces[1:]:
        out = exp.DPipe(this=out, expression=p)
    if len(pieces) == 1:
        return exp.Paren(this=out)
    return exp.Case(ifs=[exp.If(this=exp.Not(this=exp.Is(this=x.copy(), expression=exp.Null())), true=out)])        # `||` passes over a NULL: '-' of no date
