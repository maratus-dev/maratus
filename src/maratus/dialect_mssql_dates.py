"""The rules of SQL Server's statement for dates and times (dialect_mssql.py holds the others, dialect_parts_tables.py the parts
of a date): strftime and the dialect's own functions in T-SQL's words, and dates moved by DATEADD (`x + INTERVAL ...`, a whole number
of days added to a date), which T-SQL adds to a DATETIME only."""
from __future__ import annotations

from sqlglot import exp

from .dialect_mssql_plans import _unparen
from .sqltree import sql_type
from .walks import on

NAMED = {"__datediff_big_second": ("DATEDIFF_BIG", "SECOND"), "__datetrunc_iso_week": ("DATETRUNC", "ISO_WEEK")}


@on(exp.Anonymous)
def _moments(node: exp.Expr) -> exp.Expr:
    """A model's date or moment (SqlServer.moment): a whole number of days added in it with DATEADD (`started_on + 30`)."""
    if not (isinstance(node, exp.Anonymous) and node.name.lower() == "__moment"):
        return node
    def days(e: exp.Expr) -> exp.Expr:
        if isinstance(e, (exp.Add, exp.Sub)) and _is_int(e.expression) and not isinstance(e.this, exp.Interval):
            return _add("DAY", exp.Neg(this=e.expression.copy()) if isinstance(e, exp.Sub) else e.expression.copy(), e.this.copy())
        return e
    return exp.Paren(this=node.expressions[0].copy().transform(days, copy=False))


@on(exp.Anonymous)
def _named_functions(node: exp.Expr) -> exp.Expr:
    """Functions of the dialect's own written as DuckDB SQL can hold them (__datediff_big_second(a, b))."""
    if isinstance(node, exp.Anonymous) and node.name.lower() in NAMED:
        name, unit = NAMED[node.name.lower()]
        return exp.Anonymous(this=name, expressions=[exp.var(unit), *(a.copy() for a in node.expressions)])
    return node


# strftime's codes as FORMAT has them (.NET, in English); %u (ISO day of the week, Monday 1) and %j are numbers of DATEPART
FORMATS = {"%Y": "yyyy", "%m": "MM", "%d": "dd", "%H": "HH", "%M": "mm", "%S": "ss", "%a": "ddd", "%A": "dddd", "%b": "MMM",
           "%B": "MMMM", "%y": "yy", "%f": "ffffff"}


def _part(unit: str, x: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this="DATEPART", expressions=[exp.var(unit), x.copy()])


def _iso_weekday(x: exp.Expr) -> exp.Expr:
    """1 Monday .. 7 Sunday, whatever the session's DATEFIRST (DATEPART's weekday counts from it)."""
    shifted = exp.Add(this=exp.Add(this=_part("WEEKDAY", x), expression=exp.var("@@DATEFIRST")), expression=exp.Literal.number(5))
    return exp.Paren(this=exp.Add(this=exp.Mod(this=exp.Paren(this=shifted), expression=exp.Literal.number(7)), expression=exp.Literal.number(1)))


@on(exp.StartsWith, exp.TimeToStr)
def _texts_of(node: exp.Expr) -> exp.Expr:
    """starts_with and strftime in T-SQL."""
    if isinstance(node, exp.StartsWith):
        return _starts_with(node.this, node.expression)
    if isinstance(node, exp.TimeToStr) and isinstance(f := node.args.get("format"), exp.Literal):
        return _strftime(node.this, f.this)
    return node


def _starts_with(x: exp.Expr, prefix: exp.Expr) -> exp.Expr:
    """starts_with(x, prefix): x LIKE the prefix with its wildcards escaped, when it is a text; else the first characters
    of x (LEN leaves out trailing spaces: DATALENGTH counts bytes, so the prefix is measured with a character after it)."""
    if isinstance(prefix, exp.Literal) and prefix.is_string:
        escaped = "".join(f"[{c}]" if c in "%_[" else c for c in prefix.this)
        return exp.Like(this=x.copy(), expression=exp.Literal.string(escaped + "%"))
    n = exp.Sub(this=exp.func("LEN", exp.Add(this=prefix.copy(), expression=exp.Literal.string("."))), expression=exp.Literal.number(1))
    return exp.EQ(this=exp.func("LEFT", x.copy(), n), expression=prefix.copy())


def _strftime(x: exp.Expr, fmt: str) -> exp.Expr:
    """strftime(x, fmt) as text made of pieces: FORMAT of each code (FORMAT's own format would read the text between
    them as codes too), the text between them as it is; empty when x is."""
    pieces: list[exp.Expr] = []
    i = 0
    while i < len(fmt):
        code = fmt[i:i + 2]
        if code in FORMATS:
            pieces.append(exp.Anonymous(this="FORMAT", expressions=[x.copy(), exp.Literal.string(FORMATS[code]), exp.Literal.string("en-US")]))
        elif code == "%u":
            pieces.append(exp.cast(_iso_weekday(x), sql_type("VARCHAR(1)")))
        elif code == "%j":
            pieces.append(exp.Anonymous(this="FORMAT", expressions=[_part("DAYOFYEAR", x), exp.Literal.string("000")]))
        elif code == "%%":
            pieces.append(exp.Literal.string("%"))
        else:
            assert not code.startswith("%") or len(code) < 2, f"strftime's {code} is not written for SQL Server"
            pieces.append(exp.Literal.string(fmt[i]))
            i += 1
            continue
        i += 2
    out = pieces[0] if pieces else exp.Literal.string("")
    for p in pieces[1:]:
        out = exp.Add(this=out, expression=p)
    return exp.Case(ifs=[exp.If(this=exp.Is(this=x.copy(), expression=exp.Null()), true=exp.Null())], default=out)


@on(exp.Add, exp.Sub, exp.Cast)
def _dateadd(node: exp.Expr) -> exp.Expr:
    """`x + INTERVAL n unit` (and minus) as DATEADD(unit, n, x); `CAST(x + n AS DATE)`, a number of days added to a date
    (DuckDB adds days to a date, T-SQL only to a DATETIME), as DATEADD(DAY, n, x)."""
    if isinstance(node, (exp.Add, exp.Sub)):
        iv, x = (node.expression, node.this) if isinstance(node.expression, exp.Interval) else (node.this, node.expression)
        if isinstance(iv, exp.Interval) and not isinstance(x, exp.Interval) and (isinstance(node, exp.Add) or iv is node.expression):
            amount, unit = _interval(iv)
            return _add(unit, exp.Neg(this=exp.Paren(this=amount)) if isinstance(node, exp.Sub) else amount, x.copy())
    if isinstance(node, exp.Cast) and node.to.is_type(exp.DType.DATE) and isinstance(inner := _unparen(node.this), (exp.Add, exp.Sub)):
        a, b = inner.this, inner.expression
        if not isinstance(a, exp.Interval) and not isinstance(b, exp.Interval):
            n = exp.Neg(this=exp.Paren(this=b.copy())) if isinstance(inner, exp.Sub) else b.copy()
            return exp.Cast(this=_add("DAY", n, a.copy()), to=node.to.copy())
    return node


def _interval(iv: exp.Interval) -> tuple[exp.Expr, str]:
    """The amount and the unit of an interval: INTERVAL '3' DAY, INTERVAL (x * 3) MONTH, INTERVAL '3 day'."""
    unit = iv.text("unit").upper()
    amount = iv.this
    if not unit and isinstance(amount, exp.Literal):             # '3 day' unparsed
        n, _, u = amount.this.partition(" ")
        amount, unit = exp.Literal.number(n), u.upper()
    elif isinstance(amount, exp.Literal) and amount.is_string:
        amount = exp.Literal.number(amount.this)
    return amount.copy(), unit.rstrip("S")


def _add(unit: str, n: exp.Expr, x: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this="DATEADD", expressions=[exp.var(unit), n, x])


def _is_date(e: exp.Expr) -> bool:
    """The expression is a date or a time by its form: a CAST to one, DATEADD, DATETRUNC."""
    e = _unparen(e)
    return (isinstance(e, exp.Cast) and e.to.is_type(*exp.DataType.TEMPORAL_TYPES)
            or isinstance(e, exp.Anonymous) and e.name.upper() in ("DATEADD", "DATETRUNC") or isinstance(e, (exp.DateTrunc, exp.TimestampTrunc)))


@on(exp.Add, exp.Sub, exp.Coalesce, exp.Least, exp.Greatest, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Between)
def _date_offsets(node: exp.Expr) -> exp.Expr:
    """A whole number of days added to a date in a model's SQL (`ended_on - 1`), where it stands next to a date: in a
    coalesce, least, greatest or a comparison with one. DuckDB adds days to a date, T-SQL only to a DATETIME."""
    if isinstance(node, (exp.Add, exp.Sub)) and _is_date(node.this) and _is_int(node.expression):      # DATE '2026-03-20' - 6
        return _add("DAY", exp.Neg(this=node.expression.copy()) if isinstance(node, exp.Sub) else node.expression.copy(), node.this.copy())
    if isinstance(node, exp.Sub) and isinstance(b := _unparen(node.expression), exp.Cast) and b.to.is_type(exp.DType.DATE):      # the days between two dates
        return exp.Anonymous(this="DATEDIFF", expressions=[exp.var("DAY"), b.copy(), node.this.copy()])
    if not isinstance(node, (exp.Coalesce, exp.Least, exp.Greatest, exp.EQ, exp.NEQ, exp.LT, exp.LTE, exp.GT, exp.GTE, exp.Between)):
        return node
    operands = ([node.this, *node.expressions] if isinstance(node, (exp.Coalesce, exp.Least, exp.Greatest))
                else [node.this, node.args["low"], node.args["high"]] if isinstance(node, exp.Between) else [node.this, node.expression])
    if not any(_is_date(o) for o in operands):
        return node
    for o in operands:
        inner = _unparen(o)
        if isinstance(inner, (exp.Add, exp.Sub)) and _is_int(inner.expression) and not _is_date(inner.expression):
            n = exp.Neg(this=inner.expression.copy()) if isinstance(inner, exp.Sub) else inner.expression.copy()
            inner.replace(_add("DAY", n, inner.this.copy()))
    return node


def _is_int(e: exp.Expr) -> bool:
    e = _unparen(e)
    return isinstance(e, exp.Literal) and not e.is_string and e.this.lstrip("-").isdigit() or isinstance(e, exp.Neg) and _is_int(e.this)
