"""`@parallel(n, unit)`: the whole periods a row's days move to (DAX's PARALLELPERIOD, MetricFlow's offset to a grain
read whole, Looker's period over period without `value_to_date`), next to `@shift(n, unit)`, which moves the same days
(DAX's DATEADD). As of 10 March, March by `@shift(-1, month)` reads 1-10 February, by `@parallel(-1, month)` the whole of
February; a state reads the close of February, not 10 February. Every engine test compares with SQL written by hand
against the raw tables."""
from __future__ import annotations

import pytest

AS_OF = "2026-03-10"
HELD = "s.started_on <= DATE '{d}' AND (s.ended_on IS NULL OR s.ended_on > DATE '{d}')"     # a subscription held at the end of d


def _held(con, day: str, what: str = "count(DISTINCT s.customer_id)") -> int:
    return con.execute(f"SELECT {what} FROM subscriptions s WHERE {HELD.format(d=day)}").fetchone()[0]


def test_the_data_tells_the_whole_month_from_its_days(con):
    """February's orders after the 10th, and subscriptions that start or end in February after the 10th: a shift and a
    whole period differ."""
    late, moved = con.execute("""SELECT count(*) FILTER (WHERE order_date BETWEEN DATE '2026-02-11' AND DATE '2026-02-28'),
                                        (SELECT count(*) FROM subscriptions WHERE started_on BETWEEN DATE '2026-02-11' AND DATE '2026-02-28'
                                                                               OR ended_on BETWEEN DATE '2026-02-12' AND DATE '2026-03-01')
                                 FROM orders""").fetchone()
    assert late > 100 and moved > 5
    assert _held(con, "2026-02-28") != _held(con, "2026-02-10")


def test_events_by_month_read_the_whole_previous_month(check):
    """March, cut by as_of on the 10th, reads the whole of February with @parallel, 1-10 February with @shift; a whole
    month (February) reads the whole of January either way."""
    check({"measures": ["orders@parallel(-1, month)", "orders@shift(-1, month)", "revenue@parallel(-1, month)"], "by": ["month"], "as_of": AS_OF},
          """SELECT m, count(*) FILTER (WHERE date_trunc('month', order_date) = m - INTERVAL 1 MONTH),
                    count(*) FILTER (WHERE order_date BETWEEN m - INTERVAL 1 MONTH AND least(m + INTERVAL 1 MONTH - INTERVAL 1 DAY, DATE '2026-03-10') - INTERVAL 1 MONTH
                                     OR m = DATE '2026-02-01' AND date_trunc('month', order_date) = DATE '2026-01-01'),
                    coalesce(sum(amount) FILTER (WHERE date_trunc('month', order_date) = m - INTERVAL 1 MONTH), 0)
             FROM orders, (VALUES (DATE '2026-02-01'), (DATE '2026-03-01')) v(m) GROUP BY 1 ORDER BY 1""")


def test_a_quarter_cut_by_as_of_reads_the_months_it_moves_to(check):
    """The first quarter as of 10 March is 1 January - 10 March; a month back, whole months: December to February (as
    PARALLELPERIOD of a quarter by a month); by country, filtered."""
    check({"measures": ["orders@parallel(-1, month)", "buyers@parallel(-1, month)"], "by": ["quarter", "country"], "as_of": AS_OF,
           "filters": {"country": ["DE", "FR"]}},
          """SELECT DATE '2026-01-01', c.country, count(*), count(DISTINCT o.customer_id) FROM orders o JOIN customers c USING (customer_id)
             WHERE o.order_date BETWEEN DATE '2025-12-01' AND DATE '2026-02-28' AND c.country IN ('DE', 'FR') GROUP BY 2 ORDER BY 2""")


def test_a_period_inside_a_month_reads_the_whole_next_month(check):
    """DAX's example: 10-21 February a month ahead is the whole of March (a shift: 10-21 March); @total(month) on a
    breakdown reads the whole periods of the whole request."""
    check({"measures": ["orders@parallel(1, month)", "orders@shift(1, month)"], "as_of": "2026-04-30", "period": ["2026-02-10", "2026-02-21"]},
          """SELECT count(*) FILTER (WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'),
                    count(*) FILTER (WHERE order_date BETWEEN DATE '2026-03-10' AND DATE '2026-03-21') FROM orders""", notes=0)
    check({"measures": ["orders@parallel(-1, month)", "orders@parallel(-1, month)@total(month)"], "by": ["month"], "as_of": AS_OF,
           "period": ["2026-02-10", "2026-03-31"]},
          """SELECT m, count(*) FILTER (WHERE date_trunc('month', order_date) = m - INTERVAL 1 MONTH),
                    count(*) FILTER (WHERE order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-28')
             FROM orders, (VALUES (DATE '2026-02-01'), (DATE '2026-03-01')) v(m) GROUP BY 1 ORDER BY 1""")


def test_a_state_reads_the_close_of_the_whole_period(con, check):
    """Subscribers by month as of 10 March: @parallel(-1, month) reads the close of February in March (DAX's
    PARALLELPERIOD under a closing balance), @shift(-1, month) 10 February; the opening (`first`) the close of January."""
    want = [(m, a, b) for m, a, b in [
        ("2026-01-01", _held(con, "2025-12-31"), None),
        ("2026-02-01", _held(con, "2026-01-31"), _held(con, "2025-12-31")),
        ("2026-03-01", _held(con, "2026-02-28"), _held(con, "2026-01-31"))]]
    got = check({"measures": ["subscribers@parallel(-1, month)", "subscribers_at_start@parallel(-1, month)"], "by": ["month"], "as_of": AS_OF,
                 "period": ["2026-01-01", "2026-03-31"]},
                "SELECT * FROM (VALUES " + ", ".join(f"(DATE '{m}', {a}, {'NULL' if b is None else b})" for m, a, b in want) + ") v ORDER BY 1")
    assert got[-1][1] != _held(con, "2026-02-10")
    # no calendar key: the whole quarter before the request's, cut or not, read on its last day; MRR summed over the days
    check({"measures": ["mrr@parallel(-1, quarter)", "subscription_days@parallel(-1, quarter)"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"]},
          f"""SELECT (SELECT sum(mrr) FROM subscriptions s WHERE {HELD.format(d='2025-12-31')}),
                     (SELECT sum(greatest(0, date_diff('day', greatest(s.started_on, DATE '2025-10-01'),
                                                       least(coalesce(s.ended_on, DATE '2026-01-01'), DATE '2026-01-01'))))
                      FROM subscriptions s)""", notes=1)


def test_fiscal_quarters_and_weeks(check):
    """The model's fiscal year starts in February: the fiscal quarter of 10 March is February-April, cut by as_of; a
    fiscal quarter back is the whole of November-January. By week, a week cut by as_of reads the whole week before."""
    check({"measures": ["orders@parallel(-1, fiscal_quarter)"], "by": ["fiscal_quarter"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"]},
          """SELECT DATE '2026-02-01', count(*) FROM orders WHERE order_date BETWEEN DATE '2025-11-01' AND DATE '2026-01-31'""")
    check({"measures": ["orders@parallel(-1, week)", "orders@shift(-1, week)"], "by": ["week"], "as_of": AS_OF, "period": ["2026-03-02", "2026-03-31"]},
          """SELECT DATE '2026-03-09', count(*) FILTER (WHERE order_date BETWEEN DATE '2026-03-02' AND DATE '2026-03-08'),
                    count(*) FILTER (WHERE order_date BETWEEN DATE '2026-03-02' AND DATE '2026-03-03') FROM orders
             UNION ALL SELECT DATE '2026-03-02', count(*), count(*) FROM orders WHERE order_date BETWEEN DATE '2026-02-23' AND DATE '2026-03-01'
             UNION ALL SELECT d::DATE, NULL, NULL FROM range(DATE '2026-03-16', DATE '2026-04-01', INTERVAL 7 DAY) r(d)
             ORDER BY 1""", notes=1)


def test_a_nested_measure_reads_whole_periods_too(check):
    """The median customer's average order of the whole previous month, in a month cut by as_of."""
    check({"measures": ["median_aov@parallel(-1, month)"], "by": ["month"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"]},
          """SELECT m, (SELECT median(a) FROM (SELECT avg(amount) AS a FROM orders WHERE date_trunc('month', order_date) = m - INTERVAL 1 MONTH
                                               AND customer_id IS NOT NULL GROUP BY customer_id))
             FROM (VALUES (DATE '2026-02-01'), (DATE '2026-03-01')) v(m) ORDER BY 1""")


@pytest.mark.parametrize(("q", "message"), [
    ({"measures": ["orders@parallel(-1, month)"], "by": ["day"]}, "day is not whole months"),
    ({"measures": ["orders@parallel(-1, month)"], "by": ["week"]}, "week is not whole months"),
    # under @total too: a trim ranks, and a measure under @total makes its rows, in the rows of every key of the request
    # (found by the differential test: arpu@parallel(-1, month)@core@total by retail_week)
    ({"measures": ["arpu@parallel(-1, month)@core@total"], "by": ["retail_week", "quarter"]}, "retail_week is not whole months"),
    ({"measures": ["revenue@parallel(-1, month)@total(week)"], "by": ["week", "quarter"]}, "week is not whole months"),
    ({"measures": ["revenue@parallel(-1, quarter)"], "by": ["month"]}, "month is not whole quarters"),
    ({"measures": ["revenue@parallel(-1, quarter)"], "by": ["fiscal_quarter"]}, "fiscal_quarter is not whole quarters"),
    ({"measures": ["orders@parallel(-1, day)"], "by": ["month"]}, "a day is whole already"),
    ({"measures": ["orders@parallel(-1, month)@delta(-1, month)"], "by": ["month"]}, "write the formula"),
    ({"measures": ["orders@parallel(-1, month)@D7"], "by": ["month"]}, "with a life window"),
    ({"measures": ["orders@parallel(-1, month)@last(7, day)"], "by": ["month"]}, "with a window over dates"),
    ({"measures": ["orders@shift(-1, month)@parallel(-1, month)"], "by": ["month"]}, "already shifted"),
    ({"measures": ["buyers@parallel(-1, month)"], "by": ["life_week"]}, "by a step of life"),
    ({"measures": ["orders@parallel(-1, retail_month)"], "by": ["retail_month"]}, "retail calendar is not built"),
])
def test_refused(engine, q, message):
    with pytest.raises(Exception, match=message):
        engine.compile({**q, "as_of": AS_OF})
