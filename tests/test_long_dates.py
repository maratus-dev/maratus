"""A key of a date with more than 10 000 periods is not filled, and no key of that date is (SEMANTICS section 5): the weekdays of
the few days found would otherwise be crossed with every one of them, a Wednesday that is a Sunday among them. Two sales in
January 1990 and two on one day of December 2026, counted by hand; every answer is compared with the reference's too."""
from __future__ import annotations

import datetime as dt

import pytest
from reference import Data, Evaluator

from maratus import Engine, build

FIRST, SECOND, LAST = dt.date(1990, 1, 1), dt.date(1990, 1, 3), dt.date(2026, 12, 20)      # a Monday, a Wednesday, a Sunday
MODEL = build({
    "name": "long", "tables": {"ld_people": {"key": "id"}}, "entity": {"table": "ld_people", "key": "id", "anchor": "joined"},
    "facts": {"sales": {"table": "ld_sales", "date": "ts", "entity": "person"}},
    "measures": {"w": {"fact": "sales", "agg": "sum", "expr": "units"}},
})
ALL = {"measures": ["w"], "period": ["1990-01-01", "2026-12-31"], "as_of": "2026-12-31"}          # 13 514 days
TO_THE_LIMIT, OVER_IT = ["1990-01-01", "2017-05-18"], ["1990-01-01", "2017-05-19"]                  # 10 000 days, 10 001


@pytest.fixture(scope="module")
def ask(con, backend):
    """The rows of a request on the backend, the same as the reference's, after a check of whether the answer says a key was too long."""
    con.execute("""CREATE OR REPLACE TABLE ld_sales AS SELECT * FROM (VALUES (TIMESTAMP '1990-01-01 05:00', 1, 1), (TIMESTAMP '1990-01-03 07:00', 2, 1),
                   (TIMESTAMP '2026-12-20 00:00', 4, 2), (TIMESTAMP '2026-12-20 00:00', 8, 1)) s(ts, units, person)""")
    con.execute("CREATE OR REPLACE TABLE ld_people AS SELECT * FROM (VALUES (1, DATE '1990-01-01'), (2, DATE '2026-12-20')) p(id, joined)")
    engine = Engine(MODEL, backend.load(["ld_people", "ld_sales"]), dialect=backend.name)
    reference = Evaluator(MODEL, con, Data(MODEL, con))

    def rows(request: dict, long: bool = True) -> list[tuple]:
        c = engine.compile({**ALL, **request})
        got = [tuple(r) for r in backend.query(c.sql)]
        assert got == [tuple(r) for r in reference.answer({**ALL, **request})], request
        assert ("SPINE_TOO_LONG" in [n.code for n in c.notes]) == long, c.notes
        return got
    return rows


@pytest.mark.parametrize(("part", "of_first", "of_second", "of_last"), [
    ("day_of_week", 1, 3, 7), ("day_of_month", 1, 3, 20), ("month_of_year", 1, 1, 12), ("hour_of_day", 5, 7, 0),
    ("month", dt.date(1990, 1, 1), dt.date(1990, 1, 1), dt.date(2026, 12, 1))])
def test_days_over_the_limit_next_to_another_key_of_their_date(ask, part, of_first, of_second, of_last):
    """Three days have sales: three rows, each with the value of its own day, as without filling; whichever key stands first."""
    want = [(FIRST, of_first, 1), (SECOND, of_second, 2), (LAST, of_last, 12)]
    assert ask({"by": ["day", part]}) == want == ask({"by": ["day", part], "fill": False}, long=False)
    assert ask({"by": [part, "day"]}) == sorted((p, d, w) for d, p, w in want)


def test_the_limit_is_10_000_periods_of_the_period_asked(ask):
    """10 000 days are filled, each with its weekday; one day more and only the two with sales are there, and neither an `as_of`
    nor a filter that leaves few of those days makes them fewer: the limit counts the periods of `period`."""
    full = ask({"by": ["day", "day_of_week"], "period": TO_THE_LIMIT}, long=False)
    assert len(full) == 10_000 and all(d.isoweekday() == n for d, n, _ in full) and sum(w or 0 for *_, w in full) == 3
    two = [(FIRST, 1, 1), (SECOND, 3, 2)]
    assert ask({"by": ["day", "day_of_week"], "period": OVER_IT}) == two
    assert ask({"by": ["day", "day_of_week"], "period": OVER_IT, "as_of": "1990-02-01"}) == two
    assert ask({"by": ["day"], "filters": {"day_of_week": [3, 7]}}) == [(SECOND, 2), (LAST, 12)]
    assert ask({"by": ["day", "day_of_week"], "filters": {"day_of_week": [3, 7]}}) == [(SECOND, 3, 2), (LAST, 7, 12)]


def test_the_hours_of_days_over_the_limit(ask):
    """By `hour` alone the limit counts the hours a filter leaves (the midnights of 1 930 Sundays: filled); next to `day`, whose
    own periods are too many, no hour is added."""
    sundays = {"filters": {"day_of_week": [7], "hour_of_day": [0]}}
    assert len(ask({"by": ["hour"], **sundays}, long=False)) == 1930
    assert ask({"by": ["day", "hour"], **sundays}) == [(LAST, dt.datetime(2026, 12, 20), 12)]


def test_what_is_counted_along_the_rows(ask):
    """A total row, a running total (along the days, over the month of the year they are in) and the points of a chart follow the three
    rows, not twenty-one."""
    by = {"by": ["day", "day_of_week"]}
    assert len(ask({**by, "totals": True})) == 4
    assert [r[-1] for r in ask({"by": ["day", "month_of_year"], "measures": ["w", "r"], "formulas": {"r": "running(w)"}})] == [1, 3, 15]
    assert [r[:4] for r in ask({**by, "chart": {"width": 800}})] == [(FIRST, 1, 1, 3), (SECOND, 3, 2, 3), (LAST, 7, 12, 3)]


def test_the_other_date_is_filled_by_itself(ask):
    """The row's date and the cohort's are two dates: too many days of joining leave the days of the period filled, 14 days of
    December for each of the two days somebody joined on."""
    got = ask({"by": ["cohort_day", "day", "day_of_week"], "period": ["2026-12-14", "2026-12-27"], "cohort": ["1990-01-01", "2026-12-31"]})
    assert len(got) == 2 * 14 and {(c, d, w) for c, d, _, w in got if w} == {(FIRST, LAST, 8), (LAST, LAST, 4)}
