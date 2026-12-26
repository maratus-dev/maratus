"""How often the engine's own 95 % intervals of trimmed and capped nested measures hold the truth (docs/design/noise.md, step 26).

    python bench/noise_thresholds.py [runs] [people a month] [replicates]          # 0 replicates: the delta method
    python bench/noise_thresholds.py ties [runs] [people a month] [replicates]     # ranked by a count, whose scores tie at the threshold
    python bench/noise_thresholds.py mass [runs] [people a month] [replicates]     # ... the same with no step near: many share the threshold's score
    python bench/noise_thresholds.py gap [runs] [people a month] [replicates]      # ... with a gap near it: a few people of many more orders
    python bench/noise_thresholds.py top [runs] [replicates]                       # a number of people left out (`drop_largest`)

Data sets of two months in one table, each a row of the answer: a Poisson number of people of January, of February and of
both, 1 + Poisson(1) orders a month each, amounts exponential around a person's lognormal(0, 1) level, eight shops at random.
The truth is the measure's mean over the data sets, 0 for the change between two months drawn alike. `se / sd` is the
interval's half width over 1.96, against the values' own spread over the data sets: 1 where the width is right."""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
from collections.abc import Callable

import duckdb
import numpy as np
import pandas as pd

from maratus import Engine, build

MODEL = {
    "name": "thresholds", "tables": {"people": {"key": "id"}}, "entity": {"table": "people", "key": "id", "anchor": "first", "anchors": {"first": "first_day"}},
    "facts": {"buys": {"table": "buys", "date": "day", "entity": "person"}},
    "dimensions": {"shop": {"table": "buys", "expr": "shop"}, "data_set": {"table": "buys", "expr": "data_set"}},
    "modifiers": {"trimmed": {"trim": {"measure": "revenue", "drop_above": 0.9}}, "capped": {"cap": {"measure": "revenue", "quantile": 0.9}},
                  "half": {"trim": {"measure": "orders", "drop_above": 0.5}}, "half_capped": {"cap": {"measure": "orders", "quantile": 0.5}},
                  "few": {"trim": {"measure": "orders", "drop_above": 0.8}}, "few_capped": {"cap": {"measure": "orders", "quantile": 0.8}},
                  **{f"top{n}": {"trim": {"measure": "revenue", "drop_largest": n}} for n in (20, 80, 200)}},
    "measures": {"revenue": {"fact": "buys", "agg": "sum", "expr": "amount"}, "orders": {"fact": "buys", "agg": "count"}, "buyers": {"fact": "buys", "agg": "count_distinct", "expr": "person"}, "aov": {"expr": "revenue / orders"},
                 "net": {"expr": "revenue - 2 * orders"}, "avg_orders": {"agg": "avg", "of": "orders", "per": "entity"},
                 "avg_revenue": {"agg": "avg", "of": "revenue", "per": "entity"},
                 "avg_aov": {"agg": "avg", "of": "aov", "per": "entity"}, "avg_net": {"agg": "avg", "of": "net", "per": "entity"},
                 "avg_aov_inside": {"agg": "avg", "of": "aov@trimmed", "per": "entity"}, "shop_aov": {"agg": "avg", "of": "aov", "per": "shop"}},
}
ASKED = [f"{m}@{mod}" for mod in ("trimmed", "capped") for m in ("avg_revenue", "avg_aov", "avg_net", "shop_aov")] + ["avg_aov_inside"]


PORTION = 50          # data sets in one table: a thousand at once took tens of gigabytes


def drawn(rng: np.random.Generator, runs: int, size: int) -> pd.DataFrame:
    out, first = [], 0
    for months in ((1,), (2,), (1, 2)):
        n = rng.poisson(size / 2, runs)
        data_set, person = np.repeat(np.arange(runs), n), first + np.arange(n.sum())
        first += n.sum()
        for month in months:
            k, level = 1 + rng.poisson(1, len(person)), rng.lognormal(0, 1, len(person))
            out.append(pd.DataFrame({"data_set": np.repeat(data_set, k), "person": np.repeat(person, k), "day": dt.date(2026, month, 5),
                                     "amount": np.repeat(level, k) * rng.exponential(1, k.sum()), "shop": rng.integers(0, 8, k.sum())}))
    return pd.concat(out, ignore_index=True)


def tied(rng: np.random.Generator, runs: int, size: int, share: float) -> pd.DataFrame:
    """Two months of people drawn alike, `share` of whom have three orders or fewer: the 0.8 quantile of the orders a person is 3
    in most data sets where the share is above it, 4 where it is below, and either from one to the next where it is near."""
    out, first = [], 0
    for month in (1, 2):
        n = rng.poisson(size, runs)
        data_set, person = np.repeat(np.arange(runs), n), first + np.arange(n.sum())
        first += n.sum()
        many = rng.random(len(person)) >= share
        k = np.where(many, 3 + rng.geometric(0.5, len(person)), rng.choice([1, 2, 3], len(person), p=[0.45, 0.32, 0.23]))
        out.append(pd.DataFrame({"data_set": np.repeat(data_set, k), "person": np.repeat(person, k), "day": dt.date(2026, month, 5),
                                 "amount": np.repeat(rng.lognormal(0, 0.5, len(person)), k) * rng.exponential(1, k.sum()), "shop": 0}))
    return pd.concat(out, ignore_index=True)


def ties(runs: int = 1000, size: int = 400, replicates: int = 0) -> None:
    for share in (0.70, 0.78, 0.80, 0.81, 0.83, 0.90):
        print(f"\n{share:.0%} of people with three orders or fewer, cut at the 0.8 quantile of the orders")
        shown(lambda rng, n, share=share: tied(rng, n, size, share), runs, [f"{m}@{mod}" for mod in ("few", "few_capped") for m in ("avg_orders", "avg_revenue", "orders", "revenue", "aov")], replicates)


def massed(rng: np.random.Generator, runs: int, size: int) -> pd.DataFrame:
    """1 + Poisson(1.5) orders a person: 22 % have one, 56 % two or fewer, so the median is 2 in every data set but for the smallest."""
    return _months(rng, runs, size, lambda n: 1 + rng.poisson(1.5, n))


def gapped(rng: np.random.Generator, runs: int, size: int, share: float) -> pd.DataFrame:
    """One to eight orders a person, and `share` of the people thirty more: the 0.8 quantile lies on one side of the gap or the other."""
    return _months(rng, runs, size, lambda n: rng.integers(1, 9, n) + 30 * (rng.random(n) < share))


def _months(rng: np.random.Generator, runs: int, size: int, orders: Callable[[int], np.ndarray]) -> pd.DataFrame:
    out, first = [], 0
    for month in (1, 2):
        n = rng.poisson(size, runs)
        data_set, person = np.repeat(np.arange(runs), n), first + np.arange(n.sum())
        first += n.sum()
        k = orders(len(person))
        out.append(pd.DataFrame({"data_set": np.repeat(data_set, k), "person": np.repeat(person, k), "day": dt.date(2026, month, 5),
                                 "amount": np.repeat(rng.lognormal(0, 0.5, len(person)), k) * rng.exponential(1, k.sum()), "shop": rng.integers(0, 8, k.sum())}))
    return pd.concat(out, ignore_index=True)


def mass(runs: int = 1000, size: int = 3000, replicates: int = 0) -> None:
    print("\n1 + Poisson(1.5) orders a person, cut at the median of the orders")
    shown(lambda rng, n: massed(rng, n, size), runs, [f"{m}@{mod}" for mod in ("half", "half_capped")
                                                      for m in ("buyers", "orders", "revenue", "aov", "avg_orders", "avg_revenue", "avg_aov", "shop_aov")], replicates)


def gap(runs: int = 1000, size: int = 400, replicates: int = 0) -> None:
    for share in (0.16, 0.18, 0.20, 0.22):
        print(f"\none to eight orders a person, {share:.0%} of people with thirty more, cut at the 0.8 quantile of the orders")
        shown(lambda rng, n, share=share: gapped(rng, n, size, share), runs, [f"{m}@{mod}" for mod in ("few", "few_capped") for m in ("orders", "avg_orders")], replicates)


def top(runs: int = 1000, replicates: int = 0) -> None:
    for size, n in ((400, 20), (400, 80), (400, 200), (60, 20)):
        print(f"\n1 + Poisson(1.5) orders a person, the {n} of about {size} people who paid most left out")
        shown(lambda rng, k, size=size: massed(rng, k, size), runs, [f"{m}@top{n}" for m in ("buyers", "orders", "revenue", "aov", "avg_revenue")], replicates)


def main(runs: int = 1000, size: int = 200, replicates: int = 0) -> None:
    shown(lambda rng, n: drawn(rng, n, size), runs, ASKED, replicates)


def shown(draw: Callable[[np.random.Generator, int], pd.DataFrame], runs: int, asked_for: list[str], replicates: int) -> None:
    rng = np.random.default_rng(7)
    rows: dict[tuple[str, int], list[tuple[float, ...]]] = {}
    named: dict[tuple[str, int], int] = {}
    for done in range(0, runs, PORTION):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as spill, duckdb.connect() as con:
            con.execute(f"SET memory_limit = '3GB'; SET threads = 2; SET temp_directory = '{spill}'")
            con.register("drawn", draw(rng, min(PORTION, runs - done)))
            con.execute("CREATE TABLE buys AS SELECT * REPLACE (CAST(day AS DATE) AS day) FROM drawn")
            con.unregister("drawn")
            con.execute("CREATE TABLE people AS SELECT DISTINCT person AS id, DATE '2026-01-01' AS first_day FROM buys")
            engine = Engine(build(MODEL), con=con)
            for m in asked_for:
                for asked, by in ((m, ["data_set"]), (f"{m}@delta(-1, month)", ["data_set", "month"])):
                    r = engine.run({"measures": [asked], "by": by, "period": ["2026-01-01", "2026-01-31" if len(by) == 1 else "2026-02-28"], "as_of": "2026-02-28",
                                    "intervals": {"bootstrap": replicates} if replicates else True, "min_group": False})
                    at = m, len(by)
                    rows.setdefault(at, []).extend(x[len(by):len(by) + 3] for x in r.rows if len(by) == 1 or x[1].month == 2)
                    named[at] = named.get(at, 0) + sum(int(n.split("too narrow in ")[1].split(" of ")[0].replace(",", "")) for n in r.notes if n.code == "INTERVAL_TIED_THRESHOLD")
        print(f"{min(done + PORTION, runs)} of {runs}", file=sys.stderr, flush=True)
    print("measure | alone: held, se / sd | against the month before: held, se / sd")
    for m in asked_for:
        cells = []
        for keys in (1, 2):
            got = np.array(rows[m, keys], dtype=float)
            truth = got[:, 0].mean() if keys == 1 else 0.0
            held, se = ((got[:, 1] <= truth) & (truth <= got[:, 2])).mean(), np.sqrt((((got[:, 2] - got[:, 1]) / 2 / 1.96) ** 2).mean())
            cells.append(f"{100 * held:.1f}, {se / got[:, 0].std():.2f}" + (f" (named in {named[m, keys]})" if named[m, keys] else ""))
        print(f"{m} | {' | '.join(cells)}", flush=True)


if __name__ == "__main__":
    named = {"ties": ties, "mass": mass, "gap": gap, "top": top}.get("".join(sys.argv[1:2]))
    (named or main)(*(int(x) for x in sys.argv[1 + (named is not None):]))
