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
