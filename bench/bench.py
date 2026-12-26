"""Timing of typical queries on synthetic data, to see what an optimisation really gives.

    python bench/bench.py [orders] [threads]      # defaults: 10_000_000 orders, 8 threads

The data is the test shop scaled up (one customer per ten orders), generated in memory.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from conftest import DATA, MODEL

from maratus import Engine

AS_OF = "2026-03-20"
QUERIES = {
    "revenue and average order by month": {"measures": ["revenue", "aov", "aov@paid"], "by": ["month"]},
    "two facts: revenue, spend, roas by month and channel": {"measures": ["revenue", "spend", "roas"], "by": ["month", "channel"]},
    "distinct buyers by country": {"measures": ["buyers", "revenue"], "by": ["country"]},
    "cohorts: arpu and retention": {"measures": ["new_customers@D7", "arpu@D7", "retention@DAY7"], "by": ["cohort_month", "acq_channel"], "as_of": AS_OF},
    "cohorts with 1% trimmed": {"measures": ["arpu@D7", "arpu@D7@no_whales"], "by": ["cohort_month", "acq_channel"], "as_of": AS_OF},
    "six measures at once": {"measures": ["new_customers@D7", "arpu@D7", "arpu@D7@no_whales", "retention@DAY7", "roas@D7", "revenue@share(paid)"],
                             "by": ["cohort_month", "acq_channel"], "as_of": AS_OF},
    "by orders in the visit, one month, one country": {"measures": ["revenue", "orders"], "by": ["visit_orders"], "period": ["2026-02-01", "2026-02-28"],
                                                       "filters": {"country": "DE"}, "as_of": AS_OF},
}
BASELINE = "SELECT date_trunc('month', order_date), sum(amount), sum(amount) / count(*) FROM orders GROUP BY 1"


def main() -> None:
    orders = int(sys.argv[1]) if len(sys.argv) > 1 else 10_000_000
    threads = int(sys.argv[2]) if len(sys.argv) > 2 else 8
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    con.execute(DATA.replace("range(1, 5001)", f"range(1, {orders + 1})").replace("% 400 AS INTEGER) AS c", f"% {max(orders // 10, 400)} AS INTEGER) AS c"))
    engine = Engine.from_file(MODEL, con=con)
    print(f"{orders:,} orders, {con.execute('SELECT count(*) FROM customers').fetchone()[0]:,} customers, {threads} threads, DuckDB {duckdb.__version__}")

    def best(run) -> float:
        times = []
        for _ in range(3):
            t = time.perf_counter()
            run()
            times.append(time.perf_counter() - t)
        return min(times) * 1000

    for name, q in QUERIES.items():
        print(f"{best(lambda q=q: engine.run(q)):8.0f} ms  {name}")
    print(f"{best(lambda: con.execute(BASELINE).fetchall()):8.0f} ms  by hand: revenue and average order by month, no joins")


if __name__ == "__main__":
    main()
