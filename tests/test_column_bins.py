"""Bins of a column (`bins` on a dimension of a table) and their labels (LookML's tier). The data is five orders counted
by hand: amounts 5, 10, 19.5, 100 and none."""
from __future__ import annotations

import functools
import math
import operator
from dataclasses import replace

import duckdb
import pytest
import yaml
from test_engine import read_xlsx

from maratus import Engine, ModelError, QueryError, build
from maratus.model.bin_labels import WidthLabels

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
    bad = [({"bins": {"width": 5}, "labels": ["a"]}, "integer or interval"), ({"labels": ["a"]}, "listed edges"),
           ({"bins": {"width": 2.5}, "labels": "integer"}, "whole width"), ({"bins": {"width": 5, "from": 0.5}, "labels": "integer"}, "whole width"),
           ({"bins": [0, 2.5], "labels": "integer"}, "whole edges"), ({"bins": [0, 10], "labels": ["a"]}, "one per edge"),
           ({"bins": [0, 10], "labels": ["a", "a"]}, "one per edge"), ({"bins": [0], "values": [1]}, "no values")]
    for spec, why in bad:
        with pytest.raises(ModelError, match=why):
            build(model({"d": {"table": "orders", "expr": "qty", **spec}}))


WIDE = {"spent": {"table": "orders", "expr": "amount", "bins": {"width": 50}, "labels": "integer"},
        "from_ten": {"table": "orders", "expr": "amount", "bins": {"width": 45, "from": 10}, "labels": "interval"},
        "tenth": {"table": "orders", "expr": "amount / 100", "bins": {"width": 0.1}, "labels": "interval"},
        "size": {"table": "orders", "expr": "qty", "bins": {"width": 1}, "labels": "integer"}}


def wide(query: dict):
    con = duckdb.connect()
    con.execute(ORDERS)
    return Engine(build(model(WIDE)), con=con).run(query)


def test_bins_of_one_width_are_named_by_their_edges():
    """Amounts 5, 10, 19.5 in the bin of 0, 100 in that of 100: "0-49" (the wrong label, "0-50", would hold the first value of the
    next bin) and "100-149"; the bins no row is in have no label in the answer, nor has the empty key of the total."""
    got = wide({"measures": ["n"], "by": ["spent"], "totals": True})
    assert [r[:2] for r in got.rows] == [(0, 3), (100, 1), (None, 1), (None, 5)]
    assert got.labels == {"spent": ((0, "0-49"), (100, "100-149"))}
    assert [line.split()[0] for line in got.text().splitlines()[2:4]] == ["0-49", "100-149"]
    assert got.to_dict()["columns"][0]["labels"] == [{"value": 0, "label": "0-49"}, {"value": 100, "label": "100-149"}]
    assert dict(wide({"measures": ["n"], "by": ["size"]}).labels["size"]) == {-1: "-1", 0: "0", 9: "9", 10: "10", 100: "100"}


def test_the_ends_of_a_bin_of_one_width_are_the_decimals_people_write():
    """From 10 by 45: <10, [10, 55), [100, 145). By 0.1: 0.05, 0.1 and 0.195 in [0, 0.1) and [0.1, 0.2), 1 in [1, 1.1), never 0.30000000000000004."""
    got = wide({"measures": ["n"], "by": ["from_ten"]})
    assert [t for _, t in got.labels["from_ten"]] == ["<10", "[10, 55)", "[100, 145)"] and got.rows[0] == (-math.inf, 1)
    assert [t for _, t in wide({"measures": ["n"], "by": ["tenth"]}).labels["tenth"]] == ["[0, 0.1)", "[0.1, 0.2)", "[1, 1.1)"]
    third = WidthLabels(0.1, None, "interval")
    assert third.label(3 * 0.1) == "[0.3, 0.4)"


def test_a_filter_refuses_the_label_of_a_bin_of_one_width():
    assert wide({"measures": ["n"], "filters": {"spent": [0]}}).rows == ((3,),)
    for name, label, why in (("spent", "100-149", "lower edge, 100"), ("from_ten", "[55, 100)", "lower edge, 55"), ("from_ten", "<10", "lt the first edge")):
        with pytest.raises(QueryError, match=why):
            wide({"measures": ["n"], "filters": {name: label}})


def test_a_workbook_with_more_labels_than_excel_has_formats_shows_the_edges(tmp_path):
    """Excel opens a workbook of more than some 200 formats of its own as damaged: with 300 bins the cells hold the edges as numbers."""
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT range AS order_id, DATE '2026-01-01' AS ordered, range * 50.0 AS amount, 1 AS qty FROM range(300)")
    got = Engine(build(model(WIDE)), con=con).run({"measures": ["n"], "by": ["spent"]})
    got.to_xlsx(tmp_path / "many.xlsx")
    few = replace(got, rows=got.rows[:200], labels={"spent": got.labels["spent"][:200]})
    few.to_xlsx(tmp_path / "few.xlsx")
    many, some = read_xlsx(tmp_path / "many.xlsx")["answer"], read_xlsx(tmp_path / "few.xlsx")["answer"]
    assert len(got.labels["spent"]) == 300 and many[2][0][:2] == (50.0, "") and some[2][0][:2] == (50.0, '"50-99"')


TENTHS = [k / 10 for k in range(1, 11)]             # 0.1 ... 1.0


def in_bins(bins: object, values: list[float], kind: str = "DOUBLE", **request: object):
    con = duckdb.connect()
    con.execute(f"CREATE TABLE orders (order_id INTEGER, ordered DATE, amount {kind})")
    con.executemany("INSERT INTO orders VALUES (?, DATE '2026-01-01', ?)", list(enumerate(values)))
    return Engine(build(model({"b": {"table": "orders", "expr": "amount", "bins": bins}})), con=con).run({"measures": ["n"], **request})


def test_a_value_on_an_edge_of_a_fractional_width_is_in_its_bin():
    """0.1 to 1.0 by 0.1, and the same below 0: a bin each. The doubles divided put 0.3 into the bin of 0.2 (0.3 / 0.1 = 2.9999999999999996) with 0.6, 0.7: eight of ten bins, two of them with
    two values. Each edge is the double people write, so a filter by 0.3 finds it (3 * 0.1 is 0.30000000000000004)."""
    for sign in (1, -1):
        values = sorted(sign * x for x in TENTHS)
        assert in_bins({"width": 0.1}, values, by=["b"]).rows == tuple((x, 1) for x in values)
        assert in_bins({"width": 0.1}, values, "DECIMAL(9, 1)", by=["b"]).rows == tuple((x, 1) for x in values)
    assert in_bins({"width": 0.1}, TENTHS, filters={"b": [0.3, 0.6, 0.7]}).rows == ((3,),)
    assert in_bins({"width": 0.1, "from": 0.1}, [0.05, 0.1, 0.3, 0.35, 0.8], by=["b"]).rows == ((-math.inf, 1), (0.1, 1), (0.3, 2), (0.8, 1))
    assert in_bins({"width": 0.1}, [0.29999, -0.05], by=["b"]).rows == ((-0.1, 1), (0.2, 1))


def test_a_sum_a_last_digit_below_an_edge_is_on_it():
    """0.1 added ten times is 0.9999999999999999, and 0.7 + 0.1 is 0.7999999999999999: people see 1 and 0.8. By a width of 0.1 and of 1, from a first edge and between listed ones."""
    one, eight = functools.reduce(operator.add, [0.1] * 10), 0.7 + 0.1        # Python's sum() mends the last digits
    assert one < 1 and eight < 0.8
    assert in_bins({"width": 0.1}, [one, eight], by=["b"]).rows == ((0.8, 1), (1.0, 1))
    assert in_bins({"width": 1}, [one, eight], by=["b"]).rows == ((0, 1), (1, 1))
    assert in_bins({"width": 5, "from": 1}, [one, eight], by=["b"]).rows == ((-math.inf, 1), (1.0, 1))
    assert in_bins([0.8, 1], [one, eight, 0.79], by=["b"]).rows == ((-math.inf, 1), (0.8, 1), (1.0, 1))


def test_a_value_a_cent_below_a_wide_bin_stays_below():
    """The tolerance is of the value's last digits, not of the bin: 99,999.99 is 0.0000001 of the width below 100,000, and 4,999,999 as little below 5,000,000."""
    assert in_bins({"width": 100_000}, [99_999.99, 100_000], by=["b"]).rows == ((0, 1), (100_000, 1))
    assert in_bins({"width": 5_000_000}, [4_999_999, 5_000_000], "BIGINT", by=["b"]).rows == ((0, 1), (5_000_000, 1))
    assert in_bins([0, 100_000], [99_999.99, 100_000], by=["b"]).rows == ((0.0, 1), (100_000.0, 1))
    assert in_bins([0, 1e-8, 3e-8], [0.9e-8, 1e-8, 3e-8], by=["b"]).rows == ((0.0, 1), (1e-8, 1), (3e-8, 1))
