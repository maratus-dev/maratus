"""SQL literals, and DuckDB as a calculator of the model's expressions over values already picked, with its bounded memo."""
from __future__ import annotations

import datetime as dt
import functools
import math
import re
from collections import OrderedDict
from decimal import Decimal
from typing import Any

import sqlglot
from sqlglot import exp

from .instants import Clock, apart, from_database, moment, session, wall


def lit(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, (float, Decimal)):
        return f"CAST('{float(v)}' AS DOUBLE)" if math.isinf(v) else f"CAST({float(v)!r} AS DOUBLE)"        # the bin below the first edge
    if moment(v):
        return f"TIMESTAMPTZ '{v.utc.isoformat(sep=' ')}+00'"
    if isinstance(v, dt.datetime):
        return f"TIMESTAMP '{v.isoformat(sep=' ')}'"
    if isinstance(v, dt.date):
        return f"DATE '{v.isoformat()}'"
    if isinstance(v, str):
        return "'" + v.replace("'", "''") + "'"
    raise TypeError(v)


CALCULATED_MAX = 25_000        # distinct rows of an expression kept in the memo (bounded memory, 22 Dec 2026)
CALCULATED: OrderedDict[tuple[str, tuple[str, ...], tuple], Any] = OrderedDict()
_NAMES: dict[tuple[str, ...], tuple[str, ...]] = {}


def _typed(v: Any) -> Any:
    """A value as a key of SQL's types: 1, 1.0, True and Decimal(1) are one key in Python, not in SQL."""
    if isinstance(v, bool):
        return ("b", v)
    if moment(v):
        return ("z", v.utc, v.zone)
    if isinstance(v, float):
        return ("f", v)
    if isinstance(v, Decimal):
        return ("d", v)
    return v


def _to_places(node: exp.Expr, x: str) -> str:
    """round, floor, ceil and trunc of a formula over x (SEMANTICS section 5, "Rounded values"): the digits x is written with as a decimal of six
    places more than are asked for (a cast from the double itself multiplies in doubles), then DuckDB's own function of a decimal, which is exact. A value too large for such a decimal has no such places."""
    n = node.args.get("decimals")
    n = 0 if n is None else int(n.sql(dialect="duckdb"))
    x, tens = f"CAST(({x}) AS DOUBLE)", 1
    if n < 0:
        x, tens, n = f"({x} / 1e{-n})", f"1e{-n}", 0
    exact, fn = f"TRY_CAST(CAST({x} AS VARCHAR) AS DECIMAL(38, {n + 6}))", type(node).__name__.lower()
    done = {"round": f"round({exact}, {n})", "trunc": f"CASE WHEN {exact} < 0 THEN -1 ELSE 1 END * floor(abs({exact}) * CAST(1{'0' * n} AS HUGEINT)) / 1e{n}"}.get(fn, f"{fn}({exact})")
    return f"(coalesce(CAST({done} AS DOUBLE), {x}) * {tens} + 0)"


@functools.lru_cache(maxsize=4096)
def divided(expr: str) -> str:
    """A formula with `a / b`, `a // b` and `a % b` empty where b is 0 or empty (SEMANTICS section 3: as DAX's DIVIDE):
    every divisor written as nullif(b, 0). And power, sqrt, ln, exp empty outside their domain (the same section):
    each written as a CASE that lists where it has a value. And round, floor, ceil and trunc by one rule (_to_places)."""
    def put(node: exp.Expr) -> exp.Expr:
        if isinstance(node, (exp.Div, exp.IntDiv, exp.Mod)):
            node.set("expression", exp.Nullif(this=node.expression.copy(), expression=exp.Literal.number(0)))
        if isinstance(node, (exp.Round, exp.Floor, exp.Ceil, exp.Trunc)):
            return sqlglot.parse_one(_to_places(node, node.this.copy().transform(put).sql(dialect="duckdb")), read="duckdb")
        if isinstance(node, (exp.Sqrt, exp.Ln, exp.Exp, exp.Pow)):
            for key in ("this", "expression"):          # those inside first: a node replaced is not visited again
                if node.args.get(key) is not None:
                    node.set(key, node.args[key].transform(put))
            x = f"({node.this.sql(dialect='duckdb')})"
            match node:
                case exp.Sqrt():
                    inside = f"{x} >= 0"
                case exp.Ln():
                    inside = f"{x} > 0"
                case exp.Exp():
                    inside = f"{x} < 701"
                case _:
                    b = f"({node.expression.sql(dialect='duckdb')})"
                    inside = f"NOT coalesce(({x} < 0 AND {b} <> floor({b})) OR ({x} = 0 AND {b} < 0), FALSE)"
            return sqlglot.parse_one(f"CASE WHEN {inside} THEN {node.sql(dialect='duckdb')} END", read="duckdb")
        return node
    return sqlglot.parse_one(expr, read="duckdb").transform(put).sql(dialect="duckdb")


def calc(con, expr: str, names: list[str], rows: list[tuple], alias: str = "t") -> list[Any]:
    """`expr` over each tuple of values (named `names`), in the order of `rows`. A tuple computed before is not computed
    again: the windows of an answer read the same rows of a fact once per window, and DuckDB parsed the VALUES of each
    for seconds (a request with four windows took 130 s, most of it here). A value that is a moment is given
    as one, in a session of its zone (instants.py)."""
    if not rows:
        return []
    timed = {i for i in range(len(names)) if isinstance(next((r[i] for r in rows if r[i] is not None), None), Clock)}       # a column holds values of one kind
    read = timed and {i for i in timed if re.search(rf"\b{re.escape(names[i])}\b", expr)}
    if timed:                   # a moment the text does not read is any value
        rows = [tuple(v if i in read else wall(v) for i, v in enumerate(r)) for r in rows]
        # a clock of no known place beside another moment: the time between them is not known
        rows = [tuple(None if i in read and isinstance(v, Clock) and not moment(v) and any(moment(r[k]) for k in read) else v for i, v in enumerate(r)) for r in rows]
    if any(moment(r[i]) for r in rows for i in read):
        return _in_zones(con, expr, names, rows, alias, read)
    return _calc(con, expr, names, rows, alias, None, read or set())


def _in_zones(con, expr: str, names: list[str], rows: list[tuple], alias: str, read: set[int]) -> list[Any]:
    """Each tuple in a session of the zone of its moments. One with moments of two zones is computed in both: what differs is read off one clock in the
    zone of the other, which no session reads."""
    def zones(r: tuple) -> tuple[str, ...]:
        return tuple(dict.fromkeys(v.zone for v in r if moment(v)))
    by: dict[str | None, list[int]] = {}
    for j, r in enumerate(rows):
        for z in zones(r) or (None,):
            by.setdefault(z, []).append(j)
    out: dict[int, Any] = {}
    for z, js in by.items():
        for j, v in zip(js, _calc(con, expr, names, [rows[j] for j in js], alias, z, read), strict=True):
            if j in out and out[j] != v:
                raise NotImplementedError(f"{expr}: reads the clocks of two zones")
            out[j] = v
    return [out[j] for j in range(len(rows))]


def _calc(con, expr: str, names: list[str], rows: list[tuple], alias: str, zone: str | None, timed: set[int]) -> list[Any]:
    """`timed`: the positions of times, whose empty value has their type."""
    empty = f"CAST(NULL AS TIMESTAMP{'TZ' if zone else ''})"
    name_key = _NAMES.setdefault((alias, *names), (alias, *names))
    keys = [(expr, name_key, tuple(_typed(v) for v in r)) for r in rows]
    out: dict[tuple, Any] = {}
    missing: dict[tuple, tuple] = {}
    for key, r in zip(keys, rows):
        if key in CALCULATED:
            CALCULATED.move_to_end(key)
            out[key] = CALCULATED[key]
        elif key not in missing:
            missing[key] = r
    todo = list(missing)
    for start in range(0, len(todo), 500):
        chunk = todo[start:start + 500]
        values = ", ".join("(" + ", ".join([str(j), *(empty if v is None and i in timed else lit(v) for i, v in enumerate(missing[k]))]) + ")" for j, k in enumerate(chunk))
        cols = ", ".join(["__j", *(f'"{n}"' for n in names)])
        with session(con, zone):
            text = expr if zone is None else apart(con, expr, f"(VALUES {values}) AS {alias}({cols})")
            for j, v in con.execute(f"SELECT __j, ({text}) FROM (VALUES {values}) AS {alias}({cols})").fetchall():
                out[chunk[j]] = v if zone is None else from_database(v, zone)
        for k in chunk:
            CALCULATED[k] = out[k]
        while len(CALCULATED) > CALCULATED_MAX:            # the oldest leave first; a later piece computes them again
            CALCULATED.popitem(last=False)
    return [out[key] for key in keys]
