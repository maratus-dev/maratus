"""Expressions between the model's SQL (DuckDB's) and Ossie's portable expression language, OSSIE_SQL_2026.

sqlglot reads and writes both. `Ossie` is sqlglot's plain SQL with the spellings the specification defines where they
differ (`DATEDIFF(part, start, end)`, `DATEADD(part, n, date)`, `DATE_TRUNC('month', d)`, `PERCENTILE_CONT(q) WITHIN
GROUP (ORDER BY x)`, `DAYOFYEAR`, `STARTSWITH`, `POSITION(a IN b)`). An expression that calls a function the
specification does not define (`strftime`, `hash`, `epoch`), or uses an interval or a window, is not portable: it is
written in the dialect `DUCKDB` only, which the specification allows and other tools may ignore.
"""
from __future__ import annotations

from typing import Any, ClassVar

import sqlglot
from sqlglot import exp
from sqlglot.dialects.dialect import Dialect, date_delta_sql, map_date_part
from sqlglot.errors import ParseError, TokenError
from sqlglot.generator import Generator as _Generator
from sqlglot.helper import seq_get
from sqlglot.parser import Parser as _Parser

OSSIE = "OSSIE_SQL_2026"        # the only dialect the specification defines
DUCKDB = "DUCKDB"               # the model's own SQL, as a vendor dialect of an expression

# Functions OSSIE_SQL_2026 defines (core-spec/expression_language.md), as sqlglot reads them
PORTABLE: tuple[type[exp.Expr], ...] = (
    exp.Case, exp.If, exp.Cast, exp.TryCast, exp.Coalesce, exp.Nullif, exp.Greatest, exp.Least, exp.Abs, exp.Round,
    exp.Floor, exp.Ceil, exp.Trunc, exp.Sign, exp.Pow, exp.Sqrt, exp.Ln, exp.Exp, exp.Log, exp.Pi, exp.Mod,
    exp.Lower, exp.Upper, exp.Length, exp.Substring, exp.Trim, exp.Concat, exp.Replace, exp.Left, exp.Right,
    exp.StrPosition, exp.SplitPart, exp.StartsWith, exp.EndsWith, exp.RegexpLike,
    exp.CurrentDate, exp.CurrentTimestamp, exp.CurrentTime, exp.DateTrunc, exp.TimestampTrunc, exp.Extract,
    exp.Year, exp.Quarter, exp.Month, exp.Day, exp.DayOfYear, exp.Hour, exp.Minute, exp.Second, exp.DateDiff, exp.DateAdd,
    exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max, exp.Median, exp.PercentileCont, exp.PercentileDisc, exp.WithinGroup,
    exp.Stddev, exp.StddevSamp, exp.StddevPop, exp.Variance, exp.VariancePop, exp.ApproxDistinct, exp.Agg,
)
PORTABLE_CALLS = frozenset({"DATE_PART", "APPROX_PERCENTILE", "IFF", "NVL", "IFNULL", "NULLIFZERO", "CHARINDEX", "CONTAINS"})

# What an expression of a document read untrusted may hold (`checked`): columns, literals, arithmetic, comparisons,
# CASE, casts, the language's functions and a few more scalar ones of DuckDB this library writes in its own documents
# (strftime, epoch, concat_ws, dayofweek), aggregates, and windows (a field or metric with a window is then not read,
# with a note). Nothing else: no subquery, table, table function, file, network or setting function, parameter, struct.
ALLOWED: frozenset[type[exp.Expr]] = frozenset({
    *PORTABLE,
    exp.Column, exp.Identifier, exp.Literal, exp.Null, exp.Boolean, exp.Paren, exp.Var, exp.DataType, exp.DataTypeParam, exp.Interval,
    exp.Add, exp.Sub, exp.Mul, exp.Div, exp.IntDiv, exp.Mod, exp.Neg, exp.DPipe,
    exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE, exp.NullSafeEQ, exp.NullSafeNEQ, exp.Is, exp.In, exp.Between, exp.Like, exp.ILike,
    exp.Escape, exp.And, exp.Or, exp.Not, exp.Distinct, exp.Star, exp.Filter, exp.Where, exp.Order, exp.Ordered,
    exp.Window, exp.WindowSpec, exp.RowNumber, exp.Rank, exp.DenseRank, exp.Lag, exp.Lead, exp.FirstValue, exp.LastValue, exp.NthValue,
    exp.Ntile, exp.PercentRank, exp.CumeDist,
    exp.ConcatWs, exp.DayOfWeek, exp.DayOfWeekIso, exp.DayOfMonth, exp.WeekOfYear, exp.Week, exp.TimeToStr, exp.TimeToUnix, exp.UnixToTime,
    exp.StrToTime, exp.StrToDate, exp.RegexpReplace, exp.RegexpExtract, exp.Initcap, exp.DateSub, exp.LastDay,
})
ALLOWED_CALLS = PORTABLE_CALLS | {"HASH"}         # functions sqlglot does not know, by name


def checked(tree: exp.Expr) -> exp.Expr:
    """The expression of a document read untrusted, its comments dropped; ExpressionError naming the first thing in it
    that is not allowed (ALLOWED). The text a model gets back is written by sqlglot from the tree, never the document's."""
    for node in tree.walk():
        why = _not_allowed(node)
        if why:
            raise ExpressionError(f"{why} is not allowed in a document read untrusted ({node.sql()[:80]})")
        node.comments = None
    return tree


def _not_allowed(node: exp.Expr) -> str:
    kind = type(node)
    if kind in (exp.Subquery, exp.Select, exp.Exists, exp.Union, exp.Intersect, exp.Except):
        return "a subquery"
    if kind is exp.Anonymous:
        return "" if node.name.upper() in ALLOWED_CALLS else f"the function {node.name.upper()}"
    if kind not in ALLOWED:
        return f"the function {node.sql_name()}" if isinstance(node, exp.Func) else _named(kind)
    if kind is exp.Column and (not isinstance(node.this, exp.Identifier) or node.args.get("db") or node.args.get("catalog")):
        return "a column of another schema or all columns"
    if kind is exp.Star and not isinstance(node.parent, exp.Count):
        return "* outside COUNT(*)"
    return ""


NAMED: dict[type[exp.Expr], str] = {exp.Table: "a table", exp.Placeholder: "a parameter", exp.Parameter: "a parameter", exp.Struct: "a struct",
                                    exp.Bracket: "an index", exp.Dot: "a field of a value", exp.Lambda: "a lambda"}


def _named(kind: type[exp.Expr]) -> str:
    return NAMED.get(kind, f"the construct {kind.__name__}")


def _trunc(self: _Generator, e: exp.Expr) -> str:
    unit = e.args.get("unit")
    part = (unit.name if isinstance(unit, (exp.Var, exp.Literal)) else self.sql(unit)).lower()
    return f"DATE_TRUNC('{part}', {self.sql(e, 'this')})"


def _percentile(self: _Generator, e: exp.Expr) -> str:
    if isinstance(e.parent, exp.WithinGroup) or e.args.get("expression") is None:      # already PERCENTILE_CONT(q) WITHIN GROUP
        return self.func("PERCENTILE_CONT", e.this)
    return f"PERCENTILE_CONT({self.sql(e, 'expression')}) WITHIN GROUP (ORDER BY {self.sql(e, 'this')})"


def _date_delta(kind: type[exp.DateDiff | exp.DateAdd]) -> Any:
    def build(args: list[Any]) -> exp.Expr:
        return kind(this=seq_get(args, 2), expression=seq_get(args, 1), unit=map_date_part(seq_get(args, 0)))
    return build


class Ossie(Dialect):
    """OSSIE_SQL_2026 as sqlglot's plain SQL with the specification's spellings. CONCAT skips an empty argument, as
    DuckDB's and PostgreSQL's do (the specification does not say; docs/design/osi.md)."""
    CONCAT_COALESCE = True

    class Parser(_Parser):
        FUNCTIONS: ClassVar[dict[str, Any]] = {**_Parser.FUNCTIONS, "DATEDIFF": _date_delta(exp.DateDiff), "DATEADD": _date_delta(exp.DateAdd),
                                                 "IFF": lambda args: exp.If(this=seq_get(args, 0), true=seq_get(args, 1), false=seq_get(args, 2))}

    class Generator(_Generator):
        TRANSFORMS: ClassVar[dict[type[exp.Expr], Any]] = {
            **_Generator.TRANSFORMS,
            exp.DateDiff: date_delta_sql("DATEDIFF"),
            exp.DateAdd: date_delta_sql("DATEADD"),
            exp.TimestampTrunc: _trunc,
            exp.DateTrunc: _trunc,
            exp.PercentileCont: _percentile,
            exp.DayOfYear: lambda self, e: self.func("DAYOFYEAR", e.this),
            exp.StartsWith: lambda self, e: self.func("STARTSWITH", e.this, e.expression),
            exp.StrPosition: lambda self, e: f"POSITION({self.sql(e, 'substr')} IN {self.sql(e, 'this')})",
        }


class ExpressionError(ValueError):
    """An expression that is not valid SQL in its dialect."""


def parse(text: str, dialect: str) -> exp.Expr:
    """An expression of a document (`OSSIE_SQL_2026`) or of the model (`DUCKDB`) as a syntax tree."""
    try:
        tree = sqlglot.parse_one(text, read=Ossie if dialect == OSSIE else "duckdb")
    except (ParseError, TokenError) as e:
        raise ExpressionError(f"not valid SQL ({dialect}): {text!r}") from e
    if tree is None:
        raise ExpressionError(f"an empty expression ({dialect})")
    return tree


def portable(tree: exp.Expr) -> bool:
    """Does the expression call only functions OSSIE_SQL_2026 defines, without intervals, windows or subqueries?"""
    for node in tree.walk():
        if isinstance(node, (exp.Interval, exp.Window, exp.Subquery, exp.Select, exp.Placeholder)):
            return False
        if isinstance(node, exp.Anonymous):
            if node.name.upper() not in PORTABLE_CALLS:
                return False
        elif isinstance(node, exp.Func) and not isinstance(node, PORTABLE):
            return False
    return True


def ossie(tree: exp.Expr) -> str:
    return tree.sql(dialect=Ossie)


def duck(tree: exp.Expr) -> str:
    return tree.sql(dialect="duckdb")


def to_ossie(text: str) -> str | None:
    """A DuckDB expression of the model in OSSIE_SQL_2026, or None when it is not portable."""
    tree = parse(text, DUCKDB)
    return ossie(tree) if portable(tree) else None


def to_duck(text: str, dialect: str) -> str:
    """An expression of a document in DuckDB's SQL, the model's."""
    return duck(parse(text, dialect))
