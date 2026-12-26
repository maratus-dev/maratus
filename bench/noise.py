"""The cost of `intervals` on REES46: the plain answer, the delta method, the Poisson bootstrap at 100 and 200 replicates.

    python bench/noise.py DUCKDB_FILE [threads] [runs]     # data/rees46/rees46.duckdb from bench/rees46/prepare.py

Each request runs in each form `runs` times (3 by default), opened read-only; shown: the best wall time of each, and the
half width of each measure's interval in percent of its value in the largest row (the delta method's next to the
bootstrap's: the two should be close where both apply). The model gets one more measure, the median price of a
purchase, for the bootstrap of a quantile.
"""
from __future__ import annotations

import sys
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
    "revenue, buyers, arppu by month (purchases, 6.8M rows)": {"measures": ["revenue", "buyers", "arppu"], "by": ["month"]},
    "the change of revenue against the month before, by month": {"measures": ["revenue@relative_change(-1, month)"], "by": ["month"],
                                                                 "period": ["2019-11-01", "2020-04-30"]},
    "median price of a purchase by category, one month": {"measures": ["median_price"], "by": ["category"], "period": ["2019-11-01", "2019-11-30"]},
}
FORMS = {"plain": None, "delta": True, "bootstrap 100": {"bootstrap": 100}, "bootstrap 200": {"bootstrap": 200}}


def main() -> None:
    file = sys.argv[1]
    threads = int(sys.argv[2]) if len(sys.argv) > 2 else 4
    runs = int(sys.argv[3]) if len(sys.argv) > 3 else 3
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["median_price"] = {"fact": "purchases", "agg": "median", "expr": "price"}
    con = duckdb.connect(file, read_only=True)
    con.execute(f"SET threads = {threads}")
    engine = Engine(build(raw), con=con)
    for title, request in REQUESTS.items():
        print(f"\n{title}")
        widths: dict[str, list[str]] = {}
        for form, spec in FORMS.items():
            body = {**request, "as_of": AS_OF, **({} if spec is None else {"intervals": spec})}
            sql = engine.compile(body).sql
            best, rows = float("inf"), []
            for _ in range(runs):
                t = time.perf_counter()
                rows = con.execute(sql).fetchall()
                best = min(best, time.perf_counter() - t)
            k, n = len(request["by"]), len(request["measures"])
            if spec is not None and rows:
                top = max(rows, key=lambda r: abs(r[k]) if isinstance(r[k], (int, float)) else 0)
                widths[form] = [f"{100 * (top[k + n + 2 * j + 1] - top[k + n + 2 * j]) / 2 / abs(top[k + j]):.2f} %"
                                if top[k + j] and top[k + n + 2 * j] is not None else "-" for j in range(n)]
            print(f"  {form:14} {best:8.2f} s  {len(rows)} rows" + (f"  half widths in the largest row: {', '.join(widths[form])}" if form in widths else ""))


if __name__ == "__main__":
    main()
