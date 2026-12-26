"""is_few_sampled under `intervals` (docs/design/sampling.md, "The flag under intervals"): a sampled answer's cells judged
by the units behind each measure's interval by the delta method, their linearised values z_u = sum_c g_c y_uc. A total
is flagged as without `intervals` (test_sampling._few_by_hand); a ratio by hand in Python from each sampled customer's
revenue and orders; a simulation of a skewed average order where the cells the flag leaves false hold the expected value
about 95 % of the time."""
from __future__ import annotations

import datetime as dt
import hashlib
import math
import random

import pytest
from conftest import shop_engine
from test_sampling import _few_by_hand

from maratus import Engine, build

REQUEST = {"by": ["week"], "as_of": "2026-04-30", "sample": 0.5, "intervals": True}


def test_a_total_is_flagged_as_without_intervals(con):
    """revenue, orders, buyers by week: the delta method's z of a total is the entity's total, so the flag is the one
    the sample's own intervals have (by hand: test_sampling._few_by_hand)."""
    for measures in (["revenue", "orders", "buyers"], ["orders", "buyers"], ["orders"]):
        rows = con.execute(shop_engine("duckdb").compile({**REQUEST, "measures": measures}).sql).fetchall()
        want = _few_by_hand(con, 0.5, measures)
        got = {r[0]: r[-1] for r in rows}
        assert got == {w: want.get(w, True) for w in got}, measures


def _ratio_by_hand(con, fraction: float, ratio: str) -> tuple[dict, float]:
    """is_few_sampled of a ratio by week, by hand: aov = revenue / orders, or orders per buyer (`per_buyer`). Each sampled
    customer's z = (x - R y) / sqrt(1 + R^2) in its week (the delta method's linearised value, its gradient (1, -R) / Y
    made of length 1), Cochran's rule on the customers with orders, the skewness pooled over the weeks (each week's
    moments about its own mean)."""
    t = f"{round(fraction * 16 ** 8):08x}"
    sampled = {c for (c,) in con.execute("SELECT customer_id FROM customers").fetchall() if hashlib.md5(str(c).encode()).hexdigest()[:8] < t}
    cells: dict = {}
    for c, day, amount in con.execute("SELECT customer_id, order_date, amount FROM orders WHERE order_date <= DATE '2026-04-30'").fetchall():
        if c in sampled:
            e = cells.setdefault(day - dt.timedelta(days=day.weekday()), {}).setdefault(c, [0.0, 0])
            e[0] += float(amount)
            e[1] += 1
    zs = {}
    for w, by_c in cells.items():
        pairs = [(r, o) if ratio == "aov" else (o, 1) for r, o in by_c.values()]
        big_r = sum(x for x, _ in pairs) / sum(y for _, y in pairs)
        zs[w] = [(x - big_r * y) / math.sqrt(1 + big_r * big_r) for x, y in pairs]
    p2 = p3 = big = squares = 0.0
    for z in zs.values():
        mean = sum(z) / len(z)
        p2, p3 = p2 + sum((x - mean) ** 2 for x in z), p3 + sum((x - mean) ** 3 for x in z)
        big, squares = big + len(z), squares + sum(x * x for x in z)
    g1 = 0.0 if p2 <= 1e-9 * squares else (p3 / big) ** 2 / (p2 / big) ** 3
    return {w: len(z) < 30 or len(z) < 25 * g1 for w, z in zs.items()}, g1


def test_a_ratio_by_hand(con):
    """A ratio by week: flagged where its week holds fewer than 30 sampled buyers or fewer than 25 g1^2, g1 the skewness
    of x - R y pooled over the weeks. Orders per buyer (little skew) by the count alone in some weeks; aov, whose whales
    make g1^2 about 100, everywhere; with revenue beside orders per buyer, where either is."""
    request = {**REQUEST, "formulas": {"per_buyer": "orders / nullif(buyers, 0)"}}
    for ratio in ("per_buyer", "aov"):
        want, g1 = _ratio_by_hand(con, 0.5, ratio)
        got = {r[0]: r[-1] for r in con.execute(shop_engine("duckdb").compile({**request, "measures": [ratio]}).sql).fetchall()}
        assert got == {w: want.get(w, True) for w in got}, ratio
        if ratio == "per_buyer":         # the data tells the rule from "always" and from the count alone
            assert any(got.values()) and not all(got.values()) and 25 * g1 > 1
            alone = got
    revenue = _few_by_hand(con, 0.5, ["revenue"])
    rows = con.execute(shop_engine("duckdb").compile({**request, "measures": ["per_buyer", "revenue"]}).sql).fetchall()
    assert {r[0]: r[-1] for r in rows} == {w: alone[w] or revenue.get(w, True) for w in alone}


def test_the_flag_with_the_bootstrap_or_every_entity():
    """The bootstrap's intervals are not judged: empty; a fraction of 1 reads every entity: false."""
    boot = shop_engine("duckdb").compile({**REQUEST, "measures": ["aov"], "intervals": {"bootstrap": 20}})
    assert 'CAST(NULL AS BOOLEAN) AS "is_few_sampled"' in boot.sql
    assert "is_few_sampled: empty (the bootstrap's intervals" in next(n for n in boot.notes if n.code == "SAMPLED")
    whole = shop_engine("duckdb").compile({**REQUEST, "measures": ["aov"], "sample": 1})
    assert 'FALSE AS "is_few_sampled"' in whole.sql
    assert "is_few_sampled: false (every entity is read" in next(n for n in whole.notes if n.code == "SAMPLED")


def _poisson(rng: random.Random, mean: float) -> int:
    n, p, limit = 0, rng.random(), math.exp(-mean)
    while p > limit:
        n, p = n + 1, p * rng.random()
    return n


def test_the_cells_left_false_hold_the_truth_about_95_percent():
    """200 runs, each of 50 to 1500 customers with 1 + Poisson(1) orders on days of four weeks, amounts lognormal(0, 0.6)
    (skewness about 2.3), half of the customers sampled. By run and week, aov's 95 % intervals: the 538 cells the flag
    leaves false hold the expected amount 95.2 % of the time, the 262 it flags 90.8 %."""
    import duckdb
    rng = random.Random(20261220)
    customers, runs, orders = [], [], []
    for run in range(200):
        for _ in range(rng.randrange(50, 1501)):
            customers.append(len(customers) + 1)
            runs.append(run)
            orders += [(customers[-1], dt.date(2026, 1, 5) + dt.timedelta(days=rng.randrange(28)), rng.lognormvariate(0, 0.6))
                       for _ in range(1 + _poisson(rng, 1))]
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [customers, runs])
    con.execute("CREATE TABLE buys AS SELECT unnest($1) AS customer_id, unnest($2) AS day, unnest($3) AS amount",
                [[o[0] for o in orders], [o[1] for o in orders], [o[2] for o in orders]])
    model = {"name": "runs", "tables": {"people": {"key": "customer_id"}},
             "entity": {"table": "people", "key": "customer_id", "anchor": "first", "anchors": {"first": "first_day"}},
             "facts": {"buys": {"table": "buys", "date": "day", "entity": "customer_id"}},
             "dimensions": {"run": {"table": "people", "expr": "run"}},
             "measures": {"revenue": {"fact": "buys", "agg": "sum", "expr": "amount"}, "orders": {"fact": "buys", "agg": "count"},
                          "aov": {"expr": "revenue / nullif(orders, 0)"}}}
    rows = Engine(build(model), con=con).run({"measures": ["aov"], "by": ["run", "week"], "period": ["2026-01-05", "2026-02-01"], "as_of": "2026-02-28",
                                              "sample": 0.5, "intervals": True}).rows
    truth = math.exp(0.6 ** 2 / 2)
    held = {flag: [r[3] <= truth <= r[4] for r in rows if r[5] is flag and r[3] is not None] for flag in (False, True)}
    left, flagged = sum(held[False]) / len(held[False]), sum(held[True]) / len(held[True])
    assert len(held[False]) > 200 and len(held[True]) > 200
    assert 0.93 <= left <= 0.97 and flagged < left - 0.03, (left, flagged, len(held[False]), len(held[True]))


SAMPLED = "c IN (SELECT customer_id FROM customers WHERE substr(md5(CAST(customer_id AS VARCHAR)), 1, 8) < '80000000')"


def test_a_nested_measure_per_another_dimension_under_a_sample(con):
    """The shapes of step 10 under `sample: 0.5` (sampling.md: left without an interval there until now): the average of
    the days' revenue, an average of the countries' revenue and a sum of the countries' buyers, by month, each sampled
    customer's share of the groups' values its draw, scaled by 1 / f (2), its variance by 1 / f^2; the guests' orders
    are out of the sample. By hand in SQL as test_noise_shapes2.GROUPS, on the sampled customers."""
    from test_noise_shapes2 import MONTHS, Z
    hand = f"""
WITH o AS (SELECT {MONTHS} AS m, o.order_date AS d, o.customer_id AS c, o.amount AS a, k.country AS country
           FROM orders o LEFT JOIN customers k ON k.customer_id = o.customer_id WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
     s AS (SELECT * FROM o WHERE {SAMPLED}),
     days AS (SELECT m, count(*) AS g, 2 * sum(r) / count(*) AS v FROM (SELECT m, d, sum(a) AS r FROM s GROUP BY 1, 2) x GROUP BY 1),
     cs AS (SELECT m, count(*) AS g, 2 * sum(r) / count(*) AS v, 2 * sum(b) AS b FROM (SELECT m, country, sum(a) AS r, count(DISTINCT c) AS b FROM s
                                                                            WHERE country IS NOT NULL GROUP BY 1, 2) x GROUP BY 1),
     u AS (SELECT m, sum(a) AS a FROM s GROUP BY m, c),
     uc AS (SELECT m, sum(a) AS a FROM s WHERE country IS NOT NULL GROUP BY m, c),
     vd AS (SELECT u.m, 4 * sum(u.a * u.a) / (days.g * days.g) AS vd FROM u JOIN days USING (m) GROUP BY u.m, days.g),
     vc AS (SELECT uc.m, 4 * sum(uc.a * uc.a) / (cs.g * cs.g) AS vc, 4 * count(*) AS vb FROM uc JOIN cs USING (m) GROUP BY uc.m, cs.g)
SELECT days.m, days.v, cs.v, cs.b, days.v - {Z} * sqrt(vd.vd), days.v + {Z} * sqrt(vd.vd), cs.v - {Z} * sqrt(vc.vc), cs.v + {Z} * sqrt(vc.vc),
       cs.b - {Z} * sqrt(vc.vb), cs.b + {Z} * sqrt(vc.vb)
FROM days JOIN cs USING (m) JOIN vd USING (m) JOIN vc USING (m) ORDER BY 1"""
    request = {"measures": ["daily_revenue", "country_avg", "country_buyers"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30",
               "intervals": True, "sample": 0.5,
               "define": {"country_avg": {"agg": "avg", "of": "revenue", "per": "country"}, "country_buyers": {"agg": "sum", "of": "buyers", "per": "country"}}}
    c = shop_engine("duckdb").compile(request)
    got, want = con.execute(c.sql).fetchall(), con.execute(hand).fetchall()
    assert len(got) == len(want) == 3
    for g, w in zip(got, want):
        assert g[0] == w[0] and list(g[1:10]) == pytest.approx(list(w[1:]), rel=1e-9)
    assert next(n for n in c.notes if n.code == "NOISE").endswith("daily_revenue, country_avg, country_buyers: with an interval")


def test_a_nested_median_under_a_sample_by_the_bootstrap(con):
    """median_customer under `sample: 0.5` and the bootstrap: the sampled customers' revenues, each counted as often as
    its weight in each replicate (a median is read from the sample as it is, not scaled), the order statistics; by hand
    as test_noise_shapes2's median without a sample, on the sampled customers."""
    from test_noise import order_statistics, weights
    from test_noise_shapes2 import MONTHS
    got = con.execute(shop_engine("duckdb").compile({"measures": ["median_customer"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"],
                                                     "as_of": "2026-04-30", "sample": 0.5, "intervals": {"bootstrap": 50}}).sql).fetchall()
    per: dict = {}
    for m, c, a in con.execute(f"SELECT {MONTHS}, customer_id AS c, sum(amount) FROM orders WHERE customer_id IS NOT NULL AND {SAMPLED.replace('c IN', 'customer_id IN')} "
                               "AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2").fetchall():
        per.setdefault(m, {})[c] = a
    assert [r[0] for r in got] == sorted(per)
    for m, value, lo, hi, *_ in got:
        w = {c: weights(str(c), 50) for c in per[m]}
        med = []
        for r in range(50):
            v = sorted(a for c, a in per[m].items() for _ in range(w[c][r]))
            h = 0.5 * (len(v) - 1)
            med.append(v[math.floor(h)] + (h - math.floor(h)) * (v[min(math.floor(h) + 1, len(v) - 1)] - v[math.floor(h)]))
        assert [lo, hi] == pytest.approx(list(order_statistics(med, 0.95)), rel=1e-9), m
        assert lo < value < hi
