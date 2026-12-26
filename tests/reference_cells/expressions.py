"""The model's SQL expressions evaluated in Python over one row, from sqlglot's tree."""
from __future__ import annotations

import datetime as dt
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from functools import cache
from typing import TYPE_CHECKING, Any

import sqlglot
from sqlglot import exp

from .periods import _Calendar, _start_of
from .values import NotCovered, _plain

if TYPE_CHECKING:
    from .query import _Query


def _truth(v: Any) -> bool:
    return v is True


def _and(a: Any, b: Any) -> Any:
    if a is False or b is False:
        return False
    if a is None or b is None:
        return None
    return True


def _or(a: Any, b: Any) -> Any:
    if a is True or b is True:
        return True
    if a is None or b is None:
        return None
    return False


def _num(v: Any) -> Any:
    return _plain(v)


def _cmp(op: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    try:
        if op == "=":
            return a == b
        if op == "<>":
            return a != b
        if op == "<":
            return a < b
        if op == "<=":
            return a <= b
        if op == ">":
            return a > b
        return a >= b
    except TypeError:
        return None


def _round(x: Any, n: int) -> Any:
    if x is None:
        return None
    if isinstance(x, int) and n >= 0:
        return x
    q = Decimal(1).scaleb(-n)
    return float(Decimal(str(x)).quantize(q, rounding=ROUND_HALF_UP))


def _date_diff(unit: str, a: Any, b: Any) -> Any:
    if a is None or b is None:
        return None
    unit = unit.lower()
    if isinstance(a, dt.datetime):
        a = a.replace(tzinfo=None)
    if isinstance(b, dt.datetime):
        b = b.replace(tzinfo=None)
    if unit == "day":
        if isinstance(a, dt.datetime) or isinstance(b, dt.datetime):
            aa = a if isinstance(a, dt.datetime) else dt.datetime.combine(a, dt.time())
            bb = b if isinstance(b, dt.datetime) else dt.datetime.combine(b, dt.time())
            return (bb.date() - aa.date()).days
        return (b - a).days
    if unit == "hour":
        aa = a if isinstance(a, dt.datetime) else dt.datetime.combine(a, dt.time())
        bb = b if isinstance(b, dt.datetime) else dt.datetime.combine(b, dt.time())
        return int((bb - aa).total_seconds() // 3600)
    if unit == "month":
        ad = a.date() if isinstance(a, dt.datetime) else a
        bd = b.date() if isinstance(b, dt.datetime) else b
        return (bd.year - ad.year) * 12 + bd.month - ad.month
    if unit == "year":
        ad = a.date() if isinstance(a, dt.datetime) else a
        bd = b.date() if isinstance(b, dt.datetime) else b
        return bd.year - ad.year
    raise NotCovered(f"date_diff unit {unit}")


def _like(v: Any, pat: Any) -> Any:
    if v is None or pat is None:
        return None
    rx = "^" + "".join(".*" if c == "%" else "." if c == "_" else re.escape(c) for c in str(pat)) + "$"
    return re.match(rx, str(v), re.DOTALL) is not None


def _fn(name: str, args: list[Any]) -> Any:
    if name in ("coalesce", "ifnull"):
        return next((a for a in args if a is not None), None)
    if name == "nullif":
        a, b = args
        return None if a is None or (a == b) else a
    if name == "greatest":
        vals = [a for a in args if a is not None]
        return max(vals) if vals else None
    if name == "least":
        vals = [a for a in args if a is not None]
        return min(vals) if vals else None
    if name == "abs":
        return None if args[0] is None else abs(args[0])
    if name == "round":
        return _round(args[0], int(args[1]) if len(args) > 1 else 0)
    if name in ("concat",):
        return "".join("" if a is None else str(a) for a in args)
    if name == "upper":
        return None if args[0] is None else str(args[0]).upper()
    if name == "lower":
        return None if args[0] is None else str(args[0]).lower()
    if name == "hour":
        v = args[0]
        if v is None:
            return None
        return v.hour if isinstance(v, dt.datetime) else 0
    if name == "date_diff":
        return _date_diff(str(args[0]), args[1], args[2])
    if name == "date_trunc":
        if args[1] is None:
            return None
        g = str(args[0]).lower()
        d = args[1].date() if isinstance(args[1], dt.datetime) else args[1]
        if g in ("day", "week", "month", "quarter", "year"):
            return _start_of(g, d, _Calendar(0, None, False))
        raise NotCovered(f"date_trunc unit {g}")
    raise NotCovered(f"SQL function {name}")


def _eval_sql(node: exp.Expression, env: dict[str, Any]) -> Any:
    match node:
        case exp.Paren():
            return _eval_sql(node.this, env)
        case exp.Literal():
            return node.this if node.is_string else (float(node.this) if any(c in node.this.lower() for c in (".", "e")) else int(node.this))
        case exp.Boolean():
            return bool(node.this)
        case exp.Null():
            return None
        case exp.Column():
            name = node.name
            if name in env:
                return env[name]
            raise NotCovered(f"column {name} in expression {node.sql()}")
        case exp.Cast():
            v = _eval_sql(node.this, env)
            t = node.to.this.name
            if v is None:
                return None
            if t == "DATE":
                if isinstance(v, str):
                    return dt.date.fromisoformat(v)
                return v.date() if isinstance(v, dt.datetime) else v
            if t in ("TIMESTAMP", "TIMESTAMPNTZ", "DATETIME"):
                if isinstance(v, str):
                    return dt.datetime.fromisoformat(v)
                return v
            if t in ("DOUBLE", "FLOAT", "DECIMAL", "REAL"):
                return float(v)
            if t in ("BIGINT", "INT", "INTEGER", "SMALLINT", "HUGEINT"):
                return int(v)
            if t == "TEXT":
                return str(v)
            raise NotCovered(f"CAST to {t}")
        case exp.Neg():
            v = _eval_sql(node.this, env)
            return None if v is None else -v
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div() | exp.IntDiv() | exp.Mod():
            a, b = _eval_sql(node.this, env), _eval_sql(node.expression, env)
            if a is None or b is None:
                return None
            if isinstance(node, exp.Add):
                if isinstance(a, dt.date) and not isinstance(a, dt.datetime) and isinstance(b, (int, float)):
                    return a + dt.timedelta(days=int(b))
                return a + b
            if isinstance(node, exp.Sub):
                if isinstance(a, dt.date) and not isinstance(a, dt.datetime) and isinstance(b, (int, float)):
                    return a - dt.timedelta(days=int(b))
                if isinstance(a, dt.date) and isinstance(b, dt.date):
                    return (a - b).days
                return a - b
            if isinstance(node, exp.Mul):
                return a * b
            if isinstance(node, exp.IntDiv):
                if b == 0:
                    raise NotCovered("division by zero in a model expression")
                if isinstance(a, int) and isinstance(b, int):
                    return int(a / b)
                return a / b
            if isinstance(node, exp.Mod):
                if b == 0:
                    raise NotCovered("division by zero in a model expression")
                return math.fmod(a, b) if isinstance(a, float) or isinstance(b, float) else a - int(a / b) * b
            if b == 0:
                raise NotCovered("division by zero in a model expression")
            return a / b
        case exp.EQ() | exp.NEQ() | exp.LT() | exp.LTE() | exp.GT() | exp.GTE():
            op = {"EQ": "=", "NEQ": "<>", "LT": "<", "LTE": "<=", "GT": ">", "GTE": ">="}[type(node).__name__]
            return _cmp(op, _eval_sql(node.this, env), _eval_sql(node.expression, env))
        case exp.And():
            return _and(_eval_sql(node.this, env), _eval_sql(node.expression, env))
        case exp.Or():
            return _or(_eval_sql(node.this, env), _eval_sql(node.expression, env))
        case exp.Not():
            v = _eval_sql(node.this, env)
            return None if v is None else not v
        case exp.Is():
            a, b = _eval_sql(node.this, env), _eval_sql(node.expression, env)
            return a is None if b is None else a == b
        case exp.Between():
            x, lo, hi = _eval_sql(node.this, env), _eval_sql(node.args.get("low"), env), _eval_sql(node.args.get("high"), env)
            return _and(_cmp(">=", x, lo), _cmp("<=", x, hi))        # below the first bound: false, whatever an empty second one
        case exp.In():
            x = _eval_sql(node.this, env)
            vals = [_eval_sql(e, env) for e in node.expressions]
            if x is None:
                return None
            return x in vals
        case exp.Like():
            return _like(_eval_sql(node.this, env), _eval_sql(node.expression, env))
        case exp.Case():
            subject = _eval_sql(node.args["this"], env) if node.args.get("this") is not None else None
            for if_ in node.args.get("ifs", []):
                cond = _eval_sql(if_.args["this"], env)
                if node.args.get("this") is not None:
                    hit = subject is not None and cond is not None and subject == cond
                else:
                    hit = _truth(cond)
                if hit:
                    return _eval_sql(if_.args["true"], env)
            return _eval_sql(node.args["default"], env) if node.args.get("default") is not None else None
        case exp.DPipe():
            a, b = _eval_sql(node.this, env), _eval_sql(node.expression, env)
            return None if a is None or b is None else str(a) + str(b)
        case exp.Concat():
            return _fn("concat", [_eval_sql(e, env) for e in node.expressions])
        case exp.Coalesce():
            return _fn("coalesce", [_eval_sql(node.this, env), *[_eval_sql(e, env) for e in node.expressions]])
        case exp.Nullif():
            return _fn("nullif", [_eval_sql(node.this, env), _eval_sql(node.expression, env)])
        case exp.Greatest() | exp.Least():
            return _fn("greatest" if isinstance(node, exp.Greatest) else "least",
                       [_eval_sql(node.this, env), *[_eval_sql(e, env) for e in node.expressions]])
        case exp.Abs():
            return _fn("abs", [_eval_sql(node.this, env)])
        case exp.Round():
            dec = _eval_sql(node.args["decimals"], env) if node.args.get("decimals") is not None else 0
            return _fn("round", [_eval_sql(node.this, env), dec])
        case exp.Upper() | exp.Lower():
            return _fn(type(node).__name__.lower(), [_eval_sql(node.this, env)])
        case exp.Hour():
            return _fn("hour", [_eval_sql(node.this, env)])
        case exp.DateDiff():
            unit = node.args["unit"].name if node.args.get("unit") is not None else "day"
            return _fn("date_diff", [unit, _eval_sql(node.expression, env), _eval_sql(node.this, env)])
        case exp.Anonymous():
            return _fn(node.name.lower(), [_eval_sql(e, env) for e in node.expressions])
        case exp.DataType() | exp.Identifier():
            raise NotCovered(f"SQL expression part {type(node).__name__}")
    raise NotCovered(f"SQL expression {type(node).__name__} ({node.sql()})")


@cache
def _parse_sql(text: str) -> exp.Expression:
    try:
        return sqlglot.parse_one(text, read="duckdb")
    except Exception as e:  # sqlglot's ParseError and its kin
        raise NotCovered(f"SQL expression {text!r}: {e}") from e


_PLACEHOLDER = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@cache
def _prepare_sql(text: str) -> tuple[str, tuple[str, ...]]:
    names: list[str] = []

    def sub(m: re.Match[str]) -> str:
        n = m.group(1)
        if n not in names:
            names.append(n)
        return f"__ph_{n}"
    return _PLACEHOLDER.sub(sub, text), tuple(names)


class _Sql:
    """Expression evaluation over one row of raw tables (with {dimension} and {as_of} placeholders)."""

    def __init__(self, q: _Query):
        self.q = q

    def eval_sql(self, text: str, env: dict[str, Any], extra: dict[str, Any] | None = None, formula: bool = False) -> Any:
        if formula:
            ast = _parse_sql(text)
            return _eval_sql(ast, env)
        sql, names = _prepare_sql(text)
        e = dict(env)
        for n in names:
            if extra is not None and n in extra:
                e[f"__ph_{n}"] = extra[n]
            else:
                raise NotCovered(f"placeholder {{{n}}} in {text!r}")
        return _eval_sql(_parse_sql(sql), e)
