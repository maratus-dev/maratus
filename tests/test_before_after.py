"""A period split at a date in one request: `@before(date)` keeps the rows of the days before it (not the
day itself), `@after(date)` that day and the later ones, as Looker's `before` and `after`; both cut what `period` cuts
(the cohort days of a life window, the moved dates of a shift). Every engine test compares with SQL written by hand."""
from __future__ import annotations

import pytest

from maratus import QueryError

AS_OF = "2026-04-30"
SPLIT = "DATE '2026-02-15'"


def test_thirty_days_before_and_after_a_date(check):
    """Revenue in the 30 days before 15 February and in the 30 days from it, by channel, in one
    request whose period holds both."""
    check({"measures": ["revenue@before(2026-02-15)", "revenue@after(2026-02-15)", "orders"], "by": ["channel"], "as_of": AS_OF,
           "period": ["2026-01-16", "2026-03-16"]},
          f"""SELECT c.channel, sum(o.amount) FILTER (WHERE o.order_date < {SPLIT}), sum(o.amount) FILTER (WHERE o.order_date >= {SPLIT}), count(*)
              FROM orders o JOIN campaigns c USING (campaign_id)
              WHERE o.order_date BETWEEN DATE '2026-01-16' AND DATE '2026-03-16' GROUP BY 1 ORDER BY 1""")


def test_without_a_period_and_both_sides_at_once(check):
    """No period: before keeps every earlier day. after(a)@before(b) keeps the days from a to b's eve; by day, each
    measure has the rows of its days and 0 on the others."""
    check({"measures": ["orders@before(2026-02-15)", "orders@after(2026-02-01)@before(2026-02-08)"], "by": ["month"], "as_of": AS_OF},
          f"""SELECT CAST(date_trunc('month', order_date) AS DATE), count(*) FILTER (WHERE order_date < {SPLIT}),
                     count(*) FILTER (WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-07')
              FROM orders GROUP BY 1 HAVING count(*) FILTER (WHERE order_date < {SPLIT}) > 0
                                          OR count(*) FILTER (WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-07') > 0
              ORDER BY 1""")


def test_a_life_window_is_cut_by_its_cohort_days(check):
    """With a life window the cut picks cohort days, as `period` does: the customers who first ordered from 1 February,
    and their first 7 days, which may reach after the date (a row's own date is not cut)."""
    check({"measures": ["revenue@D7@after(2026-02-01)", "new_customers@after(2026-02-01)"], "as_of": AS_OF},
          """WITH c AS (SELECT * FROM customers WHERE first_order_date >= DATE '2026-02-01')
             SELECT (SELECT sum(o.amount) FROM orders o JOIN c USING (customer_id) WHERE o.order_date <= c.first_order_date + 6
                     AND c.first_order_date <= DATE '2026-04-24'), (SELECT count(*) FROM c)""", notes=["YOUNG_COHORTS"])


def test_a_shift_is_cut_on_the_moved_dates(check):
    """Last month's revenue, counted in this month's rows, before 15 March: the moved dates are cut, as `period` cuts them
    (orders of 1..14 February); a cut on the rows' own dates would keep orders up to 14 March."""
    check({"measures": ["revenue@shift(-1, month)@before(2026-03-15)"], "by": ["month"], "as_of": AS_OF, "period": ["2026-03-01", "2026-03-31"]},
          """SELECT DATE '2026-03-01', sum(amount) FROM orders
             WHERE CAST(order_date + INTERVAL 1 MONTH AS DATE) BETWEEN DATE '2026-03-01' AND DATE '2026-03-14'""")


def test_a_trim_ranks_inside_the_cut(check, con):
    """The top customer of each channel is the top one of the days kept, not of the period: the two differ here."""
    ranked = """WITH per AS (SELECT channel, customer_id, sum(amount) s FROM orders JOIN campaigns USING (campaign_id) {} GROUP BY 1, 2)
                SELECT channel, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY channel ORDER BY s DESC, customer_id) rn FROM per)
                WHERE rn = 1 ORDER BY 1"""
    assert con.execute(ranked.format(f"WHERE order_date < {SPLIT}")).fetchall() != con.execute(ranked.format("")).fetchall()
    check({"measures": ["revenue@no_top1@before(2026-02-15)"], "by": ["channel"], "as_of": AS_OF},
          f"""WITH per AS (SELECT channel, customer_id, sum(amount) s FROM orders JOIN campaigns USING (campaign_id)
                           WHERE order_date < {SPLIT} GROUP BY 1, 2),
                   x AS (SELECT channel, customer_id FROM (SELECT *, row_number() OVER (PARTITION BY channel ORDER BY s DESC, customer_id) rn FROM per) WHERE rn = 1)
              SELECT channel, sum(s) FROM per ANTI JOIN x USING (channel, customer_id) GROUP BY 1 ORDER BY 1""", notes=1)


@pytest.mark.parametrize(("measure", "match"), [
    ("revenue@before(2026-02-30)", "is not a date"),
    ("revenue@before(15 March)", "expected a date"),
    ("revenue@after(2026-03-01)@before(2026-03-01)", "keep no day"),
    ("purchase.bought@before(2026-03-01)", "funnel"),
    ("subscribers@after(2026-03-01)", "@before or @after on such a measure is not built yet"),
])
def test_what_a_cut_refuses(engine, measure, match):
    with pytest.raises(QueryError, match=match):
        engine.compile({"measures": [measure], "as_of": AS_OF})
