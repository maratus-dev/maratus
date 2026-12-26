"""Calendar keys in `filters` (SEMANTICS section 5): a row is kept by the period of its own date."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
import yaml
from conftest import MODEL as SHOP

from maratus import Engine, QueryError, build, compile_query, load, rollup_sql

# Counted by hand. January 10 and 2025-03-15 tell a month of one year from a month of any year; February tells a list from a range.
SALES = [(1, "2026-01-10", 10), (2, "2026-02-05", 100), (3, "2026-02-20", 200), (4, "2026-03-31", 40), (5, "2026-04-01", 1000), (6, "2025-03-15", 7)]
MODEL = """
tables: {sales: {key: id}}
facts: {sales: {table: sales, date: d}}
measures: {revenue: {fact: sales, agg: sum, expr: amount}}
"""


@pytest.fixture(scope="module")
def engine(tmp_path_factory):
    path = tmp_path_factory.mktemp("calendar") / "m.yaml"
    path.write_text(MODEL, encoding="utf-8")
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (id INTEGER, d DATE, amount INTEGER)")
    con.executemany("INSERT INTO sales VALUES (?, ?, ?)", SALES)
    return Engine(load(path), con=con)


def _total(engine, filters):
    return engine.run({"measures": ["revenue"], "filters": filters, "as_of": "2026-04-30"}).rows[0][0]


@pytest.mark.parametrize("filters, want", [
    ({"month": ["2026-01", "2026-03"]}, 50),                    # not 350 (January to March), not 57 (March of any year)
    ({"month": {"between": ["2026-01", "2026-03-01"]}}, 350),
    ({"month": {"not": "this month"}}, 357),                    # as of 30 April: all but April
    ({"month": "last 2 months"}, 1040),                         # April is complete on its 30th: March and April
    ({"month": {"gt": "2026-02"}}, 1040),
    ({"quarter": "2026-Q1"}, 350),
    ({"year": 2026}, 1350),
    ({"year": {"in": ["2025"]}}, 7),
    ({"week": "2026-03-30"}, 1040),                             # the Monday week of 31 March holds 1 April
    ({"day": ["2026-02-05", "2026-04-01"]}, 1100),
    ({"month": "2026-03", "month_of_year": 3}, 40),
])
def test_a_period_of_the_rows_date(engine, filters, want):
    assert _total(engine, filters) == want


def test_a_shifted_measure_is_cut_by_the_date_it_is_moved_to(engine):
    """March's row holds February's sales beside it: the filter is on the month of the answer's row, as month_of_year."""
    got = engine.run({"measures": ["revenue", "revenue@shift(-1, month)"], "by": ["month"], "filters": {"month": "2026-03"}, "as_of": "2026-04-30"})
    assert list(got.rows) == [(dt.date(2026, 3, 1), 40, 300)]


def test_fill_adds_only_the_periods_kept(engine):
    got = engine.run({"measures": ["revenue"], "by": ["month"], "period": ["2026-01-01", "2026-04-30"], "filters": {"month": ["2026-01", "2026-03"]},
                      "as_of": "2026-04-30"})
    assert [(r[0].month, r[1]) for r in got.rows] == [(1, 10), (3, 40)]


@pytest.mark.parametrize("filters", [
    {"month": "2026-03-15"}, {"month": "March"}, {"month": "2026-13"}, {"month": "last 2 quarters"}, {"month": {"between": ["2026-03", "2026-01"]}},
    {"month": {"gt": "this month"}}, {"month": {"starts_with": "2026"}}, {"month": 3}, {"fiscal_year": "2026-01-01"},
])
def test_what_is_no_period_is_refused(engine, filters):
    with pytest.raises(QueryError):
        _total(engine, filters)


def test_it_compiles_on_the_seven_dialects(engine):
    request = {"measures": ["revenue", "revenue@shift(-1, month)"], "by": ["month"], "filters": {"month": ["2026-01", "2026-03"], "week": {"not": "this week"}},
               "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30"}
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        assert compile_query(engine.model, request, dialect=dialect).sql


def test_a_state_under_it_is_refused(con):
    """A state is read on days of a period, not cut by the rows' dates: refused with the reason."""
    with pytest.raises(QueryError, match="cuts rows by their date"):
        Engine(load(SHOP), con=con).run({"measures": ["subscribers"], "by": ["month"], "filters": {"month": "2026-02"}, "as_of": "2026-04-01"})


def test_rollups_answer_as_the_rows_do(con):
    """A month and a quarter filter are made of the days (and months) a rollup holds; a week is not made of months."""
    raw = yaml.safe_load(SHOP.read_text(encoding="utf-8"))
    raw["rollups"] = {"orders_by_month": {"measures": ["revenue", "orders"], "dimensions": ["channel"], "grain": "month"}}
    m = build(raw)
    con.execute(f"CREATE OR REPLACE TABLE cf_orders_by_month AS {rollup_sql(m, 'orders_by_month', '2026-06-30')}")
    built, tables = {"orders_by_month": "2026-06-30"}, {m.rollups["orders_by_month"].table: "cf_orders_by_month"}
    for filters, read in [({"month": ["2026-01", "2026-03"]}, ["orders_by_month"]), ({"quarter": "2026-Q1"}, ["orders_by_month"]),
                          ({"week": "2026-03-02"}, [])]:
        query = {"measures": ["orders"], "by": ["channel"], "filters": filters, "as_of": "2026-04-30"}
        c = compile_query(m, query, tables, "duckdb", built)
        assert [u.rollup for u in c.rollups if u.verdict == "read"] == read, c.rollups
        assert sorted(con.execute(c.sql).fetchall(), key=repr) == sorted(con.execute(compile_query(m, query, {}, "duckdb").sql).fetchall(), key=repr)
