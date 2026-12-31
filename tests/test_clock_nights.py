"""The nights the clocks change: between two moments whose zone the engine knows, time is the time that passed (SEMANTICS section 15). Counted by hand first, in Berlin.
On 29 March 2026 the clocks go from 02:00 to 03:00, on 25 October from 03:00 back to 02:00.

| stop | machine | from (Berlin)       | to (Berlin)         | in UTC           | minutes | by the clocks |
|------|---------|---------------------|---------------------|------------------|---------|---------------|
| 1    | a       | 29 Mar 01:30        | 29 Mar 03:20        | 00:30 to 01:20   | 50      | 110           |
| 2    | a       | 25 Oct 02:30 summer | 25 Oct 02:30 winter | 00:30 to 01:30   | 60      | 0             |
| 3    | b       | 25 Oct 02:50 summer | 25 Oct 02:10 winter | 00:50 to 01:10   | 20      | -40           |
| 4    | b       | 5 May 12:00         | 5 May 12:20         | 10:00 to 10:20   | 20      | 20            |
| 5    | b       | 25 Oct 02:30 winter | 25 Oct 02:30 winter | 01:30 to 01:30   | 0, on no day | 0        |"""
from __future__ import annotations

import copy
import datetime as dt
import itertools

import duckdb
import pytest
import yaml
from reference import Data, Evaluator, with_roles

from maratus import Engine, build
from maratus.dialect import DIALECTS

ROWS = """
CREATE TABLE stops (stop INTEGER, machine TEXT, began TIMESTAMPTZ, done TIMESTAMPTZ);
INSERT INTO stops VALUES (1, 'a', '2026-03-29 00:30:00+00', '2026-03-29 01:20:00+00'), (2, 'a', '2026-10-25 00:30:00+00', '2026-10-25 01:30:00+00'),
  (3, 'b', '2026-10-25 00:50:00+00', '2026-10-25 01:10:00+00'), (4, 'b', '2026-05-05 10:00:00+00', '2026-05-05 10:20:00+00'), (5, 'b', '2026-10-25 01:30:00+00', '2026-10-25 01:30:00+00');
"""
RAW = yaml.safe_load("""
name: nights
timezone: Europe/Berlin
tables: {stops: {zoned: [began, done]}}
facts:
  stops: {from: began, to: done}
  running: {table: stops, from: began, until_next: machine}
  begun: {table: stops, date: began}
dimensions: {stop: {table: stops}, machine: {table: stops}}
measures:
  held: {fact: stops, agg: sum, read: duration, unit: minutes}
  covered: {fact: stops, agg: sum, read: duration, unit: minutes, merge_overlaps: machine}
  longest: {fact: stops, agg: max, read: duration, unit: minutes}
  touching: {fact: stops, agg: count, read: touching}
  until_the_next: {fact: running, agg: sum, read: duration, unit: minutes}
""")
AS_OF = {"as_of": "2026-12-31"}
OCT_25 = {"period": ["2026-10-25", "2026-10-25"], "as_of": "2026-10-25"}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("SET TimeZone = 'Asia/Kolkata'")
    c.execute(ROWS)
    yield c
    c.close()


def answer(con, req: dict, raw: dict | None = None) -> list[tuple]:
    """The engine's rows, equal to the reference's."""
    model = build(copy.deepcopy(raw or RAW))
    got = con.execute(Engine(model).sql(req)).fetchall()
    ref = with_roles(model)
    key = lambda r: tuple((v is None, str(v)) for v in r)
    want = Evaluator(ref, con, Data(ref, con)).answer(req)
    assert sorted(map(tuple, got), key=key) == sorted(map(tuple, want), key=key)
    return got


def test_a_row_holds_the_time_that_passed(con):
    assert dict(answer(con, {"measures": ["held"], "by": ["stop"], **AS_OF})) == {1: 50, 2: 60, 3: 20, 4: 20}         # stop 5 holds no time: no row
    assert answer(con, {"measures": ["held", "longest", "touching"], "by": ["machine"], **OCT_25}) == [("a", 60, 60, 1), ("b", 20, 20, 1)]        # stop 5 touches no day
    assert answer(con, {"measures": ["held", "covered"], **AS_OF}) == [(150, 150)]


def test_the_next_row_is_the_next_moment(con):
    """25 October in Berlin is 22:00 to 23:00 UTC, 25 hours. Machine a: the stop of March holds until 00:30 UTC, the one after it to the end of the day; machine b: that of May
    until 00:50, the next until 01:30 (by the clocks 02:50 is after 02:30, and it would hold no time), the last to the end."""
    assert dict(answer(con, {"measures": ["until_the_next"], "by": ["stop"], **OCT_25})) == {1: 150, 2: 22 * 60 + 30, 3: 40, 4: 170, 5: 21 * 60 + 30}


def test_every_database_is_asked_for_instants():
    for name, measures in itertools.product(DIALECTS, (["held", "touching"], ["until_the_next"], ["covered"])):
        engine = Engine(build(copy.deepcopy(RAW)), dialect=name)
        assert engine.sql({"measures": measures, "by": ["machine"], **OCT_25})


VISITS = """
CREATE TABLE visits (visit INTEGER, machine TEXT, came TIMESTAMPTZ, went TIMESTAMPTZ, kept BOOLEAN);
INSERT INTO visits VALUES (1, 'a', '2026-03-28 23:00:00+00', '2026-03-29 00:45:00+00', TRUE), (2, 'a', '2026-03-29 01:15:00+00', '2026-03-29 01:30:00+00', TRUE),
  (3, 'a', '2026-10-24 22:00:00+00', '2026-10-25 00:40:00+00', TRUE), (4, 'a', '2026-10-25 00:50:00+00', NULL, FALSE), (5, 'a', '2026-10-25 01:20:00+00', '2026-10-25 02:00:00+00', TRUE);
"""
BACK = yaml.safe_load("""
name: visits
timezone: Europe/Berlin
tables: {visits: {zoned: [came, went]}}
facts:
  visits:
    date: came
    previous_per: machine
    previous: {went_before: went, went_known: {expr: went, skip_empty: true}, went_kept: {expr: went, where: kept}, hour_before: hour(went)}
    next: {comes_next: came}
dimensions: {visit: {table: visits}, came_at: {table: visits, expr: came}, back_soon: {table: visits, expr: "went_known > came - INTERVAL 35 MINUTE"}}
measures:
  visits: {fact: visits, agg: count}
  away: {fact: visits, agg: sum, expr: "date_diff('minute', went_known, came)"}
  away_kept: {fact: visits, agg: sum, expr: "epoch(came - went_kept) / 60"}
  until_the_next: {fact: visits, agg: sum, expr: "date_diff('minute', went, comes_next)"}
  soon: {fact: visits, agg: count, where: "came < went_known + INTERVAL 35 MINUTE"}
  hours: {fact: visits, agg: sum, expr: hour_before}
  by_the_clock: {fact: visits, agg: sum, expr: "date_diff('minute', {came_at}, went)"}
  since_the_hour: {fact: visits, agg: sum, expr: "epoch(went - date_trunc('hour', came)) / 60"}
""")


def test_the_time_from_the_row_before_is_the_time_that_passed(con):
    """Went at 01:45 on 29 March and back at 03:15: 30 minutes, 90 by the clocks. Went at 02:40 summer time on 25 October, back at 02:50 (10) and, after a visit that has no end
    and is not kept, at 02:20 winter time: 40 minutes, 20 less than none by the clocks."""
    con.execute("DROP TABLE IF EXISTS visits; " + VISITS)
    got = answer(con, {"measures": ["away", "away_kept", "until_the_next"], "by": ["visit"], **AS_OF}, BACK)
    assert got == [(1, None, None, 30), (2, 30, 30, 209 * 1440 + 1230), (3, 209 * 1440 + 1230, 209 * 1440 + 1230, 10), (4, 10, 10, None), (5, 40, 40, None)]
    assert answer(con, {"measures": ["soon", "hours"], **AS_OF}, BACK) == [(2, 1 + 3 + 2)]           # 30 and 10 minutes; what is not between two moments is read off the clock
    assert dict(answer(con, {"measures": ["visits"], "by": ["back_soon"], **AS_OF}, BACK)) == {True: 2, False: 2, None: 1}


FORMS = ("date_diff('minute', began, done)", "epoch(done - began) / 60", "(epoch(done) - epoch(began)) / 60", "date_sub('minute', began, done)", "epoch(coalesce(done, began) - began) / 60",
         "epoch(CASE WHEN stop > 0 THEN done END - began) / 60")


@pytest.mark.parametrize("form", FORMS)
def test_two_instants_in_the_models_sql(con, form):
    raw = {**copy.deepcopy(RAW), "measures": {"minutes": {"fact": "begun", "agg": "sum", "expr": form}}}
    assert dict(answer(con, {"measures": ["minutes"], "by": ["stop"], **AS_OF}, raw)) == {1: 50, 2: 60, 3: 20, 4: 20, 5: 0}
    assert not build(raw).by_clocks


def test_which_instant_is_earlier_and_what_a_day_is(con):
    """`began + INTERVAL 1 DAY` is the same time by the clock a day later: 23 hours in March, 25 in October."""
    raw = {**copy.deepcopy(RAW), "measures": {"longer": {"fact": "begun", "agg": "count", "where": "done > began"}, "half": {"fact": "begun", "agg": "count", "where": "done >= began + INTERVAL 30 MINUTE"},
                                              "days": {"fact": "begun", "agg": "sum", "expr": "date_diff('hour', began, began + INTERVAL 1 DAY)"}}}
    assert answer(con, {"measures": ["longer", "half", "days"], **AS_OF}, raw) == [(4, 2, 23 + 25 + 25 + 24 + 24)]


def test_a_time_of_days_across_a_change_is_the_time_that_passed(con):
    """From noon on 24 October to noon on the 26th: 49 hours, as PostgreSQL subtracts; two days and an hour by nothing else."""
    raw = {**copy.deepcopy(RAW), "measures": {"by_epoch": {"fact": "begun", "agg": "sum", "expr": "epoch(done - began) / 3600"}, "by_hour": {"fact": "begun", "agg": "sum", "expr": "date_diff('hour', began, done)"}}}
    con.execute("CREATE OR REPLACE TABLE long_stops AS SELECT 1 AS stop, 'a' AS machine, TIMESTAMPTZ '2026-10-24 10:00:00+00' AS began, TIMESTAMPTZ '2026-10-26 11:00:00+00' AS done")
    raw["facts"] = {"begun": {"table": "long_stops", "date": "began"}}
    raw["tables"], raw["dimensions"] = {"long_stops": {"zoned": ["began", "done"]}}, {}
    assert answer(con, {"measures": ["by_epoch", "by_hour"], **AS_OF}, raw) == [(49, 49)]


def test_a_form_read_by_the_clocks_is_named(con):
    con.execute("DROP TABLE IF EXISTS visits; " + VISITS)
    raw = copy.deepcopy(BACK)
    raw["dimensions"] |= {"went_at": {"table": "visits", "expr": "went"}, "stayed": {"expr": "epoch({went_at} - {came_at}) / 60"}}
    raw["measures"] |= {"first_came": {"fact": "visits", "agg": "min", "expr": "came"}, "last_went": {"fact": "visits", "agg": "max", "expr": "went"}, "whole": {"expr": "date_diff('minute', first_came, last_went)"},
                        "times": {"fact": "visits", "agg": "sum", "expr": "date_diff('day', came, went) + hour(came)"}}
    engine = Engine(build(raw), con=con)

    def named(**req) -> dict[str, str]:
        return {str(n).split(":")[0]: str(n) for n in engine.run({**AS_OF, **req}).notes if n.code == "BY_CLOCKS"}
    said = named(measures=["by_the_clock", "since_the_hour", "away", "whole", "times"], by=["stayed"])
    assert set(said) == {"measure by_the_clock", "measure since_the_hour", "measure whole", "dimension stayed"}
    assert "{came_at}" in said["measure by_the_clock"] and "DATE_DIFF('MINUTE', first_came, last_went)" in said["measure whole"]
    assert set(named(measures=["m"], formulas={"m": "last_went - first_came"})) == {"measure m"}
    assert not named(measures=["away", "first_came", "times"]) and not named(measures=["by_the_clock", "whole"], timezone="Asia/Kolkata")        # no clock changes there
    assert sum("by the clocks on the wall" in n for n in engine.check().notes) == 4


LOG = """
CREATE TABLE job_log (job TEXT, step INTEGER, at_ TIMESTAMPTZ, status TEXT);
INSERT INTO job_log VALUES ('x', 1, '2026-03-29 00:30:00+00', 'open'), ('x', 2, '2026-03-29 01:20:00+00', 'done'), ('y', 1, '2026-10-25 00:30:00+00', 'open'), ('y', 2, '2026-10-25 01:30:00+00', 'done'),
  ('z', 1, '2026-10-25 00:50:00+00', 'open'), ('z', 2, '2026-10-25 01:10:00+00', 'done');
"""
JOBS = yaml.safe_load("""
name: jobs
timezone: Europe/Berlin
tables:
  job_log: {zoned: [at_]}
  jobs: {groups: {of: log, per: job, columns: {opened: {agg: min, expr: at_}, closed: {agg: last, expr: at_}, last_status: {agg: last, expr: status}, opens: {agg: count, where: "status = 'open'"}}}}
facts:
  log: {table: job_log, date: at_}
  jobs: {table: jobs, date: opened, dates: {ends: closed}}
  states: {changes: {of: log, key: job, value: status, pick: max}}
dimensions: {job: {facts: {jobs: job, states: job}}, status: {table: states}, last_status: {table: jobs}}
measures:
  minutes: {fact: jobs, agg: sum, expr: "date_diff('minute', opened, closed)"}
  ended: {fact: jobs, agg: count, date: ends}
  in_status: {fact: states, agg: sum, read: duration, unit: minutes}
""")


def test_the_tables_the_engine_makes_keep_the_instants(con):
    """Three jobs open for 50, 60 and 20 minutes, by the first and the last row of the log and by its changes of status; 110, 0 and -40 by the clocks, and of job z the last row
    by the clock is the first."""
    con.execute("DROP TABLE IF EXISTS job_log; " + LOG)
    assert dict(answer(con, {"measures": ["minutes"], "by": ["job"], **AS_OF}, JOBS)) == {"x": 50, "y": 60, "z": 20}
    assert answer(con, {"measures": ["minutes"], "by": ["last_status"], **AS_OF}, JOBS) == [("done", 130)]
    assert dict(answer(con, {"measures": ["in_status"], "by": ["job"], "filters": {"status": ["open"]}, **AS_OF}, JOBS)) == {"x": 50, "y": 60, "z": 20}
    assert answer(con, {"measures": ["ended"], "by": ["day"], "period": ["2026-10-24", "2026-10-26"], **AS_OF}, JOBS) == [(dt.date(2026, 10, 24), 0), (dt.date(2026, 10, 25), 2), (dt.date(2026, 10, 26), 0)]


def test_every_database_is_asked_for_the_instants_of_such_a_table():
    for name, measures in itertools.product(DIALECTS, (["minutes"], ["in_status"])):
        engine = Engine(build(copy.deepcopy(JOBS)), dialect=name)
        assert engine.sql({"measures": measures, "by": ["job"], **OCT_25})


PLANS = """
CREATE TABLE changes_of_plan (who TEXT, since TIMESTAMPTZ, until_ TIMESTAMPTZ, since_local TIMESTAMP, plan TEXT);
CREATE TABLE plan_log (who TEXT, at_ TIMESTAMPTZ, plan TEXT);
CREATE TABLE buys (buy INTEGER, who TEXT, at_ TIMESTAMPTZ, at_local TIMESTAMP);
CREATE TABLE people (who TEXT);
INSERT INTO people VALUES ('a'), ('b');
INSERT INTO plan_log VALUES ('a', '2026-10-01 00:00:00+00', 'free'), ('a', '2026-10-25 00:50:00+00', 'basic'), ('a', '2026-10-25 01:10:00+00', 'pro'),
  ('b', '2026-03-01 00:00:00+00', 'free'), ('b', '2026-03-29 00:50:00+00', 'basic'), ('b', '2026-03-29 01:10:00+00', 'pro');
INSERT INTO changes_of_plan SELECT who, at_, lead(at_) OVER (PARTITION BY who ORDER BY at_), timezone('Europe/Berlin', at_), plan FROM plan_log;
INSERT INTO buys SELECT n, who, at_, timezone('Europe/Berlin', at_) FROM (VALUES (1, 'a', TIMESTAMPTZ '2026-10-25 00:40:00+00'), (2, 'a', TIMESTAMPTZ '2026-10-25 00:55:00+00'),
  (3, 'a', TIMESTAMPTZ '2026-10-25 01:05:00+00'), (4, 'a', TIMESTAMPTZ '2026-10-25 01:10:00+00'), (5, 'a', TIMESTAMPTZ '2026-10-25 01:55:00+00'), (6, 'b', TIMESTAMPTZ '2026-03-29 00:55:00+00'),
  (7, 'b', TIMESTAMPTZ '2026-03-29 01:05:00+00'), (8, 'b', TIMESTAMPTZ '2026-03-29 01:10:00+00')) b(n, who, at_);
"""
IN_FORCE = yaml.safe_load("""
name: plans
timezone: Europe/Berlin
tables:
  changes_of_plan: {zoned: [since, until_]}
  plan_log: {zoned: [at_]}
  buys: {zoned: [at_]}
entity: {table: people, key: who}
facts:
  buys: {date: at_, entity: who}
  buys_local: {table: buys, date: at_local, entity: who}
  plans: {table: changes_of_plan, from: since, to: until_, entity: who}
  plans_on: {table: changes_of_plan, from: since, until_next: who, entity: who}
  overlapping: {table: changes_of_plan, from: since, entity: who}
  plans_local: {table: changes_of_plan, from: since_local, until_next: who, entity: who}
  log: {table: plan_log, date: at_, entity: who}
  known: {changes: {of: log, key: who, value: plan, pick: max}}
dimensions:
  buy: {table: buys}
  plan: {fact: plans, expr: plan}
  plan_before: {fact: plans, expr: plan, before: true}
  plan_on: {fact: plans_on, expr: plan}
  plan_latest: {fact: overlapping, expr: plan}
  plan_known: {fact: known, expr: plan}
  plans_at_once: {fact: overlapping, agg: count}
  plan_by_the_clock: {fact: plans_local, expr: plan}
measures:
  buys: {fact: buys, agg: count}
  buys_local: {fact: buys_local, agg: count}
  gone: {fact: plans, agg: count, read: ended}
  closing: {fact: plans, agg: count}
  held: {fact: plans, agg: sum, read: duration, unit: minutes}
  days_on: {fact: plans_on, agg: count, read: each_day}
""")


def test_the_row_in_force_at_a_moment_is_that_of_the_instant(con):
    """Customer a is on free, from 02:50 in summer time on basic, and from 02:10 in winter time, 20 minutes later, on pro. Bought at 02:40 and 02:55 in summer time, at 02:05, 02:10 and 02:55
    in winter time: free, basic, basic, pro, pro. By the clocks the plan of 02:10 is in force before that of 02:50, and never basic. Customer b changes at 01:50 and at 03:10 in March."""
    con.execute("".join(f"DROP TABLE IF EXISTS {x}; " for x in ("changes_of_plan", "plan_log", "buys", "people")) + PLANS)
    right = {1: "free", 2: "basic", 3: "basic", 4: "pro", 5: "pro", 6: "basic", 7: "basic", 8: "pro"}
    for plan in ("plan", "plan_on", "plan_latest", "plan_known"):
        assert {b: p for b, p, _ in answer(con, {"measures": ["buys"], "by": ["buy", plan], **AS_OF}, IN_FORCE)} == right, plan
    before = answer(con, {"measures": ["buys"], "by": ["buy", "plan_before"], **AS_OF}, IN_FORCE)
    assert {b: p for b, p, _ in before} == {**right, 4: "basic", 8: "basic"}                    # just before the moment pro starts
    assert dict(answer(con, {"measures": ["buys"], "by": ["plans_at_once"], **AS_OF}, IN_FORCE)) == {1: 1, 2: 4, 3: 3}
    assert dict(answer(con, {"measures": ["gone"], "by": ["plan"], **AS_OF}, IN_FORCE)) == {"basic": 2, "pro": 2}             # free ends as basic starts
    assert dict(answer(con, {"measures": ["gone"], "by": ["plan_before"], **AS_OF}, IN_FORCE)) == {"free": 2, "basic": 2}


def test_a_day_is_labelled_by_the_row_in_force_at_its_end(con):
    con.execute("".join(f"DROP TABLE IF EXISTS {x}; " for x in ("changes_of_plan", "plan_log", "buys", "people")) + PLANS)
    days = {"by": ["day"], "period": ["2026-10-24", "2026-10-26"], **AS_OF}
    for plan in ("plan", "plan_latest", "plan_known"):
        for req in ({"measures": ["closing"], "by": [plan], "as_of": "2026-10-25"}, {"measures": ["days_on"], "by": ["day", plan], "period": days["period"], **AS_OF}, {"measures": ["held"], "by": [plan], **days | {"by": [plan]}}):
            answer(con, req, IN_FORCE)
    assert answer(con, {"measures": ["closing"], "by": ["plan_latest"], "as_of": "2026-10-25"}, IN_FORCE) == [("pro", 2)]


def test_a_clock_without_a_zone_beside_instants_and_no_instant_at_all(con):
    """A buy whose time is a clock is the time of the zone; where no row of the state is held between instants, nothing is converted."""
    con.execute("".join(f"DROP TABLE IF EXISTS {x}; " for x in ("changes_of_plan", "plan_log", "buys", "people")) + PLANS)
    answer(con, {"measures": ["buys_local"], "by": ["plan"], **AS_OF}, IN_FORCE)
    answer(con, {"measures": ["buys"], "by": ["buy", "plan"], "timezone": "UTC", **AS_OF}, IN_FORCE)
    answer(con, {"measures": ["buys"], "by": ["plan_by_the_clock"], **AS_OF}, IN_FORCE)
    model = build(copy.deepcopy(IN_FORCE))
    assert "'UTC'" not in Engine(model).sql({"measures": ["buys_local"], "by": ["plan_by_the_clock"], **AS_OF})
    for name, by in itertools.product(DIALECTS, ("plan", "plan_known", "plans_at_once")):
        assert Engine(model, dialect=name).sql({"measures": ["buys", "closing", "days_on"], "by": [by], **OCT_25})


CALLS = """
CREATE TABLE calls (nr INTEGER, who TEXT, rang TIMESTAMPTZ, picked TIMESTAMPTZ);
INSERT INTO calls VALUES (1, 'a', '2026-10-25 00:30:00+00', NULL), (2, 'a', '2026-10-25 00:40:00+00', '2026-10-25 00:50:00+00'), (3, 'a', '2026-10-25 01:05:00+00', NULL),
  (4, 'a', '2026-10-25 01:40:00+00', '2026-10-25 01:45:00+00');
"""


def test_a_date_written_as_sql_of_instants_is_an_instant(con):
    """Calls dated by `coalesce(picked, rang)`: 02:30 and 02:50 in summer time, 02:05 and 02:45 in winter time, 20, 15 and 40 minutes apart. By the clocks the third is the first, and
    no two are more than half an hour apart."""
    con.execute("".join(f"DROP TABLE IF EXISTS {x}; " for x in ("changes_of_plan", "plan_log", "buys", "people", "calls")) + PLANS + CALLS)
    raw = copy.deepcopy(IN_FORCE)
    at = "coalesce(picked, rang)"
    raw["tables"] |= {"calls": {"zoned": ["rang", "picked"]}, "firsts": {"groups": {"of": "calls", "per": "who", "columns": {"began": {"agg": "min", "expr": at}, "ended": {"agg": "last", "expr": at}}}}}
    raw["facts"] |= {"calls": {"date": at, "entity": "who", "previous": {"before": "nr"}, "sessions": {"talk": "30 minutes"}}, "on_call": {"table": "calls", "from": at, "until_next": "who", "entity": "who"},
                     "ringing": {"table": "calls", "from": "rang", "to": "coalesce(picked, rang)"}, "firsts": {"date": "began"}, "called": {"changes": {"of": "calls", "key": "who", "value": "nr", "pick": "max"}}}
    raw["dimensions"] |= {"nr": {"table": "calls"}, "before": {"table": "calls"}, "last_call": {"fact": "on_call", "expr": "nr"}, "call_known": {"fact": "called", "expr": "nr"}}
    raw["measures"] |= {"calls": {"fact": "calls", "agg": "count"}, "talks": {"fact": "calls", "agg": "count_distinct", "expr": "talk"}, "on": {"fact": "on_call", "agg": "sum", "read": "duration", "unit": "minutes"},
                        "rang_for": {"fact": "ringing", "agg": "sum", "read": "duration", "unit": "minutes"}, "whole": {"fact": "firsts", "agg": "sum", "expr": "date_diff('minute', began, ended)"}}
    raw["measures"]["minutes_on"] = raw["measures"].pop("on")
    assert {c: b for c, b, _ in answer(con, {"measures": ["calls"], "by": ["nr", "before"], **AS_OF}, raw)} == {1: None, 2: 1, 3: 2, 4: 3}
    assert answer(con, {"measures": ["talks", "whole"], **AS_OF}, raw) == [(2, 75)]
    assert dict(answer(con, {"measures": ["minutes_on"], "by": ["nr"], **OCT_25}, raw)) == {1: 20, 2: 15, 3: 40, 4: 21 * 60 + 15}
    assert dict(answer(con, {"measures": ["rang_for"], "by": ["nr"], **AS_OF}, raw)) == {2: 10, 4: 5}
    for last in ("last_call", "call_known"):
        assert {b: c for b, c, _ in answer(con, {"measures": ["buys"], "by": ["buy", last], "filters": {"buy": [1, 2, 3, 4, 5]}, **AS_OF}, raw)} == {1: 1, 2: 2, 3: 3, 4: 3, 5: 4}
    for name in DIALECTS:
        assert Engine(build(copy.deepcopy(raw)), dialect=name).sql({"measures": ["talks", "minutes_on", "whole"], **OCT_25})


def test_check_counts_the_rows_with_none_in_force_by_instants(con):
    """A rate of the euro that ends at 02:10 in winter time on 25 October holds at 02:50 in summer time: every sale has one; by the clocks that one has none."""
    con.execute("DROP TABLE IF EXISTS rates; DROP TABLE IF EXISTS sold; CREATE TABLE rates AS SELECT 'eur' AS cur, TIMESTAMPTZ '2026-10-01 00:00:00+00' AS since, TIMESTAMPTZ '2026-10-25 01:10:00+00' AS until_, 2 AS rate; "
                "CREATE TABLE sold AS SELECT 'eur' AS cur, TIMESTAMPTZ '2026-10-25 00:50:00+00' AS at_, 5 AS amount")
    raw = {"name": "rates", "timezone": "Europe/Berlin", "tables": {"rates": {"zoned": ["since", "until_"]}, "sold": {"zoned": ["at_"]}, "currencies": {"key": "cur", "sql": "SELECT DISTINCT cur FROM {rates}"}},
           "facts": {"sold": {"date": "at_", "joins": {"currencies": "cur"}}, "rates": {"from": "since", "to": "until_", "joins": {"currencies": "cur"}}},
           "dimensions": {"currency": {"table": "currencies", "expr": "cur"}, "rate": {"fact": "rates", "expr": "rate", "per": "currency"}}, "measures": {"euros": {"fact": "sold", "agg": "sum", "expr": "amount * {rate}"}}}
    assert not [n for n in Engine(build(raw), con=con).check().notes if "in force" in n]
    assert answer(con, {"measures": ["euros"], **AS_OF}, raw) == [(10,)]


BOOKED = """
CREATE TABLE booked (event INTEGER, who TEXT, day DATE, at_ TIMESTAMPTZ, moved TIMESTAMPTZ, status TEXT, price INTEGER);
INSERT INTO booked VALUES (1, 'a', '2026-10-25', '2026-10-25 00:30:00+00', NULL, 'open', 10), (2, 'a', '2026-10-25', '2026-10-25 01:10:00+00', NULL, 'closed', 20);
CREATE TABLE people (who TEXT);
INSERT INTO people VALUES ('a');
"""
TIED = """
name: booked
timezone: Europe/Berlin
tables:
  booked: {zoned: [at_, moved]}
  ends: {groups: {of: booked, per: who, columns: {went: {agg: last, expr: status}}}}
  own_ends: {groups: {of: booked, per: who, order: "KEY", columns: {left_as: {agg: last, expr: status}}}}
entity: {table: people, key: who}
facts:
  booked: {date: day, entity: who, ties: "KEY", previous: {before: price}, next: {after: price}, row_number: {nth: who}}
  holds: {table: booked, from: day, until_next: who, entity: who, ties: "KEY"}
  prices: {changes: {of: booked, key: who, value: price}}
  publications: {table: booked, date: day, versions: {version: "KEY", per: who}}
  ends: {table: ends}
  own_ends: {table: own_ends}
dimensions:
  event: {table: booked}
  last_status: {fact: booked, take: last, expr: status}
  by_own_ties: {fact: booked, take: last, expr: status, ties: "KEY desc"}
  went: {table: ends}
  left_as: {table: own_ends}
measures:
  events: {fact: booked, agg: count}
  before: {fact: booked, agg: sum, expr: before}
  after: {fact: booked, agg: sum, expr: after}
  nth: {fact: booked, agg: sum, expr: nth}
  held: {fact: holds, agg: sum, expr: price, read: closing}
  level: {fact: booked, agg: sum, expr: price, read: closing}
  in_force: {fact: prices, agg: sum, expr: price, read: closing}
  published: {fact: publications, agg: sum, expr: price}
  ends: {fact: ends, agg: count}
  own_ends: {fact: own_ends, agg: count}
"""


@pytest.mark.parametrize("key", ["at_", "coalesce(moved, at_)", "at_ + INTERVAL 1 HOUR"])
def test_rows_of_one_day_stand_in_the_order_of_the_instants(con, key):
    """Opened at 00:30 UTC (02:30 in Berlin, summer time), closed 40 minutes later at 01:10 UTC (02:10, winter time), both booked on the day alone: whatever key orders rows, the closing
    is the later one. By the clocks the last status was `open`, the price in force 10 and the numbers 2, 1."""
    con.execute("DROP TABLE IF EXISTS booked; DROP TABLE IF EXISTS people; " + BOOKED)
    raw = yaml.safe_load(TIED.replace("KEY", key))
    assert sorted(answer(con, {"measures": ["before", "after", "nth"], "by": ["event"], **AS_OF}, raw)) == [(1, None, 20, 1), (2, 10, None, 2)]
    assert answer(con, {"measures": ["held", "level", "in_force", "published"], **AS_OF}, raw) == [(20, 20, 20, 20)]
    assert answer(con, {"measures": ["published@version(first)"], **AS_OF}, raw) == [(10,)]
    for d, x in (("last_status", "events"), ("by_own_ties", "events"), ("went", "ends"), ("left_as", "own_ends")):
        assert [r[0] for r in answer(con, {"measures": [x], "by": [d], **AS_OF}, raw)] == ["closed"], d
    for name in DIALECTS:
        assert Engine(build(copy.deepcopy(raw)), dialect=name).sql({"measures": ["before", "held", "published"], **AS_OF})


def test_a_key_that_reads_the_clock_orders_by_it(con):
    """`hour(at_)` is 2 for both rows: they are at one place, and a fact of changes takes the greater price. By the minute the opening, 02:30, is the later one."""
    con.execute("DROP TABLE IF EXISTS booked; DROP TABLE IF EXISTS people; " + BOOKED)
    raw = yaml.safe_load(TIED.replace("KEY", "hour(at_)"))
    assert answer(con, {"measures": ["in_force"], **AS_OF}, raw) == [(20,)]
    raw["facts"]["booked"]["ties"] = "minute(at_)"
    assert answer(con, {"measures": ["in_force"], **AS_OF}, raw) == [(10,)]
