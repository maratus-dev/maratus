"""Sessions of a fact's rows (`sessions: {visit: 30 minutes}`): counted by hand from the eleven rows below; the plausible wrong
answer beside each number differs."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, build

D = dt.date
# User a: 10:00, 10:30 (exactly the pause: one visit), 11:00:01 (a second more: the next one), twice at that moment; then 23:50 and
# 00:10 over midnight between two months, and 00:15. User b: at 10:10, inside a's visit, and at 10:35, whose rows alone are 25
# minutes apart. One row without a user, one of b without a date. The rows are stored out of order.
HITS = """CREATE TABLE hits AS SELECT * FROM (VALUES
    (1, 'a', TIMESTAMP '2026-03-31 10:30:00', 'cart',  0),
    (2, 'a', TIMESTAMP '2026-03-31 10:00:00', 'ad',    0),
    (3, 'b', TIMESTAMP '2026-03-31 10:35:00', 'buy',  50),
    (4, 'a', TIMESTAMP '2026-03-31 11:00:01', 'home',  0),
    (5, 'a', TIMESTAMP '2026-03-31 11:00:01', 'buy',  20),
    (6, 'b', TIMESTAMP '2026-03-31 10:10:00', 'home',  0),
    (7, 'a', TIMESTAMP '2026-04-01 00:10:00', 'buy',  30),
    (8, 'a', TIMESTAMP '2026-03-31 23:50:00', 'ad',    0),
    (9, 'a', TIMESTAMP '2026-04-01 00:15:00', 'home',  0),
    (10, NULL, TIMESTAMP '2026-03-31 10:00:00', 'home', 0),
    (11, 'b', NULL, 'home', 0)) t(id, who, ts, page, paid)"""
RAW = {
    "tables": {"visits": {"groups": {"of": "hits", "per": "visit", "order": ["ts", "id"], "columns": {
        "started": {"agg": "min", "expr": "ts"}, "ended": {"agg": "max", "expr": "ts"}, "landing": {"agg": "first", "expr": "page"},
        "hits": {"agg": "count"}, "paid": {"agg": "sum"}, "visitor": {"agg": "min", "expr": "who"}}}}},
    "facts": {"hits": {"table": "hits", "date": "ts", "sessions": {"visit": {"pause": "30 minutes", "per": "who"}}, "joins": {"visits": "visit"}},
              "visits": {"table": "visits", "date": "started"}},
    "dimensions": {"landing": {"table": "visits"}, "page": {"table": "hits"}, "visit": {"table": "hits"}},
    "measures": {"lines": {"fact": "hits", "agg": "count"}, "seen": {"fact": "hits", "agg": "count_distinct", "expr": "visit"},
                 "paid": {"fact": "hits", "agg": "sum", "expr": "paid"}, "visits": {"fact": "visits", "agg": "count"},
                 "minutes": {"fact": "visits", "agg": "avg", "expr": "date_diff('minute', started, ended)"},
                 "bought": {"fact": "visits", "agg": "count", "where": "paid > 0"}},
}
DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(HITS)
    return con


def keys(raw: dict, con, order: str = "id") -> dict:
    """The row's id -> the key of its session, as the engine's table has it."""
    from maratus.derived import standing
    from maratus.dialect import DuckDB
    return dict(con.execute(DuckDB().finish(f"SELECT x.{order}, x.visit FROM {standing(build(raw), 'hits', None, DuckDB())} AS x")).fetchall())


def with_visit(**spec) -> dict:
    raw = copy.deepcopy(RAW)
    raw["facts"]["hits"]["sessions"]["visit"] |= spec
    return raw


def test_the_sessions_counted_by_hand(con):
    """Exactly 30 minutes is one session (a pause of `<` makes four of a's first five rows), a second more is another; two rows of
    one moment are in one; midnight cuts none unless asked, and then the 1 April rows are a#4."""
    want = {1: "a#1", 2: "a#1", 3: "b#1", 4: "a#2", 5: "a#2", 6: "b#1", 7: "a#3", 8: "a#3", 9: "a#3", 10: None, 11: None}
    assert keys(RAW, con) == want
    assert keys(with_visit(cut="day"), con) == {**want, 7: "a#4", 9: "a#4"}
    assert keys(with_visit(pause="29 minutes"), con)[1] == "a#2"
    assert set(keys(with_visit(pause="1 day"), con).values()) == {"a#1", "b#1", None}


def test_a_request_never_cuts_a_session(con):
    """The visit over midnight is in both months by its rows (3 + 1, and 4 in all, not 5), in March by its start; April alone reads
    the landing page of the whole visit, `ad`, not `buy`, the first page of April; a filter leaves the sessions as they are."""
    engine = Engine(build(RAW), con=con)

    def run(**q):
        return [tuple(r) for r in engine.run({"as_of": "2026-04-30", **q}).rows]
    march, april = D(2026, 3, 1), D(2026, 4, 1)
    assert run(measures=["seen", "visits"], by=["month"], period=["2026-03-01", "2026-04-30"]) == [(march, 4, 4), (april, 1, 0)]
    assert run(measures=["seen", "visits", "bought", "minutes"]) == [(4, 4, 3, 20.0)]
    assert run(measures=["paid"], by=["landing"], period=["2026-04-01", "2026-04-30"]) == [("ad", 30)]
    assert run(measures=["paid"], by=["landing"]) == [("ad", 30), ("home", 70), (None, 0)]
    assert run(measures=["seen", "lines"], filters={"page": ["buy"]}) == [(3, 3)]
    assert run(measures=["lines"], filters={"visit": ["a#3"]}) == [(3,)]
    assert run(measures=["lines"], by=["visit"]) == [("a#1", 2), ("a#2", 2), ("a#3", 3), ("b#1", 2), (None, 2)]
    # as of the last day of March: the visit's rows of April are not known yet, its number is the same
    assert run(measures=["seen", "visits", "bought", "minutes"], as_of="2026-03-31") == [(4, 4, 2, 13.75)]


def test_a_row_without_its_time_is_at_midnight():
    """The fact has a day and a clock: the row without its clock is at the midnight of its day, as in every window, 20 minutes after
    the row of 23:40 (by the clock alone it would be in no session); a row without a day is in none, whatever its clock."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE hits AS SELECT * FROM (VALUES (1, 'a', DATE '2026-03-01', TIMESTAMP '2026-03-01 23:40:00'), (2, 'a', DATE '2026-03-02', NULL),
                   (3, 'a', DATE '2026-03-02', TIMESTAMP '2026-03-02 09:00:00'), (4, 'a', NULL, TIMESTAMP '2026-03-02 09:10:00')) t(id, who, day, clock)""")
    raw = {"facts": {"hits": {"table": "hits", "date": "day", "time": "clock", "entity": "who", "sessions": {"visit": "30 minutes"}}},
           "entity": {"table": "people", "key": "who"}, "measures": {"seen": {"fact": "hits", "agg": "count_distinct", "expr": "visit"}}}
    assert keys(raw, con) == {1: "a#1", 2: "a#1", 3: "a#2", 4: None}
    raw["facts"]["hits"]["sessions"] = {"visit": {"pause": "30 minutes", "cut": "day"}}
    assert keys(raw, con) == {1: "a#1", 2: "a#2", 3: "a#3", 4: None}


def test_a_pause_of_instants_is_the_time_that_passed():
    """In Berlin the clocks go back at 03:00 on 25 October: 00:50 and 01:10 in UTC are 02:50 and 02:10 on the wall, 20 minutes apart (by the
    wall the second is first), and in March 00:50 and 01:10 are 01:50 and 03:10, not 80 minutes. `cut` is at the midnight of the zone."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE hits AS SELECT * FROM (VALUES (1, 'a', TIMESTAMPTZ '2026-10-25 00:50:00+00'), (2, 'a', TIMESTAMPTZ '2026-10-25 01:10:00+00'),
                   (3, 'a', TIMESTAMPTZ '2026-03-29 00:50:00+00'), (4, 'a', TIMESTAMPTZ '2026-03-29 01:10:00+00'),
                   (5, 'a', TIMESTAMPTZ '2026-12-01 22:50:00+00'), (6, 'a', TIMESTAMPTZ '2026-12-01 23:10:00+00'),
                   (7, 'a', TIMESTAMPTZ '2026-10-25 01:35:00+00')) t(id, who, ts)""")
    raw = {"timezone": "Europe/Berlin", "tables": {"hits": {"zoned": ["ts"]}},
           "facts": {"hits": {"table": "hits", "date": "ts", "sessions": {"visit": {"pause": "30 minutes", "per": "who"}}}},
           "measures": {"seen": {"fact": "hits", "agg": "count_distinct", "expr": "visit"}}}
    want = {3: "a#1", 4: "a#1", 1: "a#2", 2: "a#2", 7: "a#2", 5: "a#3", 6: "a#3"}
    assert keys(raw, con) == want
    raw["facts"]["hits"]["sessions"]["visit"]["cut"] = "day"
    assert keys(raw, con) == {**want, 6: "a#4"}
    for q in ({"measures": ["seen"], "by": ["month"]}, {"measures": ["seen"], "timezone": "UTC"}):
        q["as_of"] = "2026-12-31"
        model = build(raw)
        assert [tuple(r) for r in Engine(model, con=con).run(q).rows] == Evaluator(with_roles(model), con).answer(q)


REQUESTS = [
    {"measures": ["seen", "visits", "bought", "lines"], "by": ["month"], "totals": True},
    {"measures": ["lines", "seen"], "by": ["landing", "page"]},
    {"measures": ["paid", "minutes"], "by": ["landing"], "filters": {"page": ["buy", "home"]}},
    {"measures": ["seen", "visits"], "by": ["day"], "period": ["2026-03-31", "2026-04-01"], "fill": True},
    {"measures": ["lines"], "by": ["visit"]},
]


@pytest.mark.parametrize("cut", [None, "day"])
def test_the_reference_agrees(con, cut):
    """The reference makes the sessions row by row; as of the day before the last rows and after them."""
    model = build(with_visit(cut=cut))
    for q in REQUESTS:
        for as_of in ("2026-03-31", "2026-04-30"):
            got = Engine(model, con=con).run({**q, "as_of": as_of}).rows
            want = Evaluator(with_roles(model), con).answer({**q, "as_of": as_of})
            assert [r[:len(w)] for r, w in zip(got, want, strict=True)] == want, (q, as_of)


def entity_model() -> dict:
    """The same hits of users of a table, two facts on the one table, sessions by the entity, a step of a funnel per visit."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["users"] = {"key": "who"}
    raw["entity"] = {"table": "users", "key": "who", "anchor": "born"}
    raw["facts"]["hits"] = {"table": "hits", "date": "ts", "time": "ts", "entity": "who", "sessions": {"visit": "30 minutes"}, "joins": {"visits": "visit"}}
    raw["facts"]["sales"] = {"table": "hits", "date": "ts", "entity": "who"}
    raw["measures"]["buying"] = {"fact": "sales", "agg": "count_distinct", "expr": "visit", "where": "paid > 0"}
    raw["funnels"] = {"way": {"fact": "hits", "per": "of_visit", "within": "1 day", "steps": {"came": "page = 'ad'", "paid": "page = 'buy'"}}}
    raw["dimensions"]["of_visit"] = {"table": "visits", "expr": "visit"}
    return raw


def test_what_else_reads_the_table(con):
    """Another fact on the table reads the column too; a funnel per visit (two came by an ad, one of them paid); an experiment, which
    leaves out the rows before the exposure, not the start of the visit they are in; a feature table, `check`, a table with the name taken."""
    con.execute("CREATE OR REPLACE TABLE users AS SELECT * FROM (VALUES ('a', DATE '2026-03-01'), ('b', DATE '2026-03-02')) t(who, born)")
    con.execute("CREATE OR REPLACE TABLE shown AS SELECT * FROM (VALUES ('a', 'new', TIMESTAMP '2026-03-31 10:15:00'), ('b', 'old', TIMESTAMP '2026-03-31 10:00:00')) t(who, variant, ts)")
    raw = entity_model()
    raw["experiments"] = {"trial": {"table": "shown", "entity": "who", "variant": "variant", "exposed": "ts", "control": "old", "split": {"new": 0.5, "old": 0.5}}}
    engine = Engine(build(raw), con=con)
    assert [tuple(r) for r in engine.run({"measures": ["buying", "seen", "way.came", "way.paid"], "as_of": "2026-04-30"}).rows] == [(3, 4, 2, 1)]
    by_visit = engine.run({"experiment": "trial", "measures": ["lines"], "by": ["trial", "landing"], "as_of": "2026-04-30"}).rows
    assert {(r[0], r[1]) for r in by_visit} >= {("new", "ad"), ("new", "home"), ("old", "home")} and ("new", "cart") not in {(r[0], r[1]) for r in by_visit}
    assert [tuple(r) for r in engine.features({"measures": ["seen"]}, ["2026-03-31", "2026-04-30"]).rows] == [
        (day, who, n) for day in (D(2026, 3, 31), D(2026, 4, 30)) for who, n in (("a", 3), ("b", 1), (None, 0))]
    assert engine.check().problems == ()
    con.execute("CREATE OR REPLACE TABLE named AS SELECT *, 'x' AS visit FROM hits")
    raw = copy.deepcopy(RAW)
    raw["tables"]["hits"] = {"source": "named"}
    taken = Engine(build(raw), con=con)
    assert any("has a column of that name" in p for p in taken.check().problems)
    assert taken.run({"measures": ["seen"], "as_of": "2026-04-30"}).rows[0][0] == 4       # the model's sessions, not the table's one x


def test_sessions_over_a_union_and_of_the_rows_known_by_a_moment(con):
    """User a is on the web at 10:00 and 10:45 and in the app at 10:20: one visit of the two logs together (3 by each log alone). By what
    was loaded by the 2nd the app's row is not known, and the web's two rows are two visits."""
    con.execute("CREATE OR REPLACE TABLE web AS SELECT * FROM (VALUES ('a', TIMESTAMP '2026-03-01 10:00:00', DATE '2026-03-01'), ('a', TIMESTAMP '2026-03-01 10:45:00', DATE '2026-03-01')) t(who, ts, came)")
    con.execute("CREATE OR REPLACE TABLE app AS SELECT * FROM (VALUES ('a', TIMESTAMP '2026-03-01 10:20:00', DATE '2026-03-05')) t(person, ts, came)")
    raw = {"tables": {"logs": {"union": {"columns": ["who", "ts", "came"], "parts": {"web": {}, "app": {"columns": {"who": "person"}}}}},
                      "visits": {"groups": {"of": "logs", "per": "visit", "columns": {"started": {"agg": "min", "expr": "ts"}, "logs": {"agg": "count_distinct", "expr": "source"}}}}},
           "facts": {"logs": {"table": "logs", "date": "ts", "loaded_at": "came", "sessions": {"visit": {"pause": "30 minutes", "per": "who"}}, "joins": {"visits": "visit"}},
                     "visits": {"table": "visits", "date": "started"}},
           "dimensions": {"source": {"table": "logs"}, "logs_seen": {"table": "visits", "expr": "logs"}},
           "measures": {"seen": {"fact": "logs", "agg": "count_distinct", "expr": "visit"}, "visits": {"fact": "visits", "agg": "count"}}}
    model = build(raw)
    engine = Engine(model, con=con)
    q = {"measures": ["seen", "visits"], "as_of": "2026-03-31"}
    assert [tuple(r) for r in engine.run(q).rows] == [(1, 1)] == Evaluator(with_roles(model), con).answer(q)
    assert [tuple(r) for r in engine.run({"measures": ["seen"], "by": ["source", "logs_seen"], "as_of": "2026-03-31"}).rows] == [("app", 2, 1), ("web", 2, 1)]
    assert [tuple(r) for r in engine.run({**q, "known_as_of": "2026-03-02"}).rows] == [(2, 2)]
    assert engine.check().problems == ()
    raw["facts"]["logs"]["sessions"] = {"came": {"pause": "30 minutes", "per": "who"}}
    with pytest.raises(ModelError, match="came is a column of"):
        build(raw)


def test_a_map_and_an_export(con):
    """On a log with other names the same answer; exported, what reads a session goes with this library's extension."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    con.execute("CREATE OR REPLACE TABLE clicks AS SELECT * RENAME (who AS person, ts AS moment) FROM hits")
    q = {"measures": ["seen", "bought"], "by": ["landing"], "as_of": "2026-04-30"}
    want = Engine(build(RAW), con=con).run(q).rows
    mapped, reads = apply_map(copy.deepcopy(RAW), {"hits": "clicks", "hits.who": "person", "hits.ts": "moment"})
    assert Engine(build(mapped), con=con).run(q).rows == want
    assert "visit" not in reads.get("hits", reads.get("clicks", []))
    exported = to_osi(copy.deepcopy(RAW))
    assert any("session" in n for n in exported.notes)
    assert Engine(build(from_osi(exported.document).model), con=con).run(q).rows == want


def test_compiles_for_every_database():
    for dialect in DIALECTS:
        sql = Engine(build(with_visit(cut="day")), dialect=dialect).compile({"measures": ["seen", "bought", "minutes"], "by": ["month", "landing"], "as_of": "2026-04-30"}).sql
        assert "PARTITION BY" in sql.upper(), dialect


@pytest.mark.parametrize("change, says", [
    ({"sessions": {"visit": "half an hour"}}, "pause is required"),
    ({"sessions": {"visit": "30 minutes"}}, "per names the column"),
    ({"sessions": {"visit": {"pause": "30 minutes", "per": "who", "cut": "week"}}}, "cut: day ends a session at midnight"),
    ({"sessions": {"who": {"pause": "30 minutes", "per": "who"}}}, "give them another name"),
    ({"date": None}, "the fact has no `date`"),
    ({"versions": {"version": "id", "per": "who"}}, "every version"),
])
def test_refused_when_the_model_is_loaded(change, says):
    raw = copy.deepcopy(RAW)
    raw["facts"]["hits"] |= change
    with pytest.raises(ModelError, match=says):
        build(raw)


def test_a_code_of_no_user_is_refused_as_a_user():
    """Guests written as `-` would be one user with one long visit."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["hits"] = {"missing": {"who": ["-"]}}
    with pytest.raises(ModelError, match="missing.who"):
        build(raw)
