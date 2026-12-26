"""Timing of typical queries read from the rows and from rollups, on the synthetic shop scaled up.

    python bench/rollups.py [orders] [threads]      # defaults: 10_000_000 orders, 4 threads

The rollups are those a shop would declare (below), built once with `rollup_sql` as dbt would; the build time and size
of each is printed. Each query runs three times both ways, the best time is shown, and the two answers are compared.
The time with rollups includes reading the day each rollup was built as of (one query of the catalog: the tables carry
it in their comments). Then the same rollups built as of STALE (from the rows up to that day, as a job that ran then):
a request as of AS_OF reads them up to that day and the rows after it. Last, the time to read the days the rollups were
built as of: from the comments in one query, and from the column `__as_of` of each table.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from conftest import DATA, MODEL

from maratus import Engine, build, rollup_sql

AS_OF = "2026-03-20"
LAST, STALE = "2026-05-10", "2026-05-03"      # the day after the last order, and a week before: rollups built then, rows loaded every day since
ROLLUPS = {
    "orders_by_day": {"measures": ["revenue", "orders", "avg_amount"], "dimensions": ["channel", "country"]},
    "orders_by_month": {"measures": ["revenue", "orders", "avg_amount"], "dimensions": ["channel"], "grain": "month"},
    "orders_cohorts": {"measures": ["revenue", "orders"], "dimensions": ["acq_channel", "country"], "cohort": True},
    "customers_cohorts": {"measures": ["new_customers"], "dimensions": ["acq_channel", "country"], "cohort": True},
    "spend_by_day": {"measures": ["spend"], "dimensions": ["channel", "acq_channel"]},
    # grouped by the key of campaigns: `agency` (of the campaigns table's join to agencies) is answered by a join to it
    "orders_by_campaign": {"measures": ["revenue", "orders"], "dimensions": ["campaign_key"], "grain": "month"},
}
QUERIES = {
    "revenue and average order by month": {"measures": ["revenue", "aov", "aov@paid"], "by": ["month"], "as_of": AS_OF},
    "two facts: revenue, spend, roas by month and channel": {"measures": ["revenue", "spend", "roas"], "by": ["month", "channel"], "as_of": AS_OF},
    "revenue by day and country, a quarter": {"measures": ["revenue", "orders"], "by": ["day", "country"],
                                              "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
    "distinct buyers by country (buyers from rows)": {"measures": ["buyers", "revenue"], "by": ["country"], "as_of": AS_OF},
    "cohorts: arpu and orders in the first week": {"measures": ["new_customers@D7", "arpu@D7", "orders@D7"], "by": ["cohort_month", "acq_channel"],
                                                   "as_of": AS_OF},
    "cohort triangle by life_week": {"measures": ["revenue", "new_customers", "arpu"], "by": ["cohort_month", "life_week"], "as_of": AS_OF},
    "cohorts with 1% trimmed (trim from rows)": {"measures": ["arpu@D7", "arpu@D7@no_whales"], "by": ["cohort_month", "acq_channel"], "as_of": AS_OF},
    "average amount by month and channel (a sum over a count)": {"measures": ["avg_amount"], "by": ["month", "channel"], "as_of": AS_OF},
    "revenue of the last 7 days and month to date, by day, a quarter": {"measures": ["revenue@last(7, day)", "orders@to_date(month)"], "by": ["day"],
                                                                        "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF},
    "revenue a month earlier, by month and channel": {"measures": ["revenue@shift(-1, month)"], "by": ["month", "channel"], "as_of": AS_OF},
    "revenue and orders by month and agency (a rollup through the campaign key)": {"measures": ["revenue", "orders"], "by": ["month", "agency"],
                                                                                   "as_of": "2026-03-31"},
}
LATE = {     # read from the rollups built as of STALE, with the rows after it
    "built a week before: revenue and orders by month": {"measures": ["revenue", "orders", "aov"], "by": ["month"], "as_of": LAST},
    "built a week before: revenue by month and country": {"measures": ["revenue"], "by": ["month", "country"], "as_of": LAST},
    "built a week before: cohorts, arpu in the first week": {"measures": ["new_customers@D7", "arpu@D7"], "by": ["cohort_month", "acq_channel"],
                                                             "as_of": LAST},
}


def main() -> None:
    orders = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000_000
    threads = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    con.execute(DATA.replace("range(1, 5001)", f"range(1, {orders + 1})").replace("% 400 AS INTEGER) AS c", f"% {max(orders // 10, 400)} AS INTEGER) AS c"))
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["avg_amount"] = {"fact": "orders", "agg": "avg", "expr": "amount"}
    raw["dimensions"]["campaign_key"] = {"table": "campaigns", "expr": "campaign_id"}
    raw["rollups"] = ROLLUPS
    model = build(raw)
    print(f"{orders:,} orders, {con.execute('SELECT count(*) FROM customers').fetchone()[0]:,} customers, {threads} threads, DuckDB {duckdb.__version__}")
    rows_engine, rolled = Engine(model, con=con, rollups={}), Engine(model, con=con)
    before = {f.table: f"(SELECT * FROM {f.table} WHERE {f.date} <= DATE '{STALE}')" for f in (model.facts[r.fact] for r in model.rollups.values())}
    for name in model.rollups:
        t = time.perf_counter()
        con.execute(f"CREATE TABLE {name} AS {rolled.rollup_sql(name, '2026-06-30')}")
        n = con.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
        print(f"{(time.perf_counter() - t) * 1000:8.0f} ms  build {name}: {n:,} rows")
        con.execute(rolled.rollup_comment_sql(name, "2026-06-30"))
        con.execute(f"CREATE TABLE stale_{name} AS {rollup_sql(model, name, STALE, before)}")
        con.execute(f"COMMENT ON TABLE stale_{name} IS '__as_of={STALE}'")
    late = Engine(model, tables={r.table: f"stale_{r.name}" for r in model.rollups.values()}, con=con)

    def best(run) -> float:
        times = []
        for _ in range(3):
            t = time.perf_counter()
            run()
            times.append(time.perf_counter() - t)
        return min(times) * 1000

    print(f"{'rows':>8}  {'rollups':>8}  {'speed-up':>8}")
    for name, q in [*((n, (q, rolled)) for n, q in QUERIES.items()), *((n, (q, late)) for n, q in LATE.items())]:
        q, rolled_engine = q
        a, b = rows_engine.run(q), rolled_engine.run(q)
        same = len(a.rows) == len(b.rows) and all(x == y or abs(x - y) <= 1e-6 * max(1.0, abs(x)) for r, s in zip(a.rows, b.rows)
                                                  for x, y in zip(r, s) if x is not None or y is not None)
        used = [n for n in model.rollups if f"FROM {n} AS r" in b.sql or f"FROM stale_{n} AS r" in b.sql]
        t0, t1 = best(lambda q=q: rows_engine.run(q)), best(lambda q=q, e=rolled_engine: e.run(q))
        print(f"{t0:6.0f} ms  {t1:6.0f} ms  {t0 / t1:7.1f}x  {name}{'' if same else '  DIFFERENT ANSWERS'}  [{', '.join(used) or 'no rollup'}]")
    for name in model.rollups:     # the same tables without their comments: the column of each is read
        con.execute(f"CREATE VIEW plain_{name} AS SELECT * FROM {name}")
    plain = Engine(model, tables={r.table: f"plain_{r.name}" for r in model.rollups.values()}, con=con)
    assert rolled.built() == plain.built()

    def calls(engine: Engine) -> float:
        t = time.perf_counter()
        for _ in range(100):
            engine.built()
        return (time.perf_counter() - t) * 10
    print(f"the days {len(model.rollups)} rollups were built as of: {min(calls(plain) for _ in range(3)):.2f} ms from their columns, "
          f"{min(calls(rolled) for _ in range(3)):.2f} ms from their comments")


if __name__ == "__main__":
    main()
