"""A fact's `date`, `dates` and `time` written as SQL over its table (`date: coalesce(resolved_at, updated_at)`), as `from` is.
Counted by hand first: seven tickets, dated by the day they were resolved, else by the day of their last change.

| ticket | who | resolved_at      | updated_at       | its date | minutes |
|--------|-----|------------------|------------------|----------|---------|
| 1      | ann | 10 Jan 09:00     | 3 Feb 10:00      | 10 Jan   | 10      |
| 2      | ann | 31 Jan 23:30     | 31 Jan 23:40     | 31 Jan   | 20      |
| 3      | bob | -                | 5 Feb 08:00      | 5 Feb    | 40      |
| 4      | bob | 2 Mar 12:00      | 1 Feb 12:00      | 2 Mar    | 80      |
| 5      | ann | -                | -                | none     | 160     |
| 6      | bob | 10 Jan 07:00     | 9 Jan 07:00      | 10 Jan   | 320     |
| 7      | -   | -                | 20 Mar 07:00     | 20 Mar   | 640     |

January 10 + 20 + 320 = 350, February 40, March 80 (as of 15 March; ticket 7 is later). By `updated_at` alone January is 340 and
February 130; by `resolved_at` alone February is empty."""
from __future__ import annotations

import copy
import datetime as dt

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.osi import from_osi, to_osi

SETTLED = "coalesce(resolved_at, updated_at)"
ROWS = """
CREATE TABLE people (who TEXT, came DATE);
INSERT INTO people VALUES ('ann', DATE '2026-01-05'), ('bob', DATE '2026-01-10');
CREATE TABLE tickets (ticket INTEGER, who TEXT, resolved_at TIMESTAMP, updated_at TIMESTAMP, minutes INTEGER);
INSERT INTO tickets VALUES
  (1, 'ann', '2026-01-10 09:00', '2026-02-03 10:00', 10), (2, 'ann', '2026-01-31 23:30', '2026-01-31 23:40', 20),
  (3, 'bob', NULL, '2026-02-05 08:00', 40), (4, 'bob', '2026-03-02 12:00', '2026-02-01 12:00', 80), (5, 'ann', NULL, NULL, 160),
  (6, 'bob', '2026-01-10 07:00', '2026-01-09 07:00', 320), (7, NULL, NULL, '2026-03-20 07:00', 640);
"""
RAW = {
    "name": "desk",
    "entity": {"table": "people", "key": "who", "anchor": "came"},
    "facts": {"tickets": {"table": "tickets", "date": SETTLED, "dates": {"touched": "greatest(resolved_at, updated_at)", "changed": "updated_at"},
                          "entity": "who", "previous": {"before": "ticket"}, "watermark": False}},
    "dimensions": {"last_ticket": {"fact": "tickets", "expr": "ticket", "take": "last"}},
    "measures": {"minutes": {"fact": "tickets", "agg": "sum", "expr": "minutes"}, "touched": {"fact": "tickets", "agg": "sum", "expr": "minutes", "date": "touched"},
                 "after_one": {"fact": "tickets", "agg": "sum", "expr": "minutes", "where": "before = 1"},
                 "after_six": {"fact": "tickets", "agg": "sum", "expr": "minutes", "where": "before = 6"}},
    "funnels": {"again": {"fact": "tickets", "within": "60 days", "steps": {"quick": "minutes < 100", "slow": "minutes > 30"}}},
}
JAN, FEB, MAR = dt.date(2026, 1, 1), dt.date(2026, 2, 1), dt.date(2026, 3, 1)
AS_OF = "2026-03-15"


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(ROWS)
    yield c
    c.close()


def _raw(**fact) -> dict:
    raw = copy.deepcopy(RAW)
    raw["facts"]["tickets"].update(fact)
    return raw


def _both(con, raw: dict, req: dict) -> list[tuple]:
    """The engine's rows, equal to those of the reference (which reads the request and SEMANTICS, not the engine's SQL)."""
    model = build(raw)
    got = con.execute(Engine(model).sql(req)).fetchall()
    ref = with_roles(model)
    want = Evaluator(ref, con, Data(ref, con)).answer(req)
    key = lambda r: tuple((v is None, str(v)) for v in r)
    assert sorted(map(tuple, got), key=key) == sorted(map(tuple, want), key=key)
    return got


def test_the_tickets_by_month_counted_by_hand(con):
    assert _both(con, RAW, {"measures": ["minutes"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}) == [(JAN, 350), (FEB, 40), (MAR, 80)]


def test_another_date_of_the_row_is_sql_too(con):
    """The later of the two moments: ticket 1 moves to February, ticket 4 stays in March, a missing moment is no later one."""
    q = {"measures": ["touched", "minutes"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    assert _both(con, RAW, q) == [(JAN, 340, 350), (FEB, 50, 40), (MAR, 80, 80)]


def test_life_cohorts_as_of_and_the_hour_follow_the_date(con):
    """Ann came on 5 January, bob on the 10th: thirty days hold 10 + 20 of hers and 320 + 40 of his. As of 4 February bob's
    ticket of the 5th is not known, though the table has it, and ann's ticket changed on the 3rd stays on 10 January."""
    assert _both(con, RAW, {"measures": ["minutes@D30"], "by": ["cohort_day"], "as_of": AS_OF}) == [(dt.date(2026, 1, 5), 30), (dt.date(2026, 1, 10), 360)]
    assert _both(con, RAW, {"measures": ["minutes"], "by": ["month"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-02-04"}) == [(JAN, 350), (FEB, 0)]
    hours = _both(con, RAW, {"measures": ["minutes"], "by": ["hour"], "fill": False, "period": ["2026-01-01", "2026-01-31"], "as_of": AS_OF})
    assert hours == [(dt.datetime(2026, 1, 10, 7), 320), (dt.datetime(2026, 1, 10, 9), 10), (dt.datetime(2026, 1, 31, 23), 20)]


def test_the_order_of_rows_is_that_of_the_date(con):
    """Bob's tickets go 6, 3, 4 (by the last change alone 6, 4, 3): after ticket 6 comes the one of 40 minutes, his last is 4."""
    assert con.execute(Engine(build(RAW)).sql({"measures": ["after_one", "after_six"], "as_of": AS_OF})).fetchall() == [(20, 40)]
    got = _both(con, RAW, {"measures": ["minutes"], "by": ["last_ticket"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF})
    assert got == [(2, 30), (4, 440)]


def test_the_order_of_intervals_is_that_of_a_start_written_as_sql(con):
    """`previous` beside a `from` in SQL, the earlier moment: bob's 6 (9 January), 4 (1 February), 3 (5 February): one row after 6, one after 4."""
    raw = _raw()
    raw["facts"]["runs"] = {"table": "tickets", "from": "least(resolved_at, updated_at)", "until_next": "who", "entity": "who", "previous": {"was": "ticket"}}
    raw["measures"] |= {"next_minutes": {"fact": "runs", "agg": "sum", "expr": "minutes * was", "read": "started", "where": "who = 'bob'"}}
    assert con.execute(Engine(build(raw)).sql({"measures": ["next_minutes"], "as_of": AS_OF})).fetchall() == [(80 * 6 + 40 * 4,)]


@pytest.mark.parametrize("fact", [{}, {"time": SETTLED}, {"date": "CAST(coalesce(resolved_at, updated_at) AS DATE)", "time": "coalesce(resolved_at, updated_at)"}])
def test_a_funnel_goes_by_the_date_or_the_time_as_sql(con, fact):
    """From a quick ticket (under 100 minutes) to a slow one (over 30) within 60 days: ann has quick ones only; bob's ticket of
    5 February is both, and the slow one of 10 January came before it. By hour the time is read, not the day."""
    raw = _raw(**fact)
    assert _both(con, raw, {"measures": ["again.quick", "again.slow"], "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-04-30"}) == [(1, 0)]
    assert _both(con, raw, {"measures": ["again.quick", "again.slow"], "period": ["2026-01-01", "2026-02-28"], "as_of": "2026-05-30"}) == [(2, 1)]
    by_hour = _both(con, raw, {"measures": ["minutes"], "by": ["hour_of_day"], "fill": False, "as_of": AS_OF, "period": ["2026-01-01", "2026-01-31"]})
    assert by_hour == [(7, 320), (9, 10), (23, 20)]


def test_the_last_day_of_the_data_is_the_latest_of_the_sql(con):
    """`watermark: true` over the dates as SQL: 20 March, the change of ticket 7; nothing after it is known, April is empty and not 0."""
    q = {"measures": ["minutes"], "by": ["month"], "period": ["2026-03-01", "2026-04-30"], "as_of": "2026-04-30"}
    assert _both(con, _raw(watermark=True), q) == [(MAR, 720), (dt.date(2026, 4, 1), None)]


def test_columns_of_instants_are_read_in_the_zone(con):
    """The moments as instants: 31 January 23:30 in New York is 1 February in UTC. The day is that of the zone the request reads."""
    con.execute("CREATE OR REPLACE TABLE tickets_tz AS SELECT * REPLACE (timezone('America/New_York', resolved_at) AS resolved_at, "
                "timezone('America/New_York', updated_at) AS updated_at) FROM tickets")
    raw = _raw(table="tickets_tz") | {"timezone": "America/New_York", "tables": {"tickets_tz": {"zoned": ["resolved_at", "updated_at"]}}}
    q = {"measures": ["minutes", "touched"], "by": ["month"], "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}
    assert _both(con, raw, q) == [(JAN, 350, 340), (FEB, 40, 50), (MAR, 80, 80)]
    assert _both(con, raw, {**q, "timezone": "UTC"}) == [(JAN, 330, 320), (FEB, 60, 70), (MAR, 80, 80)]
    assert con.execute(Engine(build(raw)).sql({"measures": ["after_one", "after_six"], "as_of": AS_OF})).fetchall() == [(20, 40)]


@pytest.mark.parametrize("fact, message", [
    ({"date": "{last_ticket}"}, r"fact tickets: date: \{last_ticket\} is a first or last value; a row takes a column of a table it joins"),
    ({"date": "people.came"}, "fact tickets: date: reads people"),
    ({"date": "coalesce(resolved_at,"}, "fact tickets: date: "),
    ({"dates": {"touched": SETTLED}}, "fact tickets: dates: touched is the fact's own date"),
    ({"time": 7}, "fact tickets: time: a column or an SQL expression over tickets"),
])
def test_what_is_no_moment_of_the_row_is_refused(fact, message):
    with pytest.raises(ModelError, match=message):
        build(_raw(**fact))


def test_every_dialect_reads_both_columns():
    for name in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        for raw in (RAW, _raw(date=f"CAST({SETTLED} AS DATE)", time=SETTLED, watermark=True)):
            engine = Engine(build(raw), dialect=name)
            for measures, by in ((["minutes", "touched", "minutes@D30", "after_one"], ["month", "last_ticket"]), (["minutes"], ["hour"]), (["again.quick", "again.slow"], [])):
                sql = engine.sql({"measures": measures, "by": by, "period": ["2026-01-01", "2026-03-31"], "as_of": AS_OF}).replace('"', "").replace("[", "").replace("]", "")
                assert "coalesce(tickets.resolved_at, tickets.updated_at)" in sql.lower(), (name, measures, sql)


def test_check_names_a_column_the_sql_reads_and_the_table_lacks(con):
    raw = _raw(date="coalesce(resolved_at, closed_at)", time="coalesce(resolved_at, shut_at)")
    said = str(Engine(build(raw)).check(con))
    assert "closed_at" in said and "shut_at" in said


def test_a_document_read_untrusted_brings_no_file_in_a_date():
    """An Ossie document written by this library keeps the SQL of a date; one from a stranger is held to the same list of functions as any SQL."""
    doc = to_osi(RAW).document
    assert from_osi(doc, trust=True).model["facts"]["tickets"]["date"].lower() == SETTLED
    for key, value in (("date", "(SELECT max(x) FROM read_csv('secret'))"), ("time", "getenv('HOME')"), ("dates", {"touched": "getenv('HOME')"})):
        got = from_osi(to_osi(_raw(**{key: value})).document)
        assert "tickets" not in (got.model.get("facts") or {}) or "HOME" not in str(got.model) and "secret" not in str(got.model), key
        assert any("tickets" in n and "not allowed" in n for n in got.notes), (key, got.notes)
