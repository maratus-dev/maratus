"""The bootstrap of a trimmed or capped measure with the outliers ranked again in every replicate (docs/design/noise.md,
step 20): an aggregate of the rows a trim keeps, a trim `per` an order (its units go with their customer) and per a
channel (its values hold rows of many customers), a nested measure's groups. Each replicate is computed in Python: the
rows with their customers' weights, the scores as often as they are drawn, the threshold, the aggregate of what stays."""
from __future__ import annotations

import copy
import datetime as dt
import math
import random
import statistics
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass

import duckdb
import pytest
from test_noise import COVERAGE_MODEL, Z, _poisson, _quantile, centred, order_statistics, weights
from test_trims_per import raw_model
from thresholds_ref import Threshold

from maratus import Engine, build

R = 40
PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}
NESTED = {"day_aov": {"agg": "avg", "of": "aov", "per": ["country", "day"]}, "typical": {"agg": "median", "of": "revenue", "per": "entity"},
          "typical_aov": {"agg": "median", "of": "aov", "per": "entity"}, "mean_aov": {"agg": "avg", "of": "aov", "per": "entity"},
          "mean_value": {"agg": "avg", "of": "revenue", "per": "entity"}}


@dataclass(frozen=True)
class Row:
    """An order: its month, its customer (None: a guest), itself, its channel, its amount, its campaign, its country, its day."""
    month: dt.date
    customer: int | None
    order: int
    channel: str | None
    amount: float
    campaign: int | None
    country: str | None
    day: dt.date


def _rows(con) -> dict[dt.date, list[Row]]:
    out: dict[dt.date, list[Row]] = defaultdict(list)
    for r in con.execute("""SELECT CAST(date_trunc('month', o.order_date) AS DATE), o.customer_id, o.order_id, k.channel, o.amount, o.campaign_id, c.country, o.order_date
                            FROM orders o LEFT JOIN campaigns k ON k.campaign_id = o.campaign_id LEFT JOIN customers c ON c.customer_id = o.customer_id
                            WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' ORDER BY 1, o.amount, o.order_id""").fetchall():
        out[r[0]].append(Row(*r))
    return out


def _unit(mod: str, r: Row) -> object:
    return r.order if mod in ("no_big_orders", "orders_capped_each") else r.channel if mod in ("no_top_channel", "channels_capped") else r.customer


def _drawn(rows: list[Row], mod: str) -> list[list[int]]:
    """Each row's weight per replicate: its customer's; a guest's order a draw of its own, numbered by its amount among
    the guests' rows of its ranked unit (~n where the trim ranks customers)."""
    seen: dict[object, int] = defaultdict(int)
    out = []
    for r in rows:
        if r.customer is not None:
            out.append(weights(str(r.customer), R))
            continue
        u = _unit(mod, r)
        seen[u] += 1
        out.append(weights(f"~{seen[u]}" if u is None else f"~{u}/{seen[u]}", R))
    return out


def _factors(rows: list[Row], ws: list[int], mod: str) -> dict[object, float]:
    """The factor of each ranked unit in one replicate: 0 left out, threshold / score of one capped, 1 (not in it) of the others."""
    score: dict[object, float] = defaultdict(float)
    times: dict[object, int] = {}
    shared = mod in ("no_top_channel", "channels_capped")      # a channel's orders are many customers': there once, its score as they are drawn
    for r, w in zip(rows, ws):
        if (u := _unit(mod, r)) is not None and w:
            score[u] += (1 if mod == "channels_capped" else r.amount) * (w if shared else 1)
            times[u] = 1 if shared else w
    score = {u: round(s, 6) for u, s in score.items()}
    if mod == "no_top_channel":
        return {max(score, key=lambda u: (score[u], u)): 0.0} if score else {}
    copies = [s for u, s in score.items() for _ in range(times[u])]
    if not copies:
        return {}
    top, bottom = {"no_whales": (0.99, None), "core": (0.95, 0.05), "capped": (0.95, None), "no_big_orders": (0.9, None), "orders_capped_each": (0.9, None),
                   "channels_capped": (0.5, None)}[mod]
    q, low = _quantile(copies, top), None if bottom is None else _quantile(copies, bottom)
    assert q is not None
    if mod in ("capped", "orders_capped_each", "channels_capped"):
        return {u: q / s for u, s in score.items() if s > q}
    return {u: 0.0 for u, s in score.items() if s > q or (low is not None and s < low)}


Value = Callable[[list[tuple[Row, int, float]]], float | None]      # (the row, its copies, its factor) of the rows drawn -> the measure


def _median(rows: list[tuple[Row, int, float]]) -> float | None:
    return _quantile([r.amount * f for r, w, f in rows for _ in range(w)], 0.5)


def _sum(rows: list[tuple[Row, int, float]]) -> float:
    return sum(r.amount * w * f for r, w, f in rows)


def _aov(rows: list[tuple[Row, int, float]]) -> float | None:
    n = sum(w for _, w, _ in rows)
    return _sum(rows) / n if n else None


def _buyers(rows: list[tuple[Row, int, float]]) -> float:
    return sum({r.customer: w for r, w, _ in rows if r.customer is not None}.values())


def _orders(rows: list[tuple[Row, int, float]]) -> float:
    return sum(w * f for _, w, f in rows)


def _day_aovs(rows: list[tuple[Row, int, float]]) -> dict[object, float]:
    groups: dict[object, list[tuple[float, float]]] = defaultdict(list)
    for r, w, f in rows:
        if r.country is not None:
            groups[r.country, r.day].append((r.amount * w * f, w * f))
    return {k: sum(a for a, _ in g) / sum(n for _, n in g) for k, g in groups.items()}


def _day_aov(rows: list[tuple[Row, int, float]]) -> float | None:
    return statistics.fmean(aovs.values()) if (aovs := _day_aovs(rows)) else None


def _per_customer(of: Callable[[list[float]], float]) -> Value:
    def value(rows: list[tuple[Row, int, float]]) -> float | None:
        own: dict[int, list[float]] = defaultdict(list)
        times = {}
        for r, w, f in rows:
            if r.customer is not None:
                own[r.customer].append(r.amount * f)
                times[r.customer] = w
        return _quantile([of(xs) for c, xs in own.items() for _ in range(times[c])], 0.5)
    return value


CASES: list[tuple[str, str, Value]] = [
    ("median_order@no_whales", "no_whales", _median), ("median_order@core", "core", _median),
    ("median_order@no_big_orders", "no_big_orders", _median), ("revenue@no_big_orders", "no_big_orders", _sum), ("aov@no_big_orders", "no_big_orders", _aov),
    ("buyers@no_big_orders", "no_big_orders", _buyers), ("revenue@orders_capped_each", "orders_capped_each", _sum),
    ("revenue@no_top_channel", "no_top_channel", _sum), ("median_order@no_top_channel", "no_top_channel", _median),
    ("day_aov@no_whales", "no_whales", _day_aov), ("typical@no_whales", "no_whales", _per_customer(sum)),
    ("typical@capped", "capped", _per_customer(sum)), ("orders@channels_capped", "channels_capped", _orders),
    ("typical_aov@no_whales", "no_whales", _per_customer(statistics.fmean))]


def _engine(backend, **parts) -> Engine:
    return Engine(build(raw_model(measures=NESTED, modifiers={"channels_capped": {"cap": {"measure": "orders", "per": "channel", "quantile": 0.5}}})), dialect=backend.name, **parts)


@pytest.mark.parametrize("measure, mod, value", CASES, ids=[m for m, _, _ in CASES])
def test_each_replicate_ranks_the_outliers_again(con, backend, measure, mod, value):
    """Per month and replicate the rows weighted by their customers, the ranked units' scores as often as they are drawn,
    the threshold at their quantile (the highest channel left out), the measure of what stays; then the order statistics.
    The answer's own threshold in every replicate would give other ends."""
    got = backend.query(_engine(backend).compile({"measures": [measure], "by": ["month"], **PERIOD, "intervals": {"bootstrap": R}, "min_group": False}).sql)
    data, fixed = _rows(con), 0
    assert [r[0] for r in got] == sorted(data)
    for m, est, lo, hi in got:
        rows = data[m]
        drawn = _drawn(rows, mod)
        once = _factors(rows, [1] * len(rows), mod)

        def kept(factors: dict[object, float], ws: list[int], rows: list[Row] = rows) -> list[tuple[Row, int, float]]:
            return [(r, w, f) for r, w in zip(rows, ws) if w and (f := factors.get(_unit(mod, r), 1.0)) > 0]

        def of(factors: dict[object, float], ws: list[int]) -> float | None:
            return value(kept(factors, ws))

        own = _day_aovs(kept(once, [1] * len(rows)))

        def ends(factors: Callable[[list[int]], dict[object, float]], cells: list[list[int]], own: dict[object, float] = own) -> tuple[float, float]:
            if value is _day_aov:                # groups: each stands for the replicates it is absent from
                return order_statistics(centred(own, [_day_aovs(kept(factors(ws), ws)) for ws in cells], "avg"), 0.95)
            return order_statistics([x for ws in cells if (x := of(factors(ws), ws)) is not None], 0.95)
        assert est == pytest.approx(of(once, [1] * len(rows)), rel=1e-9), m
        cells = [[w[r] for w in drawn] for r in range(R)]
        want = ends(lambda ws, rows=rows: _factors(rows, ws, mod), cells)
        assert [lo, hi] == pytest.approx(want, rel=1e-9), m
        fixed += want != ends(lambda ws, once=once: once, cells)
    assert fixed or measure == "typical@capped"      # a median does not see the cap above it move


@pytest.mark.parametrize("measure, value", [("median_order", _median), ("typical_aov", _per_customer(statistics.fmean))], ids=["median_order", "typical_aov"])
def test_a_comparison_ranks_both_sides_scores_together(con, backend, measure, value):
    """The median order (the median of the customers' aov) without the whales against the month before: in each replicate one
    threshold, the quantile of both months' scores as often as their customers are drawn (a customer's weight is the same in both)."""
    got = backend.query(_engine(backend).compile({"measures": [f"{measure}@no_whales@delta(-1, month)"], "by": ["month"], **PERIOD,
                                                  "intervals": {"bootstrap": R}, "min_group": False}).sql)
    data = _rows(con)
    months = sorted(data)
    for (m, est, lo, hi), before in zip(got[1:], months):
        sides = [data[m], data[before]]
        drawn = [_drawn(rows, "no_whales") for rows in sides]

        def of(ws: list[list[int]], sides: list[list[Row]] = sides) -> float:
            totals = [defaultdict(float), defaultdict(float)]
            times: dict = {}
            for side, rows, w in zip(totals, sides, ws):
                for r, k in zip(rows, w):
                    if r.customer is not None and k:
                        side[r.customer] += r.amount
                        times[r.customer] = k
            q = _quantile([round(s, 6) for side in totals for c, s in side.items() for _ in range(times[c])], 0.99)
            a, b = (value([(r, k, 1.0) for r, k in zip(rows, w) if k and (r.customer is None or round(side[r.customer], 6) <= q)])
                    for side, rows, w in zip(totals, sides, ws))
            return a - b
        assert est == pytest.approx(of([[1] * len(rows) for rows in sides]), rel=1e-9, abs=1e-9), m
        want = order_statistics([of([[w[r] for w in ws] for ws in drawn]) for r in range(R)], 0.95)
        assert [lo, hi] == pytest.approx(want, rel=1e-9, abs=1e-9), m


def test_a_nested_formula_counts_its_thresholds_pull(con, backend):
    """The average over the customers of their aov without the whales, by the delta method: a customer kept pulls by its
    aov less the average A, over the number kept, and every scored one by its pull on the threshold too, with the slope of
    the aovs' sum less A times that of the number (docs/design/noise.md, step 15). Before, the threshold was taken as given."""
    got = backend.query(_engine(backend).compile({"measures": ["mean_aov@no_whales"], "by": ["month"], **PERIOD, "intervals": True, "min_group": False}).sql)
    data, moved = _rows(con), 0
    for m, est, lo, hi in got:
        own: dict[int, list[float]] = defaultdict(list)
        for r in data[m]:
            if r.customer is not None:
                own[r.customer].append(r.amount)
        th = Threshold([(c, round(sum(xs), 6), True) for c, xs in own.items()], "trim", top=0.99)
        aovs = {c: statistics.fmean(xs) for c, xs in own.items() if th.kept(c)}
        ones = dict.fromkeys(aovs, 1.0)
        a = statistics.fmean(aovs.values())
        cs, cn = th.corrections(aovs), th.corrections(ones)
        pulls = [((aovs.get(c, 0.0) + cs[c]) - a * (ones.get(c, 0.0) + cn[c])) / len(aovs) for c in own]
        se = math.sqrt(sum(x * x for x in pulls))
        assert [est, lo, hi] == pytest.approx([a, a - Z * se, a + Z * se], rel=1e-9), m
        moved += abs(se - math.sqrt(sum((x - a) ** 2 for x in aovs.values())) / len(aovs)) > 1e-3 * se
    assert moved


def test_what_is_said_of_a_trimmed_measure(con):
    """The delta method names the bootstrap where it ranks again; the bootstrap says that it does, and what it cannot rank: the
    values of a dimension inside each entity's own value, and over a window."""
    engine = Engine(build(raw_model(measures=NESTED)), con=con)

    def noise(measures: list[str], intervals: object) -> str:
        c = engine.compile({"measures": measures, "by": ["month"], **PERIOD, "intervals": intervals, "min_group": False})
        return next(n for n in c.notes if n.code == "NOISE")
    delta = noise(["median_order@no_whales", "revenue@no_big_orders"], True)
    assert "a standard deviation; the bootstrap gives one" in delta
    assert ("revenue@no_big_orders: no interval (trimmed by no_big_orders, which ranks the values of order, not the entities: the noise of its threshold "
            "is not counted; the bootstrap gives one") in delta
    boot = noise(["median_order@no_whales", "revenue@no_big_orders", "revenue@no_whales", "mean_value@no_big_orders",
                  "revenue@last(2, month)@no_big_orders"], {"bootstrap": R})
    assert "median_order@no_whales, revenue@no_big_orders: the outliers are ranked again in each replicate, as often as they are drawn" in boot
    assert "revenue@no_whales: the threshold of the trim or the cap is read from the data" in boot
    assert "mean_value@no_big_orders: no interval (trimmed by no_big_orders, which ranks the values of order inside each entity's value" in boot
    assert "which ranks the values of order, not the entities: the noise of its threshold is not counted)" in boot


def _runs():
    """400 runs, each a Poisson(150) number of customers of 1 + Poisson(1) orders of exponential amounts (mean 50)."""
    rng = random.Random(20261222)
    runs, orders = [], []
    for run in range(400):
        for _ in range(_poisson(rng, 150)):
            runs.append(run)
            orders += [(len(runs), rng.expovariate(1 / 50)) for _ in range(1 + _poisson(rng, 1))]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [list(range(1, len(runs) + 1)), runs])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, unnest($3) AS order_id, DATE '2026-01-05' AS day",
                [[c for c, _ in orders], [a for _, a in orders], list(range(len(orders)))])
    return con


def test_about_95_percent_of_the_intervals_hold_the_truth():
    """Orders above their 0.9 quantile left out, by run: with amounts of mean 50 the quantile is 50 ln 10, the orders below it
    average 50 (1 - 0.1 (1 + ln 10)) / 0.9 = 37.21, their median is -50 ln(0.55) = 29.89, and 300 orders are 300 x 0.9 x 37.21."""
    raw = copy.deepcopy(COVERAGE_MODEL)
    raw["dimensions"]["order"] = {"table": "orders", "expr": "order_id"}
    raw["measures"]["middle"] = {"fact": "orders", "agg": "median", "expr": "amount"}
    raw["modifiers"] = {"small": {"trim": {"measure": "revenue", "per": "order", "drop_above": 0.9}}}
    rows = Engine(build(raw), con=_runs(), check_keys=False).run({"measures": ["revenue@small", "avg_order@small", "middle@small"], "by": ["run"],
                                                                  "as_of": "2026-01-31", "intervals": {"bootstrap": 100}}).rows
    mean = 50 * (1 - 0.1 * (1 + math.log(10))) / 0.9
    assert len(rows) == 400
    for j, truth in enumerate([270 * mean, mean, -50 * math.log(0.55)]):
        held = sum(1 for r in rows if r[4 + 2 * j] <= truth <= r[5 + 2 * j]) / len(rows)
        assert 0.90 <= held <= 0.98, (j, held)
