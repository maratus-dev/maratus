"""How far DuckDB's sketches are from the exact values, on simulated groups: what the intervals of `approximate` rest on
(src/maratus/dialect_sketches.py, docs/design/sketches.md).

    python bench/sketches.py [values]        # simulated values per size of a group, 1 000 000 by default (one thread)

Distinct counts: the relative error of approx_count_distinct over groups of n distinct values, and how many intervals
v / (1 + e) .. v / (1 - e) hold the exact count. Quantiles: the error in rank of approx_quantile against quantile_cont
over groups of n skewed values (Pareto, shape 1.2), its largest, and how many intervals between the digest's values at
q - r and q + r hold the exact quantile (r = Sketches.rank_error). Then the same intervals over values with ties, 5, 20
and 100 different ones: a digest reads between two of them, so its rank jumps by the size of a tie."""
from __future__ import annotations

import sys
from pathlib import Path

import duckdb

sys.path[:0] = [str(Path(__file__).resolve().parents[1] / "src")]

from maratus.dialect_sketches import DUCKDB, MIN_VALUES

SIZES = (10, 100, MIN_VALUES, 1000, 5000, 30_000, 100_000)
RANKS = (0.01, 0.05, 0.25, 0.5, 0.75, 0.9, 0.95, 0.99, 0.999)


def main() -> None:
    values = int(sys.argv[1]) if len(sys.argv) > 1 else 1_000_000
    con = duckdb.connect()
    con.execute("SET threads = 1; SET memory_limit = '4GB'")
    con.execute("SELECT setseed(0.4)")
    e = DUCKDB.count_error
    assert e is not None
    print(f"distinct counts, e = {e:.4f}: group size, groups, standard error, largest error, intervals that hold the count")
    for n in SIZES:
        groups = max(30, values // n)
        got = con.execute(f"""SELECT stddev_samp(v / {n} - 1), max(abs(v / {n} - 1)), avg(CAST({n} BETWEEN v / (1 + {e}) AND v / (1 - {e}) AS INTEGER))
            FROM (SELECT approx_count_distinct(i) AS v FROM range({n * groups}) t(i) GROUP BY i // {n})""").fetchone()
        assert got is not None
        print(f"  {n:>7} {groups:>7}  {100 * got[0]:.2f} %  {100 * got[1]:.1f} %  {100 * got[2]:.1f} %")
    print("quantiles: group size, groups, then for each quantile the largest error in rank (% of the values) and the intervals that hold the exact one")
    for n in SIZES:
        groups = max(30, values // n)
        con.execute(f"CREATE OR REPLACE TEMP TABLE s AS SELECT i // {n} AS g, pow(1 - random(), -1 / 1.2) AS x FROM range({n * groups}) t(i)")
        con.execute("CREATE OR REPLACE TEMP TABLE r AS SELECT g, x, row_number() OVER w - 1 AS rk, lead(x) OVER w AS nx FROM s WINDOW w AS (PARTITION BY g ORDER BY x)")
        shown = []
        for q in RANKS:
            r = DUCKDB.rank_error(q)
            assert r is not None
            got = con.execute(f"""WITH a AS (SELECT g, approx_quantile(x, [{max(0, q - r)}, {q}, {min(1, q + r)}]) AS v, quantile_cont(x, {q}) AS e FROM s GROUP BY g),
                p AS (SELECT r.g, max(rk + CASE WHEN nx > x THEN least(1, greatest(0, (a.v[2] - x) / (nx - x))) ELSE 0 END) AS pos
                      FROM r JOIN a ON a.g = r.g AND r.x <= a.v[2] GROUP BY r.g)
                SELECT max(abs(pos - {q} * ({n} - 1))) / {n}, avg(CAST(a.e BETWEEN a.v[1] AND a.v[3] AS INTEGER)) FROM a JOIN p USING (g)""").fetchone()
            assert got is not None
            shown.append(f"{q:g}: {100 * got[0]:.2f}, {100 * got[1]:.1f} %")
        print(f"  {n:>7} {groups:>7}  " + "; ".join(shown), flush=True)
    print("quantiles of values with ties: different values, size and number of the groups, the intervals that hold the exact quantile")
    ends = [min(1.0, max(0.0, round(q + sign * (DUCKDB.rank_error(q) or 0), 6))) for q in RANKS for sign in (-1, 1)]
    for n in (MIN_VALUES, 5000):
        for ties in (5, 20, 100):
            got = con.execute(f"""SELECT {', '.join(f'avg(CAST(e[{i + 1}] BETWEEN v[{2 * i + 1}] AND v[{2 * i + 2}] AS INTEGER))' for i in range(len(RANKS)))}
                FROM (SELECT approx_quantile(x, {ends}) AS v, quantile_cont(x, {list(RANKS)}) AS e
                      FROM (SELECT i // {n} AS g, exp(3 + floor({ties} * pow(random(), 2)) * 3.0 / {ties}) AS x FROM range({values}) t(i)) GROUP BY g)""").fetchone()
            assert got is not None
            print(f"  {ties:>3} {n:>7} {values // n:>7}  " + "; ".join(f"{q:g}: {100 * v:.1f} %" for q, v in zip(RANKS, got, strict=True)), flush=True)


if __name__ == "__main__":
    main()
