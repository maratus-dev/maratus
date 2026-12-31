"""COMPARE_SAME of a shift that brings no other period into a row (idle_shifts.py; docs/design/comparisons.md, section 6), on five orders counted by hand:

    10 Jan  DE 100  |  5 Feb  DE  50  |  20 Feb  FR  80  |  3 Mar  DE  90  |  15 Mar  FR  60        January 100, February 130, March 150

`cal` is a joined table of dates: `cal_month` its month, `cal_text` the month as text, `cal_quarter`, `holiday` a day that comes back (10 January, 5 February, 3 March)."""
from __future__ import annotations

import asyncio
import datetime as dt
import json

import duckdb
import pytest

from maratus import Engine, build

D = dt.date
ORDERS = [(1, "2026-01-10", "DE", 1, 100), (2, "2026-02-05", "DE", 1, 50), (3, "2026-02-20", "FR", 2, 80), (4, "2026-03-03", "DE", 1, 90), (5, "2026-03-15", "FR", 2, 60)]
MODEL = {
    "tables": {"cal": {"key": "day"}, "customers": {"key": "id"}},
    "entity": {"table": "customers", "key": "id", "anchor": "first_day"},
    "facts": {"orders": {"table": "orders", "date": "day", "entity": "customer", "joins": {"cal": "day"}},
              "customers": {"table": "customers", "date": "first_day", "entity": "id"},
              "subs": {"table": "subs", "from": "since", "to": "until", "entity": "customer"}},
    "dimensions": {"country": {"table": "orders"}, "cal_month": {"table": "cal", "expr": "month"}, "cal_text": {"table": "cal", "expr": "month_text"},
                   "cal_quarter": {"table": "cal", "expr": "quarter"}, "holiday": {"table": "cal"}, "own_month": {"table": "orders", "expr": "date_trunc('month', orders.day)"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"}, "orders": {"fact": "orders", "agg": "count"}, "aov": {"expr": "revenue / nullif(orders, 0)"},
                 "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer"}, "customers": {"fact": "customers", "agg": "count"},
                 "arpu": {"expr": "revenue / nullif(customers, 0)"}, "subscribers": {"fact": "subs", "agg": "count"}},
}
LATE = "2026-12-30"                  # long after the last order, as yesterday is for a demo's data
DELTA, CHANGE, SHIFT = "revenue@delta(-1, month)", "revenue@relative_change(-1, month)", "revenue@shift(-1, month)"


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("CREATE TABLE orders (id INTEGER, day DATE, country VARCHAR, customer INTEGER, amount INTEGER)")
    c.executemany("INSERT INTO orders VALUES (?, ?, ?, ?, ?)", ORDERS)
    c.execute("CREATE TABLE customers AS SELECT * FROM (VALUES (1, DATE '2026-01-10'), (2, DATE '2026-02-20')) t(id, first_day)")
    c.execute("CREATE TABLE subs AS SELECT * FROM (VALUES (1, DATE '2026-01-10', DATE '2026-03-01'), (2, DATE '2026-02-20', NULL)) t(customer, since, until)")
    c.execute("""CREATE TABLE cal AS SELECT CAST(d AS DATE) AS day, CAST(date_trunc('month', d) AS DATE) AS month, strftime(d, '%Y-%m') AS month_text,
                 CAST(date_trunc('quarter', d) AS DATE) AS quarter, CAST(d AS DATE) IN (DATE '2026-01-10', DATE '2026-02-05', DATE '2026-03-03') AS holiday
                 FROM range(DATE '2025-01-01', DATE '2027-01-01', INTERVAL 1 DAY) t(d)""")
    return c


@pytest.fixture(scope="module")
def shop(con):
    return Engine(build(MODEL), con=con)


def same(result) -> list[str]:
    return [str(n) for n in result.notes if n.code == "COMPARE_SAME"]


def test_a_change_by_country_without_days_is_zero_and_says_so(shop):
    """DE made 90 in March against 50 in February: +80 %, and the change without `period` is 0: 240 against 240, every order up to 30 December on both sides."""
    r = shop.run({"measures": [CHANGE, SHIFT], "by": ["country"], "as_of": LATE})
    assert r.rows == (("DE", 0.0, 240), ("FR", 0.0, 140))
    [note] = same(r)
    assert note.startswith(f"{CHANGE}: always 0: ") and "orders is of 2026-03-15" in note and "`period`" in note and "`month`" in note
    asked = shop.run({"measures": [CHANGE], "by": ["country"], "as_of": LATE, "period": ["2026-03-01", "2026-03-31"]})
    assert asked.rows == (("DE", pytest.approx(0.8)), ("FR", pytest.approx(-0.25))) and same(asked) == []


def test_where_as_of_cuts_days_the_change_is_right_and_nothing_is_said(shop):
    """As of 20 March: DE 240 up to that day and 150 up to 20 February, FR 140 and 80. As of 14 April a month back leaves out the order of 15 March alone,
    as of 15 April none."""
    r = shop.run({"measures": [DELTA], "by": ["country"], "as_of": "2026-03-20"})
    assert r.rows == (("DE", 90), ("FR", 60)) and same(r) == []
    r = shop.run({"measures": [DELTA], "as_of": "2026-04-14"})
    assert r.rows == ((60,),) and same(r) == []
    r = shop.run({"measures": [DELTA], "as_of": "2026-04-15"})
    assert r.rows == ((0,),) and len(same(r)) == 1


def test_by_the_month_of_a_joined_calendar_each_month_is_beside_itself(shop):
    """February and March: 130 against January's 100, 150 against 130. By the calendar table's month January appears (0 and 100), February is beside itself (130
    and 130) and March beside nothing."""
    ask = {"measures": ["revenue", SHIFT, CHANGE], "period": ["2026-02-01", "2026-03-31"], "as_of": LATE}
    for key in ("cal_month", "cal_text", "own_month"):
        r = shop.run(ask | {"by": [key]})
        assert [row[1:3] for row in r.rows] == [(0, 100), (130, 130), (150, 0)]
        [note] = same(r)
        assert f"{key} is read from the date of the row itself" in note and f"`month` in `by` in place of {key}" in note
    r = shop.run(ask | {"by": ["month"]})
    assert r.rows == ((D(2026, 2, 1), 130, 100, pytest.approx(0.3)), (D(2026, 3, 1), 150, 130, pytest.approx(20 / 130))) and same(r) == []
    r = shop.run({"measures": [SHIFT], "by": ["cal_month"], "as_of": "2026-03-20"})         # as_of cuts days, and each month is beside itself all the same
    assert r.rows == ((D(2026, 1, 1), 100), (D(2026, 2, 1), 130))
    assert same(r)[0].startswith(f"{SHIFT}: cal_month is read")


def test_a_column_of_the_calendar_that_holds_both_sides_is_compared_as_asked(shop):
    """March's holidays against February's (90 against 50), the other days (60 against 80); and the quarter both months are in (150 against 130)."""
    ask = {"measures": ["revenue", SHIFT], "period": ["2026-03-01", "2026-03-31"], "as_of": LATE}
    r = shop.run(ask | {"by": ["holiday"]})
    assert set(r.rows) == {(True, 90, 50), (False, 60, 80)} and same(r) == []
    r = shop.run(ask | {"by": ["cal_quarter"]})
    assert r.rows == ((D(2026, 1, 1), 150, 130),) and same(r) == []


def test_a_filter_on_the_calendar_leaves_out_the_month_before(shop):
    """`cal_month` March keeps March's orders: 150 against 0, not 130. A filter that holds both months leaves them in."""
    ask = {"measures": ["revenue", SHIFT], "period": ["2026-03-01", "2026-03-31"], "as_of": LATE}
    r = shop.run(ask | {"filters": {"cal_month": "2026-03-01"}})
    assert r.rows == ((150, 0),) and "in place of the filter on cal_month" in same(r)[0]
    r = shop.run(ask | {"filters": {"cal_month": ["2026-02-01", "2026-03-01"]}})
    assert r.rows == ((150, 130),) and same(r) == []
    r = shop.run({"measures": [DELTA], "filters": {"cal_month": "2026-03-01"}, "as_of": LATE})
    assert r.rows == ((0,),) and "in place of the filter on cal_month" in same(r)[0]


@pytest.mark.parametrize(("measure", "more", "value"), [
    ("subscribers@shift(-1, month)", {}, 1),                                                 # a state is read on another day: 20 February, 2 hold; 20 January, 1
    ("revenue@last(1, month)@delta(-1, month)", {}, None),                                   # a window ends on another day
    ("revenue@to_date(month)@delta(-1, month)", {}, 20),                                     # 1 to 20 March 150, 1 to 20 February 130
    ("arpu@D7@delta(-1, month)", {"period": ["2026-02-01", "2026-02-28"]}, -20),             # the customer of 20 February 80, that of January 100
])
def test_a_shift_that_reads_other_days_says_nothing(shop, measure, more, value):
    r = shop.run({"measures": [measure], "as_of": "2026-02-20" if "subscribers" in measure else "2026-03-20", **more})
    assert same(r) == [] and (value is None or r.rows == ((value,),))


def test_a_cohort_is_kept_by_a_shift(shop):
    """The cohort of February against itself (80 a customer), not against January's (100): a shift moves `period`, not `cohort` nor a cohort key."""
    r = shop.run({"measures": ["arpu@D7", "arpu@D7@delta(-1, month)"], "cohort": ["2026-02-01", "2026-02-28"], "as_of": LATE})
    assert r.rows == ((80, 0),) and "not as `cohort`" in same(r)[0]
    r = shop.run({"measures": ["arpu@D7", "arpu@D7@delta(-1, month)"], "by": ["cohort_month"], "as_of": LATE})
    assert [row[2] for row in r.rows] == [0, 0] and "in place of cohort_month" in same(r)[0]


def test_the_siblings(shop):
    """A shift ahead, `parallel`, a formula, a measure that lifts its days, the total row beside months: each is the measure against itself."""
    r = shop.run({"measures": ["revenue", "revenue@shift(1, month)"], "as_of": "2026-03-20"})
    assert r.rows == ((380, 380),) and same(r)[0].startswith("revenue@shift(1, month): revenue itself: ")
    r = shop.run({"measures": ["revenue@parallel(-1, month)", "aov@delta(-1, month)", "grown"], "formulas": {"grown": f"revenue - {SHIFT}"}, "as_of": LATE})
    assert r.rows == ((380, 0, 0),) and [n.split(": ")[0] for n in same(r)] == ["revenue@parallel(-1, month)", "aov@delta(-1, month)"]
    r = shop.run({"measures": ["revenue@ignore(period)@delta(-1, month)"], "period": ["2026-03-01", "2026-03-31"], "as_of": LATE})
    assert r.rows == ((0,),) and "leave out @ignore(period)" in same(r)[0]
    r = shop.run({"measures": [DELTA, CHANGE], "by": ["month"], "totals": True, "as_of": LATE})
    assert r.rows[-1][1:3] == (0, 0.0) and same(r)[0].startswith(f"{CHANGE}: 0 in the total row: ")
    r = shop.run({"measures": [CHANGE], "by": ["month"], "totals": True, "period": ["2026-02-01", "2026-03-31"], "as_of": LATE})
    assert r.rows[-1][1] == pytest.approx(280 / 230 - 1) and same(r) == []


def test_a_count_that_happens_to_stay_is_not_said_the_same(shop):
    """Both customers had bought by 20 February and bought again in March: 2 buyers up to 20 March, 2 up to 20 February. The shift left March out: a true 0."""
    r = shop.run({"measures": ["buyers@delta(-1, month)"], "as_of": "2026-03-20"})
    assert r.rows == ((0,),) and same(r) == []


def test_without_a_data_profile_the_rows_tell(con):
    """Nobody read the day of the latest order: a comparison of 0 in every row says what it compares, one that is not 0 says nothing."""
    bare = Engine(build(MODEL), con=con, profile_seconds=0, check_keys=False)
    assert "0 in every row" in same(bare.run({"measures": [DELTA], "by": ["country"], "as_of": LATE}))[0]
    assert same(bare.run({"measures": [DELTA], "by": ["country"], "as_of": "2026-03-20"})) == []


def test_orders_loaded_after_the_profile_was_read_are_believed(con):
    """The profile's latest order is of 15 March; one of 20 December came since: the change is not 0, and nothing is said."""
    late = con.cursor()
    late.execute("CREATE TABLE later AS SELECT * FROM orders")
    e = Engine(build(MODEL), {"orders": "later"}, con=late)
    late.execute("INSERT INTO later VALUES (6, DATE '2026-12-20', 'DE', 1, 10)")
    r = e.run({"measures": [DELTA], "as_of": LATE})
    assert r.rows == ((10,),) and same(r) == []


def test_an_assistant_sees_it(shop):
    """Over MCP the note is in the answer, before the notes of how a number is read."""
    pytest.importorskip("mcp")
    from mcp.client import Client

    from maratus.mcp_server import server

    async def ask():
        async with Client(server(shop)) as c:
            return await c.call_tool("query", {"request": {"measures": [CHANGE], "by": ["country"], "as_of": LATE}})
    [first, *_] = json.loads(asyncio.run(ask()).content[0].text)["notes"]
    assert first["code"] == "COMPARE_SAME" and "always 0" in first["text"] and "give `period`" in first["text"]
