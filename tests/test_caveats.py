"""An author's caveat (docs/design/caveats.md), counted by hand.

Orders 1 (DE, 10) and 2 (FR, 20), one refund of 5 (DE). `revenue` has a caveat, and so have the fact of the refunds and
the dimension `country`. `net` is 30 - 5 = 25, a formula: it reads both, so it says both caveats, though the request
names neither. `orders_count` reads the orders only, so it says nothing: a note on every answer of the model, or one only
for the names in the request, is the plausible wrong answer.
"""
from __future__ import annotations

from typing import Any

import duckdb
import pytest
import yaml

from maratus import Engine, build
from maratus.catalog import catalog, markdown
from maratus.drill import compile_rows
from maratus.osi import from_osi, to_osi

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle")
TEST = "without test orders since 2026 only"
LATE = "refunds arrive up to 30 days late"
HQ = "the country of the invoice, not of the delivery"
RAW: dict[str, Any] = {
    "name": "caveats",
    "tables": {"orders": {"key": "id"}, "refunds": {}},
    "facts": {"orders": {"table": "orders", "date": "day"}, "refunds": {"table": "refunds", "date": "day", "caveat": LATE, "joins": {"orders": "order_id"}}},
    "dimensions": {"country": {"table": "orders", "caveat": HQ}, "channel": {"table": "orders"}},
    "modifiers": {"german": {"filters": {"country": "DE"}}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "caveat": TEST},
                 "orders_count": {"fact": "orders", "agg": "count"},
                 "refunded": {"fact": "refunds", "agg": "sum", "expr": "amount"},
                 "net": {"expr": "revenue - refunded"},
                 "doubled": {"expr": "net * 2", "caveat": "doubled for the plan"},
                 "plan": {"expr": "doubled + 1"},
                 "best_day": {"agg": "max", "of": "revenue", "per": "day"},
                 "guarded": {"expr": "orders_count", "guard": "revenue > 0"}},
}
SPAN = {"period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28"}


def said(notes: Any) -> list[str]:
    return [str(n).removeprefix("the model's caveat on ") for n in notes if n.code == "CAVEAT"]


def notes(measures: list[str], **request: Any) -> list[str]:
    return said(Engine(build(RAW)).compile({**SPAN, "measures": measures, **request}).notes)


def test_a_formula_says_the_caveats_of_what_it_reads_each_once():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (id INTEGER, day DATE, country VARCHAR, channel VARCHAR, amount INTEGER)")
    con.execute("CREATE TABLE refunds (order_id INTEGER, day DATE, amount INTEGER)")
    con.execute("INSERT INTO orders VALUES (1, '2026-01-05', 'DE', 'web', 10), (2, '2026-01-06', 'FR', 'web', 20)")
    con.execute("INSERT INTO refunds VALUES (1, '2026-01-07', 5)")
    r = Engine(build(RAW)).run({**SPAN, "measures": ["net", "revenue"]}, con)
    assert list(r.rows) == [(25, 30)]
    assert said(r.notes) == [f"measure revenue: {TEST}", f"fact refunds: {LATE}"]
    assert notes(["orders_count"]) == []


@pytest.mark.parametrize("measures, request_", [
    (["best_day"], {}),                                    # a nested measure
    (["revenue@share(german)"], {}),                       # a modifier
    (["x"], {"formulas": {"x": "orders_count + revenue"}}),
    (["guarded"], {}),                                     # its guard reads it
    (["y"], {"define": {"y": {"of": "revenue", "filters": {"channel": "web"}}}}),
])
def test_it_goes_through_formulas_modifiers_and_nested_measures(measures, request_):
    assert [n for n in notes(measures, **request_) if TEST in n]


def test_a_formula_under_a_formula_says_its_own_caveat():
    assert "measure doubled: doubled for the plan" in notes(["plan"])


def test_a_dimension_says_its_caveat_when_it_breaks_down_or_filters():
    assert notes(["orders_count"], by=["country"]) == [f"dimension country: {HQ}"]
    assert notes(["orders_count"], filters={"country": "DE"}) == [f"dimension country: {HQ}"]
    assert notes(["orders_count@german"]) == [f"dimension country: {HQ}"]
    assert notes(["orders_count"], by=["channel"]) == []


def test_total_rows_and_the_rows_behind_a_cell_say_it_once():
    assert notes(["revenue"], by=["country"], totals=True) == [f"measure revenue: {TEST}", f"dimension country: {HQ}"]
    c = compile_rows(build(RAW), {**SPAN, "measures": ["revenue"]}, {}, columns=["country"])
    assert said(c.notes) == [f"measure revenue: {TEST}", f"dimension country: {HQ}"]


@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_dialect_says_it(dialect):
    c = Engine(build(RAW), dialect=dialect).compile({**SPAN, "measures": ["net"], "by": ["country"]})
    assert c.sql and len(said(c.notes)) == 3


def test_the_catalog_the_description_and_osi_carry_it(tmp_path):
    model = build(RAW)
    cat = catalog(model)
    assert {m["name"]: m.get("caveat") for m in cat["measures"]}["revenue"] == TEST
    assert cat["facts"] == [{"name": "refunds", "caveat": LATE}]
    text = markdown(model)
    assert all(c in text for c in (TEST, LATE, HQ))
    path = tmp_path / "m.yaml"
    path.write_text(yaml.safe_dump(RAW, sort_keys=False), encoding="utf-8")
    doc = to_osi(path).document
    assert f"'instructions': 'Caveat: {TEST}'" in str(doc)
    for trust in (True, False):
        back = from_osi(doc, trust=trust).model
        assert (back["measures"]["revenue"]["caveat"], back["dimensions"]["country"]["caveat"], back["facts"]["refunds"]["caveat"]) == (TEST, HQ, LATE)
    core = from_osi(doc, extension=False)                 # the core alone: the mark tells a caveat from another tool's instructions
    assert (core.model["measures"]["revenue"]["caveat"], core.model["dimensions"]["country"]["caveat"]) == (TEST, HQ)
    assert core.model["facts"]["refunds"]["caveat"] == LATE and not any("instructions" in n for n in core.notes)


def test_another_tools_instructions_are_no_caveat_and_the_import_says_so():
    doc = {"version": "0.3.0.dev0", "name": "m", "ai_context": "Answer in euros", "datasets": [
        {"name": "sales", "source": "sales", "ai_context": {"instructions": "One row a sale"},
         "fields": [{"name": "amount", "expression": {"sql": "amount"}}, {"name": "day", "expression": {"sql": "day"}, "dimension": {"is_time": True}},
                    {"name": "shop", "expression": {"sql": "shop"}, "dimension": {"is_time": False}, "ai_context": {"instructions": "Prefer it to city"}}],
         "metrics": [{"name": "revenue", "expression": {"sql": "SUM(amount)"}, "ai_context": {"instructions": "Caveat: no VAT", "synonyms": ["turnover"]}}]}]}
    back = from_osi(doc)
    assert back.model["measures"]["revenue"] == {"fact": "sales", "agg": "sum", "expr": "amount", "synonyms": ["turnover"], "caveat": "no VAT"}
    assert "caveat" not in back.model["dimensions"]["shop"] and "caveat" not in back.model["facts"]["sales"]
    note = next(n for n in back.notes if n.startswith("instructions"))
    assert "the model, dataset sales, field sales.shop;" in note and "revenue" not in note


def test_a_feature_table_and_a_change_say_it():
    engine = Engine(build(RAW))
    f = engine.compile_features({"measures": ["revenue"], "by": ["country"]}, ["2026-01-31", "2026-02-28"])
    assert said(f.notes) == [f"measure revenue: {TEST}", f"dimension country: {HQ}"]
