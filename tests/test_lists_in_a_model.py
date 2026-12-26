"""A list of values in the model's own SQL (`kind IN ('cash', 'card')`), read by several parts of one statement: pg_duckdb 1.2.2 fails
on it ("Invalid Filter: __internal_tablefilter_optional ..."), so its statement has equalities."""
from __future__ import annotations

import yaml

from maratus import Engine, build

MODEL = """
name: lists
tables:
  owners: {key: owner}
entity: {table: owners, key: owner, anchor: joined}
facts:
  moves: {table: moves, date: d, entity: owner}
dimensions:
  kind: {table: moves}
measures:
  taken: {fact: moves, agg: sum, expr: amount, where: "kind IN ('cash', 'card')"}
  other: {fact: moves, agg: sum, expr: amount, where: "kind NOT IN ('cash', 'card')"}
modifiers:
  by_card: {filters: {kind: [card]}}
"""


def test_two_parts_read_the_list(con, backend):
    # January: cash 1, card 10, in 100, one of no kind; February: card 1000
    con.execute("CREATE OR REPLACE TABLE lm_owners AS SELECT 1 AS owner, DATE '2026-01-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE lm_moves (owner INTEGER, d DATE, kind VARCHAR, amount DOUBLE)")
    con.execute("INSERT INTO lm_moves VALUES (1, DATE '2026-01-05', 'cash', 1), (1, DATE '2026-01-06', 'card', 10), (1, DATE '2026-01-07', 'in', 100), "
                "(1, DATE '2026-01-08', NULL, 5), (1, DATE '2026-02-07', 'card', 1000)")
    tables = backend.load(["owners", "moves"], prefix="lm_") or {"owners": "lm_owners", "moves": "lm_moves"}
    sql = Engine(build(yaml.safe_load(MODEL)), tables, dialect=backend.name).compile({"measures": ["taken", "taken@by_card", "other"], "by": ["month"], "as_of": "2026-02-28"}).sql
    assert [tuple(r[1:]) for r in backend.query(sql)] == [(11, 10, 100), (1000, 1000, 0)]


def test_pg_duckdb_is_given_no_list():
    sql = Engine(build(yaml.safe_load(MODEL)), dialect="pg_duckdb").compile({"measures": ["taken", "other"], "filters": {"kind": ["cash", "in"]}}).sql
    assert " IN (" not in sql and "kind = 'cash' OR" in sql and "NOT (" in sql
