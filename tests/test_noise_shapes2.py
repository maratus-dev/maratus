"""`intervals` of the shapes that came after step 7 (docs/design/noise.md, step 10): a window with outliers left out or
capped, a window of a state, a nested measure per another dimension (a sum or an average of the groups' totals), a
quantile of the entities' values under the bootstrap. The references sum each customer's own totals by hand or take
them from the reference evaluator by customer, and write each variance in its textbook form."""
from __future__ import annotations

import math
import random

import pytest
from conftest import MODEL, shop_engine
from test_noise import COVERAGE_MODEL, _poisson, order_statistics, weights
from test_noise_shapes import PERIOD, _by_customer
from thresholds_ref import Threshold

from maratus import Engine, build

Z = 1.959963984540054
MONTHS = "CAST(date_trunc('month', order_date) AS DATE)"


def _window_units(con, months: list) -> dict:
    """Each month's units over its window of two months (the month and the one before): a customer's revenue and orders
    there, a guest's order (no customer) a unit of its own."""
    out: dict = {}
    for m in months:
        rows = con.execute("SELECT coalesce(CAST(customer_id AS VARCHAR), '~' || CAST(order_id AS VARCHAR)), sum(amount), count(*) FROM orders "
                           "WHERE order_date >= CAST(? AS DATE) - INTERVAL 1 MONTH AND order_date < CAST(? AS DATE) + INTERVAL 1 MONTH GROUP BY 1", [m, m]).fetchall()
        out[m] = {k: (a, n) for k, a, n in rows}
    return out


def test_a_trimmed_window_counts_the_customers_it_keeps(con, backend):
    """revenue@last(2, month)@no_whales by month: the whales of each row's window (its customers above the 0.99 quantile
    of their revenue there) are left out, every other customer is one draw with its total over the window, a guest's
    order (not ranked) one of its own; since 20 Dec 2026 each customer also pulls the window's threshold (step 15:
    Q (p - 1{s <= Q}), thresholds_ref.py), so the interval is wider than the kept customers' alone. Without its own
    reading the trimmed window had none."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["revenue@last(2, month)@no_whales", "revenue@last(2, month)"], "by": ["month"],
                                                            "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True}).sql)
    units = _window_units(con, [r[0] for r in got])
    trimmed = 0
    for m, kept, whole, lo, hi, *_ in got:
        mine = units[m]
        customers = {k: a for k, (a, _) in mine.items() if not k.startswith("~")}
        th = Threshold([(k, round(a, 6), True) for k, a in customers.items()], "trim", top=0.99)
        x = {k: a for k, a in customers.items() if th.kept(k)}
        trimmed += len(customers) - len(x)
        corr = th.corrections(x)
        guests = [a for key, (a, _) in mine.items() if key.startswith("~")]
        v = sum((x.get(k, 0.0) + corr[k]) ** 2 for k in customers) + sum(a * a for a in guests)
        assert kept == pytest.approx(sum(x.values()) + sum(guests), rel=1e-9), m
        assert v > sum(a * a for a in [*x.values(), *guests]), m
        assert [lo, hi] == pytest.approx([kept - Z * math.sqrt(v), kept + Z * math.sqrt(v)], rel=1e-9), m
    assert trimmed > 0


def test_a_capped_count_counts_each_customers_capped_rows(con, backend):
    """orders@orders_capped by month, and over a window of two months: a customer above the threshold T (the 0.9
    quantile of the customers' orders) has its rows scaled to sum to T, so its draw is min(n, T), not n (before 15 Dec
    2026 the interval counted its rows, n: the capped count's interval was the plain count's); since 20 Dec 2026 each
    customer also pulls T (step 15: the capped customers' number times the spacing of the counts at T, times
    p - 1{n <= T}). A guest's order is not capped, a unit of its own (1)."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["orders@orders_capped", "orders@last(2, month)@orders_capped"], "by": ["month"],
                                                            "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30", "intervals": True}).sql)
    windows = _window_units(con, [r[0] for r in got])

    def interval(counts: dict, guests: float) -> tuple[float, float]:
        th = Threshold([(k, float(n), True) for k, n in counts.items()], "cap", top=0.9)
        assert th.qh is not None
        x = {k: (th.qh if n > th.qh else float(n)) for k, n in counts.items()}
        corr = th.corrections(x)
        return sum(x.values()) + guests, sum((x[k] + corr[k]) ** 2 for k in counts) + guests

    for m, capped, windowed, lo, hi, wlo, whi in got:
        rows = con.execute(f"SELECT customer_id, count(*) FROM orders WHERE {MONTHS} = ? GROUP BY 1", [m]).fetchall()
        value, v = interval({c: n for c, n in rows if c is not None}, sum(n for c, n in rows if c is None))
        assert capped == pytest.approx(value, rel=1e-9), m
        assert [lo, hi] == pytest.approx([capped - Z * math.sqrt(v), capped + Z * math.sqrt(v)], rel=1e-6), m
        mine = windows[m]
        value, v = interval({k: n for k, (_, n) in mine.items() if not k.startswith("~")}, sum(n for k, (_, n) in mine.items() if k.startswith("~")))
        assert windowed == pytest.approx(value, rel=1e-9), m
        assert [wlo, whi] == pytest.approx([windowed - Z * math.sqrt(v), windowed + Z * math.sqrt(v)], rel=1e-6), m


def test_a_window_of_a_state_counts_what_each_customer_holds_in_it(con):
    """subscription_days@last(2, month) (the days a customer's subscriptions hold in the two months) and
    subscribed@last(2, month) (1 for a customer with one on any day of them), by month: each customer's own value from
    the reference evaluator by customer, the variance the sum of their squares. From February: January's window reaches
    into December, before every customer's first day, which the evaluator by customer does not read."""
    measures = ["subscription_days@last(2, month)", "subscribed@last(2, month)"]
    got = Engine.from_file(MODEL, con=con).run({"measures": measures, "by": ["month"], **PERIOD, "intervals": True})
    assert "no interval" not in str(got.notes)
    per = _by_customer(con, measures, ["month"])
    for row in got.rows[1:]:
        want = []
        for j in range(len(measures)):
            half = Z * math.sqrt(sum((r[2 + j] or 0) ** 2 for r in per if r[0] == row[0]))
            want += [row[1 + j] - half, row[1 + j] + half]
        assert list(row[3:]) == pytest.approx(want, rel=1e-9), row[0]


# a month's groups (its days with orders; its customers' countries) and each customer's share of their values: its
# revenue in the month over the number of groups for an average, its being a buyer (1) for a sum of the groups' buyers.
# The guests' orders of a day are one unit of an inner statement's groups (it adds them up per day), each order one of
# the base measure's own groups; a guest has no country.
GROUPS = f"""
WITH o AS (SELECT {MONTHS} AS m, o.order_date AS d, o.customer_id AS c, o.order_id AS id, o.amount AS a, k.country AS country
           FROM orders o LEFT JOIN customers k ON k.customer_id = o.customer_id WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'),
     days AS (SELECT m, count(*) AS g, sum(r) / count(*) AS v FROM (SELECT m, d, sum(a) AS r FROM o GROUP BY 1, 2) x GROUP BY 1),
     cs AS (SELECT m, count(*) AS g, sum(r) / count(*) AS v, sum(b) AS b FROM (SELECT m, country, sum(a) AS r, count(DISTINCT c) AS b FROM o
                                                                        WHERE country IS NOT NULL GROUP BY 1, 2) x GROUP BY 1),
     u AS (SELECT m, sum(a) AS a FROM o WHERE c IS NOT NULL GROUP BY m, c UNION ALL SELECT m, sum(a) FROM o WHERE c IS NULL GROUP BY m, d),
     uc AS (SELECT m, sum(a) AS a FROM o WHERE country IS NOT NULL GROUP BY m, c),
     vd AS (SELECT u.m, sum(u.a * u.a) / (days.g * days.g) AS vd FROM u JOIN days USING (m) GROUP BY u.m, days.g),
     vc AS (SELECT uc.m, sum(uc.a * uc.a) / (cs.g * cs.g) AS vc, count(*) AS vb FROM uc JOIN cs USING (m) GROUP BY uc.m, cs.g)
SELECT days.m, days.v, cs.v, cs.b, days.v - {Z} * sqrt(vd.vd), days.v + {Z} * sqrt(vd.vd), cs.v - {Z} * sqrt(vc.vc), cs.v + {Z} * sqrt(vc.vc),
       cs.b - {Z} * sqrt(vc.vb), cs.b + {Z} * sqrt(vc.vb)
FROM days JOIN cs USING (m) JOIN vd USING (m) JOIN vc USING (m) ORDER BY 1"""


def test_a_nested_measure_per_another_dimension_counts_each_customers_share_of_its_groups(check):
    """daily_revenue (the average of the days' revenue, an inner statement per day), an average of the countries'
    revenue and a sum of the countries' buyers (over the rows of the base measure), by month: each customer is one draw
    whose share is its revenue in the month over the number of groups (the slope of an average along each group's
    value), or 1 for a buyer in the sum. A customer of several days counts once, with all of them: the days are not
    draws."""
    check({"measures": ["daily_revenue", "country_avg", "country_buyers"], "by": ["month"], **PERIOD, "intervals": True,
           "define": {"country_avg": {"agg": "avg", "of": "revenue", "per": "country"}, "country_buyers": {"agg": "sum", "of": "buyers", "per": "country"}}},
          GROUPS, notes=2)


def test_what_is_still_without_one_says_why_after_step_10(con):
    """The minimum of the countries' revenue and a nested median by the delta method keep a note with the reason, the
    bootstrap named where it gives one (not for the minimum); an average of a formula per day has an interval since step 19."""
    c = Engine.from_file(MODEL, con=con).compile({"measures": ["weakest_country", "median_customer", "daily_aov"], "by": ["month"], **PERIOD, "intervals": True,
                                                  "define": {"daily_aov": {"agg": "avg", "of": "aov", "per": "day"}}})
    noise = next(n for n in c.notes if n.code == "NOISE")
    assert "; daily_aov: with an interval; " in noise
    assert noise.endswith("weakest_country: no interval (a nested measure per country: the bootstrap is not consistent for the min of groups "
                          "whose values are close, and the data do not tell which are); "
                          "median_customer: no interval (a nested measure: the median of the entities' values; the bootstrap gives one: "
                          "`intervals: {bootstrap: 200}`)")


def test_the_bootstrap_of_a_median_of_the_customers_values(con, backend):
    """median_customer (the median of the customers' revenue in the month) under the bootstrap: in each replicate each
    customer's revenue counts as often as its weight, the median of those repeated values (PERCENTILE_CONT), then the
    order statistics; by hand in Python."""
    got = backend.query(shop_engine(backend.name).compile({"measures": ["median_customer"], "by": ["month"], **PERIOD, "intervals": {"bootstrap": 50}}).sql)
    per: dict = {}
    for m, c, a in con.execute(f"SELECT {MONTHS}, customer_id, sum(amount) FROM orders WHERE customer_id IS NOT NULL "
                               "AND order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2").fetchall():
        per.setdefault(m, {})[c] = a
    assert [r[0] for r in got] == sorted(per)
    for m, value, lo, hi in got:
        w = {c: weights(str(c), 50) for c in per[m]}
        med = []
        for r in range(50):
            v = sorted(a for c, a in per[m].items() for _ in range(w[c][r]))
            h = 0.5 * (len(v) - 1)
            med.append(v[math.floor(h)] + (h - math.floor(h)) * (v[min(math.floor(h) + 1, len(v) - 1)] - v[math.floor(h)]))
        assert [lo, hi] == pytest.approx(list(order_statistics(med, 0.95)), rel=1e-9), m
        assert lo < value < hi


def _runs():
    """400 runs, each a Poisson(200) number of customers, each with 1 + Poisson(1) orders of Exp(mean 50) amounts on days
    drawn evenly from 1 to 10 January, and a country drawn from three."""
    import duckdb
    rng = random.Random(20261218)
    customers, runs, countries, rows = [], [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            c = len(customers) + 1
            customers.append(c)
            runs.append(run)
            countries.append(rng.choice("ABC"))
            rows += [(c, f"2026-01-{1 + rng.randrange(10):02d}", rng.expovariate(1 / 50)) for _ in range(1 + _poisson(rng, 1))]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, unnest($3) AS country, DATE '2026-01-01' AS first_day",
                [customers, runs, countries])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, CAST(unnest($2) AS DATE) AS day, unnest($3) AS amount",
                [[r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows]])
    return con


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_about_95_percent_of_the_averages_per_day_and_per_country_hold_the_truth(intervals):
    """By run: the average revenue of a day (ten days; expected 200 * 2 * 50 / 10 = 2000) and of a country (three:
    20 000 / 3). A customer's orders fall on several days, so the days' revenues are not independent draws; each
    customer is. About 95 % of the 400 intervals hold each."""
    model = {**COVERAGE_MODEL,
             "dimensions": {**COVERAGE_MODEL["dimensions"], "country": {"table": "customers", "expr": "country"}},
             "measures": {**COVERAGE_MODEL["measures"], "daily": {"agg": "avg", "of": "revenue", "per": "day"},
                          "by_country": {"agg": "avg", "of": "revenue", "per": "country"}}}
    rows = Engine(build(model), con=_runs()).run({"measures": ["daily", "by_country"], "by": ["run"], "as_of": "2026-01-31", "intervals": intervals}).rows
    assert len(rows) == 400
    for value, lo, hi in ((2000.0, 3, 4), (20000 / 3, 5, 6)):
        assert 0.92 <= sum(1 for r in rows if r[lo] <= value <= r[hi]) / 400 <= 0.98, value
