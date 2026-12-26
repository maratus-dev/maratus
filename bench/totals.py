"""Timing of total and subtotal rows: each level read again against GROUPING SETS over the one scan of the rows.

    python bench/totals.py DATA_DIR [threads] [runs]     # DATA_DIR holds rees46/rees46.duckdb

A total row of a request is the same request with a shorter `by`. Until 7 Dec 2026 each level was a body of its own in
the one statement, reading the facts again ("levels"). When every measure is a plain sum, count, min, max or average of
one scan, the engine now groups that scan by every level at once, `GROUP BY GROUPING SETS`, as SQL's ROLLUP does
("engine"). "any aggregate" writes the GROUPING SETS statement for any request of one scan (distinct counts too) from
the engine's body, to show why the engine does not do it for them. Each statement runs `runs` times in DuckDB,
in-process, the best time is shown, and the answers are compared with the levels'.
"""
from __future__ import annotations

import re
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, compiler
from maratus.compiler import parse
from maratus.request import SUBTOTAL, TOTAL, subtotal_flags
from maratus.totals import _total_order

REES46 = {
    "events: visitors and sessions by category and brand, November (67 M rows)":
        {"measures": ["visitors", "sessions"], "by": ["category", "brand"], "period": ["2019-11-01", "2019-11-30"], "subtotals": True, "totals": True},
    "events: visitors by category and day, November": {"measures": ["visitors"], "by": ["category", "day"], "period": ["2019-11-01", "2019-11-30"],
                                                       "fill": False, "subtotals": True, "totals": True},
    "purchases: revenue, items and buyers by category and brand": {"measures": ["revenue", "items", "buyers"], "by": ["category", "brand"],
                                                                   "subtotals": True, "totals": True},
}



def grouping_sets(engine: Engine, request: dict[str, Any]) -> str:
    """The request's statement with GROUPING SETS for any aggregate: its body (no total rows), the part's GROUP BY over
    every level, a flag from grouping() of the first key each level adds up."""
    q = parse(engine.model, request)
    body = engine.compile({k: v for k, v in request.items() if k not in ("totals", "subtotals")}).sql
    n = len(q.by)
    levels = [q.by.index(s) + 1 for s in q.subtotals] + ([0] if q.totals else [])
    keys = [f"r.k{j}" for j in range(n)]
    sets = ", ".join(f"({', '.join(keys[:m])})" for m in [n, *levels])
    assert body.count("p0 AS (") == 1 and "p1 AS (" not in body, "one part only"
    grouped = f"GROUP BY {', '.join(keys)})"
    assert body.count(grouped) == 1, body
    body = body.replace(grouped, f"GROUP BY GROUPING SETS ({sets}))")
    # a flag per rolled-up key: grouping() of the first key after the level is 1 where that key is added up
    flags = [*subtotal_flags(q.by, q.subtotals), *([TOTAL] if q.totals else [])]
    def key_of(f: str) -> int:
        return 0 if f == TOTAL else q.by.index(f[len(SUBTOTAL):])
    marks = ", ".join(f"grouping(r.k{key_of(f)}) AS __t{j}" for j, f in enumerate(flags))
    body = body.replace("p0 AS (SELECT ", f"p0 AS (SELECT {marks}, ", 1)
    body = body.replace("g AS (SELECT ", f"g AS (SELECT {', '.join(f'__t{j}' for j in range(len(flags)))}, ", 1)
    out = ", ".join(f'__t{j} = 1 AS "{f}"' for j, f in enumerate(flags))
    body = re.sub(r" FROM g ORDER BY .*$", f", {out} FROM g", body, flags=re.DOTALL)
    return f"SELECT * FROM ({body}) u ORDER BY {', '.join(_total_order(replace(q, limit=None), False))}"


def best(con: duckdb.DuckDBPyConnection, sql: str, runs: int) -> tuple[float, list[tuple[Any, ...]]]:
    times, rows = [], []
    for _ in range(runs):
        t = time.perf_counter()
        rows = con.execute(sql).fetchall()
        times.append(time.perf_counter() - t)
    return min(times), rows


def same(a: list[tuple[Any, ...]], b: list[tuple[Any, ...]]) -> bool:
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        for u, v in zip(x, y):
            if isinstance(u, float) and isinstance(v, float):
                if abs(u - v) > 1e-6 * max(1.0, abs(u), abs(v)):
                    return False
            elif u != v:
                return False
    return True


def main() -> None:
    data = Path(sys.argv[1])
    threads = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    runs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    print(f"DuckDB {duckdb.__version__}, {threads} threads, best of {runs}")
    for model, file, requests in [(ROOT / "bench" / "rees46" / "model.yaml", data / "rees46" / "rees46.duckdb", REES46),
                                  ]:
        con = duckdb.connect(str(file), read_only=True)
        con.execute(f"SET threads = {threads}")
        engine = Engine.from_file(model, con=con)
        print(f"\n{file.name}")
        for name, request in requests.items():
            one_scan = compiler._one_scan
            compiler._one_scan = lambda *args: None          # type: ignore[assignment]  # the statement as it was: a body per level
            try:
                levels = best(con, engine.compile(request).sql, runs)
            finally:
                compiler._one_scan = one_scan
            sql = engine.compile(request).sql
            now = best(con, sql, runs)
            sets = best(con, grouping_sets(engine, request), runs)
            print(f"  {name}: {len(levels[1])} rows; levels {levels[0]:.2f} s, engine {now[0]:.2f} s "
                  f"({'GROUPING SETS' if 'GROUPING SETS' in sql else 'levels'}), any aggregate {sets[0]:.2f} s"
                  + ("" if same(levels[1], now[1]) and same(levels[1], sets[1]) else "  ANSWERS DIFFER"))


if __name__ == "__main__":
    main()
