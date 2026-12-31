"""What was left of nested measures until 11 Dec 2026 (docs/design/nested-contexts.md): a state or a funnel's step under
a nested measure, a step of life as `per`, the row of the merged small groups, a window over dates on a nested measure
over a formula and in its formula. The engine against SQL written by hand on the raw tables."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known, said
from test_engine import funnel_sql

from maratus import Engine, ModelError, QueryError, build

M = "CAST(date_trunc('month', {}) AS DATE)"
AS_OF = "2026-03-20"


def engine_on(backend, measures: dict, **more) -> Engine:
    """The shop's model with more measures (and other keys of a model), writing SQL for the backend."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= measures
    return Engine(build({**raw, **more}), dialect=backend.name)


def rows_of(backend, con, engine: Engine, query: dict, reference: str) -> list[tuple]:
    """The engine's rows on the backend, equal to the reference's in DuckDB."""
    got = backend.query(engine.sql(query))
    want = known(con, query.get("as_of")).execute(reference).fetchall()
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert g == tuple(pytest.approx(v, rel=1e-9, abs=1e-9) if isinstance(v, float) else v for v in w), (g, w)
    return got


STATES = {"mrr_per_subscriber": {"expr": "mrr / nullif(subscribers, 0)"},
          "median_mrr": {"agg": "median", "of": "mrr_per_subscriber", "per": "entity"},
          "days_per_subscriber": {"expr": "subscription_days / nullif(subscribed, 0)"},
          "longest_country": {"agg": "max", "of": "days_per_subscriber", "per": "country"}}


def test_a_state_in_the_formula_of_a_nested_measure_is_read_per_group(backend, con):
    """median_mrr: each customer's MRR on the last day of the row (28 February, the end of `period`: a state is read on a
    day, never summed over days) over its subscribers (1), then the median over the customers with a subscription in
    force that day: DAX's MEDIANX over the customers of a closing balance. Not the plan's MRR per subscriber."""
    holds = "started_on <= DATE '2026-02-28' AND (ended_on IS NULL OR ended_on > DATE '2026-02-28')"
    got = rows_of(backend, con, engine_on(backend, STATES),
                  {"measures": ["median_mrr", "mrr_per_subscriber"], "by": ["plan"], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF},
                  f"""WITH c AS (SELECT plan, customer_id, sum(mrr) / count(DISTINCT customer_id) v FROM subscriptions WHERE {holds} GROUP BY 1, 2)
                      SELECT plan, quantile_cont(v, 0.5), (SELECT sum(mrr) / count(DISTINCT customer_id) FROM subscriptions s
                                                           WHERE {holds} AND s.plan = c.plan) FROM c GROUP BY 1 ORDER BY 1""")
    assert any(r[1] != pytest.approx(r[2]) for r in got)       # the data tells the median customer from the plan's average


def test_a_state_read_on_days_under_a_nested_measure_per_a_dimension(backend, con):
    """longest_country: in each month, the days of subscriptions in force over the customers subscribed on any of its
    days, per country of the customer, then the largest of the countries; a customer without a country is in no group."""
    days = "greatest(0, date_diff('day', greatest(s.started_on, m.s), least(coalesce(s.ended_on, DATE '9999-12-31'), m.e + 1)))"
    got = rows_of(backend, con, engine_on(backend, STATES),
                  {"measures": ["longest_country", "days_per_subscriber"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": AS_OF},
                  f"""WITH m AS (SELECT * FROM (VALUES (DATE '2026-01-01', DATE '2026-01-31'), (DATE '2026-02-01', DATE '2026-02-28')) t(s, e)),
                           d AS (SELECT m.s, cu.country, s.customer_id, {days} n FROM subscriptions s CROSS JOIN m
                                 LEFT JOIN customers cu USING (customer_id) WHERE {days} > 0),
                           c AS (SELECT s, country, sum(n) / count(DISTINCT customer_id) v FROM d WHERE country IS NOT NULL GROUP BY 1, 2)
                      SELECT c.s, max(c.v), (SELECT sum(n) / count(DISTINCT customer_id) FROM d WHERE d.s = c.s) FROM c GROUP BY 1 ORDER BY 1""")
    assert all(r[1] > r[2] for r in got)                       # the longest country holds more days than all of them together


FUNNELS = {"cart_rate": {"expr": "purchase.carted / nullif(purchase.viewed, 0)"},
           "best_cart_rate": {"agg": "max", "of": "cart_rate", "per": "country"},
           "top_channel_buyers": {"agg": "max", "of": "purchase.bought", "per": "channel"}}


def test_a_funnels_step_under_a_nested_measure_is_the_funnel_of_each_group(backend, con):
    """best_cart_rate: the funnel by month and by the customer's country (a customer counted once, in the row of the start
    that got furthest), carted over viewed in each country, then the best country's; top_channel_buyers: the customers who
    bought, by the channel of their start's event, then the largest channel: a funnel's step straight in `of`."""
    period, month = ("2026-01-01", "2026-03-31"), M.format("t1")
    engine = engine_on(backend, FUNNELS)
    query = {"measures": ["best_cart_rate", "cart_rate"], "by": ["month"], "period": list(period), "as_of": "2026-03-31"}
    got = rows_of(backend, con, engine, query, funnel_sql(period, "2026-03-31", row="a.country") + f""",
                  c AS (SELECT {month} m, r, count(*) FILTER (WHERE lvl >= 2) / count(*) v FROM b WHERE r IS NOT NULL GROUP BY 1, 2)
                  SELECT c.m, max(c.v), (SELECT count(*) FILTER (WHERE lvl >= 2) / count(*) FROM b WHERE {month} = c.m) FROM c GROUP BY 1 ORDER BY 1""")
    assert all(r[1] > r[2] for r in got)
    rows_of(backend, con, engine, {**query, "measures": ["top_channel_buyers", "purchase.bought"]}, funnel_sql(period, "2026-03-31", row="a.channel") + f""",
            c AS (SELECT {month} m, r, count(*) FILTER (WHERE lvl >= 3) v FROM b WHERE r IS NOT NULL GROUP BY 1, 2)
            SELECT c.m, max(c.v), (SELECT count(*) FILTER (WHERE lvl >= 3) FROM b WHERE {month} = c.m) FROM c GROUP BY 1 ORDER BY 1""")


def test_a_state_and_a_funnels_step_under_a_nested_measure_are_explained():
    described = engine_with(STATES | FUNNELS)
    assert "median over every entity with rows of (mrr / NULLIF(subscribers, 0)), counted per entity" in described.explain("median_mrr")
    assert "max over every value of channel with rows of purchase.bought, counted per value of channel" in described.explain("top_channel_buyers")


def engine_with(measures: dict) -> Engine:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"] |= measures
    return Engine(build(raw))


LIFE = {"best_week": {"agg": "max", "of": "revenue", "per": "life_week"}, "arpu_weeks": {"agg": "avg", "of": "arpu", "per": "life_week"},
        "bracket_aov": {"agg": "median", "of": "aov@paid", "per": "life_bracket"}}
# a customer's orders with the week of life they fall in (from 0), by the month of the first order
WEEKS = f"""c AS (SELECT customer_id, first_order_date f, {M.format('first_order_date')} m FROM customers WHERE first_order_date <= DATE '{AS_OF}'),
            o AS (SELECT c.m, CAST(floor((o.order_date - c.f) / 7) AS INTEGER) w, sum(o.amount) r FROM orders o JOIN c USING (customer_id)
                  WHERE o.order_date >= c.f GROUP BY 1, 2),
            n AS (SELECT m, count(*) n, least(CAST(m + INTERVAL 1 MONTH AS DATE) - 1, DATE '{AS_OF}') l FROM c GROUP BY 1)"""


def test_a_nested_measure_per_a_step_of_life_goes_over_the_steps_its_cohorts_have_lived(backend, con):
    """best_week: the revenue of each week of life of a cohort month, then the largest; arpu_weeks: each week's revenue over
    the cohort's size (which repeats in every step), then the average week. A group is a cell of the triangle: a week every
    cohort of the row has lived by as_of (the last cohort day of the month + 7 * week + 6 is not after it), so the March
    cohort, still arriving on 20 March, has no week yet: empty next to its revenue up to as_of (April's cohort is not
    known yet: no row)."""
    got = rows_of(backend, con, engine_on(backend, LIFE), {"measures": ["best_week", "arpu_weeks", "revenue"], "by": ["cohort_month"], "as_of": AS_OF, "fill": False},
                  f"""WITH {WEEKS}
                      SELECT n.m, max(o.r) FILTER (WHERE n.l + o.w * 7 + 6 <= DATE '{AS_OF}'), avg(o.r / n.n) FILTER (WHERE n.l + o.w * 7 + 6 <= DATE '{AS_OF}'),
                             sum(o.r) FROM o JOIN n USING (m) GROUP BY 1 ORDER BY 1""")
    assert [r[1] is None for r in got] == [False, False, True] and all(r[1] < r[3] for r in got[:2])     # January to March
    # the data has weeks of the February cohort not lived yet: counted, they would change its average week
    lived, every, mean = con.execute(f"""WITH {WEEKS} SELECT count(*) FILTER (WHERE n.l + o.w * 7 + 6 <= DATE '{AS_OF}'), count(*), avg(o.r / n.n)
                                         FROM o JOIN n USING (m) WHERE n.m = DATE '2026-02-01'""").fetchone()
    assert 0 < lived < every and got[1][2] != pytest.approx(mean)


def test_a_nested_measure_per_a_step_of_life_without_cohorts_says_so(backend, con):
    """Without a cohort key, `cohort` or `period` the youngest cohort is as_of itself and has lived no week: no group,
    with the note of an answer by a step of life. With `cohort`, the brackets of life its last day has lived."""
    engine = engine_on(backend, LIFE)
    compiled = engine.compile({"measures": ["best_week"], "as_of": AS_OF})
    assert backend.query(compiled.sql) == [(None,)] and [n.code for n in compiled.notes] == ["LIFE_UNBOUNDED"]
    paid = "(SELECT 1 FROM campaigns ca WHERE ca.campaign_id = o.campaign_id AND ca.channel = 'paid')"
    rows_of(backend, con, engine, {"measures": ["bracket_aov"], "as_of": AS_OF, "cohort": ["2026-01-01", "2026-02-10"]},
            f"""WITH b AS (SELECT CASE WHEN d = 0 THEN 0 WHEN d <= 6 THEN 1 WHEN d <= 29 THEN 7 ELSE 30 END b, amount
                           FROM (SELECT o.order_date - cu.first_order_date d, o.amount FROM orders o JOIN customers cu USING (customer_id)
                                 WHERE cu.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-10' AND o.order_date BETWEEN cu.first_order_date
                                       AND DATE '{AS_OF}' AND EXISTS {paid}))
                SELECT quantile_cont(v, 0.5) FROM (SELECT b, sum(amount) / count(*) v FROM b
                                                   WHERE DATE '2026-02-10' + CASE b WHEN 0 THEN 0 WHEN 1 THEN 6 WHEN 7 THEN 29 ELSE 30 END <= DATE '{AS_OF}'
                                                   GROUP BY 1)""")


def test_per_a_step_of_life_is_checked_when_the_model_is_loaded():
    for of, why in [("roas", "per life_week: spend has no day of life .spend has no entity."),
                    ("purchase.bought", "per life_week: purchase.bought has no day of life .a funnel's step."),
                    ("event_revenue", "per life_week: event_revenue has no day of life .it is counted by the date of the event")]:
        with pytest.raises(ModelError, match=why):
            engine_with({"event_revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "life": False},
                         "x": {"agg": "avg", "of": of, "per": "life_week"}})
    with pytest.raises(ModelError, match="per life_year: not entity, a dimension, a calendar period .* or a step of life .*life_fortnight"):
        engine_with({"x": {"agg": "avg", "of": "revenue", "per": "life_year"}})
    assert "max over every step of life life_week with rows of revenue, counted per step of life life_week" in engine_with(LIFE).explain("best_week")


JANUARY = ["2026-01-01", "2026-01-31"]
# January's orders with the channel of their campaign and the customer's country
ORDERS = """o AS (SELECT o.customer_id, o.amount, o.order_date, o.status, ca.channel, cu.country FROM orders o LEFT JOIN campaigns ca USING (campaign_id)
                  LEFT JOIN customers cu USING (customer_id) WHERE o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31')"""


def test_a_nested_formula_is_counted_again_in_the_row_of_the_merged_small_groups(backend, con):
    """median_aov by channel and status with min_group: the refunded orders of each channel have fewer than 30 buyers and
    go to the row is_other. The median customer there is counted again over the merged rows, as a distinct count is: each
    customer's revenue over their orders in all the small groups, one group per customer, then the median. Not the
    median over the (group, customer) pairs: the data has customers with a refund in both channels. Alone, the nested
    measure makes the same rows (refused until 11 Dec 2026)."""
    engine = engine_on(backend, {}, min_group="buyers >= 30")
    query = {"measures": ["buyers", "median_aov"], "by": ["channel", "status"], "period": JANUARY, "as_of": "2026-03-31"}
    merged = f"""WITH {ORDERS},
        g AS (SELECT channel, status, count(DISTINCT customer_id) < 30 small FROM o GROUP BY 1, 2),
        c AS (SELECT CASE WHEN NOT g.small THEN o.channel END channel, CASE WHEN NOT g.small THEN o.status END status, g.small, o.customer_id,
                     sum(o.amount) / count(*) r FROM o JOIN g ON g.channel IS NOT DISTINCT FROM o.channel AND g.status = o.status GROUP BY 1, 2, 3, 4)
        SELECT channel, status, {{}}quantile_cont(r, 0.5), small FROM c GROUP BY channel, status, small ORDER BY small, 1, 2"""
    got = rows_of(backend, con, engine, query, merged.format("count(*), "))
    assert [r[4] for r in got] == [False, False, True] and got[2][:2] == (None, None)
    pairs = con.execute(f"""WITH {ORDERS} SELECT quantile_cont(r, 0.5), count(*), count(DISTINCT customer_id)
                            FROM (SELECT channel, customer_id, sum(amount) / count(*) r FROM o WHERE status = 'refunded' GROUP BY 1, 2)""").fetchone()
    assert pairs[1] > pairs[2] == got[2][2] and got[2][3] != pytest.approx(pairs[0])
    compiled = engine.compile(query)
    assert [n.code for n in said(compiled.notes, backend)] == ["MIN_GROUP_MERGED"]
    rows_of(backend, con, engine, {**query, "measures": ["median_aov"]}, merged.format(""))


def test_a_key_of_per_keeps_its_values_in_the_row_of_the_merged_small_groups(backend, con):
    """country_day_revenue (per country and day) by country: the countries under 36 buyers are merged, and the groups of
    their row are still each country's days, not the days of the merged countries taken together; an order without a
    country is in no group. A measure broken down by fewer keys, a window and a measure of another anchor stay empty in
    that row, with a note; a nested measure of another anchor alone is refused, as it cannot make the row."""
    engine = engine_on(backend, {}, min_group="buyers >= 36")
    days = f"""WITH {ORDERS}, g AS (SELECT country, count(DISTINCT customer_id) < 36 small FROM o GROUP BY 1),
                    d AS (SELECT o.country, g.small, o.order_date, sum(o.amount) r FROM o JOIN g ON g.country IS NOT DISTINCT FROM o.country GROUP BY 1, 2, 3)"""
    query = {"measures": ["country_day_revenue", "median_aov@total(country)", "median_aov@anchor(signup)"], "by": ["country"], "period": JANUARY, "as_of": "2026-03-31"}
    compiled = engine.compile(query)
    got = backend.query(compiled.sql)
    want = con.execute(f"""{days} SELECT CASE WHEN NOT small THEN country END, avg(r) FILTER (WHERE country IS NOT NULL), small FROM d
                           GROUP BY 1, 3 ORDER BY 3, 1""").fetchall()
    assert [(r[0], pytest.approx(r[1]), r[4]) for r in got] == want and [r[4] for r in got] == [False, True]
    together = con.execute(f"{days} SELECT avg(r) FROM (SELECT order_date, sum(r) r FROM d WHERE small AND country IS NOT NULL GROUP BY 1)").fetchone()[0]
    assert got[1][1] != pytest.approx(together) and got[0][2] is not None and got[0][3] is not None and got[1][2:4] == (None, None)
    assert [n.code for n in compiled.notes].count("EMPTY_IN_OTHER") == 2
    with pytest.raises(QueryError, match="counted from another anchor, not merged into is_other yet"):
        engine.compile({**query, "measures": ["median_aov@anchor(signup)"]})


# --- a window over dates on a nested measure over a formula, and in its formula: the groups of each row's window

# the months with orders, each with the last day its windows read: its own last day, not after as_of
MONTHS = f"""m AS (SELECT s, least(CAST(s + INTERVAL 1 MONTH - INTERVAL 1 DAY AS DATE), DATE '{AS_OF}') e
                   FROM (SELECT DISTINCT {M.format('order_date')} s FROM orders))"""
# ... and each customer's average order over the 14 days up to that day
AOV_14 = f"""WITH {MONTHS},
    c AS (SELECT m.s, o.customer_id, sum(o.amount) / count(*) v FROM m JOIN orders o ON CAST(o.order_date AS DATE) BETWEEN m.e - 13 AND m.e
          WHERE o.customer_id IS NOT NULL AND m.s <= DATE '{AS_OF}' GROUP BY 1, 2)
    SELECT m.s, (SELECT quantile_cont(c.v, 0.5) FROM c WHERE c.s = m.s){{}} FROM m ORDER BY 1"""
WINDOWS = {"aov_14": {"expr": "revenue@last(14, day) / nullif(orders@last(14, day), 0)"},
           "median_aov_14": {"agg": "median", "of": "aov_14", "per": "entity"},
           "week_share": {"expr": "revenue@last(7, day) / nullif(revenue, 0)"},
           "avg_week_share": {"agg": "avg", "of": "week_share", "per": "entity"},
           "best_country_day": {"agg": "max", "of": "daily_revenue", "per": "country"}}


def test_a_window_on_a_nested_formula_takes_the_groups_of_each_rows_window(backend, con):
    """median_aov@last(14, day) by month: the window goes down to revenue and orders, as any modifier, and the groups are
    the customers with an order in the 14 days up to the month's last day (20 March, as_of, in March): each one's average
    order over those days, then the median (DAX's MEDIANX over the customers under DATESINPERIOD). No month after
    as_of: no order after it is read. Not the month's own median customer. Alone, the rows are the months its windows hold orders in."""
    orders = f", (SELECT count(*) FROM orders o WHERE {M.format('o.order_date')} = m.s)"
    query = {"measures": ["median_aov@last(14, day)", "orders", "median_aov"], "by": ["month"], "as_of": AS_OF}
    engine = engine_on(backend, {})
    got = rows_of(backend, con, engine, {**query, "measures": query["measures"][:2]}, AOV_14.format(orders))
    assert len(got) == 3 and got[-1][0].isoformat() <= AS_OF and all(r[1] is not None for r in got)
    plain = backend.query(engine.sql(query))
    assert all(r[1] != pytest.approx(r[3]) for r in plain[:3])
    rows_of(backend, con, engine, {**query, "measures": ["median_aov@last(14, day)"]}, AOV_14.format(""))


def test_a_window_in_the_formula_of_a_nested_measure_follows_the_same_rule(backend, con):
    """median_aov_14 is the median per customer of revenue@last(14, day) / orders@last(14, day): the same measure with the
    window written in the formula, the same groups and values. avg_week_share reads a windowed and a plain measure: its
    groups are the customers with rows of either (an order in the month, or in the 7 days up to its last day), and a
    customer without orders in the window has 0 there, as a sum without rows."""
    engine = engine_on(backend, WINDOWS)
    orders = f", (SELECT count(*) FROM orders o WHERE {M.format('o.order_date')} = m.s)"
    rows_of(backend, con, engine, {"measures": ["median_aov_14", "orders"], "by": ["month"], "as_of": AS_OF}, AOV_14.format(orders))
    period = ["2026-01-01", AS_OF]
    got = rows_of(backend, con, engine, {"measures": ["avg_week_share", "buyers"], "by": ["month"], "period": period, "as_of": AS_OF},
                  f"""WITH {MONTHS},
                      c AS (SELECT m.s, o.customer_id, sum(CASE WHEN CAST(o.order_date AS DATE) > m.e - 7 THEN o.amount ELSE 0 END) / nullif(sum(o.amount), 0) v
                            FROM m JOIN orders o ON {M.format('o.order_date')} = m.s AND CAST(o.order_date AS DATE) <= DATE '{AS_OF}'
                            WHERE o.customer_id IS NOT NULL GROUP BY 1, 2)
                      SELECT s, avg(v), count(*) FROM c GROUP BY 1 ORDER BY 1""")
    assert all(0 < r[1] < 1 for r in got)


def test_a_nested_measure_per_day_with_a_window_is_a_moving_average(backend, con):
    """daily_revenue@last(7, day) by day: the average of the daily revenues of the days with orders among the 7 up to the
    row's day: the day of `per` is a day of the window, not the row's (Cube's rolling window over a daily measure). By
    month: over the last 7 days of the month. best_country_day@last(7, day), a nested measure over that one: the
    largest of the countries' such averages, each over its own days with orders."""
    days = "d AS (SELECT CAST(order_date AS DATE) d, sum(amount) v FROM orders GROUP BY 1)"
    engine = engine_on(backend, WINDOWS)
    got = rows_of(backend, con, engine, {"measures": ["daily_revenue@last(7, day)", "revenue"], "by": ["day"], "period": ["2026-03-01", AS_OF], "as_of": AS_OF},
                  f"""WITH {days}, r AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-03-01', DATE '{AS_OF}' + 1, INTERVAL 1 DAY))
                      SELECT r.d, (SELECT avg(d.v) FROM d WHERE d.d BETWEEN r.d - 6 AND r.d), coalesce((SELECT d.v FROM d WHERE d.d = r.d), 0) FROM r ORDER BY 1""")
    assert len(got) == 20 and all(r[1] != pytest.approx(r[2]) for r in got)
    rows_of(backend, con, engine, {"measures": ["daily_revenue@last(7, day)", "best_country_day@last(7, day)"], "by": ["month"], "as_of": AS_OF},
            f"""WITH {MONTHS}, {days},
                c AS (SELECT m.s, cu.country, CAST(o.order_date AS DATE) d, sum(o.amount) v FROM m JOIN orders o ON CAST(o.order_date AS DATE) BETWEEN m.e - 6 AND m.e
                      JOIN customers cu USING (customer_id) WHERE cu.country IS NOT NULL AND m.s <= DATE '{AS_OF}' GROUP BY 1, 2, 3)
                SELECT m.s, (SELECT avg(d.v) FROM d WHERE d.d BETWEEN m.e - 6 AND m.e AND m.s <= DATE '{AS_OF}'),
                       (SELECT max(v) FROM (SELECT avg(c.v) v FROM c WHERE c.s = m.s GROUP BY c.country)) FROM m ORDER BY 1""")


def test_ignoring_the_period_moves_the_end_of_the_window_and_keeps_its_groups(backend, con):
    """daily_revenue@ignore(period)@to_date(quarter) in a `period`: the window ends on as_of, as a windowed measure's with
    @ignore(period), and the groups are the days of the quarter up to it, not the days of `period`; without @ignore the
    window ends on the last day of `period`."""
    days = "d AS (SELECT CAST(order_date AS DATE) d, sum(amount) v FROM orders GROUP BY 1)"
    to = "SELECT avg(v) FROM d WHERE d BETWEEN DATE '2026-01-01' AND DATE"
    got = rows_of(backend, con, engine_on(backend, WINDOWS),
                  {"measures": ["daily_revenue@ignore(period)@to_date(quarter)", "daily_revenue@to_date(quarter)", "daily_revenue"], "by": [],
                   "period": ["2026-03-05", "2026-03-12"], "as_of": AS_OF},
                  f"""WITH {days} SELECT ({to} '{AS_OF}'), ({to} '2026-03-12'), (SELECT avg(v) FROM d WHERE d BETWEEN DATE '2026-03-05' AND DATE '2026-03-12')""")
    assert len({round(v, 6) for v in got[0]}) == 3


def test_a_window_on_a_nested_measure_is_explained_and_refused_where_a_window_is(backend):
    """The explanation names the window's groups; a window does not go with a step of life (as on any measure), and a
    second window is refused as on any measure."""
    engine = engine_on(backend, WINDOWS | {"best_week": {"agg": "max", "of": "revenue", "per": "life_week"}})
    assert engine.explain("median_aov@last(14, day)").splitlines()[1] == (
        "  median_aov@last(14, day): median over every entity with rows in the window of each row of "
        "(revenue@last(14, day) / NULLIF(orders@last(14, day), 0)), counted per entity")
    assert "with rows in the window of each row" in engine.explain("median_aov_14")
    with pytest.raises(QueryError, match="a window over dates does not go with a breakdown by life_week yet"):
        engine.compile({"measures": ["best_week@last(7, day)", "new_customers"], "by": ["cohort_month"], "as_of": AS_OF})
    with pytest.raises(QueryError, match="already inside another window"):
        engine.compile({"measures": ["median_aov_14@last(7, day)"], "by": ["month"], "as_of": AS_OF})
