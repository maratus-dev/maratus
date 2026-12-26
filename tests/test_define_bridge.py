"""A distinct count of a dimension reached through a bridge (`{"agg": "count_distinct", "of": "segment"}`): the values of
all the rows counted, each once. A small example counted by hand, then SQL by hand on the shop."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest
from test_define_every import DATA, MODEL

from maratus import Engine, QueryError

SEEN = {"seen": {"agg": "count_distinct", "of": "segment", "fact": "orders"}}
# customer 1: vip and b2b, DE, orders on 2 and 3 January; 2: vip, DE, 2 January; 3: news and vip, FR, 2 February;
# 4: no segment, FR, 3 February. Over all orders: vip, b2b, news = 3 (not 7, the values added up over the orders, and not
# 4, the empty one counted as a value).


@pytest.fixture(scope="module")
def small(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    path = tmp_path_factory.mktemp("bridge") / "model.yaml"
    path.write_text(MODEL, encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    return Engine.from_file(path, con=con)


def seen(engine: Engine, **request: Any) -> Any:
    return list(engine.run({"measures": ["seen"], "define": SEEN, **request}).rows)


def test_each_value_counts_once_in_a_group_and_in_the_total(small: Engine) -> None:
    assert seen(small) == [(3,)]
    assert [r[:2] for r in seen(small, by=["country"], totals=True)] == [("DE", 2), ("FR", 2), (None, 3)]
    by_segment = seen(small, by=["segment"])
    assert by_segment == [("b2b", 1), ("news", 1), ("vip", 1), (None, 0)]


def test_a_filter_on_the_dimension_leaves_the_values_that_pass(small: Engine) -> None:
    """As DAX's DISTINCTCOUNT of the filtered column: in (vip, b2b) counts 2, not the 3 the kept orders' customers have."""
    keep = {"segment": ["vip", "b2b"]}
    assert seen(small, filters=keep) == seen(small, filters={"and": [keep]}) == [(2,)]
    every = {"segment": {"in": ["vip"], "every": True}}     # customer 2 alone
    assert seen(small, filters=every) == seen(small, filters={"and": [every]}) == [(1,)]
    assert seen(small, filters={"segment": {"not": ["vip"]}}) == [(2,)]       # b2b and news; the empty one is no value


def test_beside_other_measures_nothing_is_multiplied(small: Engine) -> None:
    got = small.run({"measures": ["revenue", "seen"], "define": SEEN, "by": ["country"]}).rows
    assert list(got) == [("DE", 70, 2), ("FR", 240, 2)]


@pytest.mark.parametrize("agg", ["count", "sum", "avg", "min", "max", "median"])
def test_another_aggregation_of_several_values_is_refused_by_name(small: Engine, agg: str) -> None:
    with pytest.raises(QueryError, match=f"define.x.agg: segment has several values per row of orders.*count_distinct counts them, {agg}"):
        small.run({"measures": ["x"], "define": {"x": {"agg": agg, "of": "segment", "fact": "orders"}}})


def test_a_value_alone(tmp_path) -> None:
    """A model's own measure: only `{dimension}` and count_distinct."""
    path = tmp_path / "model.yaml"
    path.write_text(MODEL.replace("measures:", 'measures:\n  up: {fact: orders, agg: count_distinct, expr: "upper({segment})"}'), encoding="utf-8")
    with pytest.raises(ValueError, match="only its distinct values are counted"):
        Engine.from_file(path)


def test_a_dimension_from_such_a_measure(tmp_path) -> None:
    """The number of segments of each customer's orders, a dimension: customer 1 and 3 have 2, customer 2 one, 4 none (0)."""
    model = MODEL.replace("measures:", "measures:\n  seen_of: {fact: orders, agg: count_distinct, expr: '{segment}'}")
    path = tmp_path / "model.yaml"
    path.write_text(model.replace("dimensions:", "dimensions:\n  nseg: {measure: seen_of}"), encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    assert list(Engine.from_file(path, con=con).run({"measures": ["revenue"], "by": ["nseg"]}).rows) == [(0, 160), (1, 40), (2, 110)]


def test_the_rows_behind_a_cell_list_a_row_once_per_value(small: Engine) -> None:
    """DE's cell is 2 (vip, b2b): the orders of customer 1 once with each, the order of customer 2 with vip."""
    got = small.rows({"measures": ["seen"], "define": SEEN, "by": ["country"]}, {"country": "DE"}, "seen")
    assert sorted(r[-1] for r in got.rows) == ["b2b", "b2b", "vip", "vip", "vip"]


def test_over_a_weighted_bridge_the_values_are_read_whole(tmp_path) -> None:
    """No share of a row changes which values there are: no weight, no note, and by the weighted dimension refused as any
    count_distinct is."""
    path = tmp_path / "model.yaml"
    path.write_text(MODEL.replace("customer_segments: {bridge: customer_id}", "customer_segments: {bridge: {column: customer_id, weight: w}}"),
                    encoding="utf-8")
    con = duckdb.connect()
    con.execute(DATA)
    con.execute("ALTER TABLE customer_segments ADD COLUMN w DOUBLE")
    con.execute("UPDATE customer_segments SET w = CASE WHEN customer_id = 2 THEN 1 ELSE 0.5 END")
    engine = Engine.from_file(path, con=con)
    got = engine.run({"measures": ["seen", "revenue"], "define": SEEN})
    assert list(got.rows) == [(3, 310)] and [n.code for n in got.notes] == ["DEFINED"]
    with pytest.raises(QueryError, match="count_distinct over the weighted bridge"):
        seen(engine, by=["segment"])
