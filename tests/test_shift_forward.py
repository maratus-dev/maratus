"""A shift forward over a life window, a window over dates or a step of life (`arpu@D7@shift(1, month)`): what it counts
in a row is what the measure without the shift counts in the later row, judged by the rows' own dates (SEMANTICS section
4): the later cohorts old enough by as_of, the window ending on the last day known, empty where none of it is known.
Until 22 Dec 2026 the later cohorts were judged by the moved dates: a cohort a week old counted as one of five weeks.

Every engine test compares with SQL written by hand; the drawn requests with the reference evaluator."""
from __future__ import annotations

import pytest
from conftest import MODEL
from hypothesis import strategies as st
from test_differential import (
    ANCHORS,
    DRAWN,
    FILTERS,
    LIFE,
    LIVES,
    MARKED_MODEL,
    MARKED_REF,
    NESTED,
    SCOPES,
    TRIMS,
    WINDOWED,
    WINDOWS,
    case,
    compare,
    data,
    dirty,
    dirty_backend,
    marked_data,
    requests,
    sharded,
    sort_kept,
)

from maratus import Engine

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

AS_OF = "2026-04-20"
MONTHS = "SELECT * FROM (VALUES (DATE '2026-01-01'), (DATE '2026-02-01'), (DATE '2026-03-01'), (DATE '2026-04-01')) t(m)"


def test_a_life_window_a_month_ahead_counts_the_later_cohorts_old_enough_by_their_own_days(check):
    """As of 20 April, March's row a month ahead is April's: the cohorts of 1-14 April, which have lived 7 days (by the
    moved dates every cohort up to 20 April counted, 15-20 April by the part of their first week known); April's row is
    empty. `complete` says March's row is cut, and the note names the day in both calendars."""
    got = check({"measures": ["arpu@D7@shift(1, month)", "arpu@D7", "c"], "by": ["month"], "as_of": AS_OF, "period": ["2026-01-01", "2026-04-30"],
                 "formulas": {"c": "complete(arpu@D7@shift(1, month))"}},
                f"""WITH v AS (SELECT CAST(date_trunc('month', c.first_order_date) AS DATE) m, sum(o.amount) / count(DISTINCT c.customer_id) v
                              FROM customers c JOIN orders o ON o.customer_id = c.customer_id AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6
                              WHERE c.first_order_date <= DATE '{AS_OF}' - 6 GROUP BY 1)
                    SELECT p.m, a.v, b.v, p.m < DATE '2026-03-01' FROM ({MONTHS}) p LEFT JOIN v a ON a.m = p.m + INTERVAL 1 MONTH LEFT JOIN v b ON b.m = p.m ORDER BY 1""",
                notes=["AFTER_AS_OF", "PARTLY_LIVED"])
    assert got[2][1] == pytest.approx(got[3][2], rel=1e-12) and got[3][1] is None


def test_by_cohort_keys_a_shift_forward_changes_no_row(check):
    """A `cohort_` key is the row's own cohort: the same cohorts are old enough with the shift as without it."""
    check({"measures": ["revenue@D7@shift(1, month)"], "by": ["cohort_week"], "as_of": AS_OF, "cohort": ["2026-03-02", "2026-04-26"]},
          f"""SELECT w.w, CASE WHEN w.w <= DATE '{AS_OF}' - 6 THEN coalesce(sum(o.amount), 0) END
              FROM (SELECT CAST(range AS DATE) w FROM range(DATE '2026-03-02', DATE '2026-04-27', INTERVAL 7 DAY)) w
              LEFT JOIN customers c ON date_trunc('week', c.first_order_date) = w.w AND c.first_order_date <= DATE '{AS_OF}' - 6
              LEFT JOIN orders o ON o.customer_id = c.customer_id AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6 GROUP BY 1 ORDER BY 1""",
          notes=["AFTER_AS_OF", "PARTLY_LIVED"])


def test_a_window_a_month_ahead_ends_on_the_last_day_known(check):
    """The last 7 days of the month ahead: March's row, as of 20 April, reads 14-20 April as April's own row does (24-30
    April held no row, so it showed 0), and April's row is empty."""
    check({"measures": ["revenue@last(7, day)@shift(1, month)", "orders@to_date(month)@shift(1, week)"], "by": ["month"], "as_of": AS_OF,
           "period": ["2026-02-01", "2026-04-30"]},
          f"""WITH r AS (SELECT * FROM (VALUES (DATE '2026-02-01', DATE '2026-03-31', DATE '2026-03-07'), (DATE '2026-03-01', DATE '{AS_OF}', DATE '2026-04-07'),
                                               (DATE '2026-04-01', NULL, DATE '{AS_OF}')) t(m, e, w))
              SELECT m, CASE WHEN e IS NOT NULL THEN (SELECT coalesce(sum(amount), 0) FROM orders WHERE order_date BETWEEN e - 6 AND e) END,
                     (SELECT count(*) FROM orders WHERE order_date BETWEEN (CASE WHEN m = DATE '2026-02-01' THEN DATE '2026-02-08' WHEN m = DATE '2026-03-01'
                       THEN DATE '2026-03-08' ELSE DATE '2026-04-08' END) AND w) FROM r ORDER BY 1""", notes=["AFTER_AS_OF"])


def test_a_window_over_a_life_window_ahead(check):
    """The cohorts of the last 7 days of the month ahead that lived their first week: 8-14 April in March's row."""
    check({"measures": ["new_customers@D7@last(7, day)@shift(1, month)"], "by": ["month"], "as_of": AS_OF, "period": ["2026-02-01", "2026-04-30"]},
          """SELECT m, CASE WHEN e IS NOT NULL THEN (SELECT count(*) FROM customers WHERE first_order_date BETWEEN e - 6 AND e) END
             FROM (VALUES (DATE '2026-02-01', DATE '2026-03-31'), (DATE '2026-03-01', DATE '2026-04-14'), (DATE '2026-04-01', NULL)) t(m, e) ORDER BY 1""",
          notes=["AFTER_AS_OF"])       # the window makes its own rows


def test_a_step_of_life_ahead_is_lived_by_the_later_cohorts(check):
    """By the week of life, January's cohorts against February's (a month ahead) as of 20 March: a week of life is a row
    once January's have lived it (31 January + 7k + 6), and February's is empty in the weeks they have not (28 February +
    7k + 6), where it showed the orders so far."""
    as_of = "2026-03-20"
    check({"measures": ["revenue", "revenue@shift(1, month)"], "by": ["life_week"], "as_of": as_of, "period": ["2026-01-01", "2026-01-31"]},
          f"""WITH o AS (SELECT date_trunc('month', c.first_order_date) m, date_diff('day', c.first_order_date, o.order_date) // 7 k, o.amount
                        FROM orders o JOIN customers c USING (customer_id) WHERE o.order_date BETWEEN c.first_order_date AND DATE '{as_of}'),
                   k AS (SELECT range k FROM range(6))
              SELECT k.k, (SELECT coalesce(sum(amount), 0) FROM o WHERE o.k = k.k AND m = DATE '2026-01-01'),
                     CASE WHEN DATE '2026-02-28' + 7 * CAST(k.k AS INTEGER) + 6 <= DATE '{as_of}' THEN (SELECT coalesce(sum(amount), 0) FROM o WHERE o.k = k.k AND m = DATE '2026-02-01') END
              FROM k WHERE DATE '2026-01-31' + 7 * CAST(k.k AS INTEGER) + 6 <= DATE '{as_of}' ORDER BY 1""", notes=["AFTER_AS_OF"])


@pytest.mark.parametrize("q", [
    {"measures": ["revenue@D7@shift(1, month)", "tickets_closed@DAY0+@shift(1, week)", "revenue@last(7, day)@shift(1, month)", "revenue@shift(1, month)"], "by": ["month"]},
    {"measures": ["revenue@shift(1, month)", "tickets_closed@shift(1, week)"], "by": ["life_bracket"]},
    {"measures": ["revenue@to_date(month)@shift(2, week)", "arpu@D30@shift(1, month)", "mrr@shift(1, month)"], "by": ["week"], "period": ["2026-02-02", "2026-04-26"]},
])
def test_no_row_dated_after_as_of_is_read(con, q):
    """Orders placed and tickets closed after as_of, of customers old and new, change no value shifted forward."""
    sql = Engine.from_file(MODEL).compile({**q, "as_of": "2026-03-20"}).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("UPDATE orders SET amount = amount + 1000 WHERE order_date > DATE '2026-03-20'")
        con.execute("DELETE FROM orders WHERE order_date > DATE '2026-04-10'")
        con.execute("UPDATE tickets SET closed_at = closed_at + INTERVAL 40 DAY WHERE closed_at >= TIMESTAMP '2026-03-21'")
        con.execute("UPDATE subscriptions SET ended_on = NULL WHERE ended_on > DATE '2026-03-21'")
        assert con.execute(sql).fetchall() == before and any(v for r in before for v in r[1:])
    finally:
        con.execute("ROLLBACK")


@pytest.mark.parametrize("shift", ["shift(1, week)", "shift(1, month)", "shift(1, retail_year)", "parallel(1, quarter)"])
@pytest.mark.parametrize("measure", ["open_tickets", "open_tickets_before"])
def test_a_state_moved_past_as_of_is_read_on_as_of(check, measure, shift):
    """A period whose first day, moved forward, is after as_of: the state is empty, in a row for each cohort day with a
    ticket open at the end of as_of, the last day read (SEMANTICS section 10), whenever the ticket closed
    later. Until 22 Dec 2026 a ticket closed before the moved period was not read, so what happens after as_of decided which rows there are."""
    got = check({"measures": [f"{measure}@{shift}"], "by": ["cohort_day"], "as_of": "2026-03-20", "period": ["2026-03-16", "2026-03-31"], "fill": False},
                """SELECT DISTINCT first_order_date, NULL FROM tickets JOIN customers USING (customer_id)
                   WHERE first_order_date <= DATE '2026-03-20' AND opened_at < TIMESTAMP '2026-03-21' AND (closed_at IS NULL OR closed_at >= TIMESTAMP '2026-03-21')
                   ORDER BY 1""", notes=["STATE_DAY", "AFTER_AS_OF"])
    assert len(got) > 1


def test_a_state_read_over_days_a_month_ahead_reads_the_days_known(check):
    """As of 20 March, February's row a month ahead reads 1-20 March: the average over those 20 days (not over the 31 of
    March), the days held in them, the subscribers on any of them, and the prices in force at the end of the 20th (a table
    of changes); March's row, whose days all lie after as_of, is empty."""
    check({"measures": [f"{m}@shift(1, month)" for m in ("avg_subscriptions", "subscription_days", "subscribed", "priced_products")], "by": ["month"],
           "as_of": "2026-03-20", "period": ["2026-01-01", "2026-03-20"]},
          """WITH days AS (SELECT CAST(d AS DATE) AS d FROM range(DATE '2026-02-01', DATE '2026-03-21', INTERVAL 1 DAY) r(d)),
                  held AS (SELECT date_trunc('month', d - INTERVAL 1 MONTH) AS m, d, customer_id
                           FROM days JOIN subscriptions ON started_on <= d AND (ended_on IS NULL OR ended_on > d)),
                  tags AS (SELECT product_id, CAST(seen_at AS DATE) AS seen FROM price_tags WHERE price > 0)
             SELECT m, (SELECT count(*) FROM held WHERE held.m = months.m) / n, (SELECT count(*) FROM held WHERE held.m = months.m),
                    (SELECT count(DISTINCT customer_id) FROM held WHERE held.m = months.m), (SELECT count(DISTINCT product_id) FROM tags WHERE seen <= last)
             FROM (VALUES (DATE '2026-01-01', 28.0, DATE '2026-02-28'), (DATE '2026-02-01', 20.0, DATE '2026-03-20')) months(m, n, last)
             UNION ALL SELECT DATE '2026-03-01', NULL, NULL, NULL, NULL ORDER BY 1""", notes=["AFTER_AS_OF"])


def test_a_state_of_a_period_whose_first_day_has_no_day_a_month_ahead(check):
    """30 January, a month ahead, starts on 1 March, the day after its eve's: as of 28 February none of the days read is known,
    so a state of 30 January - 10 February is empty, with the note, as the row of its first week is (until 22 Dec 2026 the
    period without a key read 28 February). As of 5 March it is the state of that day, its opening the close of 28 February,
    the day the note names; and 30 March, a month back, starts on 1 March too."""
    q = {"measures": ["open_tickets@shift(1, month)", "open_tickets_before@shift(1, month)", "ticket_days@shift(1, month)"], "period": ["2026-01-30", "2026-02-10"]}
    check({**q, "by": [], "as_of": "2026-02-28"}, "SELECT NULL, NULL, NULL", notes=["STATE_DAY", "STATE_DAY", "AFTER_AS_OF"])
    held = "(SELECT count(*) FROM tickets WHERE opened_at < DATE '{0}' + 1 AND (closed_at IS NULL OR closed_at >= DATE '{0}' + 1))"
    days = """(SELECT count(*) FROM tickets JOIN range(DATE '2026-03-01', DATE '2026-03-06', INTERVAL 1 DAY) r(d)
               ON opened_at < d + INTERVAL 1 DAY AND (closed_at IS NULL OR closed_at > greatest(d, opened_at)))"""
    got = check({**q, "by": [], "as_of": "2026-03-05"}, f"SELECT {held.format('2026-03-05')}, {held.format('2026-02-28')}, {days}", notes=["STATE_DAY", "STATE_DAY"])
    assert got[0][0] != got[0][1]
    check({"measures": ["open_tickets_before@shift(-1, month)"], "by": [], "period": ["2026-03-30", "2026-04-10"], "as_of": "2026-04-30"},
          f"SELECT {held.format('2026-02-28')}", notes=["STATE_DAY"])


def test_a_cohort_after_the_period_moved_forward_is_empty(check):
    """`period` picks the cohort days of a life window, and a shift forward those of the later period: cohorts of 25 January
    to 4 March are none of 12 December to 9 January a week ahead, so nothing is counted: empty, as without the shift
    (SEMANTICS section 4, the last cohort day is not after the end of `period`), though the cohorts are old enough."""
    q = {"as_of": "2026-03-23", "cohort": ["2026-01-25", "2026-03-04"], "period": ["2025-12-12", "2026-01-09"]}
    check({"measures": ["orders@D3@shift(1, week)", "orders@D3"], "by": [], **q}, "SELECT NULL, NULL", notes=["AFTER_AS_OF"])


FORWARD = ["shift(1, week)", "shift(1, month)", "shift(3, day)", "shift(1, retail_week)", "shift(1, retail_year)", "shift(1, fiscal_quarter)", "shift(2, month)",
           "shift(1, quarter)"]


@st.composite
def forward_requests(draw):
    """Requests of measures shifted forward over a life window, a window over dates or a step of life."""
    req = draw(requests())
    steps = draw(st.integers(0, 2)) == 0
    refs = []
    for _ in range(draw(st.integers(1, 3))):
        kind = "step" if steps else draw(st.sampled_from(["life", "window", "both"]))
        base = draw(st.sampled_from(WINDOWED if kind in ("window", "both") else [*DRAWN, *NESTED]))
        mods = [draw(st.sampled_from(FORWARD))]
        mods += [draw(st.sampled_from(LIVES))] if kind in ("life", "both") else []
        mods += [draw(st.sampled_from(WINDOWS))] if kind in ("window", "both") else []
        mods += draw(st.lists(st.sampled_from(FILTERS + SCOPES + TRIMS + ANCHORS), max_size=1))
        refs.append("@".join([base, *draw(st.permutations(mods))]))
    req["measures"] = list(dict.fromkeys([*refs, *draw(st.lists(st.sampled_from(["orders", "revenue@D7", "new_customers"]), max_size=1))]))
    if steps:
        others = draw(st.lists(st.sampled_from(["cohort_month", "month", "week", "acq_channel"]), max_size=1))
        req["by"] = [*others, draw(st.sampled_from(LIFE))]
    elif draw(st.integers(0, 3)) == 0:
        req["formulas"] = {**req.get("formulas", {}), "whole": f"complete({refs[0]})"}      # (`having` may name a formula of the drawn request)
        req["measures"].append("whole")
    return sort_kept(req)


@case({"measures": ["arpu@D7@shift(1, month)", "orders"], "by": ["month"], "as_of": "2026-04-30", "period": ["2026-01-01", "2026-05-31"]})
@case({"measures": ["revenue@shift(1, month)", "revenue"], "by": ["month", "life_week"], "as_of": "2026-03-20"})
@case({"measures": ["tickets_closed@shift(1, week)@DAY0+", "median_aov@shift(3, day)"], "by": ["life_bracket"], "as_of": "2026-03-20", "anchor": "signup"})
# `cohort` after the later period: nothing is counted, so empty (the reference said 0)
@case({"measures": ["visitors_seen@life(-4, -1)@shift(1, week)"], "by": ["cohort_quarter"], "as_of": "2026-03-23", "cohort": ["2026-01-25", "2026-03-04"],
       "period": ["2025-12-12", "2026-01-09"]})
@case({"measures": ["new_customers@life(-100, -1, hour)@shift(1, week)"], "by": [], "as_of": "2026-04-26", "cohort": ["2026-03-11", "2026-06-15"],
       "period": ["2026-01-21", "2026-02-03"]})
# a state moved past as_of has the rows of the last day known (the engine left out what closed before the moved period)
@case({"measures": ["open_at_7_before@shift(1, retail_year)", "aov@shift(-1, retail_year)@D14@to_date(fiscal_year)"], "by": ["cohort_month"],
       "as_of": "2026-01-11", "period": "this month", "anchor": "signup"})
# a nested measure that keeps no step of life (@by(status)), moved forward: the condition on the step lived had nothing to say, and the compile failed
@case({"measures": ["arpu_each@last(1, month)@shift(1, quarter)@DAY0@by(status)", "revenue@D7"], "by": ["life_week", "plan"], "as_of": "2026-05-26",
       "period": ["2026-02-11", "2026-03-17"]})
@sharded(forward_requests)
def test_shifts_forward_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)


@case({"measures": ["arpu@D7@shift(1, month)", "orders"], "by": ["month"], "as_of": "2026-04-30", "period": ["2026-01-01", "2026-05-31"]})
@case({"measures": ["tickets_closed@shift(1, week)@DAY0+@no_top1"], "by": [], "as_of": "2026-05-06", "anchor": "signup"})    # ends after the last day known
# a state whose period, moved forward, starts after the fact's own last day of data (as_of is later): empty, not the last close
@case({"measures": ["mrr@shift(1, month)", "orders"], "by": ["month"], "as_of": "2026-05-20", "period": ["2026-03-20", "2026-04-07"], "totals": True})
@case({"measures": ["priced_products@shift(2, month)", "revenue@D7"], "by": ["cohort_month", "life_quarter"], "as_of": "2026-03-08",
       "period": ["2026-01-02", "2026-04-07"], "totals": True})
# by the cohorts' own months, those after the later period are empty too when the fact has a watermark (22 Dec 2026: 0)
@case({"measures": ["orders@D3@shift(1, week)", "new_customers"], "by": ["cohort_month"], "as_of": "2026-05-23", "period": ["2025-12-12", "2026-01-09"],
       "cohort": ["2026-01-10", "2026-03-04"]})
# a state read on the fact's own last day of data: a rate that ends between it and the moved period is in force there
@case({"measures": ["mrr@shift(1, quarter)", "open_tickets@shift(1, month)"], "by": ["country"], "as_of": "2026-05-20", "period": ["2026-04-20", "2026-05-07"]})
# windows alone make the rows; on a day of the month whose window holds only customers without a country, no country is a group: no row (the reference had one)
@case({"measures": ["campaigns_used@to_date(retail_month)@by(status)@DAY0@shift(3, day)", "spread_country@shift(1, week)@DAY29+@to_date(retail_quarter)"],
       "by": ["day_of_month", "wallet_then", "cohort_fiscal_quarter"], "as_of": "2026-05-03", "anchor": "signup", "subtotals": "cube"})
@case({"measures": ["spread_country@shift(1, week)@DAY29+@to_date(retail_quarter)"], "by": ["day_of_month"], "as_of": "2026-05-03", "anchor": "signup"})
@sharded(forward_requests)
def test_shifts_forward_of_marked_facts_agree_with_reference(dirty, dirty_backend, data, req):
    marked = marked_data(dirty)
    marked.bound()
    compare(dirty, dirty_backend, marked, req, (MARKED_MODEL, MARKED_REF))
