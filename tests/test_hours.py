"""`hour` and `minute` as keys of `by` (docs/design/hours.md): the start of the hour a row's time is in. The rows are counted
by hand on paper over seven visits, whose data tell the right answer from the plausible wrong ones: an hour of the clock
(hour_of_day) puts two days in one row, rounding puts 09:59:59 into 10:00, a day without its time puts all of it at 00:00."""
from __future__ import annotations

import contextlib
import datetime as dt

import duckdb
import pytest
import yaml
from conftest import said

from maratus import Engine, QueryError, build
from maratus.builder import clock
from maratus.drill import compile_rows
from maratus.model.zones import Turn, turns_of

VISITS = [(1, 1, "2026-03-01 00:10:00", 1),
          (2, 1, "2026-03-01 09:05:00", 2),
          (3, 2, "2026-03-01 09:59:59", 4),      # still 09:00: no rounding
          (4, 1, "2026-03-01 10:00:00", 8),      # the first moment of 10:00
          (5, 2, "2026-03-02 09:30:00", 16),     # the same hour of the clock, another day
          (6, 1, "2026-03-31 09:15:00", 32),     # a day no month before it has
          (7, 2, "2026-04-02 08:00:00", 64)]     # after as_of of most tests
# the day of the shop's books and the time at the till: a sale of the night after midnight belongs to the day before
SALES = [(1, "2026-03-01", "2026-03-01 09:20:00"), (2, "2026-03-01", "2026-03-02 00:30:00"), (3, "2026-03-02", "2026-03-02 00:40:00")]
RAW = """
name: hours
tables: {people: {key: id}, visits: {key: id}}
entity: {table: people, key: id, anchor: joined}
facts:
  visits: {date: seen, time: seen, entity: person}
  sales: {date: booked, time: sold_at}
  papers: {table: sales, date: booked}
  stays: {table: visits, from: seen, to: gone, entity: person}
dimensions: {person: {table: visits}}
measures:
  n: {fact: visits, agg: count}
  units: {fact: visits, agg: sum, expr: units}
  people: {fact: visits, agg: count_distinct, expr: person}
  sold: {fact: sales, agg: count}
  written: {fact: papers, agg: count}
  staying: {fact: stays, agg: count}
  went: {fact: stays, agg: count, read: ended}
  each: {expr: "units / nullif(n, 0)"}
"""
MARCH_1_2 = {"as_of": "2026-03-02", "period": ["2026-03-01", "2026-03-02"]}


def at(day: int, hour: int, minute: int = 0, month: int = 3) -> dt.datetime:
    return dt.datetime(2026, month, day, hour, minute)


@pytest.fixture(scope="module")
def hours(con, backend):
    """(engine on the backend, a function from a request to the rows of its answer) over the tables above."""
    con.execute("CREATE OR REPLACE TABLE hr_people AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-01')) p(id, joined)")
    con.execute("CREATE OR REPLACE TABLE hr_visits (id INTEGER, person INTEGER, seen TIMESTAMP, gone TIMESTAMP, units INTEGER)")
    con.execute("INSERT INTO hr_visits VALUES " + ", ".join(f"({i}, {p}, TIMESTAMP '{t}', TIMESTAMP '{t}' + INTERVAL 2 HOUR, {u})" for i, p, t, u in VISITS))
    con.execute("CREATE OR REPLACE TABLE hr_sales (id INTEGER, booked DATE, sold_at TIMESTAMP)")
    con.execute("INSERT INTO hr_sales VALUES " + ", ".join(f"({i}, DATE '{d}', TIMESTAMP '{t}')" for i, d, t in SALES))
    tables = backend.load(["people", "visits", "sales"], prefix="hr_")
    engine = Engine(build(yaml.safe_load(RAW)), tables, dialect=backend.name)

    def rows(request: dict, notes: tuple[str, ...] = ()) -> list[tuple]:
        c = engine.compile(request)
        assert tuple(n.code for n in said(c.notes, backend)) == notes, c.notes
        return backend.query(c.sql)
    return engine, rows


def shown(rows: list[tuple]) -> dict:
    """The rows with something in them, by their hour."""
    return {r[0]: r[1:] if len(r) > 2 else r[1] for r in rows if any(v for v in r[1:])}


def test_visits_by_hour(hours):
    """On paper: 1 March has a visit at 00, two at 09, one at 10; 2 March one at 09. Every hour of the two days is a row, 48
    of them. By hour_of_day 09 would hold 3; rounded, 10:00 of 1 March would hold 2."""
    got = hours[1]({"measures": ["n", "units"], "by": ["hour"], **MARCH_1_2})
    assert [r[0] for r in got] == [at(d, h) for d in (1, 2) for h in range(24)]
    assert shown(got) == {at(1, 0): (1, 1), at(1, 9): (2, 6), at(1, 10): (1, 8), at(2, 9): (1, 16)}
    assert all(r[1:] == (0, 0) or r[1] for r in got)


def test_visits_by_minute(hours):
    got = hours[1]({"measures": ["n"], "by": ["minute"], **MARCH_1_2})
    assert len(got) == 2 * 24 * 60 and got[0][0] == at(1, 0) and got[-1][0] == at(2, 23, 59)
    assert shown(got) == {at(1, 0, 10): 1, at(1, 9, 5): 1, at(1, 9, 59): 1, at(1, 10): 1, at(2, 9, 30): 1}


def test_an_hour_lies_in_its_day(hours):
    """Next to `day` and `hour_of_day` an hour is one row, under its own day: 48 rows, not 48 times 2; with `minute`, 60 a row."""
    got = hours[1]({"measures": ["n"], "by": ["day", "hour", "hour_of_day"], **MARCH_1_2})
    assert len(got) == 48 and all(h.date() == d and h.hour == c for d, h, c, _ in got)
    assert {r[1]: r[3] for r in got if r[3]} == {at(1, 0): 1, at(1, 9): 2, at(1, 10): 1, at(2, 9): 1}
    got = hours[1]({"measures": ["n"], "by": ["hour", "minute"], "as_of": "2026-03-01", "period": ["2026-03-01", "2026-03-01"]})
    assert len(got) == 1440 and all(m.replace(minute=0) == h for h, m, _ in got) and sum(r[2] for r in got) == 4


def test_filters_on_the_hours_of_the_day(hours):
    """Shop hours only: nine rows a day, no 0 for the night; Mondays only (2 March): 24."""
    got = hours[1]({"measures": ["n"], "by": ["hour"], "filters": {"hour_of_day": {"between": [9, 17]}}, **MARCH_1_2})
    assert [r[0] for r in got] == [at(d, h) for d in (1, 2) for h in range(9, 18)] and shown(got) == {at(1, 9): 2, at(1, 10): 1, at(2, 9): 1}
    got = hours[1]({"measures": ["n"], "by": ["hour"], "filters": {"day_of_week": [1]}, **MARCH_1_2})
    assert [r[0] for r in got] == [at(2, h) for h in range(24)] and shown(got) == {at(2, 9): 1}
    got = hours[1]({"measures": ["n"], "by": ["minute"], "filters": {"hour_of_day": [9]}, **MARCH_1_2})
    assert len(got) == 120 and {r[0].hour for r in got} == {9} and sum(r[1] for r in got) == 3


def test_a_shift_moves_an_hour_by_days(hours):
    """Yesterday next to today: 2 March 09:00 shows its own visit and the two of 1 March at 09. A month back, 31 March has no
    31 February: empty, not 0; the hours of 1 April show those of 1 March, not cut at the hour."""
    got = hours[1]({"measures": ["n", "n@shift(-1, day)", "n@delta(-1, day)"], "by": ["hour"], **MARCH_1_2})
    rows = {r[0]: r[1:] for r in got}
    assert rows[at(2, 9)] == (1, 2, -1) and rows[at(2, 0)] == (0, 1, -1) and rows[at(2, 10)] == (0, 1, -1) and rows[at(1, 9)][:2] == (2, 0)
    got = hours[1]({"measures": ["n", "n@shift(-1, month)"], "by": ["hour"], "as_of": "2026-04-01", "period": ["2026-03-31", "2026-04-01"]})
    rows = {r[0]: r[1:] for r in got}
    assert len(got) == 48 and rows[at(31, 9)] == (1, None) and rows[at(31, 10)] == (0, None) and rows[at(1, 9, month=4)] == (0, 2) and rows[at(1, 8, month=4)] == (0, 0)


def test_no_hour_after_as_of(hours):
    """`period` runs to 4 March, as_of is the 2nd: the hours of the days known, no 0 for those to come; without `period`, the
    hours with visits up to as_of."""
    got = hours[1]({"measures": ["n"], "by": ["hour"], "as_of": "2026-03-02", "period": ["2026-03-01", "2026-03-04"]})
    assert len(got) == 48 and got[-1][0] == at(2, 23)
    got = hours[1]({"measures": ["n"], "by": ["hour"], "as_of": "2026-03-31"})
    assert got == [(at(1, 0), 1), (at(1, 9), 2), (at(1, 10), 1), (at(2, 9), 1), (at(31, 9), 1)]


def test_no_hour_of_today_after_now(hours, monkeypatch):
    """as_of is today, 09:30 on the clock: the rows end with 09:00, which says so. A 0 at 10:00 would be a fall nobody saw."""
    monkeypatch.setattr(clock, "now_in", lambda zone: at(2, 9, 30))
    got = hours[1]({"measures": ["n"], "by": ["hour"], **MARCH_1_2}, ("HOURS_SO_FAR",))
    assert len(got) == 34 and got[-1] == (at(2, 9), 1)
    got = hours[1]({"measures": ["n"], "by": ["minute"], **MARCH_1_2}, ("HOURS_SO_FAR",))
    assert got[-1] == (at(2, 9, 30), 1)
    monkeypatch.setattr(clock, "now_in", lambda zone: at(3, 9, 30))
    assert len(hours[1]({"measures": ["n"], "by": ["hour"], **MARCH_1_2})) == 48


def test_the_day_of_the_books_and_the_time_of_the_till(hours):
    """A sale booked on 1 March at 00:30 of the night after: its hour is 00:00 of 1 March, the day it is booked on, as `day`
    and `hour_of_day` say of it: so the hours of a day add up to the day. The fact without a `time` has all at 00:00, said."""
    request = {"measures": ["sold"], **MARCH_1_2}
    assert shown(hours[1]({**request, "by": ["hour"]})) == {at(1, 9): 1, at(1, 0): 1, at(2, 0): 1}
    assert hours[1]({**request, "by": ["day"]}) == [(dt.date(2026, 3, 1), 2), (dt.date(2026, 3, 2), 1)]
    assert shown(hours[1]({"measures": ["written"], "by": ["hour"], **MARCH_1_2}, ("HOUR_OF_DATE",))) == {at(1, 0): 2, at(2, 0): 1}


JOBS = [("2026-03-29 09:10:00", "2026-03-29 14:20:00"), ("2026-03-29 09:20:00", None), ("2026-03-29 09:59:59", "2026-03-30 02:05:00"),
        ("2026-03-30 02:30:00", "2026-03-30 02:30:00"), (None, "2026-03-30 05:00:00")]


@pytest.fixture(scope="module")
def jobs(con, backend):
    con.execute("CREATE OR REPLACE TABLE hj_jobs (seen TIMESTAMP, done TIMESTAMP)")
    con.executemany("INSERT INTO hj_jobs VALUES (?, ?)", JOBS)
    engine = Engine(build({"name": "jobs", "facts": {"jobs": {"date": "seen", "time": "done"}}, "measures": {"n": {"fact": "jobs", "agg": "count"}}}),
                    backend.load(["jobs"], prefix="hj_"), dialect=backend.name)
    return lambda by, **rest: backend.query(engine.compile({"measures": ["n"], "by": by, "as_of": "2026-03-31", **rest}).sql)


def test_a_dated_row_without_its_time_is_at_midnight(jobs):
    """The job seen on the 29th at 09:20 and not done (an empty `time`) is of its day, at 00:00: not of an empty hour, and not at 09:00,
    the clock of another column. So the hours of the 29th add up to its 3 jobs: 00:00, 02:00 (done the night after, on the day it
    was seen) and 14:00."""
    days = {"period": ["2026-03-29", "2026-03-30"]}
    by_hour = jobs(["hour"], **days)
    assert len(by_hour) == 48 and shown(by_hour) == {at(29, 0): 1, at(29, 2): 1, at(29, 14): 1, at(30, 2): 1}
    d29, d30 = dt.date(2026, 3, 29), dt.date(2026, 3, 30)
    assert jobs(["day", "hour"], fill=False, **days) == [(d29, at(29, 0), 1), (d29, at(29, 2), 1), (d29, at(29, 14), 1), (d30, at(30, 2), 1)]
    assert jobs(["minute"], fill=False, **days) == [(at(29, 0), 1), (at(29, 2, 5), 1), (at(29, 14, 20), 1), (at(30, 2, 30), 1)]
    assert shown(jobs(["hour_of_day"], **days)) == {0: 1, 2: 2, 14: 1}
    assert shown(jobs(["day"], filters={"hour_of_day": [0]}, **days)) == {d29: 1}


def test_a_row_without_a_date_has_no_hour(jobs):
    """The job done on the 30th at 05:00 and never seen has no date: its hour and hour_of_day are empty, as its day is."""
    for by in ("day", "hour", "hour_of_day"):
        assert {r[0]: r[1] for r in jobs([by])}[None] == 1, by
    assert not any(r[0] == 5 for r in jobs(["hour_of_day"]))


def test_the_note_of_midnight_reads_the_type_of_the_column():
    """An engine that read the types of the columns says it of a DATE, not of a TIMESTAMP: by the hour of the day and under a filter
    on it too, where the flights of a day were all at hour 0 and hours 1 to 23 had a 0 that looked measured (logistics, 23 Dec 2026)."""
    con = duckdb.connect()
    con.execute("CREATE TABLE a AS SELECT DATE '2026-03-01' AS d, TIMESTAMP '2026-03-01 09:00:00' AS ts")
    for spec, codes in (({"date": "d"}, ["HOUR_OF_DATE"]), ({"date": "ts"}, []), ({"date": "d", "time": "ts"}, [])):
        engine = Engine(build({"name": "x", "facts": {"a": spec}, "measures": {"n": {"fact": "a", "agg": "count"}}}), con=con)
        day = {"measures": ["n"], "as_of": "2026-03-02"}
        for query, noted in (({"by": ["hour"]}, codes), ({"by": ["hour_of_day"]}, codes), ({"by": ["hour", "hour_of_day"]}, codes),
                             ({"filters": {"hour_of_day": [9]}}, codes), ({"measures": ["n@ignore(hour_of_day)"], "filters": {"hour_of_day": [9]}}, []),
                             ({"by": ["day"]}, []), ({"by": ["day_of_week"]}, [])):
            assert [n.code for n in engine.run({**day, **query}).notes] == noted, (spec, query)


def test_a_time_that_is_a_number_is_said():
    """Minutes of the day as `time`: they order the rows of a day (its first row's `v` is 'early'), and an answer by the hour is refused in
    the model's words, not with the database's; `check` names the column."""
    con = duckdb.connect()
    con.execute("CREATE TABLE a AS SELECT * FROM (VALUES (1, DATE '2026-03-01', 840, 'late'), (1, DATE '2026-03-01', 540, 'early')) t(k, d, m, v)")
    engine = Engine(build({"name": "x", "facts": {"a": {"date": "d", "time": "m", "row_number": {"nth": ["k"]}}},
                           "measures": {"n": {"fact": "a", "agg": "count"}, "first_v": {"fact": "a", "agg": "max", "expr": "v", "where": "nth = 1"}}}), con=con)
    assert engine.run({"measures": ["n"], "by": ["day"], "as_of": "2026-03-02"}).rows == ((dt.date(2026, 3, 1), 2),)
    assert engine.run({"measures": ["first_v"], "as_of": "2026-03-02"}).rows == (("early",),)
    for ask in (engine.run, engine.arrow):
        with pytest.raises(QueryError, match="a.m, the `time` of a, is INTEGER, not a time"):
            ask({"measures": ["n"], "by": ["hour_of_day"], "as_of": "2026-03-02"})
    assert [p for p in engine.check().problems if p.startswith("fact a: time: m is no time")]


def test_calculations_along_the_hours(hours):
    """The running number of visits goes along the hours over midnight: 1, 3, 4, then 5 at 09:00 of 2 March; the hour before
    09:00 of 1 March has none; beside `day` too, which is only the name of an hour's day: the running number starts again at midnight when it names it; an
    hour ranks among all of them, and within its day by name."""
    got = hours[1]({"measures": ["n", "sofar", "before"], "formulas": {"sofar": "running(n)", "before": "previous(n, 1)"}, "by": ["hour"], **MARCH_1_2})
    rows = {r[0]: r[1:] for r in got}
    assert rows[at(1, 0)] == (1, 1, None) and rows[at(1, 9)] == (2, 3, 0) and rows[at(1, 10)] == (1, 4, 2) and rows[at(2, 8)] == (0, 4, 0) and rows[at(2, 9)] == (1, 5, 0)
    got = hours[1]({"measures": ["place", "of_day", "sofar", "today"], "formulas": {"place": "rank(n)", "of_day": "rank(n, day)", "sofar": "running(n)", "today": "running(n, day)"},
                    "by": ["day", "hour"], "fill": False, **MARCH_1_2})
    assert {r[1]: r[2:] for r in got} == {at(1, 0): (2, 2, 1, 1), at(1, 9): (1, 1, 3, 3), at(1, 10): (2, 2, 4, 4), at(2, 9): (2, 1, 5, 1)}


def test_totals_and_other_measures(hours):
    """The total counts a person once; an hour's ratio is of the hour; the whole day's number stands beside each of its hours
    with @total(hour); `having`, `sort` and `limit` are the answer's."""
    got = hours[1]({"measures": ["people", "each", "n@total(hour)"], "by": ["hour"], "fill": False, "totals": True, **MARCH_1_2})
    assert got == [(at(1, 0), 1, 1, 5, False), (at(1, 9), 2, 3, 5, False), (at(1, 10), 1, 8, 5, False), (at(2, 9), 1, 16, 5, False), (None, 2, 6.2, 5, True)]
    got = hours[1]({"measures": ["n", "n@total(hour)"], "by": ["day", "hour"], "having": {"n": {"gt": 0}}, "sort": ["n", "desc"], "limit": 1, **MARCH_1_2})
    assert got == [(dt.date(2026, 3, 1), at(1, 9), 2, 4)]


def test_too_many_minutes_are_not_filled(hours):
    """A month by minute is 44 640 rows, more than `fill` adds: the minutes with visits alone, and the note; `day` next to it is
    not filled either (a day would stand beside minutes of another)."""
    request = {"measures": ["n"], "as_of": "2026-03-31", "period": ["2026-03-01", "2026-03-31"]}
    assert len(hours[1]({**request, "by": ["minute"]}, ("SPINE_TOO_LONG",))) == 6
    got = hours[1]({**request, "by": ["day", "minute"]}, ("SPINE_TOO_LONG",))
    assert len(got) == 6 and all(m.date() == d for d, m, _ in got)
    assert len(hours[1]({**request, "by": ["hour"]})) == 31 * 24


def test_the_rows_behind_an_hour(hours, backend):
    engine, _ = hours
    for cell in (at(1, 9), "2026-03-01T09:00:00"):
        c = compile_rows(engine.model, {"measures": ["n"], "by": ["hour"], **MARCH_1_2}, {"hour": cell}, tables=engine.tables, dialect=backend.name)
        assert len(backend.query(c.sql)) == 2
    with pytest.raises(QueryError, match="is a time"):
        compile_rows(engine.model, {"measures": ["n"], "by": ["hour"], **MARCH_1_2}, {"hour": "nine"}, tables=engine.tables, dialect=backend.name)


def test_a_series_by_hour_is_refused(hours):
    with pytest.raises(QueryError, match="a series by hour is not built"):
        hours[0].series({"measures": ["n"], "by": ["day", "hour"], **MARCH_1_2})


@pytest.mark.parametrize(("request_", "why"), [
    ({"measures": ["staying"], "by": ["hour"]}, "a state .* is read on days"),
    ({"measures": ["went"], "by": ["hour"]}, "the rows that end are read on the day"),
    ({"measures": ["n@D7"], "by": ["hour"]}, "a life window counts each cohort from the day"),
    ({"measures": ["n@last(7, day)"], "by": ["hour"]}, "a window over dates ends at the end of a row's day"),
    ({"measures": ["n@to_date(month)"], "by": ["minute"]}, "a window over dates ends at the end of a row's day"),
    ({"measures": ["n@parallel(-1, month)"], "by": ["hour"]}, "hour is a part of a day"),
    ({"measures": ["n@same_entities(-1, month)"], "by": ["hour"]}, "like-for-like"),
    ({"measures": ["f"], "formulas": {"f": "forecast(n, 5, linear)"}, "by": ["hour"]}, "by hour it is not built"),
    ({"measures": ["f"], "formulas": {"f": "payback(units, n)"}, "by": ["hour"]}, "payback"),
    ({"measures": ["f"], "formulas": {"f": "elapsed(hour)"}, "by": ["hour"]}, "elapsed"),
    ({"measures": ["n"], "by": ["cohort_hour"]}, "cohort_hour"),
    ({"measures": ["n"], "by": ["day"], "filters": {"hour": ["2026-03-01T09:00:00"]}}, "hour is a key of `by`"),
])
def test_refused_by_name(hours, request_, why):
    with pytest.raises(QueryError, match=why):
        hours[0].compile({**request_, **MARCH_1_2})


def test_a_dimension_of_the_model_named_hour_comes_first(hours, backend):
    """A model with its own `hour` (a number of the row) keeps it, in `by` and in filters; `minute` is the key."""
    raw = yaml.safe_load(RAW)
    raw["dimensions"]["hour"] = {"table": "visits", "expr": "person * 100"}
    engine = Engine(build(raw), hours[0].tables, dialect=backend.name)
    got = backend.query(engine.compile({"measures": ["n"], "by": ["hour"], "filters": {"hour": [100]}, **MARCH_1_2}).sql)
    assert got == [(100, 3)]
    assert engine.catalog()["calendar"].count("minute") == 1 and "hour" not in engine.catalog()["calendar"]


# --- the clock of a zone

BERLIN = """
name: berlin
timezone: Europe/Berlin
tables: {turns: {zoned: [ts]}, places: {key: place}, people: {key: person}}
entity: {table: people, key: person, anchor: joined}
facts:
  turns: {date: ts, entity: person}
  local: {table: turns, date: wall, entity: person, joins: {places: place}}
dimensions: {town: {table: places}}
measures:
  n: {fact: turns, agg: count}
  w: {fact: local, agg: count}
  n_each: {agg: avg, of: n, per: entity}
  twice: {expr: 2 * n}
  twice_each: {agg: avg, of: twice, per: entity}
  both: {expr: "coalesce(n, 0) + w"}
  both_each: {agg: avg, of: both, per: entity}
  mean_wall: {fact: turns, agg: avg, expr: "date_part('minute', wall)"}
  watched: {expr: w + 0, guard: n >= 0}
modifiers: {in_ulm: {filters: {town: ulm}}}
"""


@pytest.fixture(scope="module")
def berlin(con, backend):
    rows = [("2026-03-29 00:30:00+00", "2026-03-29 01:30:00"), ("2026-03-29 01:30:00+00", "2026-03-29 03:30:00"),      # 02:00 to 03:00 is not there
            ("2026-10-25 00:30:00+00", "2026-10-25 02:30:00"), ("2026-10-25 01:30:00+00", "2026-10-25 02:30:00"),      # 02:00 comes twice
            ("2026-10-24 22:30:00+00", "2026-10-25 00:30:00")]                                                          # the day before in UTC
    con.execute("CREATE OR REPLACE TABLE hz_turns (ts TIMESTAMPTZ, wall TIMESTAMP, place INTEGER, person INTEGER)")
    con.execute("INSERT INTO hz_turns VALUES " + ", ".join(f"(TIMESTAMPTZ '{a}', TIMESTAMP '{b}', 1, 1)" for a, b in rows))
    con.execute("CREATE OR REPLACE TABLE hz_places AS SELECT 1 AS place, 'ulm' AS town")
    con.execute("CREATE OR REPLACE TABLE hz_people AS SELECT 1 AS person, DATE '2026-03-01' AS joined")
    con.execute("SET TimeZone = 'America/Los_Angeles'")
    try:
        tables = backend.load(["turns", "places", "people"], prefix="hz_")
    finally:
        con.execute("RESET TimeZone")
    engine = Engine(build(yaml.safe_load(BERLIN)), tables, dialect=backend.name)

    def rows_of(request: dict, notes: tuple[str, ...] | None) -> list[tuple]:
        c = engine.compile(request)
        assert notes is None or tuple(n.code for n in said(c.notes, backend)) == notes, c.notes
        run = backend.duck.execute if backend.name == "duckdb" else backend.other.con.execute if backend.name in ("postgres", "pg_duckdb") else None
        with contextlib.ExitStack() as stack:
            if run is not None:
                run("SET TimeZone = 'America/Los_Angeles'")
                stack.callback(run, "RESET TimeZone")
            return backend.query(c.sql)
    return rows_of


def test_an_hour_the_clocks_skip_is_no_row(berlin):
    """29 March 2026 in Berlin has 23 hours: no row for 02:00, which a 0 would show as an hour without events. A column of
    wall clocks names no zone: all 24."""
    day = {"as_of": "2026-03-31", "period": ["2026-03-29", "2026-03-29"], "by": ["hour"]}
    got = berlin({"measures": ["n"], **day}, ())
    assert [r[0].hour for r in got] == [0, 1, *range(3, 24)] and shown(got) == {at(29, 1): 1, at(29, 3): 1}
    assert len(berlin({"measures": ["w"], **day}, ("HOUR_OF_DATE",))) == 24
    got = berlin({"measures": ["n"], **day, "by": ["minute"]}, ())
    assert len(got) == 23 * 60 and not any(r[0].hour == 2 for r in got)


def test_a_measure_without_rows_takes_no_hour(berlin):
    """`n@in_ulm` is empty: the instants have no way to a town. It counts nothing, so the day of the wall clocks beside it
    has its 24 hours; next to `n`, which counts instants, 02:00 is gone and 23 are left."""
    day = {"as_of": "2026-03-31", "period": ["2026-03-29", "2026-03-29"], "by": ["hour"]}
    got = berlin({"measures": ["w@in_ulm", "n@in_ulm"], **day}, ("NO_LINK", "HOUR_OF_DATE"))
    assert len(got) == 24 and shown(got) == {at(29, 1): (1, None), at(29, 3): (1, None)}
    assert len(berlin({"measures": ["w@in_ulm", "n@in_ulm", "n"], **day}, ("NO_LINK", "HOUR_OF_DATE"))) == 23


@pytest.mark.parametrize(("measures", "more", "count"), [
    (["w", "n_each@in_ulm"], {}, 24),             # a nested measure, of a base measure or of a formula: empty inside, it counts nothing
    (["w", "twice_each@in_ulm"], {}, 24),
    (["w", "twice_each"], {"filters": {"town": "ulm"}}, 24),
    (["w", "both_each@in_ulm"], {}, 24),           # ... of a formula of two facts: the one that is not empty counts wall clocks
    (["w", "n_each"], {}, 23), (["w", "twice_each"], {}, 23), (["w", "both_each"], {}, 23),
    (["w", "mean_wall"], {}, 23),                 # without rows in most hours, but not empty by section 7: the data does not decide
    (["watched"], {}, 23), (["w"], {"having": {"n": {"gt": -1}}}, 23),     # read by a guard or by `having` alone
    (["watched"], {"filters": {"town": "ulm"}}, 24)])
def test_which_measures_take_the_skipped_hour(berlin, measures, more, count):
    """29 March in Berlin: 23 hours for an answer that counts instants anywhere in it, 24 for one that does not."""
    assert len(berlin({"measures": measures, "as_of": "2026-03-31", "period": ["2026-03-29", "2026-03-29"], "by": ["hour"], **more}, None)) == count


def test_an_hour_that_comes_twice_is_one_row(berlin):
    """25 October 2026 has 25 hours: 02:00 is one row of the clock and counts the events of both, said in a note."""
    got = berlin({"measures": ["n"], "as_of": "2026-10-31", "period": ["2026-10-25", "2026-10-25"], "by": ["hour"]}, ("HOUR_TWICE",))
    assert len(got) == 24 and shown(got) == {at(25, 0, month=10): 1, at(25, 2, month=10): 2}
    assert len(berlin({"measures": ["n"], "as_of": "2026-10-31", "period": ["2026-10-25", "2026-10-25"], "by": ["day"]}, ())) == 1


def test_the_turns_of_a_zone():
    """Berlin's two of 2026; Lord Howe turns by half an hour (5 April 2026 back from 02:00 to 01:30); UTC never."""
    d = dt.date
    assert turns_of("Europe/Berlin", d(2026, 1, 1), d(2026, 12, 31)) == [Turn(at(29, 2), at(29, 3), False), Turn(at(25, 2, month=10), at(25, 3, month=10), True)]
    assert turns_of("Europe/Berlin", d(2026, 3, 30), d(2026, 10, 24)) == [] == turns_of("UTC", d(2026, 1, 1), d(2026, 12, 31)) == turns_of(None, d(2026, 1, 1), d(2026, 1, 2))
    assert turns_of("Australia/Lord_Howe", d(2026, 4, 1), d(2026, 4, 30)) == [Turn(at(5, 1, 30, 4), at(5, 2, month=4), True)]


# --- against SQL written by hand over the shop's events

AS_OF = "2026-04-30"


def test_measures_of_the_shop_by_hour(check):
    """A count, distinct people, a filter through a join and a nested measure (the median of carts per customer in an hour)."""
    check({"measures": ["carts"], "by": ["hour"], "as_of": AS_OF, "period": ["2026-02-01", "2026-02-07"]},
          """SELECT h.h, count(e.event_time) FROM generate_series(TIMESTAMP '2026-02-01', TIMESTAMP '2026-02-07 23:00:00', INTERVAL 1 HOUR) h(h)
             LEFT JOIN events e ON date_trunc('hour', e.event_time) = h.h AND e.event_type = 'cart' GROUP BY 1 ORDER BY 1""", ["HOUR_OF_DATE"])
    check({"measures": ["carts", "carts@shift(-1, week)"], "by": ["hour"], "as_of": AS_OF, "fill": False, "period": ["2026-02-08", "2026-02-14"]},
          """WITH e AS (SELECT date_trunc('hour', event_time) h, CAST(event_time AS DATE) d FROM events WHERE event_type = 'cart')
             SELECT coalesce(a.h, b.h), coalesce(a.n, 0), coalesce(b.n, 0)
             FROM (SELECT h, count(*) n FROM e WHERE d BETWEEN DATE '2026-02-08' AND DATE '2026-02-14' GROUP BY 1) a
             FULL JOIN (SELECT h + INTERVAL 7 DAY h, count(*) n FROM e WHERE d BETWEEN DATE '2026-02-01' AND DATE '2026-02-07' GROUP BY 1) b ON a.h = b.h
             ORDER BY 1""", ["HOUR_OF_DATE"])
