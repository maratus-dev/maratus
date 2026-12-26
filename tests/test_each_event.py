"""A window around each event of the entity (`seen@each(tickets_opened)@life(-7, -1)`: the events of the seven days before
every ticket, not before the first one): a row in the windows of two events counts with each of them, as DAX's
SUMX(events, CALCULATE([seen], DATESINPERIOD(...))); calendar keys and `period` read the event's day. In the shop most
customers with tickets have several, close enough for windows to overlap, so one window per customer, or each row once,
gives other numbers. Every engine test compares with SQL written by hand against the raw tables."""
from __future__ import annotations

import copy

import pytest
import yaml
from conftest import MODEL
from hypothesis import strategies as st
from reference import Data
from test_differential import RAW, case, compare, data, dirty, dirty_backend, held_data, requests, sharded, sort_kept, with_roles

from maratus import Engine, ModelError, QueryError, build

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

AS_OF = "2026-04-30"
PAIRS = "tickets t JOIN events e USING (customer_id)"
OPENED, SEEN = "CAST(t.opened_at AS DATE)", "CAST(e.event_time AS DATE)"


def _more(raw: dict) -> dict:
    raw["measures"] |= {
        "seen": {"fact": "events", "agg": "count"},
        "visitors_seen": {"fact": "events", "agg": "count_distinct", "expr": "customer_id"},
        "seen_before": {"expr": "seen@each(tickets_opened)@life(-7, -1)"},
        "seen_per_ticket": {"expr": "seen_before / nullif(tickets_opened, 0)"},
        "median_before": {"of": "seen_before", "per": "entity", "agg": "median"},
        "good_orders": {"fact": "orders", "agg": "count", "where": "{customer_aov} >= 100"},
    }
    raw["dimensions"]["seen_near_tickets"] = {"measure": "seen@each(tickets_opened)@life(-14, 0)"}
    return raw


def _engine(dialect: str = "duckdb", **measures) -> Engine:
    raw = _more(yaml.safe_load(MODEL.read_text(encoding="utf-8")))
    raw["measures"] |= measures
    return Engine(build(raw), dialect=dialect)


def _rows(backend, q: dict) -> list[tuple]:
    return [tuple(r) for r in backend.query(_engine(backend.name).compile({"as_of": AS_OF, **q}).sql)]


def test_the_days_before_each_ticket_by_month(con, backend):
    """Pairs of an event and a ticket, by the ticket's month and in a period of ticket days; per ticket, a ratio of two
    measures. One window per customer (their first ticket) and each event once give fewer."""
    got = _rows(backend, {"measures": ["seen_before", "tickets_opened", "seen_per_ticket"], "by": ["month"], "period": ["2026-01-10", "2026-03-31"]})
    window = f"{SEEN} BETWEEN {OPENED} - 7 AND {OPENED} - 1"
    want = con.execute(f"""WITH p AS (SELECT date_trunc('month', t.opened_at) AS m, count(*) AS n FROM {PAIRS}
                                      WHERE {window} AND {OPENED} BETWEEN DATE '2026-01-10' AND DATE '2026-03-31' GROUP BY 1)
        SELECT CAST(date_trunc('month', opened_at) AS DATE), any_value(p.n), count(*) FROM tickets JOIN p ON p.m = date_trunc('month', opened_at)
        WHERE CAST(opened_at AS DATE) BETWEEN DATE '2026-01-10' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert [g[:3] for g in got] == want and [g[3] for g in got] == [pytest.approx(w[1] / w[2]) for w in want]
    once, first, pairs = con.execute(f"""SELECT count(DISTINCT e.event_id), count(*) FILTER (WHERE t.opened_at = f.opened_at), count(*)
        FROM {PAIRS} JOIN (SELECT customer_id, min(opened_at) AS opened_at FROM tickets GROUP BY 1) f USING (customer_id) WHERE {window}""").fetchone()
    assert once < pairs and first < pairs


def test_the_hours_before_each_ticket(con, backend):
    """From the event's own moment, and the hours after it: a ticket opened on the last days is too young for them."""
    got = _rows(backend, {"measures": ["seen@each(tickets_opened)@life(-72, -1, hour)", "seen@each(tickets_opened)@life(0, 71, hour)"]})
    want = con.execute(f"""SELECT count(*) FILTER (WHERE e.event_time >= t.opened_at - INTERVAL 72 HOUR AND e.event_time < t.opened_at),
               count(*) FILTER (WHERE e.event_time >= t.opened_at AND e.event_time < t.opened_at + INTERVAL 72 HOUR AND {OPENED} <= DATE '{AS_OF}' - 3)
        FROM {PAIRS} WHERE {OPENED} <= DATE '{AS_OF}'""").fetchall()
    days = con.execute(f"SELECT count(*) FROM {PAIRS} WHERE {SEEN} BETWEEN {OPENED} - 3 AND {OPENED} - 1").fetchone()
    assert got == want and all(want[0]) and days[0] != want[0][0]


def test_events_of_its_own_fact_and_with_conditions(con, backend):
    """The events before each cart (one table, a condition on the events only), and the carts before each order of a
    customer of a good average order (a dimension from a measure: the customer's value, not the event's)."""
    got = _rows(backend, {"measures": ["carts@each(good_orders)@life(-10, 0)", "seen@each(carts)@life(-10, -1)"]})
    want = con.execute(f"""SELECT (SELECT count(*) FROM orders o JOIN events e USING (customer_id)
                                    WHERE o.order_date <= DATE '{AS_OF}' AND e.event_type = 'cart' AND {SEEN} BETWEEN o.order_date - 10 AND o.order_date
                                      AND o.customer_id IN (SELECT customer_id FROM orders WHERE order_date <= DATE '{AS_OF}' GROUP BY 1 HAVING sum(amount) / count(*) >= 100)),
                                  (SELECT count(*) FROM events a JOIN events e USING (customer_id) WHERE a.event_type = 'cart' AND CAST(a.event_time AS DATE) <= DATE '{AS_OF}'
                                      AND {SEEN} BETWEEN CAST(a.event_time AS DATE) - 10 AND CAST(a.event_time AS DATE) - 1)""").fetchall()
    assert got == want and all(want[0])


def test_filters_cut_the_counted_rows_and_distinct_counts_once(con, backend):
    """A filter of the request is on the rows counted (the customer's country, the event's type); a distinct count
    counts a customer once, however many windows they are in."""
    q = {"measures": ["seen@each(tickets_opened)@life(-21, -1)", "visitors_seen@each(tickets_opened)@life(-21, -1)"], "by": ["country"], "filters": {"country": ["DE", "FR"]}}
    want = con.execute(f"""SELECT c.country, count(*), count(DISTINCT customer_id) FROM {PAIRS} JOIN customers c USING (customer_id)
        WHERE {SEEN} BETWEEN {OPENED} - 21 AND {OPENED} - 1 AND {OPENED} <= DATE '{AS_OF}' AND c.country IN ('DE', 'FR') GROUP BY 1 ORDER BY 1""").fetchall()
    assert _rows(backend, q) == want and all(w[1] > w[2] for w in want)


def test_an_axis_of_the_entity_beside_the_event(con, backend):
    """By the week since the account was opened, and under a filter on its day: read on the customer's row, not the
    event's, which the lives start on."""
    account = f"date_diff('day', CAST(c.signup_at AS DATE), {SEEN})"
    pairs = f"{PAIRS} JOIN customers c USING (customer_id) WHERE {SEEN} BETWEEN {OPENED} - 7 AND {OPENED} - 1 AND {OPENED} <= DATE '{AS_OF}'"
    want = con.execute(f"SELECT CAST(floor({account} / 7) AS INTEGER), count(*) FROM {pairs} GROUP BY 1 ORDER BY 1").fetchall()
    assert _rows(backend, {"measures": ["seen_before"], "by": ["account_week"], "fill": False}) == want and len(want) > 5
    want = con.execute(f"SELECT count(*) FROM {pairs} AND {account} < 30").fetchall()
    assert _rows(backend, {"measures": ["seen_before"], "filters": {"account_day": {"lt": 30}}}) == want and want[0][0] > 0


def test_per_customer_as_a_dimension_and_in_a_nested_measure(con, backend):
    """Per customer: the median over the customers with events before their tickets, and the pairs of each customer as a
    dimension (0 for one without a ticket, whose life has no event)."""
    per = f"""SELECT customer_id, count(*) AS n FROM {PAIRS} WHERE {OPENED} <= DATE '{AS_OF}' AND {SEEN} BETWEEN {OPENED} - {{}} AND {OPENED} {{}} GROUP BY 1"""
    assert _rows(backend, {"measures": ["median_before"]}) == [(pytest.approx(con.execute(f"SELECT median(n) FROM ({per.format(7, '- 1')})").fetchone()[0]),)]
    got = _rows(backend, {"measures": ["new_customers"], "by": ["seen_near_tickets"]})
    want = con.execute(f"""SELECT coalesce(p.n, 0) AS k, count(*) FROM customers c LEFT JOIN ({per.format(14, '')}) p USING (customer_id)
                           WHERE c.first_order_date <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and len(want) > 4


def test_a_row_after_as_of_changes_nothing(con):
    """Neither an event nor a ticket of the days after as_of, nor a window that is not over: the tickets of the last
    three days are too young for the days after them."""
    q = {"measures": ["seen_before", "seen@each(tickets_opened)@life(0, 3)", "seen@each(tickets_opened)@life(-24, 29, hour)", "seen_before@shift(1, week)"],
         "by": ["day"], "period": ["2026-02-10", "2026-03-10"], "as_of": "2026-03-10"}
    sql = _engine().compile(q).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO events SELECT * REPLACE (TIMESTAMP '2026-03-11 00:00:00' AS event_time) FROM events")
        con.execute("INSERT INTO tickets SELECT * REPLACE (TIMESTAMP '2026-03-11 00:00:00' AS opened_at, NULL AS closed_at) FROM tickets")
        assert con.execute(sql).fetchall() == before and any(r[1] for r in before) and any(r[2] for r in before)
    finally:
        con.execute("ROLLBACK")


@pytest.mark.parametrize(("ref", "error"), [
    ("seen@each(tickets_opened)", "say which with a life window"),
    ("spend@each(tickets_opened)@life(-7, -1)", "spend has no entity"),
    ("subscribers@each(tickets_opened)@life(0, 4)", "a state"),
    ("seen@each(revenue)@life(-7, -1)", "revenue is a sum"),
    ("seen@each(aov)@life(-7, -1)", "aov is a formula"),
    ("seen@each(clicks)@life(-7, -1)", "no events of an entity|unknown measure|has no entity|is a sum"),
    ("seen@each(tickets_closed)@life(-7, -1)", "read at the end of a row"),
    ("seen@each(nothing)@life(-7, -1)", "unknown measure nothing"),
    ("seen@each(tickets_opened)@each(carts)@life(-7, -1)", "already counts from another anchor"),
    ("seen@anchor(signup)@each(carts)@life(-7, -1)", "already counts from another anchor"),
])
def test_refused(ref, error):
    with pytest.raises(QueryError, match=error):
        _engine().compile({"measures": [ref], "as_of": AS_OF})


def test_a_model_is_checked_when_it_is_loaded():
    with pytest.raises(ModelError, match="measure bad: .*revenue is a sum"):
        _engine(bad={"expr": "seen@each(revenue)@D7"})


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_compiles_on_every_dialect(dialect):
    q = {"measures": ["seen_per_ticket", "seen@each(good_orders)@life(-6, 23, hour)", "median_before"], "by": ["month", "country"], "as_of": AS_OF}
    assert "__ev" in _engine(dialect).compile(q).sql


EACH_RAW = _more(copy.deepcopy(RAW))
EACH_MODEL = build(EACH_RAW)
EACH_REF = with_roles(EACH_MODEL)
EACH_DATA: list[Data] = []
EVENTS = ["sold_n", "tickets_opened", "orders", "carts", "good_orders"]
WINDOWS = ["life(-7, -1)", "D7", "life(-21, 9)", "DAY19+", "life(-100, -1, hour)", "life(0, 199, hour)"]


@st.composite
def each_requests(draw):
    """A drawn request with measures counted in a window around each event."""
    req = draw(requests())
    refs = [f"{draw(st.sampled_from(['seen', 'sold_n', 'sold_n', 'carts', 'revenue', 'orders', 'tickets_closed', 'aov', 'visitors_seen', 'new_customers']))}@each({draw(st.sampled_from(EVENTS))})"
            f"@{draw(st.sampled_from(WINDOWS))}{draw(st.sampled_from(['', '', '@no_whales', '@shift(-1, month)', '@shift(1, week)', '@last(2, month)', '@paid']))}"
            for _ in range(draw(st.integers(1, 2)))]
    if draw(st.integers(0, 3)) == 0:
        refs.append(draw(st.sampled_from(["median_before", "seen_per_ticket"])))
    req["measures"] = [*req["measures"][:1], *dict.fromkeys(refs)]
    if draw(st.integers(0, 4)) == 0:
        req["by"] = [*req["by"][:1], "seen_near_tickets"]
    return sort_kept(req)


@case({"measures": ["seen@each(tickets_opened)@life(-21, 9)@no_whales"], "by": ["month"], "as_of": "2026-04-01"})
@case({"measures": ["median_before", "seen_per_ticket"], "by": ["cohort_month", "country"], "as_of": "2026-04-01"})
@case({"measures": ["revenue@each(carts)@life(0, 199, hour)", "seen@each(orders)@life(-21, 9)"], "by": [], "as_of": "2026-05-26",
       "filters": {"account_day": {"lt": -20}}})
# through a bridge a row counts once per value and event: the reference, one row per number, counted it once around two tickets
@case({"measures": ["carts@each(tickets_opened)@DAY19+@last(2, month)"], "by": ["department"], "as_of": "2026-02-19", "fill": False})
# shifted a month back, a cohort is old enough by its moved days: no cohort of January is, so its row is empty, not 0
@case({"measures": ["seen@each(tickets_opened)@life(-100, -1, hour)@shift(-1, month)", "visitors_seen@each(orders)@life(0, 199, hour)"],
       "by": ["cohort_month"], "as_of": "2026-01-17", "cohort": ["2026-01-02", "2026-04-11"], "anchor": "first_order"})
@case({"measures": ["orders@D3@anchor(signup)@shift(-1, month)"], "by": ["cohort_month"], "as_of": "2026-01-17", "cohort": ["2026-01-02", "2026-04-11"],
       "anchor": "first_order"})
# a shifted window around events beside a condition on a dimension from a measure ended in a KeyError (the big run of 23 Dec 2026)
@case({"measures": ["plans_listed@total(stage_month)", "visitors_seen@each(tickets_opened)@life(-21, 9)@shift(-1, month)", "carts@each(carts)@life(0, 199, hour)@shift(1, week)"],
       "by": ["category", "acq_channel"], "as_of": "2026-01-24", "cohort": ["2026-03-06", "2026-03-20"], "filters": {"and": [{"orders_d7": [1, 5], "nth_step": [1, 2]}]},
       "having": {"plans_listed@total(stage_month)": {"not": [0]}, "p25_spend": {"empty": True}}})
@sharded(each_requests)
def test_windows_around_events_agree_with_reference(dirty, dirty_backend, data, req):
    held = held_data(EACH_DATA, EACH_REF, dirty)
    held.bound()
    compare(dirty, dirty_backend, held, req, (EACH_MODEL, EACH_REF))
