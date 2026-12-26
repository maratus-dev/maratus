"""Scans of the tables in the plans of a model's controls on DuckDB, with timings: a measure of the work that does not
depend on the load of the machine (how many times each table is read), next to the time it took.

    python bench/scans.py MODEL DUCKDB_FILE [--only NAME ...] [--runs 5] [--threads 4] [--memory 8GB] [--sql]

For each control (or each `--only` one, a prefix of the name is enough): the best of `--runs` runs after a warm-up,
and the scans of every table in DuckDB's physical plan (`EXPLAIN (FORMAT json)`, SEQ_SCAN and TABLE_SCAN nodes; a
view counts as the tables it reads). `--sql` prints the statement too. Run it before and after a change of the SQL the
engine writes, in the same minute: the scans say what changed when the timings are noisy.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine


def scans(con: Any, sql: str) -> Counter[str]:
    """Table -> the number of times the physical plan reads it."""
    plan = json.loads(con.execute("EXPLAIN (FORMAT json) " + sql).fetchall()[0][1])
    out: Counter[str] = Counter()

    def walk(node: dict[str, Any]) -> None:
        if node.get("name") in ("SEQ_SCAN", "TABLE_SCAN", "SEQ_SCAN "):
            out[str(node.get("extra_info", {}).get("Table", "?")).rsplit(".", 1)[-1]] += 1
        for child in node.get("children", []):
            walk(child)
    for root in plan:
        walk(root)
    return out


def best(fn: Any, runs: int) -> float:
    fn()
    times = []
    for _ in range(runs):
        t = time.perf_counter()
        fn()
        times.append(time.perf_counter() - t)
    return min(times)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("model")
    ap.add_argument("database")
    ap.add_argument("--only", nargs="*")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--memory", default=None)
    ap.add_argument("--sql", action="store_true")
    args = ap.parse_args()
    con = duckdb.connect(args.database, read_only=True)
    con.execute(f"SET threads = {args.threads}")
    if args.memory:
        con.execute(f"SET memory_limit = '{args.memory}'")
    engine = Engine.from_file(args.model, con=con)
    print("| control | scans | engine, s |")
    print("|---|---|---:|")
    for name, control in engine.model.controls.items():
        if args.only and not any(name.startswith(o) for o in args.only):
            continue
        sql = engine.compile(control.request, con).sql
        if args.sql:
            print(sql, file=sys.stderr)
        read = scans(con, sql)
        seconds = best(lambda c=control: engine.run(c.request), args.runs) if args.runs else float("nan")
        shown = ", ".join(f"{t} {n}" for t, n in sorted(read.items()))
        print(f"| {name} | {shown} | {seconds:.3f} |", flush=True)


if __name__ == "__main__":
    main()
