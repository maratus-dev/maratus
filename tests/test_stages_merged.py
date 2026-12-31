"""A row held in two stages of its customer counts once where the stages are put together (31 Dec 2026): in the totals row of the rows shown, and in the row of the rest
(`others`). Until then a state read `touching` with `count` or `sum` counted it once a stage: 278 memberships for 164 on the shop.

Three memberships as of 15 March, the stage of each day by the month of the customer's first order:
- 1, first order 10 January, held from 10 January on: new in January, returning from February;
- 2, first order 5 February, held from 20 January on: without a stage up to 4 February, new, returning in March;
- 3, first order 3 January, held 3 to 19 January: new.
So 1 without a stage, 3 new, 2 returning, and 3 memberships in all; fees 10 + 20 + 40 = 70, of the new 70, of the returning 30, without a stage 20."""
from __future__ import annotations

import duckdb
import pytest

from maratus import Engine

MODEL = {
    "entity": {"table": "customers", "key": "customer_id", "anchor": "first_order"},
    "facts": {"held": {"table": "memberships", "from": "since", "to": "until", "entity": "customer_id"}},
    "measures": {"memberships": {"fact": "held", "agg": "count", "read": "touching"}, "fees": {"fact": "held", "agg": "sum", "expr": "fee", "read": "touching"},
                 "holders": {"fact": "held", "agg": "count_distinct", "expr": "customer_id", "read": "touching"}},
}
ASK = {"measures": ["memberships", "fees", "holders"], "by": ["stage_month"], "as_of": "2026-03-15"}


@pytest.fixture(scope="module")
def engine():
    con = duckdb.connect()
    con.execute("""
        CREATE TABLE customers (customer_id INT, first_order DATE);
        CREATE TABLE memberships (customer_id INT, since DATE, until DATE, fee INT);
        INSERT INTO customers VALUES (1, '2026-01-10'), (2, '2026-02-05'), (3, '2026-01-03');
        INSERT INTO memberships VALUES (1, '2026-01-10', NULL, 10), (2, '2026-01-20', NULL, 20), (3, '2026-01-03', '2026-01-20', 40)""")
    yield Engine.from_dict(MODEL, con=con)
    con.close()


def rows(result) -> list[tuple]:
    return [tuple(None if v is None else v if isinstance(v, (str, bool)) else int(v) for v in r) for r in result.rows]


EVERY = [("new", 3, 70, 3, False), ("returning", 2, 30, 2, False), (None, 1, 20, 1, False), (None, 3, 70, 3, True)]


@pytest.mark.parametrize("totals", [True, "shown"])
def test_the_total_counts_a_membership_once(engine, totals):
    assert rows(engine.run({**ASK, "totals": totals, "limit": 10})) == EVERY


def test_the_total_of_some_rows_shown(engine):
    """Returning and without a stage: memberships 1 and 2, fees 30; the sum of the rows would be 3 and 50."""
    r = engine.run({**ASK, "totals": "shown", "limit": 2, "sort": ["memberships", "asc"]})
    assert rows(r) == [(None, 1, 20, 1, False), ("returning", 2, 30, 2, False), (None, 2, 30, 2, True)]


def test_the_row_of_the_rest(engine):
    assert rows(engine.run({**ASK, "others": True, "limit": 1, "sort": ["memberships", "desc"]})) == [("new", 3, 70, 3, False), (None, 2, 30, 2, True)]


@pytest.mark.parametrize("dialect", ["postgres", "pg_duckdb", "clickhouse", "trino", "mssql", "oracle"])
def test_it_compiles_for_the_others(dialect):
    assert "__rid" in Engine.from_dict(MODEL, dialect=dialect).compile({**ASK, "totals": "shown", "limit": 2}).sql
