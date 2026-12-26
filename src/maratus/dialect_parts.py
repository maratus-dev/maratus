"""Parts of dates and times in a model's SQL, which is DuckDB's: on every database DuckDB's number, or a refusal when the request is compiled
(docs/design/date-parts.md, "In a model's own SQL"). A part is written in many ways (hour(x), date_part('hour', x), extract(hrs FROM x)); all of them are
one part here, and a database has one table of the parts, in its own words, from its documentation (dialect_parts_tables.py). What follows from other
parts (a decade from the year) is written once, in DuckDB's SQL, for the databases whose table has not the part."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Literal, NoReturn, cast, get_args

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect

from .errors import Conflict
from .sqltree import sql_type
from .walks import rewritten

Unit = Literal["year", "quarter", "month", "week", "day", "hour", "minute", "second", "millisecond", "microsecond", "decade", "century", "millennium",
               "dow", "isodow", "doy", "isoyear", "yearweek", "epoch", "julian"]
Part = Unit | Literal["nanosecond", "epoch_ms", "epoch_us", "epoch_ns", "dayname", "monthname", "last_day"]        # those DuckDB has as functions alone
UNITS: frozenset[str] = frozenset(get_args(Unit))

# DuckDB's other names of a unit, in date_part, extract, date_trunc and date_diff alike (tests/test_model_parts.py asks DuckDB for each)
ALIASES: dict[str, Unit] = {
    **dict.fromkeys(("years", "yr", "yrs", "y"), "year"), "quarters": "quarter", **dict.fromkeys(("months", "mon", "mons"), "month"),
    **dict.fromkeys(("weeks", "w", "weekofyear"), "week"), **dict.fromkeys(("days", "d", "dayofmonth"), "day"),
    **dict.fromkeys(("hours", "hr", "hrs", "h"), "hour"), **dict.fromkeys(("minutes", "min", "mins", "m"), "minute"),
    **dict.fromkeys(("seconds", "sec", "secs", "s"), "second"),
    **dict.fromkeys(("milliseconds", "ms", "msec", "msecs", "msecond", "mseconds"), "millisecond"),
    **dict.fromkeys(("microseconds", "us", "usec", "usecs", "usecond", "useconds"), "microsecond"),
    **dict.fromkeys(("decades", "dec", "decs"), "decade"), **dict.fromkeys(("centuries", "cent", "c"), "century"),
    **dict.fromkeys(("millennia", "millenniums", "millenium", "mil", "mils"), "millennium"),
    **dict.fromkeys(("weekday", "dayofweek"), "dow"), "dayofyear": "doy"}

KINDS: dict[type[exp.Expr], Part] = {
    exp.Year: "year", exp.Quarter: "quarter", exp.Month: "month", exp.Week: "week", exp.WeekOfYear: "week", exp.Day: "day", exp.DayOfMonth: "day",
    exp.Hour: "hour", exp.Minute: "minute", exp.Second: "second", exp.DayOfWeek: "dow", exp.DayOfWeekIso: "isodow", exp.DayOfYear: "doy",
    exp.TimeToUnix: "epoch", exp.Dayname: "dayname", exp.Monthname: "monthname", exp.LastDay: "last_day"}
FUNCTIONS: dict[str, Part] = {n: n for n in ("millisecond", "microsecond", "nanosecond", "decade", "century", "millennium", "isoyear", "yearweek", "julian",
                                             "epoch_us", "epoch_ns")}      # those sqlglot has no class for
NEVER = {"era": "every year since 1 is of era 1: write 1", **dict.fromkeys(("timezone", "timezone_hour", "timezone_minute"),
         "the offset of a zone is no part of a time read by its clock: list the column in its table's `zoned`, and write the offset you mean")}

# a part that follows from others, in DuckDB's SQL
PARTS_OF_PARTS: dict[Part, str] = {
    "dow": "isodow({x}) % 7", "yearweek": "isoyear({x}) * 100 + week({x})", "decade": "year({x}) // 10",
    "century": "(year({x}) - 1) // 100 + 1", "millennium": "(year({x}) - 1) // 1000 + 1",
    "millisecond": "microsecond({x}) // 1000", "nanosecond": "microsecond({x}) * 1000",        # the seconds of the minute are in them, as DuckDB counts
    "epoch": "epoch_us({x}) / 1000000", "epoch_ns": "epoch_us({x}) * 1000", "epoch_ms": "CAST(round(epoch_us({x}) / 1000) AS BIGINT)",
    "julian": "epoch_us({x}) / 86400000000 + 2440588"}
# date_trunc and date_diff read some units as another
STEPS: dict[Unit, Unit] = {"dow": "day", "isodow": "day", "doy": "day", "julian": "day", "yearweek": "week", "epoch": "second"}
LONG: tuple[tuple[Unit, int], ...] = (("decade", 10), ("century", 100), ("millennium", 1000))         # years; date_trunc starts them at 2020, 2000, 2000
STARTS_OF_STARTS: dict[Unit, str] = {"isoyear": "date_trunc('week', {x}) - to_weeks(week({x}) - 1)",
                                     **{u: f"date_trunc('year', {{x}}) - to_years(year({{x}}) % {n})" for u, n in LONG}}
BETWEEN_OF_PARTS: dict[Unit, str] = {
    "microsecond": "epoch_us({b}) - epoch_us({a})", "millisecond": "floor(epoch_us({b}) / 1000) - floor(epoch_us({a}) / 1000)",
    "week": "date_diff('day', {a}, {b}) // 7",          # whole weeks of days, not the Mondays between (DuckDB 2.0)
    "month": "(year({b}) - year({a})) * 12 + month({b}) - month({a})", "quarter": "(year({b}) - year({a})) * 4 + quarter({b}) - quarter({a})",
    "year": "year({b}) - year({a})", "isoyear": "isoyear({b}) - isoyear({a})",
    **{u: f"year({{b}}) // {n} - year({{a}}) // {n}" for u, n in LONG}}
MICROSECONDS: dict[Unit, int] = {"microsecond": 1, "millisecond": 1_000, "second": 1_000_000, "minute": 60_000_000, "hour": 3_600_000_000,
                                 "day": 86_400_000_000, "week": 604_800_000_000}
MONTHS: dict[Unit, int] = {"month": 1, "quarter": 3, "year": 12, **{u: 12 * n for u, n in LONG}}
ROUND_OF: dict[Part, int] = {"hour": 24, "minute": 60, "second": 60, "millisecond": 60_000, "microsecond": 60_000_000}      # of a length of time


@dataclass(frozen=True, slots=True)
class PartTable:
    """The parts of dates in one database's SQL. In a text {x} is the date or time, {t} the same as a time (`timed` of it, unless it is one by its form),
    {a} and {b} (as times: {ta}, {tb}) the two ends of date_diff. A unit without a text is written as sqlglot and the dialect's rules write it; one that is
    missing is made of other parts."""
    timed: str
    parts: Mapping[Part, str]
    starts: Mapping[Unit, str | None]
    between: Mapping[Unit, str | None]
    of_ms: str                              # the time so many milliseconds after 1970
    instant: str | None = None              # epoch's {u}: the instant whose UTC clock is read, where a time without a zone would be read in the session's
    instant_of_time: str | None = None      # ... of what is a time without a zone by its form
    lengths: bool = field(default=False)    # a - b of two times is a length of time that has parts, as DuckDB's


_KINDS: tuple[type[exp.Expr], ...] = (exp.Extract, exp.Anonymous, exp.UnixToTime, exp.TimestampTrunc, exp.DateTrunc, exp.DateDiff, *KINDS)


def parts_written(tree: exp.Expr, table: PartTable, write: str | type[_Dialect]) -> exp.Expr:
    """The tree, in DuckDB's SQL, with every part of a date in the database's."""
    return rewritten(tree, _Writer(table, write).rule, *_KINDS)


@dataclass(frozen=True, slots=True)
class _Writer:
    table: PartTable
    write: str | type[_Dialect]

    def rule(self, n: exp.Expr) -> exp.Expr:
        match n:
            case exp.TimestampTrunc() | exp.DateTrunc():
                return self.start(n, _step(n, n.text("unit")))
            case exp.DateDiff():
                return self.between(n, _step(n, n.text("unit") or "day"))
            case exp.UnixToTime():
                return self.milliseconds(n)
            case exp.Anonymous() if n.name.lower() in ("date_sub", "datesub") and len(n.expressions) == 3:
                return self.whole(n, *n.expressions)
            case _:
                found = _part(n)
                return n if found is None else self.part(*found)

    def part(self, part: Part, x: exp.Expr) -> exp.Expr:
        if part in ("epoch", "epoch_us", "epoch_ms", "epoch_ns") and isinstance(x.unnest(), (exp.TimestampTrunc, exp.DateTrunc)):
            x = exp.cast(x, sql_type("TIMESTAMP"))              # date_trunc of a day is no day in DuckDB, elsewhere a day or an instant
        if not self.table.lengths and (ends := _length(x)) is not None:
            a, b = ends
            if part == "epoch":
                return self.duckdb("date_diff('microsecond', {b}, {a}) / 1000000", a=a, b=b)
            if part in ROUND_OF:
                return self.duckdb(f"date_sub('{part}', {{b}}, {{a}}) % {ROUND_OF[part]}", a=a, b=b)
        if (text := self.table.parts.get(part)) is not None:
            return self.native(text, x=x)
        return self.duckdb(PARTS_OF_PARTS[part], x=x)

    def start(self, n: exp.Expr, unit: Unit) -> exp.Expr:
        if unit not in self.table.starts:
            return self.duckdb(STARTS_OF_STARTS[unit], x=n.this)
        if (text := self.table.starts[unit]) is not None:
            return self.native(text, x=n.this)
        n.set("unit", exp.Literal.string(unit.upper()) if isinstance(n, exp.DateTrunc) else exp.var(unit.upper()))
        return n

    def between(self, n: exp.Expr, unit: Unit) -> exp.Expr:
        a, b = n.expression, n.this
        if unit not in self.table.between:
            return self.duckdb(BETWEEN_OF_PARTS[unit], a=a, b=b)
        if (text := self.table.between[unit]) is not None:
            return self.native(text, a=a, b=b)
        n.set("unit", exp.var(unit.upper()))
        return n

    def whole(self, n: exp.Expr, name: exp.Expr, a: exp.Expr, b: exp.Expr) -> exp.Expr:
        """date_sub(unit, a, b): the whole units that passed, of the microseconds between."""
        unit = _step(n, _written(n, name))
        if unit in MICROSECONDS:
            return self.duckdb("date_diff('microsecond', {a}, {b})" + (f" // {MICROSECONDS[unit]}" if unit != "microsecond" else ""), a=a, b=b)
        if unit not in MONTHS:
            _refuse(n, f"whole units of {unit!r} that passed: count them in years or in weeks")
        # the months begun, one fewer where the last has not passed; from the earlier end, whose day a shorter month cuts, as DuckDB counts
        passed = "(date_diff('month', {%s}, {%s}) - CASE WHEN {%s} + to_months(CAST(date_diff('month', {%s}, {%s}) AS INTEGER)) > {%s} THEN 1 ELSE 0 END)" + (
            f" // {MONTHS[unit]}" if unit != "month" else "")
        return self.duckdb(f"CASE WHEN {{a}} <= {{b}} THEN {passed % tuple('abaabb')} WHEN {{a}} > {{b}} THEN -({passed % tuple('babbaa')}) END", a=a, b=b)

    def milliseconds(self, n: exp.UnixToTime) -> exp.Expr:
        """epoch_ms(x) is two functions in DuckDB: a number's time and a time's number."""
        if n.text("scale") != "3":              # make_timestamp, to_timestamp
            return n
        x = n.this.unnest()
        if _is_time(x) or isinstance(x, exp.Cast) and x.to.is_type(exp.DType.DATE, exp.DType.TIMESTAMPTZ) or isinstance(x, (exp.TimestampTrunc, exp.DateTrunc)):
            return self.part("epoch_ms", n.this)
        if _is_number(x):
            return self.native(self.table.of_ms, x=n.this)
        _refuse(n, "epoch_ms gives the time of a number and the number of a time, and nothing here says which: write epoch_ms(CAST(x AS BIGINT)) for a "
                   "number of milliseconds, epoch_ms(CAST(x AS TIMESTAMP)) for a time")

    def native(self, text: str, **args: exp.Expr) -> exp.Expr:
        """A text of the table with the arguments in it, their own parts written too."""
        for k, x in args.items():
            of_time = _is_time(x)
            text = text.replace("{t" + (k if k != "x" else "") + "}", f"{{{k}}}" if of_time else self.table.timed.replace("{x}", f"{{{k}}}"))
            if "{u}" in text:
                instant = self.table.instant_of_time if of_time else self.table.instant
                assert instant is not None
                text = text.replace("{u}", instant.replace("{x}", f"{{{k}}}"))
        return _filled(_as_written(text, self.write), {k: rewritten(x.copy(), self.rule, *_KINDS) for k, x in args.items()})

    def duckdb(self, text: str, **args: exp.Expr) -> exp.Expr:
        """A text in DuckDB's SQL with the arguments in it, then written for the database."""
        return exp.paren(rewritten(_filled(_parsed(text, "duckdb"), args), self.rule, *_KINDS), copy=False)



@lru_cache(maxsize=512)
def _parsed(text: str, read: str | type[_Dialect]) -> exp.Expr:
    return sqlglot.parse_one(text.replace("{", "zpa__").replace("}", ""), read=read)


@lru_cache(maxsize=512)
def _as_written(text: str, read: str | type[_Dialect]) -> exp.Expr:
    """A text of a table, its functions and their words (DATEPART(ISO_WEEK, ...)) as they stand there: sqlglot would read TO_CHAR's formats and T-SQL's
    dates as its own and write them another way."""
    def back(n: exp.Expr) -> exp.Expr:
        if isinstance(n, exp.Anonymous):
            n.set("this", n.name.removeprefix("zfn__"))
        return exp.var(n.name) if isinstance(n, exp.Column) and not n.name.startswith("zpa__") else n
    marked = re.sub(r"'(?:[^']|'')*'|(?<!AS )\b(?!CAST\b|EXTRACT\b)([A-Za-z_]\w*)\(", lambda m: m[0] if m[1] is None else f"zfn__{m[1]}(", text)      # not in a text: 'Decimal(18, 2)'
    return rewritten(_parsed(marked, read).copy(), back, exp.Anonymous, exp.Column)


def _filled(text: exp.Expr, args: Mapping[str, exp.Expr]) -> exp.Expr:
    def put(c: exp.Expr) -> exp.Expr:
        if not (isinstance(c, exp.Column) and c.name.startswith("zpa__")):
            return c
        x = args[c.name[5:]].copy()
        inside = isinstance(c.parent, (exp.Binary, exp.Unary, exp.Cast)) and isinstance(x, (exp.Binary, exp.Unary, exp.Between, exp.In)) and not isinstance(x, exp.Paren)
        return exp.paren(x, copy=False) if inside else x
    return rewritten(text.copy(), put, exp.Column)


def _part(n: exp.Expr) -> tuple[Part, exp.Expr] | None:
    """The part of a date a node takes, and of what; None for anything else."""
    if type(n) in KINDS:
        return KINDS[type(n)], n.this
    if isinstance(n, exp.Extract):
        return _unit(n, n.name), n.expression
    if not isinstance(n, exp.Anonymous):
        return None
    name, args = n.name.lower(), n.expressions
    if name in ("date_part", "datepart") and len(args) == 2:
        return _unit(n, _written(n, args[0])), args[1]
    if len(args) == 1 and name in NEVER:
        _refuse(n, NEVER[name])
    return (FUNCTIONS[name], args[0]) if len(args) == 1 and name in FUNCTIONS else None


def _unit(n: exp.Expr, name: str) -> Unit:
    word = name.lower()
    if word in NEVER:
        _refuse(n, NEVER[word])
    if word in ALIASES:
        return ALIASES[word]
    if word not in UNITS:
        _refuse(n, f"DuckDB has no part of a date called {name.lower()!r}: one of {', '.join(sorted(UNITS))}")
    return cast(Unit, word)


def _step(n: exp.Expr, name: str) -> Unit:
    unit = _unit(n, name)
    return STEPS.get(unit, unit)


def _written(n: exp.Expr, unit: exp.Expr) -> str:
    if not (isinstance(unit, exp.Literal) and unit.is_string):
        _refuse(n, "the part is to be written out, one in a call: date_part('month', x); several, or one the row chooses, are a call each (in a CASE)")
    return unit.name


def _refuse(n: exp.Expr, why: str) -> NoReturn:
    raise Conflict(f"{n.sql(dialect='duckdb', normalize_functions=False)} in the model's SQL is not translated from DuckDB's to the other databases: {why}")


def _is_time(x: exp.Expr) -> bool:
    """A time without a zone by its form: a cast to one, or one moved by an interval."""
    x = x.unnest()
    if isinstance(x, (exp.Add, exp.Sub)):
        return _is_time(x.this) and _moves(x.expression)
    return isinstance(x, exp.Cast) and x.to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ, exp.DType.DATETIME)


def _is_number(x: exp.Expr) -> bool:
    x = x.unnest()
    if isinstance(x, (exp.Mul, exp.Div, exp.IntDiv, exp.Mod, exp.Round, exp.Floor, exp.Ceil, exp.Neg)):
        return True
    if isinstance(x, (exp.Add, exp.Sub)):
        return _is_number(x.this) or _is_number(x.expression)
    return isinstance(x, exp.Literal) and not x.is_string or isinstance(x, exp.Cast) and x.to.is_type(*exp.DataType.NUMERIC_TYPES)


def _moves(x: exp.Expr) -> bool:
    """A length of time by its form: an interval, a number of them, to_days(n) and its kin."""
    x = x.unnest()
    return (isinstance(x, (exp.Interval, exp.ToDays)) or isinstance(x, exp.Mul) and (_moves(x.this) or _moves(x.expression))
            or isinstance(x, exp.Anonymous) and x.name.lower().startswith("to_"))


def _length(x: exp.Expr) -> tuple[exp.Expr, exp.Expr] | None:
    """The two times of `a - b`: hours, minutes and seconds are taken of a length of time then, not of a time."""
    x = x.unnest()
    return (x.this, x.expression) if isinstance(x, exp.Sub) and not _moves(x.expression) and not _is_number(x.expression) else None
