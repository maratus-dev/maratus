"""Timing and peak memory of a feature table (features.py): the same request per customer as of 1, 4, 13 and 52 weekly
dates, one statement each. Where every measure of the request can be read from one scan of the facts (features_scan.py)
the dates are a key of that scan; else the answers of the dates are stacked and the time grows with them. `--stacked`
times the stacked form of the same requests.

    python bench/features.py [orders] [threads] [--stacked]      # defaults: 1_000_000 orders, 4 threads

The data is the test shop scaled up (one customer per ten orders) and spread over the year 2026 (customers arrive over
eleven months, each orders within forty days), generated in memory; each statement is timed in a
process of its own, whose peak working set above the loaded data is its memory.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import subprocess
import sys
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]

from conftest import DATA, MODEL

from maratus import Engine, SpineTable
from maratus.features import compile_features

REQUESTS = {
    "sums and counts": ["revenue", "orders", "refunds", "aov", "revenue@D7", "revenue@last(28, day)"],
    "sums, counts and a state": ["revenue", "orders", "refunds", "aov", "revenue@D7", "mrr"],
}
SPINE = "sums and counts over a spine"       # each customer once, on one of the dates: a table of labels
LAST = dt.date(2026, 12, 27)
WEEKS = (1, 4, 13, 52)


def peak() -> float:
    """The process's peak memory so far, in MB."""
    if sys.platform != "win32":
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024

    class Counters(ctypes.Structure):
        _fields_ = [("cb", ctypes.c_uint32), ("faults", ctypes.c_uint32), *((n, ctypes.c_size_t) for n in (
            "peak", "now", "peak_paged", "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile"))]
    c = Counters(cb=ctypes.sizeof(Counters))
    kernel = ctypes.windll.kernel32
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    kernel.K32GetProcessMemoryInfo(kernel.GetCurrentProcess(), ctypes.byref(c), c.cb)
    return c.peak / 2**20


def one(name: str, weeks: int, orders: int, threads: int, stacked: bool) -> None:
    """One statement, five runs: the best time to a table of the database (nothing fetched into Python), and the memory."""
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}")
    data = DATA
    for old, new in (("(c * 37) % 90", "(c * 37) % 320"), ("range(1, 5001)", f"range(1, {orders + 1})"),
                     ("% 400 AS INTEGER) AS c", f"% {max(orders // 10, 400)} AS INTEGER) AS c")):
        assert old in data, old
        data = data.replace(old, new)
    con.execute(data)
    engine = Engine.from_file(MODEL, con=con)
    dates = [LAST - dt.timedelta(weeks=k) for k in range(weeks)]
    con.execute(f"""CREATE TABLE labels AS
        SELECT customer_id AS cid, DATE '{LAST}' - 7 * CAST(hash(customer_id) % {weeks} AS INTEGER) AS label_day FROM customers""")
    spine = SpineTable("labels", "cid", "label_day") if name == SPINE else None
    start = time.perf_counter()
    sql = compile_features(engine.model, {"measures": REQUESTS.get(name, REQUESTS["sums and counts"])}, dates, spine=spine, one_scan=not stacked).sql
    compiled, before, times, rows = time.perf_counter() - start, peak(), [], 0
    title = f"{name}, {weeks} weekly date{'s' if weeks > 1 else ''} (compiled in {compiled:.2f} s)"
    for _ in range(5):
        start = time.perf_counter()
        try:
            rows = con.execute(f"CREATE OR REPLACE TEMP TABLE features_out AS {sql}").fetchall()[0][0]
        except duckdb.OutOfMemoryException:
            limit = con.execute("SELECT current_setting('memory_limit')").fetchall()[0][0]
            print(f"  out of memory at {limit}  {title}", flush=True)
            return
        times.append(time.perf_counter() - start)
    print(f"{min(times):8.2f} s  +{peak() - before:6.0f} MB  {rows:>9,} rows  {title}", flush=True)


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    stacked = "--stacked" in sys.argv
    if len(args) == 4:
        one(args[0], int(args[1]), int(args[2]), int(args[3]), stacked)
        return
    orders, threads = int(args[0]) if args else 1_000_000, int(args[1]) if len(args) > 1 else 4
    print(f"{orders:,} orders, {max(orders // 10, 400):,} customers, {threads} threads, DuckDB {duckdb.__version__}"
          f"{', stacked' if stacked else ''}", flush=True)
    for name in [*REQUESTS, SPINE]:
        for weeks in WEEKS:
            case = [name, str(weeks), str(orders), str(threads), *(["--stacked"] if stacked else [])]
            subprocess.run([sys.executable, __file__, *case], check=True)


if __name__ == "__main__":
    main()
