"""A fact whose row stands for a whole month (`grain: month`, grains.py): monthly statements dated on the 1st, beside daily sales.

Counted by hand. Two accounts; B sent no statement for April. `spend` is a flow, `closing` a level at the month's end.

    statement    spend A  B    closing A  B       month   spend   closing   sales
    2026-01-01      100  50         10   20       Jan      150      30        30
    2026-02-01      120  60         12   18       Feb      180      30        40
    2026-03-01       90  40         15   25       Mar      130      40       120 (50 by the 5th, 70 on the 20th)
    2026-04-01      200   -         11    -       Apr      200      11        10

As of 10 March the plausible wrong answer for March is 130 spent against sales of 50: a whole month beside ten days of it."""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator

from maratus import Engine, ModelError, build
from maratus.compiler import Conflict
from maratus.dialect import DIALECTS

AS_OF = "2026-04-30"
YEAR = ["2026-01-01", "2026-04-30"]
MONTHS = [dt.date(2026, m, 1) for m in (1, 2, 3, 4)]
DATA = """
CREATE TABLE statements AS SELECT * FROM (VALUES (DATE '2026-01-01', 'A', 100, 10), (DATE '2026-01-01', 'B', 50, 20), (DATE '2026-02-01', 'A', 120, 12),
    (DATE '2026-02-01', 'B', 60, 18), (DATE '2026-03-01', 'A', 90, 15), (DATE '2026-03-01', 'B', 40, 25), (DATE '2026-04-01', 'A', 200, 11)) t(month_start, account, spend, closing);
CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2026-01-10', 30), (DATE '2026-02-14', 40), (DATE '2026-03-05', 50), (DATE '2026-03-20', 70),
    (DATE '2026-04-02', 10)) t(day, amount);
CREATE TABLE budget AS SELECT CAST(m AS DATE) AS month_start, 100 AS amount FROM range(DATE '2026-01-01', DATE '2026-07-01', INTERVAL 1 MONTH) a(m);
CREATE TABLE weekly AS SELECT * FROM (VALUES (DATE '2026-03-02', 5), (DATE '2026-03-09', 6), (DATE '2026-03-30', 7)) t(week_start, visits);
"""


def model(**statements: Any) -> dict[str, Any]:
    return {"name": "statements",
            "facts": {"statements": {"table": "statements", "date": "month_start", "grain": "month", **statements}, "sales": {"table": "sales", "date": "day"},
                      "budget": {"table": "budget", "date": "month_start", "grain": "month", "ahead": True},
                      "weekly": {"table": "weekly", "date": "week_start", "grain": "week"}},
            "dimensions": {"account": {"table": "statements", "expr": "account"}},
            "measures": {"spend": {"fact": "statements", "agg": "sum", "expr": "spend"}, "closing": {"fact": "statements", "agg": "sum", "expr": "closing", "kind": "stock"},
                         "sales": {"fact": "sales", "agg": "sum", "expr": "amount"}, "budget": {"fact": "budget", "agg": "sum", "expr": "amount"},
                         "visits": {"fact": "weekly", "agg": "sum", "expr": "visits"}, "twice": {"expr": "spend * 2"},
                         "largest": {"agg": "max", "of": "spend", "per": "account"}, "all_twice": {"agg": "sum", "of": "twice", "per": "account"}}}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


def _run(con, query: dict[str, Any], **statements: Any) -> tuple[list[tuple], list[str]]:
    r = Engine(build(model(**statements)), con=con).run({"as_of": AS_OF, **query})
    return [tuple(x) for x in r.rows], [f"{n.code}: {n}" for n in r.notes]


def _column(con, query: dict[str, Any], **statements: Any) -> list[Any]:
    return [r[-1] for r in _run(con, query, **statements)[0]]


def test_by_month_and_longer(con):
    """A level needs no `day` key: each month holds one statement per account. The quarter adds up the spending, not the levels."""
    rows, notes = _run(con, {"measures": ["spend", "closing", "sales"], "by": ["month"], "period": YEAR})
    assert rows == list(zip(MONTHS, [150, 180, 130, 200], [30, 30, 40, 11], [30, 40, 120, 10])) and not [n for n in notes if "NO_LINK" in n]
    assert _run(con, {"measures": ["spend"], "by": ["quarter"], "period": YEAR})[0] == [(dt.date(2026, 1, 1), 460), (dt.date(2026, 4, 1), 200)]
    assert _run(con, {"measures": ["closing"], "period": ["2026-02-01", "2026-02-28"]})[0] == [(30,)]
    with pytest.raises(Conflict, match="holds several months.*Break it down by month"):
        _run(con, {"measures": ["closing"], "by": ["quarter"], "period": YEAR})


def test_a_month_is_known_once_it_is_over(con):
    """As of 10 March its statement is not read: empty, not 130 beside ten days of sales, nor 0. The year so far is January and February."""
    rows, notes = _run(con, {"measures": ["spend", "closing", "sales"], "by": ["month"], "period": YEAR, "as_of": "2026-03-10"})
    assert rows == list(zip(MONTHS, [150, 180, None, None], [30, 30, None, None], [30, 40, 50, None]))
    assert any(n.startswith("WATERMARK: statements: read up to 2026-02-28, the last whole month by as_of, 2026-03-10") for n in notes), notes
    assert _column(con, {"measures": ["spend"], "period": "this year", "as_of": "2026-03-10"}) == [330]
    assert _column(con, {"measures": ["spend"], "period": "this month", "as_of": "2026-03-10"}) == [None]
    assert _column(con, {"measures": ["spend"], "as_of": "2026-03-10"}) == [330]
    assert _column(con, {"measures": ["spend"], "by": ["month"], "period": YEAR, "as_of": "2026-03-31"}) == [150, 180, 130, None]


def test_by_day_there_is_no_value(con):
    """Not 150 on 1 January and 0 on the 30 days after it. The totals row adds the days up: the month's value."""
    rows, notes = _run(con, {"measures": ["spend", "sales"], "by": ["day"], "period": ["2026-01-01", "2026-01-31"], "totals": True})
    assert len(rows) == 32 and {r[1] for r in rows[:-1]} == {None} and rows[9][2] == 30 and rows[-1] == (None, 150, 30, True)
    assert any("spend: empty in the rows broken down by day: a row of statements stands for a whole month (grain: month)" in n for n in notes), notes
    assert set(_column(con, {"measures": ["spend"], "by": ["week"], "period": YEAR})) == {None}
    assert _column(con, {"measures": ["spend"], "by": ["month_of_year"], "period": YEAR}) == [150, 180, 130, 200]
    assert _column(con, {"measures": ["spend"], "filters": {"day_of_week": [6, 7]}, "period": YEAR}) == [None]


def test_a_period_that_cuts_a_month(con):
    """1 January to 15 March: no number, and the note asks for whole months; the daily sales have theirs."""
    rows, notes = _run(con, {"measures": ["spend", "sales"], "period": ["2026-01-01", "2026-03-15"]})
    assert rows == [(None, 30 + 40 + 50)]
    assert any("spend: empty" in n and "the period 2026-01-01 to 2026-03-15 cuts one; give whole months" in n for n in notes), notes
    assert _column(con, {"measures": ["spend"], "period": ["2026-01-15", "2026-03-31"]}) == [None]


def test_shifts_and_windows_of_whole_months(con):
    by = {"by": ["month"], "period": YEAR}
    assert _column(con, {"measures": ["spend@shift(-1, month)"], **by}) == [0, 150, 180, 130]
    assert _column(con, {"measures": ["spend@last(2, month)"], **by}) == [150, 330, 310, 330]
    assert _column(con, {"measures": ["spend@to_date(year)"], **by, "as_of": "2026-03-10"}) == [150, 330, None, None]
    assert _column(con, {"measures": ["spend@before(2026-03-01)"], "period": YEAR}) == [330]
    for ref, why in (("spend@shift(-7, day)", "shift by month"), ("spend@last(30, day)", "give the window in months"), ("spend@to_date(week)", "in months"),
                     ("spend@before(2026-03-10)", "give the first day of a month"), ("spend@D7", "a life window counts days")):
        with pytest.raises(Conflict, match=why):
            _run(con, {"measures": [ref], **by})


def test_the_end_of_the_data_is_the_end_of_a_month(con):
    """The April statement covers April: nothing is missing up to the 30th, and May is. A watermark reads whole months too."""
    assert not [n for n in _run(con, {"measures": ["spend"], "by": ["month"], "period": YEAR})[1] if "DATA_ENDS" in n]
    late = {"measures": ["spend"], "by": ["month"], "period": ["2026-03-01", "2026-05-31"], "as_of": "2026-05-31"}
    assert any("statements: its data ends on 2026-04-30 (the end of the month of its latest row" in n for n in _run(con, late)[1])
    assert _column(con, late) == [130, 200, 0]
    assert _column(con, late, watermark=True) == [130, 200, None]
    assert _column(con, late, watermark="max(month_start) + INTERVAL 14 DAY") == [130, None, None]      # known up to 15 April: April is not whole


def test_a_plan_dated_ahead(con):
    """A budget is known before its month, so as_of does not cut it; a period that ends inside a month does."""
    rows, _ = _run(con, {"measures": ["budget"], "by": ["month"], "period": ["2026-01-01", "2026-06-30"], "as_of": "2026-03-10"})
    assert [r[1] for r in rows] == [100] * 6
    assert _column(con, {"measures": ["budget"], "period": "this year", "as_of": "2026-03-10"}) == [None]


def test_a_filter_on_a_whole_period_keeps_its_rows(con):
    """Spend is 150, 180, 130 and 200 a month. February alone 180, by month and in all; the first quarter 460, the year 660, April by its number 200; sales beside it are cut alike. A day
    or a week says nothing of a row for a month: empty, with the note."""
    def asked(**request: Any) -> tuple[list[tuple], list[tuple], list[str]]:
        query = {"as_of": AS_OF, "measures": ["spend", "sales"], **request}
        m = build(model())
        rows, notes = _run(con, query)
        return rows, [tuple(x) for x in Evaluator(m, con, Data(m, con)).answer({"by": [], **query})], [n for n in notes if n.startswith("NO_LINK")]
    february = {"month": ["2026-02-01"]}
    for request, want in (({"filters": february}, [(180, 40)]), ({"filters": february, "by": ["month"]}, [(MONTHS[1], 180, 40)]), ({"filters": {"quarter": ["2026-01-01"]}}, [(460, 190)]),
                          ({"filters": {"year": ["2026-01-01"]}}, [(660, 200)]), ({"filters": {"month_of_year": [4]}}, [(200, 10)])):
        assert asked(**request) == (want, want, []), request
    for d, v in (("day", "2026-02-14"), ("week", "2026-02-09")):
        rows, wanted, said = asked(filters={d: [v]})
        assert rows == wanted == [(None, 40)] and f"{d} reads its days" in said[0]
    assert _run(con, {"measures": ["largest", "all_twice"], "filters": february})[0] == [(120, 360)]


def test_nested_measures(con):
    """The largest account per month, and a sum over a formula: by day they are empty, not 0."""
    q = {"measures": ["largest", "all_twice"], "period": YEAR}
    assert [r[1:] for r in _run(con, {**q, "by": ["month"]})[0]] == [(100, 300), (120, 360), (90, 260), (200, 400)]
    assert {r[1:] for r in _run(con, {**q, "by": ["day"]})[0]} == {(None, None)}
    assert _run(con, {**q, "period": ["2026-01-01", "2026-03-15"]})[0] == [(None, None)]


def test_weeks_make_no_months(con):
    """The week of 30 March lies in two months: by week it has a value, by month none."""
    march = ["2026-03-02", "2026-04-05"]
    assert _column(con, {"measures": ["visits"], "by": ["week"], "period": march}) == [5, 6, 0, 0, 7]
    assert set(_column(con, {"measures": ["visits"], "by": ["month"], "period": march})) == {None}


def test_every_dialect():
    raw = model(watermark="max(month_start)")
    for dialect in DIALECTS:
        engine = Engine(build(raw), dialect=dialect)
        for q in ({"measures": ["spend", "closing", "sales", "all_twice"], "by": ["month"]}, {"measures": ["spend", "sales"], "by": ["day"], "totals": True},
                  {"measures": ["spend@last(2, month)", "budget"], "by": ["month"]}):
            assert "wm_statements" in engine.compile({**q, "period": YEAR, "as_of": "2026-03-10"}).sql


@pytest.mark.parametrize("keys, why", [({"grain": "months"}, "one of day, week, month"), ({"time": "month_start"}, "a time of day is a moment"),
                                        ({"dates": {"paid": "paid_on"}}, "follows another date"), ({"date": None}, "has no `date`"),
                                        ({"date": None, "from": "month_start"}, "says itself on which days")])
def test_a_model_is_refused(keys, why):
    with pytest.raises(ModelError, match=why):
        build(model(**keys))


def test_a_measure_per_day_is_refused():
    raw = model()
    raw["measures"]["best_day"] = {"agg": "max", "of": "spend", "per": "day"}
    with pytest.raises(ModelError, match="per day: a row of statements stands for a whole month"):
        build(raw)


def test_a_statement_restated():
    """With `versions` beside `grain`: February was published again with a level of 35 for 30; by month without a `day` key the
    latest version of each statement is read, not 65."""
    c = duckdb.connect()
    c.execute(DATA)
    c.execute("CREATE TABLE published AS SELECT *, 1 AS edition FROM statements UNION ALL SELECT DATE '2026-02-01', 'A', 120, 17, 2")
    raw = model(versions={"version": "edition", "per": ["month_start", "account"]})
    raw["facts"]["statements"]["table"] = "published"
    raw["dimensions"]["account"]["table"] = "published"
    rows = Engine(build(raw), con=c).run({"measures": ["closing"], "by": ["month"], "period": YEAR, "as_of": "2026-03-31"}).rows
    assert [r[1] for r in rows] == [30, 35, 40, None]


def test_a_year_that_is_the_fiscal_one_is_named_in_the_refusal(con):
    """A plan by fiscal years written `grain: year`: moved by a fiscal year it is refused, and told the word it meant. A week is no such word's plain name."""
    raw = model()
    raw["calendar"] = {"fiscal_year_start": "july"}
    raw["facts"]["budget"]["grain"] = "year"
    engine = Engine(build(raw), con=con)
    with pytest.raises(Conflict, match="say `grain: fiscal_year` on it"):
        engine.compile({"measures": ["budget@shift(-1, fiscal_year)"], "period": YEAR})
    with pytest.raises(Conflict, match="is not made of whole years; shift by year or a longer period made of them$"):
        engine.compile({"measures": ["budget@shift(-1, week)"], "period": YEAR})


def test_the_advice_names_the_periods_the_rows_stand_for(con):
    """The statements as a state too (each holds until the next one): by day and by week its levels are those of the month, so the answer read on one day says
    `month or a longer period`, not `day, week, month`. A measure by a key finer than its fact's grain says which key has values."""
    raw = model()
    raw["entity"] = {"table": "accounts", "key": "account"}
    raw["facts"] = {**raw["facts"], "held": {"table": "statements", "from": "month_start", "until_next": "account", "entity": "account"},
                    "prices": {"table": "sales", "from": "day", "until_next": "amount"}}
    raw["measures"] = {**raw["measures"], "level": {"fact": "held", "agg": "sum", "expr": "closing", "read": "closing"}, "priced": {"fact": "prices", "agg": "count", "read": "closing"}}
    engine = Engine(build(raw))
    (said,) = [str(n) for n in engine.compile({"measures": ["level"], "as_of": AS_OF}).notes if n.code == "STATE_DAY"]
    assert "break it down by month or a longer period to read it in each" in said
    (said,) = [str(n) for n in engine.compile({"measures": ["priced"], "as_of": AS_OF}).notes if n.code == "STATE_DAY"]
    assert "break it down by day, week, month... to read it in each" in said
    (said,) = [x for x in _run(con, {"measures": ["spend"], "by": ["week"], "period": YEAR})[1] if x.startswith("NO_LINK")]
    assert "nothing says how it lies within one; break it down by month or a longer period" in said


def test_check_tells_two_rows_of_one_account_and_month():
    """A corrected February of A beside the first one: 999 + 120 spent, a level of 99 + 12 + 18 = 129 for 30, and nothing in an answer shows it."""
    c = duckdb.connect()
    c.execute(DATA)
    assert Engine(build(model()), con=c).check().notes == ()
    c.execute("INSERT INTO statements VALUES (DATE '2026-02-15', 'A', 999, 99)")
    engine = Engine(build(model()), con=c)
    assert [r[-1] for r in engine.run({"measures": ["closing"], "by": ["month"], "as_of": AS_OF}).rows][1] == 129
    (said,) = engine.check().notes
    assert said.startswith("fact statements: 2 rows are several of one month (1 case): the same account, and nothing else the model names tells them apart")
    # told apart by a column the model names: two rows, two things
    c.execute("ALTER TABLE statements ADD COLUMN line VARCHAR; UPDATE statements SET line = CAST(spend AS VARCHAR)")
    raw = model()
    raw["dimensions"]["line"] = {"table": "statements"}
    assert Engine(build(raw), con=c).check().notes == ()
