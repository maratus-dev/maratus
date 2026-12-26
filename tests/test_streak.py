"""streak(c), current_streak(c): for how many periods in a row a condition has held (SEMANTICS section 5, docs/design/streaks.md).

Trips of three routes in 2026, one a month, late (1) or not (0), read as of 10 August. Counted by hand:

    route     Jan  Feb  Mar  Apr  May  Jun  Jul  Aug     streak(late)                    longest   now (July)   runs of 3 and more
    R          1    1    -    1    1    1    0    0      1 2 - 1 2 3 0 empty                3          0                1
    S                         1    1    1    1    1      1 2 3 4 empty                      4          4                1
    T          0    1                                    0 1                                1          0                0

What a count over the rows would say: R 5 in a row (nothing was flown in March, and the rows of February and April are neighbours), S 5 (August is not over),
T still late (its last row is)."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator, Refused
from reference.data import Data

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

DATA = """
CREATE TABLE trips AS SELECT route, make_date(2026, m, 5) AS day, late FROM (VALUES
 ('R', 1, 1), ('R', 2, 1), ('R', 4, 1), ('R', 5, 1), ('R', 6, 1), ('R', 7, 0), ('R', 8, 0),
 ('S', 4, 1), ('S', 5, 1), ('S', 6, 1), ('S', 7, 1), ('S', 8, 1), ('T', 1, 0), ('T', 2, 1)) v(route, m, late);
CREATE TABLE routes AS SELECT unnest(['R', 'S', 'T']) AS route;
CREATE TABLE people AS SELECT * FROM (VALUES ('a', DATE '2026-01-05'), ('b', DATE '2026-01-06')) v(id, born);
-- a visits in the weeks of life 0, 1, 2 and 4; b in 0 and 2
CREATE TABLE visits AS SELECT who, born + 7 * w AS day FROM (VALUES ('a', [0, 1, 2, 4]), ('b', [0, 2])) v(who, ws) JOIN people ON who = id, unnest(ws) u(w)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"},
         "tables": {"routes": {"key": "route"}},
         "facts": {"trips": {"table": "trips", "date": "day", "joins": {"routes": "route"}}, "visits": {"table": "visits", "date": "day", "entity": "who"}},
         "dimensions": {"route": {"table": "routes"}, "person": {"table": "people", "expr": "id"}, "worst": {"measure": "longest", "per": "route"}},
         "measures": {"trips": {"fact": "trips", "agg": "count"}, "late": {"fact": "trips", "agg": "sum", "expr": "late"}, "late_share": {"expr": "late / trips"},
                      "visits": {"fact": "visits", "agg": "count"},
                      "run": {"expr": "streak(late_share > 0.3)"}, "now": {"expr": "current_streak(late_share > 0.3)"},
                      "longest": {"agg": "max", "of": "run", "per": "month"}, "longest_now": {"agg": "max", "of": "now", "per": "month"},
                      "third": {"expr": "CASE WHEN run = 3 THEN 1 ELSE 0 END"}, "runs": {"agg": "sum", "of": "third", "per": ["route", "month"]},
                      "worst_run": {"agg": "max", "of": "run", "per": ["route", "month"]},
                      "quiet": {"expr": "streak(late = 0)"}, "longest_quiet": {"agg": "max", "of": "quiet", "per": "month"},
                      "weeks": {"expr": "streak(visits > 0)"}, "longest_weeks": {"agg": "max", "of": "weeks", "per": "life_week"}}}
AS_OF = "2026-08-10"


def month(m: int, year: int = 2026) -> dt.date:
    return dt.date(year, m, 1)


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


@pytest.fixture(scope="module")
def answer(con):
    """The answer of a request, its rows those of the reference too."""
    m = build(MODEL)
    engine, data = Engine(m, con=con), Data(m, con)

    def answer(*measures: str, **request):
        req = {"measures": list(measures), "by": [], "as_of": AS_OF, **request}
        got = engine.run(req)
        assert [tuple(r) for r in got.rows] == [tuple(r) for r in Evaluator(m, con, data).answer(req)]
        return got
    return answer


@pytest.fixture(scope="module")
def ask(answer):
    return lambda *measures, **request: [tuple(r) for r in answer(*measures, **request).rows]


def test_a_run_is_of_consecutive_periods(ask):
    """R starts again in April after a March without a trip; 0 in July, on time; August is not over: empty; the current run is July's."""
    rows = ask("run", "now", by=["route", "month"])
    assert [(r[0], r[1].month, r[2]) for r in rows] == [("R", 1, 1), ("R", 2, 2), ("R", 4, 1), ("R", 5, 2), ("R", 6, 3), ("R", 7, 0), ("R", 8, None),
                                                       ("S", 4, 1), ("S", 5, 2), ("S", 6, 3), ("S", 7, 4), ("S", 8, None), ("T", 1, 0), ("T", 2, 1)]
    assert {(r[0], r[3]) for r in rows} == {("R", 0), ("S", 4), ("T", 0)}


def test_the_longest_run_the_current_one_and_how_many(ask):
    assert ask("longest", "longest_now", "runs", by=["route"]) == [("R", 3, 0, 1), ("S", 4, 4, 1), ("T", 1, 0, 0)]
    assert ask("runs", "worst_run") == [(2, 4)]
    assert ask("worst_run", by=["month"], filters={"route": ["R", "T"]}) == [(month(m), v) for m, v in ((1, 1), (2, 2), (4, 1), (5, 2), (6, 3), (7, 0), (8, None))]


def test_a_run_filters_and_groups(ask):
    """The routes that were late three months running and more: a dimension from the measure."""
    assert ask("trips", by=["worst"]) == [(1, 2), (3, 7), (4, 5)]
    assert ask("trips", by=["route"], filters={"worst": {"between": [3, None]}}) == [("R", 7), ("S", 5)]


def test_a_run_goes_over_the_borders_of_longer_periods(ask):
    """By quarter the length reached in it, July's fourth month of S included, though the third quarter is not over; by year and month along the months."""
    assert ask("longest", by=["route", "quarter"]) == [("R", month(1), 2), ("R", month(4), 3), ("R", month(7), 0), ("S", month(4), 3), ("S", month(7), 4), ("T", month(1), 1)]
    assert [r[2] for r in ask("run", by=["quarter", "month"], filters={"route": "S"})] == [1, 2, 3, 4, None]


def test_a_period_is_filled_or_ends_the_run(ask, answer):
    """`late = 0` is true in the months `fill` adds (T from March to July), and no group of a nested measure: said in a note. `late_share` of nothing is empty."""
    year = {"period": ["2026-01-01", "2026-08-31"]}
    assert [r[1] for r in ask("quiet", by=["month"], filters={"route": "T"}, **year)] == [1, 0, 1, 2, 3, 4, 5, None]
    assert [r[1] for r in ask("run", by=["month"], filters={"route": "R"}, **year)] == [1, 2, None, 1, 2, 3, 0, None]
    said = answer("longest_quiet", filters={"route": "T"}, **year)
    assert [tuple(r) for r in said.rows] == [(1,)] and any(n.code == "NO_ROWS_NO_GROUP" and "ends a run" in str(n) for n in said.notes)
    assert not any(n.code == "NO_ROWS_NO_GROUP" for n in answer("longest", **year).notes)


def test_a_run_is_counted_from_the_start_of_the_period(answer):
    """From May on S has 3, not 4, by July, and the answer says why; a `period` that starts in the middle of April leaves April out."""
    got = answer("run", by=["month"], period=["2026-05-01", "2026-07-31"], filters={"route": "S"})
    assert [r[1] for r in got.rows] == [1, 2, 3] and [n.code for n in got.notes].count("STREAK_FROM_PERIOD") == 1
    assert [r[1] for r in answer("run", by=["month"], period=["2026-04-02", "2026-07-31"], filters={"route": "S"}).rows] == [None, 1, 2, 3]
    whole = answer("longest@ignore(period)", by=["route"], period=["2026-05-01", "2026-07-31"])
    assert [tuple(r) for r in whole.rows][:2] == [("R", 3), ("S", 4)]


def test_nothing_is_over_yet(ask):
    """As of 10 August, asked from August on: no month is over, and nobody knows of a current run (0 would say that there is none)."""
    assert ask("now", by=["route", "month"], period=["2026-08-01", "2026-08-31"], fill=False) == [("R", month(8), None), ("S", month(8), None)]
    assert ask("longest_now", by=["route"], period=["2026-07-01", "2026-08-31"]) == [("R", 0), ("S", 1)]


def test_a_measure_empty_in_every_row(ask):
    """Visits have no route: nobody knows whether a route is visited, not of T either, which has no trip in July (it said 0: no run). With a condition the
    lateness decides alone, R and T are 0; S, late, is not known. Beside a measure too young to be known the last whole period is that measure's: none."""
    now = ask("trips", "f", by=["route", "month"], formulas={"f": "current_streak(visits > 0)"})
    assert {(r[0], r[3]) for r in now} == {("R", None), ("S", None), ("T", None)}
    now = ask("f", by=["route", "month"], formulas={"f": "current_streak(late_share > 0.3 AND visits > 0)"})
    assert {(r[0], r[2]) for r in now} == {("R", 0), ("S", None), ("T", 0)}
    both = ask("g", "f", by=["month"], formulas={"f": "current_streak(trips > 0 AND coalesce(visits@D90, 0) = 0)", "g": "streak(trips > 0 AND coalesce(visits@D90, 0) = 0)"},
               as_of="2026-03-20", period=["2026-01-01", "2026-03-31"])
    assert [r[1:] for r in both] == [(None, None)] * 3


def test_the_last_period_is_that_of_the_data(con):
    """Asked in October of trips loaded up to 5 August (`watermark`): the last month that is over is July, S is still late, four months running, not 0."""
    m = build({**MODEL, "facts": {**MODEL["facts"], "trips": {**MODEL["facts"]["trips"], "watermark": True}}})
    req = {"measures": ["longest_now", "longest"], "by": ["route"], "as_of": "2026-10-10"}
    rows = [tuple(r) for r in Engine(m, con=con).run(req).rows]
    assert rows == [("R", 0, 3), ("S", 4, 4), ("T", 0, 1)] == [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(req)]


def test_steps_of_life(ask):
    """a visits in weeks of life 0, 1, 2 and 4: three in a row, then one."""
    assert ask("weeks", by=["person", "life_week"], filters={"person": "a"}, cohort=["2026-01-01", "2026-01-31"], fill=False) == [("a", 0, 1), ("a", 1, 2), ("a", 2, 3), ("a", 4, 1)]
    assert ask("longest_weeks", by=["person"], cohort=["2026-01-01", "2026-01-31"]) == [("a", 3), ("b", 1)]


def test_a_condition_with_a_calculation_inside_and_the_totals(ask):
    """More trips than the month before, how many months running: R and S together 1 1 2 2 2 1 as months go; no run in the totals row."""
    rows = ask("trips", "more", by=["month"], formulas={"more": "streak(trips >= previous(trips))"}, totals=True)
    assert [r[1:] for r in rows] == [(2, None, False), (2, 1, False), (2, 1, False), (2, 2, False), (2, 3, False), (2, 4, False), (2, None, False), (14, None, True)]
    assert ask("f", by=["route", "month"], formulas={"f": "streak(late > 0) >= 3"}, having={"f": True}) == [("R", month(6), True), ("S", month(6), True), ("S", month(7), True)]


@pytest.mark.parametrize(("formula", "request_", "says"), [
    ("streak(late)", {"by": ["month"]}, "is a condition"), ("streak(late > 0)", {"by": ["route"]}, "`by` has none"),
    ("streak(late > 0)", {"by": ["week", "month"]}, "cut each other"), ("streak(late > expected(late, 3))", {"by": ["month"]}, "not anomaly"),
    ("current_streak(late > 0)", {"by": ["cohort_month"]}, "along a date"), ("current_streak(trips@shift(1, month) > 0)", {"by": ["month"]}, "later periods"),
    ("running(streak(late > 0))", {"by": ["month"]}, "nested measure"), ("longest@last(3, month)", {"by": ["month"]}, "window"),
    ("longest", {"by": ["life_month"]}, "cut into steps")])
def test_refused(answer, formula, request_, says):
    with pytest.raises((QueryError, Refused), match=says):
        answer("f", formulas={"f": formula}, **request_)


def test_every_database_compiles_it():
    m = build(MODEL)
    for name in DIALECTS:
        for q in ({"measures": ["run", "now"], "by": ["route", "month"], "totals": True}, {"measures": ["longest", "runs"], "by": ["quarter"]},
                  {"measures": ["weeks"], "by": ["person", "life_week"], "cohort": ["2026-01-01", "2026-01-31"]}):
            assert "ROW_NUMBER" in Engine(m, dialect=name).sql({**q, "as_of": AS_OF}).upper(), name
