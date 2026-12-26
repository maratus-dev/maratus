"""Why a number changed, on the store model: month-over-month changes split into mix and rate, and the search for the
dimensions that explain them (docs/design/change.md).

    python bench/store/change.py STORE_DIR [--threads N] [--memory 16GB] [--only splits drivers each pairs tree noise]

April 2020 against March 2020: the conversion from a view to a purchase by category; the revenue per visitor by the
category of the first product a user saw (a user's own attribute, so each visitor is in one group); revenue against
its items (volume, mix, rate) by category, the volume the model's (`volume: items`) and the same given by the call; then
the search over the model's dimensions for the conversion, once (it takes minutes), and each dimension's own statement
timed alone; the conversion by the pairs of category and weekday, and its decomposition tree over the attributes
(category, first category, brand, hour of day, day of week), the noise checked as by default; `noise`: the conversion's split by
category with and without its intervals, and the search over the attributes with the noise checked and not. Prints
each answer and its time (best of 3; the searches and the tree once). `--only` runs some of those parts.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any

import duckdb

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from maratus import Engine, Result

MODEL = Path(__file__).with_name("model.yaml")
ATTRIBUTES = ["category", "first_category", "brand", "hour_of_day", "day_of_week"]     # the tree's candidates: the quick ones (no measure per visit)
APRIL = {"period": ["2020-04-01", "2020-04-30"], "as_of": "2020-04-30"}
SPLITS: dict[str, tuple[dict[str, Any], str, str | None, int]] = {
    "view to purchase by category": ({"measures": ["view_to_purchase"], **APRIL}, "category", None, 5),
    "revenue per visitor by first category": ({"measures": ["rpv"], "formulas": {"rpv": "revenue / nullif(visitors, 0)"}, **APRIL}, "first_category", None, 2),
    "revenue per item by category (the model's volume)": ({"measures": ["revenue"], **APRIL}, "category", None, 2),
    "revenue per item by category (per items)": ({"measures": ["revenue"], **APRIL}, "category", "items", 2),
}


def best(f: Any) -> tuple[float, Result]:
    times, result = [], None
    for _ in range(3):
        t = time.perf_counter()
        result = f()
        times.append(time.perf_counter() - t)
    assert result is not None
    return min(times), result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("store", type=Path, help="the folder of store.duckdb")
    ap.add_argument("--threads", type=int)
    ap.add_argument("--memory", default="16GB")
    ap.add_argument("--only", nargs="+", choices=["splits", "drivers", "each", "pairs", "tree", "noise"],
                    default=["splits", "drivers", "each", "pairs", "tree", "noise"])
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    con = duckdb.connect(str(a.store / "store.duckdb"), read_only=True)
    con.execute(f"SET memory_limit = '{a.memory}'")
    if a.threads:
        con.execute(f"SET threads = {a.threads}")
    engine = Engine.from_file(MODEL, con=con)
    for name, (request, dimension, volume, digits) in SPLITS.items() if "splits" in a.only else ():
        took, result = best(lambda r=request, d=dimension, p=volume: engine.mix_rate(r, d, volume=p))
        print(f"## {name}: {took:.2f} s (best of 3)\n")
        print(result.text(digits, max_rows=None), end="\n\n", flush=True)
    request = {"measures": ["view_to_purchase"], **APRIL}
    if "drivers" in a.only:
        t = time.perf_counter()
        result = engine.drivers(request)
        took = time.perf_counter() - t
        print(f"## drivers of view to purchase: {took:.2f} s (once, {result.sql.count(';') + 1} statements)\n")
        print(result.text(5, max_rows=None), end="\n\n", flush=True)
    if "each" in a.only:
        each(engine, request)
    if "pairs" in a.only:
        took, result = best(lambda: engine.mix_rate(request, ["category", "day_of_week"]))
        print(f"## view to purchase by category and weekday: {took:.2f} s (best of 3)\n")
        print(result.text(5, max_rows=None), end="\n\n", flush=True)
    if "tree" in a.only:
        t = time.perf_counter()
        result = engine.drivers_tree(request, dimensions=ATTRIBUTES)
        took = time.perf_counter() - t
        print(f"## the tree of view to purchase over {', '.join(ATTRIBUTES)}: {took:.2f} s (once, {result.sql.count(';') + 1} statements)\n")
        print(result.text(5, max_rows=None), end="\n\n", flush=True)
    if "noise" in a.only:
        noise(engine, request)


def noise(engine: Engine, request: dict[str, Any]) -> None:
    """The split with and without its intervals (best of 3), the search over the attributes with and without the noise
    (once each)."""
    for asked in (False, True):
        took, result = best(lambda x=asked: engine.mix_rate({**request, "intervals": x}, "category"))
        print(f"## view to purchase by category, intervals {asked}: {took:.2f} s (best of 3)\n")
        print(result.text(5, max_rows=None), end="\n\n", flush=True)
    for asked in (False, True):
        t = time.perf_counter()
        result = engine.drivers({**request, "intervals": asked}, dimensions=ATTRIBUTES)
        print(f"## drivers over {', '.join(ATTRIBUTES)}, intervals {asked}: {time.perf_counter() - t:.2f} s (once)\n")
        print(result.text(5, max_rows=None), end="\n\n", flush=True)


def each(engine: Engine, request: dict[str, Any]) -> None:
    print("## each dimension alone\n")
    for d in engine.model.dimensions:
        t = time.perf_counter()
        engine.drivers(request, dimensions=[d])
        print(f"{d}: {time.perf_counter() - t:.2f} s", flush=True)


if __name__ == "__main__":
    main()
