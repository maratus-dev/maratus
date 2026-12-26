"""A dimension from a measure counted in dates of its own or around the request's period, and bins of one width.

Every test compares the engine's rows with SQL written by hand against the raw tables (one counts over years of its own, one groups by revenue in bins of 50).
"""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, build

AS_OF = "2026-03-20"
FEB = ("2026-02-01", "2026-02-28")

DIMS = {
    "jan_orders": {"measure": "orders", "period": ["2026-01-01", "2026-01-31"]},
    "jan_aov": {"measure": "aov", "period": ["2026-01-01", "2026-01-31"]},
    "jan_country_buyers": {"measure": "buyers", "per": "country", "period": ["2026-01-01", "2026-01-31"]},
    "months_around": {"measure": "orders", "period": {"unit": "month", "from": -1, "to": 0}},
    "week_before": {"measure": "orders@completed", "period": {"unit": "day", "from": -7, "to": -1}},
    "spent_100": {"measure": "revenue", "bins": {"width": 100}},
    "spent_from_50": {"measure": "revenue", "bins": {"width": 100, "from": 150}},
    "orders_3": {"measure": "orders", "bins": {"width": 3}},
}


def engine_on(backend, dims: dict | None = None, rollups: dict | None = None) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"] |= DIMS if dims is None else dims
    if rollups:
        raw["rollups"] = rollups
    return Engine(build(raw), dialect=backend.name if backend else "duckdb")


def rows_equal(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert g == tuple(pytest.approx(v, rel=1e-9, abs=1e-9) if isinstance(v, float) else v for v in w), (g, w)


def rows_of(backend, con, engine: Engine, query: dict, reference: str) -> list[tuple]:
    got = backend.query(engine.sql(query))
    rows_equal(got, known(con, query.get("as_of")).execute(reference).fetchall())
    return got


def per_customer(cond: str, as_of: str = AS_OF) -> str:
    """Every customer and the count of their orders that pass `cond` (0 without one); none for a customer whose first
    order is after as_of (not there yet)."""
    return f"""SELECT cu.customer_id, CASE WHEN cu.first_order_date <= DATE '{as_of}' THEN
                      (SELECT count(*) FROM orders o WHERE o.customer_id = cu.customer_id AND {cond}) END v FROM customers cu"""


def test_a_dimension_counts_in_dates_of_its_own(backend, con):
    """jan_orders: each customer's January orders, whatever the request's period (February here) and up to as_of: a
    report on February by the January orders of its buyers (frequent items of 2000-2003 in a February report);
    without a period the same."""
    jan = "o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'"
    feb = f"order_date BETWEEN DATE '{FEB[0]}' AND DATE '{FEB[1]}'"
    engine = engine_on(backend)
    got = rows_of(backend, con, engine, {"measures": ["buyers", "revenue"], "by": ["jan_orders"], "period": list(FEB), "as_of": AS_OF},
                  f"""WITH n AS ({per_customer(jan)})
                      SELECT n.v, count(DISTINCT o.customer_id), sum(o.amount) FROM orders o JOIN n USING (customer_id) WHERE {feb} GROUP BY 1 ORDER BY 1""")
    assert len(got) > 3 and got[0][0] == 0        # buyers of February without a January order: 0, not the orders of February
    rows_of(backend, con, engine, {"measures": ["orders"], "by": ["jan_orders"], "as_of": AS_OF},
            f"""WITH n AS ({per_customer(jan)}) SELECT n.v, count(*) FROM orders o JOIN n USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    # as_of in the middle of January: the orders up to it only
    mid = "o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-15'"
    rows_of(backend, con, engine, {"measures": ["orders"], "by": ["jan_orders"], "as_of": "2026-01-15", "period": ["2026-01-01", "2026-01-15"]},
            f"""WITH n AS ({per_customer(mid, "2026-01-15")}) SELECT n.v, count(*) FROM orders o JOIN n USING (customer_id)
                WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-15' GROUP BY 1 ORDER BY 1""")


def test_a_formula_and_a_value_of_a_dimension_in_dates_of_their_own(backend, con):
    """jan_aov: each customer's January revenue over January orders (an inner answer by customer in those days; empty
    without January orders; rounded to 6 places, it adds amounts); jan_country_buyers: the buyers of each country in January, read on March orders."""
    jan = "order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'"
    engine = engine_on(backend)
    rows_of(backend, con, engine, {"measures": ["orders"], "by": ["jan_aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF, "fill": False},
            f"""WITH a AS (SELECT customer_id, round(sum(amount) / count(*), 6) v FROM orders WHERE {jan} GROUP BY 1)
                SELECT a.v, count(*) FROM orders o LEFT JOIN a USING (customer_id) WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'
                GROUP BY 1 ORDER BY 1 NULLS LAST""")
    rows_of(backend, con, engine, {"measures": ["revenue"], "by": ["country", "jan_country_buyers"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF},
            f"""WITH b AS (SELECT cu.country, count(DISTINCT o.customer_id) v FROM orders o JOIN customers cu USING (customer_id)
                           WHERE {jan} AND cu.country IS NOT NULL GROUP BY 1)
                SELECT cu.country, b.v, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id) LEFT JOIN b USING (country)
                WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' GROUP BY 1, 2 ORDER BY 1 NULLS LAST""")


def test_a_dimension_counts_whole_periods_around_the_request_period(backend, con):
    """months_around = {unit: month, from: -1, to: 0}: the month before the one the period starts in, up to the end of the
    month it ends in (DAX's PARALLELPERIOD, widened); 10-20 February reads 1 January to 28 February, 10 February to
    5 March reads 1 January to 31 March (up to as_of). week_before = {unit: day, from: -7, to: -1}: from the 7th day
    before the first day to the day before the last. Without a period: every row up to as_of, as `period: request`."""
    engine = engine_on(backend)
    for period, lo, hi in [(["2026-02-10", "2026-02-20"], "2026-01-01", "2026-02-28"), (["2026-02-10", "2026-03-05"], "2026-01-01", AS_OF)]:
        rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["months_around"], "period": period, "as_of": AS_OF},
                f"""WITH n AS ({per_customer(f"o.order_date BETWEEN DATE '{lo}' AND DATE '{hi}'")})
                    SELECT n.v, count(DISTINCT o.customer_id) FROM orders o JOIN n USING (customer_id)
                    WHERE o.order_date BETWEEN DATE '{period[0]}' AND DATE '{period[1]}' GROUP BY 1 ORDER BY 1""")
    rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["week_before"], "period": ["2026-02-10", "2026-02-20"], "as_of": AS_OF},
            f"""WITH n AS ({per_customer("o.order_date BETWEEN DATE '2026-02-03' AND DATE '2026-02-19' AND o.status = 'completed'")})
                SELECT n.v, count(DISTINCT o.customer_id) FROM orders o JOIN n USING (customer_id)
                WHERE o.order_date BETWEEN DATE '2026-02-10' AND DATE '2026-02-20' GROUP BY 1 ORDER BY 1""")
    rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["months_around"], "as_of": AS_OF},
            f"""WITH n AS ({per_customer(f"o.order_date <= DATE '{AS_OF}'")})
                SELECT n.v, count(DISTINCT o.customer_id) FROM orders o JOIN n USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_bins_of_one_width(backend, con):
    """spent_100: each customer's revenue in bins of 100 named by their lower edge (Tableau's and Power BI's bins of a
    size), floor(revenue / 100) * 100; spent_from_50: edges 150, 250, ..., below 150 the bin minus infinity (as below
    the first of listed edges); orders_3: a count in bins of 3 stays a whole number. A filter takes a bin's edge."""
    engine = engine_on(backend)
    spent = f"SELECT customer_id, sum(amount) s FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1"
    got = rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["spent_100"], "as_of": AS_OF},
                  f"""SELECT floor(s.s / 100) * 100, count(DISTINCT o.customer_id) FROM orders o LEFT JOIN ({spent}) s USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert len(got) > 10 and all(r[0] % 100 == 0 for r in got if r[0] is not None)
    got = rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["spent_from_50"], "as_of": AS_OF},
                  f"""SELECT CASE WHEN s.s < 150 THEN CAST('-Infinity' AS DOUBLE) ELSE 150 + floor((s.s - 150) / 100) * 100 END b, count(DISTINCT o.customer_id)
                      FROM orders o LEFT JOIN ({spent}) s USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert got[0][0] == float("-inf") and got[1][0] == 150
    got = rows_of(backend, con, engine, {"measures": ["buyers"], "by": ["orders_3"], "as_of": AS_OF},
                  f"""SELECT floor(n / 3) * 3, count(DISTINCT o.customer_id) FROM orders o
                      LEFT JOIN (SELECT customer_id, count(*) n FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1) c USING (customer_id)
                      GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert all(isinstance(r[0], int) for r in got)       # every buyer up to as_of has a count (no order after as_of is read: no buyer without one)
    rows_of(backend, con, engine, {"measures": ["revenue"], "by": ["country"], "filters": {"spent_from_50": [350, 450]}, "as_of": AS_OF},
            f"""SELECT cu.country, sum(o.amount) FROM orders o JOIN customers cu USING (customer_id) JOIN ({spent}) s USING (customer_id)
                WHERE s.s >= 350 AND s.s < 550 GROUP BY 1 ORDER BY 1 NULLS LAST""")


@pytest.mark.parametrize("dim, why", [
    ({"measure": "orders", "period": ["2026-01-01"]}, "period: expected as_of"),
    ({"measure": "orders", "period": ["2026-02-01", "2026-01-01"]}, "the first day 2026-02-01 is after the last"),
    ({"measure": "orders", "period": ["2026-01-01", "soon"]}, "expected two dates"),
    ({"measure": "orders", "period": {"unit": "fortnight", "from": -1, "to": 0}}, "unit one of day, week"),
    ({"measure": "orders", "period": {"unit": "month", "from": 0, "to": -1}}, "`from` .0. is after `to`"),
    ({"measure": "orders", "period": {"unit": "month", "from": -1}}, "period: expected as_of"),
    ({"measure": "orders@D7", "period": ["2026-01-01", "2026-01-31"]}, "a life window counts the days from each entity's anchor"),
    ({"measure": "orders", "bins": {"width": 0}}, "bins of one width take `width`"),
    ({"measure": "orders", "bins": {"width": 5, "to": 10}}, "bins of one width take `width`"),
    ({"measure": "orders", "bins": {"from": 5}}, "bins of one width take `width`"),
])
def test_periods_and_bins_are_checked_when_the_model_is_loaded(dim, why):
    with pytest.raises(ModelError, match=why):
        engine_on(None, {"x": dim})


def test_a_rollup_holds_no_dimension_of_the_request_period():
    """A rollup holds the values of the day it is built; a dimension of (or around) the request's period changes with
    each request, so it is refused there; one of dates of its own is not."""
    for name in ["months_around", "requested"]:
        with pytest.raises(ModelError, match="counts its measure in .or around. the request's period"):
            engine_on(None, {**DIMS, "requested": {"measure": "orders", "period": "request"}},
                      rollups={"r": {"measures": ["revenue"], "dimensions": [name]}})
    engine_on(None, rollups={"r": {"measures": ["revenue"], "dimensions": ["jan_orders"]}})


def test_the_catalog_says_the_period_as_the_model_writes_it():
    dims = {d["name"]: d for d in engine_on(None).catalog()["dimensions"]}
    assert dims["jan_orders"]["period"] == ["2026-01-01", "2026-01-31"]
    assert dims["months_around"]["period"] == {"unit": "month", "from": -1, "to": 0}
    assert "period" not in dims["spent_100"]


def test_the_cohort_size_of_another_anchor_repeats_in_every_step_of_life(backend, con):
    """signed_up@anchor(signup) by cohort month and step of life, in a request of the first order: the sign-up cohort's
    size in each of its steps, as in a request with "anchor": "signup" (the entity table dated by the anchor is not
    broken down by a step of life). It was empty there: its inner statement was broken down by the step too, and had no
    row in it (found by the reference evaluator)."""
    engine = engine_on(backend, {})
    got = backend.query(engine.sql({"measures": ["buyers@anchor(signup)", "signed_up@anchor(signup)"], "by": ["cohort_month", "life_month"],
                                    "as_of": "2026-06-30", "fill": False}))
    sizes = dict(con.execute("SELECT CAST(date_trunc('month', signup_date) AS DATE), count(*) FROM customers GROUP BY 1").fetchall())
    assert len({r[1] for r in got}) > 2 and len(got) > 6
    assert all(r[3] == sizes[r[0]] for r in got), got
