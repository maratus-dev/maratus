"""What an Ossie import reads now: a fact dated only through a date table, a self-relationship
and a second relationship to one dataset (roles made up with readable names and a note), and a composite key (stated as
a rule, never joined by one of its columns). The documents and data here are this suite's own; answers are compared with
SQL written by hand against the raw tables."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
import yaml

from maratus import Engine, build
from maratus.osi import from_osi, to_osi


def _same(engine: Engine, con: duckdb.DuckDBPyConnection, request: dict, reference: str) -> None:
    got = con.execute(engine.compile({"as_of": "2026-12-31", **request}).sql).fetchall()
    want = con.execute(reference).fetchall()
    got.sort(key=lambda r: repr(tuple(str(v) for v in r)))
    want.sort(key=lambda r: repr(tuple(str(v) for v in r)))
    assert len(got) == len(want) and got, f"rows: got {len(got)}, want {len(want)}"
    for g, w in zip(got, want):
        assert len(g) == len(w) and all(a == pytest.approx(b, rel=1e-9, abs=1e-9) if isinstance(a, (int, float)) else a == b
                                        for a, b in zip(g, w)), (g, w)


def test_a_fact_dated_only_through_a_date_table_is_undated():
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (id INT, sold_date_sk INT, amount DOUBLE)")
    con.execute("INSERT INTO sales VALUES (1, 20260105, 10), (2, 20260106, 20), (3, 20260202, 5)")
    con.execute("CREATE TABLE date_dim (d_date_sk INT, d_date DATE, d_year INT)")
    con.execute("INSERT INTO date_dim VALUES (20260105, DATE '2026-01-05', 2026), (20260106, DATE '2026-01-06', 2026), "
                "(20260202, DATE '2026-02-02', 2026)")
    doc = yaml.safe_load("""
version: 0.3.0.dev0
name: dated_through_a_table
datasets:
  - name: sales
    source: sales
    primary_key: [id]
    fields:
      - {name: id, expression: {sql: id}}
      - {name: sold_date, expression: {sql: sold_date_sk}}
      - {name: amount, expression: {sql: amount}}
    metrics:
      - {name: revenue, expression: {sql: SUM(amount)}}
  - name: date_dim
    source: date_dim
    primary_key: [d_date_sk]
    fields:
      - {name: d_date_sk, expression: {sql: d_date_sk}}
      - {name: d_date, expression: {sql: d_date}, dimension: {is_time: true}}
      - {name: d_year, expression: {sql: d_year}, dimension: {is_time: false}}
relationships:
  - {name: sales_date, from: sales, to: date_dim, from_columns: [sold_date], to_columns: [d_date_sk]}
""")
    read = from_osi(doc)
    assert read.model["facts"]["sales"] == {"table": "sales"}
    notes = "\n".join(read.notes)
    assert "sales has no time field of its own" in notes and "date_dim" in notes and "--date sales=COLUMN" in notes
    assert any("undated fact" in n for n in read.notes)
    engine = Engine(build(read.model), read.tables, con=con)
    _same(engine, con, {"measures": ["revenue"], "by": ["d_year"]},
          "SELECT d_year, sum(amount) FROM sales JOIN date_dim ON date_dim.d_date_sk = sales.sold_date_sk GROUP BY 1 ORDER BY 1")
    _same(engine, con, {"measures": ["revenue"]}, "SELECT sum(amount) FROM sales")
    dated = from_osi(doc, dates={"sales": "sold_date_sk"})
    assert dated.model["facts"]["sales"] == {"table": "sales", "date": "sold_date_sk"}


def test_a_self_relationship_becomes_a_role_with_a_readable_name():
    con = duckdb.connect()
    con.execute("CREATE TABLE employees (employee_id INT, manager_id INT, name VARCHAR, hired_date DATE, salary DOUBLE)")
    con.execute("INSERT INTO employees VALUES (1, NULL, 'boss', DATE '2025-01-01', 100), "
                "(2, 1, 'ann', DATE '2025-02-01', 50), (3, 2, 'bob', DATE '2025-03-01', 30)")
    doc = yaml.safe_load("""
version: 0.3.0.dev0
name: staff
datasets:
  - name: employees
    source: employees
    primary_key: [employee_id]
    fields:
      - {name: employee_id, expression: {sql: employee_id}}
      - {name: manager_id, expression: {sql: manager_id}}
      - {name: name, expression: {sql: name}, dimension: {is_time: false}}
      - {name: hired, expression: {sql: hired_date}, dimension: {is_time: true}}
      - {name: salary, expression: {sql: salary}}
    metrics:
      - {name: payroll, expression: {sql: SUM(salary)}}
relationships:
  - {name: employees_manager, from: employees, to: employees, from_columns: [manager_id], to_columns: [employee_id]}
""")
    read = from_osi(doc)
    assert read.tables == {}
    assert read.model["tables"]["employees"]["joins"] == {"employees_manager": "manager_id"}
    assert read.model["tables"]["employees_manager"] == {"table": "employees", "key": "employee_id"}
    assert any("relationship employees_manager" in n and "joins employees to itself" in n and "role employees_manager" in n
               for n in read.notes), read.notes
    engine = Engine(build(read.model), read.tables, con=con)
    _same(engine, con, {"measures": ["payroll"], "by": ["employees_manager__name"]}, """
        SELECT m.name, sum(e.salary) FROM employees e LEFT JOIN employees m ON m.employee_id = e.manager_id
        GROUP BY 1 ORDER BY 1 NULLS FIRST""")


def test_a_second_relationship_to_one_dataset_becomes_a_role():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders (order_id INT, ship_addr_id INT, bill_addr_id INT, amount DOUBLE, order_date DATE)")
    con.execute("INSERT INTO orders VALUES (10, 1, 2, 100, DATE '2026-01-02'), (11, 2, 3, 50, DATE '2026-01-03'), "
                "(12, 3, 1, 25, DATE '2026-01-04')")
    con.execute("CREATE TABLE addresses (id INT, city VARCHAR)")
    con.execute("INSERT INTO addresses VALUES (1, 'North'), (2, 'South'), (3, 'East')")
    doc = yaml.safe_load("""
version: 0.3.0.dev0
name: shipping
datasets:
  - name: orders
    source: orders
    primary_key: [order_id]
    fields:
      - {name: order_id, expression: {sql: order_id}}
      - {name: ship_addr, expression: {sql: ship_addr_id}}
      - {name: bill_addr, expression: {sql: bill_addr_id}}
      - {name: amount, expression: {sql: amount}}
      - {name: order_date, expression: {sql: order_date}, dimension: {is_time: true}}
    metrics:
      - {name: revenue, expression: {sql: SUM(amount)}}
  - name: addresses
    source: addresses
    primary_key: [id]
    fields:
      - {name: id, expression: {sql: id}}
      - {name: city, expression: {sql: city}, dimension: {is_time: false}}
relationships:
  - {name: orders_ship_address, from: orders, to: addresses, from_columns: [ship_addr], to_columns: [id]}
  - {name: orders_bill_address, from: orders, to: addresses, from_columns: [bill_addr], to_columns: [id]}
""")
    read = from_osi(doc)
    assert read.model["tables"]["orders"]["joins"] == {"addresses": "ship_addr_id", "orders_bill_address": "bill_addr_id"}
    assert read.model["tables"]["orders_bill_address"] == {"table": "addresses", "key": "id"}
    assert any("relationship orders_bill_address" in n and "second join" in n and "role orders_bill_address" in n
               for n in read.notes), read.notes
    engine = Engine(build(read.model), read.tables, con=con)
    _same(engine, con, {"measures": ["revenue"], "by": ["city"]}, """
        SELECT a.city, sum(o.amount) FROM orders o LEFT JOIN addresses a ON a.id = o.ship_addr_id GROUP BY 1 ORDER BY 1""")
    _same(engine, con, {"measures": ["revenue"], "by": ["orders_bill_address__city"]}, """
        SELECT a.city, sum(o.amount) FROM orders o
        LEFT JOIN addresses a ON a.id = o.bill_addr_id GROUP BY 1 ORDER BY 1""")


def test_a_composite_key_is_noted_and_no_relationship_onto_it_is_read():
    con = duckdb.connect()
    con.execute("CREATE TABLE regions (country VARCHAR, region_code VARCHAR, title VARCHAR)")
    con.execute("INSERT INTO regions VALUES ('DE', 'BY', 'Bavaria'), ('DE', 'BE', 'Berlin'), ('FR', 'IDF', 'Ile')")
    con.execute("CREATE TABLE sales (id INT, country VARCHAR, region_code VARCHAR, amount DOUBLE, sold_date DATE)")
    con.execute("INSERT INTO sales VALUES (1, 'DE', 'BY', 10, DATE '2026-01-02'), (2, 'DE', 'BE', 20, DATE '2026-01-03'), "
                "(3, 'FR', 'IDF', 5, DATE '2026-01-04')")
    doc = yaml.safe_load("""
version: 0.3.0.dev0
name: composite
datasets:
  - name: sales
    source: sales
    primary_key: [id]
    fields:
      - {name: id, expression: {sql: id}}
      - {name: region_code, expression: {sql: region_code}}
      - {name: amount, expression: {sql: amount}}
      - {name: sold_date, expression: {sql: sold_date}, dimension: {is_time: true}}
    metrics:
      - {name: revenue, expression: {sql: SUM(amount)}}
  - name: regions
    source: regions
    primary_key: [country, region_code]
    fields:
      - {name: country, expression: {sql: country}, dimension: {is_time: false}}
      - {name: region_code, expression: {sql: region_code}, dimension: {is_time: false}}
      - {name: title, expression: {sql: title}, dimension: {is_time: false}}
relationships:
  - {name: sales_regions, from: sales, to: regions, from_columns: [region_code], to_columns: [region_code]}
""")
    read = from_osi(doc)
    notes = "\n".join(read.notes)
    assert "dataset regions" in notes and "composite" in notes and "not read" in notes
    assert "relationship sales_regions" in notes and "composite" in notes
    assert not read.model["tables"]["sales"].get("joins")
    engine = Engine(build(read.model), read.tables, con=con)
    _same(engine, con, {"measures": ["revenue"]}, "SELECT sum(amount) FROM sales")
    assert any(n.code == "NO_LINK" for n in engine.compile(
        {"measures": ["revenue"], "by": ["title"], "as_of": "2026-12-31"}).notes)


ORDERS = {"name": "m", "tables": {"orders": {"key": "order_id"}}, "facts": {"orders": {"date": "order_day", "dates": {"refunded": "refund_day"}}},
          "dimensions": {"refund_day": {"table": "orders", "type": "date"}, "status": {"table": "orders"}},
          "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}}}
MONTHS = {"measures": ["revenue"], "by": ["month"], "as_of": "2026-03-01"}


def _orders():
    con = duckdb.connect()
    con.execute("CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-01-10', DATE '2026-02-05', 10, 'back'), "
                "(2, DATE '2026-02-10', NULL, 5, 'paid')) t(order_id, order_day, refund_day, amount, status)")
    return con


@pytest.mark.parametrize("dates", [{"refunded": "refund_day"}, {}])
def test_a_dimension_of_dates_goes_out_as_a_time_field_and_comes_back(dates):
    """`is_time: true` and `datatype: Date`; the fact's own date stays the first time field, by which the core's reader dates
    the rows: 10 in January and 5 in February, not 10 in February by the refund's day."""
    raw = copy.deepcopy(ORDERS)
    raw["facts"]["orders"]["dates"] = dates
    doc = to_osi(raw).document
    fields = {f["name"]: f for f in doc["datasets"][0]["fields"]}
    assert (fields["refund_day"]["datatype"], fields["refund_day"]["dimension"]) == ("Date", {"is_time": True})
    assert "datatype" not in fields["status"] and fields["status"]["dimension"] == {"is_time": False}
    back = from_osi(doc, extension=False)
    assert back.model["dimensions"]["refund_day"] == {"table": "orders", "type": "date"} and back.model["dimensions"]["status"] == {"table": "orders"}
    assert back.model["facts"]["orders"]["date"] == "order_day"
    con = _orders()
    engine = Engine(build(back.model))
    assert con.execute(engine.compile(MONTHS).sql).fetchall() == [(dt.date(2026, 1, 1), 10), (dt.date(2026, 2, 1), 5)]
    by_refund = {"measures": ["revenue"], "by": ["status"], "filters": {"refund_day": "2026-02-05"}, "as_of": "2026-03-01"}
    assert con.execute(engine.compile(by_refund).sql).fetchall() == [("back", 10)]


@pytest.mark.parametrize("date", ["order_day::date", None])
def test_a_dimension_of_dates_dates_no_rows_where_the_facts_date_is_no_column(date):
    """A date by SQL, or none: the format has no field to say it, and the refund's day must not stand for it."""
    raw = copy.deepcopy(ORDERS)
    raw["facts"]["orders"] = {"date": date, "dates": {"refunded": "refund_day"}} if date else {}
    back = from_osi(to_osi(raw).document, extension=False)
    assert "date" not in back.model["facts"]["orders"] and back.model["dimensions"]["refund_day"]["type"] == "date"
    assert any("undated" in n for n in back.notes)
