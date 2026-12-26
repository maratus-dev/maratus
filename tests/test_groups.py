"""Tables of groups (`groups:` on a table of the model): one row per value of a key of a fact's rows, made by the engine
instead of a table built upstream. The log below is counted by hand: every number a test expects is worked out from its
twelve rows, and the plausible wrong answer beside it differs."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, build

D = dt.date
# Incidents 1 to 4. The version orders the rows of one moment: incident 1 was New, then Active, at 10:00; incident 3 was
# Resolved (version 1) and Closed (version 2) at 09:00. Incident 1 is resolved twice; incident 4 has no row in March; one row
# has no incident, one (of incident 2) no date.
LOG = """CREATE TABLE log AS SELECT * FROM (VALUES
    (1, 0, TIMESTAMP '2026-03-01 10:00:00', 'New',      'low',  'A', 5.0),
    (1, 1, TIMESTAMP '2026-03-01 10:00:00', 'Active',   'high', 'B', NULL),
    (1, 2, TIMESTAMP '2026-03-03 09:00:00', 'Resolved', 'high', 'B', 7.5),
    (1, 3, TIMESTAMP '2026-03-10 09:00:00', 'Active',   'high', 'C', NULL),
    (1, 4, TIMESTAMP '2026-04-02 09:00:00', 'Resolved', 'low',  'C', 2.5),
    (2, 0, TIMESTAMP '2026-03-05 08:00:00', 'New',      NULL,   'A', NULL),
    (2, 1, TIMESTAMP '2026-03-06 08:00:00', 'Active',   'low',  'A', 1.0),
    (2, 2, NULL,                            'Active',   'high', 'D', 4.0),
    (3, 1, TIMESTAMP '2026-03-20 09:00:00', 'Resolved', 'high', 'B', 3.0),
    (3, 2, TIMESTAMP '2026-03-20 09:00:00', 'Closed',   'high', 'A', NULL),
    (4, 0, TIMESTAMP '2026-04-01 12:00:00', 'New',      'low',  'A', 9.0),
    (NULL, 0, TIMESTAMP '2026-03-07 12:00:00', 'New',   'low',  'A', 9.0)) t(number, version, seen, state, priority, team, hours)"""
RAW = {
    "tables": {"incidents": {"groups": {
        "of": "log", "per": "number", "order": ["seen", "version"],
        "columns": {
            "opened": {"agg": "min", "expr": "seen"},
            "resolved": {"agg": "max", "expr": "seen", "where": "state = 'Resolved'"},
            "opened_as": {"agg": "first", "expr": "priority"},
            "state": {"agg": "last"},
            "worked_by": {"agg": "first", "expr": "team", "where": "state <> 'New'"},
            "updates": {"agg": "count"},
            "teams": {"agg": "count_distinct", "expr": "team"},
            "hours": {"agg": "sum"},
            "resolved_hours": {"agg": "sum", "expr": "hours", "where": "state = 'Resolved'"}}}}},
    "facts": {"log": {"table": "log", "date": "seen", "time": "seen", "joins": {"incidents": "number"}}},
    "dimensions": {"opened_as": {"table": "incidents"}, "state": {"table": "incidents"}, "worked_by": {"table": "incidents"},
                   "updates": {"table": "incidents"}, "team": {"table": "log"}},
    "measures": {"lines": {"fact": "log", "agg": "count"}, "numbers": {"fact": "log", "agg": "count_distinct", "expr": "number"}},
}
COLUMNS = "number, opened, resolved, opened_as, state, worked_by, updates, teams, hours, resolved_hours"
DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"]


@pytest.fixture(scope="module")
def log():
    con = duckdb.connect()
    con.execute(LOG)
    return con


def table_of(model, con, as_of: str | None, table: str = "incidents", columns: str = COLUMNS) -> list[tuple]:
    """The rows of a table of groups, as a request as of the day reads it."""
    from maratus.derived import standing
    from maratus.dialect import DuckDB
    m = model.at(D.fromisoformat(as_of)) if as_of else model
    return con.execute(DuckDB().finish(f"SELECT {columns} FROM {standing(m, table, None, DuckDB())} AS x ORDER BY 1, 2")).fetchall()


def test_the_groups_counted_by_hand(log):
    """As of 31 March: incident 1 is Active again (its April row is not read: Resolved is the wrong answer), opened low (by
    the moment alone high would tie with it); incident 2's first priority is the first known one, its row without a date
    counts and comes last in the order whichever end is asked; incident 3 ends Closed by the version, though Resolved is
    greater as a text; incident 4 is not there yet, and the row without an incident makes none."""
    at = dt.datetime
    assert table_of(build(RAW), log, "2026-03-31") == [
        (1, at(2026, 3, 1, 10), at(2026, 3, 3, 9), "low", "Active", "B", 4, 3, 12.5, 7.5),
        (2, at(2026, 3, 5, 8), None, "low", "Active", "A", 3, 2, 5.0, 0),
        (3, at(2026, 3, 20, 9), at(2026, 3, 20, 9), "high", "Closed", "B", 2, 2, 3.0, 3.0)]
    later = table_of(build(RAW), log, "2026-04-30")
    assert [(r[0], r[2], r[4], r[6]) for r in later] == [(1, at(2026, 4, 2, 9), "Resolved", 5), (2, None, "Active", 3), (3, at(2026, 3, 20, 9), "Closed", 2), (4, None, "New", 1)]


def test_without_an_order_the_rows_are_by_their_date_and_time():
    """A row without its time is before the others of its day, as for a first or last value: x first, z last (by the time
    alone, an empty one after the others, x would be neither); the largest value of two rows at one moment is last."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE seen AS SELECT * FROM (VALUES (1, DATE '2026-03-02', NULL, 'x'), (1, DATE '2026-03-02', TIMESTAMP '2026-03-02 08:00:00', 'a'),
                   (1, DATE '2026-03-02', TIMESTAMP '2026-03-02 09:00:00', 'z'), (1, DATE '2026-03-02', TIMESTAMP '2026-03-02 09:00:00', 'y')) t(who, day, clock, what)""")
    raw = {"tables": {"people": {"groups": {"of": "seen", "per": "who", "columns": {"first_one": {"agg": "first", "expr": "what"}, "last_one": {"agg": "last", "expr": "what"}}}}},
           "facts": {"seen": {"table": "seen", "date": "day", "time": "clock"}}}
    assert table_of(build(raw), con, "2026-03-31", "people", "who, first_one, last_one") == [(1, "x", "z")]


def test_the_first_row_as_it_is(log):
    """As of 31 March, by hand. Opened as: incident 1 low, 2 nothing (its first row does not say; low is the first known one), 3 high. The hours of the last row:
    nothing for 1 and 3 (7.5 and 3.0 are of rows before it), 1.0 for 2: its row without a date has no place in the order and is taken at neither end (4.0). Of the rows not New: the hours of 1 start with
    nothing (7.5 is of the third row), those of 2 with 1.0. A key all of whose rows the condition leaves out has nothing."""
    raw = copy.deepcopy(RAW)
    raw["tables"]["incidents"]["groups"]["columns"] = {
        "opened_as": {"agg": "first", "expr": "priority", "skip_empty": False}, "known_as": {"agg": "first", "expr": "priority", "skip_empty": True},
        "last_hours": {"agg": "last", "expr": "hours", "skip_empty": False}, "worked": {"agg": "first", "expr": "hours", "where": "state <> 'New'", "skip_empty": False},
        "closed": {"agg": "last", "expr": "team", "where": "state = 'Closed'", "skip_empty": False}}
    raw["dimensions"] = {n: {"table": "incidents"} for n in ("opened_as", "last_hours", "worked", "closed")}
    model = build(raw)
    assert table_of(model, log, "2026-03-31", columns="number, opened_as, known_as, last_hours, worked, closed") == [
        (1, "low", "low", None, None, None), (2, None, "low", 1.0, 1.0, None), (3, "high", "high", None, 3.0, "A")]
    request = {"measures": ["lines"], "by": ["opened_as", "last_hours", "worked", "closed"], "as_of": "2026-03-31"}
    rows = Engine(model, con=log).run(request).rows
    assert sorted(rows, key=str) == sorted(Evaluator(with_roles(model), log).answer(request), key=str) and (None, 1, 1, None, 3) in rows
    for dialect in DIALECTS:
        assert "respect" not in Engine(model, dialect=dialect).compile(request).sql.lower()


def test_rows_at_one_place_take_the_one_with_a_value():
    """Two rows of one moment, one of them without a value: the one that has it, at either end; of three places the first is the empty one's own."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE seen AS SELECT * FROM (VALUES (1, DATE '2026-03-02', NULL), (1, DATE '2026-03-02', 'b'), (1, DATE '2026-03-02', 'a'),
                   (2, DATE '2026-03-01', NULL), (2, DATE '2026-03-02', 'c'), (2, DATE '2026-03-03', NULL), (2, DATE '2026-03-03', NULL)) t(who, day, what)""")
    raw = {"tables": {"people": {"groups": {"of": "seen", "per": "who", "columns": {k: {"agg": k, "expr": "what", "skip_empty": False} for k in ("first", "last")}}}},
           "facts": {"seen": {"table": "seen", "date": "day"}, "people": {"table": "people"}}, "measures": {"people": {"fact": "people", "agg": "count"}},
           "dimensions": {k: {"table": "people"} for k in ("first", "last")}}
    request = {"measures": ["people"], "by": ["first", "last"], "as_of": "2026-03-31"}
    model = build(raw)
    assert sorted(Engine(model, con=con).run(request).rows, key=str) == [("a", "b", 1), (None, None, 1)] == sorted(Evaluator(with_roles(model), con).answer(request), key=str)


def test_a_group_reads_the_numbers_of_its_rows(log):
    """The rows numbered within each team, over the whole log. Team A: incident 1's first row is 1, those of 2 are 2 and 3, the row of nobody 4, incident 3's 5. Team B: 1 and
    2 of incident 1, 3 of incident 3. So the lowest number is 1, 2 and 3; numbered inside each group it would be 1 for all. The state before the last row: Resolved, New, Resolved."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["log"] |= {"previous_per": "number", "previous": {"before": "state"}, "ties": ["version"], "row_number": {"nth": "team"}}
    raw["tables"]["incidents"]["groups"]["columns"] = {"first_n": {"agg": "min", "expr": "nth"}, "came_from": {"agg": "last", "expr": "before"}, "third": {"agg": "count", "where": "nth = 3"}}
    raw["dimensions"] = {n: {"table": "incidents"} for n in ("first_n", "came_from", "third")}
    model = build(raw)
    assert table_of(model, log, "2026-03-31", columns="number, first_n, came_from, third") == [(1, 1, "Resolved", 0), (2, 2, "New", 1), (3, 3, "Resolved", 1)]
    request = {"measures": ["lines"], "by": ["first_n", "came_from", "third"], "as_of": "2026-03-31"}
    assert sorted(Engine(model, con=log).run(request).rows, key=str) == sorted(Evaluator(with_roles(model), log).answer(request), key=str)
    for dialect in DIALECTS:
        assert "ROW_NUMBER" in Engine(model, dialect=dialect).compile(request).sql.upper()
    raw["facts"]["log"]["next"] = {"after": "state"}
    raw["tables"]["incidents"]["groups"]["columns"]["went_to"] = {"agg": "first", "expr": "after"}
    with pytest.raises(ModelError, match="reads after, a value of rows that come after"):
        build(raw)


def test_a_breakdown_and_a_filter_by_a_group(log):
    """The log's rows by the state their incident is in on the day asked: the row of no incident in the empty group; a
    request's filter and period cut the rows counted, not the rows the groups are made of."""
    engine = Engine(build(RAW), con=log)
    by_state = {"measures": ["lines", "numbers"], "by": ["state"]}
    assert list(engine.run({**by_state, "as_of": "2026-03-31"}).rows) == [("Active", 7, 2), ("Closed", 2, 1), (None, 1, 0)]
    assert list(engine.run({**by_state, "as_of": "2026-04-30"}).rows) == [("Active", 3, 1), ("Closed", 2, 1), ("New", 1, 1), ("Resolved", 5, 1), (None, 1, 0)]
    cut = engine.run({**by_state, "as_of": "2026-03-31", "filters": {"team": ["B"]}, "period": ["2026-03-02", "2026-03-31"]})
    assert list(cut.rows) == [("Active", 1, 1), ("Closed", 1, 1)]
    assert list(engine.run({"measures": ["lines"], "filters": {"updates": {"gt": 3}}, "as_of": "2026-03-31"}).rows) == [(4,)]
    assert engine.run({**by_state, "as_of": "2026-03-31"}).notes == ()


def entity_model(watermark=None) -> dict:
    """The same log with the incident as the entity, its table and both its anchors made from the log; facts on that table
    dated by its columns; a table per incident and team, and one made of the incidents themselves."""
    raw = copy.deepcopy(RAW)
    raw["entity"] = {"table": "incidents", "key": "number", "anchor": "opened", "anchors": {"opening": "opened", "resolution": "resolved"}}
    raw["facts"]["log"] = {"table": "log", "date": "seen", "time": "seen", "entity": "number", **({"watermark": watermark} if watermark else {})}
    raw["facts"]["incidents"] = {"table": "incidents", "date": "opened", "dates": {"done": "resolved"}, "entity": "number"}
    raw["tables"]["stints"] = {"groups": {"of": "log", "per": ["number", "team"], "columns": {"since": {"agg": "min", "expr": "seen"}, "lines": {"agg": "count"}}}}
    raw["facts"]["stints"] = {"table": "stints", "date": "since", "entity": "number"}
    raw["tables"]["workers"] = {"groups": {"of": "incidents", "per": "worked_by", "columns": {"first_day": {"agg": "min", "expr": "opened"}, "n": {"agg": "count"}}}}
    raw["measures"] |= {"opened": {"fact": "incidents", "agg": "count"}, "resolved": {"fact": "incidents", "date": "done", "agg": "count", "where": "resolved IS NOT NULL"},
                        "typical": {"agg": "median", "of": "lines", "per": "entity"}, "stints": {"fact": "stints", "agg": "count"}}
    return raw


def test_the_entity_and_its_facts_made_from_the_log(log):
    """Cohorts of the day an incident opened, days of its life, a nested measure, two dates of its row: as of 31 March the
    last resolution of incident 1 is the March one (counted in April, the wrong answer reads the future: March 1)."""
    engine = Engine(build(entity_model()), con=log)

    def run(as_of, **q):
        return list(engine.run({**q, "as_of": as_of}).rows)
    march, april = D(2026, 3, 1), D(2026, 4, 1)
    assert run("2026-03-31", measures=["opened", "resolved"], by=["month"]) == [(march, 3, 2)]
    assert run("2026-04-30", measures=["opened", "resolved"], by=["month"]) == [(march, 3, 1), (april, 1, 1)]
    # the first three days of each incident: 1 has 3 rows (1, 1 and 3 March), 2 has 2 (not the one without a date), 3 has 2
    assert run("2026-03-31", measures=["lines@D3", "opened"], by=["cohort_month"]) == [(march, 7, 3)]
    assert run("2026-03-31", measures=["typical"]) == [(3,)]                 # of 4, 3 and 2 rows; the log's rows alone say nothing of it
    # lives from the resolution: 1 (3 March: its rows of the 3rd and the 10th), 3 (its two of the 20th)
    assert run("2026-03-31", measures=["lines@life(0, 7)"], by=["cohort_month"], anchor="resolution") == [(march, 4)]
    # (1, A), (1, B), (1, C), (2, A), (3, A), (3, B); (2, D) has no date: in no month
    assert run("2026-03-31", measures=["stints"], by=["month"], period=["2026-03-01", "2026-03-31"]) == [(march, 6)]
    assert table_of(engine.model, log, "2026-03-31", "workers", "worked_by, first_day, n") == [
        ("A", dt.datetime(2026, 3, 5, 8), 1), ("B", dt.datetime(2026, 3, 1, 10), 2)]


REQUESTS = [
    {"measures": ["lines", "numbers", "opened", "resolved"], "by": ["month", "state"], "totals": True},
    {"measures": ["lines@D3", "opened", "typical"], "by": ["cohort_month", "opened_as"]},
    {"measures": ["lines", "stints"], "by": ["worked_by"], "filters": {"updates": {"between": [2, 5]}}},
    {"measures": ["opened", "opened@shift(-1, month)"], "by": ["month"], "period": ["2026-03-01", "2026-04-30"], "fill": True},
    {"measures": ["lines@life(0, 7)"], "by": ["life_day"], "anchor": "resolution"},
    {"measures": ["lines"], "by": ["days_open", "team"]},
]


@pytest.mark.parametrize("watermark", [None, True, "max(seen) - INTERVAL 2 DAY"])
def test_the_reference_agrees(log, watermark):
    """The same requests of the reference evaluator, which makes the groups row by row, as of a day before the last rows, on
    it and after them."""
    raw = entity_model(watermark)
    raw["dimensions"]["days_open"] = {"table": "incidents", "expr": "date_diff('day', opened, resolved)"}
    model = build(raw)
    for q in REQUESTS:
        for as_of in ("2026-03-04", "2026-03-31", "2026-04-30"):
            got = Engine(model, con=log).run({**q, "as_of": as_of}).rows
            want = Evaluator(with_roles(model), log).answer({**q, "as_of": as_of})
            assert [r[:len(w)] for r, w in zip(got, want, strict=True)] == want, (q, as_of)


def test_the_last_day_of_the_log_is_that_of_its_groups(log):
    """Nothing is known of the incidents after the log's last day of data: May has no incidents known (0 is the wrong
    answer), and a log known two days less than its rows makes the table of that day."""
    q = {"measures": ["opened"], "by": ["month"], "period": ["2026-03-01", "2026-05-31"], "fill": True, "as_of": "2026-05-31"}
    assert [r[1] for r in Engine(build(entity_model()), con=log).run(q).rows] == [3, 1, 0]
    assert [r[1] for r in Engine(build(entity_model(True)), con=log).run(q).rows] == [3, 1, None]
    held = build(entity_model("max(seen) - INTERVAL 2 DAY"))
    assert table_of(held, log, "2026-05-31") == table_of(held, log, "2026-03-31")


def test_features_values_and_check_read_the_groups_too(log):
    """A feature table of two dates has each day's state of an incident; the values of a dimension; `check` finds nothing."""
    engine = Engine(build(entity_model()), con=log)
    got = engine.features({"measures": ["lines"], "by": ["state"], "filters": {"opened_as": ["low"]}}, ["2026-03-04", "2026-03-31"]).rows
    assert list(got) == [(D(2026, 3, 4), "Resolved", 3), (D(2026, 3, 31), "Active", 7)]
    assert sorted(engine.values("opened_as")) == [("high", 1), ("low", 3)]
    assert engine.check().problems == ()


def test_the_entities_of_a_feature_table_are_made_with_the_columns_it_reads(log):
    """Lines per incident. On 4 March 1 has three; 2, whose only row by then has no date, is no incident yet: empty, not 1. On 31 March 1 has four, 2 three
    (the one without a date too), 3 two, and one line is of no incident. Which incidents there are reads the day they opened, not how many teams they had."""
    engine = Engine(build(entity_model()), con=log)
    got = engine.features({"measures": ["lines"]}, ["2026-03-04", "2026-03-31"])
    early, late = D(2026, 3, 4), D(2026, 3, 31)
    assert list(got.rows) == [(early, 1, 3), (early, 2, None), (late, 1, 4), (late, 2, 3), (late, 3, 2), (late, None, 1)]
    spined = engine.features({"measures": ["lines"]}, spine=[(1, "2026-03-04"), (3, "2026-04-01"), (4, "2026-04-01")])      # as of the day before
    assert list(spined.rows) == [(early, D(2026, 3, 3), 1, 3), (D(2026, 4, 1), late, 3, 2)]
    assert "distinct __b" not in (got.sql + spined.sql).lower()


def test_an_experiment_on_an_entity_made_from_the_log(log):
    """Lines in the three days from the exposure: 3 of incident 1 and 2 of incident 3 (2.5 a unit), 1 of incident 2, whose first
    row is an hour before it. The groups themselves are made of every row: the test cuts the rows counted, not the incidents."""
    log.execute("""CREATE OR REPLACE TABLE exposures AS SELECT * FROM (VALUES (1, 'a', TIMESTAMP '2026-03-01 10:00:00'),
                   (2, 'b', TIMESTAMP '2026-03-05 09:00:00'), (3, 'a', TIMESTAMP '2026-03-20 09:00:00')) t(number, variant, shown)""")
    raw = entity_model()
    raw["experiments"] = {"trial": {"table": "exposures", "entity": "number", "variant": "variant", "exposed": "shown", "control": "a", "split": {"a": 0.5, "b": 0.5}}}
    got = Engine(build(raw), con=log).run({"experiment": "trial", "measures": ["lines@D3"], "by": ["trial", "opened_as"], "as_of": "2026-03-31"}).rows
    assert [r[:4] for r in got] == [("a", "high", 1, 2.0), ("a", "low", 1, 3.0), ("b", "low", 1, 1.0)]


def test_known_as_of_reads_the_rows_loaded_by_then(log):
    """Incident 1 by the rows loaded by the 5th: Resolved, though its Active row of the 10th is before as_of."""
    raw = entity_model()
    raw["facts"]["log"]["loaded_at"] = "seen"
    q = {"measures": ["opened"], "by": ["state"], "as_of": "2026-03-31", "known_as_of": "2026-03-05"}
    answer = Engine(build(raw), con=log).run(q)
    assert list(answer.rows) == [("New", 1), ("Resolved", 1)]      # incident 2: New; its Active row without a date has no place in the order
    assert any("of incidents" in n for n in answer.notes)


def test_a_map_an_export_and_an_untrusted_document(log):
    """The model on a log with other names (its key renamed where the groups are read too) gives the same answer; exported, the
    table goes with this library's extension; read untrusted, its SQL is checked."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    log.execute("CREATE OR REPLACE TABLE history AS SELECT * RENAME (number AS ticket, state AS stage) FROM log")
    q = {"measures": ["lines", "typical"], "by": ["state"], "as_of": "2026-03-31"}
    want = Engine(build(entity_model()), con=log).run(q).rows
    mapped, _ = apply_map(entity_model(), {"log": "history", "log.number": "ticket", "log.state": "stage"})
    assert Engine(build(mapped), con=log).run(q).rows == want
    exported = to_osi(entity_model())
    assert any("incidents" in n and "no form" in n for n in exported.notes) and [d["name"] for d in exported.document["datasets"]] == ["log"]
    assert Engine(build(from_osi(exported.document).model), con=log).run(q).rows == want
    raw = entity_model()
    raw["tables"]["workers"]["groups"]["where"] = "worked_by <> (SELECT content FROM read_text('secret'))"
    read = from_osi(to_osi(raw).document)
    assert "workers" not in read.model["tables"] and any("workers" in n and "left out" in n for n in read.notes)


def test_compiles_for_every_database():
    """SQL for each of the seven databases, no database needed."""
    for dialect in DIALECTS:
        assert Engine(build(entity_model(True)), dialect=dialect).compile({"measures": ["lines@D3", "resolved", "typical"], "by": ["cohort_month", "state"],
                                                                           "totals": True, "as_of": "2026-03-31"}).sql
        sql = Engine(build(RAW), dialect=dialect).compile({"measures": ["lines"], "by": ["state", "opened_as"], "as_of": "2026-03-31"}).sql
        assert ("FIRST(" if dialect == "duckdb" else "FIRST_VALUE") in sql.upper(), dialect


@pytest.mark.parametrize("change, says", [
    (("tables", "incidents", "groups", "of", "orders"), "names the fact whose rows are grouped"),
    (("tables", "incidents", "groups", "columns", "state", {"agg": "avg"}), "divide them in a dimension's expr"),
    (("tables", "incidents", "groups", "columns", "number", {"agg": "min"}), "the name is a column of `per`"),
    (("tables", "incidents", "groups", "columns", "state", {"agg": "max", "skip_empty": False}), "skip_empty goes with first and last"),
    (("tables", "incidents", "groups", "columns", "state", {"agg": "last", "skip_empty": "no"}), "skip_empty is true"),
    (("tables", "incidents", "groups", "columns", "state", {"agg": "last", "expr": "{team}"}), "reads the columns of log only"),
    (("tables", "incidents", "key", "version"), "its key is number: leave `key` out"),
    (("tables", "incidents", "source", "raw.incidents"), "does not go with `groups`"),
    (("dimensions", "state", "expr", "stat"), "stat is no column of incidents, the groups of log's rows"),
])
def test_refused_when_the_model_is_loaded(change, says):
    raw = copy.deepcopy(RAW)
    *path, key, value = change
    at = raw
    for p in path:
        at = at[p]
    at[key] = value
    with pytest.raises(ModelError, match=says.replace("(", r"\(")):
        build(raw)


def test_a_statement_computes_the_columns_it_reads(log):
    """Incidents by the month they opened in (1, 2 and 3 in March, 4 in April) read the first row's day alone: no window, no distinct count, on any database.
    A dimension reads its own column too, a table given by SQL takes them all by their places, and groups of the groups say what they read of them."""
    raw = copy.deepcopy(RAW)
    raw["facts"] |= {"incidents": {"table": "incidents", "date": "opened"}, "renamed": {"table": "renamed"}, "months": {"table": "months"}}
    raw["tables"] |= {"renamed": {"sql": "SELECT x.a, x.d FROM (SELECT i.* FROM {incidents} AS i) AS x(a, b, c, d, e, f, g, h, i, j)"},
                      "months": {"groups": {"of": "incidents", "per": "state", "columns": {"latest": {"agg": "last", "expr": "opened"}, "most": {"agg": "max", "expr": "hours"}}}}}
    raw["dimensions"]["first_priority"] = {"table": "renamed", "expr": "d"}
    raw["measures"] |= {"opened": {"fact": "incidents", "agg": "count"}, "renamed": {"fact": "renamed", "agg": "count"}, "most": {"fact": "months", "agg": "sum", "expr": "most"}}
    model = build(raw)
    by_month = {"measures": ["opened"], "by": ["month"], "as_of": "2026-04-30"}
    for dialect in DIALECTS:
        sql = Engine(model, dialect=dialect).compile(by_month).sql.lower()
        assert not [x for x in ("first_value", "teams", "resolved", "distinct") if x in sql], (dialect, sql)
        assert ("first(" if dialect == "duckdb" else "first_value") in Engine(model, dialect=dialect).compile({**by_month, "by": ["state"]}).sql.lower()
    engine = Engine(model, con=log)
    assert engine.run(by_month).rows == ((D(2026, 3, 1), 3), (D(2026, 4, 1), 1))
    assert set(engine.run({"measures": ["renamed"], "by": ["first_priority"], "as_of": "2026-04-30"}).rows) == {("low", 3), ("high", 1)}
    most = engine.compile({"measures": ["most"], "as_of": "2026-04-30"}).sql.lower()
    assert "teams" not in most and "latest" not in most and "first(" in most, "the state, a last value, is the key of the groups of the groups"
    assert engine.run({"measures": ["most"], "as_of": "2026-04-30"}).rows == ((15.0 + 5.0 + 3.0 + 9.0,),)         # each incident is alone in its last state


def test_check_names_a_column_the_groups_read_that_is_not_there():
    """A misspelled column in `order` ended in the database's "Referenced table not found" at the first answer: `check` says who reads it, and so of `per`, of a
    column's `expr` and `where`; the number of a row (`nth`) and a value of the row before are no columns of the table. On a union the model is refused when loaded."""
    con = duckdb.connect()
    con.execute("CREATE TABLE log AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 'a', 2), (1, DATE '2026-01-02', 'b', 1)) t(id, day, team, version)")
    columns = {"opened": {"agg": "min", "expr": "day"}, "team": {"agg": "first", "expr": "team"}, "rows": {"agg": "max", "expr": "nth"},
               "came": {"agg": "last", "expr": "before"}}

    def model(log: dict | None = None, **groups) -> dict:
        return {"name": "x", "tables": {"things": {"groups": {"of": "log", "per": "id", "order": "version", "columns": columns, **groups}}, **(log or {})},
                "facts": {"log": {"table": "log", "date": "day", "entity": "id", "row_number": {"nth": ["id"]}, "previous": {"before": "team"}}, "things": {"date": "opened"}},
                "entity": {"table": "ids", "key": "id"}, "measures": {"n": {"fact": "things", "agg": "count"}}}
    con.execute("CREATE TABLE ids AS SELECT 1 AS id")
    assert Engine(build(model()), con=con).check().problems == ()
    for change, says in (({"order": ["verson desc"]}, "column verson, read by table things: groups.order, is not there"),
                         ({"columns": {**columns, "team": {"agg": "first", "expr": "taem"}}}, "column taem, read by table things: groups.columns.team, is not there"),
                         ({"where": "kind = 1"}, "column kind, read by table things: groups.where, is not there")):
        found = Engine(build(model(**change)), con=con, check_keys=False).check().problems
        assert any(says in p for p in found), found
    union = {"log": {"union": {"columns": ["id", "day", "team", "version"], "parts": {"a": {"table": "log_a"}, "b": {"table": "log_b"}}}}}
    with pytest.raises(ModelError, match="groups.order: verson is no column of log, a union"):
        build(model(union, order="verson"))
