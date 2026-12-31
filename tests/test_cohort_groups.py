"""The average cohort: a nested measure per a cohort key (`per: cohort_month`), each cohort weighing the same
(docs/design/nested-contexts.md, decision 5). The engine against SQL written by hand on the raw tables.

The example's cohorts are the months of the first order, January to April (110, 128, 135 and 27 customers, the last
first order on 18 April). As of 20 April the last cohort day old enough for 30 days of life is 22 March: January and
February have lived them whole, March in part, April not at all."""
from __future__ import annotations

import pytest
from test_comparisons import AS_OF as WMK_AS_OF
from test_comparisons import _ask, marked, rows_equal
from test_nested_contexts import M, engine_on, engine_with, rows_of

from maratus import ModelError

AS_OF, OLD = "2026-04-20", "2026-03-22"
COHORTS = {"cohort_arpu": {"agg": "avg", "of": "arpu@D30", "per": "cohort_month"},
           "cohort_revenue": {"agg": "avg", "of": "revenue", "per": "cohort_month"},
           "cohort_curve": {"agg": "avg", "of": "arpu", "per": "cohort_month"},
           "week_country": {"agg": "avg", "of": "revenue@D7", "per": ["cohort_week", "country"]}}
# a customer with the month of the first order; a cohort month with its size and its last day; its revenue of 30 days of life
C = f"""c AS (SELECT customer_id, country, first_order_date f, {M.format('first_order_date')} m FROM customers),
        n AS (SELECT m, count(*) n, CAST(m + INTERVAL 1 MONTH AS DATE) - 1 l FROM c GROUP BY 1),
        d30 AS (SELECT c.m, sum(o.amount) r FROM orders o JOIN c USING (customer_id) WHERE o.order_date - c.f BETWEEN 0 AND 29 GROUP BY 1)"""
# arpu@D30 of the cohort days old enough {where}: what a row of an answer shows (a part of a cohort too)
PART = f"""(SELECT sum(o.amount) FROM orders o JOIN c USING (customer_id) WHERE c.f <= DATE '{OLD}' AND o.order_date - c.f BETWEEN 0 AND 29 {{where}})
           / (SELECT count(*) FROM c WHERE f <= DATE '{OLD}' {{where}})"""


def codes(engine, query: dict) -> list[str]:
    return [n.code for n in engine.compile(query).notes]


def test_a_nested_measure_per_a_cohort_key_is_the_average_cohort(backend, con):
    """cohort_arpu: arpu@D30 of each cohort month, then their average, a cohort of 110 weighing as one of 135; not the
    pooled arpu@D30 next to it (every customer weighing the same). A cohort counts once the whole of it has lived the 30
    days: January and February, not the part of March that has (which a row by cohort_month shows, with a note), so the
    answer says which cohorts are left out. Without a life window every cohort with rows is a group, as a calendar grain."""
    engine = engine_on(backend, COHORTS)
    query = {"measures": ["cohort_arpu", "arpu@D30", "cohort_revenue"], "by": [], "as_of": AS_OF}
    got = rows_of(backend, con, engine, query,
                  f"""WITH {C} SELECT (SELECT avg(d30.r / n.n) FROM n JOIN d30 USING (m) WHERE n.l <= DATE '{OLD}'), {PART.format(where='')},
                                      (SELECT avg(r) FROM (SELECT c.m, sum(o.amount) r FROM orders o JOIN c USING (customer_id) GROUP BY 1))""")
    # the data tells the three readings apart: the average cohort, every customer pooled, March's part counted as a cohort
    part = con.execute(f"""WITH {C} SELECT avg(v) FROM (SELECT c.m, sum(o.amount) FILTER (WHERE o.order_date - c.f BETWEEN 0 AND 29)
                                                               / count(DISTINCT c.customer_id) v
                                                        FROM c LEFT JOIN orders o USING (customer_id) WHERE c.f <= DATE '{OLD}' GROUP BY 1)""").fetchone()[0]
    assert len({round(v) for v in (got[0][0], got[0][1], part)}) == 3
    note = next(n for n in engine.compile(query).notes if n.code == "YOUNG_COHORTS" and "cohort is a group" in n)
    assert f"per cohort_month: a cohort is a group once the whole of it has lived D30 by as_of ({AS_OF}): the cohorts with a day after {OLD}" in str(note)


def test_a_cohort_of_per_in_a_row_of_its_own_is_empty_until_the_whole_of_it_has_lived_the_window(backend, con):
    """By cohort_month a cohort is the only group of its row: the cohort's own arpu@D30, and empty in March's row, where
    arpu@D30 shows the part old enough (PARTLY_LIVED). With `cohort` ending on the last day old enough the cohort of March
    is its days up to it, all of which have lived the window: a group, in its row and in the average."""
    engine = engine_on(backend, COHORTS)
    by = {"measures": ["cohort_arpu", "arpu@D30"], "by": ["cohort_month"], "as_of": AS_OF}
    part = PART.format(where="AND c.m = n.m")
    got = rows_of(backend, con, engine, by, f"""WITH {C} SELECT n.m, CASE WHEN n.l <= DATE '{OLD}' THEN d30.r / n.n END, {part}
                                                FROM n LEFT JOIN d30 USING (m) WHERE n.m <= DATE '{OLD}' ORDER BY 1""")
    assert [r[1] is None for r in got] == [False, False, True] and got[2][2] is not None
    assert codes(engine, by) == ["AFTER_AS_OF", "PARTLY_LIVED", "YOUNG_COHORTS"]
    upto = {"cohort": ["2026-01-01", OLD]}
    rows_of(backend, con, engine, by | upto, f"WITH {C} SELECT n.m, {part}, {part} FROM n WHERE n.m <= DATE '{OLD}' ORDER BY 1")
    rows_of(backend, con, engine, {"measures": ["cohort_arpu"], "by": [], "as_of": AS_OF} | upto,
            f"WITH {C} SELECT avg(v) FROM (SELECT {part} v FROM n WHERE n.m <= DATE '{OLD}')")
    assert codes(engine, by | upto) == []


def test_the_average_cohort_in_rows_of_a_dimension_in_total_rows_and_over_all_of_them(backend, con):
    """By country: the average over the cohort months of each country's arpu@D30 (a cohort of a country with customers
    and no order in its 30 days counts as 0, as its row does); the total row is the average cohort of all countries, not
    the average of the rows; @total(country) goes down as for any `per`: the same in every row."""
    rows_of(backend, con, engine_on(backend, COHORTS),
            {"measures": ["cohort_arpu", "cohort_arpu@total(country)"], "by": ["country"], "as_of": AS_OF, "totals": True},
            f"""WITH {C}, k AS (SELECT c.m, c.country, count(DISTINCT c.customer_id) n, sum(o.amount) FILTER (WHERE o.order_date - c.f BETWEEN 0 AND 29) r
                                FROM c LEFT JOIN orders o USING (customer_id) GROUP BY 1, 2),
                     t AS (SELECT avg(d30.r / n.n) v FROM n JOIN d30 USING (m) WHERE n.l <= DATE '{OLD}')
                SELECT k.country, avg(coalesce(k.r, 0) / k.n), (SELECT v FROM t), FALSE FROM k JOIN n USING (m) WHERE n.l <= DATE '{OLD}' GROUP BY 1
                UNION ALL SELECT NULL, v, v, TRUE FROM t ORDER BY 4, 1 NULLS LAST""")


def test_the_average_cohort_by_a_step_of_life_goes_over_the_cohorts_that_have_lived_the_step(backend, con):
    """The average cohort's curve: by life_month, each cohort's revenue of the step over its size, then the average over
    the cohorts the whole of which have lived the step (a cell of the triangle): three cohorts in the first month of life
    as of 9 May, two in the second. The answer says so, and not that no step is lived without `cohort` (LIFE_UNBOUNDED:
    the cohorts are those of `per`)."""
    engine, as_of = engine_on(backend, COHORTS), "2026-05-09"
    query = {"measures": ["cohort_curve", "cohort_revenue"], "by": ["life_month"], "as_of": as_of}
    cells = f"""o AS (SELECT c.m, CAST(floor((o.order_date - c.f) / 30) AS INTEGER) s, sum(o.amount) r FROM orders o JOIN c USING (customer_id) GROUP BY 1, 2),
                lived AS (SELECT o.*, n.n FROM o JOIN n USING (m) WHERE least(n.l, DATE '{as_of}') + o.s * 30 + 29 <= DATE '{as_of}')"""
    got = rows_of(backend, con, engine, query, f"WITH {C}, {cells} SELECT s, avg(r / n), avg(r) FROM lived GROUP BY 1 ORDER BY 1")
    assert con.execute(f"WITH {C}, {cells} SELECT s, count(*) FROM lived GROUP BY 1 ORDER BY 1").fetchall() == [(0, 3), (1, 2)]
    # the data has cells not lived yet (April's first month, March's second): counted, they would change both steps
    every = con.execute(f"WITH {C}, {cells} SELECT s, avg(r) FROM o GROUP BY 1 ORDER BY 1").fetchall()
    assert all(g[2] != pytest.approx(e[1]) for g, e in zip(got, every))
    assert codes(engine, query) == ["YOUNG_COHORTS"]


def test_per_several_keys_with_a_cohort_key_groups_by_each_cohort_of_each_value(backend, con):
    """per: [cohort_week, country]: a group is a cohort week of a country, counted once the whole week has lived its 7 days
    (the last cohort day old enough is 14 April: the week of 13 April is left out, though its first days have)."""
    week = "c AS (SELECT customer_id, country, first_order_date f, CAST(date_trunc('week', first_order_date) AS DATE) w FROM customers)"
    first = """SELECT avg(r) FROM (SELECT c.w, c.country, sum(o.amount) r FROM orders o JOIN c USING (customer_id)
                                    WHERE o.order_date - c.f BETWEEN 0 AND 6 AND c.country IS NOT NULL AND {old} <= DATE '2026-04-14' GROUP BY 1, 2)"""
    got = rows_of(backend, con, engine_on(backend, COHORTS), {"measures": ["week_country"], "by": [], "as_of": AS_OF}, f"WITH {week} {first.format(old='c.w + 6')}")
    assert got[0][0] != pytest.approx(con.execute(f"WITH {week} {first.format(old='c.f')}").fetchone()[0])     # the days old enough of the last week


def test_the_average_cohort_of_a_fact_with_a_watermark_is_judged_by_its_last_day_of_data(backend, con):
    """The orders known up to 3 March (a week before the last one loaded), as of 20 March. week_revenue@D30: the cohort
    weeks the whole of which have lived 30 days by 3 March (those ending by 2 February), not by as_of (two weeks more).
    By life_week, the average cohort week's curve: a week of life counts the cohort weeks that have lived it by 3 March,
    each judged on its own (it was empty in every row: the row's cohorts together, every one up to 3 March, had lived
    no week)."""
    more = {"measures": {"week_revenue": {"agg": "avg", "of": "revenue", "per": "cohort_week"}}}
    engine = marked(backend, con, {"orders": "max(order_date) - INTERVAL 7 DAY"}, more=more)
    weeks = """c AS (SELECT customer_id, first_order_date a, CAST(date_trunc('week', first_order_date) AS DATE) w FROM customers),
               wm AS (SELECT max(order_date) - 7 AS o FROM wmk_orders)"""
    d30 = f"""WITH {weeks} SELECT avg(r) FROM (SELECT c.w, sum(o.amount) r FROM wmk_orders o JOIN c USING (customer_id) CROSS JOIN wm
                                               WHERE o.order_date - c.a BETWEEN 0 AND 29 AND c.w + 6 + 29 <= {{known}} GROUP BY 1)"""
    got, notes = _ask(backend, engine, {"measures": ["week_revenue@D30"], "by": [], "as_of": WMK_AS_OF})
    rows_equal(got, con.execute(d30.format(known="wm.o")).fetchall())
    assert got[0][0] != pytest.approx(con.execute(d30.format(known=f"DATE '{WMK_AS_OF}'")).fetchone()[0]) and "YOUNG_COHORTS" in notes
    got, _ = _ask(backend, engine, {"measures": ["week_revenue"], "by": ["life_week"], "as_of": WMK_AS_OF})
    want = con.execute(f"""WITH {weeks}, o AS (SELECT c.w, CAST(floor((o.order_date - c.a) / 7) AS INTEGER) k, sum(o.amount) r
                                               FROM wmk_orders o JOIN c USING (customer_id) GROUP BY 1, 2)
                           SELECT k, avg(r), count(*) FROM o CROSS JOIN wm WHERE least(o.w + 6, wm.o) + 7 * k + 6 <= wm.o GROUP BY 1 ORDER BY 1""").fetchall()
    rows_equal(got, [r[:2] for r in want])
    assert [r[2] for r in want][:2] != [r[2] for r in want][-2:] and want[0][2] > want[-1][2] > 0     # a later week counts fewer cohorts


def test_per_a_cohort_key_is_checked_when_the_model_is_loaded():
    """A cohort key of `per` is a period of the cohort date, of any calendar the model has (cohort_fiscal_quarter: test_calendars.py); every fact under `of` has the entity."""
    with pytest.raises(ModelError, match="x: per cohort_month: spend has no entity, so its rows belong to no cohort"):
        engine_with({"x": {"agg": "avg", "of": "roas", "per": "cohort_month"}})
    for per in ("cohort_fortnight", "cohort_hour"):
        with pytest.raises(ModelError, match=f"x: per {per}: not entity, a dimension, a calendar period .*, a cohort key .cohort_day ... cohort_year. or a step of life"):
            engine_with({"x": {"agg": "avg", "of": "revenue", "per": per}})
    assert engine_with(COHORTS).explain("cohort_arpu").splitlines()[1] == (
        "  cohort_arpu: avg over every cohort (cohort_month) with rows of (revenue@D30 / NULLIF(new_customers@D30, 0)), counted per cohort (cohort_month)")
