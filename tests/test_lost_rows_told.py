"""Rows an answer leaves out with no row to show it get a note, and no number changes (31 Dec 2026): the cohorts after the last row of a life window, the rows whose
key finds no row of the table a filter reads, and the rows `period` cuts beside a filter on another date for the same days. And the order of the notes.

Three customers and a campaign that is not there. As of 20 April D30 is lived by those who came by 22 March: January's and March's row, March's in part (customer 2 of the
10th, not 3 of the 25th), and customer 4 of 2 April in no row."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine

MODEL = {
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"},
    "tables": {"campaigns": {"key": "campaign_id"}, "tickets": {"key": "ticket_id"}},
    "facts": {"orders": {"date": "day", "entity": "customer_id", "joins": {"campaigns": "campaign_id"}}, "customers": {"date": "first_order", "entity": "customer_id"},
              "changes": {"date": "changed", "joins": {"tickets": "ticket_id"}}, "tickets": {"date": "opened"}},
    "dimensions": {"channel": {"table": "campaigns"}, "known_channel": {"table": "campaigns", "expr": "coalesce(channel, 'none')"},
                   "opened": {"table": "tickets", "type": "date"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "new_customers": {"fact": "customers", "agg": "count"},
                 "held": {"fact": "changes", "agg": "count_distinct", "expr": "ticket_id", "where": "state = 'hold'"}, "tickets": {"fact": "tickets", "agg": "count"}},
}


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE customers (customer_id INT, first_order DATE);
        CREATE TABLE campaigns (campaign_id INT, channel VARCHAR);
        CREATE TABLE orders (customer_id INT, day DATE, amount INT, campaign_id INT);
        CREATE TABLE tickets (ticket_id INT, opened DATE);
        CREATE TABLE changes (ticket_id INT, changed DATE, state VARCHAR);
        INSERT INTO customers VALUES (1, '2026-01-05'), (2, '2026-03-10'), (3, '2026-03-25'), (4, '2026-04-02');
        INSERT INTO campaigns VALUES (1, 'paid'), (2, 'mail');
        INSERT INTO orders VALUES (1, '2026-01-05', 100, 1), (2, '2026-03-10', 20, 2), (3, '2026-03-25', 7, 9), (4, '2026-04-02', 3, NULL);
        INSERT INTO tickets VALUES (1, '2026-03-02'), (2, '2026-03-30'), (3, '2026-04-01');
        INSERT INTO changes VALUES (1, '2026-03-03', 'hold'), (2, '2026-04-02', 'hold'), (3, '2026-04-03', 'hold')""")
    yield con
    con.close()


@pytest.fixture(scope="module")
def engine(con):
    return Engine.from_dict(MODEL, con=con)


def said(result, code: str) -> list[str]:
    return [str(n) for n in result.notes if n.code == code]


# --- the cohorts after the last row

def test_the_cohort_after_the_last_row_is_told(engine):
    r = engine.run("revenue@D30", by="cohort_month", as_of="2026-04-20")
    assert [int(row[1]) for row in r.rows] == [100, 20]
    assert len(said(r, "PARTLY_LIVED")) == 1
    assert said(r, "YOUNG_COHORTS") == [("revenue@D30: customers whose first_order is after 2026-03-31 have no row: they have not lived D30 by as_of (2026-04-20), so there is no "
                                        "value for them yet")]


def test_not_where_nobody_came_after_it_nor_where_its_row_is_there(engine):
    """As of 20 April and cohorts to 31 March nobody later is asked for; beside new_customers April has a row, empty, and AFTER_AS_OF says why."""
    assert not said(engine.run("revenue@D30", by="cohort_month", as_of="2026-04-20", cohort=["2026-01-01", "2026-03-31"]), "YOUNG_COHORTS")
    beside = engine.run(["revenue@D30", "new_customers"], by="cohort_month", as_of="2026-04-20")
    assert len(beside.rows) == 3 and beside.rows[-1][1] is None
    assert not said(beside, "YOUNG_COHORTS") and said(beside, "AFTER_AS_OF")
    # as of 10 May the last day old enough is 11 April: April's row is there in part and nobody came in May
    assert not said(engine.run("revenue@D30", by="cohort_month", as_of="2026-05-10"), "YOUNG_COHORTS")


# --- the rows a filter through a join leaves out

def test_a_filter_through_a_join_tells_the_rows_without_a_row_there(engine):
    """Order 3 has campaign 9, which campaigns does not hold: paid and mail add up to 120 of 130. Order 4 has no campaign, which is no broken key."""
    paid, mail, whole = (engine.run("revenue", as_of="2026-04-20", **k) for k in ({"filters": {"channel": "paid"}}, {"filters": {"channel": ["mail"]}}, {}))
    assert [int(r.rows[0][0]) for r in (paid, mail, whole)] == [100, 20, 130]
    want = [("orders: 1 row of all its history has a campaign_id that finds no row of campaigns (by the data profile): it has no channel, so the filter on channel leaves it "
            "out whatever value it asks for")]
    assert said(paid, "ORPHANS_IN_DATA") == want == said(mail, "ORPHANS_IN_DATA")
    assert not said(whole, "ORPHANS_IN_DATA")


@pytest.mark.parametrize(("filters", "value"), [({"channel": {"not": ["paid"]}}, 30), ({"channel": {"empty": True}}, 10)])
def test_not_where_the_filter_keeps_them(engine, filters, value):
    r = engine.run("revenue", as_of="2026-04-20", filters=filters)
    assert int(r.rows[0][0]) == value and not said(r, "ORPHANS_IN_DATA")


def test_so_does_a_filter_on_a_dimension_that_names_the_empty(engine):
    """coalesce(channel, 'none') is empty for a campaign that is not there (SEMANTICS section 2), so `none` does not find order 3 either."""
    r = engine.run("revenue", as_of="2026-04-20", filters={"known_channel": "none"})
    assert int(r.rows[0][0]) == 0 and len(said(r, "ORPHANS_IN_DATA")) == 1


def test_not_of_a_measure_that_ignores_the_filter_nor_of_an_accepted_table(con, engine):
    assert not said(engine.run("revenue@ignore(channel)", as_of="2026-04-20", filters={"channel": "paid"}), "ORPHANS_IN_DATA")
    accepted = Engine.from_dict({**MODEL, "tables": {**MODEL["tables"], "campaigns": {"key": "campaign_id", "orphans": "accept"}}}, con=con)
    assert not said(accepted.run("revenue", as_of="2026-04-20", filters={"channel": "paid"}), "ORPHANS_IN_DATA")


# --- the same days by two dates

MARCH = ["2026-03-01", "2026-03-31"]


def test_period_beside_a_filter_on_another_date_for_the_same_days_is_told(engine):
    """Tickets 1 and 2 were opened in March and both were on hold once, ticket 2 in April: 2 of them, and 1 with `period`."""
    opened = {"opened": {"between": MARCH}}
    both, alone = engine.run("held", filters=opened, period=MARCH, as_of="2026-04-20"), engine.run("held", filters=opened, as_of="2026-04-20")
    assert (both.rows[0][0], alone.rows[0][0]) == (1, 2)
    assert said(both, "PERIOD_CUTS_TOO") == [("held: `period` keeps the rows of changes dated 2026-03-01 to 2026-03-31 by their own date (changed), beside the filter on opened, which "
                                             "asks for the same days: what happened after 2026-03-31 to those the filter keeps is not counted; leave `period` out to count it up "
                                             "to as_of (2026-04-20)")]
    assert not said(alone, "PERIOD_CUTS_TOO")


@pytest.mark.parametrize("keys", [
    {"measures": "held", "period": ["2026-04-01", "2026-04-19"]},             # other days: a question of its own
    {"measures": "tickets", "period": MARCH},                                    # the fact's own date: the same condition twice
    {"measures": "held", "period": MARCH, "as_of": "2026-03-31"},              # nothing is known after the period
    {"measures": "held@ignore(period)", "period": MARCH},
])
def test_not_where_period_cuts_nothing_more(engine, keys):
    keys = {"as_of": "2026-04-20", **keys}
    assert not said(engine.run(keys.pop("measures"), filters={"opened": {"between": MARCH}}, **keys), "PERIOD_CUTS_TOO")


# --- the order

def test_what_matters_most_comes_first(engine):
    """What is not final before why a row is empty: the note of the empty row was the first of the two."""
    r = engine.run(["revenue@D30", "new_customers"], by="cohort_month", as_of="2026-04-20")
    codes = [n.code for n in r.notes]
    assert codes.index("PARTLY_LIVED") < codes.index("AFTER_AS_OF")
