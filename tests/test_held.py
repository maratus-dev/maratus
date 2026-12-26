"""How many rows of a fact of intervals are in force at a row's time (`agg: count` on a dimension of a state): OULAD's
question 20, students registered in several course runs at once, and the shop's customers with two subscriptions or
tickets at a time. The hand-written SQL joins every row in force to the row and counts them; the drawn requests are
compared with the reference evaluator."""
from __future__ import annotations

import copy

import duckdb
import pytest
import yaml
from conftest import DATA, MODEL
from hypothesis import strategies as st
from reference import Data, Evaluator
from test_differential import DIFF_MODEL, DIRT, RAW, REF_MODEL, case, compare, data, dirty, dirty_backend, held_data, requests, sharded, sort_kept, with_roles

from maratus import Engine, ModelError, QueryError, build

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

AS_OF = "2026-04-30"


def test_an_interval_of_nobody_labels_no_row_of_nobody():
    """Two orders, a guest's and customer 1's; two subscriptions open since December, one without a customer (legacy), one of customer 1 (basic): the guest's order
    is on no plan. Joining the two empty keys gives legacy, as the reference did (23 Dec 2026)."""
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(DIRT)
    con.execute("DELETE FROM orders; DELETE FROM subscriptions")
    con.execute("INSERT INTO orders BY NAME SELECT 1 AS order_id, NULL AS customer_id, DATE '2026-02-01' AS order_date, 10 AS amount UNION ALL SELECT 2, 1, DATE '2026-02-01', 20")
    con.execute("INSERT INTO subscriptions VALUES (1, NULL, 'legacy', 5, DATE '2025-12-01', NULL), (2, 1, 'basic', 10, DATE '2025-12-01', NULL)")
    q = {"measures": ["orders", "revenue"], "by": ["plan_then"], "as_of": AS_OF}
    want = [("basic", 1, 20.0), (None, 1, 10.0)]
    assert con.execute(Engine(DIFF_MODEL, dialect="duckdb").compile(q).sql).fetchall() == want
    assert [tuple(r) for r in Evaluator(REF_MODEL, con, Data(REF_MODEL, con)).answer(q)] == want
    con.close()

HELD = {
    "tickets_open": {"fact": "tickets", "agg": "count", "description": "the customer's tickets open at the time of the row, itself among them"},
    "open_before": {"fact": "tickets", "agg": "count", "before": True},          # just before the row's time: without itself
    "plans_at_once": {"fact": "subscriptions", "agg": "count"},
    "country_plans": {"fact": "subscriptions", "agg": "count", "per": "country"},      # by another key than the entity: the customer's country
}
BASE = "FROM orders o LEFT JOIN customers c USING (customer_id)"


def _raw(dims: dict | None = None) -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"].update(dims or HELD)
    raw["measures"] |= {"seen": {"fact": "events", "agg": "count"}, "held_any": {"fact": "subscriptions", "agg": "count", "read": "touching"}}
    raw["modifiers"]["together"] = {"filters": {"plans_at_once": {"between": [2, None]}}}
    return raw


def _rows(backend, q: dict) -> list[tuple]:
    return backend.query(Engine(build(_raw()), dialect=backend.name).compile(q).sql)


def test_the_rows_in_force_at_an_events_time(con, backend):
    """Events by the customer's tickets open at the event's second, by hand; 0, not empty, for a customer without one
    (most have none), and no value for an event of nobody."""
    got = _rows(backend, {"measures": ["seen"], "by": ["tickets_open"], "as_of": AS_OF})
    want = con.execute(f"""SELECT CASE WHEN e.customer_id IS NOT NULL THEN (SELECT count(*) FROM tickets t WHERE t.customer_id = e.customer_id
                                    AND t.opened_at <= e.event_time AND (t.closed_at IS NULL OR t.closed_at > e.event_time)) END k, count(*)
                           FROM events e WHERE CAST(e.event_time AS DATE) <= DATE '{AS_OF}' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert [tuple(g) for g in got] == want and {0, 1, 2} <= {w[0] for w in want}


def test_a_row_of_its_own_fact_counts_itself_and_before_it_does_not(con, backend):
    """A ticket's own opening: with the tickets open then, itself among them; just before it, the others only."""
    q = {"measures": ["tickets_opened"], "by": ["tickets_open", "open_before"], "as_of": AS_OF}
    got = _rows(backend, q)
    want = con.execute("""SELECT (SELECT count(*) FROM tickets t WHERE t.customer_id = a.customer_id AND t.opened_at <= a.opened_at
                                  AND (t.closed_at IS NULL OR t.closed_at > a.opened_at)) k,
                                 (SELECT count(*) FROM tickets t WHERE t.customer_id = a.customer_id AND t.opened_at < a.opened_at
                                  AND (t.closed_at IS NULL OR t.closed_at >= a.opened_at) AND (t.closed_at IS NULL OR t.closed_at > t.opened_at)) b, count(*)
                          FROM tickets a GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert [tuple(g) for g in got] == want and any(w[0] == 2 and w[1] == 1 for w in want)


def test_customers_with_two_subscriptions_at_the_end_of_the_month(con, backend):
    """OULAD's question on the shop: the customers by how many of their subscriptions hold on the last day of the month,
    a state's own label read on the day it reads; and only those with more than one (a filter)."""
    q = {"measures": ["subscribers", "mrr"], "by": ["month", "plans_at_once"], "period": ["2026-01-01", "2026-04-30"], "as_of": AS_OF}
    by_hand = """WITH m AS (SELECT * FROM (VALUES (DATE '2026-01-31'), (DATE '2026-02-28'), (DATE '2026-03-31'), (DATE '2026-04-30')) t(d)),
                      h AS (SELECT m.d, s.customer_id, s.mrr, count(*) OVER (PARTITION BY m.d, s.customer_id) n FROM m JOIN subscriptions s
                            ON s.started_on <= m.d AND (s.ended_on IS NULL OR s.ended_on > m.d))
                 SELECT CAST(date_trunc('month', d) AS DATE), n, count(DISTINCT customer_id), sum(mrr) FROM h {} GROUP BY 1, 2 ORDER BY 1, 2"""
    want = con.execute(by_hand.format("")).fetchall()
    assert [tuple(g) for g in _rows(backend, q)] == want and {w[1] for w in want} >= {1, 2}
    got = _rows(backend, {**q, "filters": {"plans_at_once": {"between": [2, None]}}})
    assert [tuple(g) for g in got] == con.execute(by_hand.format("WHERE n >= 2")).fetchall()


def test_days_split_where_the_number_changes(con, backend):
    """Read over days, a subscription's days go to the number in force on each of them."""
    got = _rows(backend, {"measures": ["subscription_days"], "by": ["plans_at_once"], "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF})
    want = con.execute("""WITH h AS (SELECT count(*) OVER (PARTITION BY d.d, s.customer_id) n
                                     FROM (SELECT CAST(range AS DATE) d FROM range(DATE '2026-02-01', DATE '2026-04-01', INTERVAL 1 DAY)) d
                                     JOIN subscriptions s ON s.started_on <= d.d AND (s.ended_on IS NULL OR s.ended_on > d.d))
                          SELECT n, count(*) FROM h GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in got] == want and len(want) >= 2


def test_a_row_held_on_any_day_counts_once_beside_one_cut_by_the_number(con, backend):
    """Subscriptions held on any day of the month, and those held together with another on some day of it: a row cut where
    the number changes is still one row (it counted once per part beside such a measure until 22 Dec 2026)."""
    q = {"measures": ["held_any", "held_any@together"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": AS_OF}
    want = con.execute("""WITH d AS (SELECT CAST(range AS DATE) d FROM range(DATE '2026-01-01', DATE '2026-05-01', INTERVAL 1 DAY)),
                               s AS (SELECT row_number() OVER () id, * FROM subscriptions),
                               h AS (SELECT d.d, s.id, count(*) OVER (PARTITION BY d.d, s.customer_id) n
                                     FROM d JOIN s ON s.started_on <= d.d AND (s.ended_on IS NULL OR s.ended_on > d.d))
                          SELECT CAST(date_trunc('month', d) AS DATE), count(DISTINCT id), count(DISTINCT id) FILTER (WHERE n >= 2) FROM h GROUP BY 1 ORDER BY 1""").fetchall()
    assert [tuple(g) for g in _rows(backend, q)] == want and all(0 < w[2] < w[1] for w in want)


def test_by_another_key_than_the_entity(con, backend):
    """The subscriptions in force in the order's customer's country on the day of the order (OULAD's `per: student`)."""
    got = _rows(backend, {"measures": ["orders"], "by": ["country_plans"], "period": ["2026-03-01", "2026-03-31"], "as_of": AS_OF})
    want = con.execute(f"""WITH s AS (SELECT c.country k, s.started_on f, s.ended_on t FROM subscriptions s JOIN customers c USING (customer_id))
                           SELECT CASE WHEN c.country IS NOT NULL THEN (SELECT count(*) FROM s WHERE s.k = c.country AND s.f <= o.order_date
                                    AND (s.t IS NULL OR s.t > o.order_date)) END v, count(*) {BASE}
                           WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-03-31' GROUP BY 1 ORDER BY 1 NULLS LAST""").fetchall()
    assert [tuple(g) for g in got] == want and len(want) > 10


def test_a_row_after_as_of_changes_nothing(con):
    sql = Engine(build(_raw())).compile({"measures": ["seen", "subscribers"], "by": ["plans_at_once", "tickets_open"], "as_of": "2026-03-10"}).sql
    before = con.execute(sql).fetchall()
    con.execute("BEGIN")
    try:
        con.execute("INSERT INTO subscriptions SELECT * REPLACE (DATE '2026-03-11' AS started_on, NULL AS ended_on) FROM subscriptions")
        con.execute("INSERT INTO tickets SELECT * REPLACE (TIMESTAMP '2026-03-11 00:00:00' AS opened_at, NULL AS closed_at) FROM tickets")
        con.execute("INSERT INTO events SELECT * REPLACE (TIMESTAMP '2026-03-11 00:00:00' AS event_time) FROM events")
        assert con.execute(sql).fetchall() == before and len(before) > 3
    finally:
        con.execute("ROLLBACK")


@pytest.mark.parametrize(("change", "error"), [
    ({"agg": "sum"}, "agg is count"),
    ({"agg": "count", "expr": "plan"}, "takes no expr"),
    ({"agg": "count", "type": "date"}, "takes no type"),
    ({"agg": "count", "fact": "orders"}, "must be a fact of intervals"),
])
def test_what_it_refuses(change, error):
    with pytest.raises(ModelError, match=error):
        build(_raw({"n": {"fact": "subscriptions", **change}}))


def test_its_values_are_numbers(con):
    with pytest.raises(QueryError, match="whole numbers from 0"):
        Engine(build(_raw()), con=con).values("tickets_open")


HELD_RAW = copy.deepcopy(RAW)
HELD_RAW["dimensions"].update(HELD)
HELD_RAW["facts"]["ticket_days"] = {"table": "tickets", "from": "CAST(opened_at AS DATE)", "to": "closed_at", "entity": "customer_id"}     # starts on days: before the day
HELD_RAW["dimensions"]["open_before_day"] = {"fact": "ticket_days", "agg": "count", "before": True}
HELD_RAW["measures"]["held_any"] = {"fact": "subscriptions", "agg": "count", "read": "touching"}     # rows cut by a number, counted once in a group
HELD_RAW["measures"]["held_mrr"] = {"fact": "subscriptions", "agg": "sum", "expr": "mrr", "read": "touching"}
HELD_RAW["modifiers"]["together"] = {"filters": {"plans_at_once": {"between": [2, None]}}}
HELD_RAW["measures"]["busy_value"] = {"fact": "orders", "agg": "sum", "expr": "amount * {plans_at_once}"}      # read in a value
HELD_RAW["measures"]["busy_orders"] = {"fact": "orders", "agg": "count", "where": "{tickets_open} >= 1"}       # ... and in a condition
HELD_MODEL = build(HELD_RAW)
HELD_REF = with_roles(HELD_MODEL)
HELD_DATA: list[Data] = []


@st.composite
def held_requests(draw):
    """A drawn request with a count in force as a key or a filter."""
    req = draw(requests())
    d = draw(st.sampled_from([*HELD, "tickets_open", "plans_at_once", "open_before_day"]))
    if draw(st.booleans()):
        req["by"] = [*req["by"][:1], d]
    else:
        req["filters"] = {**req.get("filters", {}), d: draw(st.sampled_from([[0], [1], [2, 3], {"between": [1, None]}]))}
    if draw(st.integers(0, 2)) == 0:
        req["measures"] = [*req["measures"], *[m for m in draw(st.lists(st.sampled_from(["busy_value", "busy_orders", "held_any", "held_mrr@low_wallet", "held_any@together", "held_any@b2b_or_low"]), max_size=3, unique=True)) if m not in req["measures"]]]
    return sort_kept(req)


@case({"measures": ["subscription_days", "tickets_closed", "open_tickets_before"], "by": ["month", "plans_at_once"], "as_of": "2026-04-01"})
@case({"measures": ["held_any", "held_any@low_wallet", "held_mrr@low_wallet", "held_any@b2b_or_low"], "by": ["month"], "as_of": "2026-04-01"})
@case({"measures": ["held_any", "held_mrr", "held_any@b2b_or_low"], "by": ["wallet_then", "segment"], "as_of": "2026-04-20"})
@case({"measures": ["held_any@low_wallet", "held_any@together"], "by": ["stage_month"], "as_of": "2026-04-20"})
@case({"measures": ["tickets_opened", "tickets_closed", "events_n", "open_tickets"], "by": ["open_before_day", "open_before"], "as_of": "2026-04-20"})
@case({"measures": ["busy_value", "busy_orders", "mrr"], "by": ["country_plans"], "as_of": "2026-02-10"})
@sharded(held_requests)
def test_counts_in_force_agree_with_reference(dirty, dirty_backend, data, req):
    held = held_data(HELD_DATA, HELD_REF, dirty)
    held.bound()
    compare(dirty, dirty_backend, held, req, (HELD_MODEL, HELD_REF))
