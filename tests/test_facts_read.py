"""Which facts an answer reads, for the notes of the data profile: those its measures count, and those of the values the measures add up. Counted by
hand: baskets of 5 January, 5 March and 5 April 2026, one a day; prices seen on 1 January (10) and 1 February (20), and none after it; one visit, on 3 January."""
from __future__ import annotations

import copy
from typing import Any

import duckdb
import pytest

from maratus import Engine, build

ROWS = """
CREATE TABLE people AS SELECT 1 AS person;
CREATE TABLE baskets AS SELECT * FROM (VALUES (DATE '2026-01-05', 1), (DATE '2026-03-05', 1), (DATE '2026-04-05', 1)) t(day, person);
CREATE TABLE tags AS SELECT * FROM (VALUES (DATE '2026-01-01', 1, 10), (DATE '2026-02-01', 1, 20)) t(seen, person, price);
CREATE TABLE visits AS SELECT * FROM (VALUES (DATE '2026-01-03', 1, 'ads'), (NULL, 1, 'mail')) t(day, person, source);
"""
RAW: dict[str, Any] = {
    "name": "shop", "entity": {"table": "people", "key": "person"},
    "facts": {"baskets": {"table": "baskets", "date": "day", "entity": "person"}, "tags": {"table": "tags", "date": "seen", "entity": "person"},
              "visits": {"table": "visits", "date": "day", "entity": "person"},
              "prices": {"changes": {"of": "tags", "key": "person", "value": "price", "pick": "max"}}},
    "dimensions": {"price_then": {"fact": "prices", "expr": "price"}, "seen_times": {"measure": "visits"}, "source": {"fact": "visits", "expr": "source", "take": "first"}},
    "measures": {"visits": {"fact": "visits", "agg": "count"}, "baskets": {"fact": "baskets", "agg": "count"},
                 "value": {"fact": "baskets", "agg": "sum", "expr": "{price_then}"}, "met": {"fact": "baskets", "agg": "sum", "expr": "{seen_times} * 1"}},
}
SPAN = {"period": ["2026-01-01", "2026-04-05"], "as_of": "2026-04-05"}


@pytest.fixture(scope="module")
def engine():
    c = duckdb.connect()
    c.execute(ROWS)
    yield Engine(build(RAW), con=c)
    c.close()


def _said(engine: Engine, **request: Any) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for n in engine.run({**SPAN, **request}).notes:
        out.setdefault(n.code, []).append(str(n))
    return out


def test_a_measure_read_in_the_value_of_another_is_counted(engine):
    """Two visits, one without a date: three baskets of a person of two visits are 6. The visits are read, up to as_of and not in the period: the
    values are those known by their last day, and the visit without a date is counted (until 23 Dec 2026 the notes said that it was left out, and that no
    row of a period that nobody asked the visits in was loaded)."""
    assert engine.run({"measures": ["met"], **SPAN}).rows == ((6,),)
    said = _said(engine, measures=["met"])
    (ends,) = said["DATA_ENDS"]
    assert ends.startswith("visits: its data ends on 2026-01-03") and "are those known by that day" in ends and "ROWS_WITHOUT_DATE" not in said
    assert "ROWS_WITHOUT_DATE" in _said(engine, measures=["met", "visits"]), "a measure of the answer leaves it out"
    assert not {"DATA_ENDS", "ROWS_WITHOUT_DATE"} & set(_said(engine, measures=["baskets"]))


def test_a_value_in_force_after_the_end_of_its_data_is_said(engine):
    """10 for January, 20 for March and for April: the price of 1 February is the last one anybody saw. The same for a first value, wherever it is read."""
    assert engine.run({"measures": ["value"], **SPAN}).rows == ((50,),)
    want = "prices, made of the rows of tags: its data ends on 2026-02-01 (the day of its latest row, by the data profile), and the period runs to 2026-04-05: the values"
    for request in ({"measures": ["value"]}, {"measures": ["baskets"], "by": ["price_then"]}):
        (said,) = _said(engine, **request)["DATA_ENDS"]
        assert said.startswith(want), request
    (said,) = _said(engine, measures=["baskets"], filters={"source": ["ads"]})["DATA_ENDS"]
    assert said.startswith("visits: its data ends on 2026-01-03") and "are those known by that day" in said
    assert "DATA_ENDS" not in _said(engine, measures=["value"], period=["2026-01-01", "2026-02-01"])


LOG = """
CREATE TABLE log AS SELECT * FROM (VALUES (1, DATE '2026-01-01', 'new', 5), (1, DATE '2026-01-02', 'wait', 3), (2, DATE '2026-01-03', 'new', 2), (NULL, DATE '2026-01-03', 'new', 9)) t(id, day, state, hours);
CREATE TABLE calls AS SELECT * FROM (VALUES (1, 1, DATE '2026-01-02'), (2, 1, DATE '2026-01-03'), (3, 9, DATE '2026-01-03')) t(call, id, day);
"""
TICKETS: dict[str, Any] = {
    "tables": {"tickets": {"groups": {"of": "log", "per": "id", "columns": {"opened": {"agg": "min", "expr": "day"}, "began": {"agg": "first", "expr": "state"}}}}},
    "entity": {"table": "tickets", "key": "id", "anchor": "opened"},
    "facts": {"log": {"table": "log", "date": "day", "entity": "id"}, "tickets": {"table": "tickets", "date": "opened", "entity": "id"},
              "calls": {"table": "calls", "date": "day", "entity": "id"}},
    "dimensions": {"spent": {"measure": "hours"}, "began": {"table": "tickets"}, "last_state": {"fact": "log", "expr": "state", "take": "last"}},
    "measures": {"hours": {"fact": "log", "agg": "sum", "expr": "hours"}, "typical": {"fact": "tickets", "agg": "avg", "expr": "{spent}"}, "per_call": {"fact": "calls", "agg": "avg", "expr": "{spent}"},
                 "waiting": {"fact": "tickets", "agg": "sum", "expr": "CASE WHEN {last_state} = 'wait' THEN 1 ELSE 0 END"}, "calls": {"fact": "calls", "agg": "count"}},
}


@pytest.fixture(scope="module")
def desk():
    c = duckdb.connect()
    c.execute(LOG)
    yield Engine(build(TICKETS), con=c)
    c.close()


def test_a_value_of_each_entity_is_read_once_by_its_own_row(desk):
    """Tickets of 8 and 2 hours: 5 on average, each read by the ticket's one row, so nothing repeats. On the calls ticket 1 is read twice (8, both times), and that is said."""
    ran = desk.run({"measures": ["typical", "waiting"], "as_of": "2026-01-31"})
    assert ran.rows == ((5.0, 1),) and "VALUE_REPEATED" not in {n.code for n in ran.notes}
    ran = desk.run({"measures": ["per_call"], "as_of": "2026-01-31"})
    assert ran.rows == ((8.0,),) and "VALUE_REPEATED" in {n.code for n in ran.notes}


def test_the_rows_of_a_log_find_the_groups_made_of_them(desk):
    """Every row of the log with a ticket is in that ticket's group: nothing to count, in the statement or in total rows, on any database. A call of ticket 9 finds none."""
    codes = {"ORPHANS_NOT_COUNTED", "ORPHANS_IN_DATA", "ORPHAN_ROWS"}
    for more in ({}, {"totals": True}):
        ran = desk.run({"measures": ["hours"], "by": ["began"], "as_of": "2026-01-31", **more})
        assert [r[:2] for r in ran.rows[:2]] == [("new", 10), (None, 9)] and not codes & {n.code for n in ran.notes}
    ran = desk.run({"measures": ["calls"], "by": ["began"], "as_of": "2026-01-31"})
    assert ran.rows == (("new", 2), (None, 1)) and "ORPHAN_ROWS" in {n.code for n in ran.notes}
    for dialect in ("clickhouse", "trino", "mssql"):
        def told(measure: str, dialect: str = dialect) -> bool:
            return "ORPHANS_NOT_COUNTED" in {n.code for n in Engine(desk.model, dialect=dialect).compile({"measures": [measure], "by": ["began"]}).notes}
        assert (told("hours"), told("calls")) == (False, True), dialect


def test_groups_of_some_of_the_rows_leave_the_others_without_one():
    """Groups of the rows that wait: ticket 2 has none, and its row is an orphan as any other."""
    c = duckdb.connect()
    c.execute(LOG)
    raw = copy.deepcopy(TICKETS)
    raw["tables"]["waits"] = {"groups": {"of": "log", "per": "id", "where": "state = 'wait'", "columns": {"since": {"agg": "min", "expr": "day"}}}}
    raw["facts"]["log"]["joins"] = {"waits": "id"}
    raw["dimensions"]["since"] = {"table": "waits"}
    ran = Engine(build(raw), con=c).run({"measures": ["hours"], "by": ["since"], "as_of": "2026-01-31"})
    assert [r[1] for r in ran.rows] == [8, 11] and "ORPHAN_ROWS" in {n.code for n in ran.notes}


ATTENDED = """
CREATE TABLE schools AS SELECT 'a' AS school;
CREATE TABLE att AS SELECT * FROM (VALUES ('a', DATE '2026-01-01', DATE '2026-01-02', 5), ('b', DATE '2026-01-01', DATE '2026-01-02', 7), ('b', DATE '2026-01-02', DATE '2026-01-03', 9)) t(school, day, sent, pupils);
"""
SCHOOLS: dict[str, Any] = {
    "entity": {"table": "schools", "key": "school"}, "facts": {"att": {"table": "att", "date": "day", "entity": "school", "dates": {"sent": "sent"}}},
    "dimensions": {"n_days": {"measure": "lines"}, "band": {"measure": "lines", "bins": [0, 2]}, "over": {"expr": "{n_days} + 1"}, "first_pupils": {"fact": "att", "expr": "pupils", "take": "first"}},
    "measures": {"lines": {"fact": "att", "agg": "count"}, "sent": {"fact": "att", "agg": "count", "date": "sent"}, "shown": {"fact": "att", "agg": "sum", "expr": "{n_days} * 0 + 1"}},
}


def test_rows_of_an_entity_its_table_lacks_are_told_of_where_a_value_per_entity_is_read():
    """School b has two of the three rows and is not in the table of schools: `n_days > 0` keeps 1 row, not 3, and the answer says that 2 have no such value, wherever
    it is read. A first value is read off the fact's own rows, so all three have one; a request that reads neither says nothing."""
    c = duckdb.connect()
    c.execute(ATTENDED)
    engine = Engine(build(SCHOOLS), con=c)

    def ran(**request: Any) -> tuple[Any, list[str]]:
        r = engine.run({"measures": ["lines"], "as_of": "2026-01-31", **request})
        return r.rows, [str(n) for n in r.notes if n.code == "ROWS_WITHOUT_ENTITY"]
    want = "att: 2 rows have a school that schools does not hold (by the data profile, over the whole history): they have no {}: a filter or a condition on it leaves them out, a breakdown has them in its empty group"
    above = {"gt": 0}
    assert ran(filters={"n_days": above}) == (((1,),), [want.format("n_days")])
    assert ran(filters={"or": [{"n_days": above}, {"n_days": {"lt": 0}}]}) == (((1,),), [want.format("n_days")])
    assert ran(by=["band"]) == (((0, 1), (None, 2)), [want.format("band")]) and ran(filters={"over": above}) == (((1,),), [want.format("n_days")])
    assert ran(measures=["shown"]) == (((1,),), [want.format("n_days")])
    assert ran(measures=["sent"], filters={"n_days": above})[1] == [want.format("n_days").replace("att:", "att, dated by its sent:")]
    assert ran(filters={"first_pupils": above}) == (((3,),), []) == ran()
