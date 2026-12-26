"""`sort` by several columns (SEMANTICS section 5): the first decides, the next where rows are equal on the ones before, empty values last in every
direction, the keys of `by` that are not named last. Counted by hand.

    town  region  amounts   revenue  orders  big (amounts of 30 and more)
    ash   north   10, 20    30       2       empty
    birch north   30        30       1       30
    cedar south   5, 5, 5   15       3       empty
    dune  west    30        30       1       30
    elm   west    50        50       1       50
"""
from __future__ import annotations

import pytest
import yaml

from maratus import Engine, QueryError, build

SALES = [("ash", "north", 10), ("ash", "north", 20), ("birch", "north", 30), ("cedar", "south", 5), ("cedar", "south", 5), ("cedar", "south", 5),
         ("dune", "west", 30), ("elm", "west", 50)]
RAW = """
name: towns
tables: {sales: {key: id}}
facts: {sales: {date: day, time: day}}
dimensions: {town: {table: sales}, region: {table: sales}}
measures:
  revenue: {fact: sales, agg: sum, expr: amount}
  orders: {fact: sales, agg: count}
  big: {fact: sales, agg: max, expr: amount, where: "amount >= 30"}
"""
ASKED = {"as_of": "2026-03-31", "fill": False}


@pytest.fixture(scope="module")
def towns(con, backend):
    con.execute("CREATE OR REPLACE TABLE sk_sales (id INTEGER, day TIMESTAMP, town VARCHAR, region VARCHAR, amount INTEGER)")
    con.execute("INSERT INTO sk_sales VALUES " + ", ".join(f"({i}, TIMESTAMP '2026-03-01 10:00:00', '{t}', '{r}', {a})" for i, (t, r, a) in enumerate(SALES)))
    engine = Engine(build(yaml.safe_load(RAW)), backend.load(["sales"], prefix="sk_"), dialect=backend.name)

    def ask(request: dict, names: int = 1) -> list[tuple]:
        return [tuple(r[:names]) for r in backend.query(engine.compile({**ASKED, **request}).sql)]
    return engine, ask


def of(*names: str) -> list[tuple]:
    return [tuple(n.split("/")) for n in names]


BY_TOWN = {"measures": ["revenue", "orders"], "by": ["town"]}
TWO = [["revenue", "desc"], ["orders", "asc"]]


def test_the_second_key_decides_where_the_first_ties(towns):
    """ash, birch and dune have 30: ash has 2 orders, so it comes after the two with 1, which the town orders. One key alone
    (or the second in the first one's direction) puts ash before them."""
    assert towns[1]({**BY_TOWN, "sort": TWO}) == of("elm", "birch", "dune", "ash", "cedar")
    assert towns[1]({**BY_TOWN, "sort": TWO, "limit": 3}) == of("elm", "birch", "dune")
    assert towns[1]({**BY_TOWN, "sort": [["revenue", "desc"], ["town", "desc"]]}) == of("elm", "dune", "birch", "ash", "cedar")
    assert towns[1]({**BY_TOWN, "sort": [["revenue", "desc"]]}) == towns[1]({**BY_TOWN, "sort": "revenue"}) == of("elm", "ash", "birch", "dune", "cedar")


def test_empty_values_are_last_in_each_direction(towns):
    request = {"measures": ["big", "orders"], "by": ["town"]}
    assert towns[1]({**request, "sort": [["big", "asc"], ["orders", "desc"]]}) == of("birch", "dune", "elm", "cedar", "ash")
    assert towns[1]({**request, "sort": [["big", "desc"], ["orders", "asc"]]}) == of("elm", "birch", "dune", "ash", "cedar")


def test_with_subtotals_and_totals_the_keys_order_the_rows_of_a_group(towns):
    """A named key above the deepest subtotal only turns its level (region from west to north); within it, orders then revenue."""
    request = {"measures": ["revenue", "orders"], "by": ["region", "town"], "subtotals": True, "totals": True}
    got = towns[1]({**request, "sort": [["orders", "desc"], ["region", "desc"], ["revenue", "desc"]]}, 2)
    assert got == [("west", "elm"), ("west", "dune"), ("west", None), ("south", "cedar"), ("south", None), ("north", "ash"), ("north", "birch"),
                   ("north", None), (None, None)]
    assert towns[1]({**request, "sort": [["orders", "desc"], ["region", "desc"], ["revenue", "desc"]], "limit": 3}, 2) == [
        ("west", "elm"), ("west", "dune"), ("west", None), ("south", "cedar"), ("south", None), (None, None)]


def test_sort_groups_orders_the_groups_by_every_measure_of_the_sort(towns):
    """By subtotal: north 3 orders and 60, south 3 and 15, west 2 and 80. Orders from the most, then revenue from the least:
    south before north; by orders alone the regions' names would put north first."""
    request = {"measures": ["revenue", "orders"], "by": ["region", "town"], "subtotals": True, "sort_groups": True,
               "sort": [["orders", "desc"], ["revenue", "asc"]]}
    want = [("south", "cedar"), ("south", None), ("north", "ash"), ("north", "birch"), ("north", None), ("west", "dune"), ("west", "elm"), ("west", None)]
    assert towns[1](request, 2) == want
    assert towns[1]({**request, "limit": 3}, 2) == [("south", "cedar"), ("south", None), ("north", "ash"), ("north", "birch"), ("north", None)]


def test_a_cube_takes_the_keys_for_its_last_key(towns):
    got = towns[1]({"measures": ["revenue", "orders"], "by": ["region", "town"], "subtotals": "cube", "sort": TWO,
                    "filters": {"region": ["north"]}}, 2)
    assert got == [("north", "birch"), ("north", "ash"), ("north", None), (None, "birch"), (None, "ash")]


def test_candidates_are_chosen_by_the_first_key_only(towns):
    """The inner statement that chooses has the first measure alone: a second key must not reach it."""
    model = build(yaml.safe_load(RAW.replace("name: towns", "name: towns\nentity: {table: sales, key: id, anchor: day}")))
    sql = Engine(model).compile({**ASKED, "measures": ["revenue", "orders"], "by": ["town"], "sort": TWO, "limit": 2,
                                 "candidates": {"sample": 0.5}}).sql
    assert sql.count("SELECT") > 2


def test_one_statement_on_every_dialect(towns):
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(yaml.safe_load(RAW)), dialect=dialect).compile(
            {**ASKED, "measures": ["revenue", "orders"], "by": ["region", "town"], "subtotals": True, "sort_groups": True, "totals": True,
             "sort": [["orders", "desc"], ["revenue", "asc"]], "limit": 3}).sql
        assert "__g0_1" in sql, dialect


@pytest.mark.parametrize("sort, message", [
    ([["revenue", "desc"], ["revenue", "asc"]], "named twice"),
    ([["revenue", "desc"], ["orders"]], "list of them"),
    ([["revenue", "desc"], ["big", "asc"]], "requested"),
    ([], "list of them"),
])
def test_bad_lists_are_refused(towns, sort, message):
    with pytest.raises(QueryError, match=message):
        towns[0].compile({**ASKED, **BY_TOWN, "sort": sort})


def test_the_reference_orders_as_the_rule_says():
    from reference.answers import Answers
    ev = Answers()
    ev.other_at, ev.m = None, None
    req = {"measures": ["revenue", "orders"], "by": ["town"], "sort": TWO}
    rows = [("ash", 30, 2), ("birch", 30, 1), ("cedar", 15, 3), ("dune", 30, 1), ("elm", 50, 1)]
    sort, limit = ev.sort_and_limit(req)
    assert [r[0] for r in ev.ordered(req, rows, sort, limit)] == ["elm", "birch", "dune", "ash", "cedar"]
