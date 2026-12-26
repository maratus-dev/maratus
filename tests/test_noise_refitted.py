"""`intervals` with `bootstrap` of a forecast, a projection and a survival curve over running values (docs/design/noise.md,
step 21): fitted again to each replicate's rows. A replicate is a shop where each customer is there as many times as its
weight (test_noise.weights): so each one is built, every customer copied with its orders that many times under keys of its
own, and asked for the plain number; the interval's ends are the order statistics of those answers."""
from __future__ import annotations

import math
import random

import duckdb
import pytest
from conftest import DATA, shop_engine
from test_noise import COVERAGE_MODEL, _poisson, order_statistics, weights

from maratus import Engine, build

R = 20
WEEKS = {"by": ["week"], "period": ["2026-01-05", "2026-04-12"], "as_of": "2026-04-12"}
COHORTS = {"by": ["cohort_month", "life_month"], "as_of": "2026-04-30"}


@pytest.fixture(scope="module")
def resampled() -> list[duckdb.DuckDBPyConnection]:
    """The shop of each replicate: a customer of weight w is w customers, each with a copy of its orders."""
    shops = []
    for r in range(R):
        con = duckdb.connect()
        con.execute(DATA)
        ids = [c for (c,) in con.execute("SELECT customer_id FROM customers").fetchall()]
        con.execute("CREATE TABLE copies AS SELECT customer_id, unnest(range(w)) AS copy FROM (SELECT unnest($1) AS customer_id, unnest($2) AS w)",
                    [ids, [weights(str(c), R)[r] for c in ids]])
        for table in ("customers", "orders"):
            con.execute(f"CREATE OR REPLACE TABLE {table} AS SELECT t.* REPLACE (t.customer_id * 1000 + copy AS customer_id) FROM {table} t JOIN copies USING (customer_id)")
        shops.append(con)
    return shops


@pytest.mark.parametrize("formula, asked", [
    ("forecast(revenue, 3, linear)", WEEKS), ("forecast(revenue, 2, holt, 0.5, 0.3)", {**WEEKS, "by": ["country", "week"]}),
    ("forecast(revenue, 3, smooth, auto)", WEEKS), ("forecast(revenue, 3, auto)", WEEKS), ("forecast(revenue / orders, 3, moving, 4) * 100", WEEKS),
    ("expected(revenue, 4)", WEEKS), ("revenue - expected(revenue / 2, 5, mad)", {**WEEKS, "by": ["country", "week"]}), ("projected(revenue)", COHORTS), ("projected(running(revenue) / new_customers)", COHORTS), ("survival(running(orders) / 10, new_customers)", COHORTS)])
def test_each_replicate_is_fitted_again(backend, resampled, formula, asked):
    """The line of the replicate's own weeks, its own smoothing factor and method chosen, its own development factors, the
    curve over its own running values: the plain answer of the replicate's shop, in the same rows."""
    request = {"measures": ["f"], **asked, "formulas": {"f": formula}, "min_group": False}
    n = len(asked["by"])
    got = backend.query(shop_engine(backend.name).compile({**request, "intervals": {"bootstrap": R}}).sql)
    plain: dict = {}
    for con in resampled:
        for row in con.execute(shop_engine("duckdb").compile(request).sql).fetchall():
            plain.setdefault(row[:n], []).append(row[n])
    held = 0
    for row in got:
        values = [float(v) for v in plain.get(row[:n], []) if v is not None]
        if row[n] is None or not values:
            continue
        assert [float(x) for x in row[n + 1:n + 3]] == pytest.approx(order_statistics(values, 0.95), rel=1e-7), row[:n]
        held += row[n + 1] < row[n + 2]
    assert held >= 5


def test_what_is_said_of_a_forecast_and_of_a_score(con):
    """NOISE says that a forecast's interval is that of its fit, not of the value to come; a score and a backtest have none, with
    the reason; the delta method names the bootstrap."""
    engine = shop_engine("duckdb")

    def noise(formulas: dict[str, str], intervals: object) -> str:
        c = engine.compile({"measures": list(formulas), **WEEKS, "formulas": formulas, "intervals": intervals, "min_group": False})
        return next(n for n in c.notes if n.code == "NOISE")
    boot = noise({"f": "forecast(revenue, 3, linear)", "z": "zscore(revenue, 4)", "b": "backtest_mae(revenue, 2, linear)"}, {"bootstrap": R})
    assert "f: fitted again in each replicate: the interval of the fit, as another draw of the entities would move it, not of the value to come" in boot
    assert "z: no interval (a score, its flag or band, or a backtest's error measures how far values are from what was expected" in boot
    assert "b: no interval (a score, its flag or band, or a backtest's error" in boot
    assert "f: no interval (a forecast, a projection, a survival curve or an expected value: fitted to the rows a step before; the bootstrap" in noise({"f": "forecast(revenue, 3, linear)"}, True)


def test_a_projections_total_has_no_interval_and_the_note_says_so(con):
    request = {"measures": ["p", "revenue"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30", "formulas": {"p": "projected(revenue)"},
               "intervals": {"bootstrap": R}}
    said = "p: no interval in the total rows, whose value is the sum of its rows' estimates"
    c = shop_engine("duckdb").compile({**request, "totals": True})
    total = con.execute(c.sql).fetchall()[-1]
    assert total[2] > 0 and total[4:6] == (None, None) and total[6] < total[3] < total[7]      # beside it, revenue's total has one
    assert said in next(n for n in c.notes if n.code == "NOISE")
    assert said not in next(n for n in shop_engine("duckdb").compile(request).notes if n.code == "NOISE")


def test_about_95_percent_of_the_forecasts_hold_the_line():
    """400 runs of eight weeks, each week a Poisson(60) number of customers of one exponential order (mean 50): the expected
    revenue is 3000 a week, so the line's value two weeks on is 3000. By run, 100 replicates."""
    rng = random.Random(20261223)
    runs, days, amounts = [], [], []
    for run in range(400):
        for week in range(8):
            for _ in range(_poisson(rng, 60)):
                runs.append(run)
                days.append(5 + 7 * week)
                amounts.append(rng.expovariate(1 / 50))
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest($1) AS customer_id, unnest($2) AS run, DATE '2026-01-01' AS first_day", [list(range(len(runs))), runs])
    con.execute("CREATE TABLE orders AS SELECT unnest($1) AS customer_id, unnest($2) AS amount, DATE '2026-01-01' + CAST(unnest($3) - 1 AS INTEGER) AS day",
                [list(range(len(runs))), amounts, days])
    rows = Engine(build(COVERAGE_MODEL), con=con).run({"measures": ["f"], "by": ["run", "week"], "period": ["2026-01-05", "2026-03-01"], "as_of": "2026-03-01",
                                                       "formulas": {"f": "forecast(revenue, 2, linear)"}, "intervals": {"bootstrap": 100}}).rows
    last = max(r[1] for r in rows)
    second = [r for r in rows if r[1] == last]
    assert len(second) == 400
    assert 0.90 <= sum(1 for r in second if r[3] <= 3000 <= r[4]) / 400 <= 0.98
    assert all(math.isfinite(r[3]) for r in second)
