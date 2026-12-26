"""What a function gives where it has no value to read: past the last row, over an empty frame, over no rows. SQL says NULL;
ClickHouse gives the default of the column's type (0, an empty text, 1 January 1970) when the column cannot hold NULL, as its
tables' columns mostly cannot, nor a number the statement writes itself. The columns here hold no NULL; the answers are counted
by hand from the rows written out."""
from __future__ import annotations

import datetime as dt

import pytest

from maratus import Engine, build

# customer: the days of the orders. Customer 1 orders before both dates, 2 between them, 3 before the first only
ORDERS = [(1, "2026-03-01", 10.0), (1, "2026-03-05", 20.0), (1, "2026-03-20", 40.0), (2, "2026-03-12", 5.0), (3, "2026-03-02", 7.0), (3, "2026-03-03", 1.0)]
# each customer's level from a day until its next row: 1 is on 3 since 12 March, 2 on 5 from the start, 3 on 7 since 3 March (on 4 before)
LEVELS = [(1, "2026-03-01", 2), (1, "2026-03-12", 3), (2, "2026-03-01", 5), (3, "2026-03-01", 4), (3, "2026-03-03", 7)]
RAW = {
    "name": "nothing", "tables": {"on_customers": {"key": "id"}}, "entity": {"table": "on_customers", "key": "id", "anchor": "joined"},
    "facts": {"orders": {"table": "on_orders", "date": "day", "entity": "customer"},
              "chain": {"table": "on_orders", "date": "day", "entity": "customer", "previous": {"before": "amount"}, "next": {"after": "amount"}},
              "levels": {"table": "on_levels", "from": "since", "until_next": "customer", "entity": "customer"}},
    "dimensions": {"id": {"table": "on_customers"}, "level_then": {"fact": "levels", "expr": "level"}},
    "measures": {"orders": {"fact": "orders", "agg": "count"}, "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
                 "came_before": {"fact": "chain", "agg": "sum", "expr": "before"},
                 "came_after": {"fact": "chain", "agg": "sum", "expr": "after"}, "level": {"fact": "levels", "agg": "sum", "expr": "level", "read": "closing"}},
}


@pytest.fixture(scope="module")
def nothing(con, backend):
    con.execute("CREATE OR REPLACE TABLE on_customers AS SELECT i AS id, DATE '2026-03-01' AS joined FROM range(1, 5) r(i)")
    con.execute("CREATE OR REPLACE TABLE on_orders AS SELECT * FROM (VALUES " + ", ".join(f"({c}, DATE '{d}', CAST({a} AS DOUBLE))" for c, d, a in ORDERS)
                + ") o(customer, day, amount)")
    con.execute("CREATE OR REPLACE TABLE on_levels AS SELECT * FROM (VALUES " + ", ".join(f"({c}, DATE '{d}', {n})" for c, d, n in LEVELS) + ") l(customer, since, level)")
    return backend, Engine(build(RAW), backend.load(["on_customers", "on_orders", "on_levels"]), dialect=backend.name)


def test_a_feature_table_keeps_the_last_run_of_each_customer(nothing):
    """As of 10 and 15 March: customer 1 has 2 orders on both, 2 has none and then 1, 3 has 2 on both. The run that holds until
    the last date has no run after it: read as starting at 0 it held on no date."""
    first, second = dt.date(2026, 3, 10), dt.date(2026, 3, 15)
    backend, engine = nothing
    table = engine.compile_features({"measures": ["orders", "revenue"]}, [first.isoformat(), second.isoformat()])
    assert table.one_scan                 # the runs of features_scan.py, not an answer a date
    got = {(r[0], r[1]): r[2:] for r in backend.query(table.sql)}
    assert {k: v for k, v in got.items() if k[1] in (1, 2, 3) and v[0]} == {
        (first, 1): (2, 30.0), (second, 1): (2, 30.0), (second, 2): (1, 5.0), (first, 3): (2, 8.0), (second, 3): (2, 8.0)}


def test_the_first_order_has_none_before_it_and_the_last_none_after(nothing):
    """The amounts of the order before and after, added up by customer: customer 1 has 10 + 20 before and 20 + 40 after, customer
    2, of one order, neither (empty, not 0), customer 3 has 7 before and 1 after."""
    backend, engine = nothing
    got = backend.query(engine.compile({"measures": ["came_before", "came_after"], "by": ["id"], "as_of": "2026-03-31"}).sql)
    assert [tuple(r) for r in got if r[0] in (1, 2, 3)] == [(1, 30.0, 60.0), (2, None, None), (3, 7.0, 1.0)]


def test_the_last_level_of_a_customer_holds(nothing):
    """At the end of 10 March 2 + 5 + 7, at the end of the 31st 3 + 5 + 7: a customer's last row has no next one and holds on. Read as
    ending on 1 January 1970 it held on no day, and the sum was 0."""
    backend, engine = nothing
    for day, want in (("2026-03-10", 14), ("2026-03-31", 15)):
        assert [tuple(r) for r in backend.query(engine.compile({"measures": ["level"], "as_of": day}).sql)] == [(want,)], day


def test_a_value_in_force_after_its_last_change(nothing):
    """The orders by the customer's level when they were made: customer 1's on level 2, 2, and 3 (the last), 2's on 5, 3's on 4 and
    on 7 (from that day on). None is without a level."""
    backend, engine = nothing
    got = backend.query(engine.compile({"measures": ["orders", "revenue"], "by": ["level_then"], "as_of": "2026-03-31"}).sql)
    assert [tuple(r) for r in got] == [(2, 2, 30.0), (3, 1, 40.0), (4, 1, 7.0), (5, 1, 5.0), (7, 1, 1.0)]


@pytest.mark.parametrize("sql", ["any_value(amount)", "arg_max(amount, day)", "median(amount)", "first_value(amount) OVER (ORDER BY day ROWS BETWEEN 9 PRECEDING AND 8 PRECEDING)",
                                 "nth_value(amount, 9) OVER (ORDER BY day)", "lag(amount) OVER (PARTITION BY day)", "lead(customer) OVER (PARTITION BY day)", "sum(customer)"])
def test_clickhouse_gives_null_over_nothing(sql):
    """Every function that has no NULL of its own to give is asked for one."""
    import sqlglot

    from maratus.dialect import dialect
    out = dialect("clickhouse").finish(sqlglot.parse_one(f"SELECT {sql} AS v FROM on_orders", read="duckdb"))
    assert "toNullable(" in out or "OrNull(" in out, out
