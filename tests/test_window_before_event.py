"""A window before an event of the entity: a life window with days of life <= 0, counted from an anchor (`@anchor(name)`
or the request's): `carts@life(-7, -1)` are the carts of the seven days before the first order, `revenue@anchor(signup)@
life(-7, -1)` the orders of the seven days before the sign-up (a music service's four weeks before a cancellation). Day n is the
anchor + n, so day -1 is the day before the anchor. In the shop 50 customers signed up after their first order (202
orders before the sign-up), and customers look at the site before they first order: a rule that drops the rows dated
before the anchor gives 0. Every engine test compares with SQL written by hand against the raw tables."""
from __future__ import annotations

import pytest
from conftest import MODEL, shop_engine

from maratus import Engine, QueryError
from maratus.model import life_window

AS_OF = "2026-04-30"


def _rows(backend, q: dict) -> list[tuple]:
    return backend.query(shop_engine(backend.name).compile(q).sql)


def test_the_data_has_rows_before_each_anchor(con):
    before_signup, carts_before_first = con.execute("""SELECT
        (SELECT count(*) FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date < c.signup_date),
        (SELECT count(*) FROM events e JOIN customers c USING (customer_id) WHERE e.event_type = 'cart' AND CAST(e.event_time AS DATE) < c.first_order_date)""").fetchone()
    assert before_signup > 100 and carts_before_first > 100


def test_the_days_before_the_first_order_by_cohort_month(con, backend):
    """The carts of the seven days before the first order (days -6..0), of the eight that end on it (-6..1), and the
    cohort's size: a cohort counts once its anchor is known (on or before as_of), the days before it are."""
    q = {"measures": ["carts@life(-7, -1)", "carts@life(-7, 0)", "new_customers"], "by": ["cohort_month"], "as_of": AS_OF}
    got = _rows(backend, q)
    want = con.execute(f"""SELECT CAST(date_trunc('month', c.first_order_date) AS DATE),
                                  count(e.event_id) FILTER (WHERE CAST(e.event_time AS DATE) BETWEEN c.first_order_date - 7 AND c.first_order_date - 1),
                                  count(e.event_id) FILTER (WHERE CAST(e.event_time AS DATE) BETWEEN c.first_order_date - 7 AND c.first_order_date),
                                  count(DISTINCT c.customer_id)
                           FROM customers c LEFT JOIN events e ON e.customer_id = c.customer_id AND e.event_type = 'cart'
                           WHERE c.first_order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == [tuple(w) for w in want] and len(got) == 4
    assert all(w[1] > 0 for w in want) and any(w[2] > w[1] for w in want)


def test_another_anchor_and_a_period_of_anchor_days(con, backend):
    """The revenue of the seven days before the sign-up and of the sign-up day and the four after (-6..0 and 1..5 as
    life(-7, 4) minus the first), by the month of the sign-up; `period` picks sign-up days, not the days of the orders."""
    q = {"measures": ["revenue@anchor(signup)@life(-7, -1)", "orders@anchor(signup)@life(-7, 4)"], "by": ["month"],
         "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    got = _rows(backend, q)
    want = con.execute("""SELECT CAST(date_trunc('month', c.signup_date) AS DATE),
                                 sum(o.amount) FILTER (WHERE o.order_date BETWEEN c.signup_date - 7 AND c.signup_date - 1),
                                 count(o.order_id) FILTER (WHERE o.order_date BETWEEN c.signup_date - 7 AND c.signup_date + 4)
                          FROM customers c LEFT JOIN orders o USING (customer_id)
                          WHERE c.signup_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert len(got) == len(want) == 3
    for g, w in zip(got, want):
        assert g[0] == w[0] and g[2] == w[2] and g[1] == pytest.approx(float(w[1] or 0))
    assert sum(w[1] or 0 for w in want) > 0


def test_a_cohort_counts_once_its_anchor_is_known(con, backend):
    """As of 10 February the first orders of that day count (the days before them are all known); those of later days
    are not known yet: a window ending before the anchor is not lived as_of - (b - 1) days later."""
    q = {"measures": ["carts@life(-4, -1)"], "by": ["cohort_day"], "period": ["2026-02-05", "2026-02-15"], "as_of": "2026-02-10", "fill": False}
    got = _rows(backend, q)
    want = con.execute("""SELECT c.first_order_date, count(e.event_id) FILTER (WHERE CAST(e.event_time AS DATE) BETWEEN c.first_order_date - 4 AND c.first_order_date - 1)
                          FROM customers c LEFT JOIN events e ON e.customer_id = c.customer_id AND e.event_type = 'cart'
                          WHERE c.first_order_date BETWEEN DATE '2026-02-05' AND DATE '2026-02-10' GROUP BY 1 HAVING count(e.event_id) FILTER (WHERE CAST(e.event_time AS DATE) BETWEEN c.first_order_date - 4 AND c.first_order_date - 1) > 0 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == [tuple(w) for w in want] and got[-1][0].isoformat() == "2026-02-10"


def test_a_share_of_a_cohort_and_a_formula(con, backend):
    """Carts per new customer in the week before the first order, as a formula of two references."""
    q = {"measures": ["carts_before"], "formulas": {"carts_before": "carts@life(-7, -1) / nullif(new_customers, 0)"}, "by": ["quarter"], "as_of": AS_OF}
    got = _rows(backend, q)
    want = con.execute(f"""SELECT CAST(date_trunc('quarter', c.first_order_date) AS DATE),
                                  count(e.event_id) FILTER (WHERE CAST(e.event_time AS DATE) BETWEEN c.first_order_date - 7 AND c.first_order_date - 1) / count(DISTINCT c.customer_id)
                           FROM customers c LEFT JOIN events e ON e.customer_id = c.customer_id AND e.event_type = 'cart'
                           WHERE c.first_order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[0], pytest.approx(g[1])) for g in got] == [tuple(w) for w in want] and len(got) == 2


def test_days_of_life_read():
    assert life_window("life(-28, -1)") == (-28, -1, None) and life_window("life(-1, -1)") == (-1, -1, None) and life_window("life(-6, 0)") == (-6, 0, None)
    with pytest.raises(ValueError, match="first day of life comes after"):
        life_window("life(-1, -4)")


@pytest.mark.parametrize(("ref", "error"), [
    ("spend@life(-4, -1)", "spend has no entity"),
    ("subscribers@life(-4, -1)", "a state read on those days is not built"),
])
def test_refused(ref, error):
    with pytest.raises(QueryError, match=error):
        shop_engine("duckdb").compile({"measures": [ref], "as_of": AS_OF})


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_dialect(dialect):
    engine = Engine.from_file(MODEL, dialect=dialect)
    for q in [{"measures": ["carts@life(-7, -1)", "revenue@anchor(signup)@life(-7, 0)"], "by": ["cohort_month"], "as_of": AS_OF},
              {"measures": ["carts@life(-7, -1)@last(2, month)"], "by": ["month"], "as_of": AS_OF}]:
        assert "__anchor" in engine.compile(q).sql
