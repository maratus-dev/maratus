"""Three answers that were computed as written but meaningless or cut with no word (20 Dec 2026, a reviewer's reading of the papers on
summarizability) get a note, and no number changes: running over a measure that does not add up, a
nested measure per a dimension that leaves out the rows without one, a measure's filter against the request's on one dimension. The
numbers against SQL written by hand on the raw tables; the notes by their codes, and a case each where none may appear."""
from __future__ import annotations

import pytest
from conftest import MODEL

from maratus import Engine

PERIOD = ["2026-01-01", "2026-04-30"]
RUN = "RUNNING_NOT_ADDITIVE"


def codes(notes) -> list[str]:
    return [n.code for n in notes if n.code != "KEYS_NOT_CHECKED"]


def test_running_buyers_adds_the_months_distinct_counts_and_says_it_is_not_the_buyers_so_far(check):
    """774 'buyers so far' of a shop with 400 customers: the sum of the months' distinct counts, with the note naming buyers@to_date."""
    got = check({"measures": ["x"], "formulas": {"x": "running(buyers)"}, "by": ["month"], "period": PERIOD},
                """SELECT m, sum(n) OVER (ORDER BY m) FROM (SELECT CAST(date_trunc('month', order_date) AS DATE) m, count(DISTINCT customer_id) n
                   FROM orders WHERE order_date <= DATE '2026-04-30' GROUP BY 1) ORDER BY m""", notes=[RUN])
    assert got[-1][1] > 400


def test_the_note_names_the_measure_that_is_over_the_rows_so_far(engine):
    notes = engine.compile({"measures": ["x"], "formulas": {"x": "running(buyers)"}, "by": ["month"], "period": PERIOD}).notes
    assert codes(notes) == [RUN] and "buyers@to_date" in notes[0] and "count distinct" in notes[0]
    ratio = engine.compile({"measures": ["x"], "formulas": {"x": "running(aov)"}, "by": ["month"], "period": PERIOD}).notes
    assert "revenue@to_date" in ratio[0] and "orders@to_date" in ratio[0]


@pytest.mark.parametrize("formula, why", [("running(aov)", "formula"),
                                           ("running(median_order)", "median"), ("running(orders / revenue)", "formula"), ("payback(buyers, 100)", "count distinct"),
                                           ("running(median_customer)", "nested"), ("running(buyers - orders)", "count distinct")])
def test_running_over_what_does_not_add_up_has_the_note(engine, formula, why):
    notes = engine.compile({"measures": ["x"], "formulas": {"x": formula}, "by": ["month"], "period": PERIOD}).notes
    assert codes(notes) == [RUN] and why in notes[0], notes


def test_running_over_what_adds_up_has_no_note(check):
    """A sum, a count, their sums and differences and a product with a number add up along the rows: the cumulative revenue is the revenue so far."""
    check({"measures": ["a", "b", "c", "d"], "formulas": {"a": "running(revenue)", "b": "running(orders)", "c": "running(revenue - revenue / 4)",
                                                         "d": "running(revenue / 2)"}, "by": ["month"], "period": PERIOD},
          """WITH t AS (SELECT CAST(date_trunc('month', order_date) AS DATE) m, sum(amount) r, count(*) n FROM orders WHERE order_date <= DATE '2026-04-30' GROUP BY 1)
             SELECT m, sum(r) OVER w, sum(n) OVER w, sum(r - r / 4) OVER w, sum(r / 2) OVER w FROM t WINDOW w AS (ORDER BY m) ORDER BY m""")


def test_a_nested_measure_per_a_dimension_counts_the_rows_it_leaves_out(con):
    """The weakest country leaves out the customers without a country (decided, test_engine); the statement `run` sends counts their orders
    of the period, and the note gives the count: the orders of customers with no country, by the raw tables."""
    engine = Engine.from_file(MODEL)
    q = {"measures": ["weakest_country"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"]}
    got = engine.run(q, con=con)
    want = con.execute("""SELECT m, min(v) FROM (SELECT CAST(date_trunc('month', o.order_date) AS DATE) m, cu.country, sum(o.amount) v FROM orders o
                          JOIN customers cu USING (customer_id) WHERE cu.country IS NOT NULL AND o.order_date <= DATE '2026-03-31' GROUP BY 1, 2)
                          GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(r) for r in got.rows] == [(m, pytest.approx(v)) for m, v in want]
    n = con.execute("""SELECT count(*) FROM orders o JOIN customers cu USING (customer_id) WHERE cu.country IS NULL
                       AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-03-31'""").fetchone()[0]
    assert n > 0
    notes = [x for x in got.notes if x.code == "PER_EMPTY_LEFT_OUT"]
    assert len(notes) == 1 and f"{n:,} rows of orders" in notes[0]


def test_no_such_note_where_no_row_is_left_out_or_the_measure_is_per_something_else(con):
    engine = Engine.from_file(MODEL)
    for q in ({"measures": ["weakest_country"], "by": ["month"], "filters": {"country": ["DE"]}, "period": ["2026-01-01", "2026-03-31"]},
              {"measures": ["median_customer", "campaigns_per_customer"], "by": ["month"]}):
        assert "PER_EMPTY_LEFT_OUT" not in codes(engine.run(q, con=con).notes), q


DE = "cu.country = 'DE'"
HAND = """SELECT coalesce(sum(amount) FILTER (WHERE {w}), 0) FROM orders o JOIN customers cu USING (customer_id)"""


def test_a_measures_filter_and_the_requests_with_no_value_in_common_leave_nothing(check):
    """revenue@de under country FR: filters are ANDed (not replaced as DAX's CALCULATE does): 0, and the note says why and how to replace."""
    compiled = check({"measures": ["revenue@de"], "filters": {"country": ["FR"]}}, HAND.format(w=f"{DE} AND cu.country = 'FR'"), notes=["FILTER_DISJOINT"])
    assert compiled == [(0.0,)]


def test_two_modifiers_with_no_value_in_common_leave_nothing(check):
    check({"measures": ["revenue@de@outside_de"]}, HAND.format(w=f"{DE} AND (cu.country IS NULL OR cu.country <> 'DE')"), notes=["FILTER_DISJOINT"])


def test_a_request_filter_against_not_the_modifiers_value(check):
    check({"measures": ["revenue@de"], "filters": {"country": {"not": ["DE"]}}}, HAND.format(w=f"{DE} AND (cu.country IS NULL OR cu.country <> 'DE')"),
          notes=["FILTER_DISJOINT"])


def test_overlapping_filters_have_no_note(check):
    check({"measures": ["revenue@de", "revenue@paid"], "filters": {"country": ["DE", "FR"], "channel": ["paid"]}},
          """SELECT sum(amount) FILTER (WHERE cu.country = 'DE' AND ca.channel = 'paid'), sum(amount) FILTER (WHERE ca.channel = 'paid')
             FROM orders o JOIN customers cu USING (customer_id) JOIN campaigns ca ON ca.campaign_id = o.campaign_id
             WHERE cu.country IN ('DE', 'FR') AND ca.channel = 'paid'""")


def test_ignore_lets_the_modifier_replace_the_requests_filter_and_has_no_note(check):
    check({"measures": ["revenue@ignore(country)@de"], "filters": {"country": ["FR"]}}, "SELECT sum(amount) FILTER (WHERE cu.country = 'DE') "
          "FROM orders o JOIN customers cu USING (customer_id)")


def test_total_does_not_replace_the_requests_filter(check):
    """@total(country) only stops the breakdown from cutting the measure: the request's filter still does, so the note stands."""
    check({"measures": ["revenue@total(country)@de"], "filters": {"country": ["FR"]}}, HAND.format(w=f"{DE} AND cu.country = 'FR'"), notes=["FILTER_DISJOINT"])
