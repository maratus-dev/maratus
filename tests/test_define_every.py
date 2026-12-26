"""`every` in a condition (each of the values a row reaches through a bridge passes): the request's `filters` under `or` and `and`, and the same
condition written as a filter. A small example counted by hand, then SQL by hand on the shop."""
from __future__ import annotations

import functools
from typing import Any

import duckdb
import pytest
from conftest import DATA as SHOP_DATA
from conftest import shop_engine
from hypothesis import event, given, settings
from hypothesis import strategies as st
from test_spine_differential import SpineEvaluator

from maratus import Engine, ModelError
from maratus.features import entity_key

MODEL = """
tables:
  customers: {key: customer_id}
  orders: {key: order_id}
  customer_segments: {bridge: customer_id}
entity: {table: customers, key: customer_id, anchor: signup, joins: {customer_segments: customer_id}}
facts:
  orders: {table: orders, entity: customer_id, date: day}
dimensions:
  segment: {table: customer_segments}
  country: {table: customers}
measures:
  revenue: {fact: orders, agg: sum, expr: amount}
"""
# customer 1: vip and b2b, DE, orders 10 and 20; 2: vip, DE, 40; 3: news and vip, FR, 80; 4: no segment, FR, 160
DATA = """
CREATE TABLE customers AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 'DE'), (2, DATE '2026-01-01', 'DE'), (3, DATE '2026-01-01', 'FR'),
    (4, DATE '2026-01-01', 'FR')) t(customer_id, signup, country);
CREATE TABLE customer_segments AS SELECT * FROM (VALUES (1, 'vip'), (1, 'b2b'), (2, 'vip'), (3, 'news'), (3, 'vip')) t(customer_id, segment);
CREATE TABLE orders AS SELECT * FROM (VALUES (1, 1, DATE '2026-01-02', 10), (2, 1, DATE '2026-01-03', 20), (3, 2, DATE '2026-01-02', 40),
    (4, 3, DATE '2026-02-02', 80), (5, 4, DATE '2026-02-03', 160)) t(order_id, customer_id, day, amount);
"""
NOT_B2B = {"segment": {"not": ["b2b"], "every": True}}


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    path = tmp_path_factory.mktemp("every") / "model.yaml"
    path.write_text(MODEL, encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    return Engine.from_file(path, con=con)


@functools.cache
def shop_data() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect()
    con.execute(SHOP_DATA)
    return con


def total(engine: Engine, **request: Any) -> Any:
    return list(engine.run({"measures": ["revenue"], **request}).rows)


# not b2b, every: customers 2, 3 and 4 (none has b2b; 4 has no segment): 40 + 80 + 160. Read as "one of them" (the
# wrong answer), customer 1's vip passes too: 310.
# in vip, every: customer 2 alone (1 has b2b, 3 news, 4 an empty value): 40; or FR (3 and 4) adds 80 and 160.
@pytest.mark.parametrize(("condition", "expected"), [
    (NOT_B2B, 280), ({"segment": {"in": ["vip"], "every": True}}, 40),
    ({"or": [{"segment": {"in": ["vip"], "every": True}}, {"country": "FR"}]}, 280),
    ({"and": [{"segment": {"not": ["b2b"], "every": True}}, {"segment": "vip"}]}, 120),
    ({"or": [NOT_B2B, {"segment": {"in": ["b2b"], "every": True}}]}, 280)])
def test_every_under_or_and_and_is_read_on_all_of_a_rows_values(small: Engine, condition: dict, expected: int) -> None:
    assert total(small, filters={"and": [condition]}) == [(expected,)]


def test_every_under_and_is_the_filter(small: Engine) -> None:
    """By segment too: a row that passes is in the row of each of its values (the order of customer 4 in the empty one)."""
    expected = [("news", 80), ("vip", 120), (None, 160)]
    assert total(small, filters={"and": [NOT_B2B]}, by=["segment"]) == expected
    assert total(small, filters=NOT_B2B, by=["segment"]) == expected


def test_every_under_and_keeps_the_entities_it_keeps(small: Engine) -> None:
    """A measure per customer: customer 1 is left out of it (empty), not counted with 0: the average is of 40, 80, 160."""
    define = {"best": {"agg": "avg", "of": "revenue", "per": "entity"}}
    under_and = small.run({"measures": ["best"], "define": define, "filters": {"and": [NOT_B2B]}}).rows
    assert under_and == small.run({"measures": ["best"], "define": define, "filters": NOT_B2B}).rows
    assert under_and[0][0] == pytest.approx(280 / 3)


@pytest.mark.parametrize(("condition", "expected"), [
    (NOT_B2B, 280), ({"segment": {"in": ["vip"], "every": True}}, 40),
    ({"or": [{"segment": {"in": ["vip"], "every": True}}, {"country": "FR"}]}, 280)])
def test_every_in_a_definition(small: Engine, condition: dict, expected: int) -> None:
    got = small.run({"measures": ["picked"], "define": {"picked": {"of": "revenue", "filters": condition}}})
    assert list(got.rows) == [(expected,)]


def test_every_in_a_models_conditions(tmp_path) -> None:
    """A measure's `where` and a filter modifier's, written as SQL: `every(c)`; on a dimension with one value it is `c`."""
    model = MODEL.replace("revenue: {fact: orders, agg: sum, expr: amount}", """revenue: {fact: orders, agg: sum, expr: amount}
  no_b2b: {fact: orders, agg: sum, expr: amount, where: "every({segment} IS NULL OR {segment} <> 'b2b')"}
  vip_only: {fact: orders, agg: sum, expr: amount, where: "every({segment} = 'vip') OR every({country} = 'FR')"}
modifiers:
  clean: {where: "every({segment} IS NULL OR {segment} <> 'b2b')"}""")
    path = tmp_path / "model.yaml"
    path.write_text(model, encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    engine = Engine.from_file(path, con=con)
    assert list(engine.run({"measures": ["no_b2b", "vip_only", "revenue@clean"]}).rows) == [(280, 280, 280)]
    assert list(engine.run({"measures": ["no_b2b"], "by": ["segment"]}).rows) == [("news", 80), ("vip", 120), (None, 160)]


@pytest.mark.parametrize("where", ["every({segment} = 'vip', 1)", "every(every({segment} = 'vip'))"])
def test_an_every_that_is_no_condition_of_its_own_is_refused_at_load(tmp_path, where: str) -> None:
    path = tmp_path / "model.yaml"
    path.write_text(MODEL.replace("expr: amount}", f'expr: amount, where: "{where}"}}'), encoding="utf-8")
    with pytest.raises(ModelError, match="every takes one condition"):
        Engine.from_file(path)


SHOP_VALUES = {"segment": ["vip", "newsletter", "b2b"], "country": ["DE", "FR", "US"], "status": ["refunded", "completed"],
               "category": ["audio", "phones", "toys"], "department": ["electronics", "home"]}
SHOP_MEASURES = {"revenue": ["segment", "country", "status"], "carts": ["segment", "country", "category", "department"]}


def rounded(row: tuple) -> tuple:
    """Sums in another order differ in the last bit."""
    return tuple(round(v, 6) if isinstance(v, float) else v for v in row)


@st.composite
def filtered(draw) -> tuple[str, dict, list]:
    """A measure, a condition of one to three dimensions (maybe with `every`) and a breakdown."""
    measure = draw(st.sampled_from(sorted(SHOP_MEASURES)))
    dims = SHOP_MEASURES[measure]
    condition = {}
    for d in draw(st.lists(st.sampled_from(dims), min_size=1, max_size=3, unique=True)):
        values = draw(st.lists(st.sampled_from(SHOP_VALUES[d]), min_size=1, max_size=2, unique=True))
        condition[d] = {draw(st.sampled_from(["in", "not"])): values, **({"every": True} if draw(st.booleans()) else {})}
    return measure, condition, draw(st.lists(st.sampled_from([*dims, "month"]), max_size=2, unique=True))


@settings(max_examples=40, deadline=None, derandomize=True, database=None)
@given(drawn=filtered())
def test_a_condition_is_the_same_as_a_filter_under_and_and_in_a_definition(drawn: tuple[str, dict, list]) -> None:
    measure, condition, by = drawn
    engine, con = shop_engine("duckdb"), shop_data()
    base = {"by": by, "totals": bool(by), "as_of": "2026-03-20"}
    many = [d for d, spec in condition.items() if spec.get("every") and d in ("segment", "category", "department")]
    event(f"every through a bridge: {bool(many)}")
    filtered_ = engine.run({"measures": [measure], "filters": condition, **base}, con=con).rows
    where = engine.run({"measures": [measure], "filters": {"and": [condition]}, **base}, con=con).rows
    defined = engine.run({"measures": ["picked"], "define": {"picked": {"of": measure, "filters": condition}}, **base}, con=con).rows
    assert list(map(rounded, filtered_)) == list(map(rounded, where)) == list(map(rounded, defined))


def test_every_on_the_entitys_own_dimension_in_a_spine(tmp_path) -> None:
    """A feature table over the customers, a measure that keeps those with no b2b among their segments: a customer it leaves
    out is empty, one it keeps without orders 0. Customers 5 (vip) and 6 (b2b) have no order; no fact is on the entity table.
    The engine and the reference."""
    path = tmp_path / "model.yaml"
    path.write_text(MODEL + "  clean: {fact: orders, agg: sum, expr: amount, where: \"every({segment} IS NULL OR {segment} <> 'b2b')\"}\n", encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("INSERT INTO customers VALUES (5, DATE '2026-01-01', 'FR'), (6, DATE '2026-01-01', 'FR')")
    con.execute("INSERT INTO customer_segments VALUES (5, 'vip'), (6, 'b2b'), (6, 'vip')")
    engine = Engine.from_file(path, con=con)
    hand = [(1, None), (2, 40), (3, 80), (4, 160), (5, 0), (6, None)]
    spine = [[c, "2026-03-01"] for c, _ in hand]
    got = engine.features({"measures": ["clean"]}, spine=spine).rows
    assert sorted((r[2], r[3]) for r in got) == hand
    keyed = entity_key(engine.model)[0]        # the entity's key as a dimension, for the reference
    reference = SpineEvaluator(keyed, con)
    reference.spine_keys, reference.entity, reference.entity_rows = frozenset(c for c, _ in hand), True, "customer_id"
    rows = reference.answer({"measures": ["clean"], "by": ["customer_id"], "as_of": "2026-02-28", "min_group": False})
    assert sorted((r[0], r[1]) for r in rows) == hand
