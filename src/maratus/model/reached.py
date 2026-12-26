"""A dimension's value on a row whose join finds no row of its table (SEMANTICS section 1): empty, whatever its expression makes of empty
columns (`coalesce(channel, 'unknown')`, `CASE ... ELSE 'other' END`). An outer join gives such a row empty columns, as it gives a row of the
table whose column is empty; only the column joined on tells the two apart."""
from __future__ import annotations

from dataclasses import replace
from functools import lru_cache

from sqlglot import exp

from ..formula import _parse
from .dimensions import Dimension
from .entities import Entity

# empty when any of their arguments is, on every database (not `||`: Oracle reads an empty text there)
PASSING = (exp.Paren, exp.Cast, exp.TryCast, exp.Neg, exp.Not, exp.Add, exp.Sub, exp.Mul, exp.Div, exp.IntDiv, exp.Mod, exp.EQ, exp.NEQ, exp.GT, exp.GTE,
           exp.LT, exp.LTE, exp.Like, exp.Lower, exp.Upper, exp.Substring, exp.Left, exp.Right, exp.Length, exp.Round, exp.Floor, exp.Ceil, exp.Abs,
           exp.Extract, exp.Year, exp.Quarter, exp.Month, exp.Day, exp.DateTrunc, exp.TimestampTrunc)
FIRST = (exp.Nullif, exp.In, exp.Between, exp.Trim)      # ... when their first is


@lru_cache(maxsize=4096)
def fills_empty(expr: str) -> bool:
    """Whether the expression may have a value where every column it reads is empty."""
    return not _empty(_parse(expr))


def _empty(x: exp.Expr) -> bool:
    """Surely empty where every column is; False when not known."""
    match x:
        case exp.Column() | exp.Null():
            return True
        case exp.Case():
            other = x.args.get("default")
            whens = x.args.get("ifs") or []
            return (other is None or _empty(other)) and ((x.this is not None and _empty(x.this)) or all(_untrue(w.this) for w in whens))
        case exp.Coalesce():
            return all(_empty(y) for y in (x.this, *x.expressions))
        case _ if isinstance(x, FIRST):
            return _empty(x.this)
        case _ if isinstance(x, PASSING):
            return any(_empty(y) for y in x.iter_expressions())
    return False


def _untrue(x: exp.Expr) -> bool:
    """Surely not true where every column is empty: a branch of a CASE not taken."""
    match x:
        case exp.And():
            return _untrue(x.this) or _untrue(x.expression)
        case exp.Or():
            return _untrue(x.this) and _untrue(x.expression)
        case exp.Paren():
            return _untrue(x.this)
    return _empty(x)


def with_reach(dimensions: dict[str, Dimension], tables: dict[str, str | None], entity: Entity | None) -> dict[str, Dimension]:
    """The dimensions of tables, each whose expression fills empty columns with the column its table is joined on."""
    def reach(d: Dimension) -> Dimension:
        if not d.table or d.measure or d.held or not fills_empty(d.expr):
            return d
        return replace(d, reached=reached_by(d.table, tables, entity))
    return {n: reach(d) for n, d in dimensions.items()}


def reached_by(table: str, tables: dict[str, str | None], entity: Entity | None) -> str:
    """The column a table is joined on (Hop.key); empty for one nothing joins."""
    return tables.get(table) or (entity.key if entity is not None and entity.table == table else "")
