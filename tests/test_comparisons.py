"""Comparisons with a shifted measure (`@delta`, `@relative_change`, `@shift(n, period)`), the moved rows read up to as_of, and
each fact's own last day of data (`watermark`): the engine against SQL written by hand on the raw tables
(docs/design/comparisons.md)."""
from __future__ import annotations

import re

import pytest
import yaml
from conftest import MODEL
from test_states_in_context import CUSTOMERS
from test_survival import LIVED, chain

from maratus import Engine, ModelError, QueryError, build
from maratus.drill import compile_rows

M = "CAST(date_trunc('month', {}) AS DATE)"


def test_the_difference_and_the_change_against_last_month(check):
    """revenue@delta(-1, month) is this month's revenue minus last month's, @relative_change that over last month's: empty
    in January (no orders in December: 0, and a change over 0 is empty, as Power BI's DIVIDE). On a derived measure each
    side is the formula in its context: the change of paid orders' average order, not a formula of changes."""
    check({"measures": ["revenue@delta(-1, month)", "revenue@relative_change(-1, month)", "aov@paid@relative_change(-1, month)"],
           "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": "2026-04-30"},
          f"""WITH m AS (SELECT {M.format('order_date')} m, sum(amount) r, sum(amount) FILTER (WHERE channel = 'paid') pr,
                                count(*) FILTER (WHERE channel = 'paid') pn
                         FROM orders JOIN campaigns USING (campaign_id) GROUP BY 1),
                  x AS (SELECT m.m, m.r, coalesce(p.r, 0) pr0, m.pr / nullif(m.pn, 0) a, p.pr / nullif(p.pn, 0) pa
                        FROM m LEFT JOIN m p ON p.m = m.m - INTERVAL 1 MONTH)
             SELECT m, r - pr0, (r - pr0) / nullif(pr0, 0), (a - pa) / nullif(pa, 0) FROM x
             WHERE m BETWEEN DATE '2026-01-01' AND DATE '2026-03-31' ORDER BY 1""")


def test_a_month_that_as_of_cuts_is_compared_with_the_same_days_of_last_month(check):
    """As of 20 March the March row holds 1-20 March, and last month's revenue there is 1-20 February (DAX's DATEADD over
    the days with data, Rill's comparison), not the whole of February; February holds the whole of January; April, after
    as_of, has nothing moved into it yet: empty, not 0. Notes: AFTER_AS_OF of April's row (the window's, the measures')."""
    as_of = "2026-03-20"
    check({"measures": ["revenue@shift(-1, month)", "revenue@relative_change(-1, month)", "revenue@to_date(month)@shift(-1, month)"],
           "by": ["month"], "period": ["2026-02-01", "2026-04-30"], "as_of": as_of},
          f"""WITH k AS (SELECT * FROM (VALUES (DATE '2026-02-01'), (DATE '2026-03-01'), (DATE '2026-04-01')) t(m)),
                  p AS (SELECT k.m, (SELECT sum(amount) FROM orders WHERE order_date >= k.m - INTERVAL 1 MONTH AND order_date < k.m
                                     AND order_date + INTERVAL 1 MONTH <= DATE '{as_of}') v FROM k),
                  n AS (SELECT {M.format('order_date')} m, sum(amount) v FROM orders WHERE order_date <= DATE '{as_of}' GROUP BY 1)
             SELECT p.m, CASE WHEN p.m <= DATE '{as_of}' THEN coalesce(p.v, 0) END,
                    (n.v - p.v) / nullif(p.v, 0), CASE WHEN p.m <= DATE '{as_of}' THEN coalesce(p.v, 0) END
             FROM p LEFT JOIN n USING (m) ORDER BY 1""", notes=2)


def test_by_day_the_moved_days_end_on_as_of(check):
    """By day, a month back: each day up to as_of reads the same day of February, a day after as_of is empty (it would
    read 21-25 February, a period as_of has not reached)."""
    as_of = "2026-03-20"
    check({"measures": ["revenue@shift(-1, month)", "revenue@delta(-1, month)"], "by": ["day"], "period": ["2026-03-15", "2026-03-25"], "as_of": as_of},
          f"""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-03-15', DATE '2026-03-26', INTERVAL 1 DAY)),
                  v AS (SELECT d.d, (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date = CAST(d.d - INTERVAL 1 MONTH AS DATE)) p,
                               (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date = d.d) n FROM d)
             SELECT d, CASE WHEN d <= DATE '{as_of}' THEN p END, CASE WHEN d <= DATE '{as_of}' THEN n - p END FROM v ORDER BY 1""", notes=1)


def test_the_previous_period_of_the_same_length(check):
    """shift(-1, period): 1-20 March (20 days) against 9-28 February; the change of the average order there."""
    check({"measures": ["revenue", "revenue@shift(-1, period)", "aov@relative_change(-1, period)"], "period": ["2026-03-01", "2026-03-20"], "as_of": "2026-04-30"},
          """WITH n AS (SELECT sum(amount) r, sum(amount) / count(*) a FROM orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-20'),
                  p AS (SELECT sum(amount) r, sum(amount) / count(*) a FROM orders WHERE order_date BETWEEN DATE '2026-02-09' AND DATE '2026-02-28')
             SELECT n.r, p.r, (n.a - p.a) / p.a FROM n, p""")


def test_the_previous_period_of_whole_months_moves_by_months(check):
    """A period of whole months moves by months, whatever their days: March and April (61 days) against January and
    February, each month by two months (61 days back would read 30 December - 30 January in March's row)."""
    check({"measures": ["revenue@shift(-1, period)", "revenue@shift(-2, month)"], "by": ["month"], "period": ["2026-03-01", "2026-04-30"], "as_of": "2026-04-30"},
          f"""WITH m AS (SELECT {M.format('order_date + INTERVAL 2 MONTH')} m, sum(amount) v FROM orders GROUP BY 1)
             SELECT m, v, v FROM m WHERE m BETWEEN DATE '2026-03-01' AND DATE '2026-04-30' ORDER BY 1""")


def test_a_comparison_names_its_shift_and_stands_alone(engine):
    """@delta and @relative_change name the shift they compare with; two comparisons, or one beside a share, are refused, and
    shift(n, period) needs `period`. A context that already has the shift compares a measure with itself: 0, with a note."""
    for ref in ["revenue@delta", "revenue@paid@relative_change", "revenue@share@delta", "revenue@parallel(-1, month)@delta(-1, month)",
                "revenue@relative_change(-1, month)@delta(-1, month)", "revenue@share(shift(-1, month))@relative_change(-1, month)"]:
        with pytest.raises(QueryError, match="@(delta|relative_change|share)"):
            engine.compile({"measures": [ref], "by": ["month"], "as_of": "2026-03-20"})
    with pytest.raises(QueryError, match="needs the request's `period`"):
        engine.compile({"measures": ["revenue@shift(-1, period)"], "by": ["month"], "as_of": "2026-03-20"})
    compiled = engine.compile({"measures": ["d@shift(-1, month)"], "formulas": {"d": "revenue@delta(-1, month)"}, "by": ["month"],
                               "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30"})
    assert [n.code for n in compiled.notes] == ["COMPARE_SAME"]


def test_a_share_or_a_comparison_of_a_flag_is_refused(engine):
    """A formula that compares is true or false: its share and its difference are no numbers, so the request is refused
    with the way out (until 16 Dec 2026 the database failed on a boolean divided by a boolean)."""
    for mods in ["share(paid)", "share(country)", "delta(-1, month)", "relative_change(-1, month)"]:
        with pytest.raises(QueryError, match=f"big@{re.escape(mods)}: big is a flag, true or false"):
            engine.compile({"measures": [f"big@{mods}"], "formulas": {"big": "revenue > 1000"}, "by": ["month"], "as_of": "2026-03-20"})
    engine.compile({"measures": ["big", "big@paid", "big@shift(-1, month)"], "formulas": {"big": "revenue > 1000"}, "by": ["month"], "as_of": "2026-03-20"})


def test_a_nested_measure_of_a_comparison_is_refused_when_the_model_is_loaded():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["median_change"] = {"agg": "median", "of": "revenue@relative_change(-1, month)", "per": "entity"}
    with pytest.raises(ModelError, match="makes a ratio or a difference"):
        build(raw)


# A fact that loads later than the others: its own last day of data (watermark) bounds what it is read up to.

AS_OF = "2026-03-20"
LOADED = {"ad_spend": "day <= DATE '2026-03-18'", "orders": "order_date <= DATE '2026-03-10'", "subscriptions": "started_on <= DATE '2026-03-12'"}


def marked(backend, con, facts: dict[str, object], top: bool | None = None, more: dict[str, dict] | None = None) -> Engine:
    """The shop with its spend loaded up to 18 March, its orders up to 10 March and its subscriptions started up to 12
    March (tables wmk_*), and these facts' `watermark` (the model's too, when given); `more`: measures and modifiers added."""
    for t, cond in LOADED.items():
        con.execute(f"CREATE OR REPLACE TABLE wmk_{t} AS SELECT * FROM {t} WHERE {cond}")
    tables = backend.load(list(LOADED), prefix="wmk_")
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for section, items in (more or {}).items():
        raw[section].update(items)
    for f, mark in facts.items():
        raw["facts"][f]["watermark"] = mark
    if top is not None:
        raw["watermark"] = top
    return Engine(build(raw), {t: tables.get(t, f"wmk_{t}") for t in LOADED}, dialect=backend.name)


def rows_equal(got: list[tuple], want: list[tuple]) -> None:
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert g == tuple(pytest.approx(v, rel=1e-9, abs=1e-9) if isinstance(v, float) else v for v in w), (g, w)


def _ask(backend, engine: Engine, request: dict) -> tuple[list[tuple], list[str]]:
    compiled = engine.compile(request)
    return backend.query(compiled.sql), [n.code for n in compiled.notes]


SPEND_BY_DAY = {"measures": ["revenue", "spend", "roas", "spend@last(3, day)", "spend@shift(-1, day)", "spend@to_date(month)"],
                "by": ["day"], "period": ["2026-03-15", "2026-03-22"], "as_of": AS_OF}


def _spend_by_day(last: str, as_of: str = AS_OF) -> str:
    """The rows of SPEND_BY_DAY by hand: spend known up to `last` (SQL); revenue of the orders loaded, without a watermark: 0
    on the days up to as_of it has no rows for."""
    return f"""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-03-15', DATE '2026-03-23', INTERVAL 1 DAY)),
                    s AS (SELECT day, sum(cost) c FROM wmk_ad_spend GROUP BY 1),
                    r AS (SELECT order_date, sum(amount) v FROM wmk_orders GROUP BY 1),
                    w AS (SELECT least(DATE '{as_of}', {last}) w)
               SELECT d.d, CASE WHEN d.d <= DATE '{as_of}' OR r.v IS NOT NULL THEN coalesce(r.v, 0) END,
                      CASE WHEN d.d <= w THEN coalesce(s.c, 0) END,
                      CASE WHEN d.d <= w THEN coalesce(r.v, 0) / nullif(coalesce(s.c, 0), 0) END,
                      CASE WHEN d.d <= w THEN (SELECT coalesce(sum(c), 0) FROM s WHERE day BETWEEN d.d - 2 AND d.d) END,
                      CASE WHEN d.d <= w THEN (SELECT coalesce(sum(c), 0) FROM s WHERE day = d.d - 1) END,
                      CASE WHEN d.d <= w THEN (SELECT coalesce(sum(c), 0) FROM s WHERE day BETWEEN DATE '2026-03-01' AND d.d) END
               FROM d CROSS JOIN w LEFT JOIN s ON s.day = d.d LEFT JOIN r ON r.order_date = d.d ORDER BY 1"""


def test_a_fact_that_loads_later_is_read_up_to_its_last_day(backend, con):
    """Spend loaded up to 18 March, as of 20 March: spend, its window, its shift and ROAS are empty on 19-22 March, not
    0 (ROAS would be huge with a spend of 0), while revenue keeps its values; the window and the shift stop on 18 March."""
    got, notes = _ask(backend, marked(backend, con, {"spend": True}), SPEND_BY_DAY)
    rows_equal(got, con.execute(_spend_by_day("(SELECT max(day) FROM wmk_ad_spend)")).fetchall())
    assert notes.count("WATERMARK") == 1


def test_a_watermark_of_sql_and_one_for_the_whole_model(backend, con):
    """SQL over the fact's table (the last complete day: the day before its latest row), and `watermark: true` for the
    whole model with `false` on spend: then spend is read up to as_of, 0 on the days it has no rows for."""
    got, _ = _ask(backend, marked(backend, con, {"spend": "max(day) - INTERVAL 1 DAY"}), SPEND_BY_DAY)
    rows_equal(got, con.execute(_spend_by_day("(SELECT max(day) - 1 FROM wmk_ad_spend)")).fetchall())
    got, notes = _ask(backend, marked(backend, con, {"spend": False}, top=True), {**SPEND_BY_DAY, "measures": ["spend", "spend@last(3, day)"]})
    want = con.execute(f"""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-03-15', DATE '2026-03-23', INTERVAL 1 DAY))
                           SELECT d.d, CASE WHEN d.d <= DATE '{AS_OF}' THEN (SELECT coalesce(sum(cost), 0) FROM wmk_ad_spend WHERE day = d.d) END,
                                  CASE WHEN d.d <= DATE '{AS_OF}' THEN (SELECT coalesce(sum(cost), 0) FROM wmk_ad_spend WHERE day BETWEEN d.d - 2 AND d.d) END
                           FROM d ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert "WATERMARK" not in notes


def test_a_life_window_counts_the_cohorts_old_enough_by_the_last_day_of_orders(backend, con):
    """Orders loaded up to 10 March, as of 20 March: buyers in the first 7 days count the cohorts up to 4 March (7 days
    lived by 10 March), not up to 14 March, whose days of life after 10 March are not loaded yet; a week of younger
    cohorts is empty. The model's `watermark: true` reads every fact so: the customers too (their cohort table)."""
    request = {"measures": ["buyers@D7", "new_customers"], "by": ["cohort_week"], "period": ["2026-02-16", "2026-03-15"], "as_of": AS_OF}
    got, notes = _ask(backend, marked(backend, con, {"customers": False}, top=True), request)
    want = con.execute("""WITH w AS (SELECT max(order_date) w FROM wmk_orders),
                              c AS (SELECT customer_id, first_order_date f, CAST(date_trunc('week', first_order_date) AS DATE) k FROM customers
                                    WHERE first_order_date BETWEEN DATE '2026-02-16' AND DATE '2026-03-15')
                         SELECT c.k, CASE WHEN min(c.f) <= any_value(w.w) - 6 THEN count(DISTINCT o.customer_id) FILTER (WHERE c.f <= w.w - 6) END,
                                count(DISTINCT c.customer_id)
                         FROM c CROSS JOIN w LEFT JOIN wmk_orders o ON o.customer_id = c.customer_id AND o.order_date - c.f < 7
                         GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert "WATERMARK" in notes


def test_a_state_is_read_on_the_last_day_of_its_data(backend, con):
    """Subscriptions loaded up to the last start of 12 March: subscribers are read on each day up to it and are empty
    after it (a subscription started on 13 March is not loaded yet), as on a day after as_of; without a calendar key
    the state is read on that day, not on as_of."""
    engine = marked(backend, con, {"subscriptions": True})
    held = "started_on <= {d} AND (ended_on IS NULL OR ended_on > {d})"
    got, _ = _ask(backend, engine, {"measures": ["subscribers", "mrr@shift(-1, day)"], "by": ["day"], "period": ["2026-03-09", "2026-03-15"], "as_of": AS_OF})
    want = con.execute(f"""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-03-09', DATE '2026-03-16', INTERVAL 1 DAY)),
                               w AS (SELECT max(started_on) w FROM wmk_subscriptions)
                          SELECT d.d, CASE WHEN d.d <= w.w THEN (SELECT count(DISTINCT customer_id) FROM wmk_subscriptions WHERE {held.format(d='d.d')}) END,
                                 CASE WHEN d.d <= w.w THEN (SELECT coalesce(sum(mrr), 0) FROM wmk_subscriptions WHERE {held.format(d='d.d - 1')}) END
                          FROM d CROSS JOIN w ORDER BY 1""").fetchall()
    rows_equal(got, want)
    got, _ = _ask(backend, engine, {"measures": ["subscribers"], "as_of": AS_OF})
    want = con.execute(f"""SELECT count(DISTINCT customer_id) FROM wmk_subscriptions, (SELECT max(started_on) w FROM wmk_subscriptions) m
                           WHERE {held.format(d='m.w')}""").fetchall()
    rows_equal(got, want)


def test_the_cells_of_a_triangle_are_lived_by_the_last_day_of_orders(backend, con):
    """Orders loaded up to 10 March, as of 20 March: January has lived five weeks of life by 10 March (not six, by 20
    March), February one (not three); the survival curve counts the cohorts that lived each week by then, and
    projected(buyers) estimates February's weeks 1 to 4, flagged is_estimate, where buyers is empty (it read 0 there: no
    order after 10 March is loaded, which the curve took for customers lost)."""
    last = "2026-03-10"
    cells = f"""SELECT '' AS g, c.m, CAST(k.k AS INTEGER) AS k,
                       (SELECT count(DISTINCT o.customer_id) FROM wmk_orders o JOIN {CUSTOMERS} x USING (customer_id)
                        WHERE x.m = c.m AND o.order_date - x.a BETWEEN 7 * k.k AND 7 * k.k + 6) AS x,
                       (SELECT count(*) FROM customers WHERE CAST(date_trunc('month', first_order_date) AS DATE) = c.m) AS n,
                       {LIVED.format(as_of=last, last='7 * k.k + 6')} AS lived
                FROM (SELECT DISTINCT m FROM {CUSTOMERS} t WHERE t.a <= DATE '{last}' AND {LIVED.format(as_of=last, last='6')}) c, range(0, 5) k(k)"""
    request = {"measures": ["buyers", "new_customers", "km", "p"], "by": ["cohort_month", "life_week"], "as_of": AS_OF,
               "formulas": {"km": "survival(buyers, new_customers)", "p": "projected(buyers)"}}
    got, notes = _ask(backend, marked(backend, con, {"orders": True}), request)
    want = con.execute(f"""WITH r AS ({chain(cells, 'm', 'k', 'x', 'n', 's', 'e', 'lived')})
                           SELECT m, k, CASE WHEN lived THEN x END, CASE WHEN lived THEN n END, s, e, NOT lived FROM r ORDER BY 1, 2""").fetchall()
    rows_equal(got, want)
    assert [(r[0].month, r[1]) for r in got if r[-1]] == [(2, 1), (2, 2), (2, 3), (2, 4)] and "PROJECTED" in notes


def test_complete_and_a_cohort_after_the_last_day_of_orders(backend, con):
    """Orders loaded up to 10 March, as of 20 March: complete(buyers@D7) is true for the cohort weeks that end by 4 March
    (7 days lived by 10 March), not by 14 March; and the orders of the cohort week of 16 March, which starts after the
    last day of orders, are empty, not 0 (the customers table knows that cohort, the orders do not yet)."""
    request = {"measures": ["orders", "new_customers", "done"], "by": ["cohort_week"], "cohort": ["2026-02-16", "2026-03-20"], "as_of": AS_OF,
               "formulas": {"done": "complete(buyers@D7)"}}
    got, _ = _ask(backend, marked(backend, con, {"orders": True}), request)
    want = con.execute("""WITH w AS (SELECT max(order_date) w FROM wmk_orders),
                              c AS (SELECT customer_id, CAST(date_trunc('week', first_order_date) AS DATE) k FROM customers
                                    WHERE first_order_date BETWEEN DATE '2026-02-16' AND DATE '2026-03-20')
                         SELECT c.k, CASE WHEN c.k <= any_value(w.w) THEN count(o.order_id) END, count(DISTINCT c.customer_id),
                                c.k + 6 <= any_value(w.w) - 6
                         FROM c CROSS JOIN w LEFT JOIN wmk_orders o ON o.customer_id = c.customer_id GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert [r[3] for r in got] == [True, True, False, False, False] and got[-1][1] is None and got[-2][1] is not None


def test_a_forecast_and_a_score_stop_at_the_last_day_of_orders(backend, con):
    """Orders loaded up to Tuesday 10 March, as of 20 March, by week: the week of 9 March holds two days of orders, so
    the forecast starts there (not after as_of) and the line is fitted on the nine whole weeks before; the score of that
    week is empty, as of every week after. The rows end with the second week forecast, 16 March."""
    request = {"measures": ["orders", "fc", "z"], "by": ["week"], "period": ["2026-01-05", "2026-03-22"], "as_of": AS_OF,
               "formulas": {"fc": "forecast(orders, 2, linear)", "z": "zscore(orders, 3)"}}
    got, notes = _ask(backend, marked(backend, con, {"orders": True}), request)
    want = con.execute("""
        WITH s AS (SELECT CAST(range AS DATE) w, (SELECT count(*) FROM wmk_orders o WHERE CAST(date_trunc('week', o.order_date) AS DATE) = CAST(range AS DATE)) v
                   FROM range(DATE '2026-01-05', DATE '2026-03-23', INTERVAL 7 DAY)),
             x AS (SELECT *, row_number() OVER (ORDER BY w) x FROM s),
             f AS (SELECT regr_slope(v, x) b, regr_intercept(v, x) a FROM x WHERE w < DATE '2026-03-09'),
             z AS (SELECT w, (v - avg(v) OVER p) / nullif(stddev_samp(v) OVER p, 0) z, count(*) OVER p n FROM x WHERE w < DATE '2026-03-09'
                   WINDOW p AS (ORDER BY w ROWS BETWEEN 3 PRECEDING AND 1 PRECEDING))
        SELECT x.w, CASE WHEN x.w <= DATE '2026-03-10' THEN x.v END, CASE WHEN x.w < DATE '2026-03-09' THEN x.v ELSE a + b * x.x END,
               CASE WHEN z.n = 3 THEN z.z END, x.w IN (DATE '2026-03-09', DATE '2026-03-16')
        FROM x CROSS JOIN f LEFT JOIN z USING (w) ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert len(got) == 11 and notes.count("FORECAST") == 2


def test_as_of_in_a_condition_is_the_last_day_of_the_fact(backend, con):
    """`{as_of}` in the `where` of a measure is the last day known of the measure's fact: orders loaded up to 10 March,
    as of 20 March, "the last 5 days" are 6 to 10 March, the latest five days the orders have (with the request's day
    they were 16 to 20 March, where no order is loaded: 0, a store that stopped selling)."""
    more = {"measures": {"late_orders": {"fact": "orders", "agg": "count", "where": "order_date > {as_of} - 5"}}}
    got, _ = _ask(backend, marked(backend, con, {"orders": True}, more=more), {"measures": ["late_orders", "orders"], "as_of": AS_OF})
    want = con.execute("""SELECT count(*) FILTER (WHERE order_date > w - 5), count(*)
                          FROM wmk_orders, (SELECT max(order_date) w FROM wmk_orders) m""").fetchall()
    rows_equal(got, want)
    assert got[0][0] > 0
    got, _ = _ask(backend, marked(backend, con, {}, more=more), {"measures": ["late_orders"], "as_of": AS_OF})      # no watermark: the request's day
    assert got == [(0,)]


def test_a_period_after_the_last_day_of_orders_is_empty_for_every_kind_of_measure(backend, con):
    """Orders loaded up to 10 March. A `period` that starts after that day (1 to 20 May, as of 30 June) holds nothing
    known of the orders: empty, not 0, with the note (the customers, without a watermark, are counted). And by month as
    of 20 April, April starts after 10 March: empty for the orders and for the orders a month back too (their moved
    days, 1 to 10 April, are days nothing is known of), where March shows February's first 10 days."""
    engine = marked(backend, con, {"orders": True})
    got, notes = _ask(backend, engine, {"measures": ["orders", "new_customers"], "period": ["2026-05-01", "2026-05-20"], "as_of": "2026-06-30"})
    want = con.execute("""SELECT CASE WHEN DATE '2026-05-01' <= (SELECT max(order_date) FROM wmk_orders) THEN count(*) END,
                                 (SELECT count(*) FROM customers WHERE first_order_date BETWEEN DATE '2026-05-01' AND DATE '2026-05-20')
                          FROM wmk_orders WHERE order_date BETWEEN DATE '2026-05-01' AND DATE '2026-05-20'""").fetchall()
    rows_equal(got, want)
    assert got[0][0] is None and "WATERMARK" in notes
    request = {"measures": ["orders", "orders@shift(-1, month)", "new_customers"], "by": ["month"], "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-04-20"}
    got, _ = _ask(backend, engine, request)
    month = "CAST(date_trunc('month', {}) AS DATE)"
    want = con.execute(f"""
        WITH w AS (SELECT max(order_date) w FROM wmk_orders),
             m AS (SELECT CAST(range AS DATE) m FROM range(DATE '2026-02-01', DATE '2026-05-01', INTERVAL 1 MONTH))
        SELECT m.m,
               CASE WHEN m.m <= w.w THEN (SELECT count(*) FROM wmk_orders o WHERE {month.format('o.order_date')} = m.m) END,
               CASE WHEN m.m <= w.w THEN (SELECT count(*) FROM wmk_orders o WHERE {month.format("o.order_date + INTERVAL 1 MONTH")} = m.m
                                                AND o.order_date + INTERVAL 1 MONTH <= w.w) END,
               (SELECT count(*) FROM customers c WHERE {month.format('c.first_order_date')} = m.m)
        FROM m CROSS JOIN w ORDER BY 1""").fetchall()
    rows_equal(got, want)
    assert got[2][1:3] == (None, None) and got[1][2] > 0


def test_the_rows_behind_a_cell_of_a_fact_with_a_watermark(backend, con):
    """The rows behind March's revenue, the orders known up to 3 March (a week before the last one loaded): the orders
    of 1 to 3 March (the statement read the last day without its CTE: an error on every database)."""
    engine = marked(backend, con, {"orders": "max(order_date) - INTERVAL 7 DAY"})
    request = {"measures": ["revenue"], "by": ["month"], "as_of": AS_OF}
    c = compile_rows(engine.model, request, {"month": "2026-03-01"}, "revenue", (), 10_000, engine.tables, engine.dialect)
    got = backend.query(c.sql)
    want = con.execute("SELECT count(*), sum(amount) FROM wmk_orders WHERE order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-03'").fetchone()
    assert (len(got), sum(float(r[-1]) for r in got)) == (want[0], pytest.approx(float(want[1]))) and want[0] > 0


def test_a_nested_measure_makes_the_cells_all_its_facts_have_lived(backend, con):
    """arpu per customer (revenue over new customers: the orders and the customers) by cohort month and week of life,
    the orders known up to 3 March and the customers up to 12 March, as of 20 March: the only measure, it makes the
    cells both facts have lived, by 3 March (January's four weeks), not those one of them has (by 12 March: January's
    fifth week and February's first, where it has no value)."""
    more = {"measures": {"arpu_each": {"agg": "avg", "of": "arpu", "per": "entity"}}}
    engine = marked(backend, con, {"orders": "max(order_date) - INTERVAL 7 DAY", "customers": "min(DATE '2026-03-12')"}, more=more)
    got, _ = _ask(backend, engine, {"measures": ["arpu_each"], "by": ["cohort_month", "life_week"], "as_of": AS_OF})
    want = con.execute("""
        SELECT DATE '2026-01-01', CAST(k.k AS INTEGER),
               (SELECT avg(r) FROM (SELECT sum(o.amount) r FROM wmk_orders o JOIN customers c USING (customer_id)
                                    WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' AND o.order_date <= DATE '2026-03-03'
                                      AND o.order_date - c.first_order_date BETWEEN 7 * k.k AND 7 * k.k + 6 GROUP BY o.customer_id))
        FROM range(0, 4) k(k) ORDER BY 2""").fetchall()
    rows_equal(got, want)


def test_a_measure_over_all_cohorts_is_judged_by_the_cell_of_its_row(backend, con):
    """revenue@total(cohort_month) beside new_subscriptions by cohort month and week of life, the cohorts of 1 January to
    10 February, the orders known up to 3 March and the subscriptions up to 12 March, as of 20 March. The rows are the
    cells the subscriptions have lived (January's five weeks, February's four). The revenue of the cohorts together is
    empty in a row whose own cohort has not lived the week by 3 March (January's fifth, February's fourth: the orders
    know nothing of that row yet), and has its value in the others: the cell is the row's, with the cohort key the
    measure leaves out (the engine judged it by the keys the measure keeps: empty in January's fourth week, which January
    has lived, where the same request without a watermark, as of 3 March, has the value). The value adds up the cohorts
    that have lived the week by 3 March: both in the first three, January alone in the fourth (it was 0 there, as
    February had not lived it)."""
    engine = marked(backend, con, {"orders": "max(order_date) - INTERVAL 7 DAY", "subscriptions": True})
    request = {"measures": ["new_subscriptions", "revenue@total(cohort_month)"], "by": ["cohort_month", "life_week"],
               "cohort": ["2026-01-01", "2026-02-10"], "as_of": AS_OF}
    got, _ = _ask(backend, engine, request)
    want = con.execute("""
        WITH c AS (SELECT customer_id, first_order_date AS a, CAST(date_trunc('month', first_order_date) AS DATE) AS m FROM customers
                   WHERE first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-02-10'),
             w AS (SELECT (SELECT max(order_date) - 7 FROM wmk_orders) AS o, (SELECT max(started_on) FROM wmk_subscriptions) AS s),
             cell AS (SELECT m.m, CAST(k.k AS INTEGER) AS k,       -- the day the whole cohort of the row has lived the week
                             least(CAST(m.m + INTERVAL 1 MONTH AS DATE) - 1, DATE '2026-02-10') + CAST(7 * k.k + 6 AS INTEGER) AS done
                      FROM (SELECT DISTINCT m FROM c) m, range(0, 8) k(k))
        SELECT cell.m, cell.k,
               (SELECT count(*) FROM wmk_subscriptions s JOIN c USING (customer_id)
                WHERE c.m = cell.m AND s.started_on - c.a BETWEEN 7 * cell.k AND 7 * cell.k + 6),
               CASE WHEN cell.done <= w.o THEN
                   (SELECT coalesce(sum(o.amount), 0) FROM wmk_orders o JOIN c USING (customer_id) JOIN cell x ON x.m = c.m AND x.k = cell.k
                    WHERE o.order_date <= w.o AND o.order_date - c.a BETWEEN 7 * cell.k AND 7 * cell.k + 6
                      AND x.done <= w.o) END                 -- of the cohorts that have lived the week, each on its own
        FROM cell CROSS JOIN w WHERE cell.done <= w.s ORDER BY 1, 2""").fetchall()
    rows_equal(got, want)
    alone = con.execute("""SELECT sum(o.amount) FROM wmk_orders o JOIN customers c USING (customer_id)
                           WHERE c.first_order_date BETWEEN DATE '2026-01-01' AND DATE '2026-01-31' AND o.order_date - c.first_order_date BETWEEN 21 AND 27
                             AND o.order_date <= (SELECT max(order_date) - 7 FROM wmk_orders)""").fetchone()[0]
    assert [(r[0].month, r[1]) for r in got if r[3] is None] == [(1, 4), (2, 3)] and got[3][3] == pytest.approx(float(alone)) and alone > 0


def test_a_dimension_from_a_measure_is_lived_by_the_last_day_of_its_fact(backend, con):
    """orders_d7 (the orders of a customer's first 7 days) with the orders loaded up to 10 March, as of 20 March: a
    customer first seen after 4 March has not lived 7 days of loaded orders and has no value, not a count of a part."""
    request = {"measures": ["new_customers"], "by": ["orders_d7"], "cohort": ["2026-02-16", "2026-03-20"], "as_of": AS_OF}
    got, _ = _ask(backend, marked(backend, con, {"orders": True}), request)
    want = con.execute("""WITH w AS (SELECT max(order_date) w FROM wmk_orders),
                              c AS (SELECT cu.customer_id, CASE WHEN cu.first_order_date <= w.w - 6 THEN
                                        (SELECT count(*) FROM wmk_orders o WHERE o.customer_id = cu.customer_id AND o.order_date - cu.first_order_date < 7) END d
                                    FROM customers cu CROSS JOIN w WHERE cu.first_order_date BETWEEN DATE '2026-02-16' AND DATE '2026-03-20')
                         SELECT d, count(*) FROM c GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    rows_equal(got, want)
    young = con.execute("SELECT count(*) FROM customers WHERE first_order_date BETWEEN DATE '2026-03-05' AND DATE '2026-03-20'").fetchone()[0]
    assert got[-1] == (None, young) and young > 0


def test_a_watermark_is_checked_when_the_model_is_loaded():
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for bad, match in [({"facts": {"spend": 7}}, "watermark"), ({"facts": {"spend": "max({country})"}}, "watermark"), ({"top": "yes"}, "watermark")]:
        r = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
        if "top" in bad:
            r["watermark"] = bad["top"]
        else:
            r["facts"]["spend"]["watermark"] = bad["facts"]["spend"]
        with pytest.raises(ModelError, match=match):
            build(r)
    assert build(raw).facts["spend"].watermark is None
