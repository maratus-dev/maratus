"""The time the rows of a fact of intervals hold (`read: duration`, SEMANTICS section 10): cut to the days of each answer
row, a single time where rows of one key overlap (`merge_overlaps`), the longest stretch.

The hand example, the stops of two turbines, asked for 14 to 16 March 2022, as of the 16th (hours inside those days):

    1  K6  pitch    13 Mar 22:00 - 14 Mar 02:00     2      from the midnight that starts the period
    2  K6  pitch    14 Mar 10:00 - 12:00            2
    3  K6  battery  14 Mar 11:30 - 11:45            0.25   inside stop 2
    4  K6  grid     14 Mar 12:00 - 13:00            1      starts as stop 2 ends: one stretch of 3 hours with it
    5  K1  pitch    14 Mar 11:00 - 12:00            1      while K6 stands too: another turbine's hour
    6  K1  grid     15 Mar 20:00 - still open       28     4 on the 15th, 24 on the 16th
    7  K1  pitch    14 Mar 09:00 - 08:00            0      ends before it starts: holds at no time
    8  --  grid     14 Mar 00:00 - 01:00            1      of no turbine: in no union

K6: 5.25 hours added up (7.25 with stop 1 whole), 5 covered, the longest row 2 hours, the longest stretch 3. K1: 29, 29, 28,
28. All: 35.25 added up, 34 covered (33 if the two turbines' hours were one union, 35 with the row of no turbine)."""
from __future__ import annotations

import copy

import duckdb
import pytest
import yaml
from conftest import MODEL
from reference import Evaluator

from maratus import Engine, ModelError, QueryError, build

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql")
RAW = yaml.safe_load("""
tables: {turbines: {key: turbine}}
entity: {table: turbines, key: turbine, anchor: built}
facts: {stops: {table: stops, from: began, to: ended, entity: turbine}}
dimensions: {turbine: {table: stops}, cause: {table: stops}, site: {table: turbines}}
measures:
  stop_hours: {fact: stops, agg: sum, read: duration, unit: hours}
  longest_stop: {fact: stops, agg: max, read: duration, unit: hours}
  down_hours: {fact: stops, agg: sum, read: duration, unit: hours, merge_overlaps: turbine}
  down_minutes: {fact: stops, agg: sum, read: duration, unit: minutes, merge_overlaps: entity}
  longest_down: {fact: stops, agg: max, read: duration, unit: hours, merge_overlaps: turbine}
  site_hours: {fact: stops, agg: sum, read: duration, unit: hours, merge_overlaps: site}
  down_each: {agg: avg, of: down_hours, per: entity}
  stops_held: {fact: stops, agg: count, read: touching}
""")
ALL = ["stop_hours", "longest_stop", "down_hours", "down_minutes", "longest_down"]
ASKED = {"period": ["2022-03-14", "2022-03-16"], "as_of": "2022-03-16"}


@pytest.fixture(scope="module")
def stops():
    con = duckdb.connect()
    con.execute("""CREATE TABLE turbines AS SELECT * FROM (VALUES ('K1', DATE '2022-01-01', 'north'), ('K6', DATE '2022-03-14', 'north')) t(turbine, built, site)""")
    con.execute("""CREATE TABLE stops AS SELECT stop_id, turbine, cause, CAST(f AS TIMESTAMP) AS began, CAST(e AS TIMESTAMP) AS ended FROM (VALUES
        (1, 'K6', 'pitch',   '2022-03-13 22:00', '2022-03-14 02:00'),
        (2, 'K6', 'pitch',   '2022-03-14 10:00', '2022-03-14 12:00'),
        (3, 'K6', 'battery', '2022-03-14 11:30', '2022-03-14 11:45'),
        (4, 'K6', 'grid',    '2022-03-14 12:00', '2022-03-14 13:00'),
        (5, 'K1', 'pitch',   '2022-03-14 11:00', '2022-03-14 12:00'),
        (6, 'K1', 'grid',    '2022-03-15 20:00', NULL),
        (7, 'K1', 'pitch',   '2022-03-14 09:00', '2022-03-14 08:00'),
        (8, NULL, 'grid',    '2022-03-14 00:00', '2022-03-14 01:00')) t(stop_id, turbine, cause, f, e)""")
    return con


def _rows(con, request: dict, raw: dict = RAW) -> list[tuple]:
    return [tuple(str(v) if hasattr(v, "year") else v for v in r) for r in Engine(build(raw), con=con).run({**ASKED, **request}).rows]


def test_the_hand_example_by_turbine(stops):
    assert _rows(stops, {"measures": ALL, "by": ["turbine"], "totals": True}) == [
        ("K1", 29, 28, 29, 1740, 28, False), ("K6", 5.25, 2, 5, 300, 3, False), (None, 1, 1, 0, 0, None, False), (None, 35.25, 28, 34, 2040, 28, True)]


def test_the_hand_example_by_day_and_by_cause(stops):
    """By day the time of the days adds up to the whole; by cause the union is taken in each: stop 4 and stop 2 are apart."""
    assert _rows(stops, {"measures": ALL, "by": ["day"]}) == [
        ("2022-03-14", 7.25, 2, 6, 360, 3), ("2022-03-15", 4, 4, 4, 240, 4), ("2022-03-16", 24, 24, 24, 1440, 24)]
    assert _rows(stops, {"measures": ["stop_hours", "down_hours", "longest_down"], "by": ["cause"]}) == [
        ("battery", 0.25, 0.25, 0.25), ("grid", 30, 29, 28), ("pitch", 5, 5, 2)]
    assert _rows(stops, {"measures": ["site_hours", "down_each"]}) == [(33, 17)]       # two turbines of one site at once: one time


@pytest.mark.parametrize("request_", [
    {"measures": ["stop_hours@shift(-1, day)", "down_hours@shift(-1, day)", "longest_down"], "by": ["day"]},
    {"measures": ["stop_hours@last(2, day)", "stop_hours@to_date"], "by": ["day"]},
    {"measures": [*ALL, "down_each", "site_hours"], "by": ["cohort_month"]},
    {"measures": ALL, "by": ["stage_week", "cause"]},
    {"measures": ["stop_hours@DAY1", "down_hours@DAY0+", "longest_down@DAY0+"], "by": ["turbine"]},
    {"measures": ["down_hours@total", "f"], "by": ["cause"], "formulas": {"f": "down_hours / stop_hours"}, "filters": {"site": ["north"]}},
    {"measures": ALL, "by": ["turbine"], "sample": 1.0},
], ids=lambda r: r["measures"][0])
def test_in_context_as_the_reference(stops, request_):
    asked = {**ASKED, **request_}
    want = Evaluator(build(RAW), stops).answer(asked)
    got = Engine(build(RAW), con=stops).run(asked).rows
    assert len(got) == len(want) > 0
    for g, w in zip(got, want, strict=True):
        assert tuple(g[:len(w)]) == pytest.approx(tuple(w), abs=1e-9)


def test_the_shop_by_minutes_counted_one_by_one(con, backend):
    """Every minute a customer has an open ticket (cut by the cap of three days), told one by one: the drawn tests read the same."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["facts"]["tickets"]["latest_end"] = "CAST(opened_at AS DATE) + 3"
    raw["measures"] |= {"held": {"fact": "tickets", "agg": "sum", "read": "duration", "unit": "minutes"},
                        "covered": {"fact": "tickets", "agg": "sum", "read": "duration", "unit": "minutes", "merge_overlaps": "entity"}}
    got = backend.query(Engine(build(raw), dialect=backend.name).compile({"measures": ["held", "covered"], "by": ["month"], "as_of": "2026-03-20"}).sql)
    want = con.execute("""SELECT date_trunc('month', m)::DATE, count(*), count(DISTINCT (customer_id, m)) FROM (
        SELECT customer_id, unnest(generate_series(opened_at, least(coalesce(closed_at, TIMESTAMP '9999-01-01'), CAST(opened_at AS DATE) + INTERVAL 4 DAY,
            TIMESTAMP '2026-03-21') - INTERVAL 1 MINUTE, INTERVAL 1 MINUTE)) AS m FROM tickets) GROUP BY 1 ORDER BY 1""").fetchall()
    assert [(g[1], g[2]) for g in got] == [(w[1], w[2]) for w in want] and len(got) == 3
    assert any(w[1] != w[2] for w in want)          # some tickets of one customer are open at once


def test_a_longest_time_does_not_depend_on_the_measure_beside_it(con):
    """A measure filtered by the plan in force cuts the tickets' rows where the plan changes: the longest ticket asked beside it is whole."""
    raw = yaml.safe_load(MODEL.read_text(encoding="utf-8"))
    raw["modifiers"]["on_pro"] = {"filters": {"plan_then": ["pro"]}}
    raw["measures"] |= {n: {"fact": "tickets", "agg": a, "read": "duration", "unit": "minutes"} for n, a in (("held", "sum"), ("longest", "max"))}
    engine = Engine(build(raw), con=con)
    asked = {"by": ["country"], "as_of": "2026-04-30"}
    alone = {r[0]: r[1] for r in engine.run({**asked, "measures": ["longest"]}).rows}
    assert {r[0]: r[1] for r in engine.run({**asked, "measures": ["longest", "held@on_pro"]}).rows} == alone
    whole = con.execute("""SELECT country, max(date_diff('minute', opened_at, least(coalesce(closed_at, TIMESTAMP '9999-01-01'), TIMESTAMP '2026-05-01')))
                           FROM tickets JOIN customers USING (customer_id) WHERE closed_at IS NULL OR closed_at > opened_at GROUP BY 1""").fetchall()
    assert alone == dict(whole)


def test_elapsed_time_when_the_clocks_change():
    """Berlin, clocks forward on 29 March 2026, back on 25 October: a stop over the whole day is 23 and 25 hours, 01:30 to 03:30 by the
    clock on the wall one hour. The states of a machine (`until_next`): the end is the next row's instant."""
    con = duckdb.connect()
    con.execute("SET TimeZone = 'UTC'")
    con.execute("""CREATE TABLE log AS SELECT m, s, CAST(f AS TIMESTAMPTZ) AS f, CAST(e AS TIMESTAMPTZ) AS e FROM (VALUES
        ('a', 'off', '2026-03-28 23:00:00+00', '2026-03-29 22:00:00+00'), ('b', 'off', '2026-03-29 00:30:00+00', '2026-03-29 01:30:00+00'),
        ('a', 'on',  '2026-10-24 22:00:00+00', '2026-10-25 23:00:00+00'), ('b', 'on',  '2026-10-25 00:15:00+00', '2026-10-25 01:45:00+00'),
        ('b', 'off', '2026-10-25 01:45:00+00', '2026-10-25 02:00:00+00')) t(m, s, f, e)""")
    raw = {"timezone": "Europe/Berlin", "tables": {"log": {"zoned": ["f", "e"]}},
           "facts": {"spans": {"table": "log", "from": "f", "to": "e"}, "states": {"table": "log", "from": "f", "until_next": "m"}}, "dimensions": {"m": {"table": "log"}, "s": {"table": "log"}},
           "measures": {"hours": {"fact": "spans", "agg": "sum", "read": "duration", "unit": "hours"},
                        "on_hours": {"fact": "states", "agg": "sum", "read": "duration", "unit": "hours", "where": "s = 'on'", "merge_overlaps": "m"}}}
    engine = Engine(build(raw), con=con)
    march = engine.run({"measures": ["hours"], "by": ["m"], "period": ["2026-03-29", "2026-03-29"], "as_of": "2026-12-01"}).rows
    october = engine.run({"measures": ["hours", "on_hours"], "by": ["m"], "period": ["2026-10-25", "2026-10-25"], "as_of": "2026-12-01"}).rows
    assert [tuple(r) for r in march] == [("a", 23), ("b", 1)]
    assert [tuple(r) for r in october] == [("a", 25, 25), ("b", 1.75, 1.5)]


def test_what_the_answer_says(stops):
    """Rows without a key of the union are told of, once each however many days they hold; the overlap is no warning where it is counted once."""
    engine = Engine(build(RAW), con=stops)
    notes = {n.code: n for n in engine.run({**ASKED, "measures": ["down_hours"], "by": ["day"]}).notes}
    assert "1 row of stops" in notes["PER_EMPTY_LEFT_OUT"] and "INTERVALS_OVERLAP" not in notes
    assert "INTERVALS_OVERLAP" in {n.code for n in engine.run({**ASKED, "measures": ["stop_hours"]}).notes}
    assert "RUNNING_NOT_ADDITIVE" not in {n.code for n in engine.run({**ASKED, "measures": ["f"], "by": ["day"], "formulas": {"f": "running(down_hours)"}}).notes}
    behind = engine.rows({**ASKED, "measures": ["stop_hours"], "by": ["turbine"]}, {"turbine": "K6"}).rows
    assert sorted(r[-1] for r in behind) == [0.25, 1, 2, 2]
    with pytest.raises(QueryError, match="single time"):
        engine.rows({**ASKED, "measures": ["down_hours"], "by": ["turbine"]}, {"turbine": "K6"})
    with pytest.raises(QueryError, match="is not that of its days"):
        engine.compile({**ASKED, "measures": ["longest_down@last(2, day)"], "by": ["day"]})


def test_compiles_on_the_seven_dialects():
    model = build(RAW)
    for d in DIALECTS:
        sql = Engine(model, dialect=d).compile({**ASKED, "measures": [*ALL, "down_each"], "by": ["month", "cause"], "totals": True}).sql
        assert "1 PRECEDING" in sql, d


@pytest.mark.parametrize(("measure", "message"), [
    ({"agg": "sum", "read": "duration"}, "needs the unit"),
    ({"agg": "sum", "read": "duration", "unit": "EUR"}, "needs the unit"),
    ({"agg": "avg", "read": "duration", "unit": "hours"}, "takes agg sum"),
    ({"agg": "sum", "read": "duration", "unit": "hours", "expr": "1"}, "leave expr out"),
    ({"agg": "sum", "read": "duration", "unit": "hours", "at": "07:00"}, "one of them"),
    ({"agg": "sum", "read": "duration", "unit": "hours", "merge_overlaps": "machine"}, "unknown dimension"),
    ({"agg": "count", "read": "each_day", "merge_overlaps": "turbine"}, "read as time"),
])
def test_refused_when_loaded(measure, message):
    raw = copy.deepcopy(RAW)
    raw["measures"]["x"] = {"fact": "stops", **measure}
    with pytest.raises(ModelError, match=message):
        build(raw)
