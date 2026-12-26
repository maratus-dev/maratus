"""Rollups on the REES46 dataset (411 million events) in DuckDB: typical requests read from the rows and from rollups.

    python bench/rees46/rollups.py DATA_DIR [threads]       # DATA_DIR holds rees46.duckdb (bench/rees46/prepare.py --duckdb)

The database file is attached read-only; the rollups are built in memory by `rollup_sql`, as of the last day of the
data, and again from the rows up to a month earlier (as a job that ran then): a request as of the last day reads those
up to their day and the rows after it. Each request runs three times both ways, the best time is shown, and the two
answers are compared.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Any

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, build, rollup_sql

AS_OF, STALE = "2020-04-30", "2020-03-31"
ROLLUPS = {
    "events_by_day": {"measures": ["views", "carts", "purchase_events"], "dimensions": ["category"]},
    "purchases_by_day": {"measures": ["revenue", "items", "avg_price"], "dimensions": ["category"]},
}
QUERIES = {
    "views, carts and cart rate by month and category": {"measures": ["views", "carts", "cart_rate"], "by": ["month", "category"]},
    "average price by month and category (a sum over a count)": {"measures": ["avg_price"], "by": ["month", "category"]},
    "views and carts of the last 7 days, by day, April": {"measures": ["views@last(7, day)", "carts@last(7, day)"], "by": ["day"],
                                                         "period": ["2020-04-01", "2020-04-30"]},
    "revenue a month earlier, by month": {"measures": ["revenue@shift(-1, month)"], "by": ["month"]},
}
LATE = {     # from the rollups built as of STALE, with the rows after it
    "built a month earlier: views, carts by month and category": {"measures": ["views", "carts", "cart_rate"], "by": ["month", "category"]},
    "built a month earlier: revenue and items by month": {"measures": ["revenue", "items"], "by": ["month"]},
}


def main() -> None:
    data = Path(sys.argv[1])
    threads = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    con.execute(f"ATTACH '{(data / 'rees46.duckdb').as_posix()}' AS src (READ_ONLY)")
    raw = yaml.safe_load((ROOT / "bench" / "rees46" / "model.yaml").read_text(encoding="utf-8"))
    raw["measures"]["avg_price"] = {"fact": "purchases", "agg": "avg", "expr": "price"}
    raw["rollups"] = ROLLUPS
    model = build(raw)
    tables = {t: f"src.{t}" for t in ("events", "purchases", "users", "products")}
    before = {f.table: f"(SELECT * FROM src.{f.table} WHERE {f.date} < DATE '{STALE}' + 1)" for f in (model.facts[r.fact] for r in model.rollups.values())}
    print(f"REES46, {threads} threads, DuckDB {duckdb.__version__}")
    for name in model.rollups:
        t = time.perf_counter()
        con.execute(f"CREATE TABLE {name} AS {rollup_sql(model, name, AS_OF, tables)}")
        print(f"{(time.perf_counter() - t) * 1000:8.0f} ms  build {name}: {con.execute(f'SELECT count(*) FROM {name}').fetchone()[0]:,} rows")
        con.execute(f"CREATE TABLE stale_{name} AS {rollup_sql(model, name, STALE, {**tables, **before})}")
    rows = Engine(model, tables, con=con, rollups={})
    rolled = Engine(model, tables, con=con, rollups=dict.fromkeys(model.rollups, AS_OF))
    late = Engine(model, {**tables, **{r.table: f"stale_{r.name}" for r in model.rollups.values()}}, con=con, rollups=dict.fromkeys(model.rollups, STALE))

    def best(engine: Engine, q: dict[str, Any]) -> float:
        times = []
        for _ in range(3):
            t = time.perf_counter()
            engine.run(q)
            times.append(time.perf_counter() - t)
        return min(times) * 1000
    print(f"{'rows':>8}  {'rollups':>8}  {'speed-up':>8}")
    for name, q, engine in [*((n, q, rolled) for n, q in QUERIES.items()), *((n, q, late) for n, q in LATE.items())]:
        q = {**q, "as_of": AS_OF}
        a, b = rows.run(q), engine.run(q)
        same = len(a.rows) == len(b.rows) and all(x == y or abs(x - y) <= 1e-6 * max(1.0, abs(x)) for r, s in zip(a.rows, b.rows)
                                                  for x, y in zip(r, s) if x is not None or y is not None)
        t0, t1 = best(rows, q), best(engine, q)
        print(f"{t0:6.0f} ms  {t1:6.0f} ms  {t0 / t1:7.1f}x  {name}{'' if same else '  DIFFERENT ANSWERS'}")


if __name__ == "__main__":
    main()
