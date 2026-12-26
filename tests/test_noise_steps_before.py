"""`intervals` with `bootstrap` of a calculation whose sums over the rows are computed a step before the formula
(docs/design/noise.md, step 13): payback and survival computed again over each replicate's rows. The references weight
each customer by hand (test_noise.weights) and compute the calculation over each replicate's values in Python."""
from __future__ import annotations

import datetime as dt
import math
import random
from fractions import Fraction

import pytest
from conftest import MODEL, shop_engine
from reference import Evaluator, with_roles
from test_noise import COVERAGE_MODEL, _poisson, order_statistics, weights

from maratus import Engine, build, load
from maratus.features import entity_key

R = 60
PERIOD = {"period": ["2026-01-01", "2026-06-30"], "as_of": "2026-07-30"}


def censored(values: list, level: float) -> tuple:
    """The order statistics of the replicates' values where an empty one (no payback in the rows) is later than every
    value: ranked last among all of them, so a bound that falls on it is empty."""
    v = sorted(values, key=lambda x: (x is None, x))
    k = max(1, math.ceil(len(v) * (1 - Fraction(str(level))) / 2))
    return v[k - 1], v[len(v) - k]


def test_a_payback_per_replicate_by_hand(con, backend):
    """payback(revenue, 150000) by country and month: the first month where the country's running revenue reaches 150
    000. In each replicate the revenue of a (country, month) is its customers' weighted revenue, its running sum along
    the months, the first month at or above the target; a replicate where none reaches it is later than every month. The
    bounds are dates."""
    request = {"measures": ["pb"], "by": ["country", "month"], **PERIOD, "formulas": {"pb": "payback(revenue, 150000)"}, "intervals": {"bootstrap": R}}
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    orders = con.execute("SELECT c.country, CAST(date_trunc('month', o.order_date) AS DATE), o.customer_id, o.amount FROM orders o "
                         "LEFT JOIN customers c USING (customer_id) WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-06-30'").fetchall()
    w = {c: weights(str(c), R) for c in {c for _, _, c, _ in orders}}
    rows = {(k, m) for k, m, _, _ in orders}
    assert {(r[0], r[1]) for r in got} >= rows
    for country, month, value, lo, hi in got:
        months = sorted(m for k, m in rows if k == country)
        paid = []
        for r in range(R):
            run = 0.0
            first = None
            for m in months:
                run += sum(w[c][r] * a for k, mm, c, a in orders if (k, mm) == (country, m))
                if run >= 150000:
                    first = m
                    break
            paid.append(first)
        assert (lo, hi) == censored(paid, 0.95), (country, month)
        assert isinstance(lo, dt.date) or lo is None
    assert any(r[3] is not None and r[3] < r[4] for r in got)        # the bounds differ somewhere


def test_a_payback_has_none_by_the_delta_method(con):
    c = shop_engine("duckdb").compile({"measures": ["pb"], "by": ["country", "month"], **PERIOD, "formulas": {"pb": "payback(revenue, 150000)"},
                                       "intervals": True})
    assert "pb: no interval (its formula holds a calculation whose sums over the rows are computed a step before" in c.notes[-1]


def test_a_survival_curve_per_replicate_by_hand(con, backend):
    """survival(buyers, new_customers) by cohort month and life month: in each replicate a cohort's buyers in a life month
    and its new customers are its customers' weights summed (from the reference evaluator by customer), each step's
    share the cohorts' buyers over their buyers the step before (the new customers before the first), the curve the
    product of the shares up to the step; then the order statistics."""
    request = {"measures": ["km"], "by": ["cohort_month", "life_month"], "cohort": ["2026-01-01", "2026-03-31"], "as_of": "2026-06-30",
               "formulas": {"km": "survival(buyers, new_customers)"}, "intervals": {"bootstrap": R}}
    got = backend.query(shop_engine(backend.name).compile(request).sql)
    model, ent = entity_key(load(MODEL))
    per = Evaluator(with_roles(model), con).answer({**{k: v for k, v in request.items() if k not in ("formulas", "intervals")},
                                                     "measures": ["buyers", "new_customers"], "by": ["cohort_month", "life_month", ent]})
    w = {c: weights(str(c), R) for c in {r[2] for r in per}}
    steps = sorted({r[1] for r in got})
    cohorts = sorted({r[0] for r in got})
    curves = []
    for r in range(R):
        x = {(m, k): sum(w[c][r] * (b or 0) for mm, kk, c, b, _ in per if (mm, kk) == (m, k)) for m in cohorts for k in steps}
        n = {m: sum(w[c][r] * (v or 0) for mm, kk, c, _, v in per if mm == m and kk == steps[0]) for m in cohorts}
        curve, out = 1.0, {}
        for j, k in enumerate(steps):
            before = [n[m] if j == 0 else x[(m, steps[j - 1])] for m in cohorts]
            curve *= sum(x[(m, k)] for m in cohorts) / sum(before)
            out[k] = curve
        curves.append(out)
    assert len(got) == len(cohorts) * len(steps) >= 4
    for m, k, value, lo, hi in got:
        assert (lo, hi) == pytest.approx(order_statistics([c[k] for c in curves], 0.95), rel=1e-9), (m, k)
        assert lo <= value <= hi
    assert any(lo < hi for _, _, _, lo, hi in got)


def test_about_95_percent_of_the_survival_curves_hold_the_truth():
    """400 runs, each a Poisson(100) number of customers in January and as many in February, each buying on its first
    day and, with probability 0.6, again in its second month of life: the curve at the second step is 0.6. By run,
    cohort month and life month, 100 replicates: about 95 % of the 400 intervals at the second step hold it."""
    import duckdb
    rng = random.Random(20261219)
    customers, runs, firsts, orders = [], [], [], []
    for run in range(400):
        for first, again in (("2026-01-05", "2026-02-12"), ("2026-02-05", "2026-03-14")):
            for _ in range(_poisson(rng, 100)):
                c = len(customers) + 1
                customers.append(c)
                runs.append(run)
                firsts.append(first)
                orders += [(c, first), *([(c, again)] if rng.random() < 0.6 else [])]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, CAST(unnest($3) AS DATE) AS first_day",
                [customers, runs, firsts])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, 1.0 AS amount, CAST(unnest($2) AS DATE) AS day",
                [[c for c, _ in orders], [d for _, d in orders]])
    model = {**COVERAGE_MODEL, "facts": {**COVERAGE_MODEL["facts"], "customers": {"table": "customers", "date": "first_day", "entity": "customer_id"}},
             "measures": {**COVERAGE_MODEL["measures"], "new_customers": {"fact": "customers", "agg": "count"}}}
    rows = Engine(build(model), con=con).run({"measures": ["km"], "by": ["run", "cohort_month", "life_month"], "cohort": ["2026-01-01", "2026-02-28"],
                                              "as_of": "2026-06-30", "formulas": {"km": "survival(buyers, new_customers)"},
                                              "intervals": {"bootstrap": 100}}).rows
    second = {r[0]: r for r in rows if r[2] == 1}
    assert len(second) == 400
    held = sum(1 for r in second.values() if r[4] <= 0.6 <= r[5]) / 400
    assert 0.92 <= held <= 0.98
