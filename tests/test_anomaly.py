"""Anomalies over a window (docs/design/anomalies.md): each compared with SQL written by hand in DuckDB, the rows before a
day found by a join on the dates, the median and the median absolute deviation by DuckDB's own `median` and `mad`."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest

from maratus import Engine, QueryError, build

SCALE = 1.482602218505602        # 1 / the normal distribution's quantile 0.75


def test_a_z_score_against_the_days_before_and_a_flag_beyond_a_threshold(check):
    """zscore(x, 5): x minus the mean of the 5 days before it (not the day itself), over their sample standard deviation,
    for each country; empty while fewer than 5 days are behind it (the first days of `period`) and where they do not
    vary (refunds are rare: five days without one). anomaly(x, 5, 1.5) is true where that is beyond 1.5 either way;
    `having` on the flag keeps those rows."""
    query = {"formulas": {"z": "zscore(orders@refunded, 5)", "a": "anomaly(orders@refunded, 5, 1.5)"},
             "measures": ["orders@refunded", "z", "a"], "by": ["day", "country"], "period": ["2026-01-02", "2026-01-25"], "as_of": "2026-04-10"}
    sql = """WITH r AS (SELECT o.order_date d, cu.country c, count(*) v FROM orders o LEFT JOIN customers cu USING (customer_id)
                        WHERE o.status = 'refunded' AND o.order_date BETWEEN DATE '2026-01-02' AND DATE '2026-01-25' GROUP BY 1, 2),
                  s AS (SELECT CAST(range AS DATE) d, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-02', DATE '2026-01-26', INTERVAL 1 DAY)
                        CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.d = CAST(range AS DATE) AND r.c IS NOT DISTINCT FROM k.c),
                  w AS (SELECT a.d, a.c, a.v, count(b.v) n, avg(b.v) m, stddev_samp(b.v) s, max(b.v) > min(b.v) varies
                        FROM s a LEFT JOIN s b ON b.c IS NOT DISTINCT FROM a.c AND b.d BETWEEN a.d - 5 AND a.d - 1 GROUP BY a.d, a.c, a.v)
             SELECT d, c, v, CASE WHEN n = 5 AND varies THEN (v - m) / s END, CASE WHEN n = 5 AND varies THEN abs((v - m) / s) > 1.5 END
             FROM w {where} ORDER BY d, c NULLS LAST"""
    got = check(query, sql.format(where=""), notes=2)
    assert {r[4] for r in got} == {True, False, None}
    check({**query, "having": {"a": True}}, sql.format(where="WHERE n = 5 AND varies AND abs((v - m) / s) > 1.5"), notes=2)


def test_a_score_equal_to_the_threshold_is_no_anomaly():
    """5, 6, 5, 5, 5, 6 a day. The sixth against the four before it (6, 5, 5, 5): mean 5.25, sample deviation 0.5, so its score is exactly 1.5, not beyond
    1.5. DuckDB's window computed 1.5000000000000004 from the doubles, and the flag was true (found by a drawn request, 26 Dec 2026)."""
    con = duckdb.connect()
    con.execute("CREATE TABLE sold AS SELECT DATE '2026-01-01' + CAST(i AS INTEGER) AS day, n FROM (VALUES (0, 5), (1, 6), (2, 5), (3, 5), (4, 5), (5, 6)) t(i, n)")
    engine = Engine(build({"facts": {"sold": {"table": "sold", "date": "day"}}, "measures": {"n": {"fact": "sold", "agg": "sum", "expr": "n"}}}), con=con)
    formulas = {"up": "anomaly(n, 4, 1.5, above)", "both": "anomaly(n, 4, 1.5)", "less": "anomaly(n, 4, 1.49)", "z": "zscore(n, 4)"}
    rows = engine.run({"measures": ["n", *formulas], "formulas": formulas, "by": ["day"], "period": ["2026-01-01", "2026-01-06"], "as_of": "2026-01-06"}).rows
    assert rows[-1][:5] == (dt.date(2026, 1, 6), 6, False, False, True) and rows[-1][5] == pytest.approx(1.5)
    assert rows[-2][2:] == (False, False, False, pytest.approx(-0.5))                                             # 5 against 5, 6, 5, 5


def test_a_robust_score_from_the_median_and_its_absolute_deviation(check):
    """zscore(x, 7, mad): x minus the median of the 7 days before it, over 1.4826 times their median absolute deviation
    (the median of the distances from that median), for each channel: an outlier in the window moves neither, as it
    moves the mean and the deviation. The totals row has none (is no series)."""
    check({"formulas": {"z": "zscore(orders, 7, mad)", "a": "anomaly(orders, 7, 2.5, mad)", "plain": "zscore(orders, 7)"},
           "measures": ["orders", "z", "a", "plain"], "by": ["day", "channel"], "period": ["2026-01-02", "2026-02-10"], "as_of": "2026-04-10",
           "totals": True},
          f"""WITH r AS (SELECT o.order_date d, k.channel c, count(*) v FROM orders o LEFT JOIN campaigns k USING (campaign_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-02' AND DATE '2026-02-10' GROUP BY 1, 2),
                   s AS (SELECT CAST(range AS DATE) d, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-02', DATE '2026-02-11', INTERVAL 1 DAY)
                         CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.d = CAST(range AS DATE) AND r.c IS NOT DISTINCT FROM k.c),
                   w AS (SELECT a.d, a.c, a.v, count(b.v) n, median(b.v) m, mad(b.v) dev, avg(b.v) mean, stddev_samp(b.v) s
                         FROM s a LEFT JOIN s b ON b.c IS NOT DISTINCT FROM a.c AND b.d BETWEEN a.d - 7 AND a.d - 1 GROUP BY a.d, a.c, a.v)
              SELECT * FROM (
                  SELECT d, c, v, CASE WHEN n = 7 THEN (v - m) / nullif({SCALE} * dev, 0) END,
                         CASE WHEN n = 7 AND dev > 0 THEN abs(v - m) / ({SCALE} * dev) > 2.5 END, CASE WHEN n = 7 THEN (v - mean) / nullif(s, 0) END, FALSE t
                  FROM w
                  UNION ALL SELECT NULL, NULL, sum(v), NULL, NULL, NULL, TRUE FROM s)
              ORDER BY t, d, c NULLS LAST""", notes=4)


def test_a_band_for_a_chart_and_a_flag_on_one_side(check):
    """expected(x, 5), expected_low(x, 5, 1.5) and expected_high(x, 5, 1.5): the mean of the 5 days before, minus and
    plus 1.5 sample standard deviations, the band of anomaly(x, 5, 1.5): a value exactly where the flag has one (5 days
    behind, varying, x known), so that the flag is true exactly outside the band. anomaly(x, 5, 1.5, above) is true only
    above it, (x, 5, 1.5, below) only below; the data has days on both sides (a two-sided flag would be true on both)."""
    query = {"formulas": {"mid": "expected(orders, 5)", "lo": "expected_low(orders, 5, 1.5)", "hi": "expected_high(orders, 5, 1.5)",
                          "up": "anomaly(orders, 5, 1.5, above)", "down": "anomaly(orders, 5, 1.5, below)"},
             "measures": ["orders", "mid", "lo", "hi", "up", "down"], "by": ["day", "country"], "period": ["2026-01-02", "2026-02-25"],
             "as_of": "2026-04-10"}
    sql = """WITH r AS (SELECT o.order_date d, cu.country c, count(*) v FROM orders o LEFT JOIN customers cu USING (customer_id)
                        WHERE o.order_date BETWEEN DATE '2026-01-02' AND DATE '2026-02-25' GROUP BY 1, 2),
                  s AS (SELECT CAST(range AS DATE) d, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-02', DATE '2026-02-26', INTERVAL 1 DAY)
                        CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.d = CAST(range AS DATE) AND r.c IS NOT DISTINCT FROM k.c),
                  w AS (SELECT a.d, a.c, a.v, count(b.v) = 5 AND max(b.v) > min(b.v) ok, avg(b.v) m, stddev_samp(b.v) s
                        FROM s a LEFT JOIN s b ON b.c IS NOT DISTINCT FROM a.c AND b.d BETWEEN a.d - 5 AND a.d - 1 GROUP BY a.d, a.c, a.v)
             SELECT d, c, v, CASE WHEN ok THEN m END, CASE WHEN ok THEN m - 1.5 * s END, CASE WHEN ok THEN m + 1.5 * s END,
                    CASE WHEN ok THEN (v - m) / s > 1.5 END, CASE WHEN ok THEN (v - m) / s < -1.5 END
             FROM w ORDER BY d, c NULLS LAST"""
    got = check(query, sql, notes=5)
    assert {r[6] for r in got} == {True, False, None} and {r[7] for r in got} == {True, False, None}
    assert all((r[2] > r[5]) == r[6] and (r[2] < r[4]) == r[7] for r in got if r[3] is not None)


def test_a_robust_band_from_the_median(check):
    """expected(x, 7, mad) and its bounds: the median of the 7 days before, minus and plus k times 1.4826 times their
    median absolute deviation, by week; empty where that deviation is 0 (the robust flag is empty there too). The flag
    below is true only under the band."""
    check({"formulas": {"mid": "expected(orders, 7, mad)", "lo": "expected_low(orders, 7, 2, mad)", "hi": "expected_high(orders, 7, 2, mad)",
                        "a": "anomaly(orders, 7, 2, mad, below)"},
           "measures": ["orders", "mid", "lo", "hi", "a"], "by": ["week"], "period": ["2026-01-05", "2026-04-05"], "as_of": "2026-04-10"},
          f"""WITH s AS (SELECT CAST(range AS DATE) d, (SELECT count(*) FROM orders o WHERE o.order_date BETWEEN CAST(range AS DATE) AND CAST(range AS DATE) + 6) v
                         FROM range(DATE '2026-01-05', DATE '2026-04-06', INTERVAL 7 DAY)),
                   w AS (SELECT a.d, a.v, count(b.v) = 7 AND mad(b.v) > 0 ok, median(b.v) m, mad(b.v) dev
                         FROM s a LEFT JOIN s b ON b.d BETWEEN a.d - 49 AND a.d - 7 GROUP BY a.d, a.v)
              SELECT d, v, CASE WHEN ok THEN m END, CASE WHEN ok THEN m - 2 * {SCALE} * dev END, CASE WHEN ok THEN m + 2 * {SCALE} * dev END,
                     CASE WHEN ok THEN (v - m) / ({SCALE} * dev) < -2 END
              FROM w ORDER BY d""", notes=4)


@pytest.mark.parametrize("formula, message", [
    ("zscore(orders, 1)", r"n the rows before \(2 to 1000\)"),
    ("zscore(orders, 7, 3)", "zscore\\(x, n\\[, mad\\]\\)"),
    ("anomaly(orders, 7)", "k the threshold"),
    ("anomaly(orders, 7, 0)", "a number above 0"),
    ("anomaly(orders, 7, 2, median)", "k the threshold"),
    ("zscore(running(orders), 7)", "without running"),
    ("anomaly(orders, 7, 2, above, below)", "above or below for one side only"),
    ("anomaly(orders, 7, 2, above, above)", "above or below for one side only"),
    ("zscore(orders, 7, above)", "zscore\\(x, n\\[, mad\\]\\)"),
    ("expected(orders, 7, 2)", "expected\\(x, n\\[, mad\\]\\)"),
    ("expected_low(orders, 7)", "k the threshold"),
    ("expected_high(orders, 7, 2, below)", "expected_high\\(x, n, k\\[, mad\\]\\)"),
])
def test_anomalies_refused_with_what_to_do(engine, formula, message):
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["day"], "period": ["2026-01-02", "2026-01-25"], "as_of": "2026-04-10"})


def test_an_anomaly_goes_along_a_date_or_a_step(engine):
    with pytest.raises(QueryError, match="goes along a date"):
        engine.compile({"formulas": {"f": "zscore(orders, 7)"}, "measures": ["f"], "by": ["country"], "as_of": "2026-04-10"})
