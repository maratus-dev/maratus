"""How often a sampled cell's 95 % interval holds the whole answer, by the number of sampled entities in the cell.

    python bench/sample_cells.py [copies] [fraction ...] [--whole TOP]     # 200 copies, fractions 0.5 and 0.2 by default

The shop's synthetic orders (examples/shop/data.sql, 400 customers) are copied `copies` times, each copy's customers
under other keys, so that the md5 of the keys draws another sample of them in each copy (the engine's own `sample`,
nothing simulated by hand). Each copy is answered by week and by day from a sample of its customers, with the sample's
own interval (Horvitz-Thompson under Bernoulli sampling: 1 / f times the sampled customers' totals, variance (1 - f) /
f^2 times the sum of their squares), and each cell is compared with the answer from every customer. The cells are
grouped by how many sampled customers they hold (the sampled buyers): the share of intervals that hold the whole value
in each group is the coverage a cell of that size can expect. docs/design/sampling.md reads the threshold off it. Then
the same cells by the answer's flag is_few_sampled (fewer than 30 sampled customers, or fewer than 25 g1^2): the cells
it leaves false should hold about 95 %. With `--whole 0.9` the customers whose revenue is above the 90 % quantile are
kept whole (`sample: {fraction, whole}`), each weighing 1: the same cells, with the large values out of the draw. The mean
of the estimates over the copies, against the whole value, shows the estimator's bias; their mean width, its price.
"""
from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, build

MODEL = {
    "name": "cells", "tables": {"customers": {"key": "customer_id"}},
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order_date"},
    "facts": {"orders": {"table": "orders", "date": "order_date", "entity": "customer_id"}},
    "dimensions": {"replica": {"table": "customers", "expr": "replica"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                 "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id"}},
}
GROUPS = ((1, 4), (5, 9), (10, 19), (20, 29), (30, 49), (50, 99), (100, 10 ** 9))


def main(copies: int, fractions: list[float], top: float | None = None) -> None:
    con = duckdb.connect()
    con.execute((ROOT / "examples" / "shop" / "data.sql").read_text(encoding="utf-8"))
    con.execute(f"""CREATE TABLE c AS SELECT customer_id + 100000 * k AS customer_id, first_order_date, k AS replica
                    FROM customers, range({copies}) t(k)""")
    con.execute(f"""CREATE TABLE o AS SELECT o.customer_id + 100000 * k AS customer_id, order_date, amount FROM orders o, range({copies}) t(k)""")
    engine = Engine(build(MODEL), {"customers": "c", "orders": "o"}, con=con)
    for by in ("week", "day"):
        whole = {r[0]: r[1:] for r in engine.run({"measures": ["revenue", "orders"], "by": [by], "filters": {"replica": [0]}, "as_of": "2026-05-31"}).rows}
        for f in fractions:
            held: dict[tuple[str, int], list[int]] = defaultdict(lambda: [0, 0])
            flagged: dict[tuple[str, bool], list[int]] = defaultdict(lambda: [0, 0])     # by is_few_sampled, cells of any size
            sample = f if top is None else {"fraction": f, "whole": {"measure": "revenue", "above_quantile": top}}
            total: dict[str, float] = defaultdict(float)
            widths: dict[str, list[float]] = defaultdict(list)
            for j, name in enumerate(("revenue", "orders")):     # each with buyers: the row's flag judges the two
                # each copy's answer apart (its own rows: the flag pools the skewness over the answer's rows)
                rows = [r for k in range(copies) for r in engine.run({"measures": [name, "buyers"], "by": ["replica", by], "as_of": "2026-05-31",
                                                                      "sample": sample, "filters": {"replica": [k]}}).rows]
                for r in rows:
                    total[name] += float(r[2] or 0)
                    widths[name].append((r[5] - r[4]) if r[4] is not None else 0)
                    n = round((r[3] or 0) * f)            # the sampled buyers of the cell
                    group = next(g for g, (lo, hi) in enumerate(GROUPS) if lo <= n <= hi) if n else None
                    if group is None:
                        continue
                    hit = r[4] is not None and r[4] <= whole[r[1]][j] <= r[5]
                    for cell in (held[(name, group)], flagged[(name, bool(r[8]))]):
                        cell[0] += hit
                        cell[1] += 1
            print(f"by {by}, sample {f:g}{'' if top is None else f', whole above {top:g}'} ({copies} samples):")
            for j, name in enumerate(("revenue", "orders")):
                exact = sum(float(v[j] or 0) for v in whole.values()) * copies
                print(f"  {name:8} the estimates' sum over the whole: {total[name] / exact:.4f}; mean width of an interval {sum(widths[name]) / len(widths[name]):,.0f}")
                line = [f"{lo}-{hi if hi < 10 ** 9 else ''}: {held[(name, g)][0] / held[(name, g)][1]:.0%} of {held[(name, g)][1]}"
                        for g, (lo, hi) in enumerate(GROUPS) if held[(name, g)][1]]
                print(f"  {name:8} " + "; ".join(line))
                line = [f"is_few_sampled {few}: {flagged[(name, few)][0] / flagged[(name, few)][1]:.0%} of {flagged[(name, few)][1]}"
                        for few in (False, True) if flagged[(name, few)][1]]
                print(f"  {'':8} " + "; ".join(line))


if __name__ == "__main__":
    args = sys.argv[1:]
    quantile = float(args[(at := args.index("--whole")) + 1]) if "--whole" in args else None
    args = args if quantile is None else args[:at] + args[at + 2:]
    main(int(args[0]) if args else 200, [float(x) for x in args[1:]] or [0.5, 0.2], quantile)
