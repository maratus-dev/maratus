"""The whole answer against one from a sample of the users (`sample`) on the REES46 events, opened read-only.

    python bench/sampling.py DUCKDB_FILE [threads] [runs] [fraction] [STORE] [--memory 6GB]     # data/rees46/rees46.duckdb from bench/rees46/prepare.py

With STORE (a DuckDB file of its own, made when it is not there: 10-20 minutes) two more ways to read the same sample:
`hash`, the cut by a column of the users' table that holds the hash of the key (`entity: hash`), and `stored`, the
sampled users' rows kept in tables (`samples`, filled by the SELECTs of `rollup_sql`).

DuckDB takes at most `--memory` (6GB by default: the machine is shared) and spills what does not fit to a folder `tmp`
beside STORE, or the system's temporary one; the limit is printed with the numbers, which depend on it.

Each request runs whole and sampled in turn, `runs` times (5 by default; fraction 0.1 by default); shown: the best wall
time of each, the best CPU time of the process (all of DuckDB's threads: less sensitive to other work on the machine
than the wall time), then each cell of the sampled answer next to the whole one: the error of the estimate and the half
width of its 95 % interval, both in percent of the whole value, and whether the interval holds the whole value. A measure that does not depend on the load of the machine: the rows out of the
table scans and the rows out of all of the plan's operators, from DuckDB's profile of one more run of each.
"""
from __future__ import annotations

import json
import math
import sys
import tempfile
import time
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

import yaml

from maratus import Engine, build

MODEL = ROOT / "bench" / "rees46" / "model.yaml"
AS_OF = "2020-04-30"
REQUESTS = {
    "revenue, items and buyers by month (purchases, 6.8M rows)": {"measures": ["revenue", "items", "buyers"], "by": ["month"]},
    "views, carts and visitors by month (events, 412M rows)": {"measures": ["views", "carts", "visitors"], "by": ["month"]},
    "visitors by day, one month": {"measures": ["visitors"], "by": ["day"], "period": ["2019-11-01", "2019-11-30"]},
    "revenue and buyers by category, one month": {"measures": ["revenue", "buyers"], "by": ["category"], "period": ["2019-11-01", "2019-11-30"]},
    "cohorts: new users, buyers in 30 days, conversion": {"measures": ["new_users", "buyers@D30", "conversion@D30"], "by": ["cohort_month"]},
}
SHOWN = 8               # cells listed per request (the largest whole values first); the rest summed up


def timed(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[float, float, list[tuple]]:
    wall, cpu = time.perf_counter(), time.process_time()
    rows = con.execute(sql).fetchall()
    return time.perf_counter() - wall, time.process_time() - cpu, rows


def rows_through(con: duckdb.DuckDBPyConnection, sql: str) -> tuple[int, int]:
    """(rows out of the table scans, rows out of every operator) of one run, from DuckDB's JSON profile."""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "profile.json"
        con.execute("PRAGMA enable_profiling = 'json'")
        con.execute(f"PRAGMA profiling_output = '{out.as_posix()}'")
        con.execute(sql).fetchall()
        con.execute("PRAGMA disable_profiling")
        plan = json.loads(out.read_text(encoding="utf-8"))

    def walk(n: dict, scans: int, total: int) -> tuple[int, int]:
        rows = n.get("intermediate_rows", 0)
        scans, total = scans + (rows if n.get("type") == "TABLE_SCAN" else 0), total + rows
        for c in n.get("children", []):
            scans, total = walk(c, scans, total)
        return scans, total
    return walk(plan["operator"][0], 0, 0)


def cells(request: dict, whole: list[tuple], sampled: list[tuple]) -> list[tuple[str, str, float, float, float | None, bool | None]]:
    """(key, measure, whole value, estimate, half width of the interval in % of the whole value or None, the interval holds it)."""
    k, ms = len(request["by"]), request["measures"]
    want = {r[:k]: r[k:] for r in whole}
    out = []
    for r in sampled:
        for j, m in enumerate(ms):
            w, est = want.get(r[:k], (None,) * len(ms))[j], r[k + j]
            lo, hi = r[k + len(ms) + 2 * j], r[k + len(ms) + 2 * j + 1]
            if w is None or est is None or not w:
                continue
            half = None if lo is None else 100 * (hi - lo) / 2 / abs(float(w))
            out.append((" / ".join(str(v) for v in r[:k]), m, float(w), float(est), half, None if lo is None else lo <= w <= hi))
    return out


def alike(a: list[tuple], b: list[tuple]) -> bool:
    """The same rows, floats to nine digits (sums in another order)."""
    def close(x: object, y: object) -> bool:
        return math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-6) if isinstance(x, float) and isinstance(y, float) else x == y
    return len(a) == len(b) and all(close(x, y) for r, s in zip(a, b) for x, y in zip(r, s, strict=True))


def engines(con: duckdb.DuckDBPyConnection, source: str, store: str | None, fraction: float) -> dict[str, Engine]:
    """The engine of each way to read a sample; the store's tables built when they are not there."""
    whole = Engine.from_file(MODEL, con=con)
    if store is None:
        return {"whole": whole, "sampled": whole}
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    tables = {t: f"{source}.{t}" for t in ("users", "products", "events", "purchases")}
    whole = Engine(whole.model, con=con, tables=tables)
    hashed = Engine(build({**raw, "entity": {**raw["entity"], "hash": "user_hash"}}), con=con, tables={**tables, "users": "users_hashed"})
    stored = Engine(build({**raw, "samples": {"part": {"fraction": fraction}}}), con=con, tables=tables)
    there = {t for (t,) in con.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = current_database()").fetchall()}
    sqls = {"users_hashed": f"SELECT *, substr(md5(CAST(user_id AS VARCHAR)), 1, 8) AS user_hash FROM {source}.users",
            **{t: stored.rollup_sql(t, AS_OF) for s in stored.model.samples.values() for t in s.tables}}
    for name, sql in sqls.items():
        if name not in there:
            start = time.perf_counter()
            con.execute(f"CREATE TABLE {name} AS {sql}")
            print(f"built {name}: {con.execute(f'SELECT count(*) FROM {name}').fetchone()[0]:,} rows in {time.perf_counter() - start:.0f} s", flush=True)
    return {"whole": whole, "sampled": whole, "hash": hashed, "stored": stored}


def main() -> None:
    memory = "6GB"
    if "--memory" in sys.argv:
        at = sys.argv.index("--memory")
        memory = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    file = sys.argv[1]
    threads, runs = int(sys.argv[2]) if len(sys.argv) > 2 else 4, int(sys.argv[3]) if len(sys.argv) > 3 else 5
    fraction = float(sys.argv[4]) if len(sys.argv) > 4 else 0.1
    store = sys.argv[5] if len(sys.argv) > 5 else None
    con = duckdb.connect(store or file, read_only=store is None)
    if store:
        con.execute(f"ATTACH '{file}' AS source (READ_ONLY)")
    con.execute(f"SET threads = {threads}")
    con.execute(f"SET memory_limit = '{memory}'")
    spill = Path(store).parent / "tmp" if store else Path(tempfile.gettempdir()) / "maratus_sampling"
    con.execute(f"SET temp_directory = '{spill.as_posix()}'")
    by_kind = engines(con, "source", store, fraction)
    print(f"DuckDB {duckdb.__version__}, {threads} threads, memory_limit {memory}, best of {runs}, sample {fraction:g}; wall s / CPU s")
    for name, request in REQUESTS.items():
        sqls = {kind: engine.compile({**request, "as_of": AS_OF, **({"sample": fraction} if kind != "whole" else {})}).sql
                for kind, engine in by_kind.items()}
        best: dict[str, tuple[float, float]] = {k: (float("inf"), float("inf")) for k in sqls}
        rows: dict[str, list[tuple]] = {}
        for _ in range(runs):
            for kind, sql in sqls.items():
                wall, cpu, rows[kind] = timed(con, sql)
                best[kind] = (min(best[kind][0], wall), min(best[kind][1], cpu))
        ww, cw = best["whole"]
        print(f"\n{name}: whole {ww:.2f} / {cw:.1f}, " + ", ".join(f"{k} {w:.2f} / {c:.1f} ({ww / w:.1f}x wall, {cw / max(c, 0.01):.1f}x CPU)"
                                                                 for k, (w, c) in best.items() if k != "whole"))
        through = {k: rows_through(con, sql) for k, sql in sqls.items()}
        print("  rows out of the scans: " + ", ".join(f"{k} {n:,}" for k, (n, _) in through.items())
              + "; through all operators: " + ", ".join(f"{k} {n:,}" for k, (_, n) in through.items()), flush=True)
        for kind, got in rows.items():
            if kind not in ("whole", "sampled") and not alike(got, rows["sampled"]):
                raise SystemExit(f"{name}: {kind} gives other numbers than the sample drawn at the request")
        found = cells(request, rows["whole"], rows["sampled"])
        for key, m, w, est, half, holds in sorted(found, key=lambda c: -abs(c[2]))[:SHOWN]:
            interval = "no interval" if half is None else f"interval +/- {half:.2f} %" + ("" if holds else ", outside")
            print(f"  {key or 'all'} {m}: whole {w:,.2f}, estimate {est:,.2f}, error {100 * (est - w) / w:+.2f} %, {interval}")
        ranged = [c for c in found if c[4] is not None]
        if ranged:
            errors = sorted(abs(100 * (c[3] - c[2]) / c[2]) for c in ranged)
            print(f"  {len(ranged)} cells with an interval: median error {errors[len(errors) // 2]:.2f} %, largest {errors[-1]:.2f} %, "
                  f"median half width {sorted(c[4] for c in ranged)[len(ranged) // 2]:.2f} %, interval holds the whole value in "
                  f"{sum(bool(c[5]) for c in ranged)} of {len(ranged)}")


if __name__ == "__main__":
    main()
