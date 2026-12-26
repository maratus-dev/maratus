"""The groups of a nested measure per a calendar grain under a shift are the periods of the rows' OWN dates (SEMANTICS section 5): the shift says in which row of
the answer a day is shown, not which days are one (docs/design/nested-contexts.md, decision 8). Every number below was counted by hand from DATA.

    cost    Wed 28 January 70    Sat 31 January 35    Mon 2 February 14    Wed 4 February 7

A month back 28 and 31 January both move to 28 February. January's average day is (70 + 35) / 2 = 52.5, and so it is in February's row beside it; the two
were one day of 105 there until 23 Dec 2026."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator, Refused
from reference.data import Data

from maratus import Engine, QueryError, build

DATA = """
CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-01-28', 'A', 70), (DATE '2026-01-31', 'B', 35), (DATE '2026-02-02', 'A', 14), (DATE '2026-02-04', 'C', 7)) v(day, who, cost);
CREATE TABLE people AS SELECT * FROM (VALUES ('A', DATE '2026-01-28'), ('B', DATE '2026-01-31'), ('C', DATE '2026-02-04')) v(id, born);
CREATE TABLE visits AS SELECT * FROM (VALUES (DATE '2026-01-31', 2), (DATE '2026-02-04', 5)) v(day, n);
CREATE TABLE plans AS SELECT * FROM (VALUES ('A', DATE '2026-01-01', DATE '2026-01-31', 10), ('B', DATE '2026-01-01', NULL, 4)) v(who, since, until, fee)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"},
         "facts": {"sales": {"table": "sales", "date": "day", "entity": "who"}, "visits": {"table": "visits", "date": "day", "gaps": "empty"},
                   "plans": {"table": "plans", "from": "since", "to": "until", "entity": "who"}},
         "measures": {"cost": {"fact": "sales", "agg": "sum", "expr": "cost"}, "seen": {"fact": "visits", "agg": "sum", "expr": "n"},
                      "typical": {"agg": "avg", "of": "cost", "per": "day"}, "best": {"agg": "max", "of": "cost", "per": "day"},
                      "days": {"agg": "count", "of": "cost", "per": "day"}, "weekly": {"agg": "avg", "of": "cost", "per": "week"},
                      "monthly": {"agg": "avg", "of": "cost", "per": "month"}, "each_day": {"agg": "count", "of": "cost", "per": ["entity", "day"]},
                      "before": {"expr": "cost@shift(-1, month)"}, "typical_before": {"agg": "avg", "of": "before", "per": "day"},
                      "per_visit": {"expr": "coalesce(seen, 100) + 0 * cost"}, "visit_day": {"agg": "sum", "of": "per_visit", "per": "day"},
                      "fees": {"fact": "plans", "agg": "sum", "expr": "fee"}, "typical_fees": {"agg": "avg", "of": "fees", "per": "day"},
                      "weekly_fees": {"agg": "avg", "of": "fees", "per": "week"}, "avg_week": {"agg": "avg", "of": "cost@last(7, day)", "per": "day"}},
         "modifiers": {"no_top1": {"trim": {"measure": "cost", "drop_largest": 1}}}}
FEB, MAR, JAN = dt.date(2026, 2, 1), dt.date(2026, 3, 1), dt.date(2026, 1, 1)
BY = {"by": ["month"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-02-28"}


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
        req, m = {"measures": list(measures), "by": [], "as_of": "2026-02-28", **request}, build(MODEL)
        rows = [tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in Engine(m, con=con).run(req).rows]
        want = [tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in Evaluator(m, con, Data(m, con)).answer(req)]
        assert want == rows
        return rows
    return ask


def test_the_typical_day_of_the_month_before(ask):
    """February beside January: the total 105, its average day 52.5, its best 70, of 2 days; the average fell by 42, by 80 %."""
    assert ask("cost@shift(-1, month)", "typical@shift(-1, month)", "best@shift(-1, month)", "days@shift(-1, month)", **BY) == [(FEB, 105, 52.5, 70, 2)]
    assert ask("typical", "typical@delta(-1, month)", "typical@relative_change(-1, month)", **BY) == [(FEB, 10.5, -42, -0.8)]
    assert ask("typical@parallel(-1, month)", **BY) == [(FEB, 52.5)]
    assert ask("typical@shift(-1, month)", period=["2026-02-01", "2026-02-28"]) == [(52.5,)]


def test_by_day_the_28th_shows_four_days_of_january(ask):
    """The row of 28 February holds the 28th to the 31st of January (their sum stays 105, so that a month's days add up to the month before): on average 52.5."""
    assert ask("cost@shift(-1, month)", "typical@shift(-1, month)", by=["day"], fill=False) == [(dt.date(2026, 2, 28), 105, 52.5)]


def test_a_week_is_the_week_it_was(ask):
    """Both days of January are in the week of Monday the 26th: one week of 105, though the days moved to February lie in the weeks of 23 February. A week ahead by 3 days:
    14 and 7 were in one week and stay in it."""
    assert ask("weekly@shift(-1, month)", **BY) == [(FEB, 105)]
    assert ask("weekly@shift(3, day)", "weekly", period=["2026-01-20", "2026-02-28"]) == [(63, 63)]
    assert ask("monthly@shift(-1, week)", "monthly", period=["2026-01-01", "2026-02-28"]) == [(63, 63)]


def test_with_another_key_a_trim_and_a_life_window(ask):
    """Per person and day: two groups. Without January's best customer, A, its average day is B's 35; the trim ranks in the row, not in the day. In their first
    two days of life A spent 70 and B 35, of cohorts of two days."""
    assert ask("each_day@shift(-1, month)", "typical@no_top1@shift(-1, month)", **BY) == [(FEB, 2, 35)]
    assert ask("typical@D2@shift(-1, month)", **{**BY, "as_of": "2026-03-31"}) == [(FEB, 52.5)]


def test_a_shift_written_inside_moves_the_day_of_each_group(ask):
    """typical_before asks each day of February for the cost of the day a month before it: the 28th has 105, as the measure by day has. There the days are February's."""
    assert ask("typical_before", **BY) == [(FEB, 105)]


def test_a_window_on_it_goes_over_the_days_before_the_shift(ask):
    """The 28 days up to 31 January, the day the shift reads: 28 and 31 January, 52.5."""
    assert ask("typical@last(28, day)@shift(-1, month)", **BY) == [(FEB, 52.5)]


def test_a_day_a_fact_has_no_row_on_is_empty_there(ask):
    """Nobody counted the visits of 28 January (`gaps: empty`): 100 stands for them, and 2 for the 31st, as in January itself."""
    assert ask("visit_day", by=["month"], period=["2026-01-01", "2026-01-31"]) == [(JAN, 102)]
    assert ask("visit_day@shift(-1, month)", **BY) == [(FEB, 102)]


def test_a_level_read_each_day_of_the_month_before(ask):
    """A pays 10 up to 30 January, B 4 all along: 14 on thirty days and 4 on the 31st, (14 * 30 + 4) / 31 a day in January, and so in February's row beside it (over the
    28 days of February's calendar it was (14 * 27 + 4) / 28 = 13.64). As of 10 February its row holds the first ten days, whole months all of January. The row of 28 February
    holds four days, three of 14 and one of 4."""
    january = 13.677419
    assert ask("typical_fees", by=["month"], period=["2026-01-01", "2026-01-31"]) == [(JAN, january)]
    assert ask("typical_fees@shift(-1, month)", **BY) == [(FEB, january)]
    assert ask("typical_fees@shift(-1, month)", period=["2026-02-01", "2026-02-28"]) == [(january,)]
    assert ask("typical_fees@shift(-1, month)", "typical_fees@parallel(-1, month)", **{**BY, "as_of": "2026-02-10"}) == [(FEB, 14, january)]
    assert ask("typical_fees@shift(-1, month)", by=["day"], fill=False)[-1] == (dt.date(2026, 2, 28), 11.5)
    assert ask("typical_fees@shift(-1, month)", by=["day"], period=["2026-03-29", "2026-03-31"], as_of="2026-03-31") == [(dt.date(2026, 3, d), None) for d in (29, 30, 31)]


def test_a_window_that_ends_at_each_day_of_the_month_before(ask):
    """The 7 days up to 28, 29, 30 and 31 January: 70, 70, 70, 105, on average 78.75 in January and in February's row; February's own days up to the 28th: 105, 119, 119,
    56, 56, 56, 21, 21, 7, 7 (after the 10th nothing is left in a week), on average 56.7."""
    assert ask("avg_week", by=["month"]) == [(JAN, 78.75), (FEB, 56.7)]
    assert ask("avg_week@shift(-1, month)", "avg_week@delta(-1, month)", by=["month"], fill=False)[1] == (FEB, 78.75, -22.05)


def test_what_it_refuses(con):
    """Days of a state or a window moved by the shift: not under a trim, which ranks in the answer's row, a life window, a part of a date; per week it is not built."""
    m = build(MODEL)
    for ref, by in [("typical_fees@no_top1@shift(-1, month)", ["month"]), ("weekly_fees@shift(-1, month)", ["month"]), ("typical_fees@shift(-1, month)", ["month", "day_of_month"])]:
        req = {"measures": [ref], **BY, "by": by}
        with pytest.raises(QueryError, match="not built|built per day only"):
            Engine(m, con=con).run(req)
        with pytest.raises(Refused):
            Evaluator(m, con, Data(m, con)).answer(req)


def test_it_compiles_for_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(MODEL), dialect=dialect).compile({"measures": ["typical@delta(-1, month)", "weekly@parallel(-1, month)", "typical@D2@shift(-1, month)", "typical_fees@shift(-1, month)", "avg_week@shift(-1, month)"], **BY}).sql
        assert "__date0" in sql, dialect
