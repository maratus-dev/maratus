"""Bins of a column (`bins` on a dimension of a table) and their labels (LookML's tier). The data is five orders counted
by hand: amounts 5, 10, 19.5, 100 and none."""
from __future__ import annotations

import math

import duckdb
import pytest
import yaml

from maratus import Engine, ModelError, QueryError, build

ORDERS = """CREATE TABLE orders (order_id INTEGER, ordered DATE, amount DOUBLE, qty INTEGER);
INSERT INTO orders VALUES (1, DATE '2026-01-01', 5, -1), (2, DATE '2026-01-01', 10, 0), (3, DATE '2026-01-02', 19.5, 9),
(4, DATE '2026-01-02', 100, 10), (5, DATE '2026-01-03', NULL, 100)"""
BINS = [10, 20, 100]
DIMS = {"price_band": {"table": "orders", "expr": "amount", "bins": BINS, "labels": "interval"},
        "size": {"table": "orders", "expr": "qty", "bins": [0, 1, 10, 100], "labels": "integer"},
        "named": {"table": "orders", "expr": "qty", "bins": [0, 10], "labels": ["small", "large"]},
        "by_fifty": {"table": "orders", "expr": "amount", "bins": {"width": 50}}}


def model(dims: dict = DIMS) -> dict:
    return {"name": "m", "tables": {"orders": {"key": "order_id"}}, "facts": {"orders": {"table": "orders", "date": "ordered"}},
            "measures": {"n": {"fact": "orders", "agg": "count"}}, "dimensions": yaml.safe_load(yaml.safe_dump(dims))}


def answer(query: dict):
    con = duckdb.connect()
    con.execute(ORDERS)
    return Engine(build(model()), con=con).run(query)


def test_a_column_in_bins_counted_by_hand():
    """Lower edge in, upper out: 10 and 19.5 are in the bin of 10, 100 in the last; 5 is below the first edge; no amount,
    no bin. The wrong answer: an upper edge included puts 10 with 5."""
    got = answer({"measures": ["n"], "by": ["price_band"]})
    assert list(got.rows) == [(-math.inf, 1), (10.0, 2), (100.0, 1), (None, 1)]
    assert [t for _, t in got.labels["price_band"]] == ["<10", "[10, 20)", "[20, 100)", ">=100"]
    assert [line.split()[0] for line in got.text().splitlines()[2:5]] == ["<10", "[10,", ">=100"]
    assert got.to_dict()["columns"][0]["labels"][0] == {"value": "-Infinity", "label": "<10"}


def test_made_and_written_labels_sorted_by_the_edge():
    """qty -1, 0, 9, 10, 100: the labels of whole values "<0", "0", "1-9", "10-99", "100+", in the edges' order (by the
    text "10-99" would come before "100+" and after "1-9" only by chance)."""
    got = answer({"measures": ["n"], "by": ["size"]})
    assert list(got.rows) == [(-math.inf, 1), (0.0, 1), (1.0, 1), (10.0, 1), (100.0, 1)]
    assert [dict(got.labels["size"])[v] for v, _ in got.rows] == ["<0", "0", "1-9", "10-99", "100+"]
    named = answer({"measures": ["n"], "by": ["named"]})
    assert [(dict(named.labels["named"])[v], c) for v, c in named.rows] == [("<0", 1), ("small", 2), ("large", 2)]
    assert list(answer({"measures": ["n"], "by": ["by_fifty"]}).rows) == [(0.0, 3), (100.0, 1), (None, 1)]


def test_a_filter_takes_the_edge_and_refuses_the_label():
    assert list(answer({"measures": ["n"], "filters": {"size": [1, 10]}}).rows) == [(2,)]
    assert list(answer({"measures": ["n"], "by": ["price_band"], "filters": {"price_band": {"gt": 10}}}).rows) == [(100.0, 1)]
    with pytest.raises(QueryError, match="lower edge, 10"):
        answer({"measures": ["n"], "filters": {"size": "10-99"}})


def test_totals_and_a_date_with_bins():
    """A total row has no bin (an empty key of the bins' own type), on every dialect."""
    query = {"measures": ["n"], "by": ["day", "price_band"], "totals": True}
    assert answer(query).rows[-1][1:3] == (None, 5)
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        assert Engine(build(model()), dialect=dialect).sql(query)


def test_labels_are_checked_at_load():
    bad = [({"bins": {"width": 5}, "labels": "integer"}, "listed edges"), ({"labels": ["a"]}, "listed edges"),
           ({"bins": [0, 2.5], "labels": "integer"}, "whole edges"), ({"bins": [0, 10], "labels": ["a"]}, "one per edge"),
           ({"bins": [0, 10], "labels": ["a", "a"]}, "one per edge"), ({"bins": [0], "values": [1]}, "no values")]
    for spec, why in bad:
        with pytest.raises(ModelError, match=why):
            build(model({"d": {"table": "orders", "expr": "qty", **spec}}))
