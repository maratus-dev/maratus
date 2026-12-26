"""The rules of SQL Server's statement for numbers (dialect_mssql.py holds the others): where T-SQL keeps an integer or a
decimal that DuckDB computes as a DOUBLE, the value is cast to FLOAT first; a comparison of two numbers read as a value
is computed from the sign of their difference."""
from __future__ import annotations

from sqlglot import exp

from .dialect_mssql_plans import _unparen
from .sqltree import sql_type
from .walks import on


@on(exp.Avg)
def _float_avg(node: exp.Expr) -> exp.Expr:
    """AVG as FLOAT: T-SQL averages integers as an integer (avg of 1 and 2 is 1)."""
    if isinstance(node, exp.Avg) and not (isinstance(node.this, exp.Cast) and node.this.to.is_type(exp.DType.DOUBLE)):
        return exp.Avg(this=exp.cast(node.this.copy(), sql_type("DOUBLE")))
    return node


@on(exp.Pow)
def _float_power(node: exp.Expr) -> exp.Expr:
    """POWER of a FLOAT: T-SQL's POWER has the type of its base, so POWER(0.6, 3) is a DECIMAL(1, 1), 0.2 (DuckDB's is a
    DOUBLE, 0.216): the weights of a forecast's smoothing, powers of 1 - alpha, were cut to one decimal place."""
    if isinstance(node, exp.Pow) and not (isinstance(node.this, exp.Cast) and node.this.to.is_type(exp.DType.DOUBLE)):
        return exp.Pow(this=exp.cast(node.this.copy(), sql_type("DOUBLE")), expression=node.expression.copy())
    return node


def _signed(node: exp.Expr) -> exp.Expr | None:
    """A comparison of two numbers as a value, with each side written once: from the sign of their difference d, 1, 0 or
    empty as the comparison is (a >= b: sign(sign(d) + 1)). CASE WHEN p THEN 1 WHEN NOT p THEN 0 writes p twice, and
    a retail calendar nests such values: its statement grew past SQL Server's limit of an expression (error 8632)."""
    if not isinstance(node, (exp.GTE, exp.GT, exp.LTE, exp.LT, exp.EQ, exp.NEQ)) or not (_numeric(node.this) and _numeric(node.expression)):
        return None
    a, b = (node.expression, node.this) if isinstance(node, (exp.LTE, exp.LT)) else (node.this, node.expression)
    sign = exp.Anonymous(this="SIGN", expressions=[exp.Sub(this=exp.Paren(this=a.copy()), expression=exp.Paren(this=b.copy()))])
    one = exp.Literal.number(1)
    if isinstance(node, (exp.GTE, exp.LTE)):                                     # -1 -> 0, 0 -> 1, 1 -> 1
        return exp.Anonymous(this="SIGN", expressions=[exp.Add(this=sign, expression=one)])
    if isinstance(node, (exp.GT, exp.LT)):                                       # -1 -> 0, 0 -> 0, 1 -> 1
        return exp.Floor(this=exp.Div(this=exp.Paren(this=exp.Add(this=sign, expression=one)), expression=exp.Literal.number("2.0")))
    if isinstance(node, exp.EQ):
        return exp.Sub(this=one, expression=exp.Abs(this=sign))
    return exp.Abs(this=sign)


NUMERIC_TYPES = {exp.DataType.Type.INT, exp.DataType.Type.BIGINT, exp.DataType.Type.SMALLINT, exp.DataType.Type.DOUBLE,
                 exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL}


def _numeric(e: exp.Expr) -> bool:
    """Surely a number: a number, DATEDIFF, a cast to a number, floor, abs, least or greatest of numbers, arithmetic of numbers."""
    e = _unparen(e)
    if isinstance(e, exp.Literal):
        return not e.is_string
    if isinstance(e, exp.Neg):
        return _numeric(e.this)
    if isinstance(e, exp.Anonymous):
        return e.name.upper() in ("DATEDIFF", "DATEDIFF_BIG")
    if isinstance(e, exp.Cast):
        return e.to.this in NUMERIC_TYPES
    if isinstance(e, exp.DateDiff):
        return True
    if isinstance(e, (exp.Floor, exp.Ceil, exp.Abs)):
        return _numeric(e.this)
    if isinstance(e, (exp.Least, exp.Greatest)):
        return all(_numeric(x) for x in [e.this, *e.expressions])
    if isinstance(e, (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Mod)):
        return _numeric(e.this) and _numeric(e.expression)
    return False
