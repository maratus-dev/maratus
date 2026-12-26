"""Why revenue by orders is not revenue: the difference between the two on the store model (docs/design/difference.md).

    python bench/store/difference.py STORE_DIR [--threads N] [--memory 16GB]

`revenue` adds up every purchase; `order_revenue` adds up the orders (a session's purchases), so a purchase without a
session is in the first and not in the second. The difference splits the difference of the two, by month, and once more
for April 2020 with the electronics filter of a dashboard added on one side, so that two differences share it; then the
purchases of April on one side only (`difference_rows`), each with the difference that leaves it out; and two differences of a
ratio split inside it (`split`): the average order by its revenue and its orders, the conversion of views by category
into mix and rate (with the period alone different, the same numbers as `mix_rate`; bench/store/change.py); and a
query written by hand (finance's electronics revenue by month) read as a request and compared to the model's.
Prints each answer and its time (best of 3; the statement is one).
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine

MODEL = Path(__file__).with_name("model.yaml")
AS_OF = "2020-04-30"
DIFFERENCES = {
    "by month": ({"measures": ["revenue", "order_revenue"], "by": ["month"], "period": ["2019-10-01", "2020-04-30"], "as_of": AS_OF}, None),
    "April, a dashboard against finance": (
        {"measures": ["revenue"], "period": ["2020-04-01", "2020-04-30"], "as_of": AS_OF},
        {"measures": ["order_revenue"], "period": ["2020-04-01", "2020-04-30"], "filters": {"category": "electronics"}, "as_of": AS_OF}),
}

APRIL = {"measures": ["revenue"], "period": ["2020-04-01", "2020-04-30"], "as_of": AS_OF}
ROWS = {"April": (APRIL, {**APRIL, "measures": ["order_revenue"]}),
        "April, a dashboard against finance": DIFFERENCES["April, a dashboard against finance"]}

MARCH, APRIL = ["2020-03-01", "2020-03-31"], ["2020-04-01", "2020-04-30"]
SPLITS = {
    "the average order, March against April of electronics": (
        {"measures": ["aov"], "period": MARCH, "as_of": AS_OF}, {"measures": ["aov@electronics"], "period": APRIL, "as_of": AS_OF}, "formula"),
    "view to purchase by category, March against April": (
        {"measures": ["view_to_purchase"], "by": ["category"], "totals": True, "min_group": False, "period": MARCH, "as_of": AS_OF},
        {"measures": ["view_to_purchase"], "by": ["category"], "totals": True, "min_group": False, "period": APRIL, "as_of": AS_OF}, "mix"),
}

# finance's query, written by hand: electronics revenue by month, the products joined inner, purchases of 0 left out
OUTSIDE = ("""SELECT date_trunc('month', p.event_time) AS month, sum(p.price) AS revenue
FROM purchases p JOIN products pr ON pr.product_id = p.product_id
WHERE pr.category = 'electronics' AND p.price > 0 AND p.event_time >= '2020-01-01' AND p.event_time < '2020-05-01'
GROUP BY 1""", {"measures": ["order_revenue@electronics"], "by": ["month"], "period": ["2020-01-01", "2020-04-30"], "as_of": AS_OF})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("store", type=Path, help="the folder of store.duckdb")
    ap.add_argument("--threads", type=int)
    ap.add_argument("--memory", default="16GB")
    a = ap.parse_args()
    con = duckdb.connect(str(a.store / "store.duckdb"), read_only=True)
    con.execute(f"SET memory_limit = '{a.memory}'")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")
    engine = Engine.from_file(MODEL, con=con)
    for name, (start, end) in DIFFERENCES.items():
        times = []
        for _ in range(3):
            t = time.perf_counter()
            result = engine.difference(start, end)
            times.append(time.perf_counter() - t)
        print(f"## {name}: {min(times):.2f} s (best of 3)\n")
        print(result.text(max_rows=None), end="\n\n")
    for name, (start, end, split) in SPLITS.items():
        times = []
        for _ in range(3):
            t = time.perf_counter()
            result = engine.difference(start, end, split=split)
            times.append(time.perf_counter() - t)
        print(f"## split {split}, {name}: {min(times):.2f} s (best of 3)\n")
        rows = result.rows if split == "formula" else [r for r in result.rows if r[-1]]
        print("\n".join(" | ".join(str(x) for x in r) for r in rows), end="\n\n")
        print("\n".join(result.notes), end="\n\n")
    for name, (start, end) in ROWS.items():
        times = []
        for _ in range(3):
            t = time.perf_counter()
            result = engine.difference_rows(start, end, columns=["category", "brand"], limit=10)
            times.append(time.perf_counter() - t)
        print(f"## rows on one side only, {name}: {min(times):.2f} s (best of 3)\n")
        print(result.text(max_rows=None), end="\n\n")
    times = []
    for _ in range(3):
        t = time.perf_counter()
        result = engine.difference_sql(*OUTSIDE)
        times.append(time.perf_counter() - t)
    print(f"## a query from outside against order_revenue@electronics: {min(times):.2f} s (best of 3)\n")
    print(result.text(max_rows=None), end="\n\n")


if __name__ == "__main__":
    main()
