"""Timing of states (facts of intervals) read by day over a long span, to see what an optimisation of them gives.

    python bench/states.py [subscriptions] [threads]       # the test shop's subscriptions, scaled, in memory

Each request runs three times; the best time is shown, with the hand-written query next to it where there is one.
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from conftest import DATA, MODEL

from maratus import Engine
from maratus.model import build

SHOP = {
    "subscriptions (count) by day": {"measures": ["live_subscriptions"], "by": ["day"]},
    "subscriptions (count) by day and plan": {"measures": ["live_subscriptions"], "by": ["day", "plan"]},
    "mrr (sum) by day": {"measures": ["mrr"], "by": ["day"]},
    "mrr and opening by month": {"measures": ["mrr", "live_subscriptions", "live_subscriptions_before"], "by": ["month"]},
    "subscribers (count_distinct) by day": {"measures": ["subscribers"], "by": ["day"]},
}
SHOP_BY_HAND = """
WITH d AS (SELECT started_on AS day, 1 AS n FROM subscriptions
           UNION ALL SELECT ended_on, -1 FROM subscriptions WHERE ended_on IS NOT NULL AND ended_on > started_on),
r AS (SELECT day, sum(sum(n)) OVER (ORDER BY day) AS n FROM d GROUP BY day)
SELECT c.day, (SELECT n FROM r WHERE r.day <= c.day ORDER BY r.day DESC LIMIT 1)
FROM (SELECT CAST(range AS DATE) AS day FROM range(DATE '2020-01-01', DATE '2026-03-21', INTERVAL 1 DAY)) c
"""
LIMIT = 600          # seconds a request may run before it is interrupted
MEMORY = "4GB"       # other work shares the machine


def best(con, run, times: int = 3) -> str:
    """The best time of `times` runs and the rows of the answer; a run longer than LIMIT is interrupted."""
    out, rows = [], 0
    for _ in range(times):
        timer = threading.Timer(LIMIT, con.interrupt)
        timer.start()
        t = time.perf_counter()
        try:
            rows = len(run())
        except (duckdb.InterruptException, duckdb.OutOfMemoryException) as e:
            return f"   > {time.perf_counter() - t:.0f} s ({type(e).__name__})"
        finally:
            timer.cancel()
        out.append(time.perf_counter() - t)
    return f"{min(out):8.2f} s ({rows:,} rows)"


def connect(path: str, threads: int):
    con = duckdb.connect(path, read_only=path != ":memory:")
    con.execute(f"SET threads = {threads}")
    con.execute(f"SET memory_limit = '{MEMORY}'")
    return con


def shop(n: int, threads: int) -> None:
    con = connect(":memory:", threads)
    # the shop's subscriptions over six years instead of four months, n customers instead of 400
    con.execute(DATA.replace("FROM range(1, 401) t(c) WHERE hash(c, 20)", f"FROM range(1, {n + 1}) t(c) WHERE hash(c, 20)")
                .replace("DATE '2025-12-15' + CAST((c * 13) % 120 AS INTEGER)", "DATE '2020-01-01' + CAST((c * 13) % 2200 AS INTEGER)"))
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["live_subscriptions"] = {"fact": "subscriptions", "agg": "count"}
    raw["measures"]["live_subscriptions_before"] = {"fact": "subscriptions", "agg": "count", "read": "opening"}
    engine = Engine(build(raw), con=con)
    print(f"shop: {con.execute('SELECT count(*) FROM subscriptions').fetchone()[0]:,} subscriptions, {threads} threads, memory_limit {MEMORY}, DuckDB {duckdb.__version__}")
    for name, q in SHOP.items():
        q = {**q, "as_of": "2026-03-20"}
        print(f"{best(con, lambda q=q: engine.run(q).rows)}  {name}")
    print(f"{best(con, lambda: con.execute(SHOP_BY_HAND).fetchall())}  by hand: subscriptions by day, a running sum of +1 / -1")


if __name__ == "__main__":
    shop(int(sys.argv[1]) if len(sys.argv) > 1 else 100_000, int(sys.argv[2]) if len(sys.argv) > 2 else 4)
