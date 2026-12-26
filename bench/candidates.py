"""The largest groups counted over every row against the same found on a sample first (`candidates`), on REES46.

    python bench/candidates.py DUCKDB_FILE [threads] [runs] [fraction] [STORE] [--memory 6GB]

The arguments and the ways to read the sample are bench/sampling.py's (STORE: the stored sample's tables, built there).
Shown for each request: the best wall time and the best CPU time of each way, and how many of the true largest groups the
candidates hold with `keep` 1, 2, 5 and 10 times `limit` (the values of the groups shown are the exact ones: checked).
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import duckdb
from sampling import AS_OF, engines, timed

LIMIT = 20
REQUESTS = {
    "products by visitors, 7 months": {"measures": ["visitors", "views", "carts"], "by": ["product"], "sort": ["visitors", "desc"]},
    "products by views, 7 months": {"measures": ["views"], "by": ["product"], "sort": ["views", "desc"]},
    "products by views, with their sessions, one month": {"measures": ["views", "sessions"], "by": ["product"], "sort": ["views", "desc"], "period": ["2019-11-01", "2019-11-30"]},
    "brands by revenue, 7 months": {"measures": ["revenue", "buyers", "orders"], "by": ["brand"], "sort": ["revenue", "desc"]},
}


def main() -> None:
    memory = "6GB"
    if "--memory" in sys.argv:
        at = sys.argv.index("--memory")
        memory = sys.argv[at + 1]
        del sys.argv[at:at + 2]
    file, *rest = sys.argv[1:]
    threads, runs, fraction = int(rest[0]) if rest else 4, int(rest[1]) if len(rest) > 1 else 3, float(rest[2]) if len(rest) > 2 else 0.1
    store = rest[3] if len(rest) > 3 else None
    con = duckdb.connect(store or file, read_only=store is None)
    if store:
        con.execute(f"ATTACH '{file}' AS source (READ_ONLY)")
    con.execute(f"SET threads = {threads}")
    con.execute(f"SET memory_limit = '{memory}'")
    con.execute(f"SET temp_directory = '{(Path(store).parent / 'tmp' if store else Path(tempfile.gettempdir()) / 'maratus_candidates').as_posix()}'")
    by_kind = engines(con, "source", store, fraction)
    print(f"DuckDB {duckdb.__version__}, {threads} threads, memory_limit {memory}, best of {runs}, sample {fraction:g}, limit {LIMIT}; wall s / CPU s")
    for name, request in REQUESTS.items():
        body = {**request, "limit": LIMIT, "as_of": AS_OF}
        ways = {"exact": (by_kind["whole"], {}), **{f"candidates, {k}": (by_kind[k], {"candidates": {"sample": fraction}}) for k in by_kind if k != "whole"}}
        best, rows = {}, {}
        for _ in range(runs):
            for way, (engine, more) in ways.items():
                wall, cpu, rows[way] = timed(con, engine.compile({**body, **more}).sql)
                was = best.get(way, (wall, cpu))
                best[way] = (min(was[0], wall), min(was[1], cpu))
        w0, c0 = best["exact"]
        print(f"\n{name}: " + ", ".join(f"{way} {w:.2f} / {c:.1f}" + ("" if way == "exact" else f" ({w0 / w:.1f}x wall, {c0 / max(c, 0.01):.1f}x CPU)") for way, (w, c) in best.items()), flush=True)
        exact = {r[0]: r for r in rows["exact"]}
        for way, answer in rows.items():
            if wrong := [r for r in answer if r[0] in exact and any(abs(float(a) - float(b)) > 1e-6 * abs(float(b)) for a, b in zip(r[1:], exact[r[0]][1:], strict=True))]:
                raise SystemExit(f"{name}, {way}: {wrong[0]} is not {exact[wrong[0][0]]}")
        engine = by_kind.get("stored", by_kind["sampled"])
        found = {}
        for times in (1, 2, 5, 10):
            got = con.execute(engine.compile({**body, "measures": request["measures"][:1], "candidates": {"sample": fraction, "keep": times * LIMIT}}).sql).fetchall()
            found[times * LIMIT] = len(exact.keys() & {r[0] for r in got})
        print("  of the 20 largest, shown with keep " + ", ".join(f"{k}: {n}" for k, n in found.items()), flush=True)


if __name__ == "__main__":
    main()
