"""A day beside a time on ClickHouse: a row is on the day its own column shows, whatever type the column has and whatever zone the
server or the session is in. Rows in the last hours of a day and of as_of, where a midnight taken in another zone loses or adds them;
counted by hand from the rows written out."""
from __future__ import annotations

import datetime as dt

import pytest

from maratus import Engine, build

TIMES = ["2026-03-29 23:30:00", "2026-03-30 00:30:00", "2026-03-30 21:30:00", "2026-03-30 23:30:00", "2026-03-31 00:30:00"]      # 1, 3 and 1 of a day
TYPES = ["DateTime", "DateTime('UTC')", "DateTime('America/New_York')", "DateTime('Asia/Tokyo')", "DateTime64(3)", "DateTime64(6, 'UTC')"]
ZONES = ["", "America/Los_Angeles", "Asia/Tokyo"]          # of the session; "": the server's own
RAW = {"name": "late", "tables": {"dt_people": {"key": "id"}}, "entity": {"table": "dt_people", "key": "id", "anchor": "joined"},
       "facts": {"visits": {"table": "dt_visits", "date": "seen", "entity": "person"}, "levels": {"table": "dt_levels", "from": "since", "until_next": "person", "entity": "person"}},
       "dimensions": {"level_then": {"fact": "levels", "expr": "level"}},
       "measures": {"visits": {"fact": "visits", "agg": "count"}, "last_hours": {"fact": "visits", "agg": "count", "where": "seen >= DATE '2026-03-30' AND seen < CAST(DATE '2026-03-30' + 1 AS DATE)"}}}


@pytest.fixture(scope="module", params=ZONES)
def session(request, backend):
    if backend.name != "clickhouse":
        pytest.skip("the types and the session's zone are ClickHouse's")
    settings = {"session_timezone": request.param} if request.param else {}

    def ask(sql: str):
        return [tuple(r) for r in backend.other.client.query(sql, settings=settings).result_rows]

    def make(table: str, columns: str, rows: list[tuple]) -> None:
        backend.other.client.command(f"DROP TABLE IF EXISTS {table}")
        backend.other.client.command(f"CREATE TABLE {table} ({columns}) ENGINE = MergeTree ORDER BY tuple()", settings=settings)
        values = ", ".join("(" + ", ".join(f"'{v}'" if isinstance(v, str) else str(v) for v in r) + ")" for r in rows)
        backend.other.client.command(f"INSERT INTO {table} VALUES {values}", settings=settings)
    make("dt_people", "id Int32, joined Date", [(1, "2026-03-01")])
    return ask, make


@pytest.mark.parametrize("day", ["Date", "Date32"])
@pytest.mark.parametrize("kind", TYPES)
def test_a_row_is_on_the_day_its_column_shows(session, kind, day):
    """By day 1, 3 and 1; as of the 30th the first four; the same three by a condition of the model. The level that starts on the
    31st (a day, of either type) is the last row's only."""
    ask, make = session
    make("dt_visits", f"person Int32, seen {kind}", [(1, x) for x in TIMES])
    make("dt_levels", f"person Int32, since {day}, level Int32", [(1, "2026-03-01", 1), (1, "2026-03-31", 2)])
    engine = Engine(build(RAW), dialect="clickhouse")

    def rows(**q):
        return ask(engine.compile({"measures": ["visits"], **q}).sql)
    march = {n: dt.date(2026, 3, n) for n in (29, 30, 31)}
    assert rows(by=["day"], as_of="2026-03-31", period=["2026-03-29", "2026-03-31"]) == [(march[29], 1), (march[30], 3), (march[31], 1)]
    assert rows(as_of="2026-03-30") == [(4,)] and rows(as_of="2026-03-29") == [(1,)] and rows(as_of="2026-03-31") == [(5,)]
    assert rows(measures=["last_hours"], as_of="2026-03-31") == [(3,)]
    assert rows(by=["level_then"], as_of="2026-03-31") == [(1, 4), (2, 1)]
