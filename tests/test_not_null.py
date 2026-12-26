"""`not_null` of a fact: the columns the model says are never empty (dbt's test of that name). A trim then has no note of
rows it does not rank (REES46: no purchase lacks a user, and the store's q29 and q30 carried NOT_RANKED all the same);
`check` counts the empty ones. It changes no number: every answer is compared with SQL by hand."""
from __future__ import annotations

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, ModelError, build, load

TRIMMED = {"measures": ["revenue@no_whales", "revenue@capped"], "by": ["month"], "as_of": "2026-04-30"}
GUESTS = "(SELECT * REPLACE (CASE WHEN order_id % 10 = 0 THEN NULL ELSE customer_id END AS customer_id) FROM orders)"


def _raw(columns: object, fact: str = "orders") -> dict:
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"][fact]["not_null"] = columns
    return raw


def _codes(raw: dict, q: dict) -> list[str]:
    return [n.code for n in Engine(build(raw)).compile(q).notes]


def test_a_trim_of_a_fact_whose_entity_is_never_empty_has_no_note(con):
    said, plain = Engine(build(_raw("customer_id"))).compile(TRIMMED), Engine.from_file(MODEL).compile(TRIMMED)
    assert "NOT_RANKED" in [n.code for n in plain.notes] and "NOT_RANKED" not in [n.code for n in said.notes]
    want = con.execute("""
        WITH o AS (SELECT date_trunc('month', order_date) m, customer_id c, amount FROM orders WHERE order_date <= DATE '2026-04-30'),
             s AS (SELECT m, c, sum(amount) v FROM o GROUP BY 1, 2), q AS (SELECT m, quantile_cont(v, 0.99) h, quantile_cont(v, 0.95) k FROM s GROUP BY 1)
        SELECT CAST(m AS DATE), sum(v) FILTER (WHERE v <= h), sum(least(v, k)) FROM s JOIN q USING (m) GROUP BY 1 ORDER BY 1""").fetchall()
    got = con.execute(said.sql).fetchall()
    assert [(g[0], pytest.approx(g[1]), pytest.approx(g[2])) for g in got] == want and len(want) == 4


def test_the_other_facts_and_the_other_columns_keep_the_note():
    """The column must be the one the trim ranks by, on the fact it trims: `not_null` of another says nothing of it."""
    assert "NOT_RANKED" in _codes(_raw(["order_date", "amount"]), TRIMMED)
    assert "NOT_RANKED" in _codes(_raw("customer_id"), {**TRIMMED, "measures": ["carts@no_whales"]})
    assert "NOT_RANKED" not in _codes(_raw(["order_date", "customer_id"]), TRIMMED)


def test_a_trim_per_a_column_of_the_fact():
    """A trim per order ranks the values of the fact's own column: never empty when the model says so of that column."""
    raw = _raw("customer_id")
    raw["dimensions"]["order"] = {"table": "orders", "expr": "order_id"}
    raw["modifiers"]["no_top_orders"] = {"trim": {"measure": "revenue", "per": "order", "drop_above": 0.9}}
    q = {"measures": ["revenue@no_top_orders"], "as_of": "2026-04-30"}
    assert "NOT_RANKED" in _codes(raw, q)
    raw["facts"]["orders"]["not_null"] = "order_id"
    assert "NOT_RANKED" not in _codes(raw, q)


def test_check_counts_the_empty_rows(con):
    """The model's word is checked: rows without the column are a problem, with their number; without them, none."""
    assert Engine(build(_raw(["customer_id", "order_date"])), con=con).check().ok
    empty = con.execute("SELECT count(*) FROM orders WHERE order_id % 10 = 0").fetchone()[0]
    report = Engine(build(_raw("customer_id")), tables={"orders": GUESTS}, con=con).check()
    assert not report.ok and any(f"fact orders: {empty:,} rows have no customer_id, which `not_null` says is never empty" in p for p in report.problems)
    assert not any("no trim ranks them (" in n for n in report.notes if "fact orders" in n)           # said once, as a problem
    assert any("no_such" in p for p in Engine(build(_raw("no_such")), con=con).check().problems)


@pytest.mark.parametrize("value", [[], True, {"customer_id": True}, "lower(status)"])
def test_it_names_columns(value):
    with pytest.raises(ModelError, match="fact orders: not_null"):
        build(_raw(value))


def test_a_map_renames_its_columns(tmp_path):
    base = tmp_path / "base.yaml"
    base.write_text("""
entity: {table: customers, key: customer_id, anchor: signup}
facts:
  orders: {table: orders, date: day, entity: customer_id, not_null: [customer_id, day]}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
""", encoding="utf-8")
    own = tmp_path / "model.yaml"
    own.write_text("extends: base.yaml\nmap: {orders: sales, orders.customer_id: buyer}\n", encoding="utf-8")
    f = load(own).facts["orders"]
    assert (f.table, f.entity, f.not_null) == ("sales", "buyer", ("buyer", "day"))
