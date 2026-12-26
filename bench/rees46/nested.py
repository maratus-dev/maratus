"""Nested measures on the REES46 dataset (411 million events) in DuckDB: the shapes built on 11 and 12 Dec 2026
(docs/design/nested-contexts.md), each next to the nearest request that worked before.

    python bench/rees46/nested.py DATA_DIR [threads] [--only TEXT]    # DATA_DIR holds rees46.duckdb (bench/rees46/prepare.py --duckdb)

The database file is attached read-only. Each request runs three times, the best time is shown with the rows of the
answer. The measures of the new shapes are added to the model here: the model of the bench stays as its controls need it.

Each request runs in a process of its own (`--one N` is that process). In one process, on Windows, a heavy statement
got slower each time it ran, on a new connection too: the funnel of January under a nested measure took 17.7, 54, 72
and 86 s in a row, and 18 s again in the next process (12 Dec 2026). So the best of three is the first run there.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import duckdb
import yaml

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src")]

from maratus import Engine, build

AS_OF = "2020-04-30"
JANUARY = ["2020-01-01", "2020-01-31"]
MEASURES = {
    "median_aov": {"agg": "median", "of": "aov", "per": "entity"},                  # over a formula: built 6 Dec 2026
    "daily_revenue": {"agg": "avg", "of": "revenue", "per": "day"},
    "aov_28": {"expr": "revenue@last(28, day) / nullif(orders@last(28, day), 0)"},   # a window in the formula
    "median_aov_28": {"agg": "median", "of": "aov_28", "per": "entity"},
    "bought_rate": {"expr": "purchase.bought / nullif(purchase.viewed, 0)"},         # a funnel's steps in the formula
    "best_category_rate": {"agg": "max", "of": "bought_rate", "per": "first_category"},
    "best_week": {"agg": "max", "of": "revenue", "per": "life_week"},               # per a step of life
    "cohort_arpu": {"agg": "avg", "of": "arpu@D30", "per": "cohort_month"},         # per a cohort key: the average cohort
    "cohort_curve": {"agg": "avg", "of": "arpu", "per": "cohort_month"},
}
QUERIES: dict[str, tuple[dict[str, Any], bool]] = {      # name: (request, with the model's min_group)
    "before: aov by month": ({"measures": ["aov"], "by": ["month"]}, False),
    "before: median_aov by month": ({"measures": ["median_aov", "buyers"], "by": ["month"]}, False),
    "window: median_aov@last(28, day) by month": ({"measures": ["median_aov@last(28, day)", "buyers"], "by": ["month"]}, False),
    "window in the formula: median_aov_28 by month": ({"measures": ["median_aov_28", "buyers"], "by": ["month"]}, False),
    "before: revenue@last(7, day) by day, January": ({"measures": ["revenue@last(7, day)", "revenue"], "by": ["day"], "period": JANUARY}, False),
    "window: daily_revenue@last(7, day) by day, January (a moving average)":
        ({"measures": ["daily_revenue@last(7, day)", "revenue"], "by": ["day"], "period": JANUARY}, False),
    "window: median_aov@last(7, day) by day, January": ({"measures": ["median_aov@last(7, day)", "buyers"], "by": ["day"], "period": JANUARY}, False),
    "before: the funnel by first_category, January":
        ({"measures": ["purchase.viewed", "purchase.bought"], "by": ["first_category"], "period": JANUARY}, False),
    "a funnel's step: best_category_rate, January": ({"measures": ["best_category_rate"], "period": JANUARY}, False),
    "before: revenue by cohort_month and life_week": ({"measures": ["revenue"], "by": ["cohort_month", "life_week"]}, False),
    "a step of life: best_week by cohort_month": ({"measures": ["best_week", "new_users"], "by": ["cohort_month"]}, False),
    "before: arpu@D30 by cohort_month": ({"measures": ["arpu@D30", "new_users"], "by": ["cohort_month"]}, False),
    "a cohort key: cohort_arpu (the average cohort month's arpu@D30)": ({"measures": ["cohort_arpu"]}, False),
    "a cohort key: cohort_arpu next to arpu@D30 (every user weighing the same)": ({"measures": ["cohort_arpu", "arpu@D30"]}, False),
    "before: arpu by cohort_month and life_month": ({"measures": ["arpu"], "by": ["cohort_month", "life_month"]}, False),
    "a cohort key: cohort_curve by life_month (the average cohort's curve)": ({"measures": ["cohort_curve"], "by": ["life_month"]}, False),
    "before: median_aov by brand, January, no merge": ({"measures": ["median_aov", "buyers"], "by": ["brand"], "period": JANUARY, "min_group": False}, True),
    "is_other: median_aov by brand, January, min_group buyers >= 1000": ({"measures": ["median_aov", "buyers"], "by": ["brand"], "period": JANUARY}, True),
}


def run(data: Path, threads: int, name: str) -> None:
    """One request, three times, on a connection of this process."""
    request, merged = QUERIES[name]
    con = duckdb.connect()
    con.execute(f"SET threads = {threads}; SET temp_directory = '{(data / 'tmp').as_posix()}'")
    con.execute(f"ATTACH '{(data / 'rees46.duckdb').as_posix()}' AS src (READ_ONLY)")
    raw = yaml.safe_load((ROOT / "bench" / "rees46" / "model.yaml").read_text(encoding="utf-8"))
    raw["measures"] |= MEASURES
    model = build({**raw, "min_group": "buyers >= 1000"} if merged else raw)
    sql = Engine(model, tables={t: f"src.{t}" for t in ("events", "purchases", "users", "products")}).sql({**request, "as_of": AS_OF})
    times, rows = [], []
    for _ in range(3):
        t = time.perf_counter()
        rows = con.execute(sql).fetchall()
        times.append(time.perf_counter() - t)
    print(f"{min(times) * 1000:9.0f} ms  {len(rows):5d} rows  {name}", flush=True)


def main() -> None:
    flags = {f: sys.argv[sys.argv.index(f) + 1] for f in ("--only", "--one") if f in sys.argv}
    args = [a for a in sys.argv[1:] if not a.startswith("--") and a not in flags.values()]
    data, threads = Path(args[0]), int(args[1]) if len(args) > 1 else 4
    names = list(QUERIES)
    if "--one" in flags:
        return run(data, threads, names[int(flags["--one"])])
    print(f"REES46, {threads} threads, DuckDB {duckdb.__version__}, as of {AS_OF}, best of 3", flush=True)
    for n, name in enumerate(names):
        if flags.get("--only", "") in name:
            subprocess.run([sys.executable, __file__, str(data), str(threads), "--one", str(n)], check=True)


if __name__ == "__main__":
    main()
