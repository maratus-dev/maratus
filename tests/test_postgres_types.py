"""Columns of the types people give them in PostgreSQL, which the tests' own tables have not: an enum, a CHAR, a NUMERIC without a precision."""
from __future__ import annotations

import pytest
import yaml

from maratus import Engine, build

MODEL = """
name: enums
tables:
  owners: {key: owner}
entity: {table: owners, key: owner, anchor: joined}
facts:
  bills: {table: bills, date: d, entity: owner}
dimensions:
  status: {table: bills}
  currency: {table: bills}
measures:
  paid: {fact: bills, agg: sum, expr: amount}
"""


def test_the_filters_of_a_text_read_an_enum(con, backend):
    """Bills: paid 1.25 EUR, payable 10.5 USD, refused 100 USD."""
    if backend.name != "postgres":
        pytest.skip("PostgreSQL's types")
    con.execute("CREATE OR REPLACE TABLE pt_owners AS SELECT 1 AS owner, DATE '2026-01-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE pt_bills (owner INTEGER, d DATE, status VARCHAR, currency VARCHAR, amount DOUBLE)")
    con.execute("INSERT INTO pt_bills VALUES (1, DATE '2026-01-05', 'paid', 'EUR', 1.25), (1, DATE '2026-01-06', 'payable', 'USD', 10.5), (1, DATE '2026-01-07', 'refused', 'USD', 100)")
    tables = backend.load(["owners", "bills"], prefix="pt_")
    run = backend.other.con.execute
    run("DROP TYPE IF EXISTS bill_status CASCADE")
    run("CREATE TYPE bill_status AS ENUM ('refused', 'payable', 'paid')")
    run(f"ALTER TABLE {tables['bills']} ALTER status TYPE bill_status USING status::bill_status, ALTER currency TYPE CHAR(3), ALTER amount TYPE NUMERIC")
    engine = Engine(build(yaml.safe_load(MODEL)), tables, dialect="postgres")

    def paid(**filters: object) -> float:
        return float(backend.query(engine.compile({"measures": ["paid"], "filters": filters, "as_of": "2026-01-31"}).sql)[0][0])
    assert paid(status={"starts_with": "pa"}) == 11.75
    assert paid(status={"contains": "yab"}) == 10.5 and paid(status={"ends_with": "D", "case_sensitive": False}) == 101.25 and paid(status={"in": ["PAID"], "case_sensitive": False}) == 1.25
    assert paid(status=["paid"]) == 1.25 and paid(status={"not": ["paid"]}) == 110.5 and paid(currency="USD") == 110.5
