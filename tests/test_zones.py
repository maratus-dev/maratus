"""Facts dated by instants (TIMESTAMP WITH TIME ZONE): the model's `timezone` and a table's `zoned` columns (SEMANTICS
section 15). Rows near midnight written with different offsets, and around the changes of the clocks in Berlin (29 March
and 25 October 2026). Every engine test compares with SQL written by hand over each row's wall-clock time in Berlin, which
Python's own time zone database computes when the data is made (the columns *_local), never with the engine's SQL."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import tomllib
import zoneinfo
from pathlib import Path

import duckdb
import pytest
import yaml
from conftest import MODEL
from sqlglot import exp

from maratus import Engine, ModelError, QueryError, build
from maratus.dialect_mssql_zones import ZONES
from maratus.dialect_zones import utc_by_offsets
from maratus.model.zones import day_start

ZONE = "Europe/Berlin"
BERLIN = zoneinfo.ZoneInfo(ZONE)
SESSION = "America/Los_Angeles"     # the session's zone while the engine's SQL runs: neither the model's nor UTC
AS_OF = "2026-12-31"
YEAR = ["2026-01-01", "2026-12-31"]

USERS = [(1, "2026-01-31 23:30:00+00:00"),     # 1 February 00:30 in Berlin, 31 January in UTC
         (2, "2026-03-28 23:30:00+00:00"),     # 29 March 00:30, the clocks go forward at 02:00 that night
         (3, "2026-10-24 22:30:00+00:00"),     # 25 October 00:30 summer time, the clocks go back at 03:00 that night
         (4, "2026-02-10 12:00:00+05:00")]     # 10 February 08:00
EVENTS = [(1, 1, "2026-01-31 23:45:00+00:00", "view"),     # 1 February 00:45
          (2, 1, "2026-02-01 00:20:00+00:00", "buy"),      # 01:20: 35 minutes after the view
          (3, 1, "2026-02-01 22:30:00+00:00", "view"),     # 1 February 23:30, the day of the sign-up (in UTC the day after it)
          (4, 2, "2026-03-29 00:30:00+00:00", "view"),     # 01:30 winter time
          (5, 2, "2026-03-29 01:20:00+00:00", "buy"),      # 03:20 summer time: 50 minutes later, the clock 1 h 50 min later
          (6, 2, "2026-03-29 22:30:00+00:00", "view"),     # 30 March 00:30
          (7, 3, "2026-10-25 00:30:00+00:00", "view"),     # 02:30 summer time
          (8, 3, "2026-10-25 01:30:00+00:00", "buy"),      # 02:30 winter time: an hour later, the clock the same
          (9, 3, "2026-10-25 23:30:00+00:00", "view"),     # 26 October 00:30, the latest day
          (10, 4, "2026-02-28 23:30:00+00:00", "view"),    # 1 March 00:30
          (11, 4, "2026-02-10 06:59:00+00:00", "view"),    # 07:59, a minute before the sign-up
          (12, 4, "2026-01-01 00:30:00+14:00", "view"),    # 31 December 2025 11:30
          (13, 4, None, "view"),                           # no time
          (14, 2, "2026-03-28 22:40:00+00:00", "cart"),    # 28 March 23:40 winter time
          (15, 2, "2026-03-29 22:15:00+00:00", "pay")]     # 30 March 00:15 summer time: 23 h 35 min later, the clock 24 h 35 min
STAYS = [(1, 1, "2026-01-31 23:30:00+00:00", "2026-02-02 22:30:00+00:00"),    # 1 February 00:30 to 2 February 23:30
         (2, 2, "2026-03-28 22:30:00+00:00", "2026-03-29 22:30:00+00:00"),    # 28 March 23:30 to 30 March 00:30
         (3, 3, "2026-10-24 21:30:00+00:00", None)]                           # 24 October 23:30, still there

RAW = f"""
name: zones
timezone: {ZONE}
tables:
  users: {{key: user_id, zoned: [signed_up_at]}}
  events: {{zoned: [ts]}}
  stays: {{zoned: [came, left_at]}}
entity:
  table: users
  key: user_id
  anchor: signed_up_at
  axes: {{account: {{since: signed_up_at, units: [hour, day]}}, wall: {{since: signup_local, units: [hour]}}}}
facts:
  events: {{date: ts, entity: user_id}}
  stays: {{from: came, to: left_at, entity: user_id}}
  walls: {{table: events, date: ts_local, entity: user_id}}
dimensions:
  ts_hour: {{table: events, expr: hour(ts)}}
  kind: {{table: events}}
measures:
  n: {{fact: events, agg: count}}
  ids: {{fact: events, agg: sum, expr: event_id}}
  evening: {{fact: events, agg: count, where: "hour(ts) >= 22"}}
  staying: {{fact: stays, agg: count}}
  gone: {{fact: stays, agg: count, read: ended}}
  n_wall: {{fact: walls, agg: count}}
funnels:
  buy: {{fact: events, within: 1 hour, steps: {{viewed: "kind = 'view'", bought: "kind = 'buy'"}}, times: {{minutes: {{agg: max, unit: minute}}}}}}
  cart: {{fact: events, within: 1 day, steps: {{carted: "kind = 'cart'", paid: "kind = 'pay'"}}}}
"""


def _local(text: str | None) -> str:
    """The instant's wall-clock time in Berlin, as a TIMESTAMP literal (Python's zoneinfo, not the database's)."""
    if text is None:
        return "NULL"
    return f"TIMESTAMP '{dt.datetime.fromisoformat(text).astimezone(BERLIN).replace(tzinfo=None)}'"


def _instant(text: str | None) -> str:
    return "NULL" if text is None else f"TIMESTAMPTZ '{text}'"


def _make(con) -> None:
    """The tables, each instant next to its wall-clock time in Berlin (the hand-written SQL reads only the latter)."""
    con.execute("CREATE OR REPLACE TABLE tz_users (user_id INTEGER, signed_up_at TIMESTAMPTZ, signup_local TIMESTAMP)")
    con.execute("CREATE OR REPLACE TABLE tz_events (event_id INTEGER, user_id INTEGER, ts TIMESTAMPTZ, ts_local TIMESTAMP, kind VARCHAR)")
    con.execute("CREATE OR REPLACE TABLE tz_stays (stay_id INTEGER, user_id INTEGER, came TIMESTAMPTZ, came_local TIMESTAMP, left_at TIMESTAMPTZ, left_local TIMESTAMP)")
    con.execute("INSERT INTO tz_users VALUES " + ", ".join(f"({u}, {_instant(t)}, {_local(t)})" for u, t in USERS))
    con.execute("INSERT INTO tz_events VALUES " + ", ".join(f"({e}, {u}, {_instant(t)}, {_local(t)}, '{k}')" for e, u, t, k in EVENTS))
    con.execute("INSERT INTO tz_stays VALUES " + ", ".join(f"({s}, {u}, {_instant(a)}, {_local(a)}, {_instant(b)}, {_local(b)})" for s, u, a, b in STAYS))


@pytest.fixture(scope="module")
def zoned(con, backend):
    """(engine on the backend, the tables) for the model above, the tables copied to the backend under the prefix tz_."""
    _make(con)
    con.execute(f"SET TimeZone = '{SESSION}'")         # the values travel with Los Angeles' offsets (SQL Server, Trino keep them)
    try:
        tables = backend.load(["users", "events", "stays"], prefix="tz_")
    finally:
        con.execute("RESET TimeZone")
    return Engine(build(yaml.safe_load(RAW)), tables, dialect=backend.name), tables


@contextlib.contextmanager
def _away(backend):
    """DuckDB's and PostgreSQL's session in another zone than the model's: they read the day and the hour of an instant
    in the session's zone, so an answer right by accident (a machine in Berlin's zone) would be wrong here."""
    match backend.name:
        case "duckdb":
            run = backend.duck.execute
        case "postgres" | "pg_duckdb":
            run = backend.other.con.execute
        case _:
            yield
            return
    run(f"SET TimeZone = '{SESSION}'")
    try:
        yield
    finally:
        run("RESET TimeZone")


def _rows(backend, engine: Engine, request: dict, notes: int = 0) -> list[tuple]:
    compiled = engine.compile(request)
    assert len(compiled.notes) == notes, compiled.notes
    with _away(backend):
        return backend.query(compiled.sql)


def test_the_day_and_the_period_of_a_row_are_those_of_the_models_zone(con, backend, zoned):
    """The review's case: three rows near midnight with three offsets, two of them on 1 February in Berlin. The day of a
    row and the period's cut agree (before, the year held 3 rows and January plus February 1 or 0), on every database and
    whatever the session's or the column's own zone."""
    engine, _ = zoned
    by_day = _rows(backend, engine, {"measures": ["n", "ids"], "by": ["day"], "period": YEAR, "as_of": AS_OF, "fill": False})
    want = con.execute("""SELECT CAST(ts_local AS DATE), count(*), sum(event_id) FROM tz_events
                          WHERE CAST(ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert by_day == want and want[:2] == [(dt.date(2026, 2, 1), 3, 6), (dt.date(2026, 2, 10), 1, 11)], (by_day, want)
    feb = _rows(backend, engine, {"measures": ["n", "ids"], "by": ["month"], "period": ["2026-02-01", "2026-02-28"], "as_of": AS_OF})
    assert feb == con.execute("""SELECT DATE '2026-02-01', count(*), sum(event_id) FROM tz_events
                                 WHERE CAST(ts_local AS DATE) BETWEEN DATE '2026-02-01' AND DATE '2026-02-28'""").fetchall() == [(dt.date(2026, 2, 1), 4, 17)], feb
    year = sum(r[1] for r in by_day)
    months = sum(r[1] for m in range(1, 13) for r in _rows(backend, engine, {"measures": ["n"], "by": ["month"], "as_of": AS_OF, "fill": False,
                                                                                 "period": [f"2026-{m:02d}-01", str(dt.date(2026 + m // 12, m % 12 + 1, 1) - dt.timedelta(days=1))]}))
    assert year == months == 13


def test_hours_and_conditions_written_over_an_instant_read_its_local_time(con, backend, zoned):
    """A dimension's SQL (`hour(ts)`), the key hour_of_day and a measure's condition over the column read the hour in
    Berlin, not in the session's zone (DuckDB, PostgreSQL), the column's (ClickHouse), the offset stored (SQL Server) or
    UTC (Oracle)."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["n", "evening"], "by": ["ts_hour"], "period": YEAR, "as_of": AS_OF})
    want = con.execute("""SELECT hour(ts_local), count(*), count(*) FILTER (WHERE hour(ts_local) >= 22) FROM tz_events
                          WHERE CAST(ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and (23, 2, 2) in want, (got, want)
    assert _rows(backend, engine, {"measures": ["n", "evening"], "by": ["hour_of_day"], "period": YEAR, "as_of": AS_OF, "fill": False}) == want


def test_a_cohort_and_its_life_window_start_on_the_local_day_of_the_anchor(con, backend, zoned):
    """The entity's anchor is an instant too: a user who signed up at 00:30 in Berlin (23:30 UTC the day before) has
    their first day of life on the Berlin day, and the events of that evening are on it; a cohort is old enough by the
    local day of as_of (user 2 signed up on 29 March in Berlin, after as_of 28 March)."""
    engine, _ = zoned
    life = """SELECT CAST(u.signup_local AS DATE) c, count(e.event_id) FILTER (WHERE CAST(e.ts_local AS DATE) = CAST(u.signup_local AS DATE))
              FROM tz_users u LEFT JOIN tz_events e USING (user_id) WHERE CAST(u.signup_local AS DATE) <= DATE '{}' GROUP BY 1 ORDER BY 1"""
    got = _rows(backend, engine, {"measures": ["n@D1"], "by": ["cohort_day"], "as_of": AS_OF, "fill": False})
    want = con.execute(life.format(AS_OF)).fetchall()
    assert got == want and want[0] == (dt.date(2026, 2, 1), 3), (got, want)
    got = _rows(backend, engine, {"measures": ["n@D1"], "by": ["cohort_day"], "as_of": "2026-03-28", "fill": False})
    want = con.execute(life.format("2026-03-28")).fetchall()
    assert got == want and len(want) == 2, (got, want)


def test_hours_on_an_axis_count_elapsed_time(con, backend, zoned):
    """Whole hours from the sign-up to each event, both instants: elapsed time, not the wall clock (SEMANTICS section 15,
    as PostgreSQL's timestamptz subtraction). A minute before the sign-up is hour -1; across the night the clocks go
    forward, event 5 is 1 h 50 min after the sign-up (hour 1, the clock says 2 h 50 min); the night they go back, event 8
    is 3 hours after it (the clock says 2: the same hour as event 7, an hour earlier). Days stay local (event 6 is on day
    1, 30 March in Berlin)."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["n"], "by": ["account_hour", "account_day"], "period": YEAR, "as_of": AS_OF, "fill": False})
    want = con.execute("""SELECT CAST(floor((epoch(e.ts) - epoch(u.signed_up_at)) / 3600.0) AS INTEGER),
                                 date_diff('day', CAST(u.signup_local AS DATE), CAST(e.ts_local AS DATE)), count(*)
                          FROM tz_events e JOIN tz_users u USING (user_id)
                          WHERE CAST(e.ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert got == want and (-1, 0, 1) in want and (1, 0, 2) in want and (3, 0, 1) in want and (25, 1, 1) in want, (got, want)
    # the hour of the day next to them stays the wall clock's in Berlin (16 Dec 2026: the row's time the axis's hours
    # read is in UTC; the hour of the day read it too, an hour or two early)
    by_day_hour = _rows(backend, engine, {"measures": ["n"], "by": ["account_hour", "hour_of_day"], "period": YEAR, "as_of": AS_OF, "fill": False})
    want = con.execute("""SELECT CAST(floor((epoch(e.ts) - epoch(u.signed_up_at)) / 3600.0) AS INTEGER), hour(e.ts_local), count(*)
                          FROM tz_events e JOIN tz_users u USING (user_id)
                          WHERE CAST(e.ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()
    assert by_day_hour == want, (by_day_hour, want)


def test_a_window_in_hours_counts_elapsed_time(con, backend, zoned):
    """Three hours from the sign-up, both instants: event 8 is 3 hours after its sign-up, though the clock says 2; events
    11 and 14 are in the hour before theirs. The fact of wall clocks is read in the zone too: a time of the hour that
    came twice is the later (SEMANTICS, section 15), so its event 7 is 3 hours after too (Python's zoneinfo, `fold` 1)."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["n@life(0, 2, hour)", "n@life(0, 3, hour)", "n@life(-1, -1, hour)", "n@life(1, 24, hour)"], "as_of": AS_OF}, notes=2)     # YOUNG_COHORTS: who signed up after the 30th, the 29th
    want = con.execute("""SELECT count(*) FILTER (WHERE s >= 0 AND s < 3), count(*) FILTER (WHERE s >= 0 AND s < 4), count(*) FILTER (WHERE s >= -1 AND s < 0),
                                 count(*) FILTER (WHERE s >= 1 AND s < 25)
                          FROM (SELECT (epoch(e.ts) - epoch(u.signed_up_at)) / 3600.0 AS s FROM tz_events e JOIN tz_users u USING (user_id))""").fetchall()
    assert got == want and want[0][1] == want[0][0] + 1 and want[0][2] == 2, (got, want)
    if backend.name in ("clickhouse", "mssql"):          # they read a time that came twice by a rule of their own
        return
    signed = {u: dt.datetime.fromisoformat(t) for u, t in USERS}
    walls = [dt.datetime.fromisoformat(t).astimezone(BERLIN).replace(fold=1).astimezone(dt.UTC) - signed[u] for _, u, t, _ in EVENTS if t]
    in_hours = tuple(sum(dt.timedelta(hours=a) <= w < dt.timedelta(hours=b + 1) for w in walls) for a, b in ((0, 2), (0, 3), (-1, -1)))
    got = _rows(backend, engine, {"measures": ["n_wall@life(0, 2, hour)", "n_wall@life(0, 3, hour)", "n_wall@life(-1, -1, hour)"], "as_of": AS_OF}, notes=1)
    assert got == [in_hours] and in_hours[0] == want[0][0] - 1, (got, in_hours)


def test_a_wall_clock_end_is_read_in_the_zone_and_two_wall_clocks_keep_their_difference(con, backend, zoned):
    """An axis whose `since` is a column without a zone (the sign-up's wall clock in Berlin) and events that are
    instants: the wall clock is the time in the model's zone, so the hours are those of the axis of the instant. Events
    dated by a column without a zone on the same axis: two wall clocks, their difference (PostgreSQL's timestamp -
    timestamp), as before: events 7 and 8 an hour apart are both hour 2; also next to an axis whose `since` is an
    instant in the same request (each axis's hours on its own clock)."""
    engine, _ = zoned
    q = {"period": YEAR, "as_of": AS_OF, "fill": False}
    instants = _rows(backend, engine, {**q, "measures": ["n"], "by": ["account_hour"]})
    assert _rows(backend, engine, {**q, "measures": ["n"], "by": ["wall_hour"]}) == instants and (3, 1) in instants, instants
    got = _rows(backend, engine, {**q, "measures": ["n_wall"], "by": ["wall_hour"]})
    want = con.execute("""SELECT CAST(floor(date_diff('second', u.signup_local, e.ts_local) / 3600.0) AS INTEGER), count(*)
                          FROM tz_events e JOIN tz_users u USING (user_id)
                          WHERE CAST(e.ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and (2, 3) in want and (3, 1) not in want, (got, want)
    both = _rows(backend, engine, {**q, "measures": ["n_wall"], "by": ["wall_hour", "account_hour"]})    # per axis: account's instant
    summed = {w: sum(c for x, _, c in both if x == w) for w, _, _ in both}         # changes nothing of wall_hour (until 16 Dec)
    assert sorted(summed.items()) == want, (both, want)


def test_the_hour_a_row_ends_on_an_axis_is_elapsed_time(con, backend, zoned):
    """`read: ended` by hours: the stay that ended at 00:30 on 30 March, after the clocks went forward, ended 23 hours
    after the sign-up at 00:30 on 29 March (the clock says 24)."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["gone"], "by": ["account_hour"], "period": YEAR, "as_of": AS_OF, "fill": False})
    want = con.execute("""SELECT CAST(floor((epoch(s.left_at) - epoch(u.signed_up_at)) / 3600.0) AS INTEGER), count(*)
                          FROM tz_stays s JOIN tz_users u USING (user_id) WHERE s.left_at IS NOT NULL GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and (23, 1) in want, (got, want)


def test_a_state_holds_by_the_local_end_of_each_day(con, backend, zoned):
    """Stays in force at the end of each day (midnight in Berlin): a stay that began at 00:30 on 1 February (23:30 UTC on
    31 January) is not there at the end of 31 January; one that ended at 00:30 on 30 March, after the clocks went
    forward, is there at the end of 29 March. The days before the first stay's local day are not known: empty, not 0."""
    engine, _ = zoned
    held = """SELECT d, CASE WHEN d >= (SELECT min(CAST(came_local AS DATE)) FROM tz_stays)
                          THEN (SELECT count(*) FROM tz_stays WHERE came_local < d + 1 AND (left_local IS NULL OR left_local >= d + 1)) END
              FROM (SELECT CAST(x AS DATE) AS d FROM range(DATE '{}', DATE '{}' + 1, INTERVAL 1 DAY) t(x)) ORDER BY 1"""
    for first, last in (("2026-01-30", "2026-02-03"), ("2026-03-27", "2026-03-31"), ("2026-10-23", "2026-10-26")):
        got = _rows(backend, engine, {"measures": ["staying"], "by": ["day"], "period": [first, last], "as_of": AS_OF})
        want = con.execute(held.format(first, last)).fetchall()
        assert got == want and any(n for _, n in want), (got, want)
        assert first != "2026-01-30" or want[1:3] == [(dt.date(2026, 1, 31), None), (dt.date(2026, 2, 1), 1)], want


def test_a_funnels_window_and_time_to_convert_are_elapsed_time(con, backend, zoned):
    """A view and a buy within an hour of elapsed time (Amplitude's and Mixpanel's conversion windows), the start on its
    day in Berlin. Across the night the clocks go forward, a buy 50 minutes after the view is within the hour (1 h 50 min
    later by the clock); in the hour the clocks go back, a buy an hour after the view is within it, 60 minutes to convert
    (0 by the clock) (SEMANTICS section 15)."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["buy.viewed", "buy.bought", "buy.minutes"], "by": ["day"], "period": YEAR, "as_of": AS_OF, "fill": False})
    want = con.execute("""WITH s AS (SELECT v.user_id, v.ts_local d, v.ts t,
                                            (SELECT min(b.ts) FROM tz_events b WHERE b.user_id = v.user_id AND b.kind = 'buy'
                                             AND b.ts >= v.ts AND b.ts <= v.ts + INTERVAL 1 HOUR) b
                                     FROM tz_events v WHERE v.kind = 'view' AND CAST(v.ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31'),
                               k AS (SELECT user_id, arg_min(d, (b IS NULL, t)) d, arg_min((epoch(b) - epoch(t)) / 60.0, (b IS NULL, t)) m,
                                            bool_or(b IS NOT NULL) reached FROM s GROUP BY 1)
                          SELECT CAST(d AS DATE), count(*), count(*) FILTER (WHERE reached), max(m) FROM k GROUP BY 1 ORDER BY 1""").fetchall()
    assert got == want and (dt.date(2026, 3, 29), 1, 1, 50.0) in want and (dt.date(2026, 10, 25), 1, 1, 60.0) in want, (got, want)


def test_a_funnels_day_is_24_hours_and_its_rows_are_read_past_the_period_by_the_clock(con, backend, zoned):
    """`within: 1 day` is 24 hours of elapsed time (Amplitude's day): a pay 23 h 35 min after the cart, across the night
    the clocks go forward, is within it, though the clock says 24 h 35 min. The cart is on the period's last day, the
    pay two local days later: the rows of the later step are read a day past the window's reach in days."""
    engine, _ = zoned
    got = _rows(backend, engine, {"measures": ["cart.carted", "cart.paid"], "by": ["day"], "period": ["2026-03-01", "2026-03-28"], "as_of": AS_OF, "fill": False})
    want = con.execute("""SELECT CAST(v.ts_local AS DATE), count(*),
                                 count(*) FILTER (WHERE EXISTS (SELECT 1 FROM tz_events b WHERE b.user_id = v.user_id AND b.kind = 'pay'
                                                                AND b.ts >= v.ts AND b.ts <= v.ts + INTERVAL 24 HOUR))
                          FROM tz_events v WHERE v.kind = 'cart' AND CAST(v.ts_local AS DATE) BETWEEN DATE '2026-03-01' AND DATE '2026-03-28'
                          GROUP BY 1 ORDER BY 1""").fetchall()
    clock = con.execute("SELECT max(ts_local) FILTER (WHERE kind = 'pay') - max(ts_local) FILTER (WHERE kind = 'cart') FROM tz_events").fetchone()[0]
    assert got == want == [(dt.date(2026, 3, 28), 1, 1)] and clock > dt.timedelta(days=1), (got, want, clock)


def test_a_wall_clock_is_moved_to_utc_from_the_zones_offsets_as_duckdb_moves_it():
    """Oracle and Trino move a wall-clock time to UTC from the zone's offsets a day before and after it, read by
    conversions from UTC only (dialect_zones): Oracle's FROM_TZ refuses a time the clocks skip, Trino takes the earlier
    of a time they repeat. The same formula in DuckDB's SQL gives DuckDB's (and PostgreSQL's) own conversion at every
    quarter of an hour of two years, in zones whose clocks change at 02:00, at midnight, by 30 minutes, south of the
    equator, backwards in winter (Dublin) and by a whole day (Apia, 2011)."""
    def call(name: str, *args: exp.Expr) -> exp.Expr:
        return exp.Anonymous(this=name, expressions=list(args))
    zones = ["Europe/Berlin", "America/New_York", "Australia/Sydney", "America/Santiago", "Australia/Lord_Howe", "Europe/Dublin", "Pacific/Apia"]
    con = duckdb.connect()
    for zone in zones:
        def wall_of_utc(t: exp.Expr, zone: str = zone) -> exp.Expr:
            return exp.cast(call("timezone", exp.Literal.string(zone), call("timezone", exp.Literal.string("UTC"), exp.cast(t, "TIMESTAMP"))), "TIMESTAMP")
        ours = utc_by_offsets(exp.column("x"), wall_of_utc, exp.DataType.build("TIMESTAMP")).sql("duckdb")
        start = "2011-01-01" if zone == "Pacific/Apia" else "2025-01-01"
        n, differ = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE {ours} IS DISTINCT FROM CAST(timezone('UTC', timezone('{zone}', x)) AS TIMESTAMP))
                                    FROM (SELECT unnest(range(TIMESTAMP '{start}', TIMESTAMP '{start}' + INTERVAL 2 YEAR, INTERVAL 15 MINUTE)) x)""").fetchone()
        assert n > 70000 and differ == 0, (zone, differ)


def test_the_watermark_is_the_local_day_of_the_latest_row(con, backend, zoned):
    """`watermark: true` is the day of the latest row in Berlin: 26 October (23:30 UTC on the 25th); the days after it
    are empty, the 26th has its row."""
    _, tables = zoned
    raw = yaml.safe_load(RAW)
    raw["facts"]["events"]["watermark"] = True
    engine = Engine(build(raw), tables, dialect=backend.name)
    got = _rows(backend, engine, {"measures": ["n"], "by": ["day"], "period": ["2026-10-24", "2026-10-28"], "as_of": "2026-10-28"}, notes=1)
    assert got == [(dt.date(2026, 10, 24), 0), (dt.date(2026, 10, 25), 2), (dt.date(2026, 10, 26), 1), (dt.date(2026, 10, 27), None),
                   (dt.date(2026, 10, 28), None)], got
    assert con.execute("SELECT max(CAST(ts_local AS DATE)) FROM tz_events").fetchone() == (dt.date(2026, 10, 26),)


def test_duckdb_answers_the_same_in_any_session_zone(con):
    """The same answer from a DuckDB session in Tokyo as from one in Berlin's neighbour (the machine's): the statement
    says the zone, it does not take the session's."""
    tokyo = duckdb.connect()
    _make(tokyo)
    tokyo.execute("SET TimeZone = 'Asia/Tokyo'")
    engine = Engine(build(yaml.safe_load(RAW)), {t: f"tz_{t}" for t in ("users", "events", "stays")})
    sql = engine.compile({"measures": ["n", "evening"], "by": ["day", "hour_of_day"], "period": YEAR, "as_of": AS_OF, "fill": False}).sql
    _make(con)
    assert tokyo.execute(sql).fetchall() == con.execute(sql).fetchall() == con.execute(
        """SELECT CAST(ts_local AS DATE), hour(ts_local), count(*), count(*) FILTER (WHERE hour(ts_local) >= 22) FROM tz_events
           WHERE CAST(ts_local AS DATE) BETWEEN DATE '2026-01-01' AND DATE '2026-12-31' GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()


def test_a_model_without_zoned_columns_compiles_as_before(engine):
    """`timezone` alone changes no SQL: only the columns a table names in `zoned` are converted; DATE and TIMESTAMP
    columns are read as they are (the whole suite's SQL is unchanged, tests/sqldump.py)."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["timezone"] = "Asia/Tokyo"
    raw["tables"]["campaigns"]["zoned"] = ["launched_at"]         # a column no date of the model reads
    tokyo = Engine(build(raw))
    for q in ({"measures": ["orders", "revenue@D30", "carts"], "by": ["month", "account_hour"], "as_of": "2026-04-30"},
              {"measures": ["open_tickets", "purchase.bought"], "by": ["week"], "period": ["2026-02-01", "2026-03-31"], "as_of": "2026-04-30"}):
        assert tokyo.compile(q).sql == engine.compile(q).sql


def test_the_zone_is_checked_when_the_model_is_loaded():
    raw = yaml.safe_load(RAW)
    for zone, says in (("Europe/Berln", "did you mean Europe/Berlin"), ("+03:00", "a bare offset"), ("UTC+3", "a bare offset"), (3, "IANA")):
        raw["timezone"] = zone
        with pytest.raises(ModelError, match=says):
            build(raw)
    raw["timezone"] = "UTC"
    raw["tables"]["events"]["zoned"] = "ts"
    with pytest.raises(ModelError, match="table events: zoned: a list"):
        build(raw)
    del raw["timezone"]
    raw["tables"]["events"]["zoned"] = ["ts"]
    assert build(raw).timezone is None              # UTC: the days of instants; today is the machine's date


def test_a_map_renames_the_zoned_columns(tmp_path):
    """A model built on this one with its tables' columns mapped (`extends`, `map`): the zoned column follows its new name."""
    (tmp_path / "base.yaml").write_text(RAW, encoding="utf-8")
    model = build({"extends": str(tmp_path / "base.yaml"), "map": {"events": "clicks", "events.ts": "clicked_at"}})
    assert model.zoned["clicks"] == frozenset({"clicked_at"})
    sql = Engine(model).compile({"measures": ["n"], "by": ["day"], "period": YEAR, "as_of": AS_OF}).sql
    assert "timezone('Europe/Berlin', CAST(clicks.clicked_at AS TIMESTAMPTZ))" in sql, sql


def test_today_is_the_models_zones(con):
    """A request without as_of is answered as of yesterday in the model's zone: 25 hours apart, the two ends of the
    world are never on the same day."""
    raw = yaml.safe_load(RAW)
    days = {}
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        raw["timezone"] = zone
        before = dt.datetime.now(zoneinfo.ZoneInfo(zone)).date()
        days[zone] = Engine(build(raw)).compile({"measures": ["n"]}).as_of
        assert days[zone] + dt.timedelta(days=1) in (before, dt.datetime.now(zoneinfo.ZoneInfo(zone)).date())
    assert days["Pacific/Kiritimati"] > days["Pacific/Pago_Pago"]
    assert "days are those of Pacific/Pago_Pago" in Engine(build(raw)).request_schema()["properties"]["as_of"]["description"]


NEW_YORK = zoneinfo.ZoneInfo("America/New_York")


def _in(zone: zoneinfo.ZoneInfo, text: str) -> dt.datetime:
    """The instant's wall-clock time in a zone (Python's zoneinfo)."""
    return dt.datetime.fromisoformat(text).astimezone(zone).replace(tzinfo=None)


def test_a_request_reads_the_days_and_hours_of_its_own_zone(backend, zoned):
    """`"timezone": "America/New_York"` over the model's Berlin: the day of a row, the period's cut, the hour a
    dimension's SQL reads and a measure's condition are those of New York's wall clock (Cube's, Looker's and Malloy's
    query time zone), computed here by Python's zoneinfo; the same request without it stays in Berlin. An axis in hours
    counts elapsed time, the same in any zone; its rows are those of New York's days."""
    engine, _ = zoned
    q = {"measures": ["n", "evening"], "by": ["day"], "period": ["2026-02-01", "2026-10-25"], "as_of": AS_OF, "fill": False}
    got = _rows(backend, engine, {**q, "timezone": "America/New_York"})
    local = [_in(NEW_YORK, t) for _, _, t, _ in EVENTS if t is not None]
    days = sorted({x.date() for x in local if dt.date(2026, 2, 1) <= x.date() <= dt.date(2026, 10, 25)})
    want = [(d, sum(x.date() == d for x in local), sum(x.date() == d and x.hour >= 22 for x in local)) for d in days]
    assert got == want and want[0] == (dt.date(2026, 2, 1), 1, 0), (got, want)      # Berlin's 1 February has 3 (two are 31 January there)
    assert _rows(backend, engine, q) != got              # Berlin's days
    hours = _rows(backend, engine, {"measures": ["n"], "by": ["account_hour"], "period": YEAR, "as_of": AS_OF, "fill": False, "timezone": "America/New_York"})
    signed = {u: dt.datetime.fromisoformat(t) for u, t in USERS}
    seen = [(int((dt.datetime.fromisoformat(t) - signed[u]).total_seconds() // 3600), _in(NEW_YORK, t).date()) for _, u, t, _ in EVENTS if t is not None]
    counted = [h for h, day in seen if dt.date(2026, 1, 1) <= day <= dt.date(2026, 12, 31)]
    assert hours == sorted((h, counted.count(h)) for h in set(counted)), hours


def test_a_request_zone_is_checked_and_sets_today():
    """An IANA name, as the model's; without as_of, the request is as of yesterday in its zone; a rollup holds the
    days of the model's zone and answers only requests in it."""
    raw = yaml.safe_load(RAW)
    raw["rollups"] = {"daily": {"measures": ["n"], "dimensions": ["kind"]}}
    engine = Engine(build(raw), rollups={"daily": "2026-12-31"})
    for zone, says in (("Europe/Berln", "did you mean Europe/Berlin"), ("+03:00", "a bare offset"), (3, "IANA")):
        with pytest.raises(QueryError, match=says):
            engine.compile({"measures": ["n"], "timezone": zone})
    for zone in ("Pacific/Kiritimati", "Pacific/Pago_Pago"):
        before = dt.datetime.now(zoneinfo.ZoneInfo(zone)).date()
        day = engine.compile({"measures": ["n"], "timezone": zone}).as_of
        assert day + dt.timedelta(days=1) in (before, dt.datetime.now(zoneinfo.ZoneInfo(zone)).date())
    q = {"measures": ["n"], "by": ["kind"], "period": YEAR, "as_of": AS_OF}
    assert [u.verdict for u in engine.compile(q).rollups] == ["read"]
    assert [u.verdict for u in engine.compile({**q, "timezone": ZONE}).rollups] == ["read"]          # the model's own zone
    other = engine.compile({**q, "timezone": "America/New_York"})
    assert [(u.verdict, u.why) for u in other.rollups] == [("not_fit", "it holds the days of Europe/Berlin, the request's are those of America/New_York")]
    assert "America/New_York" in other.sql and "Europe/Berlin" not in other.sql


def test_sql_server_refuses_a_zone_its_windows_zones_do_not_match():
    """SQL Server converts by the zones of Windows; Australia/Sydney's had no record of the change of 2000 (the
    Olympics): refused there, read on the other databases."""
    raw = yaml.safe_load(RAW)
    raw["timezone"] = "Australia/Sydney"
    model = build(raw)
    q = {"measures": ["n"], "by": ["day"], "period": YEAR, "as_of": AS_OF}
    with pytest.raises(QueryError, match="SQL Server converts times by the zones of Windows"):
        Engine(model, dialect="mssql").compile(q)
    for name in ("duckdb", "postgres", "clickhouse", "trino", "oracle"):
        assert "Australia/Sydney" in Engine(model, dialect=name).compile(q).sql
    raw["timezone"] = ZONE
    assert "W. Europe Standard Time" in Engine(build(raw), dialect="mssql").compile(q).sql
    with pytest.raises(QueryError, match="SQL Server converts times by the zones of Windows"):      # nor a request in such a zone
        Engine(build(raw), dialect="mssql").compile({**q, "timezone": "Australia/Sydney"})


def _transitions(zone: zoneinfo.ZoneInfo, lo: dt.datetime, hi: dt.datetime) -> list[dt.datetime]:
    """The instants the zone's offset changes, to the second, between lo and hi (UTC)."""
    def off(t: dt.datetime) -> dt.timedelta | None:
        return t.astimezone(zone).utcoffset()
    out, t = [], lo
    while t < hi:
        n = t + dt.timedelta(days=1)
        if off(t) != off(n):
            a, b = t, n
            while b - a > dt.timedelta(seconds=1):
                m = a + (b - a) / 2
                a, b = (a, m) if off(a) != off(m) else (m, b)
            out.append(b.replace(microsecond=0))
        t = n
    return out


@pytest.mark.parametrize("windows", sorted(set(ZONES.values())))
def test_sql_server_converts_each_zone_as_the_iana_zone(backend, windows):
    """Every IANA name dialect_mssql_zones.py maps converts on the server as in Python's zoneinfo: at each change of the
    offset (a minute and an hour each side) and twice a month, 2000-2037. A zone the server's data or Python's tzdata
    changes fails here, not in an answer."""
    if backend.name != "mssql":
        pytest.skip("SQL Server's names of zones")
    utc = dt.UTC
    lo, hi = dt.datetime(2000, 1, 1, tzinfo=utc), dt.datetime(2038, 1, 1, tzinfo=utc)
    for name in sorted(z for z, w in ZONES.items() if w == windows):
        zone = zoneinfo.ZoneInfo(name)
        times = [t + dt.timedelta(minutes=m) for t in _transitions(zone, lo, hi) for m in (-61, -1, 0, 1, 61)]
        times += [lo + dt.timedelta(days=15 * k, hours=h) for k in range(int((hi - lo).days / 15)) for h in (0, 12)]
        text = json.dumps([t.strftime("%Y-%m-%d %H:%M:%S") for t in times])
        got = [r[0] for r in backend.query(
            f"SELECT CONVERT(varchar(19), CAST(CAST(CAST(j.value AS DATETIME2(0)) AS DATETIMEOFFSET) AT TIME ZONE '{windows}' AS DATETIME2(0)), 120) "
            f"FROM OPENJSON('{text}') j ORDER BY CAST(j.[key] AS INT)")]
        want = [t.astimezone(zone).strftime("%Y-%m-%d %H:%M:%S") for t in times]
        assert got == want, (name, windows, next((t, g, w) for t, g, w in zip(times, got, want) if g != w))


def test_the_period_cuts_a_zoned_column_by_the_instants_its_days_start_at(backend, zoned):
    """The period's cut on the bare column, against the instants Berlin's days start at (`ts >= TIMESTAMPTZ '2026-01-31
    23:00:00+00'`), which an index or a partition can use, rather than its wall clock against a date; the same rows
    (the review's rows near midnight, 1 February in Berlin and 31 January in UTC), on every database; in a request's
    zone the instants of its days. The start of a day is found by zoneinfo, across a change of the clocks too."""
    engine, _ = zoned
    q = {"measures": ["n", "ids"], "by": ["month"], "period": ["2026-02-01", "2026-03-31"], "as_of": AS_OF}
    sql = Engine(engine.model).compile(q).sql
    assert "ts >= CAST('2026-01-31 23:00:00+00' AS TIMESTAMPTZ)" in sql and "ts < CAST('2026-03-31 22:00:00+00' AS TIMESTAMPTZ)" in sql, sql
    assert "ts >= CAST('2026-02-01 05:00:00+00' AS TIMESTAMPTZ)" in Engine(engine.model).compile({**q, "timezone": "America/New_York"}).sql
    for name, literal in (("postgres", "CAST('2026-01-31 23:00:00+00' AS TIMESTAMPTZ)"), ("clickhouse", "toDateTime64('2026-01-31 23:00:00', 6, 'UTC')"),
                          ("trino", "CAST('2026-01-31 23:00:00 UTC' AS TIMESTAMP(6) WITH TIME ZONE)"), ("mssql", "CAST('2026-01-31 23:00:00 +00:00' AS DATETIMEOFFSET)"),
                          ("oracle", "TO_TIMESTAMP_TZ('2026-01-31 23:00:00 +00:00', 'YYYY-MM-DD HH24:MI:SS TZH:TZM')")):
        assert literal in Engine(engine.model, dialect=name).compile(q).sql, name
    got = _rows(backend, engine, q)
    assert got == [(dt.date(2026, 2, 1), 4, 17), *got[1:]] and len(got) == 2, got
    assert day_start("America/New_York", dt.date(2026, 3, 9)) == (dt.datetime(2026, 3, 9, 4, tzinfo=dt.UTC), True)       # the day after the spring change
    assert day_start("America/Sao_Paulo", dt.date(2018, 11, 4)) == (dt.datetime(2018, 11, 4, 3, tzinfo=dt.UTC), True)    # its midnight skipped: 01:00 at -2
    assert day_start("Asia/Beirut", dt.date(2023, 10, 29))[1]       # back at midnight to 23:00: the day before does not come again


def test_the_sql_of_a_fact_of_changes_and_of_ties_reads_the_local_time():
    """Three rows of one person at 23:30 on 1 February, 00:30 and 13:00 on 2 February in Berlin (22:30, 23:30 and 12:00 in UTC; 14:30, 15:30 and 04:00 in the
    session's Los Angeles), all booked on one `day`. The local day changes at 00:30 (in UTC with the third row, on 2 February at 13:00); of the rows before
    noon there is one, the second (none in UTC, the third by the session). The first of the day by its hour is the second row (the third in UTC)."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE people AS SELECT 1 AS person;
        CREATE TABLE log AS SELECT 1 AS person, DATE '2026-02-02' AS day, ts, v FROM (VALUES (TIMESTAMPTZ '2026-02-01 22:30:00+00', 'a'),
            (TIMESTAMPTZ '2026-02-01 23:30:00+00', 'b'), (TIMESTAMPTZ '2026-02-02 12:00:00+00', 'c')) t(ts, v)""")
    con.execute(f"SET GLOBAL TimeZone = '{SESSION}'")          # the engine asks on a cursor of its own
    raw = {"timezone": ZONE, "tables": {"log": {"zoned": ["ts"]}}, "entity": {"table": "people", "key": "person"},
           "facts": {"log": {"table": "log", "date": "ts", "entity": "person"}, "booked": {"table": "log", "date": "day", "entity": "person"},
                     "days": {"changes": {"of": "log", "key": "person", "value": {"on_day": "CAST(ts AS DATE)"}, "pick": "max"}},
                     "mornings": {"changes": {"of": "log", "key": "person", "value": "v", "where": "hour(ts) < 12", "pick": "max"}}},
           "dimensions": {"on_day": {"table": "days"}, "first_v": {"fact": "booked", "take": "first", "expr": "v", "ties": "hour(ts)"}, "v": {"table": "mornings"}},
           "measures": {"starts": {"fact": "days", "agg": "count", "read": "started"}, "morning": {"fact": "mornings", "agg": "count", "read": "started"},
                        "booked": {"fact": "booked", "agg": "count"}}}
    engine = Engine(build(raw), con=con)
    assert engine.run({"measures": ["starts"], "by": ["on_day"], "as_of": "2026-02-28", "period": ["2026-02-01", "2026-02-28"]}).rows == ((dt.date(2026, 2, 1), 1), (dt.date(2026, 2, 2), 1))
    assert engine.run({"measures": ["starts"], "by": ["hour_of_day"], "fill": False, "as_of": "2026-02-28", "period": ["2026-02-02", "2026-02-02"]}).rows == ((0, 1),), "at 00:30, not at 13:00"
    assert engine.run({"measures": ["morning"], "by": ["v"], "as_of": "2026-02-28", "period": ["2026-02-01", "2026-02-28"]}).rows == (("b", 1),)
    assert engine.run({"measures": ["booked"], "by": ["first_v"], "as_of": "2026-02-28"}).rows == (("b", 3),)


def test_an_install_on_windows_brings_the_time_zones():
    """Python has no zones of its own there: without the package a `timezone` is refused and DuckDB raises for a TIMESTAMPTZ. The tests' install has it by pandas."""
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert "tzdata; sys_platform == 'win32'" in project["dependencies"]
