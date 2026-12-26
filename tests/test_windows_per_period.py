"""A window over dates written in the formula of a nested measure whose `per` holds a calendar grain ends at each group's own period (SEMANTICS
section 5, docs/design/nested-contexts.md decision 7). Every number below was counted by hand from the rows of DATA.

    cost       28 January A 70     31 January B 35     2 February A 14     4 February C 7

    a day of February           1            2            3            4            5       average
    the 7 days up to it    26 Jan-1     27 Jan-2     28 Jan-3     29 Jan-4     30 Jan-5
    their cost           70+35 = 105  105+14 = 119      119      35+14+7 = 56     56       455 / 5 = 91

What it was before (one window, up to the row's last day, cut into its days): 35, 14 and 7, on average 18.67: no day before the 30th of January read."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator, Refused
from reference.data import Data

from maratus import Engine, QueryError, build

DATA = """
CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-01-28', 'A', 70), (DATE '2026-01-31', 'B', 35), (DATE '2026-02-02', 'A', 14),
                                            (DATE '2026-02-04', 'C', 7)) v(day, who, cost);
CREATE TABLE people AS SELECT * FROM (VALUES ('A', DATE '2026-01-28'), ('B', DATE '2026-01-31'), ('C', DATE '2026-02-04')) v(id, born);
-- flights late in a month: X from May to September (five running); Y in January, February and from April to June; Z from February to July (six)
CREATE TABLE late AS SELECT flight, make_date(2026, m, 9) AS day FROM (VALUES ('X', [5, 6, 7, 8, 9]), ('Y', [1, 2, 4, 5, 6]), ('Z', [2, 3, 4, 5, 6, 7])) v(flight, ms),
                                                              unnest(ms) u(m);
CREATE TABLE flights AS SELECT unnest(['X', 'Y', 'Z']) AS flight"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"},
         "tables": {"flights": {"key": "flight"}},
         "facts": {"sales": {"table": "sales", "date": "day", "entity": "who"}, "late": {"table": "late", "date": "day", "joins": {"flights": "flight"}}},
         "dimensions": {"flight": {"table": "flights"}},
         "measures": {"cost": {"fact": "sales", "agg": "sum", "expr": "cost"}, "buys": {"fact": "sales", "agg": "count"},
                      "avg_week": {"agg": "avg", "of": "cost@last(7, day)", "per": "day"},
                      "days": {"agg": "count", "of": "cost@last(7, day)", "per": "day"},
                      "typical": {"agg": "avg", "of": "cost", "per": "day"},
                      "kept_week": {"agg": "avg", "of": "cost@last(7, day)@no_top1", "per": "day"},
                      "largest": {"agg": "max", "of": "cost@last(7, day)", "per": "entity"},
                      "avg_largest": {"agg": "avg", "of": "largest", "per": "day"},
                      "ticket": {"expr": "cost@last(7, day) / buys@last(7, day)"}, "best_ticket": {"agg": "max", "of": "ticket", "per": "entity"},
                      "avg_best_ticket": {"agg": "avg", "of": "best_ticket", "per": "day"},
                      "late_months": {"fact": "late", "agg": "count"},
                      "fifth": {"expr": "CASE WHEN late_months@last(5, month) = 5 AND late_months@last(6, month) < 6 THEN 1 ELSE 0 END"},
                      "runs": {"agg": "sum", "of": "fifth", "per": ["flight", "month"]},
                      "three_months": {"agg": "max", "of": "late_months@last(3, month)", "per": "month"}},
         "modifiers": {"no_top1": {"trim": {"measure": "cost", "drop_largest": 1}}}}
FEBRUARY = {"period": ["2026-02-01", "2026-02-05"], "as_of": "2026-02-05"}
YEAR = {"period": ["2026-01-01", "2026-12-31"], "as_of": "2026-12-31"}
FEB, JAN = dt.date(2026, 2, 1), dt.date(2026, 1, 1)


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


@pytest.fixture(scope="module")
def ask(con):
    """The rows of a request, those of the reference too."""
    def ask(*measures: str, model: dict | None = None, **request) -> list[tuple]:
        req, m = {"measures": list(measures), "by": [], **request}, build({**MODEL, **(model or {})})
        rows = [tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in Engine(m, con=con).run(req).rows]
        want = [tuple(round(v, 6) if isinstance(v, float) else v for v in r) for r in Evaluator(m, con, Data(m, con)).answer(req)]
        assert want == rows
        return rows
    return ask


def test_the_window_ends_at_each_day_and_reads_the_days_before_the_row(ask):
    """91 in February's row and in the answer's one row; by day the window of the day itself; January without `period`: 70, 70, 70 and 105 from the 28th on.
    A window on the measure stays the days of the row's window: (35 + 14 + 7) / 3."""
    assert ask("cost", "avg_week", "days", by=["month"], **FEBRUARY) == [(FEB, 21, 91, 5)]
    assert ask("avg_week", "days", **FEBRUARY) == [(91, 5)]
    assert [r[1:] for r in ask("cost@last(7, day)", "avg_week", by=["day"], **FEBRUARY)] == [(v, v) for v in (105, 119, 119, 56, 56)]
    assert ask("avg_week", "days", by=["month"], as_of="2026-02-05", totals=True) == [(JAN, 78.75, 4, False), (FEB, 91, 5, False), (None, 85.555556, 9, True)]
    assert ask("typical@last(7, day)", by=["month"], **FEBRUARY) == [(FEB, 18.666667)]
    # @ignore(period): the nine days without `period`, as in the total above (the three of `period`, 114.33, until its groups followed what it reads)
    assert ask("avg_week@ignore(period)", "days@ignore(period)", period=["2026-02-01", "2026-02-03"], as_of="2026-02-05") == [(85.555556, 9)]


def test_a_trim_ranks_in_the_window_of_each_day(ask):
    """A has the most up to the 3rd (70, then 84): 35 is left; on the 4th and the 5th B's 35 is the most: 14 + 7. (35 * 3 + 21 * 2) / 5 = 29.4.
    Ranked once in the row's last window, which B leads, it was 70, 84, 84, 21, 21: 56."""
    assert ask("kept_week", by=["month"], **FEBRUARY) == [(FEB, 29.4)]
    assert ask("avg_week@no_top1", by=["month"], **FEBRUARY) == [(FEB, 29.4)]


def test_a_measure_per_customer_under_the_days_is_counted_in_each_days_window(ask):
    """The largest customer of the week up to each day: 70, 84, 84, 35, 35, on average 61.6. The best ticket: A has 70 / 1, then 84 / 2 = 42 twice, then
    B 35 twice: 44.8. By itself, per customer, the window ends on the row's last day as before."""
    assert ask("avg_largest", "avg_best_ticket", "largest", "best_ticket", by=["month"], **FEBRUARY) == [(FEB, 61.6, 44.8, 35, 35)]


def test_runs_of_five_late_months_are_counted(ask):
    """X reaches its fifth month running in September and Z in June (its sixth in July is not another run); Y never has five: 2 runs. Every flight-month saw its
    own month only before: 0. The most late months in any three running: 3 for each, Y's from April to June."""
    assert ask("runs", **YEAR) == [(2,)]
    assert ask("runs", by=["flight"], **YEAR) == [("X", 1), ("Y", 0), ("Z", 1)]
    assert ask("three_months", by=["flight"], **YEAR) == [("X", 3), ("Y", 3), ("Z", 3)]
    assert ask("runs", by=["quarter"], **YEAR)[1:3] == [(dt.date(2026, 4, 1), 1), (dt.date(2026, 7, 1), 1)]


def test_moved_by_weeks_every_day_reads_the_week_before_its_own(ask):
    """A week back the days 4 and 5 read the weeks up to the 28th and the 29th of January, 70 each; before them there is nothing. By months the
    days are January's own (test_shifted_groups.py); with months for groups, the three months up to April, May and June hold 5, 6 and 8 late flight-months, and the third quarter shows the second's 8."""
    assert ask("avg_week@shift(-1, week)", "days@shift(-1, week)", by=["month"], **FEBRUARY) == [(FEB, 70, 2)]
    assert ask("three_months@shift(-1, quarter)", by=["quarter"], **YEAR)[2] == (dt.date(2026, 7, 1), 8)


def test_what_it_refuses(con):
    """A second window (which days it would choose is not built), the same one too; a shift by months of windows that end at days."""
    m = build(MODEL)
    for ref, why in [("avg_week@last(7, day)", "end at each day it goes over, already inside"), ("avg_week@last(3, day)", "already inside another window"),
                     ("avg_week@no_top1@shift(-1, month)", "cuts or merges days"), ("avg_week@D7@relative_change(-1, year)", "previous")]:
        req = {"measures": [ref], "by": ["month"], "as_of": "2026-02-28"}
        with pytest.raises(QueryError, match=why):
            Engine(m, con=con).run(req)
        with pytest.raises(Refused):
            Evaluator(m, con, Data(m, con)).answer(req)


def test_in_the_row_of_the_merged_small_groups_it_is_empty_as_a_window_is(con, ask):
    model = {"min_group": "late_months >= 6"}
    assert ask("three_months", "late_months", by=["flight"], model=model, **YEAR) == [("Z", 3, 6, False), (None, None, 10, True)]
    # alone, its rows are those of the measure without its windows, its values its own: 3 late months in three for Z, not the 1 of a month
    assert ask("three_months", by=["flight"], model=model, **YEAR) == [("Z", 3, False), (None, None, True)]


def test_the_explanation_says_where_the_windows_end():
    engine = Engine(build(MODEL))
    assert "with rows, each window ending at that period, of cost@last(7, day), counted per day" in engine.explain("avg_week")
    assert "with rows in the window of each row of" in engine.explain("best_ticket")


def test_it_compiles_for_every_database():
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"):
        sql = Engine(build(MODEL), dialect=dialect).compile({"measures": ["runs", "kept_week", "avg_best_ticket"], "by": ["quarter"], **YEAR}).sql
        assert sql.count("GROUP BY") > 3, dialect
