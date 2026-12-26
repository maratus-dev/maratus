"""CAST(day AS TIMESTAMP) is midnight of that day on every database, whatever the zone of its server: ClickHouse's plain DateTime is
in the server's zone, so beside a time in UTC a day began the evening before; and its Date ends where 1970 begins. The answers are counted by hand."""
from __future__ import annotations

import datetime as dt

import pytest
import sqlglot

from maratus.dialect import dialect


@pytest.fixture(scope="module")
def times(con, backend):
    con.execute("CREATE OR REPLACE TABLE ct_rows AS SELECT * FROM (VALUES (1, DATE '2026-03-01', TIMESTAMP '2026-03-01 00:20:00.5'), "
                "(2, DATE '2026-07-01', TIMESTAMP '2026-07-01 23:50:00'), (3, DATE '1960-01-05', TIMESTAMP '1960-01-05 12:00:00')) r(id, d, ts)")
    backend.load(["ct_rows"])
    return lambda sql: [tuple(r) for r in backend.query(dialect(backend.name).finish(sqlglot.parse_one(sql, read="duckdb")))]


def test_a_day_beside_times_stays_its_day(times):
    """Days and times stacked in one column: each row is on its own day, in winter, in summer and before 1970."""
    days = [dt.date(2026, 3, 1), dt.date(2026, 7, 1), dt.date(1960, 1, 5)]
    got = times("SELECT u.id AS id, CAST(u.t AS DATE) AS d FROM (SELECT id, ts AS t FROM ct_rows UNION ALL SELECT id + 10 AS id, CAST(d AS TIMESTAMP) AS t FROM ct_rows) AS u ORDER BY 1")
    assert got == [(i + k, d) for k in (0, 10) for i, d in enumerate(days, 1)]


def test_midnight_is_before_the_times_of_its_day(times):
    """Every time of the three is after its day's midnight, one of them by half a second past 00:20, and before the next one's."""
    got = times("""SELECT id, CASE WHEN ts > CAST(d AS TIMESTAMP) THEN 1 ELSE 0 END AS after, CASE WHEN ts < CAST(d AS TIMESTAMP) + INTERVAL 1 DAY THEN 1 ELSE 0 END AS before,
                          CASE WHEN CAST(ts AS TIMESTAMP) > TIMESTAMP '2026-03-01 00:20:00' THEN 1 ELSE 0 END AS late FROM ct_rows ORDER BY 1""")
    assert got == [(1, 1, 1, 1), (2, 1, 1, 1), (3, 1, 1, 0)]


def test_a_date_written_as_text_may_be_of_another_century(times, backend):
    """strptime reads a birth date of 1960 and of 1860, and the time of day where the format has one."""
    if backend.name == "pg_duckdb":
        pytest.skip("strptime is written as PostgreSQL's to_timestamp(text, format), which DuckDB inside it does not have")
    got = times("""SELECT x.id AS id, CAST(strptime(x.t, '%d.%m.%Y') AS DATE) AS d FROM (SELECT 1 AS id, '05.01.1960' AS t UNION ALL SELECT 2, '05.01.1860'
                   UNION ALL SELECT 3, '31.12.2024') AS x ORDER BY 1""")
    assert got == [(1, dt.date(1960, 1, 5)), (2, dt.date(1860, 1, 5)), (3, dt.date(2024, 12, 31))]
    got = times("SELECT CAST(CASE WHEN strptime('05.01.1960 13:45', '%d.%m.%Y %H:%M') = TIMESTAMP '1960-01-05 13:45:00' THEN 1 ELSE 0 END AS INTEGER) AS same")
    assert got == [(1,)]


def test_the_last_microsecond_is_on_its_day(times):
    """A cast to a time keeps the microseconds: Trino's plain TIMESTAMP is one of milliseconds and rounds 23:59:59.999999 to the next midnight."""
    assert times("SELECT CAST(TIMESTAMP '2026-03-01 23:59:59.999999' AS DATE) AS d") == [(dt.date(2026, 3, 1),)]
