"""Along which key the calculations over the rows go (SEMANTICS section 5): the finest key of the date; its quarter and its year are only names of the row.

Sales of two regions, one a month, read as of 28 February 2026. Counted by hand:

    month     Nov 2025   Dec   Jan 2026   Feb        by year and month
    N            10       20      30       40        running(sales)         60  130  210  300      the months so far, over New Year
    S            50       50      50       50        running(sales, year)   60  130   80  170      starting again in January
    both         60       70      80       90        previous(sales)         -   60   70   80

What the first key of `by` gave until 23 Dec 2026: along the years, each month a series of its own, so running = 60, 70, 80, 90 (the month itself), previous
empty in every row; with the order swapped (month, year) the other answer, 60, 130, 80, 170."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

DATA = """
CREATE TABLE sales AS SELECT day, region, amount, who FROM (VALUES (DATE '2025-11-10', 'N', 10, 1), (DATE '2025-12-10', 'N', 20, 1), (DATE '2026-01-10', 'N', 30, 2),
  (DATE '2026-02-10', 'N', 40, 1), (DATE '2025-11-20', 'S', 50, 1), (DATE '2025-12-20', 'S', 50, 2), (DATE '2026-01-20', 'S', 50, 2), (DATE '2026-02-20', 'S', 50, 1)) v(day, region, amount, who);
CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2025-11-01'), (2, DATE '2025-12-01')) v(id, born)"""
MODEL = {"entity": {"table": "people", "key": "id", "anchor": "born"}, "facts": {"sales": {"table": "sales", "date": "day", "entity": "who"}},
         "dimensions": {"region": {"table": "sales"}},
         "measures": {"sales": {"fact": "sales", "agg": "sum", "expr": "amount"}, "so_far": {"expr": "running(sales)"}, "goal": {"expr": "sales * 0 + 200"},
                      "reached": {"agg": "max", "of": "so_far", "per": "month"}}}
SPAN = {"period": ["2025-11-01", "2026-02-28"], "as_of": "2026-02-28"}
MONTHS = [dt.date(2025, 11, 1), dt.date(2025, 12, 1), dt.date(2026, 1, 1), dt.date(2026, 2, 1)]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(DATA)
    yield con
    con.close()


@pytest.fixture(scope="module")
def answer(con):
    m = build(MODEL)
    engine, data = Engine(m, con=con), Data(m, con)

    def answer(formula: str, by: list[str], **request):
        req = {"measures": ["f"], "formulas": {"f": formula}, "by": by, **SPAN, **request}
        got = engine.run(req)
        assert [tuple(r) for r in got.rows] == [tuple(r) for r in Evaluator(m, con, data).answer(req)], req
        return got
    return answer


@pytest.fixture(scope="module")
def values(answer):
    """The values of a formula, in the order of the months."""
    def values(formula: str, by: list[str], **request) -> list:
        got = answer(formula, by, **request)
        at = got.columns.index(next(k for k in ("month", "cohort_month") if k in by))
        return [r[got.columns.index("f")] for r in sorted(got.rows, key=lambda r: r[at])]
    return values


@pytest.mark.parametrize("by", [["month"], ["year", "month"], ["month", "year"], ["quarter", "month"], ["month", "month_of_year"], ["year", "quarter", "month"]])
def test_a_label_changes_no_answer(values, by):
    """By month alone, beside its year, its quarter, its number, in any order: the same months, the same numbers."""
    assert values("running(sales)", by) == [60, 130, 210, 300]
    assert values("previous(sales)", by) == [None, 60, 70, 80] and values("next(sales, 2)", by) == [80, 90, None, None]
    assert values("sales / first(sales)", by) == pytest.approx([1, 70 / 60, 80 / 60, 1.5])
    assert values("rank(sales)", by) == [4, 3, 2, 1] and values("average(sales)", by) == [75] * 4
    assert values("payback(sales, goal)", by) == [MONTHS[2]] * 4 and values("streak(sales > 60)", by) == [0, 1, 2, 3]
    assert values("expected(sales, 2)", by) == [None, None, 65, 75], "a score reads the months whole, though 2026 is not"


def test_a_restart_is_asked_by_name(values):
    assert values("running(sales, year)", ["year", "month"]) == [60, 130, 80, 170]
    assert values("previous(sales, year)", ["month", "year"]) == [None, 60, None, 80]
    assert values("rank(sales, quarter)", ["quarter", "month"]) == [2, 1, 2, 1]


def test_a_forecast_goes_along_the_months(answer):
    """The line through 60, 70, 80, 90: March 100, April 110, in the rows of 2026; two rows more, not two years of months."""
    for by in (["month"], ["year", "month"], ["month", "month_of_year"], ["year", "month_of_year"], ["quarter", "month_of_year"]):
        got = answer("forecast(sales, 2, linear)", by)
        assert [r[-2] for r in got.rows] == pytest.approx([60, 70, 80, 90, 100, 110]) and [r[-1] for r in got.rows] == [False] * 4 + [True] * 2


def test_a_forecast_beside_a_month_number(answer):
    """By year and month number the rows to come are those by month: over New Year (read on 31 December, January and February are 70 each, as December), and in a period that
    goes on to June (March 100, April 110, May and June nothing known: empty, in every measure). The days of a month the same way."""
    got = answer("forecast(sales, 2, naive)", ["year", "month_of_year"], period=["2025-11-01", "2025-12-31"], as_of="2025-12-31")
    assert [tuple(r) for r in got.rows] == [(dt.date(2025, 1, 1), 11, 60, False), (dt.date(2025, 1, 1), 12, 70, False), (dt.date(2026, 1, 1), 1, 70, True), (dt.date(2026, 1, 1), 2, 70, True)]
    half = {"measures": ["sales", "f"], "period": ["2025-11-01", "2026-06-30"]}
    for by in (["month"], ["year", "month_of_year"]):
        rows = answer("forecast(sales, 2, linear)", by, **half).rows
        assert [r[-3] for r in rows] == [60, 70, 80, 90, None, None, None, None]
        assert [r[-2] for r in rows] == [pytest.approx(v) for v in (60, 70, 80, 90, 100, 110)] + [None, None]
    days = answer("forecast(sales, 3, naive)", ["month", "day_of_month"], period=["2026-02-01", "2026-02-20"], as_of="2026-02-27")
    assert [r[1] for r in days.rows if r[-1]] == [21, 22, 23] and [r[-2] for r in days.rows if r[-1]] == [50] * 3


def test_a_month_two_keys_tell_is_after_as_of_too():
    """Beside a plan known ahead (March 5, April 7) the sales of March are not known on 28 February: empty by year and month number, as by month (they were 0)."""
    own = duckdb.connect()
    own.execute(DATA)
    own.execute("CREATE TABLE plan AS SELECT * FROM (VALUES (DATE '2026-02-01', 90), (DATE '2026-03-01', 5), (DATE '2026-04-01', 7)) v(day, amount)")
    m = build({**MODEL, "facts": {**MODEL["facts"], "plan": {"table": "plan", "date": "day", "ahead": True}},
               "measures": {**MODEL["measures"], "planned": {"fact": "plan", "agg": "sum", "expr": "amount"}}})
    for by in (["month"], ["year", "month_of_year"]):
        req = {"measures": ["sales", "planned"], "by": by, "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-02-28"}
        assert [r[-2:] for r in Engine(m, con=own).run(req).rows] == [(80, 0), (90, 90), (None, 5), (None, 7)] == [tuple(r[-2:]) for r in Evaluator(m, own, Data(m, own)).answer(req)]


def test_other_keys_stay_series_and_levels_too(answer):
    """N alone 10, 30, 60, 100; the subtotals of the months run among themselves, those of the years along the years."""
    got = answer("running(sales)", ["year", "month", "region"], subtotals=["month", "year"])
    assert [r[3] for r in got.rows if r[2] == "N"] == [10, 30, 60, 100]
    assert [r[3] for r in got.rows if r[1] is not None and r[2] is None] == [60, 130, 210, 300] and [r[3] for r in got.rows if r[1] is None] == [130, 300]


def test_the_rows_date_before_the_cohorts(answer):
    """Of cohorts and months the running sum goes along the months of each cohort, whichever comes first: cohort November buys 60, 20, 0, 90."""
    for by in (["cohort_month", "month"], ["month", "cohort_month"]):
        got = answer("running(sales)", by)
        at = by.index("cohort_month")
        assert [r[2] for r in sorted(got.rows, key=lambda r: r[1 - at]) if r[at] == MONTHS[0]] == [60, 80, 80, 170]
    assert [r[-1] for r in answer("running(sales)", ["cohort_quarter", "cohort_month"], fill=False).rows] == [170, 300]


def test_a_nested_measure_reads_the_months_of_a_quarter(answer):
    """The largest running sum of the months in a quarter: 130, then 300, with the months before it."""
    assert [r[-1] for r in answer("reached", ["quarter"]).rows] == [130, 300]


def test_a_rank_under_a_nested_measure_ranks_every_row(con):
    """The place of a shop in its month, on average over the shops: January A 5, B 3 and 9 sold in no shop, which is the first; A 2nd, B 3rd: 2.5. February A 4, B 6, none 5: 3rd
    and 1st: 2. Over the shops alone it would be 1.5 in every month (what the reference said). Under a window of two months A 9, B 9, none 14: both 2nd."""
    own = duckdb.connect()
    own.execute("CREATE TABLE sold AS SELECT * FROM (VALUES (DATE '2026-01-05', 'A', 5), (DATE '2026-01-06', 'B', 3), (DATE '2026-01-07', NULL, 9), (DATE '2026-02-05', 'A', 4), "
                "(DATE '2026-02-06', 'B', 6), (DATE '2026-02-07', NULL, 5)) v(day, shop, n)")
    m = build({"facts": {"sold": {"table": "sold", "date": "day"}}, "dimensions": {"shop": {"table": "sold"}},
               "measures": {"n": {"fact": "sold", "agg": "sum", "expr": "n"}, "place": {"expr": "rank(n)"}, "avg_place": {"agg": "avg", "of": "place", "per": "shop"}}})
    for ref, want in (("avg_place", [2.5, 2]), ("avg_place@last(2, month)", [2.5, 2])):
        req = {"measures": [ref], "by": ["month"], "as_of": "2026-02-28"}
        assert [r[1] for r in Engine(m, con=own).run(req).rows] == want == [r[1] for r in Evaluator(m, own, Data(m, own)).answer(req)]


def rows_as_dates(rows, by: list[str]) -> list[tuple]:
    """The rows of an answer with a year and a month number, or a month and a day number, by the date the two name, in its order."""
    def named(r) -> dt.date:
        at = dict(zip(by, r))
        return next(v for v in at.values() if isinstance(v, dt.date)).replace(**{w: at[p] for w, p in (("month", "month_of_year"), ("day", "day_of_month")) if p in at})
    return sorted((named(r), r[len(by)]) for r in rows)


@pytest.mark.parametrize("by", [["year", "month_of_year"], ["month_of_year", "year"], ["quarter", "month_of_year"]])
def test_a_year_and_a_month_number_name_a_month(answer, by):
    """A table laid out as year x month number: December 2025 is followed by January 2026, as by month (each month was alone, 60 70 80 90, until 23 Dec 2026)."""
    def f(formula: str) -> list:
        return [v for _, v in rows_as_dates(answer(formula, by).rows, by)]
    assert f("running(sales)") == [60, 130, 210, 300] and f("previous(sales)") == [None, 60, 70, 80] and f("rank(sales)") == [4, 3, 2, 1]
    assert f("payback(sales, goal)") == [MONTHS[2]] * 4 and f("streak(sales > 60)") == [0, 1, 2, 3] and f("current_streak(sales > 60)") == [3] * 4
    assert f("expected(sales, 2)") == [None, None, 65, 75] and f("average(sales)") == [75] * 4 and f("backtest_mae(sales, 1, naive)") == [10] * 4
    assert f("expected(sales, 2, mad)") == [None, None, 65, 75]
    if "year" in by:
        assert f("running(sales, year)") == [60, 130, 80, 170]
        assert f("running(sales, month_of_year)") == [60, 70, 80, 90], "the same number of a month over the years, by name"


def test_days_named_by_two_or_three_keys(answer):
    """The eight days of sale, 10 50 20 50 30 50 40 50 in the order of time, however the day is named."""
    want = [10, 60, 80, 130, 160, 210, 250, 300]
    for by in (["month", "day_of_month"], ["day_of_month", "month"], ["year", "day_of_month", "month_of_year"]):
        assert [v for _, v in rows_as_dates(answer("running(sales)", by, fill=False).rows, by)] == want
    for by in (["week", "day_of_week"], ["week", "day_of_month"]):
        assert sorted(r[2] for r in answer("running(sales)", by, fill=False).rows) == want
    days = {k: [r[-1] for r in sorted(answer("previous(sales)", ["week", k]).rows, key=lambda r: r[:2])] for k in ("day_of_week", "day_of_month")}
    assert sorted(map(str, days["day_of_week"])) == sorted(map(str, days["day_of_month"])) and len(days["day_of_week"]) == 120


def test_a_day_two_keys_tell_has_no_day_a_month_before(answer):
    """In March the 29th, 30th and 31st have no day in February: empty by month and day of the month, as by day (0 there said that nothing was sold). 10 and 20 March show 40 and 50."""
    span = {"period": ["2026-03-01", "2026-03-31"], "as_of": "2026-04-30"}
    for by in (["day"], ["month", "day_of_month"], ["year", "month_of_year", "day_of_month"], ["week", "day_of_week"]):
        got = [r[-1] for r in sorted(answer("sales@shift(-1, month)", by, **span).rows)]
        assert got == [0] * 9 + [40] + [0] * 9 + [50] + [0] * 8 + [None] * 3, by
    assert [r[-1] for r in answer("sales@shift(-1, month)", ["day_of_month"], **span).rows][-3:] == [0] * 3, "a number of a day alone names no day"


def test_a_part_that_names_no_period_is_another_key_and_said(answer):
    """Mondays of a month and Mondays of the next: 10 November and 10 February are the Monday and the Tuesday of two months; the answer says that each weekday is a series."""
    got = answer("running(sales)", ["month", "day_of_week"], fill=False)
    assert [n.code for n in got.notes].count("SERIES_PER_PART") == 1
    tuesdays = [r[2] for r in got.rows if r[1] == 2]
    assert tuesdays == [50, 90]         # 20 January and 10 February 2026
    for by in (["month", "month_of_year"], ["year", "month_of_year"]):
        assert not any(n.code == "SERIES_PER_PART" for n in answer("running(sales)", by).notes)


@pytest.mark.parametrize(("formula", "by", "says"), [
    ("running(sales)", ["week", "month"], "cut each other"), ("zscore(sales, 2)", ["month", "week"], "zscore.*cut each other"),
    ("forecast(sales, 1, naive)", ["month", "day_of_week"], "leave day_of_week out"), ("forecast(sales, 1, naive)", ["year", "month_of_year", "day_of_week"], "leave day_of_week out"), ("running(sales, month)", ["year", "month"], "goes along month"),
    ("reached@last(2, month)", ["month"], "window"), ("reached", ["life_month"], "cut into steps")])
def test_refused(answer, formula, by, says):
    with pytest.raises(QueryError, match=says):
        answer(formula, by)


def test_sql_read_into_a_request_restarts_where_it_does(con):
    """PARTITION BY the year is `running(x, year)`, and the reading's rows are the query's; without it the sum runs over New Year."""
    engine = Engine(build(MODEL), con=con)
    year, by_month = "date_trunc('year', day)", "date_trunc('month', day)"
    for within, formula, want in ((f"PARTITION BY {year} ", "running(sales, year)", [60, 130, 80, 170]), ("", "running(sales)", [60, 130, 210, 300])):
        sql = f"SELECT {year} AS y, {by_month} AS m, sum(sum(amount)) OVER ({within}ORDER BY {by_month}) AS so FROM sales GROUP BY 1, 2"
        reading = engine.read_sql(sql, as_of="2026-02-28")
        assert reading.request["by"] == ["year", "month"] and reading.request["formulas"] == {"so": formula}
        assert [r[2] for r in con.execute(f"{sql} ORDER BY 2").fetchall()] == want == [r[2] for r in engine.run(reading.request).rows]


def test_a_triangle_of_the_finest_cohorts(answer):
    """November's cohort buys 60 in its first 30 days and 20 in the next, December's 50 and 80: 100 / 110 kept, their quarter beside them or not. With the quarter
    for the cohort, as when it stood first, each month was a triangle of its own: 20 / 60 and 80 / 50."""
    alone = {r[:2]: r[2] for r in answer("round(survival(sales), 6)", ["cohort_month", "life_month"]).rows}
    beside = {r[1:3]: r[3] for r in answer("round(survival(sales), 6)", ["cohort_quarter", "cohort_month", "life_month"]).rows}
    assert alone == beside and set(alone.values()) == {1.0, 0.909091}


def test_every_database_compiles_it():
    m = build(MODEL)
    for name in DIALECTS:
        text = Engine(m, dialect=name).sql({"measures": ["f"], "formulas": {"f": "running(sales) + running(sales, year)"}, "by": ["year", "month"], **SPAN}).upper()
        assert text.count("PARTITION BY K0 ORDER BY") == 1 and text.count(" OVER (") == 2, name
        for by in (["year", "month_of_year"], ["week", "day_of_month"], ["week", "day_of_week"], ["month", "day_of_month"], ["day", "hour_of_day"]):
            text = Engine(m, dialect=name).sql({"measures": ["f"], "formulas": {"f": "running(sales) + expected(sales, 2, mad)"}, "by": by, **SPAN}).upper()
            assert "__ON0" in text and "PARTITION BY K" not in text, (name, by)
