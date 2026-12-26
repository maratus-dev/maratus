"""Parts of a date as keys of every dated fact (docs/design/date-parts.md): hour_of_day, day_of_week (ISO: 1 Monday ..
7 Sunday), day_of_month and month_of_year of the date a calendar key reads: the row's date, moved by a shift, the cohort
date under a life window; the hour of the row's time. Every engine test compares with SQL written by hand against the
raw tables of the shop (orders have a date, events a time)."""
from __future__ import annotations

import datetime as dt

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, QueryError, build, compile_query, rollup_sql

AS_OF = "2026-04-30"
FEB_MAR = ["2026-02-01", "2026-03-31"]


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_the_data_tells_the_parts_apart(con):
    """Orders on every day of the week, in unequal numbers; events at many hours of the day; the shop's orders have no
    time (hour 0), so a filter on the hour keeps none of them and some events."""
    days, hours, weekend = con.execute(
        "SELECT count(DISTINCT isodow(order_date)), (SELECT count(DISTINCT hour(event_time)) FROM events), "
        "count(*) FILTER (WHERE isodow(order_date) >= 6) FROM orders").fetchone()
    assert days == 7 and hours >= 20 and 0 < weekend


def test_orders_by_day_of_week(check):
    """1 is Monday and 7 Sunday, whatever the database counts from (SQL Server's DATEFIRST, Oracle's territory);
    1 February 2026 is a Sunday."""
    got = check({"measures": ["orders", "revenue", "buyers"], "by": ["day_of_week"], "as_of": AS_OF, "period": FEB_MAR},
                """SELECT isodow(order_date), count(*), sum(amount), count(DISTINCT customer_id) FROM orders
                   WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""")
    assert [r[0] for r in got] == [1, 2, 3, 4, 5, 6, 7]


def test_events_by_hour_of_day_filled_with_every_hour(check):
    """Carts by the hour of each event's time; with `period`, every hour of the day is a row (0 without carts), as every
    month of a period is."""
    check({"measures": ["carts"], "by": ["hour_of_day"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-07"]},
          """WITH c AS (SELECT hour(event_time) h, count(*) n FROM events
                        WHERE event_type = 'cart' AND CAST(event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-07' GROUP BY 1)
             SELECT h.h, coalesce(c.n, 0) FROM range(24) h(h) LEFT JOIN c ON c.h = h.h ORDER BY 1""", ["HOUR_OF_DATE"])     # compiled alone: no type is read


def test_a_date_without_a_time_is_on_hour_zero(check):
    """An order has a date only: by hour of day it is at midnight, and a filter on the hours of the working day keeps
    none of them, while it keeps the events of those hours."""
    check({"measures": ["orders", "carts"], "by": ["day_of_week"], "as_of": AS_OF, "period": FEB_MAR,
           "filters": {"hour_of_day": {"between": [9, 17]}}},
          """SELECT isodow(CAST(event_time AS DATE)), 0, count(*) FROM events
             WHERE event_type = 'cart' AND hour(event_time) BETWEEN 9 AND 17 AND CAST(event_time AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-03-31'
             GROUP BY 1 ORDER BY 1""", ["HOUR_OF_DATE", "HOUR_OF_DATE"])
    check({"measures": ["orders"], "by": ["hour_of_day"], "as_of": AS_OF, "fill": False},
          "SELECT 0, count(*) FROM orders", ["HOUR_OF_DATE"])


def test_a_month_and_its_days_fill_only_the_days_lived(check):
    """By month and day of the month: the rows `fill` adds are the days the period has (no 29th, 30th or 31st of
    February), up to as_of (no 0 on a day not lived yet, and no row dated after as_of is read: the 5th of May has orders
    in the table and comes after as_of, so it is no row)."""
    got = check({"measures": ["orders"], "by": ["month", "day_of_month"], "as_of": AS_OF, "period": FEB_MAR},
                """WITH o AS (SELECT order_date d, count(*) n FROM orders GROUP BY 1)
                   SELECT CAST(date_trunc('month', d.d) AS DATE), day(d.d), coalesce(o.n, 0)
                   FROM (SELECT CAST(unnest(generate_series(DATE '2026-02-01', DATE '2026-03-31', INTERVAL 1 DAY)) AS DATE) d) d
                   LEFT JOIN o ON o.d = d.d ORDER BY 1, 2""")
    assert len(got) == 28 + 31
    got = check({"measures": ["orders"], "by": ["month", "day_of_month"], "as_of": "2026-05-04", "period": ["2026-04-01", "2026-05-31"]},
                """WITH o AS (SELECT order_date d, count(*) n FROM main.orders WHERE order_date BETWEEN DATE '2026-04-01' AND DATE '2026-05-04' GROUP BY 1),
                        d AS (SELECT CAST(unnest(generate_series(DATE '2026-04-01', DATE '2026-05-04', INTERVAL 1 DAY)) AS DATE) d)
                   SELECT CAST(date_trunc('month', d.d) AS DATE), day(d.d), coalesce(o.n, 0) FROM d LEFT JOIN o ON o.d = d.d ORDER BY 1, 2""")
    assert (dt.date(2026, 5, 1), 5) not in [r[:2] for r in got] and (dt.date(2026, 5, 1), 4) in [r[:2] for r in got]


def test_a_filter_on_the_weekend_keeps_its_days(check):
    """Orders by day, weekends only: the rows are the Saturdays and Sundays of the period, no weekday with 0."""
    got = check({"measures": ["orders", "revenue"], "by": ["day"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-28"],
                 "filters": {"day_of_week": [6, 7]}},
                """SELECT order_date, count(*), sum(amount) FROM orders
                   WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28' AND isodow(order_date) IN (6, 7) GROUP BY 1 ORDER BY 1""")
    assert len(got) == 8


def test_a_shift_moves_the_day_of_the_week(check):
    """Yesterday's revenue in today's row: its day of the week is that of the row it lands on (the date a calendar key
    reads, moved), so Monday's row holds Sunday's orders."""
    check({"measures": ["revenue", "revenue@shift(-1, day)"], "by": ["day_of_week"], "as_of": AS_OF, "period": FEB_MAR},
          """WITH t AS (SELECT isodow(order_date) w, sum(amount) v FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31' GROUP BY 1),
                  y AS (SELECT isodow(order_date + 1) w, sum(amount) v FROM orders
                        WHERE order_date + 1 BETWEEN DATE '2026-02-01' AND DATE '2026-03-31' GROUP BY 1)
             SELECT t.w, t.v, y.v FROM t JOIN y USING (w) ORDER BY 1""")


def test_a_life_window_reads_the_day_of_the_week_of_the_cohort(check):
    """Revenue in each customer's first 7 days by the day of the week of the first order (the cohort date, as `month`
    reads there), next to the customers who came on that day; only cohorts that lived 7 days by as_of."""
    check({"measures": ["revenue@D7", "new_customers@D7"], "by": ["day_of_week"], "as_of": AS_OF},
          f"""WITH c AS (SELECT * FROM customers WHERE first_order_date <= DATE '{AS_OF}' - 6),
                   r AS (SELECT isodow(c.first_order_date) w, sum(o.amount) v FROM orders o JOIN c USING (customer_id)
                         WHERE o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6 GROUP BY 1)
              SELECT isodow(c.first_order_date) w, coalesce(any_value(r.v), 0), count(*) FROM c LEFT JOIN r ON r.w = isodow(c.first_order_date)
              GROUP BY 1 ORDER BY 1""", notes=["YOUNG_COHORTS"])


def test_ignore_lifts_a_filter_on_a_part(check):
    """Orders of weekdays next to orders of every day, by week: @ignore(day_of_week) lifts the filter, as for a
    dimension."""
    check({"measures": ["orders", "orders@ignore(day_of_week)"], "by": ["week"], "as_of": AS_OF, "period": ["2026-02-02", "2026-03-01"],
           "filters": {"day_of_week": {"lt": 6}}},
          """SELECT CAST(date_trunc('week', order_date) AS DATE), count(*) FILTER (WHERE isodow(order_date) < 6), count(*) FROM orders
             WHERE order_date BETWEEN DATE '2026-02-02' AND DATE '2026-03-01' GROUP BY 1 ORDER BY 1""")


def test_the_hour_is_read_in_the_requests_zone():
    """The hour of a zoned time is its wall clock in the zone the request reads (the model's, or `timezone`): the SQL
    converts the column before taking the hour (tests/test_zones.py runs it on a model with zoned columns)."""
    raw = _raw()
    raw["timezone"] = "Europe/Berlin"
    raw["tables"]["events"] = {**(raw["tables"].get("events") or {}), "zoned": ["event_time"]}
    sql = Engine(build(raw)).compile({"measures": ["carts"], "by": ["hour_of_day"], "as_of": AS_OF, "timezone": "Asia/Kolkata"}).sql
    assert "Asia/Kolkata" in sql


@pytest.mark.parametrize(("request_", "words"), [
    ({"measures": ["subscribers"], "by": ["day_of_week"]}, "holds on days, and day_of_week is no period"),
    ({"measures": ["mrr"], "by": ["month"], "filters": {"day_of_week": [1]}}, "holds on days, and day_of_week is no period"),
    ({"measures": ["revenue@D7"], "by": ["hour_of_day"]}, "hour_of_day of a cohort is not built"),
    ({"measures": ["ended_subscriptions"], "by": ["hour_of_day"]}, "hour_of_day of an end is not built"),
])
def test_what_has_no_meaning_is_refused(engine, request_, words):
    """A state is read on days (the last day of the row), and the days of a weekday are no period; a cohort starts on
    a day, which has no hour; an end is read on its day: refused, with the reason, not answered wrongly."""
    with pytest.raises(QueryError, match=words):
        engine.compile({**request_, "as_of": AS_OF})


def test_a_state_without_the_part_is_answered_next_to_it(engine):
    """A state left empty by an @total of the part is no refusal (only its own breakdown is not built)."""
    engine.compile({"measures": ["orders", "subscribers@total"], "by": ["day_of_week"], "as_of": AS_OF})


@pytest.mark.parametrize(("filters", "words"), [
    ({"day_of_week": [0]}, "1 Monday .. 7 Sunday"),
    ({"day_of_week": ["Mon"]}, "whole number from 1 to 7"),
    ({"hour_of_day": {"between": [0, 24]}}, "whole number from 0 to 23"),
    ({"month_of_year": [13]}, "1 January .. 12 December"),
    ({"day_of_month": {"starts_with": "1"}}, "not starts_with"),
])
def test_a_value_outside_the_part_is_refused(engine, filters, words):
    """A Sunday written 0, as other tools number it, would keep no row: refused with the range, not answered empty."""
    with pytest.raises(QueryError, match=words):
        engine.compile({"measures": ["orders"], "by": ["month"], "as_of": AS_OF, "filters": filters})


def test_a_dimension_named_like_a_part_is_refused():
    """The names are keys of every dated fact: a dimension of the model of that name would shadow one of them."""
    raw = _raw()
    raw["dimensions"]["day_of_week"] = {"table": "orders", "expr": "isodow(order_date)"}
    with pytest.raises(ModelError, match="reserved for a part of a row's date"):
        build(raw)


def test_a_misspelt_part_is_suggested(engine):
    with pytest.raises(QueryError, match="day_of_week"):
        engine.compile({"measures": ["orders"], "by": ["day_of_weak"], "as_of": AS_OF})


def test_rollups_of_days_make_the_parts_of_a_date(con):
    """A rollup by day makes day_of_week (and a monthly one month_of_year): read from it, the same numbers as from the
    rows; the hour is in no rollup of days, read from the rows."""
    raw = _raw()
    raw["rollups"] = {"orders_by_day": {"measures": ["revenue", "orders"], "dimensions": ["channel"]},
                      "orders_by_month": {"measures": ["revenue", "orders"], "dimensions": ["channel"], "grain": "month"}}
    m = build(raw)
    for r in m.rollups.values():
        con.execute(f"CREATE OR REPLACE TABLE pt_{r.name} AS {rollup_sql(m, r.name, '2026-06-30')}")
    built, tables = {n: "2026-06-30" for n in m.rollups}, {r.table: f"pt_{r.name}" for r in m.rollups.values()}
    for query, read in [({"measures": ["orders", "revenue"], "by": ["day_of_week"]}, "orders_by_day"),
                        ({"measures": ["orders", "revenue"], "by": ["month_of_year", "channel"]}, "orders_by_month"),
                        ({"measures": ["orders"], "by": ["month"], "filters": {"day_of_week": [6, 7]}}, "orders_by_day"),
                        ({"measures": ["orders"], "by": ["hour_of_day"]}, None)]:
        query = {**query, "as_of": AS_OF}
        c = compile_query(m, query, tables, "duckdb", built)
        assert [u.rollup for u in c.rollups if u.verdict == "read"] == ([read] * len(query["measures"]) if read else []), c.rollups
        got, want = con.execute(c.sql).fetchall(), con.execute(compile_query(m, query, {}, "duckdb").sql).fetchall()
        assert len(got) == len(want) and all(g[:-1] == w[:-1] and g[-1] == pytest.approx(w[-1]) for g, w in zip(got, want))


def test_a_change_splits_by_the_day_of_the_week(con, engine):
    """The average order of March against February split by weekday (mix_rate): the weekdays are the same groups in
    both months, each read on its own days, as a dimension's groups are (the REES46 store's conversion by weekday)."""
    split = engine.mix_rate({"measures": ["aov"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"}, "day_of_week", con=con)
    got = [(r[0], r[1], r[2]) for r in split.rows if not r[-1]]
    want = con.execute("""SELECT isodow(order_date) w, avg(amount) FILTER (WHERE order_date < DATE '2026-03-01'), avg(amount) FILTER (WHERE order_date >= DATE '2026-03-01')
                          FROM orders WHERE order_date BETWEEN DATE '2026-02-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert len(got) == 7 and all(g[0] == w[0] and g[1:] == pytest.approx(w[1:]) for g, w in zip(got, want)), (got, want)
    with pytest.raises(QueryError, match="part of a date"):
        engine.change_by({"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"}, "day_of_week", con=con)
