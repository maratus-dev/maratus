"""A part of an answer without rows has keys of the type its rows would have: the small groups (`min_group`), told by a measure with no
link to a breakdown by a number, were none of type text, and PostgreSQL, Trino and pg_duckdb join no text to a number."""
from __future__ import annotations

import yaml

from maratus import Engine, build

MODEL = """
name: rooms
tables:
  guests: {key: guest}
entity: {table: guests, key: guest, anchor: joined}
facts:
  visits: {table: visits, date: d, entity: guest}
  sales: {table: sales, date: d, entity: guest}
dimensions:
  room: {table: visits}
measures:
  hours: {fact: visits, agg: sum, expr: hours}
  sold: {fact: sales, agg: count}
min_group: "sold >= 2"
"""


def test_the_small_groups_of_a_number_no_row_tells(con, backend):
    """Sales have no link to a room, so no room is known to be small: rooms 1 and 2 are shown as they are, 10 + 5 and 20 hours, `sold` empty."""
    con.execute("CREATE OR REPLACE TABLE ek_guests AS SELECT 1 AS guest, DATE '2026-01-01' AS joined")
    con.execute("CREATE OR REPLACE TABLE ek_visits (guest INTEGER, d DATE, room BIGINT, hours DOUBLE)")
    con.execute("INSERT INTO ek_visits VALUES (1, DATE '2026-01-05', 1, 10), (1, DATE '2026-01-06', 1, 5), (1, DATE '2026-01-07', 2, 20)")
    con.execute("CREATE OR REPLACE TABLE ek_sales AS SELECT 1 AS guest, DATE '2026-01-05' AS d")
    names = ["guests", "visits", "sales"]
    tables = backend.load(names, prefix="ek_") or {n: f"ek_{n}" for n in names}
    c = Engine(build(yaml.safe_load(MODEL)), tables, dialect=backend.name).compile({"measures": ["hours", "sold"], "by": ["room"], "as_of": "2026-01-31"})
    assert sorted(tuple(r) for r in backend.query(c.sql)) == [(1, 15, None, False), (2, 20, None, False)]
