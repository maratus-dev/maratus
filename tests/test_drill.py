"""The rows behind one cell of an answer (drill-through) and the members that explain a change between two periods,
on every database, against SQL written by hand; and that the rows behind a cell add up to the cell."""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import math
import statistics
from pathlib import Path

import pytest
import yaml
from conftest import MODEL, known, shop_engine

from maratus import Engine, ModelError, QueryError, build
from maratus.drill import SIZE, changes_request, compile_rows

AS_OF = "2026-04-01"
ORDERS = "orders o LEFT JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca ON ca.campaign_id = o.campaign_id"


def _key(row: tuple) -> tuple:
    """A row as a sortable key: numbers rounded (a sum's last bit), empty values first."""
    return tuple((0, "") if v is None else (1, round(v, 6)) if isinstance(v, float) else (1, v) for v in row)


def same_rows(got: list[tuple], want: list[tuple]) -> None:
    """The same rows in any order (the statement orders by date and entity; rows that tie may come in any order)."""
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    assert sorted(map(_key, got)) == sorted(map(_key, want))


def drilled(backend, request: dict, cell: dict, measure: str | None = None, columns: tuple[str, ...] = (), limit: int = 10_000):
    """The rows behind the cell on the backend, and the compiled statement."""
    engine = shop_engine(backend.name)
    c = compile_rows(engine.model, request, cell, measure, columns, limit, engine.tables, engine.dialect)
    return backend.query(c.sql), c


def test_rows_of_a_filtered_measure_in_one_cell(con, backend):
    """The orders of paid campaigns of German customers in February, with the dimensions asked for: each row with its
    customer, its date and the amount revenue adds up."""
    rows, c = drilled(backend, {"measures": ["revenue@paid", "orders"], "by": ["country", "month"], "as_of": AS_OF},
                      {"country": "DE", "month": "2026-02-01", "revenue@paid": 1.0, "orders": 3}, columns=("status", "channel"))
    assert c.columns == ("customer_id", "order_date", "status", "channel", "revenue@paid")
    same_rows(rows, con.execute(f"""SELECT o.customer_id, o.order_date, o.status, ca.channel, o.amount FROM {ORDERS}
                                    WHERE ca.channel = 'paid' AND cu.country = 'DE' AND date_trunc('month', o.order_date) = DATE '2026-02-01'""").fetchall())


def test_rows_of_a_life_window_without_the_whales_of_the_cohort(con, backend):
    """revenue@D7@no_whales in the February cohort: the orders of the customers' first 7 days, for cohorts old enough,
    without the customers above the 0.99 quantile of revenue@D7 among that cohort's customers; with the anchor."""
    rows, c = drilled(backend, {"measures": ["arpu@D7@no_whales"], "by": ["cohort_month"], "as_of": AS_OF}, {"cohort_month": dt.date(2026, 2, 1)},
                      measure="revenue@D7@no_whales")
    assert c.columns == ("customer_id", "order_date", "first_order_date", "revenue@D7@no_whales")
    same_rows(rows, con.execute(f"""
        WITH r AS (SELECT o.customer_id, o.order_date, cu.first_order_date, o.amount FROM orders o JOIN customers cu USING (customer_id)
                   WHERE o.order_date BETWEEN cu.first_order_date AND cu.first_order_date + 6 AND cu.first_order_date <= DATE '{AS_OF}' - 6
                     AND date_trunc('month', cu.first_order_date) = DATE '2026-02-01'),
             s AS (SELECT customer_id, sum(amount) AS v FROM r GROUP BY 1),
             hit AS (SELECT customer_id FROM s WHERE v > (SELECT quantile_cont(v, 0.99) FROM s))
        SELECT * FROM r WHERE customer_id NOT IN (SELECT customer_id FROM hit)""").fetchall())


def test_rows_of_a_formula_show_each_base_measure(con, backend):
    """aov of a channel: the orders with revenue's amount and orders' 1, the two base measures of the formula, which read
    the same rows; a key of `by` left out of the cell (month) is added up, as in a subtotal row."""
    rows, c = drilled(backend, {"measures": ["aov"], "by": ["channel", "month"], "as_of": AS_OF}, {"channel": "organic"})
    assert c.columns == ("customer_id", "order_date", "revenue", "orders")
    same_rows(rows, known(con, AS_OF).execute(f"SELECT o.customer_id, o.order_date, o.amount, 1 FROM {ORDERS} WHERE ca.channel = 'organic'").fetchall())


def test_rows_of_the_empty_group_and_of_the_totals_row(con, backend):
    """A cell whose key is empty (customers without a country) keeps the rows without one; the totals row keeps every row."""
    request = {"measures": ["orders"], "by": ["country"], "as_of": AS_OF, "totals": True}
    rows, _ = drilled(backend, request, {"country": None, "orders": 1, "is_total": False})
    same_rows(rows, known(con, AS_OF).execute("SELECT o.customer_id, o.order_date, 1 FROM orders o JOIN customers cu USING (customer_id) WHERE cu.country IS NULL").fetchall())
    rows, _ = drilled(backend, request, {"country": None, "orders": 5000, "is_total": True})
    assert len(rows) == known(con, AS_OF).execute("SELECT count(*) FROM orders").fetchone()[0]


def test_rows_of_a_shifted_measure_have_their_own_dates(con, backend):
    """revenue@shift(-1, month) in March's row: February's orders, each with the day it was placed, not moved a month on."""
    rows, c = drilled(backend, {"measures": ["revenue@shift(-1, month)"], "by": ["month"], "as_of": AS_OF}, {"month": "2026-03-01"})
    assert c.columns == ("customer_id", "order_date", "revenue@shift(-1, month)")
    same_rows(rows, con.execute("SELECT customer_id, order_date, amount FROM orders WHERE date_trunc('month', order_date) = DATE '2026-02-01'").fetchall())


def test_rows_of_the_starts_of_a_cohort_show_the_arrivals_with_their_own_dates(con, backend):
    """The tickets opened by the March cohort in March are 24: 9 opened from the customer's first order on, and 15
    opened before it and still open when its day comes, which arrive in the cohort that day (SEMANTICS section 10).
    The rows behind the cell are those 24 tickets, an arrival with the day it was opened, before the first order."""
    rows, c = drilled(backend, {"measures": ["tickets_opened"], "by": ["month"], "cohort": ["2026-03-01", "2026-03-31"],
                                "period": ["2026-02-01", "2026-04-30"], "as_of": "2026-05-09"}, {"month": "2026-03-01"})
    assert c.columns == ("customer_id", "opened_at", "first_order_date", "tickets_opened")
    want = con.execute("""
        SELECT x.customer_id, CAST(x.opened_at AS DATE), cu.first_order_date, 1 FROM tickets x JOIN customers cu USING (customer_id)
        WHERE cu.first_order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'
          AND (CAST(x.opened_at AS DATE) BETWEEN cu.first_order_date AND DATE '2026-03-31'
               OR x.opened_at < cu.first_order_date AND (x.closed_at IS NULL OR x.closed_at >= cu.first_order_date))""").fetchall()
    assert len(want) == 24 and sum(1 for w in want if w[1] < w[2]) == 15
    same_rows(rows, want)


def test_rows_of_a_calendar_behind_the_total_row_of_a_breakdown_it_cannot_reach(con, backend):
    """The calendar (`unlinked: whole`) holds the days of March in each country's row and in the totals row, under a
    filter on country too; the rows behind each of those cells are those days. (Until 16 Dec 2026 the rows of the totals
    row were refused, "its fact has no link": they were asked of the calendar over all countries, which the statement
    without the breakdown does not read.)"""
    request = {"measures": ["calendar_days", "orders"], "by": ["country"], "period": ["2026-03-01", "2026-03-31"], "filters": {"country": ["DE", "FR"]},
               "as_of": AS_OF, "totals": True}
    days = con.execute("SELECT day, 1 FROM calendar WHERE day BETWEEN DATE '2026-03-01' AND DATE '2026-03-31'").fetchall()
    assert len(days) == 31
    for cell in ({"country": None, "is_total": True}, {"country": "DE"}, {}):
        rows, c = drilled(backend, request, cell, measure="calendar_days")
        assert c.columns[0] == "day" and len(c.columns) == 2
        same_rows(rows, days)


CELLS = [   # request, cell, measure: the rows behind the cell add up to the cell
    ({"measures": ["revenue@capped"], "by": ["country"]}, {"country": "FR"}, None),                        # a cap scales the rows of the big customers
    ({"measures": ["revenue@shift(-1, month)"], "by": ["month"]}, {"month": "2026-03-01"}, None),          # February's orders in March's row
    ({"measures": ["orders@no_top1"], "by": ["country", "channel"], "subtotals": ["country"]}, {"country": "DE", "is_total_channel": True}, None),
    ({"measures": ["revenue@total(country)"], "by": ["country", "month"]}, {"country": "DE", "month": "2026-03-01"}, None),   # every country
    ({"measures": ["new_customers@D7"], "by": ["cohort_week"], "anchor": "signup"}, {"cohort_week": "2026-02-02"}, None),
    ({"measures": ["signed_up@D7"], "by": ["cohort_month", "acq_channel"], "anchor": "signup"}, {"cohort_month": "2026-02-01", "acq_channel": "paid"}, None),
    ({"measures": ["carts"], "by": ["category"]}, {"category": "toys"}, None),                             # through a bridge, once per value
    ({"measures": ["revenue@completed"], "by": ["stage_month"], "filters": {"or": [{"country": "DE"}, {"channel": "paid"}]}}, {"stage_month": "returning"}, None),
    ({"measures": ["revenue", "spend"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"]}, {"month": "2026-02-01"}, "spend"),  # no entity
    ({"measures": ["revenue@D30@core"], "by": ["acq_channel", "cohort_month"]}, {"acq_channel": "organic", "cohort_month": "2026-01-01"}, None),
    ({"measures": ["revenue"], "by": ["life_week", "cohort_month"]}, {"life_week": 1, "cohort_month": "2026-01-01"}, None),
    ({"measures": ["revenue"], "by": ["customer_aov"]}, {"customer_aov": 100}, None),                       # a dimension from a measure
    ({"measures": ["tips@before(2026-03-01)"], "by": ["country"], "filters": {"country": {"not": ["US"]}}}, {"country": "FR"}, None),
    ({"measures": ["revenue@last(7, day)"], "by": ["day"]}, {"day": "2026-03-10"}, None),             # a window over dates: its days once
    ({"measures": ["revenue@last(7, day)"], "by": ["country", "day"]}, {"country": "FR", "day": "2026-03-10"}, None),
    ({"measures": ["orders@to_date(month)"], "by": ["month"], "period": ["2026-03-10", "2026-03-31"]}, {"month": "2026-03-01"}, None),
    ({"measures": ["revenue@capped@last(7, day)"], "by": ["day"]}, {"day": "2026-03-10"}, None),      # a cap scales the window's rows
    ({"measures": ["revenue@no_top1@last(7, day)"], "by": ["day"]}, {"day": "2026-03-10"}, None),
    ({"measures": ["revenue@shift(-1, month)@last(7, day)"], "by": ["day"]}, {"day": "2026-03-28"}, None),   # the rows' own dates
    ({"measures": ["revenue@last(7, day)"], "by": ["day"], "totals": True}, {"day": None, "is_total": True}, None),
    ({"measures": ["mrr"], "by": ["month"]}, {"month": "2026-02-01"}, None),                           # a state: intervals in force, with days
    ({"measures": ["mrr"], "by": ["country", "month"]}, {"country": "FR", "month": "2026-02-01"}, None),
    ({"measures": ["subscription_days"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["earned"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["avg_subscriptions"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["ticket_days"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["open_tickets_before"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["mrr"], "by": ["month"], "period": ["2026-03-05", "2026-03-25"]}, {"month": "2026-03-01"}, None),
    ({"measures": ["mrr"], "by": ["month"], "as_of": "2026-03-20"}, {"month": "2026-03-01"}, None),
    ({"measures": ["purchase.viewed"], "by": ["channel"]}, {"channel": "paid"}, None),                    # a funnel's step: keys and step events
    ({"measures": ["purchase.carted"], "by": ["channel"]}, {"channel": "paid"}, None),
    ({"measures": ["purchase.bought"], "by": ["channel"]}, {"channel": "paid"}, None),
    ({"measures": ["purchase.bought"], "by": ["month"]}, {"month": "2026-02-01"}, None),
    ({"measures": ["purchase.bought"], "by": ["channel"], "totals": True}, {"channel": None, "is_total": True}, None),
    ({"measures": ["purchase.bought@paid"], "by": ["country"]}, {"country": "DE"}, None),
    ({"measures": ["product_purchase.bought"], "by": ["channel"]}, {"channel": "paid"}, None),
    ({"measures": ["checkout.bought"], "by": ["channel"]}, {"channel": "paid"}, None),
    ({"measures": ["session_purchase.bought"]}, {}, None),
]


def test_rows_of_a_nested_measure_over_a_formula_are_the_inner_groups(con, backend):
    """median_aov in Germany: one row per customer with orders, with the customer's own average order (revenue over
    orders); the median of those values is the cell. daily_revenue in February: one row per day with orders and its
    revenue, the average of which is the cell; the entity is the key of each group."""
    request = {"measures": ["median_aov"], "by": ["country"], "as_of": AS_OF}
    rows, c = drilled(backend, request, {"country": "DE"})
    assert c.columns == ("customer_id", "aov")
    want = known(con, AS_OF).execute("""
        SELECT o.customer_id, sum(o.amount) / count(*) FROM orders o JOIN customers cu USING (customer_id)
        WHERE cu.country = 'DE' GROUP BY 1""").fetchall()
    same_rows(rows, want)
    answer = shop_engine(backend.name).compile(request)
    cell = next(r for r in backend.query(answer.sql) if r[0] == "DE")[-1]
    values = [r[-1] for r in rows if r[-1] is not None]
    assert statistics.median(values) == pytest.approx(cell, rel=1e-9)

    request = {"measures": ["daily_revenue"], "by": ["month"], "as_of": AS_OF}
    rows, c = drilled(backend, request, {"month": "2026-02-01"})
    assert c.columns == ("day", "revenue")
    same_rows(rows, known(con, AS_OF).execute("""
        SELECT order_date, sum(amount) FROM orders WHERE date_trunc('month', order_date) = DATE '2026-02-01' GROUP BY 1""").fetchall())
    answer = shop_engine(backend.name).compile(request)
    cell = next(r for r in backend.query(answer.sql) if r[0] == dt.date(2026, 2, 1))[-1]
    assert sum(r[-1] for r in rows) / len(rows) == pytest.approx(cell, rel=1e-9)


def test_the_inner_groups_of_a_nested_measure_add_up_to_the_cell(backend):
    """Whatever the outer aggregate (a median, an average), the groups per a dimension, a day or two keys: applying
    it to the inner groups' values gives the cell."""
    for request, cell, agg in [
        ({"measures": ["median_aov"], "by": ["country"]}, {"country": "DE"}, statistics.median),
        ({"measures": ["median_aov@paid"], "by": ["country"]}, {"country": "DE"}, statistics.median),
        ({"measures": ["avg_aov"], "by": ["month"]}, {"month": "2026-02-01"}, lambda v: sum(v) / len(v)),
        ({"measures": ["daily_revenue"], "by": ["month"]}, {"month": "2026-02-01"}, lambda v: sum(v) / len(v)),
        ({"measures": ["country_day_revenue"], "by": ["month"]}, {"month": "2026-02-01"}, lambda v: sum(v) / len(v)),
    ]:
        engine = shop_engine(backend.name)
        rows, _ = drilled(backend, {**request, "as_of": AS_OF}, cell)
        answer = engine.compile({**request, "as_of": AS_OF})
        def same(a, b):
            if isinstance(a, dt.date):
                return a.isoformat() == str(b)
            return a == b
        row = next(dict(zip(answer.columns, r)) for r in backend.query(answer.sql)
                   if all(same(dict(zip(answer.columns, r)).get(k), v) for k, v in cell.items()))
        values = [r[-1] for r in rows if r[-1] is not None]
        assert rows and agg(values) == pytest.approx(row[request["measures"][0]], rel=1e-9)


@pytest.mark.parametrize(("request_", "cell", "measure"), CELLS)
def test_the_rows_behind_a_cell_add_up_to_it(backend, request_, cell, measure):
    """Whatever the context (a cap, a shift, a trim in a subtotal, @total, another anchor, a bridge, `or`, a fact
    without an entity, a step of life, a dimension from a measure), the values of the rows behind a cell add up to the
    cell's value: they are the rows the answer aggregates."""
    request = {**request_, "as_of": AS_OF}
    engine = shop_engine(backend.name)
    m = measure or request["measures"][0]
    answer = engine.compile(request)
    flags = [f for f in answer.flags]
    row = next(dict(zip(answer.columns, r)) for r in backend.query(answer.sql)
               if all(_same(dict(zip(answer.columns, r)).get(k), v) for k, v in cell.items() if k not in flags)
               and all(dict(zip(answer.columns, r))[f] == cell.get(f, False) for f in flags))
    rows, _ = drilled(backend, request, cell, measure)
    total = sum(r[-1] for r in rows if r[-1] is not None)
    assert total == pytest.approx(row[m] or 0, rel=1e-9, abs=1e-6), (row, len(rows))
    assert rows, "a cell with rows"


def _same(a, b) -> bool:
    if isinstance(a, dt.date):
        return a.isoformat() == str(b)
    if isinstance(a, float) and isinstance(b, (int, float)):
        return math.isclose(a, b)
    return a == b


def test_rows_of_a_window_over_dates_are_the_rows_of_its_days_once(con, backend):
    """revenue@last(7, day) in 10 March's row: the orders of 4-10 March, each row once with its own date, customer,
    status and channel; they add up to the cell."""
    rows, c = drilled(backend, {"measures": ["revenue@last(7, day)"], "by": ["day"], "as_of": AS_OF}, {"day": "2026-03-10"},
                      columns=("status", "channel"))
    assert c.columns == ("customer_id", "order_date", "status", "channel", "revenue@last(7, day)")
    same_rows(rows, con.execute(f"""SELECT o.customer_id, o.order_date, o.status, ca.channel, o.amount FROM {ORDERS}
                                    WHERE o.order_date BETWEEN DATE '2026-03-04' AND DATE '2026-03-10'""").fetchall())
    answer = shop_engine(backend.name).compile({"measures": ["revenue@last(7, day)"], "by": ["day"], "as_of": AS_OF})
    cell = next(r for r in backend.query(answer.sql) if r[0] == dt.date(2026, 3, 10))[-1]
    assert sum(r[-1] for r in rows) == pytest.approx(cell, rel=1e-9)
    # an as_of inside the last month ends the window there; a cell after as_of has no window
    rows, _ = drilled(backend, {"measures": ["revenue@last(7, day)"], "by": ["month"], "as_of": "2026-03-20"}, {"month": "2026-03-01"})
    same_rows(rows, con.execute(f"""SELECT o.customer_id, o.order_date, o.amount FROM {ORDERS}
                                    WHERE o.order_date BETWEEN DATE '2026-03-14' AND DATE '2026-03-20'""").fetchall())
    rows, _ = drilled(backend, {"measures": ["revenue@last(7, day)"], "by": ["day"], "as_of": "2026-03-20"}, {"day": "2026-03-31"})
    assert rows == []


def test_rows_of_a_state_are_the_intervals_in_force_with_their_days_in_the_cell(con, backend):
    """mrr in February's row: the subscriptions holding at the end of 28 February, each with its own start, the plan and
    the days of February it holds (from its start or 1 February to 28 February); they add up to the cell."""
    rows, c = drilled(backend, {"measures": ["mrr"], "by": ["month"], "as_of": AS_OF}, {"month": "2026-02-01"}, columns=("plan",))
    assert c.columns == ("customer_id", "started_on", "days", "plan", "mrr")
    same_rows(rows, con.execute("""
        SELECT customer_id, started_on, date_diff('day', greatest(started_on, DATE '2026-02-01'), DATE '2026-02-28') + 1, plan, mrr
        FROM subscriptions WHERE started_on <= DATE '2026-02-28' AND (ended_on IS NULL OR ended_on >= DATE '2026-03-01')""").fetchall())


def test_rows_of_days_and_distinct_state_values_add_up_to_the_cell(con, backend):
    """subscription_days (read: each_day) of March: one row per subscription holding on a March day, its value the March
    days it holds; subscribers (count_distinct, read: closing) in February: one row per subscription in force, the
    distinct customers equal the cell. Also a trim of the state leaves its outliers out."""
    request = {"measures": ["subscription_days"], "by": ["month"], "as_of": AS_OF}
    rows, c = drilled(backend, request, {"month": "2026-03-01"})
    assert c.columns == ("customer_id", "started_on", "days", "subscription_days")
    same_rows(rows, con.execute("""
        SELECT customer_id, started_on,
               date_diff('day', greatest(started_on, DATE '2026-03-01'),
                         least(coalesce(ended_on - INTERVAL 1 DAY, DATE '2026-03-31'), DATE '2026-03-31')) + 1,
               date_diff('day', greatest(started_on, DATE '2026-03-01'),
                         least(coalesce(ended_on - INTERVAL 1 DAY, DATE '2026-03-31'), DATE '2026-03-31')) + 1
        FROM subscriptions WHERE started_on <= DATE '2026-03-31' AND (ended_on IS NULL OR ended_on > DATE '2026-03-01')
          AND (ended_on IS NULL OR ended_on > started_on)""").fetchall())
    answer = shop_engine(backend.name).compile(request)
    cell = next(r for r in backend.query(answer.sql) if r[0] == dt.date(2026, 3, 1))[-1]
    assert sum(r[-1] for r in rows) == cell

    request = {"measures": ["subscribers"], "by": ["month"], "as_of": AS_OF}
    rows, c = drilled(backend, request, {"month": "2026-02-01"})
    answer = shop_engine(backend.name).compile(request)
    cell = next(r for r in backend.query(answer.sql) if r[0] == dt.date(2026, 2, 1))[-1]
    assert len({r[c.columns.index("customer_id")] for r in rows}) == cell
    assert all(r[c.columns.index("days")] >= 1 for r in rows)

    request = {"measures": ["subscribers@no_top1"], "by": ["month"], "as_of": AS_OF}
    rows, c = drilled(backend, request, {"month": "2026-02-01"})
    answer = shop_engine(backend.name).compile(request)
    cell = next(r for r in backend.query(answer.sql) if r[0] == dt.date(2026, 2, 1))[-1]
    assert len({r[c.columns.index("customer_id")] for r in rows}) == cell
    assert len(rows) < 137


def test_rows_of_a_state_read_its_own_conditions_and_life_window(con, backend):
    """A state's rows are the state's own rows: its filter modifier (`@de`), its `where` modifier and its life window
    and period cut them as the answer cuts them (not only the request's filters)."""
    rows, c = drilled(backend, {"measures": ["subscribers_at_start@de"], "by": [], "as_of": "2026-05-19",
                                "period": ["2026-03-25", "2026-05-15"]}, {})
    want = con.execute("""SELECT count(DISTINCT s.customer_id) FROM subscriptions s JOIN customers cu USING (customer_id)
                          WHERE cu.country = 'DE' AND s.started_on <= DATE '2026-03-24'
                            AND (s.ended_on IS NULL OR s.ended_on > DATE '2026-03-24')""").fetchone()[0]
    assert want == 47 and len({r[c.columns.index("customer_id")] for r in rows}) == want

    request = {"measures": ["subscription_days@D30"], "by": [], "as_of": "2026-03-14", "period": ["2026-01-10", "2026-01-11"]}
    answer = shop_engine(backend.name).compile(request)
    cell = backend.query(answer.sql)[0][0]
    rows, c = drilled(backend, request, {})
    assert rows and sum(r[-1] for r in rows) == cell
    anchor = c.columns.index("first_order_date")
    assert all(dt.date(2026, 1, 10) <= r[anchor] <= dt.date(2026, 1, 11) for r in rows)


def test_rows_of_a_state_with_a_dimension_of_another_state(con, backend):
    """A state read on one day, broken down by a dimension of another state (`plan_then`), keeps its day bounds in the
    rows: the rows behind each cell add up to it (they used to crash on the missing `__a`)."""
    for request in ({"measures": ["open_tickets@de"], "by": ["cohort_month", "plan_then"], "as_of": "2026-05-30"},
                    {"measures": ["balance"], "by": ["plan_then", "quarter"], "as_of": "2026-05-20"}):
        answer = shop_engine(backend.name).compile(request)
        for values in backend.query(answer.sql):
            row = dict(zip(answer.columns, values))
            rows, _ = drilled(backend, request, row)
            assert rows and sum(r[-1] for r in rows if r[-1] is not None) == pytest.approx(row[request["measures"][0]] or 0, rel=1e-9)


def test_a_cell_that_is_empty_has_no_rows(con, backend):
    """A window whose period starts after as_of is empty: there are no rows behind its cells (nor behind the total row),
    not the rows of the window ending at as_of."""
    for request, cell in [
        ({"measures": ["buyers@last(7, day)"], "by": ["cohort_month"], "as_of": "2026-01-23", "period": ["2026-03-22", "2026-05-05"],
          "totals": True}, {"cohort_month": None, "is_total": True}),
        ({"measures": ["order_spread@last(2, month)"], "by": [], "as_of": "2026-01-30", "period": ["2026-03-04", "2026-05-22"]}, {}),
        ({"measures": ["campaigns_used@to_date(month)"], "by": ["month"], "as_of": "2026-01-23", "period": ["2026-03-22", "2026-05-05"]},
         {"month": "2026-03-01"}),
    ]:
        rows, _ = drilled(backend, request, cell)
        assert rows == []


def test_rows_of_an_empty_funnel_total_row_are_refused_with_the_missing_link(con, backend):
    """The total row of a funnel step with no link to its keys or `where` (`@completed` on events) is empty; the rows
    behind it are refused by name with the missing link (not a missing CTE `f_events`)."""
    request = {"measures": ["purchase.viewed@completed"], "by": ["lifecycle_month", "country"], "as_of": "2026-05-15",
               "period": ["2026-04-08", "2026-05-07"], "totals": True}
    with pytest.raises(QueryError, match="has no rows behind the cell.*no link to status"):
        drilled(backend, request, {"lifecycle_month": None, "country": None, "is_total": True})


def test_rows_of_a_funnel_step_are_the_keys_and_their_first_event_of_each_step(con, backend):
    """purchase.bought in the paid channel: the customers whose best start (a view in paid, furthest, earliest) reached
    the purchase within a day, each once, with its start date and the first view, cart and purchase of that path; the
    rows' ones add up to the cell."""
    rows, c = drilled(backend, {"measures": ["purchase.bought"], "by": ["channel"], "as_of": AS_OF}, {"channel": "paid"})
    assert c.columns == ("customer_id", "event_time", "viewed", "carted", "bought", "purchase.bought")
    want = con.execute("""
        WITH starts AS (
            SELECT e.customer_id, e.event_time AS t1, ca.channel
            FROM events e LEFT JOIN campaigns ca ON ca.campaign_id = e.campaign_id
            WHERE e.event_type = 'view' AND CAST(e.event_time AS DATE) <= DATE '2026-04-01'
              AND e.event_time + INTERVAL 1 DAY <= DATE '2026-04-02'),
        carted AS (
            SELECT s.*, (SELECT min(x.event_time) FROM events x WHERE x.customer_id = s.customer_id AND x.event_type = 'cart'
                               AND x.event_time >= s.t1) AS t2 FROM starts s),
        bought AS (
            SELECT s.*, (SELECT min(x.event_time) FROM events x WHERE x.customer_id = s.customer_id AND x.event_type = 'purchase'
                               AND x.event_time >= s.t2) AS t3 FROM carted s),
        level AS (
            SELECT s.*, 1 + CASE WHEN t2 <= t1 + INTERVAL 1 DAY THEN 1 ELSE 0 END
                       + CASE WHEN t3 <= t1 + INTERVAL 1 DAY THEN 1 ELSE 0 END AS level FROM bought s),
        best AS (
            SELECT s.*, row_number() OVER (PARTITION BY customer_id ORDER BY level DESC, t1, channel) AS rn FROM level s)
        SELECT customer_id, CAST(t1 AS DATE), t1, CASE WHEN level >= 2 THEN t2 END, CASE WHEN level >= 3 THEN t3 END, 1
        FROM best WHERE rn = 1 AND channel = 'paid' AND level >= 3""").fetchall()
    same_rows(rows, want)
    answer = shop_engine(backend.name).compile({"measures": ["purchase.bought"], "by": ["channel"], "as_of": AS_OF})
    cell = next(r for r in backend.query(answer.sql) if r[0] == "paid")[-1]
    assert sum(r[-1] for r in rows) == cell and cell == len(rows)


def test_rows_of_funnel_modes_are_the_keys_that_reached_the_step(con, backend):
    """A session funnel (per a dimension: the key is the session), one holding a product at every step, one with an
    exclusion: each row is a key that reached the step, with the times of its steps and no later than the next."""
    for request, cell, columns in [
        ({"measures": ["session_purchase.bought"], "as_of": AS_OF}, {}, ()),
        ({"measures": ["product_purchase.bought"], "by": ["channel"], "as_of": AS_OF}, {"channel": "paid"}, ()),
        ({"measures": ["checkout.bought"], "by": ["channel"], "as_of": AS_OF}, {"channel": "paid"}, ()),
    ]:
        engine = shop_engine(backend.name)
        rows, c = drilled(backend, request, cell)
        answer = engine.compile(request)
        rows_answer = backend.query(answer.sql)
        same = [r for r in rows_answer if all(r[i] == cell[k] for i, k in enumerate(answer.columns) if k in cell)] if cell else rows_answer
        cell_value = same[0][answer.columns.index(request["measures"][0])]
        assert len(rows) == cell_value and all(r[-1] == 1 for r in rows)
        steps = [s for s in ("viewed", "carted", "bought") if s in c.columns]
        for r in rows:
            times = [r[c.columns.index(s)] for s in steps]
            assert all(t is not None for t in times) and times == sorted(times)
            assert r[c.columns.index("event_time")] == min(times).date()


@pytest.mark.parametrize(("request_", "cell", "measure", "said"), [
    ({"measures": ["subscription_days@last(7, day)"], "by": ["day"]}, {"day": "2026-02-01"}, None, "a window over dates of a state"),
    ({"measures": ["purchase.bought@last(7, day)"], "by": ["channel"]}, {"channel": "paid"}, None, "a window over dates"),
    ({"measures": ["m"], "formulas": {"m": "mrr + revenue"}, "by": ["month"]}, {"month": "2026-02-01"}, None, "read from different rows"),
    ({"measures": ["checkout.hours_to_buy"], "by": ["channel"]}, {"channel": "paid"}, None, "a funnel's time to convert"),
    ({"measures": ["purchase_conversion"], "by": ["channel"]}, {"channel": "paid"}, None, "a formula over a funnel's step"),
    ({"measures": ["median_aov@last(7, day)"], "by": ["country"]}, {"country": "DE"}, None, "a nested measure with a window over dates"),
    ({"measures": ["m"], "formulas": {"m": "median_aov + 1"}, "by": ["country"]}, {"country": "DE"}, None, "a formula over a nested measure"),
    ({"measures": ["roas"], "by": ["month"]}, {"month": "2026-02-01"}, None, "different facts"),
    ({"measures": ["aov@capped"], "by": ["country"]}, {"country": "DE"}, None, "read from different rows"),
    ({"measures": ["revenue"], "by": ["country"]}, {"country": "DE"}, None, "no link to category"),
    ({"measures": ["revenue"], "by": ["country"]}, {"contry": "DE"}, None, "not a key of `by`"),
    ({"measures": ["revenue"], "by": ["country"], "min_group": True}, {"country": None, "is_other": True}, None, "the row is_other merges groups"),
    ({"measures": ["revenue"], "by": ["month"]}, {"month": "February"}, None, "is a date"),
    ({"measures": ["spend"], "by": ["channel"]}, {"channel": "paid"}, "spend@paid@nope", "unknown modifier"),
    ({"measures": ["mrr@completed"], "by": []}, {}, None, "no link to status"),
    ({"measures": ["subscribers_at_start@paid"], "by": []}, {}, None, "no link to channel"),
    ({"measures": ["avg_price@de"], "by": []}, {}, None, "no link to country"),
    ({"measures": ["signed_up@last(2, month)"], "by": [], "filters": {"status": ["completed"]}}, {}, None, "no link to status"),
    ({"measures": ["signed_up@last(2, month)", "signed_up@ignore(status)"], "by": [], "filters": {"status": ["completed"]}}, {}, None, "no link to status"),
])
def test_a_cell_whose_rows_are_not_rows_of_one_fact_is_refused(request_, cell, measure, said):
    """A window (every day of it), a state (rows held on days), a funnel's step, a nested measure over a formula, a
    formula over two facts or over rows cut differently: the rows of such a cell are not rows of one fact, said so."""
    engine = shop_engine("duckdb")
    columns = ("category",) if said == "no link to category" else ()
    with pytest.raises(QueryError, match=said):
        compile_rows(engine.model, {**request_, "as_of": AS_OF}, cell, measure, columns)


def test_rows_are_cut_at_the_limit_with_a_note(con):
    engine = Engine.from_file(MODEL, con=con)
    result = engine.rows({"measures": ["orders"], "by": ["country"], "as_of": AS_OF}, {"country": "DE"}, limit=3)
    assert len(result.rows) == 3 and [n.code for n in result.notes] == ["ROWS_CUT"]
    full = engine.rows({"measures": ["orders"], "by": ["country"], "as_of": AS_OF}, {"country": "DE"}, limit=10_000)
    assert not full.notes and full.rows[:3] == result.rows and len(full.rows) == sum(r[-1] for r in full.rows)
    assert [r[1] for r in full.rows] == sorted(r[1] for r in full.rows)          # by date
    with pytest.raises(QueryError, match="limit is a whole number"):
        engine.rows({"measures": ["orders"]}, {}, limit=0)


CHANGES = """WITH m AS (SELECT ca2.channel AS k, sum(o.amount) FILTER (WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31') AS now,
                       sum(o.amount) FILTER (WHERE o.order_date BETWEEN DATE '2026-02-01' AND DATE '2026-02-28') AS before
                FROM orders o JOIN customers cu USING (customer_id) LEFT JOIN campaigns ca2 ON ca2.campaign_id = cu.acq_campaign_id GROUP BY 1),
          t AS (SELECT NULL AS k, sum(now) AS now, sum(before) AS before FROM m)
     SELECT k, now, before, now - before, (now - before) / (SELECT sum(now) - sum(before) FROM m), abs(now - before), false FROM m
     UNION ALL SELECT k, now, before, now - before, 1.0, abs(now - before), true FROM t"""


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_every_dialect_compiles_the_rows_of_every_kind(dialect):
    """The statements of a window, a state, a funnel's step and a nested measure over a formula are trees, written for
    every dialect."""
    engine = shop_engine("duckdb")
    for request, cell, columns in [
        ({"measures": ["revenue@last(7, day)"], "by": ["day"], "as_of": AS_OF}, {"day": "2026-03-10"}, ("status",)),
        ({"measures": ["mrr"], "by": ["month"], "as_of": AS_OF}, {"month": "2026-02-01"}, ("plan",)),
        ({"measures": ["subscription_days@D30"], "by": [], "as_of": "2026-03-14", "period": ["2026-01-10", "2026-01-11"]}, {}, ("country",)),
        ({"measures": ["open_tickets@de"], "by": ["cohort_month", "plan_then"], "as_of": "2026-05-30"},
         {"cohort_month": "2026-02-01", "plan_then": None}, ("country",)),
        ({"measures": ["buyers@last(7, day)"], "by": [], "as_of": "2026-01-23", "period": ["2026-03-22", "2026-05-05"]}, {}, ()),
        ({"measures": ["purchase.bought"], "by": ["channel"], "as_of": AS_OF}, {"channel": "paid"}, ("country",)),
        ({"measures": ["median_aov"], "by": ["country"], "as_of": AS_OF}, {"country": "DE"}, ()),
        ({"measures": ["session_purchase.bought"], "as_of": AS_OF}, {}, ()),
    ]:
        c = compile_rows(engine.model, request, cell, None, columns, 100, None, dialect)
        assert c.sql and c.columns


def _with_drills(tmp_path: Path, **drills: list[str]) -> Path:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    for name, columns in drills.items():
        raw["measures"][name]["drill"] = columns
    path = tmp_path / "model.yaml"
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")
    return path


def test_a_measures_drill_list_is_the_default_columns_of_rows(con, tmp_path, capsys):
    """A measure's `drill: [status, channel]` in the model gives `rows` its dimensions when the call gives none; a
    request's own `columns` wins (an empty list asks for none). The command and the MCP tool pass it too."""
    path = _with_drills(tmp_path, orders=["status", "channel"], aov=["status"])
    engine = Engine.from_file(path, con=con)
    request = {"measures": ["orders"], "by": ["country"], "as_of": AS_OF}
    result = engine.rows(request, {"country": "DE"}, limit=10_000)
    assert result.columns == ("customer_id", "order_date", "status", "channel", "orders")
    same_rows([tuple(r) for r in result.rows], known(con, AS_OF).execute(f"""SELECT o.customer_id, o.order_date, o.status, ca.channel, 1 FROM {ORDERS}
                                                                           WHERE cu.country = 'DE'""").fetchall())
    assert engine.rows(request, {"country": "DE"}, columns=["status"], limit=1).columns == ("customer_id", "order_date", "status", "orders")
    assert engine.rows(request, {"country": "DE"}, columns=[], limit=1).columns == ("customer_id", "order_date", "orders")
    assert engine.rows({"measures": ["revenue", "orders"], "by": ["country"], "as_of": AS_OF}, {"country": "DE"}, measure="orders", limit=1).columns \
        == ("customer_id", "order_date", "status", "channel", "orders")
    assert engine.rows({"measures": ["aov"], "by": ["country"], "as_of": AS_OF}, {"country": "DE"}, limit=1).columns \
        == ("customer_id", "order_date", "status", "revenue", "orders")

    db = tmp_path / "shop.duckdb"
    con.execute(f"ATTACH '{db.as_posix()}' AS f")
    for table in ("orders", "customers", "campaigns"):
        con.execute(f"CREATE TABLE f.{table} AS SELECT * FROM {table}")
    con.execute("DETACH f")
    from maratus.__main__ import main
    assert main(["rows", str(path), str(db), "--request", json.dumps(request), "--cell", '{"country": "DE"}', "--limit", "2"]) == 0
    out = capsys.readouterr().out
    assert "status" in out and "channel" in out

    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server

    async def call(columns):
        async with Client(server(engine)) as c:
            args = {"request": request, "cell": {"country": "DE"}, "limit": 1}
            if columns is not None:
                args["columns"] = columns
            return await c.call_tool("rows", args)

    default = asyncio.run(call(None)).structured_content
    assert [c["name"] for c in default["columns"]] == ["customer_id", "order_date", "status", "channel", "orders"]
    own = asyncio.run(call([])).structured_content
    assert [c["name"] for c in own["columns"]] == ["customer_id", "order_date", "orders"]


@pytest.mark.parametrize(("measure", "drill", "said"), [
    ("orders", "status", "expected a list"),
    ("orders", ["status", 3], "expected a list"),
    ("orders", ["contry"], "unknown dimension 'contry'"),
    ("orders", ["status", "status"], "listed twice"),
    ("orders", ["category"], "orders has no link to category"),
    ("carts", ["category"], "several values per row of events"),
    ("roas", ["status"], "different facts"),
    ("median_aov", ["country"], r'nested measure .* leave `drill` out'),
])
def test_a_drill_column_list_is_checked_at_load(measure, drill, said):
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"][measure]["drill"] = drill
    with pytest.raises(ModelError, match=said):
        build(raw)


def test_changes_by_the_members_of_a_dimension(con, backend):
    """Revenue in March against February by the channel that brought the customer: each channel's revenue in both,
    the change, its share of the whole's change (they add up to 1), the largest change first, the whole in is_total."""
    engine = shop_engine(backend.name)
    body, shift, adds = changes_request(engine.model, {"measures": ["revenue"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF}, "acq_channel")
    assert shift == (-1, "month") and adds
    c = engine.compile(body)
    assert c.columns == ("acq_channel", "revenue", "revenue@shift(-1, month)", "__change", "__share", SIZE, "is_total")
    want = sorted(con.execute(CHANGES).fetchall(), key=lambda r: (r[-1], -r[5]))
    got = backend.query(c.sql)
    assert len(got) == len(want) == 3
    for g, w in zip(got, want):
        assert g[0] == w[0] and g[-1] == w[-1]
        assert list(g[1:6]) == pytest.approx(list(w[1:6]), rel=1e-9)


def test_changes_of_a_ratio_give_no_share(con):
    """The members' changes of a distinct count or a ratio do not add up to the whole's: no share, with a note; the
    default shift of a period that is not whole months is as many days back; `limit` keeps the largest changes."""
    engine = Engine.from_file(MODEL, con=con)
    result = engine.change_by({"measures": ["buyers"], "period": ["2026-03-10", "2026-03-23"], "as_of": AS_OF}, "country", limit=2)
    assert result.columns == ("country", "buyers", "buyers@shift(-14, day)", "change", "is_total")
    assert [n.code for n in result.notes] == ["CHANGE_NOT_ADDITIVE", "CHANGE_COMPARED"]
    want = con.execute("""SELECT cu.country, count(DISTINCT o.customer_id) FILTER (WHERE o.order_date BETWEEN DATE '2026-03-10' AND DATE '2026-03-23'),
                                 count(DISTINCT o.customer_id) FILTER (WHERE o.order_date BETWEEN DATE '2026-02-24' AND DATE '2026-03-09')
                          FROM orders o JOIN customers cu USING (customer_id) GROUP BY 1""").fetchall()
    top = sorted(want, key=lambda r: -abs(r[1] - r[2]))[:2]
    assert [r[:4] for r in result.rows[:2]] == [(k, a, b, a - b) for k, a, b in top]
    assert result.rows[-1][-1] is True and len(result.rows) == 3


@pytest.mark.parametrize(("measure", "dimension", "adds"), [
    ("revenue", "country", True), ("orders", "status", True), ("revenue - tips", "country", True),
    ("buyers", "country", False),                   # a customer who bought in both members counts once in the whole
    ("aov", "country", False),                      # a ratio
    ("revenue@no_whales", "country", False),        # the whales are ranked within each member
    ("carts", "category", False),                   # a cart in two categories is in both members
])
def test_a_share_only_where_the_members_add_up_to_the_whole(measure, dimension, adds):
    """Whether the members' changes add up to the whole's change, so that each has a share of it (that the shares then
    add up to 1 on the data is checked above)."""
    engine = shop_engine("duckdb")
    base = {"measures": [measure], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF}
    if " " in measure:
        base = {**base, "measures": ["m"], "formulas": {"m": measure}}
    body, _, got = changes_request(engine.model, base, dimension)
    assert got is adds and ("__share" in body["measures"]) is adds


@pytest.mark.parametrize(("request_", "dimension", "shift", "said"), [
    ({"measures": ["revenue"]}, "country", None, "needs `period`"),
    ({"measures": ["revenue", "orders"], "period": "last 1 month"}, "country", None, "one measure"),
    ({"measures": ["revenue"], "period": "last 1 month", "by": ["month"]}, "country", None, "takes no by"),
    ({"measures": ["revenue"], "period": "last 1 month"}, "month", None, "a calendar key"),
    ({"measures": ["revenue"], "period": "last 1 month"}, "contry", None, "unknown dimension"),
    ({"measures": ["revenue"], "period": "last 1 month"}, "country", [-1, "fortnight"], "shift is"),
])
def test_changes_refuse_what_they_cannot_answer(request_, dimension, shift, said):
    engine = shop_engine("duckdb")
    with pytest.raises(QueryError, match=said):
        changes_request(engine.model, {**request_, "as_of": AS_OF}, dimension, shift)
