"""A key a window over dates holds rows for is a row of the answer, though it has none in the period (SEMANTICS section 5): what fell to
zero is seen. Every number below was counted by hand from the rows of DATA.

    spend      1 March C 40    5 March B 20    8 March A 10    10 March A 5, D 7
    clicks     6 March F       10 March A
    7 days up to 10 March (4 to 10): A 15, B 20, D 7, together 42; C's 40 are out of the window. On 10 March itself: A 5, D 7, together 12."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, build
from maratus.compiler import compile_query
from maratus.features import compile_features

DATA = """
CREATE TABLE spend AS SELECT * FROM (VALUES (DATE '2026-03-01', 'C', 40, 3), (DATE '2026-03-05', 'B', 20, 2), (DATE '2026-03-08', 'A', 10, 1),
                                            (DATE '2026-03-10', 'A', 5, 1), (DATE '2026-03-10', 'D', 7, 2)) v(day, campaign, cost, who);
CREATE TABLE clicks AS SELECT * FROM (VALUES (DATE '2026-03-06', 'F'), (DATE '2026-03-10', 'A')) v(day, campaign);
CREATE TABLE campaigns AS SELECT unnest(['A', 'B', 'C', 'D', 'F']) AS campaign;
CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-02'), (3, DATE '2026-03-01')) v(id, born)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"},
         "tables": {"campaigns": {"key": "campaign"}},
         "facts": {"spend": {"table": "spend", "date": "day", "entity": "who", "joins": {"campaigns": "campaign"}},
                   "clicks": {"table": "clicks", "date": "day", "joins": {"campaigns": "campaign"}}},
         "dimensions": {"campaign": {"table": "campaigns"}},
         "measures": {"cost": {"fact": "spend", "agg": "sum", "expr": "cost"}, "buys": {"fact": "spend", "agg": "count"}, "clicks": {"fact": "clicks", "agg": "count"},
                      "week": {"expr": "cost@last(7, day)"}, "typical_day": {"agg": "avg", "of": "cost", "per": "day"},
                      "week_each": {"agg": "max", "of": "week", "per": "entity"}}}
DAY = ["2026-03-10", "2026-03-10"]
AS_OF = "2026-03-10"


def d(day: int, month: int = 3) -> dt.date:
    return dt.date(2026, month, day)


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
        req, m = {"measures": list(measures), "by": ["campaign"], "as_of": AS_OF, **request}, build({**MODEL, **(model or {})})
        rows = [tuple(r) for r in Engine(m, con=con).run(req).rows]
        assert [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(req)] == rows
        return rows
    return ask


def test_a_campaign_that_spent_only_inside_the_window_is_a_row(ask):
    """B spent nothing on the 10th and 20 in the week: 0 and 20 (it was lost, and the rows added up to 22 beside a total of 42). C has nothing in either."""
    assert ask("cost", "cost@last(7, day)", period=DAY, totals=True) == [("A", 5, 15, False), ("B", 0, 20, False), ("D", 7, 7, False), (None, 12, 42, True)]


def test_alone_and_beside_a_measure_that_makes_no_rows(ask):
    """The window alone has the rows it has beside another measure, and so has one over every campaign: 42 in the rows of A, B, D."""
    assert ask("cost@last(7, day)", period=DAY) == [("A", 15), ("B", 20), ("D", 7)]
    assert ask("cost@last(7, day)@total(campaign)", period=DAY) == [("A", 42), ("B", 42), ("D", 42)]
    assert ask("cost@last(7, day)@ignore(period)", period=["2026-03-05", "2026-03-05"]) == [("A", 15), ("B", 20), ("D", 7)]     # the period lifted: as without one


def test_the_window_of_another_fact_makes_rows_too(ask):
    """F was only clicked, on the 6th: a row with a cost of 0."""
    assert ask("cost", "clicks@last(7, day)", period=DAY) == [("A", 5, 1), ("D", 7, 0), ("F", 0, 1)]


def test_by_day_without_a_period_from_the_first_row_to_as_of(ask):
    """The 4th has nothing in the 3 days up to it: no row. The 12th holds the 10th, the 13th nothing; as of the 11th there is no 12th."""
    want = [(d(1), 40), (d(2), 40), (d(3), 40), (d(5), 20), (d(6), 20), (d(7), 20), (d(8), 10), (d(9), 10), (d(10), 22), (d(11), 12), (d(12), 12)]
    assert ask("cost@last(3, day)", by=["day"], as_of="2026-03-20") == want
    assert ask("cost@last(3, day)", by=["day"], as_of="2026-03-11") == want[:-1]


def test_no_row_after_the_last_day_of_the_facts_data(ask):
    """With a watermark (10 March) the windows end there, though as_of is the 20th; with a `period` past it the days after are fill's, empty."""
    marked = {"facts": {**MODEL["facts"], "spend": {**MODEL["facts"]["spend"], "watermark": True}}}
    assert ask("cost@last(3, day)", by=["day"], as_of="2026-03-20", model=marked)[-1] == (d(10), 22)
    late = {"by": ["day", "campaign"], "period": ["2026-03-10", "2026-03-11"], "as_of": "2026-03-20", "model": marked}
    assert ask("cost@last(3, day)", fill=False, **late) == [(d(10), "A", 15), (d(10), "D", 7)]
    assert ask("cost@last(3, day)", **late) == [(d(10), "A", 15), (d(10), "D", 7), (d(11), "A", None), (d(11), "D", None)]


def test_fill_crosses_the_keys_the_window_found(ask):
    """On the 9th and the 10th the window of 7 days holds B, whose 5 March is in both; D is there from the 10th, 0 on the 9th."""
    assert ask("cost", "cost@last(7, day)", by=["day", "campaign"], period=["2026-03-09", "2026-03-10"]) == [
        (d(9), "A", 0, 10), (d(9), "B", 0, 20), (d(9), "D", 0, 0), (d(10), "A", 5, 15), (d(10), "B", 0, 20), (d(10), "D", 7, 7)]


def test_a_day_of_the_month_the_period_has_not_is_no_row(ask):
    """By day and day_of_month the 10th holds the rows of the 8th, which are of the day 8: no row (10 March, 8)."""
    assert ask("cost@last(3, day)", by=["day", "day_of_month"], period=DAY, fill=False) == [(d(10), 10, 12)]


def test_a_shifted_window_and_a_nested_one(ask):
    """A month later the same week, moved: the rows of 4 to 10 March. The typical day with a cost of the 3 days up to the 10th: A (10 + 5) / 2, D 7;
    per person, each campaign's week: B is a row by the window written inside the measure."""
    assert ask("cost@last(7, day)@shift(-1, month)", period=["2026-04-10", "2026-04-10"], as_of="2026-04-10") == [("A", 15), ("B", 20), ("D", 7)]
    assert ask("typical_day@last(3, day)", period=DAY) == [("A", 7.5), ("D", 7)]
    assert ask("week_each", "cost", period=DAY) == [("A", 15, 5), ("B", 20, 0), ("D", 7, 7)]


def test_where_small_groups_are_merged_a_window_makes_no_row(ask):
    """min_group: campaigns with fewer than 1 buy in the period are small, so B may not be shown by its window's rows."""
    small = {"min_group": "buys >= 1"}
    assert ask("cost", "cost@last(7, day)", period=DAY, model=small) == [("A", 5, 15, False), ("D", 7, 7, False)]
    assert ask("cost", "cost@last(7, day)", period=DAY, model=small, min_group=False) == [("A", 5, 15), ("B", 0, 20), ("D", 7, 7)]


@pytest.mark.parametrize("one_scan", [True, False])
def test_a_feature_table_has_the_keys_only_a_window_holds(con, one_scan):
    """As of the 5th the week holds B and C, as of the 10th A, B and D; F was only clicked, and has cost 0 (a count of clicks from the 6th on)."""
    m = build(MODEL)
    days = [d(5), d(10)]

    def rows(*measures: str) -> list[tuple]:
        f = compile_features(m, {"measures": list(measures), "by": ["campaign"]}, days, one_scan=one_scan)
        assert f.one_scan is one_scan
        return con.execute(f.sql).fetchall()
    assert rows("cost@last(7, day)") == [(d(5), "B", 20), (d(5), "C", 40), (d(10), "A", 15), (d(10), "B", 20), (d(10), "D", 7)]
    assert rows("cost", "clicks@last(7, day)") == [(d(5), "B", 20, 0), (d(5), "C", 40, 0), (d(10), "A", 15, 1), (d(10), "B", 20, 0), (d(10), "C", 40, 0),
                                                  (d(10), "D", 7, 0), (d(10), "F", 0, 1)]


def test_every_dialect_reads_the_ends_of_the_windows_before_the_rows():
    """Compiled for the seven databases: by day, over a period, with a part of the date, nested; no window that makes rows reads the rows (g)."""
    m = build(MODEL)
    for name in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        for more in ({"by": ["day", "campaign"]}, {"by": ["campaign"], "period": DAY}, {"by": ["month", "day_of_month"], "period": ["2026-02-10", "2026-03-10"]}):
            sql = compile_query(m, {"measures": ["cost", "cost@last(7, day)", "typical_day@last(3, day)"], "as_of": AS_OF, **more}, dialect=name).sql
            assert "clicks" not in sql and sql.lower().count("from g ") <= 2, (name, more)


UNDATED = {"tables": {"campaigns": {"key": "campaign"}}, "facts": {**MODEL["facts"], "all_spend": {"table": "all_spend", "date": "day", "entity": "who"}},
           "measures": {**MODEL["measures"], "spent": {"fact": "all_spend", "agg": "sum", "expr": "cost"}, "part": {"expr": "spent@last(7, day) / nullif(spent, 0) + 1"},
                        "part_each": {"agg": "avg", "of": "part", "per": "entity"}}}


def test_the_row_without_a_date_keeps_the_groups_of_a_measure_without_a_window(con, ask):
    """Person 1 spent 50 on no day: no window there, so 0 of 50, plus 1 = 1, whatever is asked beside it. 10 March: the week holds 15 of person 1 (5 that
    day: 3 + 1 = 4) and 27 of person 2 (7 that day: 27 / 7 + 1), the average of the two. (It was empty beside `spent`, whose row it is.)"""
    con.execute("CREATE OR REPLACE TABLE all_spend AS SELECT day, cost, who FROM spend UNION ALL SELECT NULL, 50, 1")
    tenth = pytest.approx((4 + 27 / 7 + 1) / 2)
    beside = ask("part_each", "spent", by=["day"], model=UNDATED, totals=True)
    assert beside[-2] == (None, 1, 50, False) and (d(10), tenth, 12, False) in beside
    assert ask("part_each", by=["day"], model=UNDATED)[-1] == (None, 1)
    assert ask("part_each", "spent", by=["day", "day_of_month"], model=UNDATED)[-1] == (None, None, 1, 50)
    assert (None, 1, 50) not in ask("part_each", "spent", by=["day"], model=UNDATED, period=DAY)


def test_a_row_another_measure_makes_keeps_the_value_of_the_window(con):
    """As of Tuesday 10 March a plan has a row on Sunday the 15th: by month and day_of_week that row (March, 7) shows the 10 spent on Sunday the 8th, though
    no window may end on a day of the month after as_of and so make the row itself. By hand: Sunday 10 of the last 7 days, Tuesday 5 + 7."""
    con.execute("CREATE OR REPLACE TABLE plan AS SELECT DATE '2026-03-15' AS day, 9 AS target")
    m = build({**MODEL, "facts": {**MODEL["facts"], "plan": {"table": "plan", "date": "day", "ahead": True}},
               "measures": {**MODEL["measures"], "target": {"fact": "plan", "agg": "sum", "expr": "target"}}})
    req = {"by": ["month", "day_of_week"], "period": ["2026-03-10", "2026-03-31"], "as_of": AS_OF, "fill": False}
    rows = [tuple(r) for r in Engine(m, con=con).run({"measures": ["target", "cost@last(7, day)"], **req}).rows]
    assert rows == [(d(1), 2, 0, 12), (d(1), 7, 9, 10)]
    assert [tuple(r) for r in Engine(m, con=con).run({"measures": ["cost@last(7, day)"], **req}).rows] == [(d(1), 2, 12)]


def test_a_period_after_as_of_has_no_row_though_a_measure_lifts_it(ask):
    """The cost of all time less that of the week, per person: `cost@ignore(period)` has groups whatever `period`. In May nothing is known as of 10 March, no window ends
    there: no row. (Four campaigns with an empty value were shown.) In the period of 10 March it is C's 40 too, its 0 beside: a group by the measure that lifts the period."""
    older = {"measures": {**MODEL["measures"], "before": {"expr": "cost@ignore(period) - coalesce(cost@last(7, day), 0)"}, "older": {"agg": "sum", "of": "before", "per": "entity"}}}
    assert ask("older", model=older, period=["2026-05-01", "2026-05-31"]) == []
    assert ask("older", "cost", model=older, period=DAY) == [("A", 0, 5), ("B", 0, 0), ("C", 40, 0), ("D", 0, 7)]


def test_a_window_without_a_value_of_per_has_no_row(con, ask):
    """The largest cost of a place in the week: on the 10th A was bought in Rome (15 in the week), B in no known place (its 20 are in no group), D in Oslo (7):
    two rows, and none for B, as `best_place` without a window has none for it on the 5th."""
    con.execute("""CREATE OR REPLACE TABLE placed AS SELECT *, CASE campaign WHEN 'A' THEN 'Rome' WHEN 'D' THEN 'Oslo' END AS place FROM spend""")
    placed = {"facts": {"spend": {"table": "placed", "date": "day", "entity": "who", "joins": {"campaigns": "campaign"}}},
              "dimensions": {**MODEL["dimensions"], "place": {"table": "placed"}},
              "measures": {"cost": MODEL["measures"]["cost"], "best_place": {"agg": "max", "of": "cost", "per": "place"}}}
    assert ask("best_place@last(7, day)", model=placed, period=DAY) == [("A", 15), ("D", 7)]
    assert ask("best_place", model=placed, period=["2026-03-05", "2026-03-05"]) == []
    assert ask("best_place@last(7, day)", "cost@last(7, day)", model=placed, period=DAY) == [("A", 15, 15), ("B", None, 20), ("D", 7, 7)]


def test_a_window_outside_the_day_of_life_or_the_hour_has_the_rows_of_the_period(con, ask):
    """Every measure is counted outside the key, by which a window is not counted: the rows are the days of life with a row (C on day 0, B on day 3, A on day 7, D on
    day 8; day 9 only 1 has lived), or the hours of the period, each with the week's 42. (It was refused: the rows were asked of the window by day of life.)"""
    lives = {"by": ["life_day"], "cohort": ["2026-03-01", "2026-03-02"], "fill": False}
    assert ask("cost", **lives) == [(0, 40), (3, 20), (7, 10), (8, 7)]
    assert ask("cost@last(7, day)@total(life_day)", **lives) == [(0, 42), (3, 42), (7, 42), (8, 42)]
    assert ask("typical_day@last(7, day)@total(life_day)", **lives) == [(0, 14), (3, 14), (7, 14), (8, 14)]
    con.execute("CREATE OR REPLACE TABLE timed AS SELECT *, day + to_hours(8 + who) AS at FROM spend")
    timed = {"facts": {"spend": {"table": "timed", "date": "day", "time": "at", "entity": "who"}}, "dimensions": {}, "measures": {"cost": MODEL["measures"]["cost"]}, "tables": {}}
    nine, ten = dt.datetime(2026, 3, 10, 9), dt.datetime(2026, 3, 10, 10)
    assert ask("cost@last(7, day)@total(hour)", model=timed, by=["hour"], period=DAY, fill=False) == [(nine, 42), (ten, 42)]
