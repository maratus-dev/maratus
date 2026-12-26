"""Cohorts: the triangle without holes, rows only part of whose cohort has lived a life window (complete), the average
over the cohorts (average), retention relative to the previous step, and the lifecycle of a period (new, returning,
resurrecting). Every test compares the engine's rows with a query written by hand against the raw tables."""
from __future__ import annotations

import datetime as dt

import pytest

from maratus import QueryError

M = "CAST(date_trunc('month', {}) AS DATE)"
W = "CAST(date_trunc('week', {}) AS DATE)"
AS_OF = "2026-03-20"


def test_the_triangle_has_every_step_up_to_the_largest_found(check):
    """German refunds of January customers by day of life: refunds fall on 12 of the first 38 days of life, and every day
    from 0 to 37 is a row (0 buyers, no revenue), not only the 12 (a music service: weeks of March missing between others). A
    bracket nobody came back in (days 1-6 of the customers without a country) is a row too, up to the last one found."""
    lived = "least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '2026-01-31', DATE '{as_of}') + CAST({last} AS INTEGER) <= DATE '{as_of}'"
    check({"measures": ["buyers", "revenue"], "by": ["cohort_month", "life_day"], "period": ["2026-01-01", "2026-01-31"],
           "filters": {"country": "DE", "status": "refunded"}, "as_of": AS_OF},
          f"""WITH x AS (SELECT DATE '2026-01-01' AS m, o.order_date - c.first_order_date AS k, o.customer_id, o.amount
                        FROM orders o JOIN customers c USING (customer_id)
                        WHERE c.country = 'DE' AND o.status = 'refunded' AND c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'),
                  lived AS (SELECT * FROM x WHERE {lived.format(as_of=AS_OF, last='k')}),
                  cells AS (SELECT DATE '2026-01-01' AS m, CAST(r AS INTEGER) AS k FROM range(0, (SELECT max(k) FROM lived) + 1) t(r))
             SELECT cells.m, cells.k, count(DISTINCT l.customer_id), coalesce(sum(l.amount), 0)
             FROM cells LEFT JOIN lived l USING (m, k) GROUP BY 1, 2 ORDER BY 1, 2""")
    bracket = "CASE WHEN d = 0 THEN 0 WHEN d BETWEEN 1 AND 6 THEN 1 WHEN d BETWEEN 7 AND 29 THEN 7 WHEN d >= 30 THEN 30 END"
    check({"measures": ["buyers"], "by": ["cohort_month", "life_bracket"], "period": ["2026-01-01", "2026-01-31"],
           "filters": {"country": {"empty": True}, "status": "refunded"}, "as_of": AS_OF},
          f"""WITH x AS (SELECT DATE '2026-01-01' AS m, {bracket} AS k, o.customer_id FROM orders o JOIN customers c USING (customer_id),
                        LATERAL (SELECT o.order_date - c.first_order_date AS d)
                        WHERE c.country IS NULL AND o.status = 'refunded' AND c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'
                          AND o.order_date <= DATE '{AS_OF}'),
                  lived AS (SELECT * FROM x WHERE {lived.format(as_of=AS_OF, last="CASE k WHEN 0 THEN 0 WHEN 1 THEN 6 WHEN 7 THEN 29 ELSE 30 END")}),
                  cells AS (SELECT DATE '2026-01-01' AS m, k FROM (VALUES (0), (1), (7), (30)) b(k) WHERE k <= (SELECT max(k) FROM lived))
             SELECT cells.m, cells.k, count(DISTINCT l.customer_id) FROM cells LEFT JOIN lived l USING (m, k) GROUP BY 1, 2 ORDER BY 1, 2""")


def test_previous_goes_to_the_step_before_also_where_nobody_came_back(check):
    """Buyers relative to the step before (retention relative to the previous step): along the days of life of the German
    refunds, a day nobody refunded is a row, so day 4 compares with day 3 (0 buyers there: empty), not with day 0."""
    check({"measures": ["buyers", "before", "relative"], "by": ["cohort_month", "life_day"], "period": ["2026-01-01", "2026-01-31"],
           "filters": {"country": "DE", "status": "refunded"}, "as_of": AS_OF,
           "formulas": {"before": "previous(buyers)", "relative": "buyers / nullif(previous(buyers), 0)"}},
          f"""WITH x AS (SELECT o.order_date - c.first_order_date AS k, o.customer_id FROM orders o JOIN customers c USING (customer_id)
                        WHERE c.country = 'DE' AND o.status = 'refunded' AND c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'
                          AND DATE '2026-01-31' + CAST(o.order_date - c.first_order_date AS INTEGER) <= DATE '{AS_OF}'),
                  cells AS (SELECT CAST(r AS INTEGER) AS k FROM range(0, (SELECT max(k) FROM x) + 1) t(r)),
                  b AS (SELECT cells.k, count(DISTINCT x.customer_id) AS n FROM cells LEFT JOIN x USING (k) GROUP BY 1)
             SELECT DATE '2026-01-01', k, n, lag(n) OVER (ORDER BY k), n / nullif(lag(n) OVER (ORDER BY k), 0) FROM b ORDER BY k""")


def test_a_row_partly_old_enough_is_marked(check, engine):
    """arpu@D30 by cohort month as of 20 March: January's customers have all lived 30 days, February's only up to the 19th
    (84 of 128: the value counts them alone, as a marketplace's June cohort counted 495 of 5,940), March none (and its customers
    of 21-31 March and April's are not known yet: no row of theirs is read). The answer
    keeps February's value, says so in a note (PARTLY_LIVED, besides AFTER_AS_OF for March), complete(x) is
    false in its row, and the share of the cohort that lived the window is a formula of the measures."""
    got = check({"measures": ["arpu@D30", "new_customers", "lived", "whole"], "by": ["cohort_month"], "as_of": AS_OF,
                 "formulas": {"lived": "new_customers@D30 / nullif(new_customers, 0)", "whole": "complete(arpu@D30)"}},
                f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers
                               WHERE first_order_date <= DATE '{AS_OF}'),
                         old AS (SELECT * FROM c WHERE a <= DATE '2026-02-19'),
                         r AS (SELECT old.m, sum(o.amount) AS v FROM orders o JOIN old USING (customer_id) WHERE o.order_date BETWEEN old.a AND old.a + 29 GROUP BY 1),
                         n AS (SELECT m, count(*) AS n FROM old GROUP BY 1),
                         t AS (SELECT m, count(*) AS n FROM c GROUP BY 1)
                    SELECT t.m, coalesce(r.v, 0) / n.n, t.n, n.n / t.n, CAST(t.m + INTERVAL 1 MONTH AS DATE) - 1 <= DATE '2026-02-19'
                    FROM t LEFT JOIN n USING (m) LEFT JOIN r USING (m) ORDER BY 1""", notes=3)     # and LIFE_MIXED: lived
    assert [r[4] for r in got] == [True, False, False] and 0 < got[1][3] < 1
    note = next(n for n in engine.compile({"measures": ["arpu@D30"], "by": ["cohort_month"], "as_of": AS_OF}).notes if n.code == "PARTLY_LIVED")
    assert note.startswith("not finished: D30 in the row 2026-02-01 of cohort_month counts the cohort days up to 2026-02-19")
    assert "of the life of customers, counted from first_order_date" in note              # days of life, taken by a reader for the days since each order
    # by a key that is not a cohort's (country), every row reaches past that day when `period` does; without one, who is left out is said
    period = {"measures": ["arpu@D30", "whole"], "by": ["country"], "as_of": AS_OF, "formulas": {"whole": "complete(arpu@D30)"}}
    assert [n.code for n in engine.compile({**period, "period": ["2026-02-01", "2026-02-28"]}).notes] == ["PARTLY_LIVED"]
    assert [n.code for n in engine.compile({**period, "period": ["2026-01-01", "2026-01-31"]}).notes] == []
    assert [n.code for n in engine.compile(period).notes] == ["YOUNG_COHORTS"]


def test_complete_is_a_flag_of_each_row(check):
    """complete(x) by country for February's cohorts: false everywhere (the 20th to the 28th have not lived 30 days), true
    for January's; `having` keeps the complete rows, and the totals row has it too."""
    for period, flag in ((["2026-02-01", "2026-02-28"], False), (["2026-01-01", "2026-01-31"], True)):
        check({"measures": ["new_customers", "whole"], "by": ["country"], "period": period, "as_of": AS_OF, "totals": True,
               "formulas": {"whole": "complete(revenue@D30)"}},
              f"""SELECT country, count(*), {flag}, FALSE FROM customers WHERE first_order_date BETWEEN DATE '{period[0]}' AND DATE '{period[1]}'
                  GROUP BY 1 UNION ALL SELECT NULL, count(*), {flag}, TRUE FROM customers
                  WHERE first_order_date BETWEEN DATE '{period[0]}' AND DATE '{period[1]}' ORDER BY 4, 1 NULLS LAST""",
              notes=1 if not flag else 0)
    check({"measures": ["new_customers"], "by": ["cohort_month"], "as_of": AS_OF, "having": {"whole": True},
           "formulas": {"whole": "complete(new_customers@D30)"}},
          f"SELECT {M.format('first_order_date')}, count(*) FROM customers WHERE first_order_date < DATE '2026-02-01' GROUP BY 1 ORDER BY 1",
          notes=2)


def test_lived_is_the_share_of_the_cohort_that_lived_the_window(check, engine):
    """lived(arpu@D30, new_customers) is the share of the row's cohort that lived the window: new_customers@D30 over
    new_customers, the formula it replaces (a marketplace's `lived`), equal to it in every row. By cohort_month as of 20 March
    January's share is 1, February's one between 0 and 1 (84 of 128 customers lived the window, the cohort days up to
    19 February) and March's is empty (too young). w with a life window of its own (new_customers@D30) reads the same
    share: its window is replaced by that of x."""
    got = check({"measures": ["arpu@D30", "lived_share", "same", "whole"], "by": ["cohort_month"], "as_of": AS_OF,
                 "formulas": {"lived_share": "lived(arpu@D30, new_customers)", "same": "new_customers@D30 / nullif(new_customers, 0)",
                              "whole": "complete(arpu@D30)"}},
                f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers
                               WHERE first_order_date <= DATE '{AS_OF}'),
                         old AS (SELECT * FROM c WHERE a <= DATE '2026-02-19'),
                         r AS (SELECT old.m, sum(o.amount) AS v FROM old JOIN orders o USING (customer_id)
                               WHERE o.order_date BETWEEN old.a AND old.a + 29 GROUP BY 1),
                         n AS (SELECT m, count(*) AS n FROM old GROUP BY 1),
                         t AS (SELECT m, count(*) AS n FROM c GROUP BY 1)
                    SELECT t.m, coalesce(r.v, 0) / nullif(n.n, 0), n.n / t.n, n.n / t.n, CAST(t.m + INTERVAL 1 MONTH AS DATE) - 1 <= DATE '2026-02-19'
                    FROM t LEFT JOIN n USING (m) LEFT JOIN r USING (m) ORDER BY 1""",
          notes=["AFTER_AS_OF", "PARTLY_LIVED", "LIFE_MIXED", "LIFE_MIXED"])      # the word and the formula it replaces mix windows
    assert [r[2] for r in got] == [1, pytest.approx(84 / 128), None] and all(r[2] == r[3] for r in got)      # lived, and the formula
    # by two cohort keys at once, the share is that of the cell of both keys: the February cell of week 26 January has
    # all lived the window, week 16 February only its days up to 19 February, week 23 February has none old enough yet
    check({"measures": ["new_customers", "lived_share"], "by": ["cohort_month", "cohort_week"], "period": ["2026-01-01", "2026-02-28"],
           "as_of": AS_OF, "formulas": {"lived_share": "lived(new_customers@D30, new_customers@D30)"}},
          f"""WITH days AS (SELECT DISTINCT {M.format('d')} AS m, {W.format('d')} AS w
                            FROM (SELECT CAST(unnest(generate_series(DATE '2026-01-01', DATE '2026-02-28', INTERVAL 1 DAY)) AS DATE) AS d)),
                  c AS (SELECT first_order_date AS a, {M.format('first_order_date')} AS m, {W.format('first_order_date')} AS w FROM customers
                        WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
                  n AS (SELECT m, w, count(*) AS n, count(*) FILTER (WHERE a <= DATE '2026-02-19') AS old FROM c GROUP BY 1, 2)
             SELECT days.m, days.w, coalesce(n.n, 0),
                    CASE WHEN greatest(days.m, days.w) > DATE '2026-02-19' THEN NULL
                         ELSE coalesce(n.old, 0) / nullif(coalesce(n.n, 0), 0) END
             FROM days LEFT JOIN n USING (m, w) ORDER BY 1, 2""", notes=["AFTER_AS_OF", "PARTLY_LIVED", "LIFE_MIXED"])
    with pytest.raises(QueryError, match="x names no measure with a life window"):
        engine.compile({"measures": ["a"], "by": ["cohort_month"], "formulas": {"a": "lived(new_customers, new_customers)"}})
    with pytest.raises(QueryError, match="carries a modifier of its own"):
        engine.compile({"measures": ["a"], "by": ["cohort_month"], "formulas": {"a": "lived(arpu@D30@shift(-1, month), new_customers)"}})
    with pytest.raises(QueryError, match="expected lived"):
        engine.compile({"measures": ["a"], "by": ["cohort_month"], "formulas": {"a": "lived(arpu@D30)"}})


def test_the_average_over_cohorts_counts_the_complete_ones_weighted_by_their_size(check):
    """The triangle's bottom row (Amplitude's and Mixpanel's average): retention of each month of life over the cohorts
    that have lived it, weighted by cohort size (the buyers of those cohorts over their customers), and the plain average of
    the cohorts' retention; in every cohort's row of that step."""
    check({"measures": ["retention", "weighted", "plain"], "by": ["cohort_month", "life_month"], "as_of": "2026-04-30",
           "formulas": {"weighted": "average(retention, new_customers)", "plain": "average(retention)"}},
          f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers),
                  n AS (SELECT m, count(*) AS n FROM c GROUP BY 1),
                  x AS (SELECT c.m, (o.order_date - c.a) // 30 AS k, o.customer_id FROM orders o JOIN c USING (customer_id)),
                  cell AS (SELECT x.m, x.k, count(DISTINCT x.customer_id) AS b, any_value(n.n) AS n FROM x JOIN n USING (m)
                           WHERE least(CAST(x.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '2026-04-30') + CAST(x.k * 30 + 29 AS INTEGER) <= DATE '2026-04-30'
                           GROUP BY 1, 2)
             SELECT m, k, b / n, sum(b) OVER (PARTITION BY k) / sum(n) OVER (PARTITION BY k), avg(b / n) OVER (PARTITION BY k)
             FROM cell ORDER BY 1, 2""")


def test_the_average_leaves_out_a_row_partly_old_enough(check, engine):
    """arpu@D30 averaged over the cohort months as of 20 March, weighted by the customers who lived the window: January
    only, as February counts a part of its cohort (Amplitude leaves an incomplete cell out of its average). Without the
    rule February would count (a plausible wrong answer: the average over every row with a value)."""
    got = check({"measures": ["arpu@D30", "average"], "by": ["cohort_month"], "as_of": AS_OF,
                 "formulas": {"average": "average(arpu@D30, new_customers@D30)"}},
                f"""WITH c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m FROM customers WHERE first_order_date <= DATE '2026-02-19'),
                         r AS (SELECT c.m, sum(o.amount) / count(DISTINCT c.customer_id) AS v FROM c LEFT JOIN orders o
                               ON o.customer_id = c.customer_id AND o.order_date BETWEEN c.a AND c.a + 29 GROUP BY 1)
                    SELECT m, v, (SELECT v FROM r WHERE m = DATE '2026-01-01') FROM r ORDER BY 1""", notes=1)
    assert got[0][1] != pytest.approx(got[1][1])
    with pytest.raises(QueryError, match="goes over the cohorts of a cohort or calendar key"):
        engine.compile({"measures": ["a"], "by": ["country"], "formulas": {"a": "average(arpu@D30)"}})
    totals = engine.compile({"measures": ["a"], "by": ["cohort_month"], "totals": True, "formulas": {"a": "average(arpu@D30)"}, "as_of": AS_OF})
    assert any(n.code == "CALC_NOT_IN_TOTALS" for n in totals.notes)


def test_the_average_over_two_cohort_keys_goes_over_both(check):
    """average(arpu@D30, new_customers@D30) broken down by cohort_month and cohort_week at once: the average goes over
    the cells of both keys (every (month, week) pair a day of the cohorts makes), not over the cells of each week: until
    22 Dec 2026 it went over the first cohort key only, so a week that spans two months averaged the two cells of that
    week (and a week in one month alone gave its own value) instead of the whole triangle. The cell of week 23 February
    has not lived the 30 days by 20 March and is left out."""
    old = "DATE '2026-02-19'"
    check({"measures": ["arpu@D30", "new_customers@D30", "avg"], "by": ["cohort_month", "cohort_week"], "period": ["2026-01-01", "2026-02-28"],
           "as_of": AS_OF, "formulas": {"avg": "average(arpu@D30, new_customers@D30)"}},
          f"""WITH days AS (SELECT DISTINCT {M.format('d')} AS m, {W.format('d')} AS w
                            FROM (SELECT CAST(unnest(generate_series(DATE '2026-01-01', DATE '2026-02-28', INTERVAL 1 DAY)) AS DATE) AS d)),
                  c AS (SELECT customer_id, first_order_date AS a, {M.format('first_order_date')} AS m, {W.format('first_order_date')} AS w
                        FROM customers WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28'),
                  n AS (SELECT m, w, count(*) FILTER (WHERE a <= {old}) AS n FROM c GROUP BY 1, 2),
                  r AS (SELECT c.m, c.w, sum(o.amount) AS v FROM c JOIN orders o USING (customer_id)
                        WHERE c.a <= {old} AND o.order_date BETWEEN c.a AND c.a + 29 GROUP BY 1, 2),
                  x AS (SELECT days.m, days.w, coalesce(r.v, 0) / nullif(n.n, 0) AS arpu,
                               CASE WHEN greatest(days.m, days.w) > {old} THEN NULL ELSE coalesce(n.n, 0) END AS n,
                               least(CAST(days.m + INTERVAL 1 MONTH AS DATE) - 1, days.w + 6) <= {old} AS whole
                        FROM days LEFT JOIN n USING (m, w) LEFT JOIN r USING (m, w))
             SELECT m, w, arpu, n,
                    sum(CASE WHEN whole AND arpu IS NOT NULL THEN arpu * n END) OVER ()
                    / nullif(sum(CASE WHEN whole AND arpu IS NOT NULL THEN n END) OVER (), 0)
             FROM x ORDER BY 1, 2""", notes=["AFTER_AS_OF", "PARTLY_LIVED"])      # week 23 February: too young and partly lived
    # a week in two months alone: the average over the one cell of that week would be its own value with the old rule
    ok = check({"measures": ["new_customers", "avg"], "by": ["cohort_month", "cohort_week"], "period": ["2026-01-01", "2026-02-02"],
                "cohort": ["2026-01-26", "2026-02-01"], "as_of": AS_OF, "formulas": {"avg": "average(new_customers)"}},
               f"""WITH cells AS (SELECT DISTINCT {M.format('d')} AS m, {W.format('d')} AS w
                                 FROM (SELECT CAST(unnest(generate_series(DATE '2026-01-26', DATE '2026-02-01', INTERVAL 1 DAY)) AS DATE) AS d)),
                       n AS (SELECT {M.format('first_order_date')} AS m, {W.format('first_order_date')} AS w, count(*) AS n FROM customers
                             WHERE first_order_date BETWEEN DATE '2026-01-26' AND DATE '2026-02-01' GROUP BY 1, 2)
                   SELECT cells.m, cells.w, coalesce(n.n, 0), (SELECT sum(n) / count(*) FROM cells LEFT JOIN n USING (m, w))
                   FROM cells LEFT JOIN n USING (m, w) ORDER BY 1, 2""")
    assert len(ok) == 2 and ok[0][2] != ok[1][2] and ok[0][3] == pytest.approx(ok[1][3])    # (January, 26 January) and (February, 26 January)


def test_the_lifecycle_of_a_week(check):
    """Refunds by week and lifecycle_week (PostHog's lifecycle): new in the customer's first week, returning when the
    customer has an order (any, not only a refund: the filters do not change who was active) in the week before, else
    resurrecting; a row before the customer's first order has none."""
    check({"measures": ["buyers", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-03-01", "2026-03-31"],
           "filters": {"status": "refunded"}, "as_of": "2026-04-30", "fill": False},
          f"""WITH a AS (SELECT DISTINCT customer_id, {W.format('order_date')} AS w FROM orders WHERE order_date <= DATE '2026-04-30'),
                  x AS (SELECT {W.format('o.order_date')} AS w, o.customer_id, o.amount,
                               CASE WHEN c.first_order_date IS NULL OR o.order_date < c.first_order_date THEN NULL
                                    WHEN {W.format('o.order_date')} = {W.format('c.first_order_date')} THEN 'new'
                                    WHEN EXISTS (SELECT 1 FROM a WHERE a.customer_id = o.customer_id AND a.w = {W.format('o.order_date')} - 7) THEN 'returning'
                                    ELSE 'resurrecting' END AS s
                        FROM orders o LEFT JOIN customers c USING (customer_id)
                        WHERE o.status = 'refunded' AND o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31')
             SELECT w, s, count(DISTINCT customer_id), sum(amount) FROM x GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""")


def test_dormant_customers_are_those_of_the_period_before_who_did_not_return(check):
    """Dormant (PostHog): customers with orders in the week before and none in this one. In the returning row of a week,
    buyers of the week before (all of them, @total(lifecycle_week)) minus this week's returning buyers."""
    check({"measures": ["buyers", "dormant"], "by": ["week", "lifecycle_week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-04-30",
           "fill": False, "formulas": {"dormant": "buyers@shift(-1, week)@total(lifecycle_week) - buyers"}},
          f"""WITH a AS (SELECT DISTINCT customer_id, {W.format('order_date')} AS w FROM orders),
                  c AS (SELECT customer_id, {W.format('first_order_date')} AS f, first_order_date FROM customers),
                  x AS (SELECT a.w, a.customer_id, CASE WHEN c.f IS NULL THEN NULL WHEN a.w = c.f THEN 'new'
                               WHEN EXISTS (SELECT 1 FROM a b WHERE b.customer_id = a.customer_id AND b.w = a.w - 7) THEN 'returning'
                               ELSE 'resurrecting' END AS s
                        FROM a LEFT JOIN c USING (customer_id) WHERE a.w BETWEEN DATE '2026-03-02' AND DATE '2026-03-23'),
                  g AS (SELECT w, s, count(*) AS n FROM x GROUP BY 1, 2)
             SELECT w, s, n, (SELECT count(*) FROM a WHERE a.w = g.w - 7) - n FROM g ORDER BY 1, 2 NULLS LAST""")


def test_dormant_rows_of_the_lifecycle(check, engine):
    """A filter on the lifecycle key that lets `dormant` through (22 Dec 2026) makes the answer carry the rows of the
    dormant entities: active in the period before and not in this one. A dormant row is one row per dormant entity, the
    entity in its columns and every other column empty: buyers and orders (a count and a count of the entity) count the
    entities, revenue (a sum of empty values) is empty. The subtotal row of a week is the request without the lifecycle
    key: its filter cuts the fact's rows, and no dormant row is formed there."""
    check({"measures": ["buyers", "orders", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-03-02", "2026-03-29"], "as_of": "2026-04-30",
           "filters": {"lifecycle_week": {"in": ["returning", "dormant"]}}, "fill": False, "subtotals": True},
          """WITH ord AS (SELECT customer_id, CAST(order_date AS DATE) AS d, amount FROM orders WHERE order_date <= DATE '2026-04-30'),
                  a AS (SELECT DISTINCT customer_id, CAST(date_trunc('week', d) AS DATE) AS w FROM ord),
                  c AS (SELECT customer_id, CAST(date_trunc('week', first_order_date) AS DATE) AS fw FROM customers),
                  r AS (SELECT CAST(date_trunc('week', o.d) AS DATE) AS w, count(DISTINCT o.customer_id) AS b, count(*) AS n, sum(o.amount) AS r
                        FROM ord o JOIN c ON c.customer_id = o.customer_id
                        WHERE CAST(date_trunc('week', o.d) AS DATE) BETWEEN DATE '2026-03-02' AND DATE '2026-03-29'
                          AND CAST(date_trunc('week', o.d) AS DATE) > c.fw
                          AND EXISTS (SELECT 1 FROM a p WHERE p.customer_id = o.customer_id AND p.w = CAST(date_trunc('week', o.d) AS DATE) - 7)
                        GROUP BY 1),
                  dm AS (SELECT p.w + 7 AS w, count(*) AS n FROM a p JOIN c USING (customer_id)
                         WHERE p.w >= c.fw AND p.w + 7 <= DATE '2026-04-30'
                           AND NOT EXISTS (SELECT 1 FROM a q WHERE q.customer_id = p.customer_id AND q.w = p.w + 7) GROUP BY 1)
             SELECT w, 'dormant', n, n, NULL, FALSE FROM dm WHERE w BETWEEN DATE '2026-03-02' AND DATE '2026-03-29'
             UNION ALL SELECT w, 'returning', b, n, r, FALSE FROM r WHERE w BETWEEN DATE '2026-03-02' AND DATE '2026-03-29'
             UNION ALL SELECT w, NULL, b, n, r, TRUE FROM r WHERE w BETWEEN DATE '2026-03-02' AND DATE '2026-03-29' ORDER BY 1, 2""")
    # fill: the first week of the data has no dormant entity (no period before it): its dormant row is 0 for the counts;
    # a week without a new customer has that row too (0); every period of `period` has the four values found
    check({"measures": ["buyers", "orders", "revenue"], "by": ["week", "lifecycle_week"], "period": ["2026-01-01", "2026-02-15"], "as_of": "2026-02-20",
           "filters": {"lifecycle_week": ["new", "returning", "resurrecting", "dormant"]}},
          """WITH ord AS (SELECT customer_id, CAST(order_date AS DATE) AS d, amount, CAST(date_trunc('week', CAST(order_date AS DATE)) AS DATE) AS w
                        FROM orders WHERE order_date <= DATE '2026-02-20'),
                  a AS (SELECT DISTINCT customer_id, w FROM ord),
                  c AS (SELECT customer_id, first_order_date AS f, CAST(date_trunc('week', first_order_date) AS DATE) AS fw FROM customers),
                  x AS (SELECT o.w, o.customer_id, o.amount,
                               CASE WHEN o.d < c.f THEN NULL WHEN o.w = c.fw THEN 'new'
                                    WHEN EXISTS (SELECT 1 FROM a p WHERE p.customer_id = o.customer_id AND p.w = o.w - 7) THEN 'returning'
                                    ELSE 'resurrecting' END AS s
                        FROM ord o LEFT JOIN c USING (customer_id) WHERE o.d BETWEEN DATE '2026-01-01' AND DATE '2026-02-15'),
                  g AS (SELECT w, s, count(DISTINCT customer_id) AS b, count(*) AS n, coalesce(sum(amount), 0) AS r FROM x
                        WHERE s IS NOT NULL GROUP BY 1, 2),
                  dm AS (SELECT p.w + 7 AS w, count(*) AS n FROM a p JOIN c USING (customer_id)
                         WHERE p.w >= c.fw AND p.w + 7 <= DATE '2026-02-20'
                           AND NOT EXISTS (SELECT 1 FROM a q WHERE q.customer_id = p.customer_id AND q.w = p.w + 7) GROUP BY 1),
                  allx AS (SELECT w, s, b, n, r FROM g UNION ALL SELECT w, 'dormant', n, n, NULL FROM dm
                           WHERE w BETWEEN DATE '2026-01-01' AND DATE '2026-02-15'),
                  cells AS (SELECT ws.w, vs.s FROM (SELECT DISTINCT CAST(date_trunc('week', CAST(unnest(generate_series(
                                  DATE '2026-01-01', DATE '2026-02-15', INTERVAL 1 DAY)) AS DATE)) AS DATE) AS w) ws
                            CROSS JOIN (SELECT DISTINCT s FROM allx) vs)
             SELECT c.w, c.s, coalesce(a.b, 0), coalesce(a.n, 0), CASE WHEN a.w IS NULL THEN 0::DOUBLE ELSE a.r END
             FROM cells c LEFT JOIN allx a ON a.w = c.w AND a.s = c.s ORDER BY 1, 2""")
    # a period cut by `period` keeps its dormant rows (March 5-25: the month of its days), the dormant entities being
    # those active in all of February and in no day of March up to as_of; returning counts the rows of March 5-25;
    # buyers@total(lifecycle_month) forms no dormant row of its own: it is the month's value over the fact's rows (the
    # filter keeps the returning ones), the same in the dormant row and in the returning one
    check({"measures": ["buyers", "orders", "revenue", "buyers@total(lifecycle_month)"], "by": ["month", "lifecycle_month"],
           "period": ["2026-03-05", "2026-03-25"], "as_of": "2026-04-30", "filters": {"lifecycle_month": {"in": ["returning", "dormant"]}}},
          """WITH ord AS (SELECT customer_id, CAST(order_date AS DATE) AS d, amount FROM orders WHERE order_date <= DATE '2026-04-30'),
                  feb AS (SELECT DISTINCT customer_id FROM ord WHERE d BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'),
                  mar AS (SELECT DISTINCT customer_id FROM ord WHERE d BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                  r AS (SELECT count(DISTINCT o.customer_id) AS b, count(*) AS n, sum(o.amount) AS v FROM ord o JOIN feb USING (customer_id)
                        WHERE o.d BETWEEN DATE '2026-03-05' AND DATE '2026-03-25'),
                  dm AS (SELECT count(*) AS n FROM feb JOIN customers c USING (customer_id)
                         WHERE c.first_order_date < DATE '2026-03-01' AND customer_id NOT IN (SELECT customer_id FROM mar))
             SELECT DATE '2026-03-01', 'dormant', dm.n, dm.n, CAST(NULL AS DOUBLE), r.b FROM dm, r
             UNION ALL SELECT DATE '2026-03-01', 'returning', r.b, r.n, r.v, r.b FROM r ORDER BY 2""")
    # as_of on the first day of a period: the month that starts on as_of has its dormant rows (the entities active in the
    # month before and in no row of the 1st); a period that starts after as_of has none (April)
    check({"measures": ["buyers", "orders", "revenue"], "by": ["month", "lifecycle_month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-03-01",
           "filters": {"lifecycle_month": "dormant"}, "fill": False},
          """WITH ord AS (SELECT customer_id, CAST(order_date AS DATE) AS d FROM orders WHERE order_date <= DATE '2026-03-01'),
                  jan AS (SELECT DISTINCT customer_id FROM ord WHERE d BETWEEN DATE '2026-01-01' AND DATE '2026-01-31'),
                  feb AS (SELECT DISTINCT customer_id FROM ord WHERE d BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'),
                  mar AS (SELECT DISTINCT customer_id FROM ord WHERE d = DATE '2026-03-01')
             SELECT DATE '2026-02-01', 'dormant', count(*), count(*), CAST(NULL AS DOUBLE) FROM jan WHERE customer_id NOT IN (SELECT customer_id FROM feb)
             UNION ALL SELECT DATE '2026-03-01', 'dormant', count(*), count(*), CAST(NULL AS DOUBLE) FROM feb WHERE customer_id NOT IN (SELECT customer_id FROM mar)
             ORDER BY 1""", notes=["DORMANT_SO_FAR"])
    with pytest.raises(QueryError, match="dormant: the filter on lifecycle_month lets dormant through"):
        engine.compile({"measures": ["buyers"], "by": ["lifecycle_month"], "filters": {"lifecycle_month": "dormant"}})
    with pytest.raises(QueryError, match="dormant: the filter on lifecycle_month lets dormant through"):
        engine.compile({"measures": ["buyers"], "by": ["country"], "filters": {"lifecycle_month": "dormant"}})
    with pytest.raises(QueryError, match="is one of new, returning, resurrecting, dormant"):
        engine.compile({"measures": ["buyers"], "by": ["week", "lifecycle_week"], "filters": {"lifecycle_week": "dormantt"}})
    with pytest.raises(QueryError, match="is not broken down by lifecycle_month"):       # a fact of intervals: no lifecycle key
        engine.compile({"measures": ["subscribers"], "by": ["month"], "filters": {"lifecycle_month": "returning"}})
    # a filter of the lifecycle that does not let `dormant` through makes no dormant row, and does not need its period key
    assert engine.compile({"measures": ["buyers"], "by": ["country"], "filters": {"lifecycle_month": ["new", "returning"]}})


def test_the_lifecycle_needs_rows_on_dates(engine):
    """A fact of intervals is not broken down by the lifecycle (refused, not built); ad spend has no customer: empty, with
    a note; the keys are in the catalog and reserved."""
    with pytest.raises(QueryError, match="is not broken down by lifecycle_month"):
        engine.compile({"measures": ["subscribers"], "by": ["month", "lifecycle_month"]})
    assert any(n.code == "NO_LINK" for n in engine.compile({"measures": ["revenue", "spend"], "by": ["lifecycle_month"]}).notes)
    assert {"lifecycle_week", "lifecycle_month"} <= set(engine.catalog()["calendar"])


def test_a_dormant_row_of_an_unfinished_period_says_so(engine, con):
    """On the 5th of March the customers of February not back yet are many more than those who stay away all of March: the
    dormant row of a period not over by as_of carries a note, and that of a finished one does not (22 Dec 2026)."""
    body = {"measures": ["buyers"], "by": ["month", "lifecycle_month"], "period": ["2026-02-01", "2026-03-31"],
            "filters": {"lifecycle_month": ["returning", "dormant"]}}

    def dormant(as_of, **more):
        r = engine.run({**body, "as_of": as_of, **more}, con)
        return ({row[0]: row[2] for row in r.rows if row[1] == "dormant"}.get(dt.date(2026, 3, 1)),
                [n for n in r.notes if n.code == "DORMANT_SO_FAR"])
    early, said = dormant("2026-03-05")
    final, silent = dormant("2026-03-31")
    assert early > final > 0
    assert len(said) == 1 and said[0].startswith("buyers: the month of 2026-03-01 is not over by as_of, 2026-03-05") and "until 2026-03-31" in said[0]
    assert not silent
    assert not dormant("2026-03-05", period=["2026-01-01", "2026-02-28"])[1]              # the unfinished month is not asked for
    assert not dormant("2026-03-05", period=["2026-03-10", "2026-03-31"])[1]              # nor known at all: the row is empty
    assert not dormant("2026-03-05", filters={"lifecycle_month": ["new", "returning"]})[1]
