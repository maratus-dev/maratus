"""The mean of a level over the ends of several periods, the opening one among them (a year's average headcount for its leaving rate: five
quarter ends, not four; the federal workforce, 23 Dec 2026): a nested measure over the level per its period, in a window over dates.

Headcounts at the quarters' ends:   Q4 2024  100     Q1 2025  110     Q2  120     Q3  130     Q4  90     Q1 2026  80
The year 2025: (110 + 120 + 130 + 90) / 4 = 112.5 by its own four ends; with the opening end (100 + 110 + 120 + 130 + 90) / 5 = 110."""
from __future__ import annotations

import copy
import datetime as dt
from typing import Any

import duckdb
import pytest
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles
from test_differential import RAW, case, compare, data, dirty, dirty_backend, held_data, sharded

from maratus import Engine, QueryError, build
from maratus.dialect import DIALECTS

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

DATA = """CREATE TABLE staff AS SELECT * FROM (VALUES (DATE '2024-10-01', 'a', 60), (DATE '2024-10-01', 'b', 40), (DATE '2025-01-01', 'a', 70), (DATE '2025-01-01', 'b', 40),
    (DATE '2025-04-01', 'a', 80), (DATE '2025-04-01', 'b', 40), (DATE '2025-07-01', 'a', 90), (DATE '2025-07-01', 'b', 40), (DATE '2025-10-01', 'a', 90),
    (DATE '2026-01-01', 'a', 80)) t(quarter_start, office, heads);
CREATE TABLE balance AS SELECT * FROM (VALUES (DATE '2026-03-01', 10), (DATE '2026-03-02', 20), (DATE '2026-03-03', 60), (DATE '2026-03-05', 40)) t(day, amount)"""
MODEL: dict[str, Any] = {
    "facts": {"staff": {"table": "staff", "date": "quarter_start", "grain": "quarter"}, "balance": {"table": "balance", "date": "day"}},
    "dimensions": {"office": {"table": "staff"}},
    "measures": {"heads": {"fact": "staff", "agg": "sum", "expr": "heads", "kind": "stock"}, "avg_heads": {"agg": "avg", "of": "heads", "per": "quarter"},
                 "balance": {"fact": "balance", "agg": "sum", "expr": "amount", "kind": "stock"}, "avg_balance": {"agg": "avg", "of": "balance", "per": "day"},
                 "top_office": {"agg": "max", "of": "heads", "per": "office"}, "offices_avg": {"agg": "avg", "of": "avg_heads", "per": "office"},
                 "avg_twice": {"agg": "avg", "of": "heads_twice", "per": "quarter"}, "heads_twice": {"expr": "heads * 2"}}}


@pytest.fixture(scope="module")
def staff():
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


def _ask(con: Any, *measures: str, **q: Any) -> list[tuple[Any, ...]]:
    m, q = build(MODEL), {"measures": list(measures), "by": [], "as_of": "2026-12-31", **q}
    rows = [tuple(r) for r in Engine(m, con=con).run(q).rows]
    want = [tuple(pytest.approx(v) if isinstance(v, float) else v for v in r) for r in Evaluator(m, con, Data(m, con)).answer(q)]
    assert rows == want, (rows, want)
    return rows


YEAR = {"period": ["2025-01-01", "2025-12-31"]}


def test_the_average_of_a_year_with_its_opening_end(staff):
    assert _ask(staff, "avg_heads", "avg_heads@last(5, quarter)", **YEAR) == [(112.5, 110.0)]
    assert _ask(staff, "avg_heads@last(5, quarter)", by=["year"], **YEAR) == [(dt.date(2025, 1, 1), 110.0)]
    assert _ask(staff, "avg_twice@last(5, quarter)", **YEAR) == [(220.0,)]
    # office b closed at the end of the year: four ends of 40, the opening one among them
    assert _ask(staff, "avg_heads@last(5, quarter)", by=["office"], **YEAR) == [("a", 78.0), ("b", 40.0)]


def test_the_mean_of_the_last_three_ends_quarter_by_quarter(staff):
    got = _ask(staff, "avg_heads@last(3, quarter)", by=["quarter"], period=["2025-01-01", "2026-03-31"])
    assert [v for _, v in got] == [105.0, 110.0, 120.0, pytest.approx(340 / 3), 100.0]


def test_a_level_of_days(staff):
    """The mean balance of the three days up to each: the 4th has none of its own and reads the 2nd and the 3rd, the 5th the 3rd and itself."""
    got = _ask(staff, "avg_balance@last(3, day)", by=["day"], period=["2026-03-02", "2026-03-05"])
    assert [v for _, v in got] == [15.0, 30.0, 40.0, 50.0]


@pytest.mark.parametrize("measure", ["heads", "top_office", "offices_avg@last(1, quarter)"])
def test_what_adds_the_ends_up_is_refused(staff, measure):
    """Only the periods of the level itself as groups keep the ends apart: per office the window's quarters would be added up."""
    e = Engine(build(MODEL), con=staff)
    if "@" in measure:
        assert e.run({"measures": [measure], "as_of": "2026-12-31", **YEAR}).rows == ((90.0,),)       # per office, then per quarter: apart
        return
    with pytest.raises(QueryError, match=r"a window adds up a stock's days.*of: heads, per: quarter"):
        e.run({"measures": [f"{measure}@last(5, quarter)"], "as_of": "2026-12-31", **YEAR})


def test_it_compiles_on_every_database():
    for name in DIALECTS:
        assert Engine(build(MODEL), dialect=name).compile({"measures": ["avg_heads@last(5, quarter)"], "by": ["office"], "as_of": "2026-12-31", **YEAR}).sql


# --- drawn: a level of days and one of months on the shop's spend, averaged over the ends of windows
LEVEL_RAW = copy.deepcopy(RAW)
LEVEL_RAW["facts"]["statements"] = {"table": "ad_spend", "date": "day", "grain": "month", "joins": LEVEL_RAW["facts"]["spend"].get("joins", {})}
LEVEL_RAW["measures"] |= {
    "level": {"fact": "spend", "agg": "sum", "expr": "cost", "kind": "stock"}, "level_twice": {"expr": "level * 2"},
    "avg_level": {"agg": "avg", "of": "level", "per": "day"}, "top_level": {"agg": "max", "of": "level_twice", "per": "day"},
    "level_by_channel": {"agg": "avg", "of": "level", "per": ["day", "channel"]}, "best_channel_level": {"agg": "max", "of": "avg_level", "per": "channel"},
    "closing": {"fact": "statements", "agg": "sum", "expr": "cost", "kind": "stock"}, "avg_closing": {"agg": "avg", "of": "closing", "per": "month"},
    "median_closing": {"agg": "median", "of": "closing", "per": ["channel", "month"]}}
LEVEL_MODEL = build(LEVEL_RAW)
LEVEL_REF = with_roles(LEVEL_MODEL)
LEVEL_DATA: list[Data] = []
DAILY, MONTHLY = ["avg_level", "top_level", "level_by_channel", "best_channel_level"], ["avg_closing", "median_closing"]


@st.composite
def level_requests(draw):
    """Averages of levels over windows of days or months: with the opening end, by the key of the level or a longer one, beside the spending itself."""
    monthly = draw(st.booleans())
    windows = ["last(2, month)", "last(5, month)", "last(2, quarter)", "to_date(quarter)", "to_date(year)"] + ([] if monthly else ["last(3, day)", "last(2, week)", "to_date(month)"])
    more = ["", "", "@ignore(period)", "@total(channel)", "@shift(-1, month)", "@ignore(channel)"]
    refs = [f"{draw(st.sampled_from(MONTHLY if monthly else DAILY))}@{draw(st.sampled_from(windows))}{draw(st.sampled_from(more))}" for _ in range(draw(st.integers(1, 2)))]
    keys = ["month", "quarter", "year", "channel"] + ([] if monthly else ["day", "week"])
    req = {"measures": list(dict.fromkeys([*refs, *draw(st.sampled_from([[], [], ["spend"], ["avg_closing"], ["avg_level"]]))])),
           "by": draw(st.lists(st.sampled_from(keys), max_size=2, unique=True)), "as_of": draw(st.sampled_from(["2026-03-31", "2026-04-20", "2026-02-10"]))}
    if (period := draw(st.sampled_from([None, ["2026-01-01", "2026-03-31"], ["2026-02-01", "2026-02-28"], ["2026-03-01", "2026-05-31"], ["2026-02-10", "2026-03-05"]]))) is not None:
        req["period"] = period
    if draw(st.integers(0, 3)) == 0:
        req["filters"] = {"channel": draw(st.sampled_from([["paid"], ["organic", "paid"], {"not": ["paid"]}]))}
    if req["by"] and draw(st.integers(0, 3)) == 0:
        req["totals"] = True
    return req


@case({"measures": ["avg_closing@last(3, month)", "avg_closing"], "by": ["quarter"], "as_of": "2026-04-30", "period": ["2026-01-01", "2026-03-31"]})
@case({"measures": ["avg_closing@last(2, month)"], "by": ["month", "channel"], "as_of": "2026-04-30", "totals": True})
@case({"measures": ["avg_level@last(3, day)", "best_channel_level@last(2, month)"], "by": ["month"], "as_of": "2026-04-20", "period": ["2026-02-10", "2026-03-05"]})
@case({"measures": ["level_by_channel@last(5, month)@total(channel)", "best_channel_level@last(2, quarter)@total(channel)", "avg_closing"], "by": ["day", "channel"],
       "as_of": "2026-04-20", "period": ["2026-02-10", "2026-03-05"]})
@sharded(level_requests)
def test_levels_over_windows_agree_with_reference(dirty, dirty_backend, data, req):
    held = held_data(LEVEL_DATA, LEVEL_REF, dirty)
    held.bound()
    compare(dirty, dirty_backend, held, req, (LEVEL_MODEL, LEVEL_REF))
