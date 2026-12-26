"""A second time axis per entity (`entity.axes`): whole days, weeks or hours since a date of the entity, a key of `by`
that may be negative (Looker's duration dimension groups). The shop's axis `account` counts from the moment of the
sign-up (`signup_at`), which comes after the first order for one customer in eight: their orders before it are on
negative days. Every engine test compares with SQL written by hand against the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build

AS_OF = "2026-04-30"
DAY = "date_diff('day', CAST(c.signup_at AS DATE), {})"
WEEK = "CAST(floor(date_diff('day', CAST(c.signup_at AS DATE), {}) / 7.0) AS INTEGER)"
HOUR = "CAST(floor(date_diff('second', c.signup_at, CAST({} AS TIMESTAMP)) / 3600.0) AS INTEGER)"


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_the_data_tells_floor_from_truncation(con):
    """Orders before the sign-up, a few days before it (a week floored to -1, truncated to 0), and events in the hour
    before the sign-up (an hour floored to -1, truncated to 0); the sign-up has a time of day."""
    before, near, hour, timed = con.execute(
        "SELECT count(*) FILTER (WHERE o.order_date < CAST(c.signup_at AS DATE)), "
        "count(*) FILTER (WHERE date_diff('day', CAST(c.signup_at AS DATE), o.order_date) BETWEEN -6 AND -1), "
        "(SELECT count(*) FROM events e JOIN customers c USING (customer_id) WHERE e.event_time < c.signup_at "
        " AND e.event_time > c.signup_at - INTERVAL 1 HOUR), "
        "(SELECT count(*) FROM customers WHERE signup_at <> CAST(signup_date AS TIMESTAMP)) "
        "FROM orders o JOIN customers c USING (customer_id)").fetchone()
    assert before > 50 and near > 10 and hour > 0 and timed > 300


def test_weeks_and_days_since_the_sign_up(check):
    """Orders, revenue and buyers by week since the sign-up: week -1 holds days -7..-1 (floored, not truncated to 0)."""
    got = check({"measures": ["orders", "revenue", "buyers"], "by": ["account_week"], "as_of": AS_OF},
                f"""SELECT {WEEK.format('o.order_date')} w, count(*), sum(o.amount), count(DISTINCT o.customer_id)
                    FROM orders o JOIN customers c USING (customer_id) GROUP BY 1 ORDER BY 1""")
    assert got[0][0] < -1
    check({"measures": ["orders"], "by": ["account_day", "country"], "as_of": AS_OF, "period": ["2026-01-01", "2026-01-31"], "fill": False},
          f"""SELECT {DAY.format('o.order_date')}, c.country, count(*) FROM orders o JOIN customers c USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' GROUP BY 1, 2 ORDER BY 1, 2 NULLS LAST""")


def test_hours_since_the_moment_of_the_sign_up(check):
    """Carts by hour since the sign-up, from the events' times: an event 10 minutes before the sign-up is in hour -1;
    the sign-up's own time counts, not its day."""
    check({"measures": ["carts"], "by": ["account_hour"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-28"], "fill": False},
          f"""SELECT {HOUR.format('e.event_time')}, count(*) FROM events e JOIN customers c USING (customer_id)
              WHERE e.event_type = 'cart' AND CAST(e.event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'
              GROUP BY 1 ORDER BY 1""")


def test_hours_of_a_fact_dated_by_a_day(check):
    """Orders have a date, no time: by hour since the sign-up an order is at the midnight of its day, so an order on
    the sign-up day is on a negative hour unless the sign-up was at midnight. A database that takes the midnight of a
    date in its own time zone, not in that of the times (ClickHouse: the server's), is off by an hour or more."""
    check({"measures": ["orders"], "by": ["account_hour"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-28"], "fill": False},
          f"""SELECT {HOUR.format('o.order_date')}, count(*) FROM orders o JOIN customers c USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' GROUP BY 1 ORDER BY 1""")


def test_the_axis_with_a_calendar_key_a_life_window_and_the_cohort_size(check):
    """By month and week since the sign-up: orders in each customer's first 30 days of life (counted from the first
    order, the anchor), only cohorts that lived them, next to the customers whose first order is in that week (the entity
    table as a fact is on the axis too, by its own date)."""
    check({"measures": ["orders@D30", "new_customers"], "by": ["cohort_month", "account_week"], "as_of": AS_OF, "fill": False},
          f"""WITH o AS (SELECT {"CAST(date_trunc('month', c.first_order_date) AS DATE)"} m, {WEEK.format('o.order_date')} w, count(*) n
                         FROM orders o JOIN customers c USING (customer_id)
                         WHERE o.order_date BETWEEN c.first_order_date AND c.first_order_date + 29 AND c.first_order_date <= DATE '{AS_OF}' - 29
                         GROUP BY 1, 2),
                   n AS (SELECT CAST(date_trunc('month', c.first_order_date) AS DATE) m, {WEEK.format('c.first_order_date')} w, count(*) n
                         FROM customers c GROUP BY 1, 2)
              SELECT m, w, coalesce(o.n, 0), coalesce(n.n, 0) FROM o FULL JOIN n USING (m, w) ORDER BY 1, 2""", notes=2)   # AFTER_AS_OF, PARTLY_LIVED


def test_a_shift_keeps_a_rows_place_on_the_axis(check):
    """Last month's orders in this month's row, on the week since the sign-up of their own date: a shift moves the
    month a row is counted in, not where it lies on its customer's axis (as it keeps its day of life)."""
    check({"measures": ["orders@shift(-1, month)"], "by": ["month", "account_week"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"], "fill": False},
          f"""SELECT CAST(date_trunc('month', o.order_date + INTERVAL 1 MONTH) AS DATE), {WEEK.format('o.order_date')}, count(*)
              FROM orders o JOIN customers c USING (customer_id)
              WHERE CAST(o.order_date + INTERVAL 1 MONTH AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'
              GROUP BY 1, 2 ORDER BY 1, 2""")


def test_a_window_and_running_totals_along_the_axis(check):
    """Buyers in the 7 days up to the end of each month, by week since the sign-up; and the cumulative orders along
    the axis (running goes along it as along a step of life)."""
    check({"measures": ["buyers@last(7, day)"], "by": ["month", "account_week"], "as_of": AS_OF, "period": ["2026-02-01", "2026-03-31"], "fill": False},
          f"""WITH m AS (SELECT * FROM (VALUES (DATE '2026-02-01', DATE '2026-02-28'), (DATE '2026-03-01', DATE '2026-03-31')) t(m, e)),
                   o AS (SELECT o.*, {WEEK.format('o.order_date')} w FROM orders o JOIN customers c USING (customer_id)),
                   w AS (SELECT m.m, o.w, count(DISTINCT o.customer_id) n FROM o JOIN m ON o.order_date BETWEEN m.e - 6 AND m.e GROUP BY 1, 2)
              SELECT m, w, n FROM w ORDER BY 1, 2""")      # a week of life nobody bought in during those 7 days is no row
    check({"measures": ["orders", "f"], "by": ["account_week"], "as_of": AS_OF, "formulas": {"f": "running(orders)"}},
          f"""SELECT w, n, sum(n) OVER (ORDER BY w) FROM (SELECT {WEEK.format('o.order_date')} w, count(*) n
                                                         FROM orders o JOIN customers c USING (customer_id) GROUP BY 1) ORDER BY 1""")
    # with a calendar key too it goes along the axis in each month, as along a step of life, not along the months
    check({"measures": ["orders", "f"], "by": ["month", "account_week"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"], "fill": False,
           "formulas": {"f": "running(orders)"}},
          f"""SELECT m, w, n, sum(n) OVER (PARTITION BY m ORDER BY w)
              FROM (SELECT CAST(date_trunc('month', o.order_date) AS DATE) m, {WEEK.format('o.order_date')} w, count(*) n
                    FROM orders o JOIN customers c USING (customer_id)
                    WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1, 2) ORDER BY 1, 2""")


def test_the_flows_of_an_interval_fact_on_the_axis(check):
    """Tickets opened and closed by day since the sign-up: an opening on the day it opens, a closing on the day it
    closes."""
    check({"measures": ["tickets_opened", "tickets_closed"], "by": ["account_day"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"], "fill": False},
          f"""WITH t AS (SELECT {DAY.format('CAST(t.opened_at AS DATE)')} d, 1 o, 0 x FROM tickets t JOIN customers c USING (customer_id)
                         WHERE CAST(t.opened_at AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'
                         UNION ALL
                         SELECT {DAY.format('e')}, 0, 1 FROM (SELECT *, greatest(CAST(closed_at AS DATE), CAST(opened_at AS DATE)) e FROM tickets WHERE closed_at IS NOT NULL) t
                         JOIN customers c USING (customer_id) WHERE e BETWEEN DATE '2026-01-01' AND DATE '2026-03-31')
              SELECT d, sum(o), sum(x) FROM t GROUP BY 1 ORDER BY 1""")


def test_the_ends_of_rows_by_hours(check):
    """By hours a row ends at the moment of its end, not on the day: a ticket at the time it is closed (never before it
    was opened), a subscription at the midnight that starts its `to` day; the hours of its opening for an opening. A
    filter on hours reads the same moments."""
    check({"measures": ["tickets_closed"], "by": ["account_hour"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"], "fill": False},
          f"""SELECT {HOUR.format('greatest(t.closed_at, t.opened_at)')}, count(*) FROM tickets t JOIN customers c USING (customer_id)
              WHERE t.closed_at IS NOT NULL
                AND greatest(CAST(t.closed_at AS DATE), CAST(t.opened_at AS DATE)) BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'
              GROUP BY 1 ORDER BY 1""")
    check({"measures": ["ended_subscriptions"], "by": ["account_hour"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"], "fill": False},
          f"""SELECT {HOUR.format('greatest(s.ended_on, s.started_on)')}, count(*) FROM subscriptions s JOIN customers c USING (customer_id)
              WHERE s.ended_on IS NOT NULL AND greatest(s.ended_on, s.started_on) BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'
              GROUP BY 1 ORDER BY 1""")
    check({"measures": ["tickets_closed", "tickets_opened"], "by": ["country"], "as_of": AS_OF, "filters": {"account_hour": {"between": [0, 500]}}},
          f"""SELECT c.country, count(*) FILTER (WHERE t.closed_at IS NOT NULL AND {HOUR.format('greatest(t.closed_at, t.opened_at)')} BETWEEN 0 AND 500),
                     count(*) FILTER (WHERE {HOUR.format('t.opened_at')} BETWEEN 0 AND 500)
              FROM tickets t JOIN customers c USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_the_end_of_a_capped_row_by_hours(con, backend):
    """A ticket held at most to the end of the third day after its opening (a cap): it ends at the midnight after that
    day if it is still open then, else when it is closed; an open ticket ends at the cap too."""
    raw = _raw()
    raw["facts"]["tickets"]["latest_end"] = "CAST(opened_at AS DATE) + 3"
    q = {"measures": ["tickets_closed"], "by": ["account_hour"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"], "fill": False}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile(q).sql)
    want = con.execute(f"""
        WITH x AS (SELECT t.*, CAST(CAST(t.opened_at AS DATE) + 4 AS TIMESTAMP) AS cm FROM tickets t),
             y AS (SELECT *, greatest(CASE WHEN closed_at IS NULL OR cm < closed_at THEN cm ELSE closed_at END, opened_at) AS e FROM x)
        SELECT {HOUR.format('y.e')}, count(*) FROM y JOIN customers c USING (customer_id)
        WHERE CAST(y.e AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and len(got) > 100


def test_a_fact_without_an_entity_is_on_no_axis(engine):
    c = engine.compile({"measures": ["orders", "spend"], "by": ["account_week"], "as_of": AS_OF})
    assert [n.code for n in c.notes] == ["NO_LINK"] and "account_week" in c.notes[0]
    c = engine.compile({"measures": ["orders", "spend"], "by": ["country"], "as_of": AS_OF, "filters": {"account_week": [0]}})
    assert [n.code for n in c.notes] == ["NO_LINK"] and "account_week" in c.notes[0]       # filtered by it: no link either


def test_a_filter_on_an_axis_key(check):
    """The rows around the sign-up, three weeks before it to the week of it, by country: a range of whole weeks, floored
    as the key is (week -1 is days -7..-1); `@ignore` lifts it, as it lifts a filter on a dimension. Buyers are counted
    among the rows kept, as any filter keeps rows."""
    check({"measures": ["orders", "revenue", "buyers", "orders@ignore(account_week)"], "by": ["country"], "as_of": AS_OF,
           "filters": {"account_week": {"between": [-3, 0]}}},
          f"""SELECT c.country, count(*) FILTER (WHERE {WEEK.format('o.order_date')} BETWEEN -3 AND 0),
                     sum(o.amount) FILTER (WHERE {WEEK.format('o.order_date')} BETWEEN -3 AND 0),
                     count(DISTINCT o.customer_id) FILTER (WHERE {WEEK.format('o.order_date')} BETWEEN -3 AND 0), count(*)
              FROM orders o JOIN customers c USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    # by the axis itself, values listed; a key of another unit of the same axis; in a period
    check({"measures": ["orders"], "by": ["account_week"], "as_of": AS_OF, "period": ["2026-01-01", "2026-03-31"],
           "filters": {"account_week": [-1, 2], "account_day": {"gt": -5}}},
          f"""SELECT {WEEK.format('o.order_date')} w, count(*) FROM orders o JOIN customers c USING (customer_id)
              WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' AND {WEEK.format('o.order_date')} IN (-1, 2)
                AND {DAY.format('o.order_date')} > -5 GROUP BY 1 ORDER BY 1""")


def test_the_spine_of_an_axis_key(check):
    """Every value of an axis key from the smallest to the largest found with the same other keys is a row, 0 where no
    row falls (a series without gaps, Tableau's missing values of a range); a filter that bounds the key on both sides
    adds the values it keeps, as `period` adds its months: weeks -6 to -4 have no orders, and are rows. Values the filter
    leaves out are not added."""
    o = f"(SELECT o.*, {WEEK.format('o.order_date')} AS w, {DAY.format('o.order_date')} AS d FROM orders o JOIN customers c USING (customer_id))"
    check({"measures": ["orders", "buyers"], "by": ["account_week"], "as_of": AS_OF, "filters": {"account_week": {"between": [-6, 2], "not": [1]}}},
          f"""SELECT k.w, count(o.order_id), count(DISTINCT o.customer_id) FROM (SELECT range AS w FROM range(-6, 3) WHERE range <> 1) k
              LEFT JOIN {o} o ON o.w = k.w GROUP BY 1 ORDER BY 1""")
    # days of a month, by country: for each country, every day between its first and its last found
    check({"measures": ["orders"], "by": ["country", "account_day"], "as_of": AS_OF, "period": ["2026-01-01", "2026-01-31"],
           "filters": {"account_day": {"lt": 20}}},
          f"""WITH x AS (SELECT o.*, c.country FROM {o} o JOIN customers c USING (customer_id)
                         WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' AND o.d < 20),
                   k AS (SELECT country, unnest(range(min(d), max(d) + 1)) AS d FROM x GROUP BY 1)
              SELECT k.country, k.d, count(x.order_id) FROM k LEFT JOIN x ON x.country IS NOT DISTINCT FROM k.country AND x.d = k.d
              GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2""")
    # next to a calendar key of the row's date, not filled: the hours since sign-up between those of other customers on a
    # day are no grid (a fiscal quarter's windows by day and hour made hundreds of thousands of empty rows)
    for by in (["day", "account_hour"], ["account_week", "month"], ["cohort_month", "life_week", "account_hour"], ["account_day", "account_week"]):
        assert "__lo" not in Engine(build(yaml.safe_load(MODEL.read_text(encoding="utf-8")))).compile({"measures": ["orders"], "by": by, "as_of": AS_OF}).sql


def test_a_filter_on_hours_and_a_shifted_measure(check):
    """Carts in the hour before the sign-up and the five hours after it, by month (hours between the moments); and last
    month's orders on the axis of their own date (a shift does not move a row on the axis, so neither does it in the filter)."""
    check({"measures": ["carts"], "by": ["month"], "as_of": AS_OF, "filters": {"account_hour": {"between": [-1, 5]}}},
          f"""SELECT CAST(date_trunc('month', e.event_time) AS DATE), count(*) FROM events e JOIN customers c USING (customer_id)
              WHERE e.event_type = 'cart' AND {HOUR.format('e.event_time')} BETWEEN -1 AND 5 GROUP BY 1 ORDER BY 1""")
    check({"measures": ["orders@shift(-1, month)"], "by": ["month"], "as_of": AS_OF, "period": ["2026-02-01", "2026-04-30"],
           "filters": {"account_week": {"lt": 2}}},
          f"""SELECT CAST(date_trunc('month', o.order_date + INTERVAL 1 MONTH) AS DATE), count(*)
              FROM orders o JOIN customers c USING (customer_id)
              WHERE CAST(o.order_date + INTERVAL 1 MONTH AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-04-30'
                AND {WEEK.format('o.order_date')} < 2 GROUP BY 1 ORDER BY 1""")


@pytest.mark.parametrize(("req", "match"), [
    ({"measures": ["subscribers"], "by": ["account_hour"]}, "a state is read at the end of a day .* not of each hour"),
    ({"measures": ["subscribers"], "filters": {"account_week": [0]}}, "a filter on account_week is read on the axis only when broken down by that key"),
    ({"measures": ["orders"], "filters": {"account_week": [0.5]}}, "a whole number"),
    ({"measures": ["orders"], "filters": {"account_week": {"starts_with": "1"}}}, "a whole number"),
    ({"measures": ["orders"], "filters": {"account_week": ["1"]}}, "a whole number"),
    ({"measures": ["orders"], "filters": {"and": [{"account_week": [0]}]}}, "account_week says when, and stands beside"),
])
def test_what_the_axis_refuses(engine, req, match):
    with pytest.raises(QueryError, match=match):
        engine.compile({**req, "as_of": AS_OF})


def test_the_axis_in_the_catalog_and_scopes(engine):
    """Its keys are offered with the calendar keys, and @total takes them (the share of a week in the whole axis)."""
    assert {"account_day", "account_week", "account_hour"} <= set(engine.catalog()["calendar"])
    engine.compile({"measures": ["orders@total(account_week)"], "by": ["account_week"], "as_of": AS_OF})


@pytest.mark.parametrize(("axes", "match"), [
    ({"account": {"units": ["day"]}}, "since"),
    ({"account": {"since": "signup_at", "units": ["month"]}}, "units"),
    ({"account": {"since": "signup_at", "units": ["day", "day"]}}, "units"),
    ({"account": {"since": "signup_at", "unit": ["day"]}}, "unknown key 'unit'"),
    ({"life": {"since": "signup_at"}}, "calendar dimension or a step of life"),
    ({"account": {"since": "{country}"}}, "reads no column"),
])
def test_a_wrong_axis_is_refused_at_load(axes, match):
    raw = _raw()
    raw["entity"]["axes"] = axes
    with pytest.raises(ModelError, match=match):
        build(raw)


def test_an_axis_key_is_no_dimension_name_and_since_may_name_an_anchor():
    raw = _raw()
    raw["dimensions"]["account_day"] = {"table": "customers", "expr": "country"}
    with pytest.raises(ModelError, match="a key of the entity's axis account"):
        build(raw)
    raw = _raw()
    raw["entity"]["axes"] = {"since_signup": "signup"}          # a name of `anchors`: its column; units day and week
    m = build(raw)
    assert set(m.axes) == {"since_signup_day", "since_signup_week"} and m.entity is not None
    assert m.entity.axes["since_signup"].since == "signup_date"
    Engine(m).compile({"measures": ["orders"], "by": ["since_signup_day"], "as_of": AS_OF})
