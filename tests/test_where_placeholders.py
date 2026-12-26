"""What a measure's `where` may name: a boolean dimension on its own, and a dimension through another role of its table."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine
from maratus.model import ModelError, build

AS_OF = "2026-12-23"
DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")


def _raw() -> dict:
    return yaml.safe_load(MODEL.read_text(encoding="utf-8"))


def test_a_condition_that_is_one_placeholder(con):
    """`where: "{big}"`, the whole condition one boolean dimension: the hole is filled on every dialect, and on DuckDB
    the rows are those of the condition written out."""
    raw = _raw()
    raw["dimensions"]["big"] = {"table": "orders", "expr": "amount > 50"}
    raw["measures"]["big_orders"] = {"fact": "orders", "agg": "count", "where": "{big}"}
    raw["measures"]["small_orders"] = {"fact": "orders", "agg": "count", "where": "not {big}"}
    model, request = build(raw), {"measures": ["big_orders", "small_orders"], "as_of": AS_OF}
    for dialect in DIALECTS:
        assert "__hole" not in Engine(model, dialect=dialect).compile(request).sql, dialect
    big, small = con.execute(Engine(model).compile(request).sql).fetchone()
    want = con.execute(f"SELECT count(*) FILTER (WHERE amount > 50), count(*) FILTER (WHERE NOT amount > 50) FROM orders WHERE order_date < '{AS_OF}'")
    assert (big, small) == want.fetchone() and big and small and big != small


def test_a_condition_reads_a_dimension_through_another_role(con):
    """`{acq_campaigns__channel}`: the channel of the campaign that brought the customer, not the order's own, in a
    measure's `where` and in a modifier's `filters`."""
    raw = _raw()
    raw["measures"]["brought"] = {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{acq_campaigns__channel} = 'paid'"}
    raw["measures"]["own"] = {"fact": "orders", "agg": "sum", "expr": "amount", "where": "{channel} = 'paid'"}
    raw["modifiers"]["brought_paid"] = {"filters": {"acq_campaigns__channel": "paid"}}
    sql = Engine(build(raw)).compile({"measures": ["brought", "own", "revenue@brought_paid"], "as_of": AS_OF}).sql
    brought, own = con.execute(f"""
        SELECT sum(o.amount) FILTER (WHERE a.channel = 'paid'), sum(o.amount) FILTER (WHERE c.channel = 'paid')
        FROM orders o JOIN customers u ON u.customer_id = o.customer_id
        LEFT JOIN campaigns a ON a.campaign_id = u.acq_campaign_id LEFT JOIN campaigns c ON c.campaign_id = o.campaign_id
        WHERE o.order_date < '{AS_OF}'""").fetchone()
    assert brought != own
    assert con.execute(sql).fetchone() == pytest.approx((brought, own, brought))


def test_a_condition_names_a_path_that_is_not_one():
    raw = _raw()
    raw["measures"]["brought"] = {"fact": "orders", "agg": "count", "where": "{customers__channel} = 'paid'"}
    with pytest.raises(ModelError, match="customers__channel: channel is a dimension of campaigns"):
        build(raw)
