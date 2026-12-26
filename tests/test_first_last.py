"""The first and the last value per entity as a dimension (`take: first | last`, docs/design/first-last-value.md): the
value of a column on the customer's earliest (latest) row of a fact up to as_of, read on every fact of the customer.
Every engine test compares with SQL written by hand against the raw tables of the shop: a customer's orders of one day
come from different campaigns (a tie the rule must break), January's orders have no tip (empty values skipped)."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known

from maratus import Engine, ModelError, build

AS_OF = "2026-04-30"
TAKEN = {
    "first_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first"},
    "last_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "last"},
    "last_status": {"fact": "orders", "expr": "status", "take": "last", "ties": ["amount desc", "order_id"]},
    "first_tip": {"fact": "orders", "expr": "tip", "take": "first", "ties": "order_id"},
    "first_plan": {"fact": "subscriptions", "expr": "plan", "take": "first"},
    "last_event": {"fact": "events", "expr": "event_type", "take": "last"},
    # the rows a condition keeps (22 Dec 2026): of the fact, of a joined dimension, of the fact's own table and `{as_of}`
    "first_completed_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first", "where": "{status} = 'completed'"},
    "first_de_completed_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first",
                                    "where": "{status} = 'completed' AND {country} = 'DE'"},
    # a column that the joined customers have too
    "first_late_de_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first",
                              "where": "customer_id > 40 AND campaign_id <> 1 AND {country} = 'DE'"},
    "first_refunded_channel": {"fact": "orders", "table": "campaigns", "expr": "channel", "take": "first", "where": "{status} = 'refunded'"},
    "first_paid_agency": {"fact": "orders", "table": "agencies", "expr": "agency", "take": "first", "where": "{channel} = 'paid'"},
    "first_pro_plan": {"fact": "subscriptions", "expr": "plan", "take": "first", "where": "plan = 'pro'"},
    "first_recent_tip": {"fact": "orders", "expr": "tip", "take": "first", "ties": "order_id", "where": "order_date >= {as_of} - 30"},
}


def _raw() -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["dimensions"].update(TAKEN)
    return raw


@pytest.fixture(scope="module")
def taken(con, backend):
    """(engine on the backend, a check against SQL by hand) for the shop with the dimensions above."""
    engine = Engine(build(_raw()), dialect=backend.name)

    def check(query: dict, reference: str, notes: int = 0) -> list[tuple]:
        compiled = engine.compile(query)
        got, want = backend.query(compiled.sql), known(con, query.get("as_of")).execute(reference).fetchall()
        assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
        for g, w in zip(got, want):
            assert len(g) == len(w) and all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) and isinstance(b, float) else a == b
                                            for a, b in zip(g, w)), (g, w)
        assert len(compiled.notes) == notes, compiled.notes
        return got
    return engine, check


def _first(col: str, order: str, where: str = "TRUE", rows: str = "orders o JOIN campaigns c USING (campaign_id)", as_of: str = AS_OF) -> str:
    """SQL: customer_id -> the value of `col` on the first row of `rows` in `order` (a row with an empty value skipped)."""
    return (f"(SELECT customer_id, v FROM (SELECT o.customer_id, {col} v, row_number() OVER (PARTITION BY o.customer_id ORDER BY {order}) n "
            f"FROM {rows} WHERE {col} IS NOT NULL AND o.customer_id IS NOT NULL AND {where} AND CAST(o.{_date(rows)} AS DATE) <= DATE '{as_of}') "
            f"WHERE n = 1)")


def _date(rows: str) -> str:
    return "started_on" if "subscriptions" in rows else "event_time" if "events" in rows else "order_date"


def test_the_data_has_ties_and_empty_values(con):
    """Customers with orders from two channels on their first day (the smallest channel wins), and with no tip on their
    first order (the first tip is a later one)."""
    tied, untipped = con.execute(
        """WITH d AS (SELECT o.customer_id, min(o.order_date) d FROM orders o GROUP BY 1)
           SELECT (SELECT count(*) FROM (SELECT o.customer_id FROM orders o JOIN d ON d.customer_id = o.customer_id AND o.order_date = d.d
                                         JOIN campaigns c USING (campaign_id) GROUP BY 1 HAVING count(DISTINCT c.channel) > 1)),
                  (SELECT count(*) FROM orders o JOIN d ON d.customer_id = o.customer_id AND o.order_date = d.d WHERE o.tip IS NULL)""").fetchone()
    assert tied > 5 and untipped > 50


def test_orders_and_customers_by_the_first_channel(taken):
    """The channel of the customer's first order (on a tie of one day, the smallest), on every fact of the customer:
    orders, revenue, the customers themselves (dated by their first order) and a life window."""
    _, check = taken
    first = _first("c.channel", "o.order_date, c.channel")
    check({"measures": ["orders", "revenue", "new_customers", "revenue@D7"], "by": ["first_channel"], "as_of": AS_OF},
          f"""WITH f AS {first},
                  r AS (SELECT f.v, count(*) n, sum(o.amount) s FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1),
                  c AS (SELECT f.v, count(*) n FROM customers c LEFT JOIN f USING (customer_id) GROUP BY 1),
                  w AS (SELECT f.v, sum(o.amount) s FROM orders o JOIN customers c USING (customer_id) LEFT JOIN f USING (customer_id)
                        WHERE c.first_order_date <= DATE '{AS_OF}' - 6 AND o.order_date BETWEEN c.first_order_date AND c.first_order_date + 6 GROUP BY 1)
              SELECT r.v, r.n, r.s, coalesce(c.n, 0), coalesce(w.s, 0) FROM r LEFT JOIN c USING (v) LEFT JOIN w USING (v) ORDER BY 1 NULLS LAST""",
          notes=1)       # YOUNG_COHORTS: revenue@D7


def test_the_last_value_breaks_a_tie_by_the_models_rule(taken):
    """The status of the latest order; of two orders on that day, the larger one (`ties: [amount desc, order_id]`), not
    the smallest status."""
    _, check = taken
    last = _first("o.status", "o.order_date DESC, o.amount DESC, o.order_id", rows="orders o")
    check({"measures": ["orders", "buyers"], "by": ["last_status"], "as_of": AS_OF},
          f"""WITH f AS {last}
              SELECT f.v, count(*), count(DISTINCT o.customer_id) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_as_of_cuts_the_rows_read(taken, con):
    """As of 15 February the last channel is the one of the last order by then, and a customer whose first order came
    later has no order to count: nothing after as_of is read, so no order is without a first channel."""
    _, check = taken
    day = "2026-02-15"
    first, last = _first("c.channel", "o.order_date, c.channel", as_of=day), _first("c.channel", "o.order_date DESC, c.channel DESC", as_of=day)
    got = check({"measures": ["orders"], "by": ["first_channel", "last_channel"], "as_of": day},
                f"""WITH f AS {first}, l AS {last}
                    SELECT f.v, l.v, count(*) FROM orders o LEFT JOIN f USING (customer_id) LEFT JOIN l USING (customer_id)
                    GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2 NULLS LAST""")
    assert all(r[0] is not None for r in got) and any(r[0] != r[1] for r in got)
    assert sum(r[2] for r in got) == con.execute(f"SELECT count(*) FROM orders WHERE order_date <= DATE '{day}'").fetchone()[0]


def test_an_empty_value_is_skipped(taken):
    """January's orders have no tip: the first tip is the tip of the first order that has one (DAX's first non-blank
    value), not empty because the very first order had none."""
    _, check = taken
    first = _first("o.tip", "o.order_date, o.order_id, o.tip", rows="orders o")
    got = check({"measures": ["new_customers"], "by": ["first_tip"], "as_of": AS_OF, "fill": False},
                f"""WITH f AS {first}
                    SELECT f.v, count(*) FROM customers c LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert len(got) > 3


def test_of_a_fact_of_intervals_and_of_a_time(taken):
    """The plan of the first subscription (by its start) and the type of the customer's last event (by its time): next
    to the plan in force at each row's time (a state), which differs across a customer's rows."""
    _, check = taken
    plan = _first("o.plan", "o.started_on, o.plan", rows="subscriptions o")
    event = _first("o.event_type", "o.event_time DESC, o.event_type DESC", rows="events o")
    check({"measures": ["orders"], "by": ["first_plan", "last_event"], "as_of": AS_OF},
          f"""WITH p AS {plan}, e AS {event}
              SELECT p.v, e.v, count(*) FROM orders o LEFT JOIN p USING (customer_id) LEFT JOIN e USING (customer_id)
              GROUP BY 1, 2 ORDER BY 1 NULLS LAST, 2 NULLS LAST""")


def test_a_filter_and_a_condition_on_the_first_value(taken):
    """Orders by month of the customers who came through a paid campaign: as a filter and under `and`, the same rows."""
    _, check = taken
    first = _first("c.channel", "o.order_date, c.channel")
    want = f"""WITH f AS {first}
               SELECT CAST(date_trunc('month', o.order_date) AS DATE), count(*) FROM orders o JOIN f USING (customer_id)
               WHERE f.v = 'paid' AND o.order_date BETWEEN DATE '2026-01-01' AND DATE '2026-04-30' GROUP BY 1 ORDER BY 1"""
    base = {"measures": ["orders"], "by": ["month"], "as_of": AS_OF, "period": ["2026-01-01", "2026-04-30"]}
    check({**base, "filters": {"first_channel": ["paid"]}}, want)
    check({**base, "filters": {"or": [{"first_channel": ["paid"]}]}}, want)


def test_a_fact_without_the_entity_has_no_link(taken):
    """Ad spend has no customer: by the first channel it is empty, with a note, next to the orders."""
    engine, _ = taken
    compiled = engine.compile({"measures": ["orders", "spend"], "by": ["first_channel"], "as_of": AS_OF})
    assert [n.code for n in compiled.notes] == ["NO_LINK"]


def test_a_where_picks_the_first_row_that_meets_it(taken, con):
    """The channel of the first completed order (not of the first order when it was refunded), on the orders; and the
    channel of the first completed order of a DE customer, a condition on a joined customer. The data tells the right
    rule from ignoring the condition (some customers' earliest completed order is another channel)."""
    _, check = taken
    completed = _first("c.channel", "o.order_date, c.channel", where="o.status = 'completed'")
    check({"measures": ["orders", "revenue"], "by": ["first_completed_channel"], "as_of": AS_OF},
          f"""WITH f AS {completed}
              SELECT f.v, count(*), sum(o.amount) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    de = _first("c.channel", "o.order_date, c.channel", where="o.status = 'completed' AND cu.country = 'DE'",
                rows="orders o JOIN campaigns c USING (campaign_id) JOIN customers cu USING (customer_id)")
    check({"measures": ["orders", "revenue"], "by": ["first_de_completed_channel"], "as_of": AS_OF},
          f"""WITH f AS {de}
              SELECT f.v, count(*), sum(o.amount) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    plain = _first("c.channel", "o.order_date, c.channel")
    changed = con.execute(f"""WITH a AS {plain}, b AS {completed}
                             SELECT count(*) FROM a JOIN b USING (customer_id) WHERE a.v <> b.v""").fetchone()[0]
    assert changed > 0


def test_a_where_names_a_column_that_a_joined_table_has_too(taken):
    """`customer_id` and `campaign_id` in the condition are the order's own, not the joined customer's or campaign's."""
    _, check = taken
    late = _first("c.channel", "o.order_date, c.channel", where="o.customer_id > 40 AND o.campaign_id <> 1 AND cu.country = 'DE'",
                  rows="orders o JOIN campaigns c ON c.campaign_id = o.campaign_id JOIN customers cu ON cu.customer_id = o.customer_id")
    check({"measures": ["orders"], "by": ["first_late_de_channel"], "as_of": AS_OF},
          f"""WITH f AS {late}
              SELECT f.v, count(*) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_an_entity_with_no_row_meeting_the_condition_has_no_value(taken, con):
    """The channel of the first refunded order: a customer with no refunded order has no value (the empty group), as
    with a NULL column; the rows of every fact of the entity stay counted."""
    _, check = taken
    refunded = _first("c.channel", "o.order_date, c.channel", where="o.status = 'refunded'")
    check({"measures": ["new_customers"], "by": ["first_refunded_channel"], "as_of": AS_OF, "fill": False},
          f"""WITH f AS {refunded}
              SELECT f.v, count(*) FROM customers c LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    got = check({"measures": ["orders"], "by": ["first_refunded_channel"], "as_of": AS_OF, "fill": False},
                f"""WITH f AS {refunded}
                    SELECT f.v, count(*) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    assert any(r[0] is None for r in got)
    assert sum(r[1] for r in got) == con.execute(f"SELECT count(*) FROM orders WHERE order_date <= DATE '{AS_OF}'").fetchone()[0]


def test_a_where_on_another_joined_table_and_a_fact_of_intervals(taken):
    """The first agency of a paid order (the condition reads the campaign the order joins on its way to the agency);
    the first plan read `pro` (a condition on a fact of intervals' own column)."""
    _, check = taken
    agency = _first("a.agency", "o.order_date, a.agency", where="c.channel = 'paid'",
                    rows="orders o JOIN campaigns c USING (campaign_id) JOIN agencies a ON a.agency_id = c.agency_id")
    check({"measures": ["orders"], "by": ["first_paid_agency"], "as_of": AS_OF},
          f"""WITH f AS {agency}
              SELECT f.v, count(*) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")
    pro = _first("o.plan", "o.started_on, o.plan", rows="subscriptions o", where="o.plan = 'pro'")
    check({"measures": ["orders"], "by": ["first_pro_plan"], "as_of": AS_OF},
          f"""WITH f AS {pro}
              SELECT f.v, count(*) FROM orders o LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


def test_a_where_reads_the_requests_as_of(taken):
    """The first tip among the customer's orders of the last 30 days before as_of: a condition with `{as_of}` cuts the
    rows considered before the first non-empty value is picked."""
    _, check = taken
    recent = _first("o.tip", "o.order_date, o.order_id, o.tip", rows="orders o", where=f"o.order_date >= DATE '{AS_OF}' - 30")
    check({"measures": ["new_customers"], "by": ["first_recent_tip"], "as_of": AS_OF, "fill": False},
          f"""WITH f AS {recent}
              SELECT f.v, count(*) FROM customers c LEFT JOIN f USING (customer_id) GROUP BY 1 ORDER BY 1 NULLS LAST""")


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_a_where_compiles_on_every_dialect(dialect):
    """The condition over the fact and its joined dimensions (and `{as_of}`) is built as a tree for every database."""
    compiled = Engine(build(_raw()), dialect=dialect).compile(
        {"measures": ["orders"], "by": ["first_completed_channel", "first_de_completed_channel", "first_late_de_channel", "first_refunded_channel", "first_paid_agency",
                                       "first_pro_plan", "first_recent_tip"], "as_of": AS_OF})
    assert compiled.sql


@pytest.mark.parametrize(("spec", "words"), [
    ({"fact": "orders", "expr": "status", "take": "earliest"}, "take is first"),
    ({"fact": "spend", "expr": "cost", "take": "first"}, "a fact with the entity"),
    ({"fact": "events", "table": "categories", "expr": "category", "take": "first"}, "through the bridge product_categories"),
    ({"fact": "orders", "table": "plans", "expr": "tier", "take": "first"}, "does not reach plans"),
    ({"fact": "orders", "expr": "status", "take": "last", "ties": "customers.country"}, "ties: reads customers"),
    ({"fact": "orders", "expr": "{country}", "take": "last"}, "reads columns of orders only"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "status = = 1"}, "not valid SQL"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "{nope} = 1"}, "unknown dimension nope"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "campaigns.channel = 'paid'"}, "reads campaigns"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "{orders_d7} > 1"}, "not a dimension of a table"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "{first_channel} = 'paid'"}, "not a dimension of a table"),
    ({"fact": "orders", "expr": "status", "take": "first", "where": "{product_name} = 'x'"}, "has no link to it"),
    ({"fact": "events", "table": "products", "expr": "product_name", "take": "first", "where": "{category} = 'toys'"},
     "through the bridge product_categories"),
])
def test_a_wrong_first_value_is_refused_at_load(spec, words):
    raw = _raw()
    raw["dimensions"]["bad"] = spec
    with pytest.raises(ModelError, match=words):
        build(raw)


def test_a_funnel_per_a_first_value_is_refused():
    """A funnel's steps are counted per the entity or a dimension of a table: a value per entity that changes with
    as_of is neither."""
    raw = _raw()
    raw["funnels"]["by_first"] = {**raw["funnels"]["purchase"], "per": "first_channel"}
    with pytest.raises(ModelError, match="per must be entity or a dimension of a table"):
        build(raw)



def test_the_values_of_a_first_value_are_those_of_its_column(con):
    """`values` (for an assistant writing a filter) lists the values the column has on its table, as for a state."""
    engine = Engine(build(_raw()))
    got = engine.values("first_channel", con=con)
    want = con.execute("SELECT channel, count(*) FROM campaigns WHERE channel IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 50").fetchall()
    assert got == [(v, int(n)) for v, n in want] and got


def test_a_trim_per_a_first_value_is_refused():
    """A trim per a dimension ranks the values of a dimension of a table; a first value is one per entity."""
    raw = _raw()
    raw["modifiers"]["top_first"] = {"trim": {"measure": "revenue", "drop_above": 0.9, "per": "first_channel"}}
    with pytest.raises(ModelError, match="trim.per: first_channel is a first or last value"):
        build(raw)
