"""A table's `zone`: columns of time that are each on a clock of their own (SEMANTICS section 15). Counted by hand first. The clocks of Los Angeles
and New York go forward on 8 March 2026 at 02:00 and back on 1 November at 02:00; Phoenix and Tokyo never turn theirs.

| flight | plane | from | leaves (there)  | in UTC      | to  | lands (there)   | in UTC      | minutes | by the two clocks | zones 3 h apart, always |
|--------|-------|------|-----------------|-------------|-----|-----------------|-------------|---------|-------------------|-------------------------|
| 1      | N1    | LAX  | 7 Mar 23:10     | 8 Mar 07:10 | JFK | 8 Mar 07:25     | 11:25       | 255     | 495               | 315                     |
| 2      | N1    | LAX  | 10 Mar 23:10    | 11 Mar 06:10| JFK | 11 Mar 07:25    | 11:25       | 315     | 495               | 315                     |
| 3      | N1    | JFK  | 11 Mar 12:00    | 16:00       | LAX | 11 Mar 15:05    | 22:05       | 365     | 185               | 365                     |
| 4      | N2    | LAX  | 31 Oct 23:10    | 1 Nov 06:10 | JFK | 1 Nov 07:25     | 12:25       | 375     | 495               | 315                     |
| 5      | N2    | JFK  | 8 Mar 01:30     | 06:30       | PHX | 8 Mar 04:50     | 11:50       | 320     | 200               | -                       |
| 6      | N9    | NRT  | 12 Mar 17:00    | 08:00       | LAX | 12 Mar 10:00    | 17:00       | 540     | -420              | -                       |
| 7      | N9    | LAX  | 12 Mar 12:00    | 19:00       | XXX | 12 Mar 14:00    | not known   | empty   | 120               | -                       |

The sales of 8 March, each shop's own day (Los Angeles: 08:00 UTC of the 8th to 07:00 of the 9th, 23 hours; Tokyo: 15:00 of the 7th to 15:00 of the 8th):
2 + 4 + 16 + 32 = 54. UTC's day says 227; Los Angeles 8 hours behind all year says 62."""
from __future__ import annotations

import copy
import datetime as dt
import os

import duckdb
import pytest
import yaml
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.dialect import DIALECTS
from maratus.osi import to_osi

ROWS = """
CREATE TABLE airports (code TEXT, tz TEXT);
INSERT INTO airports VALUES ('LAX', 'America/Los_Angeles'), ('JFK', 'America/New_York'), ('PHX', 'America/Phoenix'), ('NRT', 'Asia/Tokyo');
CREATE TABLE flights (flight INTEGER, plane TEXT, origin TEXT, dest TEXT, dep_at TIMESTAMP, arr_at TIMESTAMP, booked_at TIMESTAMPTZ);
INSERT INTO flights VALUES
  (1, 'N1', 'LAX', 'JFK', '2026-03-07 23:10', '2026-03-08 07:25', '2026-03-08 05:10:00+00'), (2, 'N1', 'LAX', 'JFK', '2026-03-10 23:10', '2026-03-11 07:25', '2026-03-11 05:10:00+00'),
  (3, 'N1', 'JFK', 'LAX', '2026-03-11 12:00', '2026-03-11 15:05', '2026-03-11 15:00:00+00'), (4, 'N2', 'LAX', 'JFK', '2026-10-31 23:10', '2026-11-01 07:25', '2026-11-01 05:10:00+00'),
  (5, 'N2', 'JFK', 'PHX', '2026-03-08 01:30', '2026-03-08 04:50', '2026-03-08 05:30:00+00'), (6, 'N9', 'NRT', 'LAX', '2026-03-12 17:00', '2026-03-12 10:00', '2026-03-12 07:00:00+00'),
  (7, 'N9', 'LAX', 'XXX', '2026-03-12 12:00', '2026-03-12 14:00', '2026-03-12 18:00:00+00');
CREATE TABLE shops (shop INTEGER, tz TEXT);
INSERT INTO shops VALUES (1, 'America/Los_Angeles'), (2, 'Asia/Tokyo'), (3, NULL);
CREATE TABLE sales (shop INTEGER, sold_at TIMESTAMPTZ, amount INTEGER);
INSERT INTO sales VALUES
  (1, '2026-03-08 06:00:00+00', 1), (1, '2026-03-08 09:30:00+00', 2), (1, '2026-03-09 06:59:00+00', 4), (1, '2026-03-09 07:30:00+00', 8),
  (2, '2026-03-07 15:00:00+00', 16), (2, '2026-03-08 14:59:00+00', 32), (2, '2026-03-08 15:00:00+00', 64), (3, '2026-03-08 09:30:00+00', 128), (1, NULL, 256);
CREATE TABLE players (pid INTEGER, tz TEXT, joined DATE);
INSERT INTO players VALUES (1, 'America/Los_Angeles', '2026-03-07'), (2, 'Asia/Tokyo', '2026-03-08'), (3, 'Asia/Tokyo', '2026-03-08'), (4, 'America/Los_Angeles', '2026-03-08');
CREATE TABLE plays (pid INTEGER, at_utc TIMESTAMPTZ, kind TEXT);
INSERT INTO plays VALUES
  (1, '2026-03-08 07:50:00+00', 'open'), (1, '2026-03-08 08:10:00+00', 'buy'), (1, '2026-03-08 09:50:00+00', 'open'), (1, '2026-03-08 10:10:00+00', 'buy'), (1, '2026-03-09 06:30:00+00', 'open'),
  (2, '2026-03-07 15:30:00+00', 'open'), (2, '2026-03-07 17:30:00+00', 'buy'), (2, '2026-03-08 14:50:00+00', 'open'), (3, '2026-03-08 14:30:00+00', 'open'), (3, '2026-03-08 14:40:00+00', 'buy'), (3, NULL, 'open'),
  (4, '2026-03-09 06:20:00+00', 'open');
"""
RAW = yaml.safe_load("""
name: places
timezone: Europe/Berlin
tables:
  airports: {key: code}
  dest_airport: {table: airports, key: code}
  flights: {zoned: [booked_at], zone: {dep_at: "{origin_zone}", arr_at: "{dest_zone}"}}
  shops: {key: shop}
  sales: {zoned: [sold_at], zone: {sold_at: "{shop_zone}"}}
  plays: {zoned: [at_utc], zone: {at_utc: "{player_zone}"}}
entity: {table: players, key: pid, anchor: joined}
facts:
  flights: {date: dep_at, dates: {landed: arr_at, booked: booked_at}, joins: {airports: origin, dest_airport: dest}, previous_per: plane, previous: {before: flight}}
  sales: {date: sold_at, joins: {shops: shop}}
  plays: {date: at_utc, entity: pid, sessions: {visit: 30 minutes, day_visit: {pause: 30 minutes, cut: day}}}
dimensions:
  origin_zone: {table: airports, expr: tz}
  dest_zone: {table: dest_airport, expr: tz}
  shop_zone: {table: shops, expr: tz}
  player_zone: {table: players, expr: tz}
  flight: {table: flights}
  lands: {table: flights, expr: "strftime(arr_at, '%H:%M')"}
  before: {table: flights}
  shop: {table: sales}
measures:
  departures: {fact: flights, agg: count}
  landings: {fact: flights, agg: count, date: landed}
  bookings: {fact: flights, agg: count, date: booked}
  minutes: {fact: flights, agg: sum, expr: "date_diff('minute', dep_at, arr_at)"}
  minutes_of_seconds: {fact: flights, agg: sum, expr: "epoch(arr_at - dep_at) / 60"}
  ahead: {fact: flights, agg: sum, expr: "date_diff('minute', booked_at, dep_at)"}
  days_apart: {fact: flights, agg: sum, expr: "date_diff('day', dep_at, arr_at)"}
  back_in_time: {fact: flights, agg: count, where: "arr_at < dep_at"}
  quick: {fact: flights, agg: count, where: "arr_at BETWEEN dep_at AND dep_at + INTERVAL 5 HOUR"}
  long_haul: {fact: flights, agg: count, where: "arr_at - INTERVAL 6 HOUR >= dep_at"}
  late_bookings: {fact: flights, agg: count, where: "hour(timezone({origin_zone}, booked_at)) >= 21"}
  late_bookings_too: {fact: flights, agg: count, where: "hour(booked_at AT TIME ZONE {origin_zone}) >= 21"}
  amount: {fact: sales, agg: sum, expr: amount}
  plays: {fact: plays, agg: count}
  visits: {fact: plays, agg: count_distinct, expr: visit}
  day_visits: {fact: plays, agg: count_distinct, expr: day_visit}
  first_hours: {fact: plays, agg: count, life: true}
funnels:
  buying: {fact: plays, within: 30 minutes, steps: {opened: "kind = 'open'", bought: "kind = 'buy'"}}
""")
AS_OF = {"as_of": "2026-12-31"}
DAY = lambda d, m=3: dt.date(2026, m, d)


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("SET TimeZone = 'Asia/Kolkata'")        # neither the model's zone, nor a row's, nor UTC
    c.execute(ROWS)
    yield c
    c.close()


@pytest.fixture(scope="module")
def model():
    return build(copy.deepcopy(RAW))


@pytest.fixture(scope="module")
def ask(con, model):
    """The engine's rows, equal to those of the reference (which reads the zones by Python's own database)."""
    ref = with_roles(model)
    data = Data(ref, con)

    def rows(req: dict) -> list[tuple]:
        got = con.execute(Engine(model).sql(req)).fetchall()
        key = lambda r: tuple((v is None, str(v)) for v in r)
        assert sorted(map(tuple, got), key=key) == sorted(map(tuple, Evaluator(ref, con, data).answer(req)), key=key)
        return got
    return rows


@pytest.fixture(scope="module")
def ask_of(con):
    """`ask` of another model over the same tables."""
    def rows(raw: dict, req: dict) -> list[tuple]:
        model = build(raw)
        got, ref = con.execute(Engine(model).sql(req)).fetchall(), with_roles(model)
        key = lambda r: tuple((v is None, str(v)) for v in r)
        assert sorted(map(tuple, got), key=key) == sorted(map(tuple, Evaluator(ref, con, Data(ref, con)).answer(req)), key=key)
        return got
    return rows


def test_the_minutes_between_two_places_counted_by_hand(ask):
    got = ask({"measures": ["minutes"], "by": ["flight"], **AS_OF})
    assert dict(got) == {1: 255, 2: 315, 3: 365, 4: 375, 5: 320, 6: 540, 7: None}
    assert ask({"measures": ["minutes_of_seconds", "days_apart"], **AS_OF}) == [(255 + 315 + 365 + 375 + 320 + 540, 3)]      # days are those of the clocks


def test_which_of_two_places_moments_is_earlier(ask):
    assert ask({"measures": ["back_in_time", "quick", "long_haul"], **AS_OF}) == [(0, 1, 3)]        # quick: 255; six hours and more: 365, 375, 540


def test_a_moment_of_the_models_zone_beside_one_of_the_rows(ask):
    got = ask({"measures": ["ahead"], "by": ["flight"], **AS_OF})
    assert dict(got) == {1: 120, 2: 60, 3: 60, 4: 60, 5: 60, 6: 60, 7: 60}


def test_each_date_is_a_day_and_an_hour_of_its_own_place(ask):
    got = ask({"measures": ["departures", "landings", "bookings"], "by": ["day"], "period": ["2026-03-07", "2026-03-12"], **AS_OF})
    assert got == [(DAY(7), 1, 0, 0), (DAY(8), 1, 2, 2), (DAY(9), 0, 0, 0), (DAY(10), 1, 0, 0), (DAY(11), 1, 2, 2), (DAY(12), 2, 2, 2)]
    hours = {h: (n, m) for h, n, m in ask({"measures": ["departures", "landings"], "by": ["hour_of_day"], **AS_OF}) if n or m}
    assert hours == {23: (3, 0), 12: (2, 0), 1: (1, 0), 17: (1, 0), 7: (0, 3), 15: (0, 1), 4: (0, 1), 10: (0, 1), 14: (0, 1)}
    assert dict(ask({"measures": ["departures"], "by": ["lands"], "filters": {"flight": [1, 3]}, **AS_OF})) == {"07:25": 1, "15:05": 1}


def test_today_in_each_shops_own_day(ask):
    today = {"period": ["2026-03-08", "2026-03-08"], "as_of": "2026-03-08"}
    assert ask({"measures": ["amount"], **today}) == [(54,)]
    assert sorted(ask({"measures": ["amount"], "by": ["shop"], **today})) == [(1, 6), (2, 48)]
    assert ask({"measures": ["amount"], "as_of": "2026-03-08"}) == [(55 + 128 + 256,)]         # as_of cuts each shop at its own midnight; two rows are on no day
    assert ask({"measures": ["amount"], "timezone": "America/New_York", **today}) == [(54,)]     # a request's zone moves no clock of a row


def test_the_rows_before_a_row_are_those_of_the_moments_before(ask):
    got = dict(ask({"measures": ["departures"], "by": ["before"], "filters": {"flight": [7]}, **AS_OF}))
    assert got == {6: 1}                    # 17:00 in Tokyo is eleven hours before 12:00 in Los Angeles, on the clocks after it


def test_sessions_funnels_and_hours_of_life_count_the_time_that_passed(ask):
    by = {"by": ["day"], "period": ["2026-03-07", "2026-03-09"], **AS_OF}
    assert ask({"measures": ["plays", "visits", "day_visits"], **by}) == [(DAY(7), 1, 1, 1), (DAY(8), 10, 8, 8), (DAY(9), 0, 0, 0)]
    assert ask({"measures": ["visits", "day_visits"], **AS_OF}) == [(8, 9)]
    assert ask({"measures": ["buying.opened", "buying.bought"], **AS_OF}) == [(4, 2)]
    # as of 8 March: player 3 starts at 23:30 in Tokyo and player 4 at 23:20 in Los Angeles, both over by the midnight there; as of the 7th player 1, at 23:50, is not
    assert ask({"measures": ["buying.opened", "buying.bought"], "as_of": "2026-03-08"}) == [(4, 2)]
    assert ask({"measures": ["buying.opened", "buying.bought"], "as_of": "2026-03-07"}) == [(0, 0)]
    for hours in ("0, 24", "0, 33", "-24, 24"):
        ask({"measures": [f"first_hours@life({hours}, hour)"], **AS_OF})



def test_an_instant_is_read_in_the_zone_the_text_names(con, model):
    """Booked at 21:10 in Los Angeles, 22:10, 11:00 in New York, 22:10, 00:30, 16:00 in Tokyo, 11:00: three late ones. The model's zone, Berlin, is not read first."""
    assert con.execute(Engine(model).sql({"measures": ["late_bookings", "late_bookings_too"], **AS_OF})).fetchall() == [(3, 3)]


REFUSED = [
    ({"dep_at": "America/New_York"}, "in quotes"),
    ({"dep_at": "{nowhere}"}, "unknown dimension"),
    ({"dep_at": "airports.tz"}, "its own table"),
    ({"dep_at": "{shop_zone}"}, "does not reach"),
    ({"dep_at": 3}, "got 3"),
    (["dep_at"], "a mapping"),
]


@pytest.mark.parametrize(("zone", "says"), REFUSED)
def test_a_zone_that_cannot_be_read_is_refused(zone, says):
    raw = copy.deepcopy(RAW)
    raw["tables"]["flights"]["zone"] = zone
    with pytest.raises(ModelError, match=says):
        build(raw)


def test_what_is_not_built_is_refused():
    raw = copy.deepcopy(RAW)
    raw["facts"]["flying"] = {"table": "flights", "from": "dep_at", "to": "arr_at", "joins": {"airports": "origin", "dest_airport": "dest"}}
    with pytest.raises(ModelError, match="a clock of its own"):
        build(raw)
    raw = copy.deepcopy(RAW)
    raw["tables"]["players"] = {"zone": {"joined": "tz"}}
    with pytest.raises(ModelError, match="a life that starts in a zone of its own"):
        build(raw)
    raw = copy.deepcopy(RAW)
    raw["tables"]["dest_airport"]["zone"] = {"x": "tz"}
    with pytest.raises(ModelError, match="role of airports"):
        build(raw)


def test_a_zone_on_the_row_itself_or_one_for_every_row(con):
    con.execute("CREATE OR REPLACE TABLE pings AS SELECT TIMESTAMPTZ '2026-03-09 07:30:00+00' AS at_utc, 'America/Los_Angeles' AS tz UNION ALL SELECT TIMESTAMPTZ '2026-03-08 15:00:00+00', 'Asia/Tokyo'")
    for zone, days in (("tz", {DAY(9): 2}), ("'Asia/Tokyo'", {DAY(9): 2}), ("'America/Los_Angeles'", {DAY(9): 1, DAY(8): 1}), ("coalesce(nullif(tz, 'Asia/Tokyo'), 'UTC')", {DAY(9): 1, DAY(8): 1})):
        raw = {"name": "p", "tables": {"pings": {"zoned": ["at_utc"], "zone": {"at_utc": zone}}}, "facts": {"pings": {"date": "at_utc"}}, "measures": {"n": {"fact": "pings", "agg": "count"}}}
        got = con.execute(Engine(build(raw)).sql({"measures": ["n"], "by": ["day"], **AS_OF})).fetchall()
        assert dict(got) == days, zone


def test_the_checks_of_the_data_read_such_a_table(con, model):
    engine = Engine(model, con=con)
    assert engine.check().problems == ()
    notes = {n.code for n in engine.run({"measures": ["amount"], "period": ["2026-03-08", "2026-03-08"], **AS_OF}).notes}
    assert "ROWS_WITHOUT_DATE" in notes and "COLUMN_TYPE" not in notes


SAYS = {"duckdb": "TIMEZONE(__O.ZONE__SOLD_AT", "postgres": "TIMEZONE(__O.ZONE__SOLD_AT", "pg_duckdb": "TIMEZONE(__O.ZONE__SOLD_AT", "clickhouse": "TOSTRING(__O.SOLD_AT, COALESCE(__O.ZONE__SOLD_AT, 'UTC'))",
        "trino": "AT_TIMEZONE(CAST(__O.SOLD_AT AS TIMESTAMP(6) WITH TIME ZONE), __O.ZONE__SOLD_AT)", "oracle": 'AT TIME ZONE "__O".ZONE__SOLD_AT', "mssql": "'AMERICA/LOS_ANGELES'"}


def test_each_database_is_asked_by_the_zone_of_the_row(model):
    for name in DIALECTS:
        engine = Engine(model, dialect=name)
        assert SAYS[name] in engine.sql({"measures": ["amount"], "by": ["hour_of_day"], **AS_OF}).upper()
        both = engine.sql({"measures": ["minutes", "back_in_time"], "by": ["day"], **AS_OF}).upper()
        assert "UTC__DEP_AT" in both and "TOTIMEZONE(__O.ZONE" not in both
        if name == "mssql":
            assert "ELSE __O.ZONE__DEP_AT END" in both                 # a zone Windows has none for is refused by the server, by its name
        if name == "oracle":
            assert "DATEDIFF" not in both


def test_a_date_of_two_clocks_says_that_it_is_one(con):
    raw = copy.deepcopy(RAW)
    raw["facts"]["moved"] = {"table": "flights", "date": "coalesce(dep_at, arr_at)", "joins": {"airports": "origin", "dest_airport": "dest"}}
    raw["measures"]["moves"] = {"fact": "moved", "agg": "count"}
    engine = Engine(build(raw), con=con)
    said = lambda name: [str(n) for n in engine.run({"measures": [name], **AS_OF}).notes if n.code == "BY_CLOCKS"]
    assert said("moves")[0].startswith("fact moved: its rows are at `coalesce(dep_at, arr_at)`") and not said("departures")


def test_the_answer_says_whose_days_they_are(model):
    today = dt.datetime.now(dt.UTC).date()
    said = lambda req: [str(n) for n in Engine(model).compile({"measures": ["amount"], **req}).notes if n.code == "ROW_CLOCKS"]
    assert not said({"as_of": "2026-03-08"})
    assert "does not move them" in said({"as_of": "2026-03-08", "timezone": "Asia/Tokyo"})[0]
    assert "is not over in every zone" in said({"as_of": str(today)})[0]


ZONES = ["America/Los_Angeles", "America/New_York", "Asia/Tokyo", "Europe/Berlin", "Australia/Lord_Howe", None]
AROUND = [dt.datetime(2026, 3, 8, 6), dt.datetime(2026, 3, 29, 0), dt.datetime(2026, 4, 4, 13), dt.datetime(2026, 10, 24, 22), dt.datetime(2026, 11, 1, 5)]     # near the changes of those zones, in UTC


@st.composite
def _drawn(draw):
    players = draw(st.lists(st.sampled_from(ZONES), min_size=1, max_size=4))
    rows = draw(st.lists(st.tuples(st.integers(1, len(players)), st.sampled_from(AROUND), st.integers(-9 * 60, 18 * 60), st.sampled_from(["open", "buy"])), max_size=12))
    day = draw(st.sampled_from(AROUND)).date() + dt.timedelta(days=draw(st.integers(-1, 1)))
    by = draw(st.lists(st.sampled_from(["day", "hour_of_day", "week", "life_day"]), unique=True, max_size=2))
    measures = draw(st.lists(st.sampled_from(["plays", "visits", "day_visits", "buying.opened", "buying.bought", "first_hours@life(0, 30, hour)", "plays@shift(-1, day)"]), min_size=1, max_size=3, unique=True))
    if "hour_of_day" in by or "life_day" in by:
        measures = [m for m in measures if not m.startswith(("buying", "first_hours"))] or ["plays"]
    req = {"measures": measures, "by": by, "as_of": str(day)}
    if draw(st.booleans()):
        req["period"] = [str(day - dt.timedelta(days=draw(st.integers(0, 3)))), str(day)]
    if draw(st.booleans()):
        req["timezone"] = draw(st.sampled_from([z for z in ZONES if z]))
    return players, [(p, at + dt.timedelta(minutes=m), kind) for p, at, m, kind in rows], req


@given(_drawn())
@settings(deadline=None, max_examples=int(os.environ.get("DIFFTEST_ROW_ZONES", "60")), suppress_health_check=[HealthCheck.too_slow])
def test_rows_drawn_near_the_changes_of_the_clocks_agree_with_the_reference(model, drawn):
    players, rows, req = drawn
    with duckdb.connect() as c:
        c.execute("SET TimeZone = 'Asia/Kolkata'")
        c.execute(ROWS + "DELETE FROM players; DELETE FROM plays;")
        c.executemany("INSERT INTO players VALUES (?, ?, ?)", [(n, z, dt.date(2026, 3, 8)) for n, z in enumerate(players, start=1)])
        for p, at, kind in rows:
            c.execute(f"INSERT INTO plays VALUES ({p}, TIMESTAMPTZ '{at}+00', '{kind}')")
        got = c.execute(Engine(model).sql(req)).fetchall()
        ref = with_roles(model)
        want = Evaluator(ref, c, Data(ref, c)).answer(req)
    key = lambda r: tuple((v is None, str(v)) for v in r)
    assert sorted(map(tuple, got), key=key) == sorted(map(tuple, want), key=key), (rows, players)


def test_a_map_renames_the_columns_on_their_own_clocks(tmp_path):
    (tmp_path / "base.yaml").write_text(yaml.safe_dump(RAW, sort_keys=False), encoding="utf-8")
    model = build({"extends": str(tmp_path / "base.yaml"), "map": {"flights": "legs", "flights.dep_at": "off_block", "shops.tz": "zone_name"}})
    assert [(z.column, z.zone) for z in model.zones_in("legs")] == [("off_block", "(airports.tz)"), ("arr_at", "(dest_airport.tz)")]
    assert "utc__off_block" in Engine(model).sql({"measures": ["minutes"], **AS_OF})


def test_an_export_keeps_what_reads_such_a_clock_to_itself(tmp_path):
    (tmp_path / "model.yaml").write_text(yaml.safe_dump(RAW), encoding="utf-8")
    out = to_osi(tmp_path / "model.yaml")
    assert any(n.startswith("measure minutes: reads a column of time on a clock of its own") for n in out.notes)
    assert "utc__" not in str(out)


@pytest.mark.parametrize("zone", [None, {"done": "'Europe/Berlin'"}, {"began": "'UTC'", "done": "'UTC'"}])
def test_the_minutes_between_two_instants_of_one_zone(con, zone):
    """01:30 to 03:20 in Berlin the night the clocks go forward (50 minutes), 02:30 to 02:30 the night they go back (60), and 20 minutes in May, whether
    a `zone` is written or the columns are of `zoned` alone."""
    con.execute("CREATE OR REPLACE TABLE jobs AS SELECT * FROM (VALUES (1, TIMESTAMPTZ '2026-03-29 00:30:00+00', TIMESTAMPTZ '2026-03-29 01:20:00+00'), "
                "(2, TIMESTAMPTZ '2026-10-25 00:30:00+00', TIMESTAMPTZ '2026-10-25 01:30:00+00'), (3, TIMESTAMPTZ '2026-05-05 10:00:00+00', TIMESTAMPTZ '2026-05-05 10:20:00+00')) t(job, began, done)")
    raw = {"name": "jobs", "timezone": "Europe/Berlin", "tables": {"jobs": {"zoned": ["began", "done"], **({"zone": zone} if zone else {})}}, "facts": {"jobs": {"date": "began"}},
           "dimensions": {"job": {"table": "jobs"}}, "measures": {"minutes": {"fact": "jobs", "agg": "sum", "expr": "date_diff('minute', began, done)"},
                                                                  "of_seconds": {"fact": "jobs", "agg": "sum", "expr": "epoch(done - began) / 60"}}}
    got = con.execute(Engine(build(raw)).sql({"measures": ["minutes", "of_seconds"], "by": ["job"], **AS_OF})).fetchall()
    assert got == [(1, 50, 50), (2, 60, 60), (3, 20, 20)]


def test_the_turnaround_of_a_plane_and_the_nearest_row_that_fits(ask_of):
    """Plane N1 lands in New York on 8 March at 11:25 UTC and leaves Los Angeles on the 11th at 06:10: 66 h 45 min; lands at 11:25 and leaves at 16:00: 4 h 35 min, or 76 h 35 min after
    the landing before that one (`where`). N2 lands on 8 March at 11:50 and leaves on 1 November at 06:10; N9 lands at 17:00 and leaves at 19:00."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["flights"] |= {"previous": {"landed_before": "arr_at", "landed_long_ago": {"expr": "arr_at", "where": "flight <> 2"}, "from_zone": {"expr": "arr_at", "where": "{dest_zone} IS NOT NULL"}},
                                "next": {"leaves_next": "dep_at"},
                                "pairs": {"leaves_soonest": {"agg": "min", "expr": "dep_at", "where": "plane = this.plane AND flight <> this.flight AND dep_at > this.arr_at"},
                                          "soon_after": {"agg": "count", "where": "plane = this.plane AND flight <> this.flight AND date_diff('minute', this.arr_at, dep_at) BETWEEN 0 AND 300"}}, "row_number": {"nth": {"per": "plane", "where": "flight <> 2"}}}
    del raw["dimensions"]["before"]
    minutes = lambda a, b: {"fact": "flights", "agg": "sum", "expr": f"date_diff('minute', {a}, {b})"}
    raw["measures"] = {"turn": minutes("landed_before", "dep_at"), "since": minutes("landed_long_ago", "dep_at"), "until": minutes("arr_at", "leaves_next"), "soonest": minutes("arr_at", "leaves_soonest"), "pairs": {"fact": "flights", "agg": "sum", "expr": "soon_after"},
                       "soon": {"fact": "flights", "agg": "count", "where": "dep_at < landed_before + INTERVAL 5 HOUR"}, "firsts": {"fact": "flights", "agg": "count", "where": "nth = 1"}}
    got = ask_of(raw, {"measures": ["turn", "since", "until"], "by": ["flight"], **AS_OF})
    assert {r[0]: r[1:] for r in got} == {1: (None, None, 4005), 2: (4005, 4005, 275), 3: (275, 4595, None), 4: (342380, 342380, None), 5: (None, None, 342380), 6: (None, None, 120), 7: (120, 120, None)}
    assert dict(ask_of(raw, {"measures": ["soonest"], "by": ["flight"], **AS_OF})) == {1: 4005, 2: 275, 3: None, 4: None, 5: 342380, 6: 120, 7: None}       # by a pair of rows
    assert ask_of(raw, {"measures": ["pairs"], **AS_OF}) == [(2,)]                             # flights 2 and 3, 6 and 7
    assert ask_of(raw, {"measures": ["soon", "firsts"], **AS_OF}) == [(2, 3)]


def test_episodes_of_rows_that_hold_between_two_zones_are_refused():
    raw = copy.deepcopy(RAW)
    raw["facts"]["in_the_air"] = {"table": "flights", "from": "dep_at", "to": "arr_at", "sessions": {"trip": {"pause": "3 hours", "per": "plane"}}}
    with pytest.raises(ModelError, match=r"fact in_the_air: .* is on a clock of its own"):
        build(raw)
