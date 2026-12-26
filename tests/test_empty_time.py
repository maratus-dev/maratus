"""A row whose `time` is empty beside its date: every key and window that places a row on a clock reads it at the midnight of
its day (SEMANTICS sections 4, 5 and 15), and a row without a date is at no place, whatever its `time` says. The hours are
counted by hand below, on the clocks of the wall and, where a column holds instants, as elapsed time over the night of
29 March 2026, when Berlin's clocks go from 02:00 to 03:00. A second count, by the reference, stands beside each. In the
order of the rows of a day such a row is the first (the last tests)."""
from __future__ import annotations

import copy
import re

import pytest
from reference import Data, Evaluator

from maratus import Engine, build

# one person, who signed up on 28 March at 14:00: units, the day of the books with the hour the clerk wrote it, the time at the till
JOINED = "2026-03-28 14:00"
SALES = [(1, "2026-03-28 19:00", "2026-03-28 16:30"),      # 2 h 30 min after the sign-up
         (2, "2026-03-28 19:00", None),                    # at midnight, 14 hours before it; at the clerk's hour it would be hour 5
         (4, "2026-03-30 00:30", None),                    # at midnight, 34 hours of the clocks after it, 33 that passed
         (8, None, "2026-03-28 15:10"),                    # on no day, so at no hour; by the till alone it would be hour 1
         (16, "2026-03-29 19:00", "2026-03-30 01:20")]     # 35 h 20 min of the clocks, 34 h 20 min that passed
WALL, ELAPSED = {-14: 2, 2: 1, 34: 4, 35: 16}, {-14: 2, 2: 1, 33: 4, 34: 16}
# the columns that hold instants, and the hours they make: elapsed when the row's time or the sign-up is one of them
CLOCKS = [((), WALL), (("booked",), WALL), (("sold_at",), ELAPSED), (("joined",), ELAPSED), (("booked", "sold_at", "joined"), ELAPSED)]
RAW: dict = {
    "name": "till", "timezone": "Europe/Berlin", "tables": {"et_people": {"key": "id"}, "et_sales": {}},
    "entity": {"table": "et_people", "key": "id", "anchor": "joined", "axes": {"member": {"since": "joined", "units": ["hour"]}}},
    "facts": {"sales": {"table": "et_sales", "date": "booked", "time": "sold_at", "entity": "person"}},
    "measures": {"units": {"fact": "sales", "agg": "sum", "expr": "units"}, "sales_n": {"fact": "sales", "agg": "count"}},
}
AS_OF = {"as_of": "2026-04-30"}


@pytest.fixture(scope="module", params=CLOCKS, ids=lambda c: "+".join(c[0]) or "wall")
def till(request, con, backend):
    """(the rows of a request, on the backend and, the same, by the reference; the units of each hour since the sign-up)."""
    zoned, hours = request.param

    def column(name: str, value: str | None) -> str:
        kind = "TIMESTAMPTZ" if name in zoned else "TIMESTAMP"
        return f"CAST(NULL AS {kind})" if value is None else f"{kind} '{value}:00{' Europe/Berlin' if name in zoned else ''}'"
    con.execute(f"CREATE OR REPLACE TABLE et_people AS SELECT 1 AS id, {column('joined', JOINED)} AS joined")
    con.execute("CREATE OR REPLACE TABLE et_sales AS SELECT * FROM (VALUES " + ", ".join(
        f"({u}, 1, {column('booked', b)}, {column('sold_at', s)})" for u, b, s in SALES) + ") s(units, person, booked, sold_at)")
    raw = copy.deepcopy(RAW)
    for table, own in (("et_people", ["joined"]), ("et_sales", ["booked", "sold_at"])):
        if held := [c for c in own if c in zoned]:
            raw["tables"][table]["zoned"] = held
    model = build(raw)
    engine, reference = Engine(model, backend.load(["et_people", "et_sales"]), dialect=backend.name), Evaluator(model, con, Data(model, con))

    def rows(q: dict) -> list[tuple]:
        got = [tuple(r) for r in backend.query(engine.compile({**AS_OF, **q}).sql)]
        assert got == [tuple(r) for r in reference.answer({**AS_OF, **q})], q
        return got
    return rows, hours


def test_the_hours_of_an_axis(till):
    """The key: each sale at its hour since the sign-up, the undated one in the row of no hour, and the hours add up."""
    rows, hours = till
    assert dict(rows({"measures": ["units"], "by": ["member_hour"], "fill": False})) == {**hours, None: 8}
    assert dict(rows({"measures": ["units"], "by": ["member_hour"], "period": ["2026-03-28", "2026-03-30"], "fill": False})) == hours


def test_a_filter_on_the_hours_of_an_axis(till):
    """The rows whose hour passes, by the same value as the key: the undated sale has none and fails every filter."""
    rows, hours = till
    for low, high in ((-14, -14), (-20, 0), (0, 10), (33, 33), (34, 34), (35, 35), (-99, 99)):
        want = sum(u for h, u in hours.items() if low <= h <= high)
        assert (rows({"measures": ["units"], "filters": {"member_hour": {"between": [low, high]}}})[0][0] or 0) == want, (low, high)


def test_a_life_window_in_hours(till):
    """`life(a, b, hour)`: hour n of the window is hour n of the axis, by day of the cohort too."""
    rows, hours = till
    for low, high in ((-14, -14), (-21, -1), (0, 2), (33, 33), (34, 34), (35, 35), (-100, 98)):
        want = sum(u for h, u in hours.items() if low <= h <= high)
        assert (rows({"measures": [f"units@life({low}, {high}, hour)"]})[0][0] or 0) == want, (low, high)


def test_the_life_of_an_event(till):
    """`each(M)`: the hours around each sale, from its own moment: a sale without a time starts a life at midnight. Within an
    hour of each other are only each sale and itself; the sale booked on the 29th, at the till at 01:20 on the 30th, is in the
    second hour after the one at midnight of the 30th, whose day is after its own; the sale of 28 March at 16:30 is in the 17th
    hour after the one at that day's midnight; and midnight of the 30th is in the second hour before 01:20."""
    rows, _ = till
    for window, want in (("0, 0", 23), ("0, 1", 23 + 16), ("0, 15", 23 + 16), ("0, 16", 23 + 16 + 1), ("-1, -1", 0), ("-2, -1", 4)):
        assert rows({"measures": [f"units@each(sales_n)@life({window}, hour)"]}) == [(want,)], window


# --- the order of the rows of a day ------------------------------------------------------------------------------------

# owner, units, day, time, plan. Owner 1 in order: b (no time), a, c, then d of the next day. Owner 2: z has no time, y is at a
# known 00:00: z before y, though its value is the larger. Owner 3: neither row has a time, a tie
PLANS = [(1, 1, "2026-03-05", "10:00", "a"), (1, 2, "2026-03-05", None, "b"), (1, 4, "2026-03-05", "12:00", "c"), (1, 8, "2026-03-06", None, "d"),
         (2, 16, "2026-03-05", "00:00", "y"), (2, 32, "2026-03-05", None, "z"), (3, 64, "2026-03-05", None, "m"), (3, 128, "2026-03-05", None, "n")]
ORDERED: dict = {
    "name": "plans", "tables": {"et_owners": {"key": "id"}, "et_plans": {"key": "plan"}}, "entity": {"table": "et_owners", "key": "id", "anchor": "joined"},
    "facts": {"plans": {"table": "et_plans", "date": "day", "time": "clock", "entity": "owner", "previous": {"before": "units"}, "next": {"after": "units"}},
              "holds": {"table": "et_plans", "from": "day", "time": "clock", "until_next": "owner", "entity": "owner"},
              "owners": {"table": "et_owners", "date": "joined", "entity": "id"}},
    "dimensions": {"id": {"table": "et_owners"}, "plan": {"table": "et_plans"}, "first_plan": {"fact": "plans", "expr": "plan", "take": "first"},
                   "last_plan": {"fact": "plans", "expr": "plan", "take": "last"}, "plan_held": {"fact": "holds", "expr": "plan"}},
    "measures": {"before": {"fact": "plans", "agg": "sum", "expr": "before"}, "after": {"fact": "plans", "agg": "sum", "expr": "after"},
                 "units": {"fact": "plans", "agg": "sum", "expr": "units"},
                 "owners": {"fact": "owners", "agg": "count"}, "held": {"fact": "holds", "agg": "sum", "expr": "units", "read": "closing"}},
}


@pytest.fixture(scope="module")
def plans(con, backend):
    """(the rows of a request on the backend, the reference's) over the plans of three owners."""
    con.execute("CREATE OR REPLACE TABLE et_owners AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-01'), (3, DATE '2026-03-01')) o(id, joined)")
    con.execute("CREATE OR REPLACE TABLE et_plans AS SELECT * FROM (VALUES " + ", ".join(
        f"({o}, {u}, DATE '{d}', CAST({repr(f'{d} {t}:00') if t else 'NULL'} AS TIMESTAMP), '{p}')" for o, u, d, t, p in PLANS) + ") s(owner, units, day, clock, plan)")
    model = build(ORDERED)
    engine, reference = Engine(model, backend.load(["et_owners", "et_plans"]), dialect=backend.name), Evaluator(model, con, Data(model, con))
    return (lambda q: [tuple(r) for r in backend.query(engine.compile(q).sql)]), (lambda q: [tuple(r) for r in reference.answer(q)])


def test_the_neighbours_of_a_row_without_its_time(plans):
    """`previous` and `next` along b, a, c, d (this list is the count by hand; the reference does not read them)."""
    got = plans[0]({"measures": ["before", "after"], "by": ["plan"], "filters": {"id": [1]}, "as_of": "2026-03-31"})
    assert got == [("a", 2, 4), ("b", None, 1), ("c", 1, 8), ("d", 4, None)]


def test_the_first_and_the_last_value_of_a_day_with_a_row_without_its_time(plans):
    """Owner 1: first is the plan with nothing before it, last the one with nothing after it. Owner 2: first z (no time), last y
    (00:00), where a tie would give y and z. Owner 3: two rows at one moment, so the smallest value is the first and the largest the last."""
    for as_of, last in (("2026-03-05", "c"), ("2026-03-06", "d")):
        q = {"measures": ["owners"], "by": ["id", "first_plan", "last_plan"], "as_of": as_of}
        assert plans[0](q) == [(1, "b", last, 1), (2, "z", "y", 1), (3, "m", "n", 1)] == plans[1](q)


def test_a_row_without_its_time_does_not_hold_past_the_others_of_its_day(plans):
    """Rows until the next one (`until_next`): at the end of 5 March the plan of 12:00 holds, not the one whose time nobody knows."""
    q = {"measures": ["held"], "by": ["day"], "filters": {"id": [1]}, "period": ["2026-03-04", "2026-03-06"], "as_of": "2026-03-31"}
    assert [r[1] or 0 for r in plans[0](q)] == [0, 4, 8] == [r[1] or 0 for r in plans[1](q)]
    for as_of, held in (("2026-03-05", "c"), ("2026-03-06", "d")):         # a dimension of the state, read at the row's time
        q = {"measures": ["units"], "by": ["plan", "plan_held"], "filters": {"id": [1]}, "as_of": as_of}
        assert plans[0](q) == plans[1](q)
        assert held in {r[0] for r in plans[0](q)}


def test_the_time_of_an_order_may_be_a_number(con, backend):
    """`time: order_id`: the orders of a day by their number, one without a number first; the same three readers."""
    con.execute("CREATE OR REPLACE TABLE et_numbered AS SELECT * FROM (VALUES (1, 1, DATE '2026-03-05', 7, 'a'), (1, 2, DATE '2026-03-05', NULL, 'b'), (1, 4, DATE '2026-03-05', 3, 'c')) s(owner, units, day, clock, plan)")
    con.execute("CREATE OR REPLACE TABLE et_owner AS SELECT 1 AS id, DATE '2026-03-01' AS joined")
    raw = copy.deepcopy(ORDERED)
    del raw["dimensions"]["plan_held"]          # in force at the row's time: that one is a clock
    raw["tables"] = {"et_owner": {"key": "id"}, "et_numbered": {"key": "plan"}}
    raw["entity"]["table"] = raw["facts"]["owners"]["table"] = raw["dimensions"]["id"]["table"] = "et_owner"
    raw["facts"]["plans"]["table"] = raw["facts"]["holds"]["table"] = raw["dimensions"]["plan"]["table"] = "et_numbered"
    model = build(raw)
    engine, reference = Engine(model, backend.load(["et_owner", "et_numbered"]), dialect=backend.name), Evaluator(model, con, Data(model, con))
    rows = lambda q: [tuple(r) for r in backend.query(engine.compile({**q, "as_of": "2026-03-31"}).sql)]
    assert rows({"measures": ["before", "after"], "by": ["plan"]}) == [("a", 4, None), ("b", None, 4), ("c", 2, 1)]       # b, c, a
    for q, want in (({"measures": ["owners"], "by": ["first_plan", "last_plan"]}, [("b", "a", 1)]), ({"measures": ["held"]}, [(1,)])):
        assert rows(q) == want == [tuple(r) for r in reference.answer({**q, "as_of": "2026-03-31"})]


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"])
def test_the_order_is_written_for_every_database(dialect):
    """The three readers compile everywhere, and in each whether a row has a time is a key of its own: no database's place for NULLs decides."""
    engine = Engine(build(ORDERED), dialect=dialect)
    for q in ({"measures": ["before", "after"]}, {"measures": ["held"]}, {"measures": ["owners"], "by": ["first_plan", "last_plan"]}):
        assert re.search(r"IS NULL\)? THEN 0 ELSE 1 END", engine.compile({**q, "as_of": "2026-03-31"}).sql), (dialect, q)
