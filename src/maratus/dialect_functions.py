"""DuckDB's functions of a model's own SQL that another database has not, or has under the same name with another answer: a date made of numbers, a text read
as a date by a format, a number of hours added to a day, a clock moved from zone to zone, a part of a text, a replaced pattern (its first match only, unless
'g'), a text cast to a number where it is one. Written before the parts of dates are (dialect_parts.py), which they may hold; the SQL of a database stands in
its table below, from its documentation. DuckDB's own statements are not touched."""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect as _Dialect

from .dialect_dates_of_text import STYLES, parse_format
from .dialect_parts import _as_written, _filled, _is_time, _parsed
from .errors import Conflict
from .sqltree import sql_type
from .walks import rewritten

Of = Literal["make_date", "replace_first", "replace_all", "right", "left", "split_part", "lpad", "rpad", "length", "repeat", "ends_with", "extracted", "log10", "log2", "lower", "upper", "reverse", "ln"]
Short = Literal["hour", "minute", "second"]
SHORT: dict[str, Short] = {"to_hours": "hour", "to_minutes": "minute", "to_seconds": "second"}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December")
KINDS: tuple[type[exp.Expr], ...] = (exp.Anonymous, exp.StrToTime, exp.DateFromParts, exp.RegexpReplace, exp.Right, exp.Left, exp.SplitPart, exp.Pad, exp.Length,
                                     exp.TryCast, exp.Add, exp.Sub, exp.Substring, exp.Contains, exp.EndsWith, exp.Repeat, exp.RegexpExtract, exp.RegexpLike, exp.RegexpFullMatch,
                                     exp.Log, exp.Ln, exp.IsNan, exp.ILike, exp.Cast, exp.Sign, exp.BitwiseAnd, exp.ConcatWs, exp.Reverse, exp.TimestampFromParts, exp.TimeToStr)
JOINED: tuple[type[exp.Expr], ...] = (exp.DPipe, exp.Concat)
COMPARED: tuple[type[exp.Expr], ...] = (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.In, exp.Between, exp.Like)
WHOLE_TEXT = "__text"        # of a column in Oracle: written by its generator (sqlglot reads no JSON_ARRAY(... RETURNING ...))
DIRECTIVE = re.compile(r"%-?.")
DIGITS = {"%Y": 4, "%m": 2, "%d": 2, "%H": 2, "%M": 2, "%S": 2}            # the directives that are a number of so many digits
SHOWN = {*DIGITS, "%B", "%b", "%A", "%a", "%j", "%y", "%u", "%G", "%V", "%%"}       # the directives of strftime every database writes; some write more:
SHOWN_TOO: dict[str, set[str]] = {"postgres": {"%-d", "%-m", "%-H", "%I"}, "trino": {"%-d", "%-m", "%-H", "%I", "%p", "%f"}, "clickhouse": {"%I", "%p"}, "oracle": {"%I", "%p"}}
NAMED = {"%B": MONTHS, "%b": tuple(m[:3] for m in MONTHS)}


@dataclass(frozen=True, slots=True)
class Functions:
    """One database's functions, in its own SQL; one that is missing is written as sqlglot writes it."""
    name: Literal["postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"]
    texts: Mapping[Of, str]
    asks_valid: bool = True         # PostgreSQL 16 and later say whether a text is a value of a type (pg_input_is_valid); before, its form does (_tried_postgres)


def functions_written(tree: exp.Expr, table: Functions, write: str | type[_Dialect]) -> exp.Expr:
    return rewritten(tree, _Writer(table, write).rule, *_kinds(table.name))


def _kinds(name: str) -> tuple[type[exp.Expr], ...]:
    return KINDS + (JOINED if name in ("oracle", "mssql") else ()) + (COMPARED if name == "oracle" else ()) + (
        (exp.Lower, exp.Upper) if name == "clickhouse" else ()) + ((exp.IntDiv,) if name == "clickhouse" else ())


@dataclass(frozen=True, slots=True)
class _Writer:
    table: Functions
    write: str | type[_Dialect]

    def rule(self, n: exp.Expr) -> exp.Expr:
        match n:
            case exp.EQ() | exp.NEQ() | exp.GT() | exp.GTE() | exp.LT() | exp.LTE() | exp.In() | exp.Between() | exp.Like():
                return _of_empty_text(n)
            case exp.ConcatWs() if self.table.name == "oracle":
                first, *rest = (self.as_text(x) if _to_write(x) else self.inside(x) for x in n.expressions)
                parts = [exp.Case(ifs=[exp.If(this=exp.Not(this=exp.Is(this=x, expression=exp.Null())), true=exp.DPipe(this=first.copy(), expression=x.copy()))]) for x in rest]
                whole = parts[0] if len(parts) == 1 else exp.Paren(this=exp.DPipe(this=parts[0], expression=parts[1]))
                for p in parts[2:]:
                    whole = exp.Paren(this=exp.DPipe(this=whole, expression=p))
                return _call("SUBSTR", whole, exp.Add(this=_call("LENGTH", first), expression=exp.Literal.number(1)))
            case exp.ConcatWs() if self.table.name == "clickhouse":        # an empty part is left out with its separator
                names = [f"x{i}" for i in range(len(n.expressions) - 1)]
                parts_of = ", ".join(f"CAST({{{name}}} AS Nullable(String))" for name in names)
                return self.text(f"arrayStringConcat(arrayMap(v -> assumeNotNull(v), arrayFilter(v -> isNotNull(v), [{parts_of}])), {{by}})", by=n.expressions[0],
                                 **dict(zip(names, n.expressions[1:], strict=True)))
            case exp.DPipe() if self.table.name == "oracle":
                return self.piped(n)
            case exp.DPipe() | exp.Concat() if self.table.name in ("oracle", "mssql"):
                self.joined(n)
                return n
            case exp.Cast() if self.table.name in ("oracle", "mssql") and type(n) is exp.Cast and n.to.is_type(*exp.DataType.TEXT_TYPES) and isinstance(n.this.unnest(), exp.Column):
                return self.as_text(n.this)
            case exp.Cast() if self.table.name == "oracle" and type(n) is exp.Cast and n.to.is_type(exp.DType.DATE, exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ) and _is_text(n.this):
                x = self.inside(n.this)         # a cast there reads a text by the session's format
                if n.to.is_type(exp.DType.DATE):
                    return _call("TO_DATE", _call("SUBSTR", x, exp.Literal.number(1), exp.Literal.number(10)), exp.Literal.string("YYYY-MM-DD"))
                return _call("TO_TIMESTAMP", _call("REPLACE", x, exp.Literal.string("T"), exp.Literal.string(" ")), exp.Literal.string("YYYY-MM-DD HH24:MI:SS.FF6"))
            case exp.Add() | exp.Sub():
                return self.moved(n)
            case exp.DateFromParts():
                return self.native(n, "make_date", y=n.args["year"], m=n.args["month"], d=n.args["day"])
            case exp.StrToTime():
                return self.parsed(n, n.this, n.args["format"], strict=True)
            case exp.RegexpReplace():
                return self.replaced(n)
            case exp.Right():
                return self.native(n, "right", x=n.this, n=n.expression)
            case exp.Left():
                return self.native(n, "left", x=n.this, n=n.expression)
            case exp.Length():
                return self.native(n, "length", x=n.this)
            case exp.SplitPart():
                return self.native(n, "split_part", x=n.this, d=n.args["delimiter"], n=n.args["part_index"])
            case exp.Pad():
                return self.native(n, "lpad" if n.args.get("is_left") else "rpad", x=n.this, n=n.expression, p=n.args["fill_pattern"])
            case exp.Substring():
                return self.cut(n)
            case exp.Contains():
                return self.inside(exp.GT(this=exp.StrPosition(this=n.this.copy(), substr=n.expression.copy()), expression=exp.Literal.number(0)))
            case exp.EndsWith():
                return self.native(n, "ends_with", x=n.this, p=n.expression)
            case exp.Repeat():
                return self.native(n, "repeat", x=n.this, n=n.args["times"])
            case exp.RegexpExtract() if self.table.name == "pg_duckdb":
                raise Conflict(f"{n.sql(dialect='duckdb', normalize_functions=False)} in the model's SQL is not translated from DuckDB's to pg_duckdb, which has no such function: write "
                               "regexp_replace with the rest of the text in the pattern")
            case exp.RegexpExtract():
                return self.native(n, "extracted", x=n.this, p=n.expression, g=n.args.get("group") or exp.Literal.number(0))
            case exp.RegexpFullMatch() if isinstance(n.expression, exp.Literal):
                return self.inside(exp.RegexpLike(this=n.this.copy(), expression=exp.Literal.string(f"^(?:{n.expression.name})$"), flag=n.args.get("options")))
            case exp.RegexpLike() if self.table.name in ("trino", "clickhouse") and isinstance(flag := n.args.get("flag"), exp.Literal):
                return exp.RegexpLike(this=self.inside(n.this), expression=_optioned(n.expression.copy(), flag.name))
            case exp.Log():
                return self.logarithm(n)
            case exp.IsNan() if self.table.name != "clickhouse":        # a NaN is no number equal to itself but in these, where it is the largest
                return self.inside(exp.EQ(this=n.this.copy(), expression=exp.cast(exp.Literal.string("NaN"), sql_type("DOUBLE")))) if self.table.name in (
                    "postgres", "pg_duckdb") else self.inside(exp.NEQ(this=n.this.copy(), expression=n.this.copy()))
            case exp.ILike() if self.table.name == "mssql":
                return exp.Like(this=exp.Lower(this=self.inside(n.this)), expression=exp.Lower(this=self.inside(n.expression)))
            case exp.TimestampFromParts() if self.table.name not in ("postgres", "pg_duckdb"):
                y, m, d, hour, minute, second = (n.args[k].copy() for k in ("year", "month", "day", "hour", "min", "sec"))
                day = exp.cast(exp.DateFromParts(year=y, month=m, day=d), sql_type("TIMESTAMP"))
                return self.inside(day + exp.func("to_hours", hour) + exp.func("to_minutes", minute) + exp.func("to_seconds", second))
            case exp.TimeToStr():
                return self.shown(n)
            case exp.TryCast() if self.table.name == "oracle" and (tried := _tried_oracle(self.inside(n.this), n.to)) is not None:
                return tried
            case exp.Cast() if self.table.name == "mssql" and type(n) is exp.Cast and n.to.is_type(*exp.DataType.INTEGER_TYPES) and _may_have_a_fraction(n.this):
                exact = exp.cast(self.inside(n.this), sql_type("DECIMAL(38, 10)"))
                return exp.Cast(this=_call("ROUND", exact, exp.Literal.number(0)), to=n.to.copy())         # CAST cuts the fraction off there, DuckDB rounds
            case exp.Cast() if self.table.name == "clickhouse" and type(n) is exp.Cast and n.to.is_type(*exp.DataType.INTEGER_TYPES) and _may_have_a_fraction(n.this) and not isinstance(
                    n.parent, exp.UnixToTime):
                x = self.inside(n.this)                     # cut off there too, of a Decimal and a Float; a text is read as it is
                number = _call("toFloat64", x)
                rounded = exp.Mul(this=_call("sign", number), expression=_call("floor", exp.Add(this=_call("abs", number.copy()), expression=exp.Literal.number("0.5"))))
                by_type = _call("match", _call("toTypeName", x.copy()), exp.Literal.string("Decimal|Float"))
                return exp.Case(ifs=[exp.If(this=by_type, true=exp.Cast(this=rounded, to=n.to.copy()))], default=exp.Cast(this=x.copy(), to=n.to.copy()))
            case exp.TryCast() if self.table.name == "clickhouse" and (text := _tried_clickhouse(n.to)) is not None:
                return self.text(text, x=n.this)
            case exp.TryCast() if self.table.name in ("postgres", "pg_duckdb"):
                return _tried_postgres(self.inside(n.this), n.to, self.table.name == "pg_duckdb", self.table.asks_valid) or n
            case exp.IntDiv():
                return self.divided(n)
            case exp.Lower():
                return self.native(n, "lower", x=n.this)
            case exp.Upper():
                return self.native(n, "upper", x=n.this)
            case exp.Ln():
                return self.native(n, "ln", x=n.this)
            case exp.Sign() if self.table.name == "oracle":                 # 1 of a BINARY_DOUBLE that is 0
                return self.inside(_filled(_as_duckdb("CASE WHEN {x} > 0 THEN 1 WHEN {x} < 0 THEN -1 WHEN {x} = 0 THEN 0 END"), {"x": n.this}))
            case exp.BitwiseAnd() if self.table.name in ("oracle", "clickhouse"):
                return _call("BITAND" if self.table.name == "oracle" else "bitAnd", self.inside(n.this), self.inside(n.expression))
            case exp.Reverse() if self.table.name == "clickhouse":
                return self.native(n, "reverse", x=n.this)
            case exp.Reverse() if self.table.name == "oracle":
                raise Conflict(f"{n.sql(dialect='duckdb', normalize_functions=False)} in the model's SQL is not translated from DuckDB's to oracle: its REVERSE turns the bytes round, "
                               "not the letters")
            case exp.RegexpLike() if self.table.name == "mssql" and (plain := _alternatives(n)) is not None:
                x = self.inside(n.this)
                likes: list[exp.Expr] = [exp.Like(this=x.copy(), expression=exp.Literal.string(p)) for p in plain]
                return exp.paren(exp.or_(*likes, copy=False), copy=False) if len(likes) > 1 else likes[0]
            case exp.Anonymous() if n.name.lower() == "try_strptime" and len(n.expressions) == 2:
                return self.parsed(n, n.expressions[0], n.expressions[1], strict=False)
        return n

    def inside(self, x: exp.Expr) -> exp.Expr:
        return rewritten(x.copy(), self.rule, *_kinds(self.table.name))

    def joined(self, n: exp.DPipe | exp.Concat) -> None:
        """A column put into a text: a day or a time is written by the session's format there, and loses its hours or its seconds ('29-FEB-24', 'Feb 29 2024 11:30PM'):
        two times were one key."""
        if isinstance(n, exp.Concat):
            n.set("expressions", [self.as_text(x) if _to_write(x) else x for x in n.expressions])
            return
        for side in ("this", "expression"):
            if _to_write(x := n.args[side]):
                n.set(side, self.as_text(x))

    def piped(self, n: exp.DPipe) -> exp.Expr:
        """a || b is empty in DuckDB when one of them is; Oracle's passes over a NULL, and 'x/' of a key without its second part was one key more."""
        parts = [self.as_text(x) if _to_write(x) else self.inside(x) for x in n.flatten()]
        whole = parts[0]
        for p in parts[1:]:
            whole = exp.DPipe(this=whole, expression=p)
        held = [exp.Is(this=p.copy(), expression=exp.Null()) for p in parts if not isinstance(p, exp.Literal)]
        return exp.Case(ifs=[exp.If(this=exp.or_(*held, copy=False), true=exp.Null())], default=whole.copy()) if held else whole

    def as_text(self, x: exp.Expr) -> exp.Expr:
        """A column of any type as a text, whole: a day and a time as ISO writes them, any other value as the database does."""
        return self.text("CONVERT(NVARCHAR(MAX), {x}, 121)", x=x) if self.table.name == "mssql" else _call(WHOLE_TEXT, self.inside(x))

    def native(self, node: exp.Expr, name: Of, /, **args: exp.Expr) -> exp.Expr:
        text = self.table.texts.get(name)
        return node if text is None else self.text(text, **args)

    def text(self, text: str, **args: exp.Expr) -> exp.Expr:
        return _filled(_as_written(text, self.write), {k: self.inside(x) for k, x in args.items()})

    def moved(self, n: exp.Add | exp.Sub) -> exp.Expr:
        """A day and a number of hours is a time in DuckDB; elsewhere a day takes no hours, or gives a time of the server's zone: its midnight first."""
        side, by = n.this, n.expression.unnest()
        if self.table.name == "clickhouse" and isinstance(n, exp.Sub) and (_is_day(by) or _is_day(side) and isinstance(by, exp.Column)):
            return self.inside(exp.DateDiff(this=side.copy(), expression=by.copy(), unit=exp.var("DAY")))       # the days between two dates
        hours = isinstance(by, exp.Interval) and self.table.name == "oracle" and by.text("unit").lower() in SHORT.values()      # a DATE stays one there, read back as a day
        if not (isinstance(by, exp.Anonymous) and by.name.lower() in SHORT or hours) or _is_time(side) or _is_instant(side) or not isinstance(
                side.unnest(), (exp.Column, exp.Cast, exp.DateFromParts, exp.Coalesce)):
            return n
        n.set("this", exp.cast(side, sql_type("TIMESTAMP")))
        return n

    def replaced(self, n: exp.RegexpReplace) -> exp.Expr:
        flags = n.args.get("modifiers")
        said = flags.name if isinstance(flags, exp.Literal) else ""
        name: Of = "replace_all" if "g" in said else "replace_first"
        if name not in self.table.texts:
            return n
        pattern, by = n.expression, n.args.get("replacement") or exp.Literal.string("")
        pattern = pattern if self.table.name in ("oracle", "mssql") else _optioned(pattern, said)
        if self.table.name == "trino" and isinstance(by, exp.Literal):
            by = exp.Literal.string(re.sub(r"\\(\d)", r"$\1", by.name.replace("$", "\\$")))
        return self.native(n, name, x=n.this, p=pattern, r=by, o=exp.Literal.string(said.replace("g", "")))

    def cut(self, n: exp.Substring) -> exp.Expr:
        """substr from a written start below 1: 0 is the place before the first letter, -2 the second from the end. The others count so from 0 or from the start."""
        start, length = n.args["start"].unnest(), n.args.get("length")
        number = -int(start.this.name) if isinstance(start, exp.Neg) and isinstance(start.this, exp.Literal) else int(start.name) if isinstance(start, exp.Literal) else 1
        x = n.this
        if number > 0:
            if length is None and self.table.name == "mssql":       # SUBSTRING takes its length there
                n.set("length", exp.Literal.number(1_000_000))
            if self.table.name == "clickhouse":                         # letters, not bytes
                return self.text("substringUTF8(toString({x}), {s})", x=x, s=n.args["start"]) if length is None else self.text(
                    "substringUTF8(toString({x}), {s}, {n})", x=x, s=n.args["start"], n=length)
            return n
        if number == 0:
            return self.inside(exp.func("left", x, exp.func("greatest", length.copy() - 1, exp.Literal.number(0))) if length is not None else x)
        if length is None:
            return self.inside(exp.func("right", x, exp.Literal.number(-number)))
        lost = f"greatest({-number} - length({{x}}), 0)"
        return self.inside(_filled(_as_duckdb(f"left(right({{x}}, {-number}), greatest({{n}} - {lost}, 0))"), {"x": x, "n": length}))

    def divided(self, n: exp.IntDiv) -> exp.Expr:
        """a // b is empty where b is 0, in DuckDB; ClickHouse stops there, and divides on the rows a condition or a NULL leaves out too."""
        a, b = self.inside(n.this), self.inside(n.expression)
        if isinstance(b.unnest(), exp.Literal):
            return exp.IntDiv(this=a, expression=b)
        zero = exp.EQ(this=b, expression=exp.Literal.number(0))
        safe = exp.Case(ifs=[exp.If(this=zero, true=exp.Literal.number(1))], default=b.copy())
        return exp.Case(ifs=[exp.If(this=exp.Not(this=exp.paren(zero)), true=exp.IntDiv(this=a, expression=safe))])

    def logarithm(self, n: exp.Log) -> exp.Expr:
        """log(x) is the logarithm by 10 in DuckDB, the natural one in some."""
        base, x = (n.this, n.expression) if n.args.get("expression") is not None else (exp.Literal.number(10), n.this)
        name: Of | None = {"10": "log10", "2": "log2"}.get(base.name)  # type: ignore[assignment]
        if name is None:
            return self.inside(exp.Div(this=exp.Ln(this=x.copy()), expression=exp.Ln(this=base.copy())))
        return self.native(n, name, x=x)

    def shown(self, n: exp.TimeToStr) -> exp.Expr:
        said = n.args["format"]
        odd = [w for w in DIRECTIVE.findall(said.name) if w not in SHOWN | SHOWN_TOO.get(self.table.name, set())] if isinstance(said, exp.Literal) else ["a format of the row"]
        if odd and self.table.name != "pg_duckdb":
            raise Conflict(f"{n.sql(dialect='duckdb', normalize_functions=False)} in the model's SQL is not translated from DuckDB's to {self.table.name}: strftime writes "
                           f"{', '.join(sorted(SHOWN | SHOWN_TOO.get(self.table.name, set())))} there, not {', '.join(odd)}")
        return n

    def parsed(self, n: exp.Expr, x: exp.Expr, form: exp.Expr, strict: bool) -> exp.Expr:
        """strptime and try_strptime of a written format: a time without a zone; a text that does not fit stops the first and leaves the second empty."""
        said = form.name if isinstance(form, exp.Literal) else ""
        words = DIRECTIVE.findall(said)
        if self.table.name == "oracle" and not strict and words and all(w in PG_WORDS for w in words):
            year = "" if "%Y" in words else "1900 "
            read = _or_null(exp.DPipe(this=exp.Literal.string(year), expression=exp.paren(self.inside(x))) if year else self.inside(x), "TIMESTAMP",
                            DIRECTIVE.sub(lambda m: PG_WORDS[m[0]].upper(), "%Y " + said if year else said))
            # it takes '2018 2 01' for YYYY-MM-DD too, any mark for another
            fits = exp.RegexpLike(this=self.inside(x), expression=exp.Literal.string(f"^{_fitting(said)}$"), flag=exp.Literal.string("i"))
            return exp.Case(ifs=[exp.If(this=fits, true=read)])
        text = _parse(self.table.name, said, words, strict) if words else None
        if text is not None:
            return self.text(text, x=x)
        if strict and (self.table.name != "mssql" or said in STYLES):          # as sqlglot has it; SQL Server reads a text by the number of a style alone
            return n
        raise Conflict(f"{n.sql(dialect='duckdb', normalize_functions=False)} in the model's SQL is not translated from DuckDB's to {self.table.name}: a text is read as a date there "
                       f"by a written format of {', '.join([*DIGITS, *NAMED])}" + (" (a month's name alone)" if self.table.name == "mssql" else ""))


def _optioned(pattern: exp.Expr, options: str) -> exp.Expr:
    """A pattern with its options written in it ('i': case aside)."""
    kept = "".join(c for c in options if c in "ism")
    return exp.Literal.string(f"(?{kept})" + pattern.name) if kept and isinstance(pattern, exp.Literal) else pattern


def _as_duckdb(text: str) -> exp.Expr:
    return _parsed(text, "duckdb").copy()


def whole_text(x: str) -> str:
    """Oracle's text of a value of any type, x in its SQL: JSON writes a time by ISO, whole, whatever the session's format, and a number with the 0 before its point."""
    return f"REPLACE(JSON_VALUE(JSON_ARRAY({x} RETURNING VARCHAR2(4000)), '$[0]' RETURNING VARCHAR2(4000)), 'T00:00:00')"


def _is_day(x: exp.Expr) -> bool:
    x = x.unnest()
    return isinstance(x, exp.Cast) and x.to.is_type(exp.DType.DATE)


def _is_text(x: exp.Expr) -> bool:
    """A text by its form: put together, cut or cast to one. A literal is written by the dialect, a column's type is not known."""
    x = x.unnest()
    return isinstance(x, (exp.Lower, exp.Upper, exp.DPipe, exp.Concat, exp.Substring, exp.Left, exp.Right, exp.Replace, exp.Trim, exp.RegexpReplace, exp.SplitPart, exp.Pad, exp.TimeToStr)) or (
        isinstance(x, exp.Cast) and x.to.is_type(*exp.DataType.TEXT_TYPES))


def _to_write(x: exp.Expr) -> bool:
    """A part of a text that may be a day, a time or a number: anything but a text by its form."""
    x = x.unnest()
    return not (isinstance(x, (exp.Literal, exp.Null)) or _is_text(x) or isinstance(x, exp.Coalesce) and any(isinstance(v, exp.Literal) and v.is_string for v in x.expressions))


def _or_null(x: exp.Expr, to: str, form: str) -> exp.Expr:
    """Oracle's CAST(x AS to DEFAULT NULL ON CONVERSION ERROR, format): a TRY_CAST with a format (dialect_oracle.py writes it)."""
    return exp.TryCast(this=x, to=sql_type(to), format=exp.Literal.string(form))


def _of_empty_text(n: exp.Expr) -> exp.Expr:
    """Oracle keeps '' as NULL, and a comparison with it holds for no row. `x = ''` asks for the empty ones (IS NULL), `x <> ''` for the others;
    `coalesce(x, '') <> 'done'` takes a text no value has in place of ''."""
    def empty(e: object) -> bool:
        return isinstance(e, exp.Literal) and e.is_string and e.name == ""

    def missing(x: exp.Expr) -> exp.Expr:
        return exp.Is(this=x.copy(), expression=exp.Null())
    if isinstance(n, (exp.EQ, exp.NEQ)) and (empty(n.this) or empty(n.expression)):
        x = n.expression if empty(n.this) else n.this
        return exp.paren(missing(x) if isinstance(n, exp.EQ) else exp.Not(this=missing(x)), copy=False)
    if isinstance(n, exp.In) and any(empty(v) for v in n.expressions):
        rest = [v for v in n.expressions if not empty(v)]
        held = missing(n.this)
        return exp.paren(exp.Or(this=exp.In(this=n.this, expressions=rest), expression=held) if rest else held, copy=False)
    for c in (n.this, n.args.get("expression"), n.args.get("low"), n.args.get("high")):
        while isinstance(c, (exp.Paren, exp.Lower, exp.Upper, exp.Trim)):       # lower(coalesce(x, '')) LIKE '%cancer%'
            c = c.this
        if isinstance(c, exp.Coalesce) and c.expressions and empty(c.expressions[-1]):
            c.expressions[-1].replace(exp.Anonymous(this="CHR", expressions=[exp.Literal.number(1)]))
    return n


def _call(name: str, *args: exp.Expr) -> exp.Expr:
    return exp.Anonymous(this=name, expressions=list(args))


def _may_have_a_fraction(x: exp.Expr) -> bool:
    """A column, whose type is not known, or arithmetic of one but a whole division."""
    x = x.unnest()
    if isinstance(x, (exp.Add, exp.Sub, exp.Mul)):
        return _may_have_a_fraction(x.this) or _may_have_a_fraction(x.expression)
    return isinstance(x, (exp.Column, exp.Div)) or isinstance(x, exp.Neg) and _may_have_a_fraction(x.this)


def _alternatives(n: exp.RegexpLike) -> list[str] | None:
    """The patterns of LIKE of a regular expression that is texts one of which is found (`insulin|metformin`, `^A`), which SQL Server has none for before 2025."""
    if n.args.get("flag") is not None or not isinstance(n.expression, exp.Literal) or re.search(r"[\\.*+?()\[\]{}]", said := n.expression.name):
        return None
    out = []
    for part in said.split("|"):
        plain = part.removeprefix("^").removesuffix("$")
        if "^" in plain or "$" in plain:
            return None
        plain = plain.replace("%", "[%]").replace("_", "[_]")
        out.append(("" if part.startswith("^") else "%") + plain + ("" if part.endswith("$") else "%"))
    return out


def _tried_oracle(x: exp.Expr, to: exp.DataType) -> exp.Expr | None:
    """TRY_CAST in Oracle: a number by hand, since CAST(... DEFAULT NULL ON CONVERSION ERROR) leaves out the precision (12.5 as NUMBER(10)); a date by its format."""
    if to.is_type(exp.DType.DATE):
        return _or_null(_call("SUBSTR", x, exp.Literal.number(1), exp.Literal.number(10)), "DATE", "YYYY-MM-DD")
    if to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ):
        return _or_null(_call("REPLACE", x, exp.Literal.string("T"), exp.Literal.string(" ")), "TIMESTAMP", "YYYY-MM-DD HH24:MI:SS.FF6")
    most = MOST.get(to.this)
    if most is None and not to.is_type(exp.DType.DECIMAL):
        return None
    number: exp.Expr = exp.TryCast(this=x, to=exp.DataType(this=exp.DType.USERDEFINED, kind="NUMBER"))
    if most is None:
        return _call("ROUND", number, to.expressions[1].this.copy() if len(to.expressions) > 1 else exp.Literal.number(0))
    whole = _call("ROUND", number)
    return exp.Case(ifs=[exp.If(this=exp.LT(this=_call("ABS", whole), expression=exp.Literal.number(most)), true=whole.copy())])


def _is_instant(x: exp.Expr) -> bool:
    """A moment with a zone by its form: what timezone(zone, a clock) gives, or a cast to one."""
    return any(isinstance(n, exp.Anonymous) and n.name.lower() == "timezone" or isinstance(n, exp.Cast) and n.to.is_type(exp.DType.TIMESTAMPTZ) for n in x.walk())


# ---- a text read as a date -------------------------------------------------------------------------------------------

PG_WORDS = {"%Y": "YYYY", "%m": "MM", "%d": "DD", "%H": "HH24", "%M": "MI", "%S": "SS", "%B": "Month", "%b": "Mon"}
PG_FITS = {"%Y": "[0-9][0-9][0-9][0-9]", "%m": "(0?[1-9]|1[0-2])", "%d": "(0?[1-9]|[12][0-9]|3[01])", "%H": "([01]?[0-9]|2[0-4])", "%M": "[0-5]?[0-9]", "%S": "[0-5]?[0-9]",
           "%B": f"({'|'.join(MONTHS)})", "%b": f"({'|'.join(NAMED['%b'])})"}


def _parse(name: str, said: str, words: list[str], strict: bool) -> str | None:
    """The database's SQL for a text {x} read by DuckDB's format, or None where it has no such words."""
    if name == "pg_duckdb":             # it has strptime, not try_strptime
        read = f"STRPTIME({{x}}, '{said}')"
        if strict or any(w not in PG_FITS for w in words):
            return read if strict and "'" not in said and "{" not in said else None
        return f"CASE WHEN {{x}} ~* '^{_fitting(said)}$' THEN {read} END"
    if any(w not in PG_WORDS for w in words) or re.search(r"[A-Za-z'{}\"\\]", DIRECTIVE.sub("", said)):
        return f"parseDateTime64OrNull({{x}}, '{parse_format(said)}', 'UTC')" if name == "clickhouse" and not strict and "'" not in said else None
    x = "{x}"
    if "%Y" not in words and name != "mssql":           # DuckDB's year of a date without one; the others take 1970, the current one or the first
        x, said = "('1900 ' || {x})", "%Y " + said
    match name:
        case "trino":
            text = said.replace("%M", "%i").replace("%B", "%M")
            return f"CAST(DATE_PARSE({x}, '{text}') AS TIMESTAMP(6))" if strict else f"CAST(TRY(DATE_PARSE({x}, '{text}')) AS TIMESTAMP(6))"
        case "clickhouse":
            if re.search(r"%[mdHMS]", said) and all(re.split(r"%.", said)[1:-1]):
                x = f"replaceRegexpAll(toString({x}), '\\\\b([0-9])\\\\b', '0\\\\1')"       # '2018 2 01': a number of one digit is read with its 0 only
            return None if strict and x == "{x}" else f"parseDateTime64{'' if strict else 'OrNull'}({x}, '{parse_format(said)}', 'UTC')"
        case "oracle":
            text = DIRECTIVE.sub(lambda m: PG_WORDS[m[0]].upper(), said)
            return f"TO_TIMESTAMP({x}, '{text}', 'NLS_DATE_LANGUAGE=ENGLISH')"
        case "postgres":
            text = DIRECTIVE.sub(lambda m: PG_WORDS[m[0]], said)
            read = f"CAST(TO_TIMESTAMP({x}, '{text}') AS TIMESTAMP)"
            return read if strict else f"CASE WHEN {x} ~* '^{_fitting(said)}$' THEN {read} END"
        case "mssql":
            return _parse_mssql(said, words, strict)
    return None


def _fitting(said: str) -> str:
    """The regular expression of the texts a format reads."""
    return DIRECTIVE.sub(lambda m: PG_FITS[m[0]], re.sub(r"([.()+*?|^$\[\]])", r"\\\1", said))


def _parse_mssql(said: str, words: list[str], strict: bool) -> str | None:
    """SQL Server's CONVERT reads formats of a list only (STYLES): the digits of any other are put in the order of one that is, and a month's name is counted."""
    if len(words) == 1 and said in NAMED:
        n = f"(CHARINDEX(LOWER(LEFT({{x}}, 3)), '{''.join(NAMED['%b']).lower()}') + 2) / 3"
        read = f"CAST(DATEFROMPARTS(1900, {n}, 1) AS DATETIME2)"
        names = ", ".join(f"'{m.lower()}'" for m in NAMED[said])
        return read if strict else f"CASE WHEN LOWER({{x}}) IN ({names}) THEN {read} END"
    if strict and said in STYLES:
        return None
    if (apart := APART.fullmatch(said)) is not None and (text := _parse_apart(apart, strict)) is not None:
        return text
    if "%Y" not in words or any(w not in DIGITS for w in words) or len(set(words)) < len(words):
        return None
    at, starts = 1, {}
    for piece in re.split(r"(%.)", said):
        starts[piece] = at
        at += DIGITS.get(piece, len(piece))
    cut = {w: f"SUBSTRING({{x}}, {starts[w]}, {DIGITS[w]})" if w in words else "'01'" if w in ("%m", "%d") else "'00'" for w in DIGITS}
    text = f"{cut['%Y']} + '-' + {cut['%m']} + '-' + {cut['%d']} + ' ' + {cut['%H']} + ':' + {cut['%M']} + ':' + {cut['%S']}"
    like = DIRECTIVE.sub(lambda m: "[0-9]" * DIGITS[m[0]], said)
    return f"CONVERT(DATETIME2, {text}, 120)" if strict else f"CASE WHEN {{x}} LIKE '{like}' THEN TRY_CONVERT(DATETIME2, {text}, 120) END"


APART = re.compile(r"(%[Ymd])([-/. ])(%[Ymd])\2(%[Ymd])( %H:%M(:%S)?)?")      # a day whose numbers stand apart, and a time after it
ORDER = {"%Y%m%d": 120, "%d%m%Y": 105, "%m%d%Y": 110}                      # CONVERT's styles of the three orders with `-`


def _parse_apart(m: re.Match[str], strict: bool) -> str | None:
    """'2018 2 01', '1/2/2018 9:05': a month or a day of one digit too. CONVERT reads them with `-`, and much else besides ('' is 1900, '2018' its first of January):
    the text must have the marks of the format."""
    mark, style = m[2], ORDER.get(m[1] + m[3] + m[4])
    if style is None or mark == " " and m[5]:
        return None
    text = "{x}" if mark == "-" else f"REPLACE({{x}}, '{mark}', '-')"
    read = f"CONVERT(DATETIME2, {text}, {style})"
    first, last = ("[0-9][0-9][0-9][0-9]", "[0-9]%") if style == 120 else ("[0-9]%", "[0-9][0-9][0-9][0-9]" + (" %" if m[5] else ""))
    if strict:
        return read
    clock = "{x} LIKE '%:%'" if m[5] else "NOT {x} LIKE '%:%'"
    return f"CASE WHEN {{x}} LIKE '{first}{mark}[0-9]%{mark}{last}' AND {clock} THEN TRY_{read} END"


# ---- a text cast where it can be -------------------------------------------------------------------------------------

TRUE_FALSE = "('true', 't', 'yes', 'y', '1')", "('false', 'f', 'no', 'n', '0')"
MOST = {exp.DType.TINYINT: 128, exp.DType.SMALLINT: 32768, exp.DType.INT: 2147483648, exp.DType.BIGINT: 9223372036854775808}


# the texts PostgreSQL before 16 casts without stopping, whole: a number; a day of the calendar, 29 February in a leap year only, with or without a time
A_NUMBER = r"^\s*([+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)(e[+-]?[0-9]{1,3})?|nan|[+-]?inf(inity)?)\s*$"
_LEAP = "([0-9]{2}(0[48]|[2468][048]|[13579][26])|([02468][048]|[13579][26])00)[-/]0?2[-/]29"
_A_DAY = ("(?!0000)(?![0-9]+-[0-9]+/)(?![0-9]+/[0-9]+-)([0-9]{4}[-/](0?[1-9]|1[0-2])[-/](0?[1-9]|1[0-9]|2[0-8])|[0-9]{4}[-/](0?[13-9]|1[0-2])[-/](29|30)|"
          "[0-9]{4}[-/](0?[13578]|1[02])[-/]31|" + _LEAP + ")")
A_TIME = r"^\s*" + _A_DAY + r"([ t]([01]?[0-9]|2[0-3]):[0-5][0-9](:[0-5][0-9]([.][0-9]*)?)?\s*(z|utc|[+-](0?[0-9]|1[0-4])(:?[0-5][0-9])?)?)?\s*$"


def _tried_postgres(x: exp.Expr, to: exp.DataType, duck: bool, asks_valid: bool = True) -> exp.Expr | None:
    """TRY_CAST in PostgreSQL, which has none: the cast where the text is a value of the type (pg_input_is_valid; for pg_duckdb and before PostgreSQL 16 by its form)."""
    text = exp.cast(x, sql_type("VARCHAR"))

    def like(form: str) -> exp.Expr:
        return exp.RegexpILike(this=text.copy(), expression=exp.Literal.string(form))

    def valid(kind: str, form: str) -> exp.Expr:
        if not duck and not asks_valid:
            return like(A_NUMBER if kind == "numeric" else A_TIME)
        return like(form) if duck else _call("PG_INPUT_IS_VALID", text.copy(), exp.Literal.string(kind))
    number = valid("numeric", r"^ *[+-]?([0-9]+[.]?[0-9]*|[.][0-9]+)(e[+-]?[0-9]+)? *$")
    if (most := MOST.get(to.this)) is not None:
        exact = exp.Round(this=exp.cast(x.copy(), sql_type("DECIMAL(38, 10)" if duck else "DECIMAL")))
        size = _call("ABS", exact)
        held = exp.Case(ifs=[exp.If(this=exp.LT(this=exp.cast(size, sql_type("DOUBLE")) if duck else size, expression=exp.Literal.string(str(most)) if duck else exp.Literal.number(most)), true=exp.cast(exact.copy(), to.copy()))])
        return exp.Case(ifs=[exp.If(this=number, true=held)])
    if to.is_type(exp.DType.BOOLEAN):
        low = exp.Lower(this=text)
        return exp.Case(ifs=[exp.If(this=exp.In(this=low.copy(), expressions=[exp.Literal.string(w) for w in re.findall(r"'(\w+)'", words)]), true=exp.Boolean(this=yes))
                             for words, yes in zip(TRUE_FALSE, (True, False), strict=True)])
    day = "^ *[0-9][0-9][0-9][0-9]-[0-9][0-9]?-[0-9][0-9]?"
    fits: exp.Expr
    if to.is_type(exp.DType.DECIMAL) and to.expressions and not duck:           # DECIMAL(18, 2) holds numbers under 10^16, and no infinity: past them the cast stops
        digits, places = [int(e.name) for e in to.expressions] if len(to.expressions) == 2 else (int(to.expressions[0].name), 0)
        if asks_valid:
            fits = exp.And(this=valid(f"numeric({digits},{places})", ""), expression=exp.Not(this=like("nan")))        # a NaN fits the type, and would be the sum of its column
        else:
            size = _call("ABS", exp.Round(this=exp.cast(x.copy(), sql_type("DECIMAL")), decimals=exp.Literal.number(places)))
            held = exp.Case(ifs=[exp.If(this=exp.LT(this=size, expression=exp.Literal.number("1" + "0" * (digits - places))), true=exp.cast(x.copy(), to.copy()))])
            return exp.Case(ifs=[exp.If(this=number, true=held)])
    elif to.is_type(*exp.DataType.REAL_TYPES):
        fits = number
    elif to.is_type(exp.DType.DATE):
        fits = valid("date", day)
    elif to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ):
        fits = valid("timestamp", day)
    else:
        return None
    return exp.Case(ifs=[exp.If(this=fits, true=exp.cast(x.copy(), to.copy()))])


def _tried_clickhouse(to: exp.DataType) -> str | None:
    """TRY_CAST({x} AS to) in ClickHouse, whose casts stop at a text that is no value and read '7' as a day of January."""
    text = "trimBoth(toString({x}))"
    number = f"toFloat64OrNull({text})"
    if (name := {exp.DType.TINYINT: "Int8", exp.DType.SMALLINT: "Int16", exp.DType.INT: "Int32", exp.DType.BIGINT: "Int64"}.get(to.this)) is not None:
        return f"coalesce(accurateCastOrNull({text}, '{name}'), accurateCastOrNull(sign({number}) * floor(abs({number}) + 0.5), '{name}'))"
    if to.is_type(exp.DType.DECIMAL):
        size = [int(e.name) for e in to.expressions] or [18, 3]
        kind, ten = f"Decimal({size[0]}, {size[1]})", 10 ** size[1]
        return (f"if(match({text}, '[.]{'[0-9]' * (size[1] + 1)}'), accurateCastOrNull(sign({number}) * floor(abs({number}) * {ten} + 0.5) / {ten}, '{kind}'), "
                f"accurateCastOrNull({text}, '{kind}'))")
    if to.is_type(exp.DType.DOUBLE):
        return number
    if to.is_type(exp.DType.DATE):              # 30 February is 1 March to it
        return f"if(toString(toDate32OrNull({text})) = substring({text}, 1, 10), toDate32OrNull({text}), NULL)"
    if to.is_type(exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ):
        return f"if(match({text}, '^[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'), parseDateTime64BestEffortOrNull({text}, 6, 'UTC'), NULL)"
    if to.is_type(exp.DType.BOOLEAN):
        return f"CASE WHEN lower({text}) IN {TRUE_FALSE[0]} THEN TRUE WHEN lower({text}) IN {TRUE_FALSE[1]} THEN FALSE END"
    return None


def try_cast(name: Literal["trino", "mssql"], node: exp.TryCast, x: str, to: str) -> str:
    """TRY_CAST(x AS to), x and to in the database's SQL: a text that is no such value is empty, '12.5' is the whole number 13, as in DuckDB."""
    whole, plain = node.to.is_type(*exp.DataType.INTEGER_TYPES), f"TRY_CAST({x} AS {to})"
    double = f"TRY_CAST({x} AS {'DOUBLE' if name == 'trino' else 'FLOAT'})"
    if whole:
        exact = plain if name == "trino" else f"TRY_CAST(ROUND(TRY_CAST({x} AS DECIMAL(38, 10)), 0) AS {to})"        # SQL Server cuts a decimal's fraction off
        plain = f"COALESCE({exact}, TRY_CAST(ROUND({double}{'' if name == 'trino' else ', 0'}) AS {to}))"
    elif node.to.is_type(exp.DType.DECIMAL):            # ' 7 ' and '1e3'
        plain = f"COALESCE({plain}, TRY_CAST({double} AS {to}))"
    if name == "mssql" and node.to.is_type(exp.DType.BOOLEAN):
        return (f"CAST(CASE WHEN LOWER(CAST({x} AS NVARCHAR(4000))) IN ('true', 't', 'yes', 'y', '1') THEN 1 "
                f"WHEN LOWER(CAST({x} AS NVARCHAR(4000))) IN ('false', 'f', 'no', 'n', '0') THEN 0 END AS BIT)")
    if name == "mssql" and (whole or node.to.is_type(*exp.DataType.REAL_TYPES, *exp.DataType.TEMPORAL_TYPES)):
        return f"CASE WHEN CAST({x} AS NVARCHAR(4000)) <> '' THEN {plain} END"         # an empty text is 0 to SQL Server, and the day 1900-01-01
    if name == "trino" and node.to.is_type(exp.DType.DATE):
        return f"COALESCE({plain}, CAST(TRY_CAST({x} AS TIMESTAMP(6)) AS DATE))"        # a text with a time after its day
    return plain


# ---- the databases ---------------------------------------------------------------------------------------------------

_DATE = "MAKE_DATE(CAST({y} AS INT), CAST({m} AS INT), CAST({d} AS INT))"       # EXTRACT gives a NUMERIC, which make_date does not take
_FROM_1970 = "({y} - 1970) * 12 + {m} - 1"
# the first match, or '' where there is none (NULL elsewhere)
_ARRAY = "CASE WHEN {x} IS NOT NULL THEN COALESCE((REGEXP_MATCH({x}, '(' || {p} || ')'))[CAST({g} AS INT) + 1], '') END"
POSTGRES = Functions("postgres", {                  # its other functions of these names are DuckDB's
    "make_date": _DATE,
    "ends_with": "RIGHT({x}, LENGTH({p})) = {p}", "extracted": _ARRAY, "log10": "LOG({x})", "log2": "(LN({x}) / LN(CAST(2 AS DOUBLE PRECISION)))"})
PG_DUCKDB = Functions("pg_duckdb", {"make_date": _DATE, "ends_with": "RIGHT({x}, LENGTH({p})) = {p}", "log10": "LOG({x})", "log2": "(LN({x}) / LN(CAST(2 AS DOUBLE PRECISION)))"})
CLICKHOUSE = Functions("clickhouse", {
    "make_date": "makeDate32({y}, {m}, {d})", "replace_first": "replaceRegexpOne({x}, {p}, {r})", "replace_all": "replaceRegexpAll({x}, {p}, {r})",
    # a text is letters in DuckDB, bytes to substring, lower and lpad there; toString: a FixedString is none to the functions of letters
    "left": "leftUTF8(toString({x}), {n})", "right": "rightUTF8(toString({x}), {n})", "lpad": "leftPadUTF8(toString({x}), {n}, {p})", "rpad": "rightPadUTF8(toString({x}), {n}, {p})",
    "lower": "lowerUTF8(toString({x}))", "upper": "upperUTF8(toString({x}))", "reverse": "reverseUTF8(toString({x}))",
    "ln": "(log2({x}) * 0.6931471805599453)",               # its log is off in the tenth digit
    "split_part": "CASE WHEN {x} IS NOT NULL THEN arrayElement(splitByString({d}, assumeNotNull({x})), {n}) END", "ends_with": "endsWith({x}, {p})", "extracted": "regexpExtract({x}, {p}, {g})", "log10": "log10({x})", "log2": "log2({x})"})
TRINO = Functions("trino", {
    "make_date": f"DATE_ADD('day', {{d}} - 1, DATE_ADD('month', {_FROM_1970}, CAST('1970-01-01' AS DATE)))",
    "replace_first": "IF(REGEXP_POSITION({x}, {p}) < 1, {x}, SUBSTR({x}, 1, REGEXP_POSITION({x}, {p}) - 1) || "
                     "REGEXP_REPLACE(SUBSTR({x}, REGEXP_POSITION({x}, {p})), '^(?:' || {p} || ')', {r}))",
    "replace_all": "REGEXP_REPLACE({x}, {p}, {r})", "extracted": "COALESCE(REGEXP_EXTRACT({x}, {p}, {g}), SUBSTR({x}, 1, 0))",
    "repeat": "CASE WHEN {x} IS NOT NULL THEN ARRAY_JOIN(REPEAT({x}, {n}), '') END", "ends_with": "SUBSTR({x}, GREATEST(LENGTH({x}) - LENGTH({p}) + 1, 1)) = {p}", "log10": "LOG10({x})", "log2": "LOG2({x})",
    "right": "SUBSTR({x}, GREATEST(LENGTH({x}) - {n} + 1, 1))",         # a start of 0 gives '', one below 0 counts from the end
    "split_part": "COALESCE(SPLIT_PART({x}, {d}, {n}), SUBSTR({x}, 1, 0))"})        # '' past the last part, NULL of a NULL
ORACLE = Functions("oracle", {
    "make_date": f"(ADD_MONTHS(DATE '1970-01-01', {_FROM_1970}) + {{d}} - 1)",
    "replace_first": "REGEXP_REPLACE({x}, {p}, {r}, 1, 1, {o})", "replace_all": "REGEXP_REPLACE({x}, {p}, {r}, 1, 0, {o})", "extracted": "REGEXP_SUBSTR({x}, {p}, 1, 1, '', {g})",
    "repeat": "RPAD({x}, LENGTH({x}) * {n}, {x})", "ends_with": "SUBSTR({x}, GREATEST(LENGTH({x}) - LENGTH({p}) + 1, 1)) = {p}", "log10": "LOG(10, {x})", "log2": "LOG(2, {x})",
    "right": "SUBSTR({x}, GREATEST(LENGTH({x}) - {n} + 1, 1))", "left": "SUBSTR({x}, 1, {n})",
    "split_part": "SUBSTR({x}, INSTR({d} || {x}, {d}, 1, {n}), INSTR({x} || {d}, {d}, 1, {n}) - INSTR({d} || {x}, {d}, 1, {n}))"})
_LEN = "(LEN({x} + '|') - 1)"                       # LEN leaves out the spaces at the end
MSSQL = Functions("mssql", {
    "replace_first": "REGEXP_REPLACE({x}, {p}, {r}, 1, 1, {o})", "replace_all": "REGEXP_REPLACE({x}, {p}, {r}, 1, 0, {o})",      # from SQL Server 2025
    "extracted": "COALESCE(REGEXP_SUBSTR({x}, {p}, 1, 1, '', {g}), LEFT({x}, 0))", "repeat": "REPLICATE({x}, {n})", "ends_with": "RIGHT({x}, LEN({p} + '|') - 1) = {p}",
    "log10": "LOG10({x})", "log2": "LOG({x}, 2)",
    "split_part": "COALESCE(JSON_VALUE('[\"' + REPLACE(STRING_ESCAPE({x}, 'json'), STRING_ESCAPE({d}, 'json'), '\",\"') + '\"]', "
                  "'$[' + CAST({n} - 1 AS VARCHAR(10)) + ']'), LEFT({x}, 0))",
    "lpad": f"(LEFT(REPLICATE({{p}}, {{n}}), GREATEST({{n}} - {_LEN}, 0)) + LEFT({{x}}, {{n}}))",
    "rpad": f"(LEFT({{x}}, {{n}}) + LEFT(REPLICATE({{p}}, {{n}}), GREATEST({{n}} - {_LEN}, 0)))",
    "length": _LEN})
