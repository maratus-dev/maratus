"""Forecasts along a date (docs/design/forecasts.md): each compared with SQL written by hand in DuckDB, the line with SQL's
regr_slope and regr_intercept, smoothing with a recursive CTE that runs the recursion row by row (the engine writes
closed forms of the weights instead)."""
from __future__ import annotations

import pytest

from maratus import QueryError

M = "CAST(date_trunc('month', {}) AS DATE)"
W = "CAST(date_trunc('week', {}) AS DATE)"
T90_1, T95_1, T95_93 = 6.313751514675043, 12.706204736174707, 1.9858018143458     # Student's t (tables): 90 % and 95 %, 1 and 93 degrees of freedom


def test_a_line_through_the_complete_months_carried_three_months_forward(check, engine):
    """forecast(x, 3, linear): the least-squares line through January to March (April is not complete as of 10 April:
    its actual value is a part of a month, so it is forecast, as Tableau leaves out the last period by default), for
    each country, at April, May and June; the rows of May and June are added past `period` (revenue counts the days of
    `period` only: empty there, after as_of), and is_forecast marks those rows. The bounds are the prediction interval of a new value, t * s * sqrt(1 + 1/n + (x - mean x)^2 / Sxx)."""
    got = check({"formulas": {"fc": "forecast(revenue, 3, linear)", "lo": "forecast_low(revenue, 3, linear, 0.9)", "hi": "forecast_high(revenue, 3, linear)"},
                 "measures": ["revenue", "fc", "lo", "hi"], "by": ["month", "country"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-10"},
                f"""WITH r AS (SELECT {M.format('o.order_date')} m, cu.country c, sum(o.amount) v FROM orders o LEFT JOIN customers cu USING (customer_id)
                               WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1, 2),
                        s AS (SELECT CAST(range AS DATE) m, k.c, CASE WHEN r.v IS NULL AND range > DATE '2026-04-10' THEN NULL ELSE coalesce(r.v, 0) END v
                              FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH) CROSS JOIN (SELECT DISTINCT c FROM r) k
                              LEFT JOIN r ON r.m = CAST(range AS DATE) AND r.c IS NOT DISTINCT FROM k.c),
                        x AS (SELECT *, row_number() OVER (PARTITION BY c ORDER BY m) x FROM s),
                        f AS (SELECT c, regr_slope(v, x) b, regr_intercept(v, x) a, regr_count(v, x) n, avg(x) mx, regr_sxx(v, x) sxx,
                                     regr_syy(v, x) - regr_sxy(v, x) * regr_sxy(v, x) / regr_sxx(v, x) sse FROM x WHERE m < DATE '2026-04-01' GROUP BY c)
                   SELECT x.m, x.c, x.v, CASE WHEN x.m < DATE '2026-04-01' THEN x.v ELSE a + b * x.x END,
                          CASE WHEN x.m >= DATE '2026-04-01' THEN a + b * x.x - {T90_1} * sqrt(sse / (n - 2)) * sqrt(1 + 1 / n + (x.x - mx) ^ 2 / sxx) END,
                          CASE WHEN x.m >= DATE '2026-04-01' THEN a + b * x.x + {T95_1} * sqrt(sse / (n - 2)) * sqrt(1 + 1 / n + (x.x - mx) ^ 2 / sxx) END,
                          x.m >= DATE '2026-04-01'
                   FROM x LEFT JOIN f ON f.c IS NOT DISTINCT FROM x.c ORDER BY x.m, x.c NULLS LAST""", notes=5)
    assert len(got) == 6 * 4                       # January to June, four countries (one empty)
    compiled = engine.compile({"formulas": {"fc": "forecast(revenue, 3, linear)"}, "measures": ["fc"], "by": ["month"],
                               "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-10"})
    assert compiled.columns == ("month", "fc", "is_forecast") and compiled.period[1].isoformat() == "2026-04-30"
    assert [n.code for n in compiled.notes] == ["FORECAST", "AFTER_AS_OF", "FORECAST"], compiled.notes


def test_the_interval_of_a_long_series_reads_the_series_of_t(check):
    """By day over 95 days fitted (93 degrees of freedom), past the values of Student's t written out (60): the bound
    still matches t from a table."""
    check({"formulas": {"hi": "forecast_high(orders, 5, linear)"}, "measures": ["orders", "hi"], "by": ["day"],
           "period": ["2026-01-01", "2026-04-10"], "as_of": "2026-04-05"},
          f"""WITH s AS (SELECT CAST(range AS DATE) d, (SELECT count(*) FROM orders o WHERE o.order_date = CAST(range AS DATE)) v
                         FROM range(DATE '2026-01-01', DATE '2026-04-11', INTERVAL 1 DAY)),
                  x AS (SELECT *, row_number() OVER (ORDER BY d) x FROM s),
                  f AS (SELECT regr_slope(v, x) b, regr_intercept(v, x) a, regr_count(v, x) n, avg(x) mx, regr_sxx(v, x) sxx,
                               regr_syy(v, x) - regr_sxy(v, x) * regr_sxy(v, x) / regr_sxx(v, x) sse FROM x WHERE d <= DATE '2026-04-05')
              SELECT x.d, CASE WHEN x.d <= DATE '2026-04-05' THEN x.v END, CASE WHEN x.d > DATE '2026-04-05' THEN a + b * x.x + {T95_93} * sqrt(sse / (n - 2)) * sqrt(1 + 1 / n + (x.x - mx) ^ 2 / sxx) END,
                     x.d > DATE '2026-04-05'
              FROM x CROSS JOIN f ORDER BY x.d""", notes=2)


SMOOTHED = """WITH RECURSIVE
    r AS (SELECT {W} w, k.channel c, sum(o.amount) v FROM orders o LEFT JOIN campaigns k USING (campaign_id)
          WHERE o.order_date BETWEEN DATE '2026-01-05' AND DATE '2026-04-30' GROUP BY 1, 2),
    s AS (SELECT CAST(range AS DATE) w, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-05', DATE '2026-04-28', INTERVAL 7 DAY)
          CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.w = CAST(range AS DATE) AND r.c = k.c),
    h AS (SELECT c, v, row_number() OVER (PARTITION BY c ORDER BY w) t, count(*) OVER (PARTITION BY c) n FROM s WHERE w < DATE '2026-04-06'),
    ses(c, t, l) AS (SELECT c, 1, v FROM h WHERE t = 1
                     UNION ALL SELECT h.c, h.t, 0.4 * h.v + 0.6 * ses.l FROM ses JOIN h ON h.c = ses.c AND h.t = ses.t + 1),
    holt(c, t, l, b) AS (SELECT h2.c, 2, h2.v, h2.v - h1.v FROM h h1 JOIN h h2 ON h1.c = h2.c AND h1.t = 1 AND h2.t = 2
                         UNION ALL SELECT h.c, h.t, 0.5 * h.v + 0.5 * (holt.l + holt.b),
                                          0.3 * (0.5 * h.v + 0.5 * (holt.l + holt.b) - holt.l) + 0.7 * holt.b
                         FROM holt JOIN h ON h.c = holt.c AND h.t = holt.t + 1),
    f AS (SELECT h.c, (SELECT avg(v) FROM h h2 WHERE h2.c = h.c AND h2.t > h.n - 3) mv, ses.l sl, holt.l hl, holt.b hb
          FROM h JOIN ses ON ses.c = h.c AND ses.t = h.n JOIN holt ON holt.c = h.c AND holt.t = h.n WHERE h.t = h.n),
    a AS (SELECT s.*, datediff('week', DATE '2026-03-30', s.w) step FROM s)
SELECT * FROM (
    SELECT a.w, a.c, CASE WHEN a.w <= DATE '2026-04-10' THEN a.v END, CASE WHEN a.w < DATE '2026-04-06' THEN a.v WHEN step <= 3 THEN mv END,
           CASE WHEN a.w < DATE '2026-04-06' THEN a.v WHEN step <= 2 THEN sl END,
           CASE WHEN a.w < DATE '2026-04-06' THEN a.v WHEN step <= 3 THEN hl + step * hb END,
           a.w >= DATE '2026-04-06' AND step <= 3, FALSE
    FROM a JOIN f ON f.c = a.c
    UNION ALL SELECT NULL, NULL, sum(v), NULL, NULL, NULL, FALSE, TRUE FROM s)
ORDER BY 8, 1, 2"""


def test_smoothing_and_a_moving_average_carried_forward(check):
    """The average of the last 3 weeks, simple exponential smoothing (alpha 0.4) and Holt's trend (alpha 0.5, beta 0.3),
    each channel's weeks from 5 January to the last complete one as of 10 April (30 March), against the recursions run
    week by week. Each fills its own n weeks (smooth 2, the others 3), the week after them is a row of `period` with
    no forecast; the totals row has none (is_forecast false there)."""
    check({"formulas": {"mv": "forecast(revenue, 3, moving, 3)", "sm": "forecast(revenue, 2, smooth, 0.4)", "ht": "forecast(revenue, 3, holt, 0.5, 0.3)"},
           "measures": ["revenue", "mv", "sm", "ht"], "by": ["week", "channel"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10",
           "totals": True}, SMOOTHED.format(W=W.format("o.order_date")), notes=5)


def test_a_period_without_a_value_is_skipped(check):
    """The average order of refunds is empty on a day without one (3, 5, 6, 8 and 11 January): smoothing goes over the
    days with a value (a day with none is no zero), and a moving average averages the last values there are."""
    check({"formulas": {"sm": "forecast(aov@refunded, 1, smooth, 0.3)", "mv": "forecast(aov@refunded, 1, moving, 6)"},
           "measures": ["aov@refunded", "sm", "mv"], "by": ["day"], "period": ["2026-01-02", "2026-01-20"], "as_of": "2026-01-15"},
          """WITH RECURSIVE
                s AS (SELECT CAST(range AS DATE) d, (SELECT avg(amount) FROM orders o WHERE o.status = 'refunded' AND o.order_date = CAST(range AS DATE)) v
                      FROM range(DATE '2026-01-02', DATE '2026-01-21', INTERVAL 1 DAY)),
                h AS (SELECT v, row_number() OVER (ORDER BY d) t, count(*) OVER () n FROM s WHERE d <= DATE '2026-01-15' AND v IS NOT NULL),
                ses(t, l) AS (SELECT 1, v FROM h WHERE t = 1 UNION ALL SELECT h.t, 0.3 * h.v + 0.7 * ses.l FROM ses JOIN h ON h.t = ses.t + 1)
              SELECT s.d, s.v, CASE WHEN s.d <= DATE '2026-01-15' THEN s.v WHEN s.d = DATE '2026-01-16' THEN (SELECT l FROM ses WHERE t = (SELECT max(t) FROM h)) END,
                     CASE WHEN s.d <= DATE '2026-01-15' THEN s.v WHEN s.d = DATE '2026-01-16' THEN (SELECT avg(v) FROM h WHERE t > n - 6) END,
                     s.d = DATE '2026-01-16'
              FROM s ORDER BY 1""", notes=3)


def test_a_measure_next_to_a_forecast_counts_the_days_of_period_only(check):
    """Found by "alone = together" (9 Dec 2026): the forecast extended `period` to the end of the months it fills, so
    revenue and buyers next to it counted March after the 20th and April, which they do not count alone. The
    forecast adds the rows of March and April; every measure counts 1 January to 20 March: in April, after as_of,
    nothing is counted (empty); the moving average is fitted on January and February."""
    check({"formulas": {"fc": "forecast(orders, 2, moving, 2)"}, "measures": ["revenue", "buyers", "fc"], "by": ["month"],
           "period": ["2026-01-01", "2026-03-20"], "as_of": "2026-03-25"},
          f"""WITH r AS (SELECT {M.format('order_date')} m, sum(amount) v, count(DISTINCT customer_id) b, count(*) n FROM orders
                         WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-20' GROUP BY 1),
                  s AS (SELECT CAST(range AS DATE) m, r.v, r.b, r.n FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 MONTH)
                        LEFT JOIN r ON r.m = CAST(range AS DATE))
              SELECT s.m, s.v, CASE WHEN s.m > DATE '2026-03-25' THEN NULL ELSE coalesce(s.b, 0) END,
                     CASE WHEN s.m < DATE '2026-03-01' THEN s.n ELSE (SELECT avg(n) FROM s WHERE m < DATE '2026-03-01') END,
                     s.m >= DATE '2026-03-01'
              FROM s ORDER BY 1""", notes=3)


def test_a_forecast_starts_after_the_days_counted_not_after_as_of(check):
    """`period` ends on 28 February, as_of is 30 April: the forecast starts in March, after the last day counted, fitted
    on January and February; March and April are rows `fill` adds, where orders is empty, not 0 (the days are not in
    `period`). It fitted those rows as two months without orders, and the line fell below zero in May and June."""
    got = check({"formulas": {"fc": "forecast(orders, 2, linear)"}, "measures": ["orders", "fc"], "by": ["month"],
                 "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30"},
                f"""WITH s AS (SELECT {M.format('order_date')} m, count(*) v FROM orders WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28' GROUP BY 1),
                         a AS (SELECT (SELECT v FROM s WHERE m = DATE '2026-01-01') jan, (SELECT v FROM s WHERE m = DATE '2026-02-01') feb)
                    SELECT CAST(range AS DATE), s.v, CASE WHEN s.v IS NOT NULL THEN s.v ELSE feb + (feb - jan) * (month(range) - 2) END, s.v IS NULL
                    FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 MONTH) CROSS JOIN a LEFT JOIN s ON s.m = CAST(range AS DATE) ORDER BY 1""", notes=3)
    assert [r[3] for r in got] == [False, False, True, True]


def test_a_forecast_fits_the_whole_periods_only(check):
    """`period` starts on 15 January, as_of is 30 April: January holds 17 days of `period`, a part of a month, and is
    not fitted (the line through February, March and April starts in May); its score is empty, and it is not among the
    three months a score reads: April's has no three whole months before it."""
    got = check({"formulas": {"fc": "forecast(orders, 2, linear)", "z": "zscore(orders, 3)", "z2": "zscore(orders, 2)"}, "measures": ["orders", "fc", "z", "z2"],
                 "by": ["month"], "period": ["2026-01-15", "2026-04-30"], "as_of": "2026-04-30"},
                f"""WITH s AS (SELECT {M.format('order_date')} m, count(*) v FROM orders WHERE order_date BETWEEN DATE '2026-01-15' AND DATE '2026-04-30' GROUP BY 1),
                         x AS (SELECT CAST(range AS DATE) m, s.v, row_number() OVER (ORDER BY range) x
                               FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH) LEFT JOIN s ON s.m = CAST(range AS DATE)),
                         f AS (SELECT regr_slope(v, x) b, regr_intercept(v, x) a FROM x WHERE m BETWEEN DATE '2026-02-01' AND DATE '2026-04-01'),
                         z AS (SELECT (max(v) FILTER (WHERE x = 4) - avg(v) FILTER (WHERE x IN (2, 3))) / stddev_samp(v) FILTER (WHERE x IN (2, 3)) z FROM x)
                    SELECT x.m, x.v, CASE WHEN x.m <= DATE '2026-04-01' THEN x.v ELSE a + b * x.x END, NULL, CASE WHEN x.x = 4 THEN z.z END, x.m > DATE '2026-04-01'
                    FROM x CROSS JOIN f CROSS JOIN z ORDER BY 1""", notes=5)
    assert got[3][4] is not None and got[0][1] is not None


def test_a_forecast_of_a_nested_measure_shifted_forward_fits_the_months_it_has_read_whole(check):
    """avg_aov a month forward (the row of January shows February) as of 15 March: the row of February shows March,
    which is not over, so it is not whole though February is; the last value carried forward (a moving average of one)
    is January's row, February's customers, and not the part of March there is. For a nested measure as for any other."""
    month = "CAST(date_trunc('month', {}) AS DATE)"
    check({"formulas": {"f": "forecast(avg_aov@shift(1, month), 1, moving, 1)"}, "measures": ["avg_aov@shift(1, month)", "f"], "by": ["month"],
           "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-03-15"},
          f"""WITH v AS (SELECT {month.format("order_date - INTERVAL 1 MONTH")} m, customer_id, sum(amount) / count(*) r FROM orders
                         WHERE order_date >= DATE '2026-02-01' AND order_date - INTERVAL 1 MONTH <= DATE '2026-03-15' GROUP BY 1, 2),
                   a AS (SELECT m, avg(r) v FROM v GROUP BY 1),
                   d AS (SELECT CAST(range AS DATE) m FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 MONTH))
              SELECT d.m, a.v, CASE WHEN d.m = DATE '2026-03-01' THEN (SELECT v FROM a WHERE m = DATE '2026-01-01') ELSE a.v END, d.m = DATE '2026-03-01'
              FROM d LEFT JOIN a USING (m) ORDER BY 1""", notes=["AFTER_AS_OF", "AFTER_AS_OF", "FORECAST"])   # April, a row `fill` adds: nested too (R1, 10)


def test_a_forecast_of_a_life_window_fits_the_cohorts_that_lived_it(check):
    """revenue@D30 by month as of 30 April: the cohorts up to 1 April have lived 30 days, so April's value counts one day
    of cohorts (complete() is false there). The forecast starts in April, the average of February and March, where it
    took April's part of a month for a whole one; the score of April is empty."""
    got = check({"formulas": {"fc": "forecast(revenue@D30, 2, moving, 2)", "z": "zscore(revenue@D30, 2)", "done": "complete(revenue@D30)"},
                 "measures": ["revenue@D30", "fc", "z", "done"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30"},
                f"""WITH s AS (SELECT {M.format('c.first_order_date')} m, sum(o.amount) v FROM customers c JOIN orders o USING (customer_id)
                               WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-01' AND o.order_date - c.first_order_date < 30 GROUP BY 1),
                         x AS (SELECT CAST(range AS DATE) m, s.v FROM range(DATE '2026-01-01', DATE '2026-06-01', INTERVAL 1 MONTH) LEFT JOIN s ON s.m = CAST(range AS DATE)),
                         a AS (SELECT avg(v) FILTER (WHERE m IN (DATE '2026-02-01', DATE '2026-03-01')) fc,
                                      (max(v) FILTER (WHERE m = DATE '2026-03-01') - avg(v) FILTER (WHERE m < DATE '2026-03-01'))
                                      / stddev_samp(v) FILTER (WHERE m < DATE '2026-03-01') z FROM x)
                    SELECT x.m, x.v, CASE WHEN x.m < DATE '2026-04-01' THEN x.v ELSE a.fc END, CASE WHEN x.m = DATE '2026-03-01' THEN a.z END,
                           x.m < DATE '2026-04-01', x.m >= DATE '2026-04-01'
                    FROM x CROSS JOIN a ORDER BY 1""", notes=5)
    assert got[3][1] is not None and got[3][2] != pytest.approx(got[3][1])


@pytest.mark.parametrize("query, message", [
    ({"formulas": {"f": "forecast(revenue, 3)"}, "by": ["month"]}, "method one of moving, smooth, holt, winters, winters_mul, linear"),
    ({"formulas": {"f": "forecast(revenue, 0, linear)"}, "by": ["month"]}, r"n the periods ahead \(1 to 1000\)"),
    ({"formulas": {"f": "forecast(revenue, 3, holt, 0.5)"}, "by": ["month"]}, "holt, alpha, beta"),
    ({"formulas": {"f": "forecast(revenue, 3, smooth, 1.5)"}, "by": ["month"]}, "between 0 and 1"),
    ({"formulas": {"f": "forecast(revenue, 3, moving, 2.5)"}, "by": ["month"]}, "whole number"),
    ({"formulas": {"f": "forecast_low(revenue, 3, moving, 2)"}, "by": ["month"]}, "no prediction interval for a moving average"),
    ({"formulas": {"f": "forecast_high(revenue, 3, linear, 0.42)"}, "by": ["month"]}, "level of the interval"),
    ({"formulas": {"f": "forecast(revenue, 3, linear)"}, "by": ["country"]}, "goes along a date key"),
    ({"formulas": {"f": "forecast(revenue, 3, linear)"}, "by": ["cohort_month"]}, "not a date of the rows"),
    ({"formulas": {"f": "forecast(revenue, 3, linear)"}, "by": ["month"], "period": None}, "give a `period`"),
    ({"formulas": {"f": "forecast(revenue, 3, linear)"}, "by": ["month"], "fill": False}, "not with \"fill\": false"),
    ({"formulas": {"f": "forecast(running(revenue), 3, linear)"}, "by": ["month"]}, "without running"),
])
def test_forecasts_refused_with_what_to_do(engine, query, message):
    q = {"measures": ["f"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-10", **query}
    if q["period"] is None:
        del q["period"]
    with pytest.raises(QueryError, match=message):
        engine.compile(q)
