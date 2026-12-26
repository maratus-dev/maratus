"""A constant with a fraction below zero keeps its digits on every database. pg_duckdb read -0.1238 as a DECIMAL(18, 3), -0.124
(PostgreSQL makes one constant of the sign and the number and hands it on as '-0.1238'::numeric). Each request has a row that
lies between the two readings. The rows, a value and the amount of each: -0.1239, 10; -0.1235, 100; 0.5, 1000."""
from __future__ import annotations

import pytest
import sqlglot
import yaml

from maratus import Engine, build
from maratus.dialect import dialect

MODEL = """
name: below
tables:
  owners: {key: owner}
entity: {table: owners, key: owner, anchor: joined}
facts:
  marks: {table: marks, date: d, entity: owner}
dimensions:
  value: {table: marks}
  low: {table: marks, expr: "value < -0.1238"}
measures:
  n: {fact: marks, agg: sum, expr: amount}
  scaled: {fact: marks, agg: sum, expr: "amount * -0.12345"}
  above: {fact: marks, agg: sum, expr: amount, where: "value > -0.1238"}
  least: {fact: marks, agg: min, expr: value}
  as_number: {fact: marks, agg: sum, expr: "CAST(value AS NUMERIC)"}
  rounded: {fact: marks, agg: min, expr: "round(value, 5)"}
modifiers:
  high: {where: "{value} > -0.1238"}
  higher: {filters: {value: {gt: -0.1238}}}
"""


@pytest.fixture()
def ask(con, backend):
    con.execute("CREATE OR REPLACE TABLE bz_owners AS SELECT 1 AS owner, DATE '2026-01-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE bz_marks (owner INTEGER, d DATE, value DOUBLE, amount DOUBLE)")
    con.execute("INSERT INTO bz_marks VALUES (1, DATE '2026-01-05', -0.1239, 10), (1, DATE '2026-01-06', -0.1235, 100), (1, DATE '2026-01-07', 0.5, 1000)")
    tables = backend.load(["owners", "marks"], prefix="bz_") or {"owners": "bz_owners", "marks": "bz_marks"}
    engine = Engine(build(yaml.safe_load(MODEL)), tables, dialect=backend.name)

    def run(request: dict) -> list:
        return [tuple(r) for r in backend.query(engine.compile({"as_of": "2026-01-31", **request}).sql)]
    return run


def test_in_a_formula_and_in_the_model_s_sql(ask):
    # 1110 * -0.12345 = -137.0295; with -0.123 it is -136.53
    assert ask({"measures": ["f", "scaled"], "formulas": {"f": "n * -0.12345"}})[0] == pytest.approx((-137.0295, -137.0295), rel=1e-12)
    assert ask({"measures": ["f"], "formulas": {"f": "n * -0.00012"}})[0] == pytest.approx((-0.1332,), rel=1e-12)       # -0.000 is 0


def test_in_every_condition(ask):
    # above -0.1238: the rows of 100 and 1000; above -0.124 the row of 10 too
    assert ask({"measures": ["above", "n@high", "n@higher"]}) == [(1100, 1100, 1100)]
    assert ask({"measures": ["n"], "filters": {"value": {"gt": -0.1238}}}) == [(1100,)]
    assert ask({"measures": ["n"], "filters": {"value": [-0.1239, -0.124]}}) == [(10,)]
    assert ask({"measures": ["n"], "filters": {"value": {"between": [-0.1238, -0.1234]}}}) == [(100,)]
    assert sorted(ask({"measures": ["n"], "by": ["low"]})) == [(False, 1100), (True, 10)]
    assert sorted(r[1] for r in ask({"measures": ["least"], "by": ["day"], "having": {"least": {"gt": -0.1238}}})) == [-0.1235, 0.5]


def test_a_number_without_a_precision_is_duckdb_s(ask):
    """CAST(x AS NUMERIC) in a model is DuckDB's DECIMAL(18, 3) wherever it runs: -0.124 - 0.124 (the half away from zero) + 0.5; and the engine's own
    rounding has all the places it needs."""
    [(total, least)] = ask({"measures": ["as_number", "rounded"]})
    assert (float(total), float(least)) == pytest.approx((0.252, -0.1239), abs=1e-12)


@pytest.mark.parametrize("text, written", [("-1.6448536", "DECIMAL(8, 7)"), ("-0.00012", "DECIMAL(5, 5)"), ("-(12.5)", "DECIMAL(3, 1)"), ("-0.0", "DECIMAL(1, 1)"),
                                           ("-1e-7", "DOUBLE PRECISION"), ("-0." + "1" * 39, "DOUBLE PRECISION"), ("-5", None), ("5 - 0.25", None)])
def test_pg_duckdb_reads_the_type_duckdb_gives_the_literal(text, written):
    sql = dialect("pg_duckdb").finish(sqlglot.parse_one(f"SELECT {text} AS x", read="duckdb"))
    assert (f" AS {written}) AS x" in sql) if written else sql == f"SELECT {text} AS x"
