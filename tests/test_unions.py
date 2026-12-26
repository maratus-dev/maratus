"""Unions (`union:` on a table of the model): the rows of several tables of events as one table, instead of a view built
upstream. The three logs below are counted by hand: every number a test expects is worked out from their nine rows, and the
plausible wrong answer beside it differs."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, QueryError, build

D = dt.date
# A job starts, is resumed after a break, is finished: three tables that name the player, the moment and the job each its own way. Player 2's
# start is logged twice (two rows are two rows), a finish has no player, another no minutes.
LOGS = """
CREATE TABLE started AS SELECT * FROM (VALUES
    (1, TIMESTAMP '2026-03-01 10:00:00', 'A'), (1, TIMESTAMP '2026-03-02 09:00:00', 'B'),
    (2, TIMESTAMP '2026-03-01 12:00:00', 'A'), (2, TIMESTAMP '2026-03-01 12:00:00', 'A')) t(pid, ts, job);
CREATE TABLE resumed AS SELECT * FROM (VALUES
    (1, TIMESTAMP '2026-03-02 08:00:00', 'a'), (3, TIMESTAMP '2026-03-02 11:00:00', 'b')) t(player, seen, job_name);
CREATE TABLE finished AS SELECT * FROM (VALUES
    (1, TIMESTAMP '2026-03-02 08:30:00', 'A', 30.0, true), (2, TIMESTAMP '2026-03-03 10:00:00', 'A', NULL, true),
    (NULL, TIMESTAMP '2026-03-03 10:00:00', 'A', 5.0, true), (3, TIMESTAMP '2026-03-02 11:30:00', 'B', 9.0, false)) t(pid, ts, job, minutes, done);
CREATE TABLE players AS SELECT * FROM (VALUES (1, DATE '2026-03-01'), (2, DATE '2026-03-01'), (3, DATE '2026-03-02')) t(pid, joined);
"""
RAW = {
    "tables": {"steps": {"union": {"column": "step", "columns": ["pid", "ts", "job", "minutes"], "parts": {
        "started": {"columns": {"minutes": None}},
        "resumed": {"columns": {"pid": "player", "ts": "seen", "job": "upper(job_name)", "minutes": None}},
        "ended": {"table": "finished", "where": "done"}}}}},
    "entity": {"table": "players", "key": "pid", "anchor": "joined"},
    "facts": {"steps": {"table": "steps", "date": "ts", "time": "ts", "entity": "pid", "previous": {"before": "step"}},
              "started": {"table": "started", "date": "ts", "entity": "pid"}, "resumed": {"table": "resumed", "date": "seen", "entity": "player"}},
    "dimensions": {"step": {"table": "steps"}, "job": {"table": "steps"}, "first_step": {"fact": "steps", "take": "first", "expr": "step"}},
    "measures": {"lines": {"fact": "steps", "agg": "count"}, "active": {"fact": "steps", "agg": "count_distinct", "expr": "pid"},
                 "minutes": {"fact": "steps", "agg": "sum", "expr": "minutes"}, "pace": {"fact": "steps", "agg": "avg", "expr": "minutes"},
                 "after_break": {"fact": "steps", "agg": "count", "where": "step = 'ended' AND before = 'resumed'"},
                 "starters": {"fact": "started", "agg": "count_distinct", "expr": "pid"}, "returners": {"fact": "resumed", "agg": "count_distinct", "expr": "player"},
                 "typical": {"agg": "median", "of": "lines", "per": "entity"}},
    "funnels": {"job": {"fact": "steps", "per": "entity", "within": "3 days", "steps": {"began": "step = 'started'", "finished": "step = 'ended'"}}},
}
DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"]


@pytest.fixture(scope="module")
def logs():
    con = duckdb.connect()
    con.execute(LOGS)
    return con


def run(con, q, raw=RAW, **kwargs):
    return list(Engine(build(raw), con=con, **kwargs).run({"as_of": "2026-03-31", **q}).rows)


def test_the_rows_of_three_logs_counted_by_hand(logs):
    """Nine rows: 4 starts (the one logged twice counts twice, a UNION without ALL would leave 3), 2 resumed, 3 ended (`where` leaves one
    out). Players by day: 1 and 2; 1 and 3 on 2 March, where the logs' own counts add up to 4; 2. Minutes: 35, their average over the two rows
    that have them; none for the starts, whose log has no such column (0 is the wrong answer)."""
    assert run(logs, {"measures": ["lines", "minutes", "pace"], "by": ["step"]}) == [("ended", 3, 35.0, 17.5), ("resumed", 2, None, None), ("started", 4, None, None)]
    by_day = run(logs, {"measures": ["active", "starters", "returners"], "by": ["day"], "totals": True})
    assert [r[1] for r in by_day] == [2, 2, 1, 3]
    assert run(logs, {"measures": ["lines"], "by": ["job"]}) == [("A", 7), ("B", 2)]           # each log's own way to write a job, one here
    assert run(logs, {"measures": ["lines"], "filters": {"step": ["resumed", "ended"]}}) == [(5,)]
    coded = {**RAW, "tables": {**RAW["tables"], "finished": {"missing": {"minutes": [5]}}}}     # 5 minutes in that log mean nobody measured them
    assert run(logs, {"measures": ["minutes", "pace"]}, coded) == [(30.0, 30.0)]


def test_the_rows_of_a_player_are_in_one_order_across_the_logs(logs):
    """The row before player 1's finish is the resumption in another log, and nobody's finish follows one in its own; the first
    step of player 3 is a resumption; two players start and finish within three days."""
    assert run(logs, {"measures": ["after_break"]}) == [(1,)]
    assert run(logs, {"measures": ["lines"], "by": ["first_step"]}) == [("resumed", 1), ("started", 7), (None, 1)]
    assert run(logs, {"measures": ["job.began", "job.finished"]}) == [(2, 2)]
    assert run(logs, {"measures": ["typical", "lines@D1"]}) == [(3, 4)]                       # players have 4, 3 and 1 rows; the first day of each: 1, 2 and 1


REQUESTS = [
    {"measures": ["lines", "active", "minutes"], "by": ["day", "step"], "totals": True},
    {"measures": ["lines@D2", "typical", "pace"], "by": ["cohort_day", "job"]},
    {"measures": ["active", "active@shift(-1, day)", "starters"], "by": ["day"], "period": ["2026-03-01", "2026-03-04"], "fill": True},
    {"measures": ["job.began", "job.finished"], "by": ["first_step"]},
    {"measures": ["after_break", "lines"], "by": ["job"], "totals": True},
]


@pytest.mark.parametrize("watermark", [None, True])
def test_the_reference_agrees(logs, watermark):
    raw = copy.deepcopy(RAW)
    if watermark:
        raw["facts"]["steps"]["watermark"] = watermark
    model = build(raw)
    for q in REQUESTS:
        for as_of in ("2026-03-02", "2026-03-31"):
            got = Engine(model, con=logs).run({**q, "as_of": as_of}).rows
            want = Evaluator(with_roles(model), logs).answer({**q, "as_of": as_of})
            assert [r[:len(w)] for r, w in zip(got, want, strict=True)] == want, (q, as_of)


def grouped() -> dict:
    """A table of groups over the union (a player made of the rows of the three logs) and a union of tables of groups."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["people"] = {"groups": {"of": "steps", "per": "pid", "columns": {"first_at": {"agg": "min", "expr": "ts"}, "state": {"agg": "last", "expr": "step"}}}}
    raw["tables"]["jobs"] = {"groups": {"of": "started", "per": "job", "columns": {"since": {"agg": "min", "expr": "ts"}}}}
    raw["tables"]["known"] = {"union": {"columns": ["what", "since"], "parts": {"player": {"table": "people", "columns": {"what": "state", "since": "first_at"}},
                                                                            "job": {"table": "jobs", "columns": {"what": "job"}}}}}
    raw["facts"]["steps"]["joins"] = {"people": "pid"}
    raw["facts"]["known"] = {"table": "known", "date": "since"}
    raw["dimensions"]["state"] = {"table": "people"}
    raw["measures"]["known"] = {"fact": "known", "agg": "count"}
    return raw


def test_groups_over_a_union_and_a_union_of_groups(logs):
    """As of 2 March player 1 was last seen starting job B (09:00, after the finish at 08:30 of another log), player 2 starting, player 3
    resuming; on the 31st player 2 has finished. Three players and two jobs are known, by the first moment of each; as of 1 March two and one."""
    assert run(logs, {"measures": ["lines"], "by": ["state"], "as_of": "2026-03-02"}, grouped()) == [("resumed", 1), ("started", 6)]
    assert run(logs, {"measures": ["lines"], "by": ["state"]}, grouped()) == [("ended", 3), ("resumed", 1), ("started", 4), (None, 1)]
    assert run(logs, {"measures": ["known"], "by": ["day"]}, grouped()) == [(D(2026, 3, 1), 3), (D(2026, 3, 2), 2)]
    assert run(logs, {"measures": ["known"], "as_of": "2026-03-01"}, grouped()) == [(3,)]
    raw = grouped()
    raw["rollups"] = {"daily": {"measures": ["known"]}}
    with pytest.raises(ModelError, match="reads people, a table of groups"):
        build(raw)


def test_instants_of_the_parts_are_instants_of_the_union(logs):
    """Two logs of instants: 23:30 in UTC on 1 March is 2 March in Berlin, by the request's zone too; an hour of life is elapsed time.
    Beside a log without a zone, the instants are read as the local times they were."""
    logs.execute("""CREATE OR REPLACE TABLE web AS SELECT * FROM (VALUES (1, TIMESTAMPTZ '2026-03-01 23:30:00+00'), (2, TIMESTAMPTZ '2026-03-01 12:00:00+00')) t(pid, ts);
                    CREATE OR REPLACE TABLE app AS SELECT * FROM (VALUES (1, TIMESTAMPTZ '2026-03-02 22:30:00+00')) t(pid, ts);
                    CREATE OR REPLACE TABLE shop AS SELECT * FROM (VALUES (3, TIMESTAMP '2026-03-02 23:30:00')) t(pid, ts)""")
    raw = {"timezone": "Europe/Berlin", "tables": {"web": {"zoned": ["ts"]}, "app": {"zoned": ["ts"]}, "seen": {"union": {"columns": ["pid", "ts"], "parts": {"web": {}, "app": None}}}},
           "facts": {"seen": {"table": "seen", "date": "ts"}}, "measures": {"n": {"fact": "seen", "agg": "count"}}}
    q = {"measures": ["n"], "by": ["day"]}
    assert build(raw).zoned["seen"] == {"ts"}
    assert run(logs, q, raw) == [(D(2026, 3, 1), 1), (D(2026, 3, 2), 2)]
    assert run(logs, {**q, "timezone": "UTC"}, raw) == [(D(2026, 3, 1), 2), (D(2026, 3, 2), 1)]
    raw["tables"]["seen"]["union"]["parts"]["shop"] = {}
    assert "seen" not in build(raw).zoned
    assert run(logs, q, raw) == [(D(2026, 3, 1), 1), (D(2026, 3, 2), 3)]
    assert run(logs, {**q, "timezone": "UTC"}, raw) == [(D(2026, 3, 1), 2), (D(2026, 3, 2), 2)]


def test_check_profile_values_contracts_and_loads(logs):
    """What reads a table reads the union: `check`, the data profile, the values of a dimension, the contracts' cuts of its rows, the
    rows known by a moment (each part's by its own load time, or by one of the union's)."""
    engine = Engine(build(RAW), con=logs)
    assert engine.check().problems == ()
    fact = engine.profile.fact("steps")
    assert (fact.rows, fact.unowned, fact.last_day) == (9, 1, D(2026, 3, 3))
    assert sorted(engine.values("step")) == [("ended", 3), ("resumed", 2), ("started", 4)]
    assert engine.contracts() is not None
    broken = copy.deepcopy(RAW)
    broken["tables"]["steps"]["union"]["parts"]["resumed"]["columns"]["ts"] = "saw"
    problems = Engine(build(broken), con=logs, check_keys=False).check().problems
    assert len(problems) == 1 and "column saw, read by table steps: union.resumed.ts" in problems[0]
    q = {"measures": ["lines"], "known_as_of": "2026-03-01"}
    whole = copy.deepcopy(RAW)
    whole["facts"]["steps"]["loaded_at"] = "ts"
    assert run(logs, q, whole) == [(3,)]
    apart = copy.deepcopy(RAW)
    apart["facts"]["finished"] = {"table": "finished", "date": "ts", "loaded_at": "ts"}
    apart["facts"]["started"]["loaded_at"] = "ts"
    with pytest.raises(QueryError, match="only started, finished have a load time"):
        run(logs, q, apart)
    apart["facts"]["resumed"]["loaded_at"] = "seen"
    assert run(logs, q, apart) == [(3,)]


def test_a_map_an_export_and_an_untrusted_document(logs):
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    logs.execute("CREATE OR REPLACE TABLE begun AS SELECT pid AS who, ts AS moment, job FROM started")
    q = {"measures": ["lines", "active"], "by": ["step", "job"], "as_of": "2026-03-31"}
    want = Engine(build(RAW), con=logs).run(q).rows
    mapped, reads = apply_map(RAW, {"started": "begun", "started.pid": "who", "started.ts": "moment"})
    assert Engine(build(mapped), con=logs).run(q).rows == want
    assert "steps" not in reads and set(reads["finished"]) == {"pid", "ts", "job", "minutes", "done"}
    exported = to_osi(RAW)
    assert any("steps" in n and "no form" in n for n in exported.notes) and "steps" not in [d["name"] for d in exported.document["datasets"]]
    assert Engine(build(from_osi(exported.document).model), con=logs).run(q).rows == want
    raw = copy.deepcopy(RAW)
    raw["tables"]["steps"]["union"]["parts"]["resumed"]["columns"]["job"] = "(SELECT content FROM read_text('secret'))"
    read = from_osi(to_osi(raw).document)
    assert "steps" not in read.model.get("tables", {}) and "steps" not in read.model["facts"] and any("steps" in n and "left out" in n for n in read.notes)


def test_compiles_for_every_database():
    """SQL for each of the seven databases, no database needed; the empty column takes its type from the log that has it."""
    for dialect in DIALECTS:
        for raw in (RAW, grouped()):
            sql = Engine(build(raw), dialect=dialect).compile({"measures": ["lines@D2", "active", "minutes", "after_break", "typical"], "by": ["cohort_month", "step"],
                                                               "totals": True, "as_of": "2026-03-31"}).sql
            assert "UNION ALL" in sql.upper() and "1 = 0" in sql, dialect


@pytest.mark.parametrize("change, says", [
    (("column", "job"), "job is written twice"),
    (("columns", None), "columns lists the columns of the table"),
    (("parts", {"started": {}}), "two or more"),
    (("parts", {"started": {"columns": {"minutes": None}}, "resumed": {"columns": {"minutes": None}}}), "no part has a value of minutes"),
    (("parts", {"started": {"columns": {"minuts": None}}, "resumed": {}}), "did you mean minutes?"),
    (("parts", {"started": {"columns": {"job": "resumed.job_name"}}, "resumed": {}}), "reads only its own table started"),
    (("parts", {"started": {"table": "steps"}, "resumed": {}}), "made of itself"),
    (("columns", ["pid", "ts", "minutes"]), "job is no column of steps, a union of tables"),
])
def test_refused_when_the_model_is_loaded(change, says):
    raw = copy.deepcopy(RAW)
    raw["tables"]["steps"]["union"][change[0]] = change[1]
    if says.startswith("job is no"):
        for p in raw["tables"]["steps"]["union"]["parts"].values():
            p.get("columns", {}).pop("job", None)
    with pytest.raises(ModelError, match=says.replace("(", r"\(").replace("?", r"\?")):
        build(raw)


@pytest.mark.parametrize("key, value", [("source", "raw.steps"), ("zoned", ["ts"]), ("missing", {"minutes": [5]}), ("table", "started")])
def test_what_a_union_cannot_have(key, value):
    raw = copy.deepcopy(RAW)
    raw["tables"]["steps"][key] = value
    with pytest.raises(ModelError, match=f"`{key}` does not go with `union`"):
        build(raw)
