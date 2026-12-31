"""No data is not zero: a period in which a fact has no row for anybody (data_gaps.py), and what a fact's `gaps` makes of it.

Counted by hand. Two services report their trips by day: `yellow` every month from November 2025 to March 2026, `apps`
only December, January and March (it was not reporting in November yet, and its February was never loaded). In
December the apps' only trips were in the Bronx.

    month      yellow   apps   apps' share of all trips
    2025-11      2       -     no data: 0 trips and a share of 0 % would be the plausible wrong answer
    2025-12      1       3     3/4
    2026-01      2       2     1/2
    2026-02      1       -     no data
    2026-03      1       1     1/2
"""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, Resolver
from reference.nodes import instances

from maratus import Engine, ModelError, build
from maratus.data_gaps import FactDays, fact_days
from maratus.dialect import DIALECTS
from maratus.profile_file import load_profile, save_profile

AS_OF = "2026-03-31"
SPAN = ["2025-11-01", "2026-03-31"]
MONTHS = [dt.date(2025, 11, 1), dt.date(2025, 12, 1), dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)]
DATA = """
CREATE TABLE zones AS SELECT * FROM (VALUES (1, 'Bronx'), (2, 'Queens')) t(zone_id, zone);
CREATE TABLE yellow AS SELECT * FROM (VALUES (DATE '2025-11-03', 1), (DATE '2025-11-20', 2), (DATE '2025-12-05', 2), (DATE '2026-01-07', 1),
    (DATE '2026-01-30', 2), (DATE '2026-02-11', 1), (DATE '2026-03-31', 2)) t(day, zone_id);
CREATE TABLE apps AS SELECT * FROM (VALUES (DATE '2025-12-01', 1), (DATE '2025-12-15', 1), (DATE '2025-12-31', 1), (DATE '2026-01-02', 2),
    (DATE '2026-01-31', 1), (DATE '2026-03-31', 2)) t(day, zone_id);
"""


def model(**apps: Any) -> dict[str, Any]:
    joins = {"zones": "zone_id"}
    return {"name": "taxi", "tables": {"zones": {"key": "zone_id"}},
            "facts": {"yellow": {"table": "yellow", "date": "day", "joins": joins}, "apps": {"table": "apps", "date": "day", "joins": joins, **apps}},
            "dimensions": {"zone": {"table": "zones", "expr": "zone"}},
            "measures": {"yellow_trips": {"fact": "yellow", "agg": "count"}, "app_trips": {"fact": "apps", "agg": "count"},
                         "app_zones": {"fact": "apps", "agg": "count_distinct", "expr": "zone_id"},
                         "app_share": {"expr": "app_trips / nullif(app_trips + yellow_trips, 0)"}}}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(DATA)
    yield c
    c.close()


def _gaps(notes: Any) -> list[str]:
    return [str(n) for n in notes if n.code == "DATA_GAP"]


def test_a_month_without_rows_is_named(con):
    """The months the apps have no trip in are said, November as one before their data starts; the numbers do not change."""
    r = Engine(build(model()), con=con).run({"measures": ["yellow_trips", "app_trips", "app_share"], "by": ["month"], "period": SPAN, "as_of": AS_OF})
    assert [x[:3] for x in r.rows] == list(zip(MONTHS, [2, 1, 2, 1, 1], [0, 3, 2, 0, 1]))
    (said,) = _gaps(r.notes)
    assert said.startswith("apps: no row at all, for anybody, in the months 2025-11, 2026-02 (its data starts on 2025-12-01)"), said


def test_the_gap_is_the_facts_not_a_groups(con):
    """December had no app trip in Queens: a zero, not a gap. With a filter on Queens the months said are the same two."""
    r = Engine(build(model()), con=con).run({"measures": ["app_trips"], "by": ["month"], "filters": {"zone": ["Queens"]}, "period": SPAN, "as_of": AS_OF})
    assert [x[1] for x in r.rows] == [0, 0, 1, 0, 1]
    assert "in the months 2025-11, 2026-02 (" in _gaps(r.notes)[0]


def test_a_total_and_a_quarter_say_the_months_inside(con):
    """One number for the whole period, and the first quarter without its February: too small, and said."""
    engine = Engine(build(model()), con=con)
    whole = _gaps(engine.run({"measures": ["app_share"], "period": SPAN, "as_of": AS_OF}).notes)
    assert len(whole) == 1 and "the months 2025-11, 2026-02" in whole[0] and "adds up the other months only" in whole[0]
    quarter = _gaps(engine.run({"measures": ["app_trips"], "by": ["quarter"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}).notes)
    assert len(quarter) == 1 and "in the month 2026-02 " in quarter[0]


@pytest.mark.parametrize("request_", [
    {"measures": ["app_trips"], "by": ["month"], "period": ["2025-12-01", "2026-01-31"]},          # rows in both months
    {"measures": ["yellow_trips"], "by": ["month"], "period": SPAN},                                 # the other fact has a row in each
    {"measures": ["app_trips"], "by": ["zone"]},                                                     # no dates asked for
])
def test_no_gap_no_note(con, request_):
    got = _gaps(Engine(build(model()), con=con).run({"as_of": AS_OF, **request_}).notes)
    assert got == [], got


def test_nothing_is_said_of_days_after_as_of(con):
    r = Engine(build(model()), con=con).run({"measures": ["app_trips"], "by": ["month"], "period": SPAN, "as_of": "2026-01-31"})
    assert "in the month 2025-11 (" in _gaps(r.notes)[0]


def test_closed_sundays_are_no_gap():
    """By day a shop closed on Sundays has no gap; a week it was shut, or one day missing of a shop open every day, is one."""
    days = [dt.date(2026, 1, 1) + dt.timedelta(days=i) for i in range(90)]
    sundays = fact_days("shop", [d for d in days if d.isoweekday() != 7])
    assert sundays is not None and not sundays.told(dt.date(2026, 1, 4), dt.date(2026, 1, 4))
    shut = fact_days("shop", [d for d in days if d.isoweekday() != 7 and not dt.date(2026, 2, 2) <= d <= dt.date(2026, 2, 7)])
    assert shut is not None and shut.told(dt.date(2026, 2, 4), dt.date(2026, 2, 4)) and not shut.told(dt.date(2026, 1, 4), dt.date(2026, 1, 4))
    daily = fact_days("shop", [d for d in days if d != dt.date(2026, 2, 4)])
    assert daily == FactDays("shop", days[0], days[-1], ((dt.date(2026, 2, 4), dt.date(2026, 2, 4)),)) and daily.told(dt.date(2026, 2, 4), dt.date(2026, 2, 4))


def test_the_profile_file_keeps_the_days(con, tmp_path):
    profile = Engine(build(model()), con=con).profile
    assert profile is not None
    save_profile(profile, tmp_path / "p.json")
    assert load_profile(tmp_path / "p.json").days == profile.days != ()


# --- a fact that says a period without its rows was not loaded (`gaps: empty`)
def _run(con, query: dict[str, Any], **apps: Any) -> list[tuple]:
    return [tuple(r) for r in Engine(build(model(**{"gaps": "empty", **apps})), con=con).run({"as_of": AS_OF, **query}).rows]


def test_empty_in_the_months_without_rows(con):
    """November and February: no value of the apps, no share; the yellow trips keep theirs."""
    got = _run(con, {"measures": ["yellow_trips", "app_trips", "app_zones", "app_share"], "by": ["month"], "period": SPAN})
    assert got == list(zip(MONTHS, [2, 1, 2, 1, 1], [None, 3, 2, None, 1], [None, 1, 2, None, 1], [None, 0.75, 0.5, None, 0.5]))
    note = _gaps(Engine(build(model(gaps="empty")), con=con).run({"measures": ["app_trips"], "by": ["month"], "period": SPAN, "as_of": AS_OF}).notes)
    assert "its measures are empty there (gaps: empty)" in note[0]


def test_a_group_without_rows_is_still_zero(con):
    """Queens had no app trip in December, the Bronx had: a true 0. By zone and month, and under a filter."""
    by_zone = _run(con, {"measures": ["app_trips"], "by": ["month", "zone"], "period": SPAN})
    assert by_zone == [(m, z, v) for m, vs in zip(MONTHS, [(None, None), (3, 0), (1, 1), (None, None), (0, 1)]) for z, v in zip(("Bronx", "Queens"), vs)]
    queens = _run(con, {"measures": ["app_trips"], "by": ["month"], "filters": {"zone": ["Queens"]}, "period": SPAN})
    assert [v for _, v in queens] == [None, 0, 1, None, 1]


def test_a_key_read_through_a_role(con):
    """The gaps are looked for by the answer's keys: one read through a role of its table (`role__dimension`) is no calendar key
    (until 23 Dec 2026 a request with one failed on an engine with a data profile: unknown dimension)."""
    raw = model()
    raw["tables"]["home"] = {"table": "zones", "key": "zone_id"}
    raw["facts"]["apps"]["joins"] = {"home": "zone_id"}
    r = Engine(build(raw), con=con).run({"measures": ["app_trips"], "by": ["month", "home__zone"], "period": SPAN, "as_of": AS_OF, "fill": False})
    assert [x[1:] for x in r.rows] == [("Bronx", 3), ("Bronx", 1), ("Queens", 1), ("Queens", 1)]
    assert "in the months 2025-11, 2026-02 (" in _gaps(r.notes)[0]


def test_a_longer_period_has_what_its_months_have(con):
    """The first quarter has rows of January and March, the total those of three months; a period in the gap has none."""
    assert _run(con, {"measures": ["app_trips"], "by": ["quarter"], "period": SPAN, "totals": True}) == [
        (dt.date(2025, 10, 1), 3, False), (dt.date(2026, 1, 1), 3, False), (None, 6, True)]
    assert _run(con, {"measures": ["yellow_trips", "app_trips"], "period": ["2026-02-01", "2026-02-28"]}) == [(1, None)]


def test_a_shift_reads_the_months_it_shows(con):
    """The month before: March shows February's gap, February January's 2 trips; its change is unknown too."""
    got = _run(con, {"measures": ["app_trips@shift(-1, month)", "app_trips@delta(-1, month)"], "by": ["month"], "period": SPAN})
    assert got == list(zip(MONTHS, [None, None, 3, 2, None], [None, None, -1, None, None]))
    assert [r[1] for r in _run(con, {"measures": ["app_trips@parallel(-1, month)"], "by": ["month"], "period": SPAN})] == [None, None, 3, 2, None]


def test_after_the_data_and_nested(con):
    """As of 31 January nothing is known of February; the trips per zone, averaged or added up, are unknown in a gap too."""
    assert [r[1] for r in _run(con, {"measures": ["app_trips"], "by": ["month"], "period": SPAN, "as_of": "2026-01-31"})] == [None, 3, 2, None, None]
    raw = model(gaps="empty")
    raw["measures"]["zones_sum"] = {"agg": "sum", "of": "app_trips", "per": "zone"}
    raw["measures"]["doubled"] = {"agg": "sum", "of": "twice", "per": "zone"}
    raw["measures"]["twice"] = {"expr": "app_trips * 2"}
    rows = Engine(build(raw), con=con).run({"measures": ["zones_sum", "doubled"], "by": ["month"], "period": SPAN, "as_of": AS_OF}).rows
    assert [tuple(r[1:]) for r in rows] == [(None, None), (3, 6), (2, 4), (None, None), (1, 2)]


# --- the days a window and a life read (`gaps: empty`)
#   sales: 10 January 10, 20 January 20, 5 April 40, 10 April 5; nothing was loaded in February and March
#   people: ann from 1 January (10 on her day 9, 20 on day 19), bob from 10 February, cid from 1 April (40 on his day 4, 5 on day 9)
#   month      sales   last(1, month)   last(3, month)            D7 of the month's cohort
#   January      30         30          30                        0: ann bought nothing in 1 to 7 January, but January has rows
#   February      -          -          30: two months without    -: reads 1 February to 6 March (28 February + 6)
#   March         -          -          30                        -: 1 March to 6 April has rows, and nobody came: no cohort
#   April        45         45          45                        40
SALES = """
CREATE TABLE sales AS SELECT * FROM (VALUES (1, DATE '2026-01-10', 10), (1, DATE '2026-01-20', 20), (3, DATE '2026-04-05', 40), (3, DATE '2026-04-10', 5)) t(who, day, x);
CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 'DE'), (2, DATE '2026-02-10', 'FR'), (3, DATE '2026-04-01', 'DE')) t(id, born, country);
"""
SALES_MODEL: dict[str, Any] = {
    "name": "sales", "entity": {"table": "people", "key": "id", "anchor": "born"},
    "facts": {"sales": {"table": "sales", "date": "day", "entity": "who", "gaps": "empty"}, "people": {"table": "people", "date": "born", "entity": "id"}},
    "dimensions": {"country": {"table": "people"}},
    "measures": {"x": {"fact": "sales", "agg": "sum", "expr": "x"}, "n": {"fact": "people", "agg": "count"}}}
YEAR = [dt.date(2026, m, 1) for m in (1, 2, 3, 4)]


def _sales(measures: list[str], by: list[str], more: str = "", **query: Any) -> list[tuple]:
    """The rows of the engine, and that the reference gives the same."""
    con = duckdb.connect()
    con.execute(SALES + more)
    m = build(SALES_MODEL)
    request = {"measures": measures, "by": by, "as_of": "2026-04-30", **query}
    rows = [tuple(r) for r in Engine(m, con=con).run(request).rows]
    want = [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(request)]
    assert sorted(rows, key=str) == sorted(want, key=str), "the reference differs"
    return rows


def test_a_window_is_empty_where_every_day_it_reads_is_in_a_gap():
    """One month back from the end of February: no row was loaded, no 0. Three months back there are January's; and a window
    reads the days before `period` too, so a period of the gap alone has them."""
    whole = {"period": ["2026-01-01", "2026-04-30"]}
    got = _sales(["x", "x@last(1, month)", "x@last(3, month)", "x@to_date(quarter)"], ["month"], **whole)
    assert got == list(zip(YEAR, [30, None, None, 45], [30, None, None, 45], [30, 30, 30, 45], [30, 30, 30, 45]))
    gap = {"period": ["2026-02-01", "2026-02-28"]}
    assert _sales(["x", "x@last(28, day)", "x@last(60, day)"], [], **gap) == [(None, None, 30)]


def test_a_window_of_a_group_without_rows_is_still_zero():
    """France bought nothing in January, when sales were loaded: 0 there, and empty in February."""
    got = _sales(["x@last(1, month)"], ["month", "country"], period=["2026-01-01", "2026-02-28"], filters={"country": ["DE", "FR"]})
    assert {r for r in got if r[1] == "DE"} == {(YEAR[0], "DE", 30), (YEAR[1], "DE", None)}
    assert _sales(["x@last(1, month)"], ["month"], period=["2026-01-01", "2026-02-28"], filters={"country": ["FR"]}) == [(YEAR[0], 0), (YEAR[1], None)]


def test_a_shifted_window_reads_the_gap_of_the_days_it_shows():
    got = _sales(["x@last(1, month)@shift(-1, month)", "x@last(1, month)@delta(-1, month)"], ["month"], period=["2026-01-01", "2026-04-30"])
    assert got == list(zip(YEAR, [None, 30, None, None], [None, None, None, None]))


def test_the_reference_reads_a_window_alike_in_any_order_of_the_rows():
    """The rows of an answer come out of a set, in an order that hashing decides. The row without a date came first on some days, its rows were looked up by the
    moved dates and kept, and the window of another row, a month back over the rows' own dates, read those: nothing for February, whose window is January."""
    con = duckdb.connect()
    con.execute(SALES + "INSERT INTO sales VALUES (1, NULL, 1000)")
    m = build(SALES_MODEL)
    ev = Evaluator(m, con, Data(m, con))
    ev.answer({"measures": ["x@last(1, month)@shift(-1, month)"], "by": ["month"], "as_of": "2026-06-30"})
    (i,) = instances(Resolver(m, as_of=ev.as_of).ref("x@last(1, month)@shift(-1, month)"))
    rows = {(None,): 0, (YEAR[1],): 30, (YEAR[2],): 0, (dt.date(2026, 5, 1),): 45}         # February reads January, March February, May April
    for order in (list(rows), list(reversed(rows))):
        ev.memo = {}
        assert dict(zip(order, ev.windowed(i, order))) == rows, order


def test_a_life_window_is_empty_where_every_day_it_reads_is_in_a_gap():
    """February's cohort reads 1 February to 6 March: nothing was loaded, and 0 would say that bob did not buy. Its first 60 days reach 10 April and more."""
    got = _sales(["n", "x@D7", "x@life(0, 40)"], ["cohort_month"], as_of="2026-06-30")
    assert got == [(YEAR[0], 1, 0, 30), (YEAR[1], 1, None, 0), (YEAR[3], 1, 40, 45)]
    assert _sales(["x@D7"], [], cohort=["2026-02-01", "2026-02-28"]) == [(None,)]
    assert _sales(["x@D7"], ["month"], period=["2026-02-01", "2026-02-28"]) == [(YEAR[1], None)]


def test_a_life_from_another_anchor_reads_the_days_of_its_own_cohorts():
    """By the sign-up, a month before the birth here: ann's D7 is 1 to 7 December, before the first sale: empty, and so is a row that no cohort has."""
    raw = {**SALES_MODEL, "entity": {**SALES_MODEL["entity"], "anchors": {"signup": "signed"}}}
    con = duckdb.connect()
    con.execute(SALES + "ALTER TABLE people ADD COLUMN signed DATE; UPDATE people SET signed = born - INTERVAL 31 DAY")
    m = build(raw)
    request = {"measures": ["n", "x@D7@anchor(signup)", "x@life(0, 40)@anchor(signup)"], "by": ["month"], "period": ["2025-12-01", "2026-04-30"], "as_of": "2026-06-30"}
    rows = [tuple(r) for r in Engine(m, con=con).run(request).rows]
    assert rows == [tuple(r) for r in Evaluator(m, con, Data(m, con)).answer(request)]
    # December reads 1 December to 6 January and to 9 February; January (bob) to 6 February, with January's sales; February has no cohort; March (cid, from the 1st) reads to 6 April and to 10 May: his day 40 is 10 April
    assert [r[2:] for r in rows] == [(None, 10), (0, 0), (None, 0), (0, 45), (0, 0)]


def test_a_step_of_life_is_empty_where_every_day_it_reads_is_in_a_gap():
    """The February cohort's weeks: week 0 ends on 6 March, week 4 (days 28 to 34) reads 1 March to 3 April, week 6 (42 to 48) 15 March to 17 April, where
    sales were loaded: a true 0. A sale of ann on 7 April, in her week 13, makes the weeks up to it rows."""
    rows = _sales(["n", "x"], ["cohort_month", "life_week"], "INSERT INTO sales VALUES (1, DATE '2026-04-07', 7)", cohort=["2026-01-01", "2026-02-28"], as_of="2026-06-30")
    got = {(month.month, week): x for month, week, _, x in rows}
    assert (got[1, 1], got[1, 2]) == (10, 20) and got[2, 0] is None and got[2, 4] is None and got[2, 6] == 0 and got[2, 13] is None        # 3 May to 5 June


@pytest.mark.parametrize("measure, by, period, said", [
    ("x@delta(-1, month)", [], ["2026-04-01", "2026-04-30"], "in the month 2026-03 ("),                        # 45 more than in March: there is no March
    ("x@last(3, month)", ["month"], ["2026-04-01", "2026-04-30"], "in the months 2026-02 to 2026-03 ("),
    ("x@to_date(quarter)", [], ["2026-03-01", "2026-03-31"], "in the month 2026-02 ("),
    ("x@shift(-1, year)", ["month"], ["2026-01-01", "2026-01-31"], "in the month 2025-01 ("),                 # before the data starts
    ("x@D30", ["cohort_month"], ["2026-01-15", "2026-01-31"], "in the days 2026-02-01 to 2026-03-01 ("),
    ("x@last(3, day)", ["month"], ["2026-04-01", "2026-04-30"], None),                                         # its days are April's
    ("x@delta(-1, month)", [], ["2026-05-01", "2026-05-31"], None),                                            # April has rows
    ("x@shift(-1, month)@ignore(period)", [], ["2026-04-01", "2026-04-30"], None)])
def test_a_gap_read_outside_the_period_is_named(measure, by, period, said):
    """The period has no gap, and what it is compared with or adds up is one: the growth of April over a month nobody loaded."""
    con = duckdb.connect()
    con.execute(SALES)
    raw = {**SALES_MODEL, "facts": {**SALES_MODEL["facts"], "sales": {k: v for k, v in SALES_MODEL["facts"]["sales"].items() if k != "gaps"}}}
    told = [n for n in _gaps(Engine(build(raw), con=con).run({"measures": [measure], "by": by, "period": period, "as_of": "2026-06-30"}).notes) if "outside the request's `period`" in n]
    assert len(told) == (said is not None) and (said is None or said in told[0]), told


@pytest.mark.parametrize("dialect", list(DIALECTS))
def test_the_days_of_a_window_in_every_dialect(dialect):
    engine = Engine(build(SALES_MODEL), dialect=dialect)
    for query in ({"measures": ["x@last(1, month)"], "by": ["month", "country"], "period": ["2026-01-01", "2026-04-30"]}, {"measures": ["x@D7@shift(-1, month)"], "by": ["cohort_month"]},
                  {"measures": ["x"], "by": ["cohort_month", "life_week"]}, {"measures": ["x@D7@last(2, week)"]}):
        assert "in_sales_0" in engine.compile({"as_of": AS_OF, **query}).sql


@pytest.mark.parametrize("dialect", list(DIALECTS))
def test_every_dialect(dialect):
    engine = Engine(build(model(gaps="empty")), dialect=dialect)
    for by in (["month"], ["month", "week", "zone"], []):
        assert "on_apps_0" in engine.compile({"measures": ["app_share", "app_trips@shift(-1, month)"], "by": by, "period": SPAN, "as_of": AS_OF}).sql


@pytest.mark.parametrize("keys, why", [({"gaps": "null"}, "one of zero, empty"), ({"gaps": "empty", "date": None}, "has no `date`"),
                                        ({"gaps": "empty", "date": None, "from": "day", "last_day": "day"}, "holds on every day")])
def test_refused(keys, why):
    with pytest.raises(ModelError, match=why):
        build(model(**keys))


# --- the parts of a union: yellow and apps as one fact, `trips`; every month has a yellow trip, so the whole has no gap
def union(apps: dict[str, Any] | None = None, **trips: Any) -> dict[str, Any]:
    raw = model()
    return {**raw, "tables": {**raw["tables"], "trips": {"union": {"column": "service", "columns": ["day", "zone_id"], "parts": {"yellow": {}, "apps": apps or {}}}},
                              "days": {"groups": {"of": "trips", "per": "day", "columns": {"n": {"agg": "count"}}}}},
            "facts": {"trips": {"table": "trips", "date": "day", "joins": {"zones": "zone_id"}, **trips}, "days": {"table": "days", "date": "day"}},
            "dimensions": {**raw["dimensions"], "service": {"table": "trips"}},
            "modifiers": {"own": {"filters": {"service": "yellow"}}, "not_apps": {"where": "{service} NOT IN ('apps') AND zone_id > 0"}},
            "measures": {"trips": {"fact": "trips", "agg": "count"}, "yellow_trips": {"fact": "trips", "agg": "count", "where": "service = 'yellow'"},
                         "bronx": {"fact": "trips", "agg": "count", "where": "zone_id = 1 OR service = 'yellow'"}, "busy": {"fact": "days", "agg": "count"}}}


def _codes(con, raw: dict[str, Any], **query: Any) -> dict[str, str]:
    r = Engine(build(raw), con=con).run({"measures": ["trips"], "by": ["month"], "period": SPAN, "as_of": AS_OF, **query})
    return {n.code: str(n) for n in r.notes if n.code in ("DATA_GAP", "DATA_ENDS")}


def test_a_part_of_a_union_that_skipped_a_month_is_named(con):
    """2, 4, 4, 1, 2 trips: November and February are the yellow ones alone, a number too small. By month, in one number, by the
    service itself, and of a fact on groups of the trips."""
    r = Engine(build(union()), con=con).run({"measures": ["trips"], "by": ["month"], "period": SPAN, "as_of": AS_OF})
    assert [x[1] for x in r.rows] == [2, 4, 4, 1, 2]
    for query in ({}, {"by": []}, {"by": ["month", "service"]}, {"period": None}, {"measures": ["bronx"]}, {"filters": {"zone": ["Queens"]}}):
        said = _codes(con, union(), **query)
        assert set(said) == {"DATA_GAP"} and "apps in the months 2025-11, 2026-02 (its data starts on 2025-12-01)" in said["DATA_GAP"], (query, said)
        assert "yellow" not in said["DATA_GAP"]
    assert "days, made of the rows of trips: a part of its table" in _codes(con, union(), measures=["busy"])["DATA_GAP"]


@pytest.mark.parametrize("query", [
    {"filters": {"service": ["yellow"]}}, {"filters": {"service": {"not": ["apps"]}}}, {"filters": {"or": [{"service": ["yellow"]}, {"service": {"starts_with": "yel"}}]}},
    {"measures": ["trips@own"]}, {"measures": ["trips@not_apps"]}, {"measures": ["yellow_trips"]},
    {"period": ["2025-12-01", "2026-01-31"]},                      # rows of both in both months
    {"by": ["zone"], "period": None},                                # no dates asked for
])
def test_a_part_the_answer_does_not_count_is_not_named(con, query):
    assert _codes(con, union(), **query) == {}


def test_a_filter_the_measure_ignores_leaves_no_part_out(con):
    assert "DATA_GAP" in _codes(con, union(), measures=["trips@ignore(service)"], filters={"service": ["yellow"]})


def test_a_part_that_ends_before_the_others_is_named(con):
    """The apps' log ends on 31 January and the yellow one on 31 March: the whole ends there too, and with a watermark as well. A part without a
    row is named; a period over before the end says nothing of it."""
    early = union({"where": "day < DATE '2026-02-01'"})
    for raw in (early, {**early, "facts": {**early["facts"], "trips": {**early["facts"]["trips"], "watermark": True}}}):
        said = _codes(con, raw)
        assert "apps on 2026-01-31; from the day after it to 2026-03-31" in said["DATA_ENDS"] and "apps in the month 2025-11 (" in said["DATA_GAP"]
    assert "DATA_ENDS" not in _codes(con, early, period=["2025-11-01", "2026-01-31"])
    assert "DATA_ENDS" not in _codes(con, early, as_of="2026-01-31")
    assert "apps at any time" in _codes(con, union({"where": "zone_id > 9"}))["DATA_GAP"]


def test_the_profile_file_keeps_the_parts(con, tmp_path):
    profile = Engine(build(union()), con=con).read_profile(full=True)
    assert [d.part for d in profile.days if d.fact == "trips"] == ["", "apps", "yellow"]
    save_profile(profile, tmp_path / "p.json")
    old = load_profile(tmp_path / "p.json")
    assert old.days == profile.days and Engine(build(union()), con=con).read_profile(full=True, previous=old).days == profile.days


# --- one log cut into files, and snapshots on regular dates (23 Dec 2026)
def _days_of(*parts: tuple[str, str, str]) -> Any:
    con = duckdb.connect()
    for name, first, last in parts:
        con.execute(f"CREATE TABLE {name} AS SELECT CAST(d AS DATE) AS day FROM range(DATE '{first}', DATE '{last}' + INTERVAL 1 DAY, INTERVAL 1 DAY) t(d)")
    raw = {"name": "x", "tables": {"log": {"union": {"column": "part", "columns": ["day"], "parts": {name: {} for name, _, _ in parts}}}},
           "facts": {"log": {"table": "log", "date": "day"}}, "measures": {"n": {"fact": "log", "agg": "count"}}}
    return con, raw


@pytest.mark.parametrize("parts, said", [
    ((("y2023", "2023-01-01", "2023-12-31"), ("y2024", "2024-01-01", "2024-12-31")), set()),
    ((("y2023", "2023-01-01", "2023-12-31"), ("y2024", "2024-01-03", "2024-12-31")), set()),                              # a holiday between them
    ((("north", "2023-01-01", "2024-06-30"), ("south", "2023-03-01", "2024-12-31")), {"DATA_ENDS", "DATA_GAP"}),       # two shops side by side: one closed or stopped sending
    ((("y2023", "2023-01-01", "2023-10-31"), ("y2024", "2024-01-01", "2024-12-31")), {"DATA_ENDS", "DATA_GAP"}),      # two months in neither
])
def test_files_that_follow_one_another_are_one_log(parts, said):
    """The flights of 2023 and of 2024 in two files: neither the end of the one nor the start of the other is a gap in the data."""
    con, raw = _days_of(*parts)
    for query in ({"by": ["month"]}, {}):
        r = Engine(build(raw), con=con).run({"measures": ["n"], "period": ["2023-01-01", "2024-12-31"], "as_of": "2024-12-31", **query})
        assert {n.code for n in r.notes if n.code.startswith("DATA_")} == said, (query, r.notes)


def _snapshots(*days: str) -> Any:
    con = duckdb.connect()
    con.execute("CREATE TABLE log (day DATE, n INTEGER)")
    con.executemany("INSERT INTO log VALUES (?, 10)", [[d] for d in days])
    raw = {"name": "x", "facts": {"log": {"table": "log", "date": "day"}}, "measures": {"level": {"fact": "log", "agg": "avg", "expr": "n"}, "n": {"fact": "log", "agg": "sum", "expr": "n"}}}
    return lambda **query: {n.code: str(n) for n in Engine(build(raw), con=con).run({"measures": ["n"], "as_of": "2030-01-01", **query}).notes if n.code.startswith("DATA_")}


def test_snapshots_on_regular_dates_have_no_gaps():
    """The pupils on 31 October of five years: no month between two counts is missing, and none is late before the next October. By day the 0 of the days
    between is said once, not as 1,456 gaps."""
    asked = _snapshots("2019-10-31", "2020-10-31", "2021-10-31", "2022-10-31", "2023-10-31")
    whole = ["2019-01-01", "2023-12-31"]
    assert asked(period=whole, by=["year"]) == {} and asked(period=whole) == {} and asked(by=["year"]) == {}
    said = asked(period=whole, by=["day"])
    assert set(said) == {"DATA_GAP"} and "its rows lie on regular dates, about 365 days apart" in said["DATA_GAP"] and "0 in the days between" in said["DATA_GAP"]
    assert set(asked(period=["2019-01-01", "2024-12-31"], by=["year"])) == {"DATA_ENDS"}          # October 2024 is due and not there


def test_a_snapshot_that_is_missing_is_a_gap():
    """Month ends of a year without April's: 60 days where 28 to 31 are usual."""
    ends = ["2025-01-31", "2025-02-28", "2025-03-31", "2025-05-31", "2025-06-30", "2025-07-31", "2025-08-31", "2025-09-30"]
    said = _snapshots(*ends)(period=["2025-01-01", "2025-09-30"], by=["month"])
    assert set(said) == {"DATA_GAP"} and "in the month 2025-04 (by" in said["DATA_GAP"]


# --- a level kept on regular dates, shorter apart than a month
def _level(days: list[dt.date], query: dict[str, Any], **fact: Any) -> tuple[list[Any], list[str]]:
    con = duckdb.connect()
    con.execute("CREATE TABLE stock (day DATE, n INTEGER)")
    con.executemany("INSERT INTO stock VALUES (?, 10)", [[d] for d in days])
    raw = {"name": "x", "facts": {"stock": {"table": "stock", "date": "day", **fact}}, "measures": {"level": {"fact": "stock", "agg": "sum", "expr": "n", "kind": "stock"}}}
    r = Engine(build(raw), con=con).run({"measures": ["level"], "as_of": "2026-04-30", **query})
    return [x[-1] for x in r.rows], _gaps(r.notes)


MONDAY = dt.date(2026, 1, 5)
TEN_DAYS = {"by": ["day"], "period": ["2026-01-05", "2026-01-13"]}


@pytest.mark.parametrize("step, shown, stands", [(7, [10, 0, 0, 0, 0, 0, 0, 10, 0], "`grain: week`"), (2, [10, 0, 10, 0, 10, 0, 10, 0, 10], ""), (3, [10, 0, 0, 10, 0, 0, 10, 0, 0], "")])
def test_a_level_kept_on_regular_dates_is_not_0_between_them(step, shown, stands):
    """10 pieces counted each Monday (each other day): the stock was never 0. Said once; empty where the fact says so."""
    days = [MONDAY + dt.timedelta(days=step * n) for n in range(12)]
    values, (said,) = _level(days, TEN_DAYS)
    assert values == shown and f"about {step} days apart" in said and "0 in the days between them" in said and stands in said and ("grain:" in said) == bool(stands)
    values, (said,) = _level(days, TEN_DAYS, gaps="empty")
    assert values == [v or None for v in shown] and "its measures are empty in the days between them (gaps: empty)" in said
    assert _level(days, {"by": ["day"], "period": ["2026-01-05", "2026-01-05"]}) == ([10], [])


def test_the_days_after_the_last_regular_date_are_said_too():
    """The last count is of 23 March, the next of 30 March: on 24 March nothing is late, and the stock is still not 0."""
    values, (said,) = _level([MONDAY + dt.timedelta(days=7 * n) for n in range(12)], {"by": ["day"], "period": ["2026-03-24", "2026-03-25"]})
    assert values == [0, 0] and "0 in the days between them" in said


def test_a_level_on_a_closed_sunday_is_told_and_a_flow_is_not():
    days = [MONDAY + dt.timedelta(days=n) for n in range(90) if (MONDAY + dt.timedelta(days=n)).isoweekday() < 6]
    values, (said,) = _level(days, TEN_DAYS)
    assert values == [10] * 5 + [0, 0, 10, 10] and "in the days 2026-01-10 to 2026-01-11" in said
    con = duckdb.connect()
    con.execute("CREATE TABLE log (day DATE)")
    con.executemany("INSERT INTO log VALUES (?)", [[d] for d in days])
    raw = {"name": "x", "facts": {"log": {"table": "log", "date": "day"}}, "measures": {"n": {"fact": "log", "agg": "count"}}}
    assert _gaps(Engine(build(raw), con=con).run({"measures": ["n"], "as_of": "2026-04-30", **TEN_DAYS}).notes) == []
