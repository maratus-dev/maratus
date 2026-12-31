"""Notes that were not said where the data makes them true, or said where it does not: each case a few rows counted by hand."""
from __future__ import annotations

import copy
from typing import Any

import duckdb
import pytest

from maratus import Engine, build


def told(engine: Engine, code: str, **request: Any) -> list[str]:
    return [str(n) for n in engine.run(request).notes if getattr(n, "code", None) == code]


def engine_of(sql: str, model: dict[str, Any]) -> Engine:
    con = duckdb.connect()
    con.execute(sql)
    return Engine(build(copy.deepcopy(model)), con=con)


# --- the type of a union's column is the type in each of its parts ---

CLICKS = """CREATE TABLE web AS SELECT * FROM (VALUES ('a', TIMESTAMP '2026-03-01 10:00:00'), ('a', TIMESTAMP '2026-03-01 10:10:00'), ('a', TIMESTAMP '2026-03-01 23:00:00')) t(who, ts);
CREATE TABLE desk AS SELECT * FROM (VALUES ('a', {day}), ('a', {next})) t(who, ts)"""
HITS: dict[str, Any] = {
    "tables": {"hits": {"union": {"column": "src", "columns": ["who", "ts"], "parts": {"web": {}, "desk": {}}}}},
    "facts": {"hits": {"table": "hits", "date": "ts", "sessions": {"visit": {"pause": "30 minutes", "per": "who"}}}},
    "dimensions": {"src": {"table": "hits"}}, "measures": {"visits": {"fact": "hits", "agg": "count_distinct", "expr": "visit"}, "hits": {"fact": "hits", "agg": "count"}}}
MARCH = {"as_of": "2026-03-31"}


def test_sessions_over_a_union_with_a_part_of_days():
    """The web's rows are two visits (10:00 with 10:10, then 23:00). The desk's two rows are days, 1 and 2 March: read as midnight they make two visits more, 4 in
    all, and the answer says which part has no time. With times in both parts (the desk's at 10:20 and on the 2nd at 09:00) it is 3 and nothing to say."""
    days = engine_of(CLICKS.format(day="DATE '2026-03-01'", next="DATE '2026-03-02'"), HITS)
    assert days.run({"measures": ["visits"], **MARCH}).rows == ((4,),)
    (said,) = told(days, "COLUMN_TYPE", measures=["visits"], **MARCH)
    assert said.startswith("hits.ts in the part desk, whose pauses make the sessions visit of hits, is DATE") and "one moment, its midnight" in said
    assert not told(days, "COLUMN_TYPE", measures=["hits"], **MARCH), "no session is read"
    times = engine_of(CLICKS.format(day="TIMESTAMP '2026-03-01 10:20:00'", next="TIMESTAMP '2026-03-02 09:00:00'"), HITS)
    assert times.run({"measures": ["visits"], **MARCH}).rows == ((3,),) and not told(times, "COLUMN_TYPE", measures=["visits"], **MARCH)


@pytest.mark.parametrize("parts, date", [({"web": {}, "desk": {"columns": {"ts": "CAST(ts AS DATE)"}}}, "ts"), ({"web": {}, "desk": {}}, "CAST(ts AS DATE)")])
def test_a_day_the_model_makes_of_a_time(parts, date):
    """The time cast to a day, in one part or in the fact's own date: the same sessions of midnights as a column of days."""
    raw = copy.deepcopy(HITS)
    raw["tables"]["hits"]["union"]["parts"], raw["facts"]["hits"]["date"] = parts, date
    engine = engine_of(CLICKS.format(day="TIMESTAMP '2026-03-01 10:20:00'", next="TIMESTAMP '2026-03-02 09:00:00'"), raw)
    assert len(told(engine, "COLUMN_TYPE", measures=["visits"], **MARCH)) == 1


def test_a_part_that_keeps_its_date_or_its_number_as_text():
    """The desk writes the day and the amount as text: DuckDB makes the whole column text of them. Each is told with the part it is in."""
    sql = """CREATE TABLE web AS SELECT 'a' AS who, DATE '2026-03-01' AS ts, 5.0 AS amount; CREATE TABLE desk AS SELECT 'a' AS who, '2026-03-02' AS ts, '7' AS amount"""
    raw = {"tables": {"hits": {"union": {"column": "src", "columns": ["who", "ts", "amount"], "parts": {"web": {}, "desk": {}}}}},
           "facts": {"hits": {"table": "hits", "date": "ts"}}, "measures": {"total": {"fact": "hits", "agg": "sum", "expr": "amount"}}}
    engine = engine_of(sql, raw)
    from maratus.data_notes import type_notes
    assert engine.profile is not None
    said = [str(n) for n in type_notes(engine.model, engine.profile, ["hits"])]
    assert [s.split(":")[0] for s in said] == ["hits.ts in the part desk, the date of hits, is VARCHAR", "hits.amount in the part desk, summed by total, is VARCHAR"]


# --- rows of one moment that nothing orders ---

SEEN = """CREATE TABLE w AS SELECT * FROM (VALUES {rows}, ('a', TIMESTAMP '2026-03-02 10:00:00', 3, 30), ('b', TIMESTAMP '2026-03-01 10:00:00', 8, 40)) t(who, ts, v, id);
CREATE TABLE ppl AS SELECT * FROM (VALUES ('a', DATE '2026-01-01'), ('b', DATE '2026-01-01')) t(id, born)"""
TWO = [f"('a', TIMESTAMP '2026-03-01 10:00:00', {v}, {i})" for v, i in ((1, 10), (2, 20))]
WALKS: dict[str, Any] = {
    "entity": {"table": "ppl", "key": "id", "anchor": "born"},
    "facts": {"w": {"date": "ts", "entity": "who", "previous": {"before": "v"}, "row_number": {"nth": "who"}}, "held": {"table": "w", "from": "ts", "until_next": "who"}},
    "dimensions": {"before": {"table": "w"}, "v": {"table": "w"}},
    "measures": {"seen": {"fact": "w", "agg": "count"}, "first_v": {"fact": "w", "agg": "sum", "expr": "v", "where": "nth = 1"}, "gained": {"fact": "w", "agg": "sum", "expr": "v - before"},
                 "level": {"fact": "held", "agg": "sum", "expr": "v", "read": "closing"}, "begun": {"fact": "held", "agg": "count", "read": "started"}}}


@pytest.mark.parametrize("measure, said", [("first_v", "nth is read"), ("gained", "before is read"), ("level", "the end of a row (until_next: who) is read")])
def test_two_rows_of_one_moment_that_nothing_orders(measure, said):
    """Two rows of a at 10:00, v 1 and 2: the first is either of them, so the v of the first rows (b's is 8) is 9 or 10 by the order of storing. The answer
    says there are 2 such rows. With `ties: id` the first is the one of id 10 however they are stored: 1 + 8 = 9, and nothing to say."""
    answers = set()
    for rows in (TWO, TWO[::-1]):
        engine = engine_of(SEEN.format(rows=", ".join(rows)), WALKS)
        day = {"as_of": "2026-03-01"} if measure == "level" else MARCH
        answers.add(engine.run({"measures": [measure], **day}).rows)
        (note,) = told(engine, "ROWS_UNORDERED", measures=[measure], **day)
        assert ": 2 rows of all its history are at the same moment as another row of the same who" in note and said in note
        assert not told(engine, "ROWS_UNORDERED", measures=["seen", "begun"], **day), "no order is read"
        raw = copy.deepcopy(WALKS)
        for f in ("w", "held"):
            raw["facts"][f]["ties"] = "id"
        ordered = engine_of(SEEN.format(rows=", ".join(rows)), raw)
        assert not told(ordered, "ROWS_UNORDERED", measures=[measure], **day)
        assert ordered.run({"measures": [measure], **day}).rows == (({"first_v": 9, "gained": 2, "level": 10}[measure],),)
    if measure == "first_v":
        assert answers == {((9,),), ((10,),)}, "the number follows the order of storing"


def test_a_number_among_the_rows_that_fit_and_a_check_not_made():
    """Numbered among the rows of v above 1 one row of the two is left, so nothing is unordered; and a profile that read the catalog alone does not know."""
    raw = copy.deepcopy(WALKS)
    raw["facts"]["w"]["row_number"] = {"nth": {"per": "who", "where": "v > 1"}}
    sql = SEEN.format(rows=", ".join(TWO))
    fitting = engine_of(sql, raw)
    assert fitting.run({"measures": ["first_v"], **MARCH}).rows == ((10,),) and not told(fitting, "ROWS_UNORDERED", measures=["first_v"], **MARCH)
    con = duckdb.connect()
    con.execute(sql)
    unread = Engine(build(copy.deepcopy(WALKS)), con=con, profile_seconds=0)
    assert any("did not count the rows at one moment of w by who" in n for n in told(unread, "PROFILE_NOT_CHECKED", measures=["first_v"], **MARCH))
    assert not any("one moment" in n for n in told(unread, "PROFILE_NOT_CHECKED", measures=["seen"], **MARCH))


# --- a filter value in no row a column is made of ---

@pytest.fixture(scope="module")
def incidents():
    """The log of test_groups with a fact of changes over it, the state in force, and the first and the last state of a number."""
    from test_groups import LOG, RAW
    raw = copy.deepcopy(RAW)
    raw["facts"]["log"] |= {"entity": "number", "ties": "version"}
    raw["entity"] = {"table": "numbers", "key": "id"}
    raw["facts"]["moves"] = {"changes": {"of": "log", "key": "number", "value": "state"}}
    raw["dimensions"] |= {"any_state": {"table": "incidents", "expr": "coalesce(state, 'never said')"}, "both": {"table": "incidents", "expr": "state || opened_as"},
                          "moved_to": {"table": "moves", "expr": "state"}, "state_then": {"fact": "moves", "expr": "state"}, "came_as": {"fact": "log", "expr": "state", "take": "first"}}
    raw["measures"]["moves"] = {"fact": "moves", "agg": "count", "read": "started"}
    return engine_of(LOG + "; CREATE TABLE numbers AS SELECT * FROM (VALUES (1), (2), (3), (4)) n(id)", raw)


@pytest.mark.parametrize("dimension, measure, good", [("state", "lines", 0), ("any_state", "lines", 0), ("moved_to", "moves", 1), ("state_then", "lines", 1), ("came_as", "lines", 0)])
def test_a_misspelt_value_of_a_column_the_engine_makes(incidents, dimension, measure, good):
    """`Resolvd` is in no row of the log, so in none of its groups, its changes or its states in force: 0, and the note. `closed` is 'Closed' in the log and the note
    says so. `Closed` is there: no note. As of 5 March the log has no Closed yet (20 March), and it is told of as in no row up to then."""
    def ask(value: str, as_of: str = "2026-03-31") -> tuple[Any, list[str]]:
        request = {"measures": [measure], "filters": {dimension: [value]}, "as_of": as_of}
        return incidents.run(request).rows[0][0], told(incidents, "FILTER_MATCHED_NOTHING", **request)
    number, (said,) = ask("Resolvd")
    assert number == 0 and said.startswith(f"{dimension}: the filter value 'Resolvd' is in no row of ") and "so every measure it cuts is 0 or empty" in said
    number, (said,) = ask("closed")
    assert number == 0 and "the data writes it 'Closed'" in said
    assert ask("Closed")[1] == [] and ask("Closed")[0] >= good
    assert len(ask("Closed", "2026-03-05")[1]) == 1


def test_a_value_of_a_row_that_no_group_has_is_a_true_zero(incidents):
    """Incident 1 was Resolved on 3 March and is Active on the 31st; 3 is Closed: no incident is Resolved, and the value is not misspelt. 'never said' is what the
    dimension gives a group without a state, so it is no misspelling either; a dimension of two columns is not looked for."""
    for filters in ({"state": ["Resolved"]}, {"any_state": ["never said"]}, {"both": ["nothing of the sort"]}, {"state": ["Closed", "New", "Active", "Resolved"]}):
        assert not told(incidents, "FILTER_MATCHED_NOTHING", measures=["lines"], filters=filters, as_of="2026-03-31"), filters
    (said,) = told(incidents, "FILTER_MATCHED_NOTHING", measures=["lines"], filters={"state": {"not": ["Cancelled"]}}, as_of="2026-03-31")
    assert "of `not` is in no row" in said and "leaves out no row" in said


def test_a_state_is_looked_for_in_the_rows_before_the_period():
    """The plan 'pro' was taken on 1 January and is in force at the hit of 10 March: 1 hit, though no row of plans is of March."""
    engine = engine_of("CREATE TABLE plans AS SELECT 1 AS who, DATE '2026-01-01' AS since, 'pro' AS plan; CREATE TABLE people AS SELECT 1 AS id; "
                       "CREATE TABLE hits AS SELECT 1 AS who, DATE '2026-03-10' AS day",
                       {"entity": {"table": "people", "key": "id"}, "facts": {"plans": {"from": "since", "until_next": "who", "entity": "who"}, "hits": {"date": "day", "entity": "who"}},
                        "dimensions": {"plan_then": {"fact": "plans", "expr": "plan"}}, "measures": {"hits": {"fact": "hits", "agg": "count"}}})
    march = {"measures": ["hits"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-31"}
    assert engine.run({**march, "filters": {"plan_then": ["pro"]}}).rows == ((1,),) and not told(engine, "FILTER_MATCHED_NOTHING", filters={"plan_then": ["pro"]}, **march)
    assert len(told(engine, "FILTER_MATCHED_NOTHING", filters={"plan_then": ["Pro"]}, **march)) == 1


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"])
def test_the_rows_a_column_is_made_of_are_read_on_every_database(incidents, dialect):
    """The look into the log is written for each: beside the answer, once per dimension, the groups made no second time."""
    engine = Engine(incidents.model, dialect=dialect)
    for dimension in ("state", "any_state", "state_then", "came_as"):
        compiled = engine.compile({"measures": ["lines"], "filters": {dimension: ["Resolvd"]}, "as_of": "2026-03-31"})
        assert compiled.probe is not None and compiled.probe.sql.upper().count("GROUP BY") == compiled.sql.upper().count("GROUP BY") + 1


# --- an experiment none of whose units is counted ---

TRIAL: dict[str, Any] = {
    "entity": {"table": "users", "key": "id", "anchor": "born"}, "facts": {"o": {"date": "day", "entity": "who"}}, "measures": {"x": {"fact": "o", "agg": "sum", "expr": "x"}},
    "experiments": {"t": {"table": "exposed", "entity": "who", "exposed": "day", "variant": "arm", "split": {"a": 0.5, "b": 0.5}, "control": "a"}}}


@pytest.mark.parametrize("exposed, units, unknown, mixed", [
    ([(101, "a"), (102, "b"), (103, "a")], [], 3, 0),                  # the visitors' ids, not the users'
    ([(1, "a"), (1, "b"), (2, "a"), (2, "b")], [], 0, 2),              # both users saw both
    ([(1, "a"), (1, "b"), (101, "a")], [], 1, 1),
    ([(1, "a"), (2, "b"), (101, "a"), (102, "a"), (102, "b")], [("a", 1), ("b", 1)], 1, 1)])      # and each is said once where there are rows
def test_units_no_variant_counts_are_told_without_a_row(exposed, units, unknown, mixed):
    """An experiment whose units are all unknown to the entity table, or all in two variants, has no row; how many there are is said all the same."""
    rows = ", ".join(f"({who}, '{arm}', DATE '2026-02-01')" for who, arm in exposed)
    engine = engine_of("CREATE TABLE users AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01')) t(id, born); "
                       f"CREATE TABLE exposed AS SELECT * FROM (VALUES {rows}) t(who, arm, day); CREATE TABLE o AS SELECT 1 AS who, DATE '2026-02-03' AS day, 10.0 AS x", TRIAL)
    for more in ({}, {"measures": ["x", "x@D7"]}):
        request = {"experiment": "t", "measures": ["x"], "as_of": "2026-02-28", **more}
        assert [r[:2] for r in engine.run(request).rows] == units
        assert [s.split(" units")[0] for s in told(engine, "UNITS_UNKNOWN", **request)] == ([f"t: {unknown}"] if unknown else [])
        assert [s.split(" units")[0] for s in told(engine, "VARIANTS_MIXED", **request)] == ([f"t: {mixed}"] if mixed else [])
    for dialect in ("clickhouse", "trino", "mssql", "oracle", "postgres"):
        assert Engine(engine.model, dialect=dialect).compile({"experiment": "t", "measures": ["x"], "as_of": "2026-02-28"}).probe is not None


# --- rows a trim does not rank, said where the answer has some ---

GUESTS: dict[str, Any] = {
    "entity": {"table": "people", "key": "id", "anchor": "born"}, "facts": {"o": {"date": "day", "entity": "who"}}, "dimensions": {"k": {"table": "o"}, "z": {"table": "o"}},
    "measures": {"x": {"fact": "o", "agg": "sum", "expr": "x"}},
    "modifiers": {"notop": {"trim": {"measure": "x", "drop_largest": 1}}, "notop_k": {"trim": {"measure": "x", "per": "k", "drop_largest": 1}},
                  "known": {"trim": {"measure": "x", "drop_largest": 1, "unranked": "drop"}}, "capped": {"cap": {"measure": "x", "quantile": 0.5}}}}
SALES = """CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-01')) t(id, born);
CREATE TABLE o AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 5.0, 'a', 'u'), (2, DATE '2026-01-06', 6.0, 'b', 'u'), (3, DATE '2026-01-07', 7.0, 'c', 'v'),
                                        (NULL, DATE '2026-02-05', 2.0, NULL, 'v')) t(who, day, x, k, z)"""


def test_rows_not_ranked_are_told_where_the_answer_has_them():
    """The guest's sale is of February, and so is the one without a k. A trim over January ranks every row it reads: nothing to say. Over both months the guest's 2 stays
    whole beside 5 + 6, the largest (7) left out: 13, and the note. Left out by `unranked: drop`: 11, and the note as well."""
    engine = engine_of(SALES, GUESTS)
    january, both = {"period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28"}, {"period": ["2026-01-01", "2026-02-28"], "as_of": "2026-02-28"}
    for name, whole in (("notop", 13), ("notop_k", 13), ("known", 11)):
        for by in ([], ["z"]):
            assert not told(engine, "NOT_RANKED", measures=[f"x@{name}"], by=by, **january), (name, by)
            assert len(told(engine, "NOT_RANKED", measures=[f"x@{name}"], by=by, **both)) == 1, (name, by)
        assert engine.run({"measures": [f"x@{name}"], **both}).rows == ((whole,),)
        assert not told(engine, "NOT_RANKED", measures=[f"x@{name}"], filters={"z": ["u"]}, **both), "both are of the v's"
        assert "NOT_RANKED" in [n.code for n in engine.compile({"measures": [f"x@{name}"], **january}).notes], "a compiled statement does not know its rows"
    assert not told(engine, "NOT_RANKED", measures=["x@capped"], **january) and len(told(engine, "NOT_RANKED", measures=["x@capped"], **both)) == 1


def test_a_total_may_read_guests_the_breakdown_does_not():
    """By cohort the guest is in no row; the row of the total counts the guest's 2: the note stays there. In a fact without a guest it goes there too, by the profile."""
    engine = engine_of(SALES, GUESTS)
    request = {"measures": ["x@notop"], "by": ["cohort_month"], "as_of": "2026-02-28"}
    assert not told(engine, "NOT_RANKED", **request) and len(told(engine, "NOT_RANKED", totals=True, **request)) == 1
    none = engine_of(SALES + "; DELETE FROM o WHERE who IS NULL", GUESTS)
    assert not told(none, "NOT_RANKED", totals=True, **request)
    january = {"measures": ["x@notop"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28"}
    counts = [e.compile(january).probe.warned for e in (none, engine)]
    assert [[type(w).__name__ for w in ws].count("NotRanked") for ws in counts] == [0, 1], "nothing to count where the profile found no guest"


def test_rows_without_a_date_or_an_entity_are_said_to_be_of_the_whole_history():
    engine = engine_of(SALES + "; INSERT INTO o VALUES (1, NULL, 3.0, 'a', 'u')", GUESTS)
    january = {"period": ["2026-01-01", "2026-01-31"], "as_of": "2026-02-28", "measures": ["x@D7"]}
    for code in ("ROWS_WITHOUT_ENTITY", "ROWS_WITHOUT_DATE"):
        (said,) = told(engine, code, **january)
        assert ": 1 row has no " in said and "(by the data profile, over the whole history)" in said


# --- what an answer counts of its rows is counted with total rows too ---

SOLD = """CREATE TABLE people AS SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-01')) t(id, born);
CREATE TABLE o AS SELECT * FROM (VALUES (1, DATE '2026-01-05', 5.0, 'a', 'u'), (2, DATE '2026-01-06', 5.0, 'b', 'u'), (3, DATE '2026-01-07', 5.0, 'c', 'v'), (1, DATE '2026-01-08', 1.0, 'd', 'v'),
                                        (1, DATE '2026-01-08', 2.0, NULL, 'v')) t(who, day, x, k, z)"""


@pytest.fixture(scope="module")
def sold():
    raw = copy.deepcopy(GUESTS)
    raw["measures"] |= {"buyers": {"fact": "o", "agg": "count_distinct", "expr": "who"}, "buyer_days": {"agg": "sum", "of": "buyers", "per": "day"}, "best_k": {"agg": "max", "of": "x", "per": "k"}}
    return engine_of(SOLD, raw)


@pytest.mark.parametrize("request_, code, said", [
    # a, b and c sold 5 each: the first row is one of three
    ({"measures": ["x"], "by": ["k"], "sort": ["x", "desc"], "limit": 1}, "TIED_AT_CUT", "limit: 3 rows are equal in x where the first 1 end: 1 of them shown and 2 not, by the order of k"),
    # in u a and b sold 5 each, and the trim leaves the one of them out that comes first; in v c alone has 5
    ({"measures": ["x@notop_k"], "by": ["z"]}, "TIED_AT_CUT", "notop_k: 2 values of k have the same x as others at its cut in 1 of the 2 groups"),
    # the row of 2.0 has no k
    ({"measures": ["best_k"], "by": ["z"]}, "PER_EMPTY_LEFT_OUT", "best_k: the max is over the groups of k that have a value of it, and 1 row of o"),
    # buyers by day: 1 + 1 + 1 + 1 = 4, of three buyers
    ({"measures": ["buyer_days"]}, "DISTINCT_SUMMED", "buyer_days: 4, where buyers itself counts 3"),
    ({"measures": ["x@notop_k"], "by": ["z"]}, "NOT_RANKED", "x: the rows of o without a value of k are not ranked by notop_k")])
def test_the_notes_of_the_rows_stand_with_total_rows(sold, request_, code, said):
    """Each note is the same with the row of the totals beside the breakdown, and the rows of the breakdown are."""
    if request_["measures"] == ["buyer_days"]:
        request_ = {**request_, "by": ["month"]}
        said = said.replace("4,", "4 in the rows of the breakdown together,")
    alone = told(sold, code, **request_, as_of="2026-01-31")
    assert len(alone) == 1 and alone[0].startswith(said), alone
    for totals in ({"totals": True}, {"subtotals": True, "totals": True} if len(request_["by"]) > 1 else {"totals": True, "having": {request_["measures"][0]: {"gt": -1}}}):
        assert told(sold, code, **request_, as_of="2026-01-31", **totals) == alone
    plain, whole = (sold.run({**request_, "as_of": "2026-01-31", **more}).rows for more in ({}, {"totals": True}))
    assert [r[:-1] for r in whole if not r[-1]] == [*plain]


def test_a_limit_beside_totals_that_cuts_no_tie(sold):
    """Three rows of 5 shown whole, then 2 and 1: the cut after three falls between 5 and 2."""
    assert not told(sold, "TIED_AT_CUT", measures=["x"], by=["k"], sort=["x", "desc"], limit=3, totals=True, as_of="2026-01-31")
    assert sold.run({"measures": ["x"], "by": ["k"], "sort": ["x", "desc"], "limit": 3, "totals": True, "as_of": "2026-01-31"}).rows[-1] == (None, 18, True)


# --- ... and for each value of a parameter ---

def test_the_notes_of_the_rows_of_each_value_of_a_parameter():
    """Four rows of x 1, 6, 7, 8, the first and the last without a tip; user 1 on days 1 and 2, user 2 on days 2 and 3; the row of 6 has no k. From 0 on 2 of 4 rows have no
    tip and 4 user-days are of 2 users; from 5 on 1 of 3, and 3 of 2. What says the same for both values is said once, without them."""
    sql = """CREATE TABLE o AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 1, NULL, 'a'), (1, DATE '2026-01-02', 6, 2.0, NULL), (2, DATE '2026-01-02', 7, 4.0, 'a'),
                                                     (2, DATE '2026-01-03', 8, NULL, 'b')) t(who, day, x, tip, k)"""
    raw = {"parameters": {"cut": {"default": 0, "values": [0, 5]}}, "facts": {"o": {"date": "day"}}, "dimensions": {"k": {"table": "o"}},
           "measures": {"tip": {"fact": "o", "agg": "avg", "expr": "tip"}, "tip_from": {"fact": "o", "agg": "avg", "expr": "tip", "where": "x >= {cut}"},
                        "x": {"fact": "o", "agg": "sum", "expr": "x", "where": "x >= {cut}"}, "best_k": {"agg": "max", "of": "x", "per": "k"},
                        "users": {"fact": "o", "agg": "count_distinct", "expr": "who", "where": "x >= {cut}"}, "user_days": {"agg": "sum", "of": "users", "per": "day"}}}
    engine = engine_of(sql, raw)
    request = {"measures": ["tip", "tip_from", "best_k", "user_days"], "by": ["cut"], "as_of": "2026-01-31"}
    assert engine.run(request).rows == ((0, 3.0, 3.0, 8, 4), (5, 3.0, 3.0, 8, 3))
    whole, first, second = sorted(told(engine, "EMPTY_SKIPPED", **request), key=lambda n: (n.startswith("cut"), n))
    assert whole.startswith("tip: 2 of the 4 rows of o") and first.startswith("cut 0: tip_from: 2 of the 4 rows") and second.startswith("cut 5: tip_from: 1 of the 3 rows")
    assert [n.split(":")[:3] for n in told(engine, "DISTINCT_SUMMED", **request)] == [["cut 0", " user_days", " 4, where users itself counts 2"], ["cut 5", " user_days", " 3, where users itself counts 2"]]
    (left,) = told(engine, "PER_EMPTY_LEFT_OUT", **request)
    assert "1 row of o the answer reads has none" in left
    compiled = engine.compile(request)
    assert compiled.probe is not None and compiled.probe.sql.count("FROM o AS o") <= 2 * compiled.sql.count("FROM o AS o"), "the counts read the rows the answers have"
