"""The data profile of facts on tables the engine makes: sessions beside a log's columns, groups of a fact's rows, its changes. What it says of the
data's end and of its gaps is known from the log. Counted by hand: hits on the days 1 to 20 of January and of March 2026, none in February; a
visit a day, each on the day of its only hit; one price from 5 January and another from 5 March."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest

from maratus import Engine, build
from maratus.data_profile import sizes_now
from maratus.profile_file import load_profile, save_profile

ROWS = """
CREATE TABLE hits AS SELECT 1 AS person, m + INTERVAL (d) DAY AS at, CASE WHEN m < TIMESTAMP '2026-02-01' THEN 10 ELSE 20 END AS price
    FROM (VALUES (TIMESTAMP '2026-01-01 10:00'), (TIMESTAMP '2026-03-01 10:00')) t(m), range(0, 20) r(d);
CREATE TABLE orders AS SELECT DATE '2026-01-01' + CAST(d AS INTEGER) AS day FROM range(0, 120) r(d);
"""
RAW: dict[str, Any] = {
    "name": "site",
    "tables": {"visits": {"groups": {"of": "hits", "per": "visit", "columns": {"started": {"agg": "min", "expr": "at"}}}}},
    "facts": {"orders": {"table": "orders", "date": "day"},
              "hits": {"table": "hits", "date": "at", "sessions": {"visit": {"pause": "30 minutes", "per": "person"}}},
              "visits": {"table": "visits", "date": "started"},
              "prices": {"changes": {"of": "hits", "key": "person", "value": "price", "pick": "max"}}},
    "measures": {"orders": {"fact": "orders", "agg": "count"}, "hits": {"fact": "hits", "agg": "count"}, "visits": {"fact": "visits", "agg": "count"},
                 "price": {"fact": "prices", "agg": "max", "expr": "price"}},
}
SPAN = {"by": ["month"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-30"}


@pytest.fixture(scope="module")
def engine():
    c = duckdb.connect()
    c.execute(ROWS)
    yield Engine(build(RAW), con=c)
    c.close()


def _said(engine: Engine, measure: str) -> dict[str, str]:
    return {n.code: str(n) for n in engine.run({"measures": [measure], **SPAN}).notes if n.code in ("DATA_ENDS", "DATA_GAP", "PROFILE_NOT_CHECKED")}


def test_a_log_with_sessions_is_read_as_the_table_it_is(engine):
    """The catalog knows the table under the sessions, and its 40 rows: it is read within the budget, next to another fact read before it."""
    profile = engine.profile
    assert [f.rows for f in profile.facts if f.fact == "hits"] == [40] and not profile.skipped("rows", "hits")
    assert dict(profile.sizes)["hits"] == 40 and ("hits", "price", "INTEGER") in profile.types
    assert sizes_now(engine.model, engine._rel, "duckdb", lambda sql: engine._rows(sql, quiet=True))["hits"] == 40
    said = _said(engine, "hits")
    assert set(said) == {"DATA_ENDS", "DATA_GAP"}
    assert "hits: its data ends on 2026-03-20" in said["DATA_ENDS"] and "in the month 2026-02 " in said["DATA_GAP"]


def test_a_fact_made_of_the_log_ends_where_the_log_ends(engine):
    """A visit started on 20 March at the latest because the log ends there; February has none because the log has no row."""
    said = _said(engine, "visits")
    assert "visits, made of the rows of hits: its data ends on 2026-03-20" in said["DATA_ENDS"]
    assert "visits, made of the rows of hits: no row at all, for anybody, in the month 2026-02 " in said["DATA_GAP"]
    said = _said(engine, "price")
    assert set(said) == {"DATA_ENDS"}, "a price holds between two of its changes: February has one"
    assert "prices, made of the rows of hits: its data ends on 2026-03-20" in said["DATA_ENDS"], "not on 5 March, its last change"


def test_a_month_in_which_nothing_began_is_a_true_zero():
    """A long visit from January to March: the log has rows in February, no visit started then. The visits' own days would say a gap."""
    c = duckdb.connect()
    c.execute(ROWS)
    c.execute("INSERT INTO hits SELECT 1, TIMESTAMP '2026-01-20 10:00' + INTERVAL (h) HOUR, 10 FROM range(1, 960) r(h)")
    raw = {**RAW, "facts": {**RAW["facts"], "hits": {**RAW["facts"]["hits"], "sessions": {"visit": {"pause": "2 hours", "per": "person"}}}}}
    got = Engine(build(raw), con=c).run({"measures": ["visits"], **SPAN})
    assert [r[1] for r in got.rows] == [20, 0, 19, 0] and not [n for n in got.notes if n.code == "DATA_GAP"]


def test_a_log_not_read_is_said_of_what_is_made_of_it():
    c = duckdb.connect()
    c.execute(ROWS)
    said = _said(Engine(build(RAW), con=c, profile_seconds=0), "visits")
    assert "did not read hits (" in said["PROFILE_NOT_CHECKED"]


def test_sessions_made_by_days_alone_are_said():
    """Four hits of one person: two on 1 March, at 10:00 and 18:00, and one on each of the next days. By their times that is four visits; by the day alone three: a
    session a day, and the answer says why. Not of a pause of a day or more, nor in an answer that reads no session."""
    c = duckdb.connect()
    c.execute("""CREATE TABLE hits AS SELECT 1 AS person, seen, CAST(seen AS DATE) AS day FROM (VALUES (TIMESTAMP '2026-03-01 10:00'), (TIMESTAMP '2026-03-01 18:00'),
        (TIMESTAMP '2026-03-02 10:00'), (TIMESTAMP '2026-03-03 10:00')) t(seen)""")

    def of(measure: str, date: str, pause: str = "30 minutes", **more: str) -> tuple[Any, list[str]]:
        raw = {"tables": {"visits": {"groups": {"of": "hits", "per": "visit", "columns": {"started": {"agg": "min", "expr": date}}}}},
               "facts": {"hits": {"table": "hits", "date": date, **more, "sessions": {"visit": {"pause": pause, "per": "person"}}}, "visits": {"table": "visits", "date": "started"}},
               "measures": {"hits": {"fact": "hits", "agg": "count"}, "active": {"fact": "hits", "agg": "count_distinct", "expr": "visit"}, "visits": {"fact": "visits", "agg": "count"}}}
        r = Engine(build(raw), con=c).run({"measures": [measure], "as_of": "2026-03-31"})
        return r.rows[0][0], [str(n) for n in r.notes if n.code == "COLUMN_TYPE"]
    for measure in ("active", "visits"):
        n, (said,) = of(measure, "day")
        assert n == 3 and "hits.day, whose pauses make the sessions visit of hits, is DATE" in said and "pause of 30 minutes" in said
        assert of(measure, "seen") == of(measure, "day", time="seen") == (4, [])
        assert of(measure, "day", pause="1 day") == (1, [])
    assert of("hits", "day") == (4, [])


TICKETS = """CREATE TABLE log (id INT, happened DATE, done DATE);
INSERT INTO log VALUES (1, '2026-01-02', '2026-01-05'), (2, '2026-01-03', '2026-01-09'), (3, '2026-01-04', NULL)"""
THINGS = {"things": {"groups": {"of": "log", "per": "id", "columns": {"opened": {"agg": "min", "expr": "happened"}, "done": {"agg": "max"}}}}}
JANUARY = {"measures": ["closed"], "period": ["2026-01-01", "2026-01-31"]}


def _tickets(fact: dict[str, Any], date: str | None = None, seconds: float | None = None) -> Engine:
    c = duckdb.connect()
    c.execute(TICKETS)
    raw = {"tables": THINGS, "facts": {"log": {"table": "log", "date": "happened"}, "tickets": fact},
           "measures": {"closed": {"fact": "tickets", "agg": "count", **({"date": date} if date else {})}, "opened": {"fact": "log", "agg": "count"}}}
    return Engine(build(raw), con=c, profile_seconds=seconds)


@pytest.mark.parametrize(("fact", "date", "said"), [
    ({"table": "log", "date": "done"}, None, "tickets"),
    ({"table": "log", "date": "happened", "dates": {"closed": "done"}}, "closed", "tickets, dated by its closed"),
    ({"table": "things", "date": "done"}, None, "tickets"),
    ({"table": "things", "date": "opened", "dates": {"closed": "done"}}, "closed", "tickets, dated by its closed"),
])
def test_rows_without_the_date_a_measure_follows_are_said(fact, date, said, tmp_path):
    """Three tickets, two of them closed: January holds 2, and the third is told of whichever way the model says the date of closing: 1 row, not the 0 of
    the date of opening. Not without a period, not of a measure by the date every ticket has, and the same from a profile kept in a file."""
    engine = _tickets(fact, date)
    want = [f"{said}: 1 row has no date (by the data profile, over the whole history): no period holds them, so the answer leaves them out"]

    def told(engine: Engine, request: dict[str, Any]) -> list[str]:
        return [str(n) for n in engine.run(request).notes if n.code == "ROWS_WITHOUT_DATE"]
    assert engine.run(JANUARY).rows == ((2,),) and told(engine, JANUARY) == want
    assert told(engine, {"measures": ["closed"]}) == told(engine, {**JANUARY, "measures": ["opened"]}) == []
    save_profile(engine.profile, tmp_path / "p.json")
    assert told(Engine(engine.model, con=engine.con, profile=load_profile(tmp_path / "p.json")), JANUARY) == want


def test_a_date_that_was_not_counted_is_said():
    """The catalog only: nobody counted the tickets without a date. The log's data loaded since the profile was read: its count is of other rows."""
    fact = {"table": "things", "date": "opened", "dates": {"closed": "done"}}
    engine = _tickets(fact, "closed")
    engine.con.execute("INSERT INTO log VALUES (4, '2026-01-05', NULL)")
    later = Engine(engine.model, con=engine.con, profile=engine.profile)
    codes = {n.code: str(n) for n in later.run(JANUARY).notes}
    assert "ROWS_WITHOUT_DATE" not in codes and "did not read log (" in codes["PROFILE_NOT_CHECKED"]
    assert [u.subject for u in later.profile.unchecked if u.kind == "dates"] == ["tickets", "tickets__closed"]
    codes = {n.code: str(n) for n in _tickets(fact, "closed", 0).run(JANUARY).notes}
    assert "ROWS_WITHOUT_DATE" not in codes and "PROFILE_NOT_CHECKED" in codes


def test_the_end_of_the_data_is_that_of_the_dates_loaded():
    """The last ticket was opened on 4 January, and two were closed on the 5th and the 9th: after the 4th the measure counts some, too few for all."""
    said = next(str(n) for n in _tickets({"table": "log", "date": "happened", "dates": {"closed": "done"}}, "closed").run(JANUARY).notes if n.code == "DATA_ENDS")
    assert said.startswith("tickets, dated by its closed: its data ends on 2026-01-04") and "no row of tickets is loaded, so its measures there count too few rows or none" in said
