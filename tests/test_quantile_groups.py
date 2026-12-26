"""Groups by quantiles of a measure (`bins: {quantiles: 4}`, docs/design/quantile-groups.md): counted by hand on seven customers, and the
same on the shop against SQL written by hand."""
from __future__ import annotations

import duckdb
import jsonschema
import pytest

from maratus import Engine, ModelError, QueryError, build
from maratus.catalog import request_schema

# spent: ann 10, bob 10 and cid 10 (equal), dan 30, eve 40, fay 100; gus has no order. bob and fay came twice.
SHOP = """
CREATE TABLE customers (id VARCHAR, country VARCHAR, joined DATE);
INSERT INTO customers VALUES ('ann', 'DE', '2025-01-01'), ('bob', 'DE', '2025-01-01'), ('cid', 'FR', '2025-01-01'), ('dan', 'DE', '2025-01-01'),
    ('eve', 'FR', '2025-01-01'), ('fay', 'DE', '2025-01-01'), ('gus', 'DE', '2025-01-01');
CREATE TABLE orders (customer VARCHAR, day DATE, amount INTEGER, shop VARCHAR);
INSERT INTO orders VALUES ('ann', '2026-01-05', 10, 'x'), ('bob', '2026-01-06', 4, 'x'), ('bob', '2026-02-06', 6, 'y'), ('cid', '2026-01-07', 10, 'x'),
    ('dan', '2026-01-08', 30, 'y'), ('eve', '2026-02-09', 40, 'z'), ('fay', '2026-01-10', 60, 'z'), ('fay', '2026-02-11', 40, 'w');
"""
MODEL = {
    "name": "shop",
    "tables": {"customers": {"key": "id"}},
    "entity": {"table": "customers", "key": "id", "anchor": "joined"},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer"}, "customers": {"table": "customers", "date": "joined", "entity": "id"}},
    "dimensions": {"country": {"table": "customers"}, "shop": {"table": "orders"}, "spent_quarter": {"measure": "revenue", "bins": {"quantiles": 4}},
                   "shop_half": {"measure": "revenue", "per": "shop", "bins": {"quantiles": 2}}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"},
                 "customers": {"fact": "customers", "agg": "count"}, "aov": {"expr": "revenue / orders"}},
    "modifiers": {"no_top": {"trim": {"measure": "revenue", "drop_above": 0.8}}},
}


@pytest.fixture(scope="module")
def shop():
    con = duckdb.connect()
    con.execute(SHOP)
    engine = Engine(build(MODEL), con=con)
    return lambda request: engine.run({"as_of": "2026-03-01", **request})


def rows(answer) -> list[tuple]:
    return [tuple(r) for r in answer.rows]


def test_equal_values_are_in_one_quarter_and_who_has_no_rows_in_none(shop):
    """Six values 10 10 10 30 40 100: the quartiles are 10, 20 and 37.5, so the quarters hold {ann, bob, cid}, nobody, {dan}, {eve, fay}. The
    plausible wrong ones: NTILE puts cid, who spent as much as ann, into the second (20 for 30); gus ranked with 0 moves the three of 10
    to the second."""
    got = shop({"measures": ["revenue", "customers"], "by": ["spent_quarter"]})
    assert rows(got) == [(1, 30, 3), (3, 30, 1), (4, 140, 2), (None, 0, 1)]
    note = next(str(n) for n in got.notes if n.code == "QUANTILE_GROUPS")
    assert "4 groups by revenue, 1 the lowest, ranked over every entity that has rows of it" in note
    assert rows(shop({"measures": ["revenue"], "filters": {"spent_quarter": {"gt": 3}}})) == [(140,)]


def test_the_share_the_size_and_the_threshold_of_the_top(shop):
    """The top 20 %: the 0.8-quantile of the six values is 40, eve on it is not above it. fay holds 100 of 200, and the least of the group is 100;
    with eve (NTILE(5) or `>=`) it would be 140. The same customers a trim of the top leaves out."""
    got = shop({"measures": ["buyers", "revenue", "share", "least"], "by": ["tier"], "formulas": {"share": "revenue / revenue@total"},
                "define": {"tier": {"measure": "revenue", "bins": {"quantiles": [0.8]}}, "least": {"agg": "min", "of": "revenue", "per": "entity"},
                           "buyers": {"agg": "count", "of": "revenue", "per": "entity"}}})
    assert rows(got) == [(1, 5, 100, 0.5, 10), (2, 1, 100, 0.5, 100)]
    assert rows(shop({"measures": ["revenue@no_top"]})) == [(100,)]


def test_the_requests_filters_do_not_rank_again_and_among_does(shop):
    """French customers by the quarters of every customer: cid (10) is in the first, eve (40) in the fourth, as without the filter (ranked again,
    she would be in the fourth of two). Halves among the French alone: cid, eve, the others in no group. Among those who came twice: bob, fay."""
    assert rows(shop({"measures": ["revenue"], "by": ["spent_quarter"], "filters": {"country": ["FR"]}})) == [(1, 10), (4, 40)]
    french = {"g": {"measure": "revenue", "bins": {"quantiles": 2, "among": {"country": ["FR"]}}}}
    assert rows(shop({"measures": ["revenue"], "by": ["g"], "define": french})) == [(1, 10), (2, 40), (None, 150)]
    twice = {"n": {"measure": "orders"}, "g": {"measure": "revenue", "bins": {"quantiles": 2, "among": {"n": {"gt": 1}}}}}
    got = shop({"measures": ["revenue"], "by": ["g"], "define": twice})
    assert rows(got) == [(1, 10), (2, 100), (None, 90)] and "UNUSED_NAME" not in {n.code for n in got.notes}
    assert "every entity with n > 1 that has rows" in next(str(n) for n in got.notes if n.code == "QUANTILE_GROUPS")


def test_in_a_window_of_a_formula_and_per_a_value(shop):
    """January alone: ann 10, bob 4, cid 10, dan 30, fay 60 (eve came in February: no group). The averages of an order: 10 5 10 30 40 50.
    Shops, by what they sold: x 24, y 36, z 100, w 40."""
    january = {"g": {"measure": "revenue", "period": ["2026-01-01", "2026-01-31"], "bins": {"quantiles": 2}}}
    assert rows(shop({"measures": ["revenue"], "by": ["g"], "define": january})) == [(1, 30), (2, 130), (None, 40)]
    assert rows(shop({"measures": ["revenue"], "by": ["g"], "define": {"g": {"measure": "aov", "bins": {"quantiles": 3}}}})) == [(1, 30), (2, 30), (3, 140)]
    assert rows(shop({"measures": ["revenue"], "by": ["shop_half"], "filters": {"shop": ["x", "w"]}})) == [(1, 24), (2, 40)]


def test_what_it_refuses():
    def refused(bins, match, **more):
        with pytest.raises(ModelError, match=match):
            build({**MODEL, "dimensions": {**MODEL["dimensions"], "g": {"measure": "revenue", "bins": bins, **more}}})
    refused({"quantiles": 1}, "a number of groups from 2 to 100")
    refused({"quantiles": [0.9, 0.5]}, "ascending order")
    refused({"quantiles": [0, 0.5]}, "between 0 and 1")
    refused({"quantiles": 4, "width": 3}, "take `quantiles` and maybe `among`")
    refused({"quantiles": 4}, "numbered", labels="interval")
    refused({"quantiles": 4, "among": {"shop": ["x"]}}, "shop is not a value of the entity")
    refused({"quantiles": 4, "among": {"nobody": ["x"]}}, "unknown dimension nobody")
    refused({"quantiles": 2, "among": {"country": ["DE"]}}, "chooses entities", per="shop")
    refused({"quantiles": 2, "among": {"g": [1]}}, "ranks among a part of the entities itself")
    with pytest.raises(ModelError, match="put the column in a measure"):
        build({**MODEL, "dimensions": {"amount": {"table": "orders", "bins": {"quantiles": 4}}}})
    with pytest.raises(QueryError, match="define.g.bins: quantiles is a number of groups"):
        Engine(build(MODEL)).compile({"measures": ["revenue"], "by": ["g"], "define": {"g": {"measure": "revenue", "bins": {"quantiles": 0}}}})


ASKED = {"measures": ["revenue", "orders"], "by": ["g", "shop_half"], "as_of": "2026-03-01", "filters": {"spent_quarter": [3, 4]}, "totals": True,
         "define": {"n": {"measure": "orders"}, "g": {"measure": "aov", "bins": {"quantiles": [0.5, 0.9], "among": {"n": {"gt": 1}, "country": ["DE"]}}}}}


def test_compiles_on_every_database():
    for name in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        assert "RANK()" in Engine(build(MODEL), dialect=name).sql(ASKED).upper(), name


def test_the_schema_the_catalog_and_the_draft():
    engine = Engine(build(MODEL))
    assert not list(jsonschema.Draft202012Validator(request_schema(engine.model)).iter_errors(ASKED))
    assert engine.define_yaml(ASKED).splitlines()[1:] == [
        "dimensions:", "  n: {measure: orders}", '  g: {measure: aov, bins: {"quantiles": [0.5, 0.9], "among": {"n": {"gt": 1}, "country": ["DE"]}}}']
    quarter = next(d for d in engine.catalog()["dimensions"] if d["name"] == "spent_quarter")
    assert quarter["bins"] == {"quantiles": 4}
    assert "the numbers of 4 groups by quantiles, 1 the lowest" in engine.describe()


def test_the_shop_against_sql_by_hand(check):
    """Deciles of the customers who ordered by the revenue of March and April, a request of April by country: PERCENT_RANK over one row a customer."""
    check({"measures": ["revenue", "buyers"], "by": ["g"], "period": ["2026-04-01", "2026-04-30"], "as_of": "2026-04-30", "filters": {"country": ["DE", "FR"]},
           "define": {"g": {"measure": "revenue", "period": ["2026-03-01", "2026-04-30"], "bins": {"quantiles": 10}}}},
          """WITH s AS (SELECT o.customer_id, sum(o.amount) AS v FROM orders o JOIN customers c USING (customer_id)
                        WHERE o.order_date BETWEEN DATE '2026-03-01' AND DATE '2026-04-30' GROUP BY 1),
                  p AS (SELECT customer_id, rank() OVER (ORDER BY v) - 1 AS below, count(*) OVER () - 1 AS n FROM s)
             SELECT greatest(CAST(ceil(10.0 * p.below / p.n) AS BIGINT), 1) AS g, sum(o.amount), count(DISTINCT o.customer_id)
             FROM orders o JOIN customers c USING (customer_id) LEFT JOIN p USING (customer_id)
             WHERE o.order_date BETWEEN DATE '2026-04-01' AND DATE '2026-04-30' AND c.country IN ('DE', 'FR') GROUP BY 1 ORDER BY 1 NULLS LAST""", notes=2)
