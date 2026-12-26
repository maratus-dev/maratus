"""How an error target (`"sample": {"error": e}`) keeps its word: simulated customers with skewed amounts.

    python bench/sample_error.py [runs] [customers]          # 200 runs of 50 000 customers by default

Each run reads the same customers under other keys, so the md5 draws another pilot and another sample. Shown per request:
the fractions chosen, how often every row's interval is within the target, how often every row's estimate is within it of
the whole answer, how often a row's interval holds the whole value, and the mean error (the bias of choosing the fraction by
data that is then a part of the sample).
"""
from __future__ import annotations

import sys
from collections import Counter
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, build

MODEL = {"tables": {"customers": {"key": "customer_id"}}, "entity": {"table": "customers", "key": "customer_id", "anchor": "born"},
         "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer_id"}},
         "measures": {"orders": {"fact": "orders", "agg": "count"}, "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
                      "aov": {"expr": "revenue / nullif(orders, 0)"}}}
WHOLE = {"measure": "revenue", "above_quantile": 0.95}
CASES = [(["orders"], {"error": 0.05}, 1.0), (["orders", "revenue"], {"error": 0.05}, 1.0), (["orders", "revenue"], {"error": 0.1}, 1.0),
         (["aov"], {"error": 0.05}, 1.0), (["revenue"], {"error": 0.1}, 2.0), (["revenue"], {"error": 0.1, "whole": WHOLE}, 2.0)]


def main() -> None:
    runs, customers = int(sys.argv[1]) if len(sys.argv) > 1 else 200, int(sys.argv[2]) if len(sys.argv) > 2 else 50_000
    con = duckdb.connect()
    con.execute("SET threads = 2")
    con.execute("SELECT setseed(0.4)")
    for sigma in sorted({s for _, _, s in CASES}):      # 1 + a few orders each over three months, amounts lognormal(3, sigma)
        n = int(sigma)
        con.execute(f"CREATE TABLE c{n} AS SELECT i AS customer_id, DATE '2026-01-01' AS born FROM range({customers}) t(i)")
        con.execute(f"""CREATE TABLE o{n} AS SELECT customer_id, DATE '2026-01-01' + CAST(floor(random() * 90) AS INT) AS day,
                        exp(3 + {sigma} * sqrt(-2 * ln(1 - random())) * cos(2 * pi() * random())) AS amount
                        FROM c{n}, range(6) k(j) WHERE j <= floor(6 * pow(random(), 2))""")
    for measures, target, sigma in CASES:
        pilot = {**target, "pilot": 0.05}
        body = {"measures": measures, "by": ["month"], "as_of": "2026-03-31"}
        n, chosen, within, close, held, rows, errors = int(sigma), Counter(), 0, 0, 0, 0, []      # type: ignore[var-annotated]
        want = Engine(build(MODEL), con=con, tables={"customers": f"c{n}", "orders": f"o{n}"}).run(body).rows
        for r in range(runs):
            tables = {t: f"(SELECT * REPLACE (customer_id + {r * 10_000_000} AS customer_id) FROM {t[0]}{n})" for t in ("customers", "orders")}
            got = Engine(build(MODEL), con=con, tables=tables, check_keys=False).run({**body, "sample": pilot})
            at = {c: j for j, c in enumerate(got.columns)}
            chosen[got.rows[0][at["sample_fraction"]]] += 1
            cells = [(float(w[1 + j]), float(g[at[m]]), g[at[f"{m}__low"]], g[at[f"{m}__high"]]) for g, w in zip(got.rows, want, strict=True) for j, m in enumerate(measures)]
            within += all(lo is None or (hi - lo) / 2 <= target["error"] * abs(v) for _, v, lo, hi in cells)
            close += all(abs(v - w) <= target["error"] * w for w, v, _, _ in cells)
            held += sum(lo is not None and lo <= w * (1 + 1e-9) and w * (1 - 1e-9) <= hi for w, _, lo, hi in cells)
            rows += sum(lo is not None for _, _, lo, _ in cells)
            errors += [(v - w) / w for w, v, _, _ in cells]
        print(f"{', '.join(measures)}, amounts lognormal(3, {sigma:g}), {target}: fractions {dict(sorted(chosen.items()))}; every interval within the target "
              f"{100 * within / runs:.0f} %, every estimate {100 * close / runs:.0f} %; an interval holds the whole value "
              + (f"{100 * held / rows:.1f} % of {rows}" if rows else "(none)") + f"; mean error {100 * sum(errors) / len(errors):+.3f} %", flush=True)


if __name__ == "__main__":
    main()
