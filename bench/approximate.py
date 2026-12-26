"""Exact against approximate answers (`approximate`: distinct counts, quantiles) on the REES46 events, opened read-only.

    python bench/approximate.py DUCKDB_FILE [threads] [runs] [--memory 6GB]     # data/rees46/rees46.duckdb from bench/rees46/prepare.py

Each request runs exact and approximate in turn, `runs` times (5 by default); shown: the best wall time of each, the
best CPU time of the process (all of DuckDB's threads: less sensitive to other work on the machine than the wall
time), the largest error of a cell of the approximate answer against the exact one, and how many cells' intervals hold
the exact value. A statement that does not fit in the memory given is shown as such.
"""
from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, build

MODEL = ROOT / "bench" / "rees46" / "model.yaml"
AS_OF = "2020-04-30"
REQUESTS = {
    "visitors and sessions by day, one month": {"measures": ["visitors", "sessions"], "by": ["day"], "period": ["2019-11-01", "2019-11-30"]},
    "visitors by month, all": {"measures": ["visitors"], "by": ["month"]},
    "buyers and orders by month and category": {"measures": ["buyers", "orders"], "by": ["month", "category"]},
    "median and 90 % quantile of the price seen, by month": {"measures": ["price_median", "price_p90"], "by": ["month"]},
    "the same, one month by category": {"measures": ["price_median", "price_p90"], "by": ["category"], "period": ["2019-11-01", "2019-11-30"]},
}
QUANTILES = {"price_median": {"fact": "events", "agg": "median", "expr": "price"}, "price_p90": {"fact": "events", "agg": "quantile(0.9)", "expr": "price"}}


def timed(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[float, float, list[tuple] | None]:
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        rows = con.execute(sql).fetchall()
    except duckdb.OutOfMemoryException:
        rows = None
    return time.perf_counter() - wall, time.process_time() - cpu, rows


def error(exact: list[tuple], approx: list[tuple], keys: int, measures: int) -> tuple[float, int, int]:
    """The largest relative difference of a value of the approximate answer from the exact one, in percent; how many
    values have an interval, and how many of those hold the exact value."""
    want = {r[:keys]: r[keys:] for r in exact}
    worst, shown, held = 0.0, 0, 0
    for r in approx:
        ends = r[keys + measures:]
        for j, (a, e) in enumerate(zip(r[keys:keys + measures], want[r[:keys]])):
            low, high = ends[2 * j:2 * j + 2]
            if e:
                worst = max(worst, abs(a - e) / e)
            if low is not None:
                shown, held = shown + 1, held + (low <= e <= high)
    return 100 * worst, shown, held


def main() -> None:
    args = sys.argv[1:]
    memory = args.pop(args.index("--memory") + 1) if "--memory" in args else None
    file, *rest = [a for a in args if a != "--memory"]
    threads, runs = (int(v) for v in [*rest, *("4", "5")[len(rest):]])
    con = duckdb.connect(file, read_only=True)
    con.execute(f"SET threads = {threads}")
    if memory:
        con.execute(f"SET memory_limit = '{memory}'")
        con.execute(f"SET temp_directory = '{(Path(tempfile.gettempdir()) / 'approximate_spill').as_posix()}'")
    spec = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    engine = Engine(build({**spec, "measures": {**spec["measures"], **QUANTILES}}), con=con)
    print(f"DuckDB {duckdb.__version__}, {threads} threads, memory {memory or 'as DuckDB sets it'}, best of {runs}; wall s / CPU s")
    for name, request in REQUESTS.items():
        sqls = {kind: engine.compile({**request, "as_of": AS_OF, "approximate": ["counts", "quantiles"] if kind == "approximate" else False}).sql for kind in ("exact", "approximate")}
        best: dict[str, tuple[float, float]] = {k: (float("inf"), float("inf")) for k in sqls}
        rows: dict[str, list[tuple] | None] = {}
        for _ in range(runs):
            for kind, sql in sqls.items():
                wall, cpu, rows[kind] = timed(con, sql)
                best[kind] = (min(best[kind][0], wall), min(best[kind][1], cpu))
        keys = len(request["by"])
        (we, ce), (wa, ca) = best["exact"], best["approximate"]
        exact, approx = rows["exact"], rows["approximate"]
        if exact is None or approx is None:
            print(f"{name}: exact " + ("out of memory" if exact is None else f"{we:.2f} / {ce:.1f}") + ", approximate "
                  + ("out of memory" if approx is None else f"{wa:.2f} / {ca:.1f}"), flush=True)
            continue
        worst, shown, held = error(exact, approx, keys, len(request["measures"]))
        print(f"{name}: exact {we:.2f} / {ce:.1f}, approximate {wa:.2f} / {ca:.1f} ({we / wa:.1f}x wall, {ce / ca:.1f}x CPU), "
              f"{len(exact)} rows, largest error {worst:.2f} %, {held} of {shown} intervals hold the exact value", flush=True)


if __name__ == "__main__":
    main()
