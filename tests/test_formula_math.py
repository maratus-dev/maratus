"""power, sqrt, ln, exp and text in a request's formula (SEMANTICS section 3): outside its domain a function is empty, a CASE of
words is a label. Counted by hand.

    town   amounts   revenue  orders
    ash    10, 20    30       2
    birch  30        30       1
    cedar  5, 5, 5   15       3
    dune   30        30       1
    elm    50        50       1
"""
from __future__ import annotations

import math

import pytest
import yaml

from maratus import Engine, QueryError, build

SALES = [("ash", 10), ("ash", 20), ("birch", 30), ("cedar", 5), ("cedar", 5), ("cedar", 5), ("dune", 30), ("elm", 50)]
RAW = """
name: towns
tables: {sales: {key: id}}
entity: {table: sales, key: id, anchor: day}
facts: {sales: {date: day, time: day, entity: id}}
dimensions: {town: {table: sales}}
measures:
  revenue: {fact: sales, agg: sum, expr: amount}
  orders: {fact: sales, agg: count}
"""
ASKED = {"as_of": "2026-03-31", "fill": False, "by": ["town"], "sort": ["town", "asc"]}
SIZE = "CASE WHEN revenue >= 30 THEN CASE WHEN orders = 1 THEN 'one big' ELSE 'several' END ELSE 'small' END"
MATH = {
    "root": "sqrt(revenue - 30)",                  # cedar: below 0, empty (not an error, not sqrt(15))
    "log": "ln(revenue - 15)",                     # cedar: ln(0), empty
    "half": "power(revenue - 30, 0.5)",            # cedar: a negative number to a fraction, empty
    "inverse": "power(revenue - 30, -1)",          # ash, birch, dune: 0 to -1, empty
    "mixed": "power(revenue - 30, orders - 2)",      # birch, dune: 0 to -1, empty; cedar: -15 to 1 stays
    "huge": "exp(revenue * 100)",                  # past a DOUBLE: empty
    "one": "exp(orders - orders)",
}
R20 = math.sqrt(20)
EXPECTED = {
    "ash": (0.0, math.log(15), 0.0, None, 1.0, None, 1.0),
    "birch": (0.0, math.log(15), 0.0, None, None, None, 1.0),
    "cedar": (None, None, None, -1 / 15, -15.0, None, 1.0),
    "dune": (0.0, math.log(15), 0.0, None, None, None, 1.0),
    "elm": (R20, math.log(35), R20, 0.05, 0.05, None, 1.0),
}


def model():
    return build(yaml.safe_load(RAW))


@pytest.fixture(scope="module")
def towns(con, backend):
    con.execute("CREATE OR REPLACE TABLE fm_sales (id INTEGER, day TIMESTAMP, town VARCHAR, amount INTEGER)")
    con.execute("INSERT INTO fm_sales VALUES " + ", ".join(f"({i}, TIMESTAMP '2026-03-01 10:00:00', '{t}', {a})" for i, (t, a) in enumerate(SALES)))
    engine = Engine(model(), backend.load(["sales"], prefix="fm_"), dialect=backend.name)

    def ask(request: dict) -> list[tuple]:
        return [tuple(r) for r in backend.query(engine.compile({**ASKED, **request}).sql)]
    return ask


def test_outside_its_domain_a_function_is_empty(towns):
    got = {r[0]: r[1:] for r in towns({"formulas": MATH, "measures": list(MATH)})}
    assert got.keys() == EXPECTED.keys()
    for town, want in EXPECTED.items():
        for value, expected in zip(got[town], want, strict=True):
            assert (value is None) == (expected is None), (town, got[town])
            assert value is None or float(value) == pytest.approx(expected), (town, got[town])


def test_a_case_of_words_is_a_column_of_text(towns):
    quoted = "it's a \\ {x} __ref0 revenue"                  # a word is a word: nothing inside it is read
    odd = towns({"formulas": {"f": f"CASE WHEN revenue > 40 THEN '{quoted.replace(chr(39), chr(39) * 2)}' END"}, "measures": ["f"]})
    assert [r[1] for r in odd] == [None, None, None, None, quoted]
    q = {"formulas": {"size": SIZE, "same": "size"}, "measures": ["size", "same"]}
    rows = towns(q)
    assert [(r[0], r[1]) for r in rows] == [("ash", "several"), ("birch", "one big"), ("cedar", "small"), ("dune", "one big"), ("elm", "one big")]
    assert all(r[1] == r[2] for r in rows)
    assert [r[0] for r in towns({**q, "having": {"size": ["one big"]}})] == ["birch", "dune", "elm"]
    assert [r[0] for r in towns({**q, "having": {"size": {"not": ["one big"]}}})] == ["ash", "cedar"]
    assert [r[0] for r in towns({**q, "sort": [["size", "asc"], ["town", "desc"]]})] == ["elm", "dune", "birch", "ash", "cedar"]
    total = towns({**q, "totals": True})
    assert [r[1] for r in total if r[0] is None] == ["several"]      # computed over the total's revenue 155 and 8 orders


@pytest.mark.parametrize("request_, says", [
    ({"formulas": {"f": "CASE WHEN revenue > 1 THEN 'a' ELSE 0 END"}}, "one branch is text and another is a number"),
    ({"formulas": {"f": "coalesce(CASE WHEN revenue > 1 THEN 'a' END, 'b')"}}, "text only as its branches"),
    ({"formulas": {"f": "CASE WHEN revenue = 'a' THEN 1 END"}}, "text only as its branches"),
    ({"formulas": {"s": SIZE, "f": "rank(s)"}}, "s is text"),
    ({"formulas": {"f": SIZE}, "measures": ["f@delta(-1, month)"]}, "is text, and a share"),
    ({"formulas": {"f": SIZE}, "having": {"f": {"gt": "a"}}}, "gt does not apply"),
    ({"formulas": {"f": SIZE}, "having": {"f": [1]}}, "lists words"),
    ({"formulas": {"f": SIZE}, "intervals": True}, "is text, and has no interval"),
    ({"formulas": {"f": "sqrt(sqrt(sqrt(sqrt(sqrt(revenue)))))"}}, "inside each other"),
    ({"formulas": {"a": "power(revenue, revenue) + power(revenue, revenue)", "b": "power(a, a)", "c": "power(b, b)", "d": "power(c, c)",
                   "f": "power(d, d)"}}, "reads at most"),
])
def test_refused(request_, says):
    with pytest.raises(QueryError, match=says):
        Engine(model(), dialect="duckdb").compile({**ASKED, "measures": ["f"], **request_})


def test_compiles_for_every_database():
    q = {"formulas": {**MATH, "size": SIZE}, "measures": [*MATH, "size"], "having": {"size": ["small"]}, "totals": True}
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(model(), dialect=dialect).compile({**ASKED, **q}).sql
        assert "SQRT" in sql.upper() and "'ONE BIG'" in sql.upper(), dialect
