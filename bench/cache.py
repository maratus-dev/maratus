"""A request answered from the result cache against the same request run on the database: the synthetic shop.

    python bench/cache.py [orders] [threads] [runs]        # 1 000 000 orders, 4 threads, best of 5 by default

The data is the test shop scaled up, as in bench/bench.py. Shown for each request: the best time of a run on the
database (no cache), the best time of a hit (compiling the request included, which a hit does not skip: the key is the
SQL text) and the time of compiling alone, the floor of a hit.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

import duckdb
from conftest import DATA, MODEL

from maratus import Cache, Engine

REQUESTS = {
    "revenue and buyers by month": {"measures": ["revenue", "buyers"], "by": ["month"]},
    "arpu@D30@no_whales by cohort month": {"measures": ["arpu@D30@no_whales"], "by": ["cohort_month"]},
    "revenue by day and country": {"measures": ["revenue"], "by": ["day", "country"]},
}


def best(f, runs: int) -> float:
    out = float("inf")
    for _ in range(runs):
        t = time.perf_counter()
        f()
        out = min(out, time.perf_counter() - t)
    return out


def main() -> None:
    orders, threads = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000, int(sys.argv[2]) if len(sys.argv) > 2 else 4
    runs = int(sys.argv[3]) if len(sys.argv) > 3 else 5
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    con.execute(DATA.replace("range(1, 5001)", f"range(1, {orders + 1})").replace("% 400 AS INTEGER) AS c", f"% {max(orders // 10, 400)} AS INTEGER) AS c"))
    plain, cached = Engine.from_file(MODEL, con=con), Engine.from_file(MODEL, con=con, cache=Cache(version=lambda: 1))
    print(f"{orders} orders, {threads} threads, best of {runs}: on the database / from the cache / compiling alone")
    for name, request in REQUESTS.items():
        request = {**request, "as_of": "2026-04-01"}
        cached.run(request)                                        # the first run fills the cache
        db, hit, compiling = (best(lambda r=request: plain.run(r), runs), best(lambda r=request: cached.run(r), runs),
                              best(lambda r=request: plain.compile(r), runs))
        print(f"{name}: {1000 * db:.1f} ms / {1000 * hit:.2f} ms / {1000 * compiling:.2f} ms")


if __name__ == "__main__":
    main()
