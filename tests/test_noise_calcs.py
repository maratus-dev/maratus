"""`intervals` with `bootstrap` of a calculation over the answer's rows (docs/design/noise.md, step 8): running, rank,
previous computed again over each replicate's rows. The references weight each customer by hand (test_noise.weights)
and compute the calculation over each replicate's values in Python."""
from __future__ import annotations

import datetime as dt
import random

import pytest
from conftest import shop_engine
from test_noise import COVERAGE_MODEL, _poisson, order_statistics, weights

from maratus import Engine, build

R = 60
PERIOD = {"period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"}


def test_running_rank_and_previous_per_replicate_by_hand(con, backend):
    """By month and country: running(revenue) along the months of a country, rank(revenue) among the countries of a
    month (1 the largest), revenue - previous(revenue); each over the replicate's revenues, a customer's weight the same
    in every row."""
    request = {"measures": ["cum", "rk", "pv"], "by": ["month", "country"], **PERIOD,
               "formulas": {"cum": "running(revenue)", "rk": "rank(revenue)", "pv": "revenue - previous(revenue)"}, "intervals": {"bootstrap": R}}
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    orders = con.execute("SELECT CAST(date_trunc('month', o.order_date) AS DATE), c.country, o.customer_id, o.amount FROM orders o "
                         "LEFT JOIN customers c USING (customer_id) WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'").fetchall()
    w = {c: weights(str(c), R) for c in {c for _, _, c, _ in orders}}
    cells = sorted({(m, k) for m, k, _, _ in orders}, key=lambda x: (x[0], x[1] is None, x[1] or ""))
    rev = {cell: [sum(w[c][r] * a for m, k, c, a in orders if (m, k) == cell) for r in range(R)] for cell in cells}
    months = sorted({m for m, _ in cells})
    want = {}
    for m, k in cells:
        mine = [x for x in months if x <= m and (x, k) in rev]
        before = [x for x in months if x < m and (x, k) in rev]
        cum = [sum(rev[(x, k)][r] for x in mine) for r in range(R)]
        rk = [1 + sum(1 for (x, y), v in rev.items() if x == m and v[r] > rev[(m, k)][r]) for r in range(R)]
        pv = [rev[(m, k)][r] - rev[(before[-1], k)][r] for r in range(R)] if before else None
        want[(m, k)] = [*order_statistics(cum, 0.95), *order_statistics(rk, 0.95), *(order_statistics(pv, 0.95) if pv else (None, None))]
    assert [tuple(r[:2]) for r in got] == cells
    for row in got:
        mine = want[tuple(row[:2])]
        assert [x is None for x in row[5:]] == [x is None for x in mine], row[:2]       # a first month has no previous
        assert [x for x in row[5:] if x is not None] == pytest.approx([x for x in mine if x is not None], rel=1e-9), row[:2]


def test_shrunk_has_its_posteriors_interval_by_either_method(con):
    """shrunk's interval is a posterior's, not a sampling one: the same columns under the bootstrap as by the delta method,
    the measure beside it by the method asked."""
    def rows(intervals: object) -> tuple[list[tuple], str]:
        c = shop_engine("duckdb").compile({"measures": ["sh", "orders"], "by": ["month", "country"], **PERIOD, "intervals": intervals,
                                           "formulas": {"sh": "shrunk(orders@refunded, orders)"}})
        return con.execute(c.sql).fetchall(), c.notes[-1]
    (delta, _), (boot, note) = rows(True), rows({"bootstrap": 20})
    assert len(delta) == len(boot) == 12 and all(r[4] < r[2] < r[5] for r in boot)
    for a, b in zip(boot, delta):
        assert a[:2] == b[:2] and list(a[2:6]) == pytest.approx(list(b[2:6]), rel=1e-9)
    assert [r[6:] for r in boot] != [r[6:] for r in delta]
    assert note.endswith("sh: the credible interval of the shrunk rate, its quantiles (the prior fitted to the rows beside it, its own error counted)")


def test_the_delta_method_takes_no_sums_computed_a_step_before_for_constants(con):
    """A formula of a measure and a score or a payback: the score's and the payback's sums over the rows are noise too,
    not constants; no interval by the delta method (before 15 Dec 2026 it had one without their noise)."""
    c = shop_engine("duckdb").compile({"measures": ["a", "b"], "by": ["month", "country"], **PERIOD, "intervals": True,
                                       "formulas": {"a": "orders * zscore(revenue, 2)", "b": "orders + payback(revenue, 1000)"}})
    why = "no interval (its formula holds a calculation whose sums over the rows are computed a step before (payback, shrunk, a score, a forecast, survival))"
    assert c.notes[-1].endswith(f"b: {why}")
    assert "a: no interval (a score, its flag or band, or a backtest's error measures how far values are from what was expected" in c.notes[-1]

def test_about_95_percent_of_the_running_totals_hold_the_truth():
    """400 runs, each a Poisson(200) number of customers with 1 + Poisson(1) orders of Exp(mean 50) amounts on days drawn
    evenly from 1 January to 31 March. By run and month, running(revenue) in February: expected 20000 * 59 / 90. About
    95 % of the 400 intervals hold it."""
    import duckdb
    rng = random.Random(20261218)
    customers, runs, orders = [], [], []
    for run in range(400):
        for _ in range(_poisson(rng, 200)):
            customers.append(len(customers) + 1)
            runs.append(run)
            orders += [(customers[-1], dt.date(2026, 1, 1) + dt.timedelta(days=rng.randrange(90)), rng.expovariate(1 / 50)) for _ in range(1 + _poisson(rng, 1))]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [customers, runs])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS day, unnest($3) AS amount",
                [[o[0] for o in orders], [o[1] for o in orders], [o[2] for o in orders]])
    rows = Engine(build(COVERAGE_MODEL), con=con).run({"measures": ["cum"], "by": ["run", "month"], "as_of": "2026-03-31", "formulas": {"cum": "running(revenue)"},
                                              "intervals": {"bootstrap": 100}}).rows
    february = [r for r in rows if r[1] == dt.date(2026, 2, 1)]
    assert len(february) == 400
    assert 0.92 <= sum(1 for r in february if r[3] <= 20000 * 59 / 90 <= r[4]) / 400 <= 0.98
