"""A dimension over dimensions (`{expr: "CASE WHEN {spent} >= 500 ..."}` without `table`, docs/design/dimension-over-dimensions.md):
its value on a row is its expression over the values the dimensions it reads have there. Every engine test compares
with SQL written by hand against the raw tables of the shop: an order's campaign and the campaign that brought its
customer differ (each order has its own), so `same_channel` is not the channel; some customers have no country."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL, known, said

from maratus import Engine, ModelError, QueryError, build

AS_OF = "2026-04-30"
OVER = {
    "same_channel": {"expr": "CASE WHEN {channel} = {acq_channel} THEN 'same' WHEN {channel} IS NULL OR {acq_channel} IS NULL THEN 'unknown' "
                             "ELSE 'other' END", "description": "the order's channel is the one that brought the customer"},
    "customer_spent": {"measure": "revenue"},
    "spender": {"expr": "CASE WHEN {customer_spent} >= 500 THEN 'big' WHEN {customer_spent} > 0 THEN 'small' ELSE 'none' END"},
    "spender_country": {"expr": "{spender} || '/' || coalesce({country}, '?')"},
    "last_order": {"measure": "last_order_on"},
    "recency": {"expr": "CASE WHEN {last_order} > {as_of} - 30 THEN 'recent' WHEN {last_order} IS NOT NULL THEN 'lapsed' END"},
    "segment_up": {"expr": "upper({segment})"},
}


def _raw() -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["measures"]["last_order_on"] = {"fact": "orders", "agg": "max", "expr": "order_date"}
    raw["dimensions"].update(OVER)
    raw["modifiers"]["big_spenders"] = {"filters": {"spender": ["big"]}}
    return raw


@pytest.fixture(scope="module")
def over(con, backend):
    """(engine on the backend, a check against SQL by hand) for the shop with the dimensions above."""
    engine = Engine(build(_raw()), dialect=backend.name)

    def check(query: dict, reference: str, notes: int = 0) -> list[tuple]:
        compiled = engine.compile(query)
        got, want = backend.query(compiled.sql), known(con, query.get("as_of")).execute(reference).fetchall()
        assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
        for g, w in zip(got, want):
            assert len(g) == len(w) and all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, float) and isinstance(b, float) else a == b
                                            for a, b in zip(g, w)), (g, w)
        assert len(said(compiled.notes, backend)) == notes, compiled.notes
        return got
    return engine, check


SPENT = (f"(SELECT cu.customer_id, CASE WHEN s >= 500 THEN 'big' WHEN s > 0 THEN 'small' ELSE 'none' END AS spender, cu.country "
         f"FROM customers cu LEFT JOIN (SELECT customer_id, coalesce(sum(amount), 0) s FROM orders WHERE order_date <= DATE '{AS_OF}' "
         f"GROUP BY 1) o USING (customer_id))")


def test_the_data_tells_the_channel_from_the_same_channel(con):
    """An order's channel and its customer's first channel differ on some orders and agree on others."""
    n = con.execute("SELECT count(DISTINCT c.channel = a.channel) FROM orders o JOIN campaigns c USING (campaign_id) "
                    "JOIN customers cu USING (customer_id) JOIN campaigns a ON a.campaign_id = cu.acq_campaign_id").fetchone()
    assert n == (2,)


def test_a_dimension_over_two_dimensions_of_tables(over):
    """A marketplace's seller in the customer's state: the order's channel against the channel that brought the customer, on
    each order, through two routes of joins."""
    _, check = over
    check({"measures": ["orders", "revenue"], "by": ["same_channel"], "as_of": AS_OF},
          "SELECT CASE WHEN c.channel = a.channel THEN 'same' WHEN c.channel IS NULL OR a.channel IS NULL THEN 'unknown' ELSE 'other' END k, "
          "count(*), sum(o.amount) FROM orders o LEFT JOIN campaigns c USING (campaign_id) LEFT JOIN customers cu USING (customer_id) "
          "LEFT JOIN campaigns a ON a.campaign_id = cu.acq_campaign_id GROUP BY 1 ORDER BY 1")


def test_a_dimension_over_a_dimension_from_a_measure(over):
    """Online Retail's RFM segment: the customer's spending up to as_of, in three words, on the orders and on the
    customers (a customer without orders by as_of spent 0: 'none')."""
    _, check = over
    check({"measures": ["new_customers", "orders"], "by": ["spender"], "as_of": AS_OF},
          f"WITH s AS {SPENT}, a AS (SELECT spender, count(*) n FROM customers JOIN s USING (customer_id) GROUP BY 1), "
          f"b AS (SELECT spender, count(*) n FROM orders LEFT JOIN s USING (customer_id) GROUP BY 1) "
          "SELECT coalesce(a.spender, b.spender), coalesce(a.n, 0), coalesce(b.n, 0) FROM a FULL JOIN b USING (spender) ORDER BY 1")


def test_a_dimension_over_a_dimension_over_dimensions(over):
    """Nested: the spender and the customer's country, one key."""
    _, check = over
    check({"measures": ["revenue"], "by": ["spender_country"], "as_of": AS_OF},
          f"WITH s AS {SPENT} SELECT spender || '/' || coalesce(country, '?') k, sum(amount) FROM orders LEFT JOIN s USING (customer_id) "
          "GROUP BY 1 ORDER BY 1")


@pytest.mark.parametrize("as_of", ["2026-02-28", AS_OF])
def test_as_of_is_the_requests_day(over, as_of):
    """{as_of} in a dimension over dimensions is the request's as_of: the same customers are recent or lapsed as of
    another day, and a customer's last order is counted up to that day (a customer whose first order came later is no
    new customer yet: no row dated after as_of is read)."""
    _, check = over
    got = check({"measures": ["new_customers"], "by": ["recency"], "as_of": as_of},
                f"WITH l AS (SELECT customer_id, max(order_date) d FROM orders WHERE order_date <= DATE '{as_of}' GROUP BY 1) "
                f"SELECT CASE WHEN l.d > DATE '{as_of}' - 30 THEN 'recent' WHEN l.d IS NOT NULL THEN 'lapsed' END k, count(*) "
                f"FROM customers LEFT JOIN l USING (customer_id) WHERE first_order_date <= DATE '{as_of}' GROUP BY 1 ORDER BY 1 NULLS LAST")
    assert [r[0] for r in got] == ["lapsed", "recent"]


def test_a_filter_an_and_and_a_modifier_on_it(over):
    """A filter, `and` and a modifier's filters read it as any dimension."""
    _, check = over
    want = f"WITH s AS {SPENT} SELECT count(*) FROM orders JOIN s USING (customer_id) WHERE spender = 'big'"
    check({"measures": ["orders"], "filters": {"spender": ["big"]}, "as_of": AS_OF}, want)
    check({"measures": ["orders"], "filters": {"or": [{"spender": ["big"]}]}, "as_of": AS_OF}, want)
    check({"measures": ["orders@big_spenders"], "as_of": AS_OF}, want)


def test_a_fact_without_a_link_to_what_it_reads(over):
    """Ad spend has no customer, so no spending of one; a customer's segments are several (a bridge): both are empty,
    with a note, next to what has a value."""
    engine, _ = over
    assert [n.code for n in engine.compile({"measures": ["orders", "spend"], "by": ["spender"], "as_of": AS_OF}).notes] == ["NO_LINK"]
    assert [n.code for n in engine.compile({"measures": ["orders"], "by": ["segment_up"], "as_of": AS_OF}).notes] == ["NO_LINK", "NO_ROWS"]


def test_its_values_are_refused_with_what_it_reads(over):
    engine, _ = over
    with pytest.raises(QueryError, match="computed from customer_spent"):
        engine.values("spender")


@pytest.mark.parametrize(("change", "words"), [
    (lambda r: r["dimensions"].update(a={"expr": "{b} || 'x'"}, b={"expr": "{a} || 'y'"}), r"reads itself through a -> b -> a"),
    (lambda r: r["dimensions"].update(a={"expr": "coalesce({a}, 'x')"}), r"reads itself through a -> a"),
    (lambda r: r["dimensions"].update(a={"expr": "{nothing} || 'x'"}), "reads {nothing}, which is no dimension"),
    (lambda r: r["dimensions"].update(a={"expr": "{plan_then} || 'x'"}), "a dimension of a state"),
    (lambda r: r["dimensions"].update(a={"expr": "{country} || status"}), "reads the column status"),
    (lambda r: r["dimensions"].update(a={"table": "orders", "expr": "{country} || status"}), "without `table`, a dimension over dimensions"),
    (lambda r: r["dimensions"].update(a={"measure": "orders", "per": "spender"}), "per: spender is not a dimension of a table"),
    (lambda r: r["modifiers"].update(t={"trim": {"measure": "revenue", "drop_above": 0.9, "per": "spender"}}), "spender is a dimension over dimensions"),
    (lambda r: r["funnels"].update(f={**r["funnels"]["purchase"], "per": "spender"}), "per must be entity or a dimension of a table"),
    (lambda r: r.update(rollups={"r": {"measures": ["revenue"], "dimensions": ["same_channel"]}}), "same_channel is a dimension over dimensions"),
    (lambda r: r.update(rollups={"r": {"measures": ["big_revenue"], "dimensions": ["country"]}})
     or r["measures"].update(big_revenue={"fact": "orders", "agg": "sum", "expr": "amount", "where": "{spender} = 'big'"}),
     "reads {spender}, a dimension over dimensions that changes with as_of"),
])
def test_a_wrong_dimension_over_dimensions_is_refused_at_load(change, words):
    raw = _raw()
    change(raw)
    with pytest.raises(ModelError, match=words):
        build(raw)


def test_a_role_path_through_it_is_refused(over):
    engine, _ = over
    with pytest.raises(QueryError, match="a dimension over dimensions, not a column"):
        engine.compile({"measures": ["orders"], "by": ["acq_campaigns__same_channel"], "as_of": AS_OF})
