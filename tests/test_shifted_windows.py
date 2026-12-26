"""A window over dates with a life window or a trim, shifted (`buyers@D30@last(7, day)@shift(-1, month)`): the value
the same windowed measure has in the row the shift reads. Shifted by days or weeks the moved rows are read as they are;
by months the window reads the rows' own dates (over a life window, their own cohort dates) up to the day the shift
reads, as a window over a plain measure does. Every engine test compares with SQL written by hand."""
from __future__ import annotations

import pytest

AS_OF = "2026-04-30"


def test_a_life_window_in_a_window_a_month_back(check):
    """Revenue in the first 7 days of the cohorts of the month before each month: the window reads cohort dates of the
    month the shift reads (February for March), not the dates of the orders (an order of 3 February of a January
    cohort is not in it). The cohorts old enough are counted on the moved dates, days of life on the orders' own, as for any shifted
    measure (SEMANTICS section 4: the 5th of February is day 8 of the cohort of 29 January, out of its first 7 days; until 23 Dec 2026 it was day 6). April's
    window ends on the last cohort day old enough, 24 April, a month back 24 March: the cohorts of 25 February .. 24 March."""
    check({"measures": ["revenue@D7@last(1, month)@shift(-1, month)", "revenue"], "by": ["month"], "as_of": AS_OF,
           "period": ["2026-02-01", "2026-04-30"]},
          f"""WITH w AS (SELECT * FROM (VALUES (DATE '2026-02-01', DATE '2026-01-01', DATE '2026-01-31'), (DATE '2026-03-01', DATE '2026-02-01', DATE '2026-02-28'),
                                              (DATE '2026-04-01', DATE '2026-02-25', DATE '2026-03-24')) t(m, s, e)),
                   r AS (SELECT w.m, sum(o.amount) v
                         FROM orders o JOIN customers c USING (customer_id) JOIN w ON c.first_order_date BETWEEN w.s AND w.e
                         WHERE date_diff('day', c.first_order_date, o.order_date) <= 6
                           AND CAST(c.first_order_date + INTERVAL 1 MONTH AS DATE) <= DATE '{AS_OF}' - 6 GROUP BY 1),
                   n AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, sum(amount) v FROM orders
                         WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY 1)
              SELECT n.m, coalesce(r.v, 0), n.v FROM n LEFT JOIN r USING (m) ORDER BY 1""")


def test_a_life_window_in_a_window_days_back(check):
    """Buyers in the first 30 days of the cohorts of the 7 days up to each day, a week back: the cohorts of days
    D-13 .. D-7, old enough for 30 days by as_of once moved (a cohort moved past as_of - 29 is too young), empty after it."""
    as_of = "2026-03-20"
    check({"measures": ["revenue@D30@last(7, day)@shift(-7, day)"], "by": ["day"], "as_of": as_of, "period": ["2026-02-10", "2026-02-25"]},
          f"""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-02-10', DATE '2026-02-26', INTERVAL 1 DAY)),
                   c AS (SELECT c.first_order_date f, sum(o.amount) v FROM orders o JOIN customers c USING (customer_id)
                         WHERE o.order_date <= c.first_order_date + 29 AND c.first_order_date + 7 <= DATE '{as_of}' - 29 GROUP BY 1)
              SELECT d.d, CASE WHEN d.d <= DATE '{as_of}' - 29 THEN coalesce(sum(c.v), 0) END
              FROM d LEFT JOIN c ON c.f BETWEEN d.d - 13 AND d.d - 7 GROUP BY 1 ORDER BY 1""", notes=1)     # AFTER_AS_OF


def test_a_trim_in_a_window_a_month_back(check):
    """Revenue of last month's window without the top customer of each channel in it: ranked on the same rows as it
    counts (February's orders in March's row), not on the moved month. A channel with orders in that window is a row, whatever it sold in the month."""
    check({"measures": ["revenue@no_top1@last(1, month)@shift(-1, month)"], "by": ["month", "channel"], "as_of": AS_OF,
           "period": ["2026-02-01", "2026-04-30"], "fill": False},
          """WITH per AS (SELECT CAST(date_trunc('month', order_date) AS DATE) + INTERVAL 1 MONTH m, channel, customer_id, sum(amount) s
                          FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1, 2, 3),
                  x AS (SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY m, channel ORDER BY s DESC, customer_id) rn FROM per) WHERE rn = 1),
                  y AS (SELECT * FROM per WHERE NOT EXISTS (SELECT 1 FROM x WHERE x.m = per.m AND x.channel IS NOT DISTINCT FROM per.channel AND x.customer_id = per.customer_id))
             SELECT CAST(m AS DATE), channel, sum(s) FROM y WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-30' GROUP BY 1, 2 ORDER BY 1, 2""", notes=1)


def test_a_trim_in_a_window_days_back(check):
    """The 7 days up to each month's end, a week earlier (days E-13 .. E-7), without the top customer of those days."""
    check({"measures": ["revenue@no_top1@last(7, day)@shift(-7, day)", "orders"], "by": ["month"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"]},
          """WITH m AS (SELECT * FROM (VALUES (DATE '2026-01-01', DATE '2026-01-31'), (DATE '2026-02-01', DATE '2026-02-28'),
                                              (DATE '2026-03-01', DATE '2026-03-31')) t(m, e)),
                  per AS (SELECT m.m, o.customer_id, sum(o.amount) s FROM orders o JOIN m ON o.order_date BETWEEN m.e - 13 AND m.e - 7 GROUP BY 1, 2),
                  x AS (SELECT * FROM (SELECT *, row_number() OVER (PARTITION BY m ORDER BY s DESC, customer_id) rn FROM per) WHERE rn = 1),
                  n AS (SELECT m.m, count(*) n FROM orders o JOIN m ON o.order_date BETWEEN m.m AND m.e GROUP BY 1)
             SELECT n.m, (SELECT sum(s) FROM per ANTI JOIN x USING (m, customer_id) WHERE per.m = n.m), n.n FROM n ORDER BY 1""", notes=1)


def test_a_window_to_date_shifted_by_months_starts_where_the_period_of_the_day_read_starts(check):
    """`revenue@shift(1, month)@to_date(year)`: the year up to the day the shift reads, a month ahead of each week's last
    day, on the orders' own dates: from 1 January, not from 1 February (the start of the year moved a month ahead, where
    the rows read were cut until 12 Dec 2026: with `period` the orders of January were lost). A month back in the
    quarter to date: April's weeks read the first quarter up to the day a month before, from 1 January."""
    check({"measures": ["revenue@shift(1, month)@to_date(year)", "revenue@shift(-1, month)@to_date(quarter)"], "by": ["week"], "as_of": "2026-05-31",
           "period": ["2026-04-01", "2026-04-30"]},
          """WITH w AS (SELECT CAST(range AS DATE) k, least(CAST(range AS DATE) + 6, DATE '2026-04-30') e
                        FROM range(DATE '2026-03-30', DATE '2026-05-01', INTERVAL 7 DAY)),
                  x AS (SELECT k, greatest(CAST(e + INTERVAL 1 MONTH AS DATE), CAST(e + 1 + INTERVAL 1 MONTH AS DATE) - 1) ahead,
                               greatest(CAST(e - INTERVAL 1 MONTH AS DATE), CAST(e + 1 - INTERVAL 1 MONTH AS DATE) - 1) back FROM w)
             SELECT k, (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date BETWEEN date_trunc('year', x.ahead) AND x.ahead),
                    (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date BETWEEN date_trunc('quarter', x.back) AND x.back)
             FROM x ORDER BY 1""")


@pytest.mark.parametrize("period", [None, ["2026-02-05", "2026-03-20"]])
def test_a_shift_does_not_move_a_row_out_of_its_cohort_on_a_fact_without_an_entity(check, period):
    """Ad spend has no entity: the cohort date of a row is its own day. January's and February's spend, a month later, is
    in February and March; the window `cohort` cut the moved dates before, and March was lost."""
    inside = f"AND m.moved BETWEEN DATE '{period[0]}' AND DATE '{period[1]}'" if period else ""
    check({"measures": ["spend@shift(-1, month)"], "by": ["month"], "cohort": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-20",
           **({"period": period} if period else {})},
          f"""SELECT CAST(date_trunc('month', m.moved) AS DATE), sum(m.cost)
              FROM (SELECT CAST(day + INTERVAL 1 MONTH AS DATE) AS moved, day, cost FROM ad_spend) m
              WHERE m.day BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' {inside} GROUP BY 1 ORDER BY 1""")
