"""Along which step the calculations go where `by` holds two steps of one life, or two keys of one axis (SEMANTICS section 5): the finer one; the other is a label
of the row, as a quarter is of its month. One customer, born on 1 January 2026, and what was paid on the days of life 0, 35, 65, 95 and 155. By hand:

    month of life (30 days)     0    1    2    3    4    5
    quarter of life (90 days)   0    0    0    1    1    1
    paid                        1    2    4    8    0   16
    running(paid)               1    3    7   15   15   31      over the end of the quarter
    running(paid, life_quarter) 1    3    7    8    8   24      starting again by name

What the first step of `by` gave: along the quarters, each month a series of its own, so running = the month itself, and a row of 0 for each month in a quarter
it is no part of (the month 4 of the quarter 0)."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

DATA = """
CREATE TABLE people AS SELECT 1 AS id, DATE '2026-01-01' AS born UNION ALL SELECT 2, DATE '2026-03-15';
CREATE TABLE paid AS SELECT DATE '2026-01-01' + n AS day, 1 AS who, v FROM (VALUES (0, 1), (35, 2), (65, 4), (95, 8), (155, 16)) x(n, v);
CREATE TABLE late AS SELECT * FROM paid UNION ALL SELECT DATE '2026-03-15' + n, 2, v FROM (VALUES (0, 100), (20, 200), (80, 400)) x(n, v)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born", "axes": {"account": {"since": "born", "units": ["hour", "day", "week"]}},
                    "steps": {"life_two": 60, "life_part": ["0-29", "30-59", "60-179", "180+"], "life_gap": ["0-29", "60-89", "90-119"]}},
         "facts": {"paid": {"table": "paid", "date": "day", "entity": "who"}, "late": {"table": "late", "date": "day", "entity": "who"}},
         "measures": {"paid": {"fact": "paid", "agg": "sum", "expr": "v"}, "all_paid": {"fact": "late", "agg": "sum", "expr": "v"}, "so_far": {"expr": "running(paid)"},
                      "reached": {"agg": "max", "of": "so_far", "per": "life_month"}}}
JANUARY = {"cohort": ["2026-01-01", "2026-01-01"], "as_of": "2026-12-31"}


@pytest.fixture(scope="module")
def answer():
    con = duckdb.connect()
    con.execute(DATA)
    m = build(MODEL)
    engine, data = Engine(m, con=con), Data(m, con)

    def answer(formula: str, by: list[str], **request) -> list[tuple]:
        req = {"measures": ["f"], "formulas": {"f": formula}, "by": by, **JANUARY, **request}
        got = [tuple(r) for r in engine.run(req).rows]
        assert got == [tuple(r) for r in Evaluator(m, con, data).answer(req)], req
        return got
    yield answer
    con.close()


@pytest.mark.parametrize("by", [["life_month"], ["life_quarter", "life_month"], ["life_month", "life_quarter"], ["life_two", "life_month", "life_quarter"]])
def test_a_longer_step_is_a_label(answer, by):
    """The months 0 to 5, whatever longer steps stand beside them, in whichever order."""
    def f(formula: str) -> list:
        return [r[-1] for r in sorted(answer(formula, by), key=lambda r: r[by.index("life_month")])]
    assert f("paid") == [1, 2, 4, 8, 0, 16], "no month 4 of the first quarter"
    assert f("running(paid)") == [1, 3, 7, 15, 15, 31]
    assert f("previous(paid)") == [None, 1, 2, 4, 8, 0] and f("next(paid)") == [2, 4, 8, 0, 16, None] and f("previous(paid, 2)") == [None, None, 1, 2, 4, 8]
    assert f("first(paid)") == [1] * 6 and f("rank(paid)") == [5, 4, 3, 2, 6, 1]
    assert f("streak(paid > 0)") == [1, 2, 3, 4, 0, 1] and f("payback(paid, 7)") == [2] * 6
    assert f("expected(paid, 2)") == [None, None, 1.5, 3, 6, 4]


def test_a_restart_is_asked_by_name(answer):
    by = ["life_quarter", "life_month"]
    assert [r[-1] for r in answer("running(paid, life_quarter)", by)] == [1, 3, 7, 8, 8, 24]
    assert [r[-1] for r in answer("rank(paid, life_quarter)", by)] == [3, 2, 1, 2, 3, 1]
    assert [r[-2] for r in answer("running(paid)", by, subtotals=["life_quarter"]) if r[1] is None] == [7, 31], "the quarters among themselves"


def test_weeks_and_months_of_life_cut_each_other(answer):
    """The week 4 (days 28 to 34) lies in two months of 30 days, as a week of the calendar does: no one key to go along. A rank goes within both, and only the pairs a day of
    life has are rows: the month 1 has the weeks 4 to 8, not the weeks 0 to 3."""
    with pytest.raises(QueryError, match="life_month and life_week cut each other"):
        answer("running(paid)", ["life_month", "life_week"])
    rows = answer("paid", ["life_month", "life_week"])
    assert [k for m, k, _ in rows if m == 0] == [0, 1, 2, 3, 4] and [k for m, k, _ in rows if m == 1] == [4, 5, 6, 7, 8] and sum(v for *_, v in rows) == 31
    assert next(r[-1] for r in answer("rank(paid)", ["life_month", "life_week"]) if r[:2] == (5, 22)) == 1


def test_brackets_of_days(answer):
    """A month of 30 days says its bracket (0-29, 30-59, 60-179, 180+); so does a bracket its longer one. A run goes from a bracket to the next one, not over days in none."""
    assert [r[-1] for r in answer("running(paid)", ["life_part", "life_month"])] == [1, 3, 7, 15, 15, 31]
    assert [r[-1] for r in answer("streak(paid > 0)", ["life_part"])] == [1, 2, 3]
    assert [r[-1] for r in answer("streak(paid > 0)", ["life_gap"])] == [1, 1, 2], "days 30 to 59 are in no bracket"
    with pytest.raises(QueryError, match="life_part and life_quarter cut each other"):
        answer("running(paid)", ["life_part", "life_quarter"])


def test_steps_by_the_calendar_need_the_month_a_life_starts_in(answer):
    """Customer 1 starts in January: his calendar months 0, 1, 2 are the quarter 0. Customer 2 starts in March: his month 0 is, his months 1 and 2 (April, May) are the quarter 1."""
    by, asked = ["cohort_month", "life_calendar_quarter", "life_calendar_month"], {"cohort": ["2026-01-01", "2026-03-31"], "as_of": "2026-08-31"}
    rows = [r for r in answer("running(all_paid)", by, **asked) if r[-1]]
    assert [r[1:] for r in rows if r[0] == dt.date(2026, 1, 1)] == [(0, 0, 1), (0, 1, 3), (0, 2, 7), (1, 3, 15), (1, 4, 15), (1, 5, 31)]
    assert [r[1:] for r in rows if r[0] == dt.date(2026, 3, 1)] == [(0, 0, 100), (1, 1, 300), (1, 2, 300), (1, 3, 700)]
    with pytest.raises(QueryError, match="depends on the month the life starts in"):
        answer("running(all_paid)", by[1:], **asked)


def test_the_keys_of_one_axis(answer):
    """The day of the account says its week: 0, 35, 65, 95, 155 are in the weeks 0, 5, 9, 13, 22. An hour counts from a moment, a day from a date."""
    for by in (["account_day", "account_week"], ["account_week", "account_day"]):
        assert [r[-1] for r in answer("running(paid)", by)] == [1, 3, 7, 15, 31]
    with pytest.raises(QueryError, match="account_day and account_hour cut each other"):
        answer("running(paid)", ["account_day", "account_hour"])


def test_a_curve_goes_along_the_finer_step(answer):
    """The share kept from step to step, of cohorts of 1 (January) by the month of life: 2 / 1, 4 / 2, 8 / 4, 0 / 8: the curve 1, 2, 4, 8, 0, 0."""
    for by in (["cohort_month", "life_month"], ["cohort_month", "life_quarter", "life_month"]):
        assert [r[-1] for r in answer("survival(paid)", by)] == [1, 2, 4, 8, 0, 0]
        assert [r[-2] for r in answer("projected(paid)", by)] == [1, 2, 4, 8, 0, 16]
    with pytest.raises(QueryError, match="cut each other"):
        answer("survival(paid)", ["cohort_month", "life_month", "life_week"])


def test_a_nested_measure_reads_the_months_of_a_quarter_of_life(answer):
    """The largest running sum among the months of each quarter of life, with the months before it: 7, 31."""
    assert [r[-1] for r in answer("reached", ["life_quarter"])] == [7, 31]


@pytest.mark.parametrize("dialect", list(DIALECTS))
def test_every_database_compiles_it(dialect):
    e = Engine(build(MODEL), dialect=dialect)
    for by in (["life_quarter", "life_month"], ["life_part", "life_month"], ["cohort_month", "life_calendar_year", "life_calendar_quarter"]):
        assert e.sql({"measures": ["f"], "formulas": {"f": "running(paid) + streak(paid > 0)"}, "by": by, **JANUARY})
