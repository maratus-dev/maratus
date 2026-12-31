"""`intervals` of a measure broken down by fewer keys than the row (`@total`, `@total(d)`), by the delta method and the
Poisson bootstrap (docs/design/noise.md, step 6). The references sum each customer's totals in the row's cell and in
the larger cell of the measure by hand, and write each variance in its textbook form: a share's sum over every customer
of its residual (a - S A_e)^2 over the whole's square, the customers outside the row counted with a = 0."""
from __future__ import annotations

import math
import random

import pytest
from conftest import MODEL, shop_engine
from test_noise import COVERAGE_MODEL, _poisson, _quantile, order_statistics, weights

from maratus import Engine, build

Z = 1.959963984540054
SPAN = "order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'"
PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}


def test_a_share_of_all_counts_every_customer_of_the_whole(check):
    """revenue / revenue@total by month: per customer its month's revenue a and its quarter's A_e; the share S = A_m / A
    has the variance sum over every customer of (a - S A_e)^2 / A^2 (a customer who bought only in another month counts
    with a = 0); revenue@total's own is the sum of A_e^2 over every customer, the same in each row."""
    check({"measures": ["revenue@total", "share"], "by": ["month"], **PERIOD, "formulas": {"share": "revenue / revenue@total"}, "intervals": True},
          f"""WITH o AS (SELECT CAST(date_trunc('month', order_date) AS DATE) AS m, customer_id, amount FROM orders WHERE {SPAN}),
                   w AS (SELECT customer_id, sum(amount) AS whole FROM o GROUP BY 1),
                   ms AS (SELECT DISTINCT m FROM o),
                   e AS (SELECT ms.m, w.customer_id, w.whole, coalesce((SELECT sum(amount) FROM o WHERE o.m = ms.m AND o.customer_id = w.customer_id), 0) AS a
                         FROM ms CROSS JOIN w),
                   t AS (SELECT sum(whole) AS whole, sum(whole * whole) AS vw FROM w),
                   s AS (SELECT e.m, sum(e.a) / t.whole AS share, t.whole, t.vw FROM e CROSS JOIN t GROUP BY e.m, t.whole, t.vw)
              SELECT s.m, s.whole, s.share, s.whole - {Z} * sqrt(s.vw), s.whole + {Z} * sqrt(s.vw),
                     s.share - {Z} * sqrt(sum((e.a - s.share * e.whole) ^ 2)) / s.whole, s.share + {Z} * sqrt(sum((e.a - s.share * e.whole) ^ 2)) / s.whole
              FROM s JOIN e ON e.m = s.m GROUP BY s.m, s.whole, s.share, s.vw ORDER BY 1""", notes=1)


def test_a_share_within_the_month_counts_the_customers_of_the_month(check):
    """aov of a country against aov of its month (aov@total(country)) by month and country: two averages over two cells,
    the country's orders inside the month's. The ratio's variance by hand: each customer's influence on aov_c is
    (a - R_c n) / N_c in its country, on aov_m (a - R_m n) / N_m, the ratio's slope along each; summed over the month's
    customers."""
    check({"measures": ["aov", "aov@total(country)", "r"], "by": ["month", "country"], **PERIOD, "formulas": {"r": "aov / aov@total(country)"},
           "intervals": True},
          f"""WITH o AS (SELECT CAST(date_trunc('month', o.order_date) AS DATE) AS m, c.country, o.customer_id, o.amount
                         FROM orders o LEFT JOIN customers c USING (customer_id) WHERE o.{SPAN}),
                   e AS (SELECT m, country, customer_id, sum(amount) AS a, count(*) AS n FROM o GROUP BY 1, 2, 3),
                   mc AS (SELECT m, country, sum(a) / sum(n) AS rc, sum(n) AS nc FROM e GROUP BY 1, 2),
                   mm AS (SELECT m, sum(a) / sum(n) AS rm, sum(n) AS nm FROM e GROUP BY 1),
                   x AS (SELECT mc.m, mc.country, mc.rc, mc.nc, mm.rm, mm.nm, e.a, e.n, e.country IS NOT DISTINCT FROM mc.country AS mine
                         FROM mc JOIN mm USING (m) JOIN e ON e.m = mc.m),
                   v AS (SELECT m, country, rc, rm, rc / rm AS r, sum(CASE WHEN mine THEN ((a - rc * n) / nc) ^ 2 ELSE 0 END) AS vc,
                                sum(((a - rm * n) / nm) ^ 2) AS vm,
                                sum((CASE WHEN mine THEN (a - rc * n) / nc ELSE 0 END / rm - rc / (rm * rm) * (a - rm * n) / nm) ^ 2) AS vr
                         FROM x GROUP BY 1, 2, 3, 4, 5)
              SELECT m, country, rc, rm, r, rc - {Z} * sqrt(vc), rc + {Z} * sqrt(vc), rm - {Z} * sqrt(vm), rm + {Z} * sqrt(vm),
                     r - {Z} * sqrt(vr), r + {Z} * sqrt(vr) FROM v ORDER BY 1, 2 NULLS LAST""", notes=1)


def test_the_bootstrap_of_a_share_of_all_and_a_median_of_all_by_hand(con, backend):
    """100 replicates: a customer's weight is the same in its month and in the whole (one hash), so each replicate's
    share is its month's weighted revenue over its quarter's; the median of every order of the quarter repeated by its
    customer's weight. Computed here in Python; every database must pick the same replicates."""
    request = {"measures": ["share", "median_order@total"], "by": ["month"], **PERIOD, "formulas": {"share": "revenue / revenue@total"},
               "intervals": {"bootstrap": 100}}
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    rows = con.execute(f"SELECT CAST(date_trunc('month', order_date) AS DATE), customer_id, amount FROM orders WHERE {SPAN}").fetchall()
    w = {c: weights(str(c), 100) for c in {c for _, c, _ in rows}}
    whole = [sum(w[c][r] * a for _, c, a in rows) for r in range(100)]
    median = [_quantile([a for _, c, a in rows for _ in range(w[c][r])], 0.5) for r in range(100)]
    assert [r[0] for r in got] == sorted({m for m, _, _ in rows})
    for row in got:
        month = [sum(w[c][r] * a for m, c, a in rows if m == row[0]) for r in range(100)]
        want = [*order_statistics([x / y for x, y in zip(month, whole)], 0.95), *order_statistics(median, 0.95)]
        assert list(row[3:]) == pytest.approx(want, rel=1e-9), row[0]


def test_no_interval_said_for_fewer_keys_any_more(con):
    """The note lists a measure @total with an interval; what is still without one keeps its reason."""
    r = Engine.from_file(MODEL, con=con).run({"measures": ["revenue@total", "median_order@last(2, month)"], "by": ["month"], **PERIOD, "intervals": True})
    assert next(n for n in r.notes if n.code == "NOISE").endswith("revenue@total: with an interval; median_order@last(2, month): no interval (a window over dates of a quantile or a standard deviation)")


def test_a_difference_of_a_share_of_all_pairs_each_customer_in_the_row_and_in_the_whole(con):
    """A difference of revenue / revenue@total by month, all customers against those of DE: each side's influence of a customer
    is (a - S A_e) / A (its month's revenue a, its quarter's A_e), the end's 0 outside DE; the whole difference's
    variance the sum of the customers' (end less start) squared. The start and the end carry their requests' own."""
    start = {"measures": ["share"], "by": ["month"], **PERIOD, "formulas": {"share": "revenue / revenue@total"}, "intervals": True}
    end = {**start, "filters": {"country": ["DE"]}}
    del end["intervals"]
    engine = Engine.from_file(MODEL, con=con)
    rows = engine.difference(start, end).rows
    orders = con.execute(f"SELECT CAST(date_trunc('month', o.order_date) AS DATE), o.customer_id, c.country, o.amount "
                         f"FROM orders o LEFT JOIN customers c USING (customer_id) WHERE o.{SPAN}").fetchall()

    def influence(month, keep):
        mine = [(m, c, a) for m, c, country, a in orders if keep(country)]
        whole = sum(a for _, _, a in mine)
        share = sum(a for m, _, a in mine if m == month) / whole
        units = {c for _, c, _ in mine}
        return share, {c: (sum(a for m, u, a in mine if u == c and m == month) - share * sum(a for _, u, a in mine if u == c)) / whole for c in units}

    for month in sorted({m for m, _, _, _ in orders}):
        (s0, i0), (s1, i1) = influence(month, lambda _: True), influence(month, lambda c: c == "DE")
        half = Z * math.sqrt(sum((i1.get(c, 0) - i0.get(c, 0)) ** 2 for c in {*i0, *i1}))
        mine = {r[1]: r[3:6] for r in rows if r[0] == month}
        assert list(mine[0]) == pytest.approx([s0, s0 - Z * math.sqrt(sum(x * x for x in i0.values())), s0 + Z * math.sqrt(sum(x * x for x in i0.values()))])
        assert list(mine[2]) == pytest.approx([s1, s1 - Z * math.sqrt(sum(x * x for x in i1.values())), s1 + Z * math.sqrt(sum(x * x for x in i1.values()))])
        assert list(mine[3]) == pytest.approx([s1 - s0, s1 - s0 - half, s1 - s0 + half])


def _halves():
    """400 runs, each a Poisson(200) number of customers, a customer in half 1 with probability 0.3, with 1 + Poisson(1)
    orders of Exp(mean 50) amounts: the expected share of half 1 in a run's revenue is 0.3."""
    import duckdb
    rng = random.Random(20261216)
    customers, runs, halves, orders = [], [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            c = len(customers) + 1
            customers.append(c)
            runs.append(run)
            halves.append(int(rng.random() < 0.3))
            for _ in range(1 + _poisson(rng, 1)):
                orders.append((c, rng.expovariate(1 / 50)))
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, unnest($3) AS half, DATE '2026-01-01' AS first_day",
                [customers, runs, halves])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, DATE '2026-01-05' AS day",
                [[c for c, _ in orders], [a for _, a in orders]])
    return con


@pytest.mark.parametrize("intervals", [True, {"bootstrap": 100}])
def test_about_95_percent_of_the_shares_of_all_hold_the_truth(intervals):
    """The simulation above, by run and half: the share of half 1 in its run's revenue, revenue / revenue@total(half).
    About 95 % of its 400 intervals hold 0.3, by the delta method and by the bootstrap; without the covariance of the
    half and its run (both totals' variances added) the intervals would hold it nearly always."""
    model = {**COVERAGE_MODEL, "dimensions": {**COVERAGE_MODEL["dimensions"], "half": {"table": "customers", "expr": "half"}}}
    rows = Engine(build(model), con=_halves()).run({"measures": ["revenue", "revenue@total(half)", "share"], "by": ["run", "half"], "as_of": "2026-01-31",
                                                     "formulas": {"share": "revenue / revenue@total(half)"}, "intervals": intervals}).rows
    ones = [r for r in rows if r[1] == 1]
    assert len(ones) == 400
    assert 0.92 <= sum(1 for r in ones if r[9] <= 0.3 <= r[10]) / 400 <= 0.98
    if intervals is True:     # the same with each total's own variance only (no covariance): much wider
        wide = [math.hypot((r[6] - r[5]) / 2 / r[3], (r[8] - r[7]) / 2 * r[2] / r[3] ** 2) for r in ones]
        assert sum(r[10] - r[9] for r in ones) < 0.9 * sum(2 * h for h in wide)
