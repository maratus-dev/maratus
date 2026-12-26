"""Days of life under a shift are those of the rows' own dates (SEMANTICS section 4): a shift says in which row a day is shown, not how old a customer was. Counted by hand:

    A joined on 30 January, B on the 31st, C on the 31st.
    30 January A 1 (day 0)   31 January A 10 (day 1), B 100 (day 0)   29 January C 1000 (two days before joining: in no life)   5 February B 7 (day 5)

All four rows of January move to 28 February, and so do the three days of joining: one day of life until 23 Dec 2026, 1111 on the first day for 101."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
import reference_cells
from reference import Evaluator
from reference.data import Data

from maratus import Engine, build

DATA = """
CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-01-30', 'A', 1), (DATE '2026-01-31', 'A', 10), (DATE '2026-01-31', 'B', 100), (DATE '2026-01-29', 'C', 1000),
                                            (DATE '2026-02-05', 'B', 7)) v(day, who, cost);
CREATE TABLE people AS SELECT * FROM (VALUES ('A', DATE '2026-01-30'), ('B', DATE '2026-01-31'), ('C', DATE '2026-01-31')) v(id, born)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"},
         "facts": {"sales": {"table": "sales", "date": "day", "entity": "who"}},
         "measures": {"cost": {"fact": "sales", "agg": "sum", "expr": "cost"}}}
JANUARY, FEBRUARY = {"period": ["2026-01-01", "2026-01-31"]}, {"period": ["2026-02-01", "2026-02-28"]}


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


@pytest.fixture(scope="module")
def ask(con):
    """The rows of a request, those of the reference too."""
    def ask(*measures: str, **request) -> list[tuple]:
        req, m = {"measures": list(measures), "by": [], "as_of": "2026-04-30", **request}, build(MODEL)
        rows = [tuple(r) for r in Engine(m, con=con).run(req).rows]
        assert [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(req)] == rows
        return rows
    return ask


@pytest.mark.parametrize("life, value", [("DAY0", 101), ("DAY1", 10), ("D2", 111), ("DAY1+", 17), ("life(-2, -1)", 1000), ("life(-2, 0)", 1101)])
def test_a_window_of_life_holds_the_same_days_a_month_back(ask, life, value):
    assert ask(f"cost@{life}", **JANUARY) == [(value,)]
    assert ask(f"cost@{life}@shift(-1, month)", **FEBRUARY) == [(value,)]


def test_a_step_of_life_too(ask):
    """By day of life January's cohorts spent 101, 10 and, on day 5, 7; the rows of the 28th of February's cohorts a month back are the same."""
    want = {0: 101, 1: 10, 5: 7}
    for ref, days in (("cost", JANUARY), ("cost@shift(-1, month)", FEBRUARY)):
        assert {k: v for k, v in ask(ref, by=["life_day"], **days) if v} == want


def test_the_day_before_joining_is_day_minus_one_a_month_back_too():
    """D joined on 31 January, bought for 5 on the 30th and for 3 on the 31st. A month back all three dates are 28 February: between the moved dates both purchases would be
    on day 0 (8, and nothing on day -1). By their own dates the 5 is on day -1, the 3 on day 0."""
    own = duckdb.connect()
    own.execute("CREATE TABLE people AS SELECT 'D' AS id, DATE '2026-01-31' AS born")
    own.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-01-30', 'D', 5), (DATE '2026-01-31', 'D', 3)) v(day, who, cost)")
    m = build(MODEL)
    for life, value in (("life(0, 0)", 3), ("DAY0", 3), ("life(-1, -1)", 5), ("life(-1, 0)", 8), ("D7", 3)):
        for ref, days in ((f"cost@{life}", JANUARY), (f"cost@{life}@shift(-1, month)", FEBRUARY)):
            req = {"measures": [ref], "by": [], "as_of": "2026-04-30", **days}
            assert [tuple(r) for r in Engine(m, con=own).run(req).rows] == [(value,)], (ref, value)
            assert [tuple(r) for r in Evaluator(m, own, Data(m, own)).answer(req)] == [tuple(r) for r in reference_cells.Evaluator(m, own).answer(req)] == [(value,)], (ref, value)


def test_by_month_beside_the_month_before(ask):
    """February has no cohort of its own; in its row the first day of life of January's: 101, a change of -100 %."""
    assert ask("cost@DAY0@shift(-1, month)", by=["month"], **FEBRUARY) == [(dt.date(2026, 2, 1), 101)]


def test_a_cohort_old_enough_has_all_the_days_of_its_life(con, ask):
    """As of 5 March, a month back: B joined on 31 January, moved to 28 February, and its sixth day is 5 March, so its cohort is old enough for six days. Its own sixth day is
    5 February, 5 March once moved: 7. As of 4 March the cohort is not old enough. With D3 as of 2 March the cohorts of the 28th have three days, and all of A's and B's count."""
    assert ask("cost@DAY5@shift(-1, month)", **{**FEBRUARY, "as_of": "2026-03-05"}) == [(7,)]
    assert ask("cost@D3@shift(-1, month)", **{**FEBRUARY, "as_of": "2026-03-02"}) == [(111,)]
    late = duckdb.connect()
    late.execute("CREATE TABLE sales AS SELECT DATE '2026-03-23' AS day, 'A' AS who, 5 AS cost; CREATE TABLE people AS SELECT 'A' AS id, DATE '2026-02-22' AS born")
    m, req = build(MODEL), {"by": [], "period": ["2026-03-01", "2026-04-20"], "as_of": "2026-04-20"}
    # 22 February moves to 22 March, thirty days up to 20 April: old enough, and the 30th day, 23 March, moves to 23 April
    for ref in ("cost@DAY29@shift(-1, month)", "cost@D30@shift(-1, month)"):
        assert [tuple(r) for r in Engine(m, con=late).run({**req, "measures": [ref]}).rows] == [(5,)]
        assert [tuple(r) for r in Evaluator(m, late, Data(m, late)).answer({**req, "measures": [ref]})] == [(5,)]
        assert [tuple(r) for r in reference_cells.Evaluator(m, late).answer({**req, "measures": [ref]})] == [(5,)]


def test_the_second_reference_counts_them_so(con):
    req = {"measures": ["cost@DAY0@shift(-1, month)", "cost@DAY1@shift(-1, month)"], "by": [], "as_of": "2026-04-30", **FEBRUARY}
    assert [tuple(r) for r in reference_cells.Evaluator(build(MODEL), con).answer(req)] == [(101, 10)]


def test_a_cohort_is_complete_by_the_day_a_shift_moves_it_to():
    """E joined on 5 March and bought for 10, F on the 25th for 20. As of 18 May 30 days are lived by those who joined by 19 April: all of March, 30. A month back that day is
    asked of the moved dates, 5 April and 25 April: F is not counted, so March holds 10 and is not complete, by its own key as by `cohort`; up to 19 March it is."""
    own = duckdb.connect()
    own.execute("CREATE TABLE people AS SELECT * FROM (VALUES ('E', DATE '2026-03-05'), ('F', DATE '2026-03-25')) v(id, born)")
    own.execute("CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-03-05', 'E', 10), (DATE '2026-03-25', 'F', 20)) v(day, who, cost)")
    march = dt.date(2026, 3, 1)
    for watermark in (False, True):         # the data's own last day decides nothing here: the statement reads it
        if watermark:
            own.execute("INSERT INTO sales VALUES (DATE '2026-05-18', NULL, 0)")
        m = build({**MODEL, "facts": {"sales": {**MODEL["facts"]["sales"], **({"watermark": True} if watermark else {})}}})
        for ref, request, want in (("cost@D30", {"by": ["cohort_month"], "fill": False}, (march, 30, True)),
                                   ("cost@D30@shift(-1, month)", {"by": ["cohort_month"], "fill": False}, (march, 10, False)),
                                   ("cost@D30@shift(-1, month)", {"by": [], "cohort": ["2026-03-01", "2026-03-25"]}, (10, False)),
                                   ("cost@D30@shift(-1, month)", {"by": [], "cohort": ["2026-03-01", "2026-03-19"]}, (10, True))):
            req = {"measures": [ref, "whole"], "formulas": {"whole": f"complete({ref})"}, "as_of": "2026-05-18", **request}
            rows = [tuple(r) for r in Engine(m, con=own).run(req).rows if r[0] is not None and r[0] in (march, 10)]
            assert rows == [want], (watermark, ref, request)
            assert [tuple(r) for r in Evaluator(m, own, Data(m, own)).answer(req) if r[0] is not None and r[0] in (march, 10)] == [want], (watermark, ref, request)


@pytest.fixture(scope="module")
def late():
    """D joined on 22 February, the last day whose 30 days are over a month before 20 April: they end on 23 March, though 20 April less a month is the 20th of March."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE people AS SELECT 'D' AS id, DATE '2026-02-22' AS born;
                   CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-02-22', 'D', 5), (DATE '2026-03-20', 'D', 10), (DATE '2026-03-23', 'D', 50)) v(day, who, cost)""")
    yield con
    con.close()


@pytest.mark.parametrize(("ref", "value"), [("cost@D30@shift(-1, month)", 65), ("cost@DAY29@shift(-1, month)", 50)])
def test_the_last_days_of_a_life_are_read_where_the_months_have_other_lengths(late, ref, value):
    """Counted by hand: 5 + 10 + 50 in 30 days, 50 on the last of them, The rows were read up to 20 March for a day of 25 Dec 2026: 15, and nothing."""
    m = build(MODEL)
    request = {"measures": [ref], "by": ["month"], "period": ["2026-03-01", "2026-04-20"], "as_of": "2026-04-20", "fill": False}
    rows = [tuple(r) for r in Engine(m, con=late).run(request).rows]
    assert rows == [(dt.date(2026, 3, 1), value)] and [tuple(r) for r in Evaluator(m, late, Data(m, late)).answer(request)] == rows
