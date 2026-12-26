"""One clock for the day, the hour and the hours between two times on ClickHouse, whatever zone the column, the session and the server are in:
the clock the column shows. The hours of a column in a zone that is not UTC were counted from UTC and its days were not. Two intervals
lie over the nights the clocks change in Europe (29 March and 25 October 2026): 24 hours as they are written, 23 and 25 where the model says that
the columns hold instants (`zoned`). Counted by hand."""
from __future__ import annotations

import datetime as dt

import pytest

from maratus import Engine, build

TYPES = ["DateTime", "DateTime('UTC')", "DateTime('America/New_York')", "DateTime('Europe/Budapest')", "DateTime64(3)", "DateTime64(6, 'UTC')"]
ZONES = ["", "America/Los_Angeles", "Asia/Tokyo"]          # of the session; "": the server's own
# 2 h 30 min over midnight, half an hour in the last hour of the 10th, a day over each of the two nights
SPELLS = [(1, "2026-01-05 22:30:00", "2026-01-06 01:00:00"), (2, "2026-01-10 23:15:00", "2026-01-10 23:45:00"),
          (3, "2026-03-28 12:00:00", "2026-03-29 12:00:00"), (4, "2026-10-24 12:00:00", "2026-10-25 12:00:00")]


def model(zoned: bool = False) -> dict:
    return {"name": "clock", "tables": {"oc_people": {"key": "id"}, **({"oc_spells": {"zoned": ["began", "ended"]}} if zoned else {})},
            **({"timezone": "Europe/Budapest"} if zoned else {}), "entity": {"table": "oc_people", "key": "id", "anchor": "joined"},
            "facts": {"starts": {"table": "oc_spells", "date": "began", "entity": "person"}, "spells": {"table": "oc_spells", "from": "began", "to": "ended", "entity": "person"}},
            "dimensions": {"spell": {"table": "oc_spells"}},
            "measures": {"starts": {"fact": "starts", "agg": "count"}, "late": {"fact": "starts", "agg": "count", "where": "began >= TIMESTAMP '2026-01-10 23:15:00' AND began < TIMESTAMP '2026-03-28 12:00:00'"},
                         "hours": {"fact": "spells", "agg": "sum", "read": "duration", "unit": "hours"},
                         "after_midnight": {"fact": "starts", "agg": "sum", "expr": "epoch(ended) - epoch(CAST(CAST(ended AS DATE) AS TIMESTAMP))"}}}


@pytest.fixture(scope="module", params=ZONES)
def session(request, backend):
    if backend.name != "clickhouse":
        pytest.skip("the types and the session's zone are ClickHouse's")
    settings = {"session_timezone": request.param} if request.param else {}

    def ask(engine: Engine, q: dict) -> list[tuple]:
        return [tuple(r) for r in backend.other.client.query(engine.compile({"as_of": "2026-12-31", **q}).sql, settings=settings).result_rows]

    def run(sql: str) -> None:
        backend.other.client.command(sql, settings=settings)

    def make(kind: str) -> None:
        for sql in ("DROP TABLE IF EXISTS oc_people", "CREATE TABLE oc_people (id Int32, joined Date) ENGINE = MergeTree ORDER BY id", "INSERT INTO oc_people VALUES (1, '2026-01-01')",
                    "DROP TABLE IF EXISTS oc_spells", f"CREATE TABLE oc_spells (spell Int32, person Int32, began {kind}, ended {kind}) ENGINE = MergeTree ORDER BY spell",
                    "INSERT INTO oc_spells VALUES " + ", ".join(f"({i}, 1, '{a}', '{b}')" for i, a, b in SPELLS)):
            run(sql)
    return ask, make, run


@pytest.mark.parametrize("kind", TYPES)
def test_times_are_read_as_they_are_written(session, kind):
    ask, make, _ = session
    make(kind)
    engine = Engine(build(model()), dialect="clickhouse")
    assert ask(engine, {"measures": ["hours"], "by": ["spell"]}) == [(1, 2.5), (2, 0.5), (3, 24.0), (4, 24.0)]
    hours = {r[0]: r[1] for r in ask(engine, {"measures": ["starts"], "by": ["hour"], "period": ["2026-01-05", "2026-01-10"]}) if r[1]}
    assert {h.replace(tzinfo=None): n for h, n in hours.items()} == {dt.datetime(2026, 1, 5, 22): 1, dt.datetime(2026, 1, 10, 23): 1}
    assert [r for r in ask(engine, {"measures": ["starts"], "by": ["hour_of_day"]}) if r[1]] == [(12, 2), (22, 1), (23, 1)]
    assert ask(engine, {"measures": ["late"]}) == [(1,)]                      # from the second spell's start, that moment included, to the third's
    assert ask(engine, {"measures": ["after_midnight"], "by": ["spell"]}) == [(1, 3600.0), (2, 85500.0), (3, 43200.0), (4, 43200.0)]


def test_between_instants_it_is_the_time_that_passed(session):
    """The same clock times in Budapest, the columns declared: the night of 29 March has an hour less, that of 25 October one more."""
    ask, make, _ = session
    make("DateTime('Europe/Budapest')")
    engine = Engine(build(model(zoned=True)), dialect="clickhouse")
    assert ask(engine, {"measures": ["hours"], "by": ["spell"]}) == [(1, 2.5), (2, 0.5), (3, 23.0), (4, 25.0)]


@pytest.mark.parametrize("day", ["Date", "Date32"])
@pytest.mark.parametrize("kind", TYPES)
def test_a_state_from_a_time_read_on_a_day(session, kind, day):
    """A level that changes at 23:30 on the 30th and at 00:30 on the 31st, read by rows that have a day: they are at its midnight, so those of the
    30th are on level 1 and those of the 31st on 2, not yet on 3."""
    ask, make, run = session
    make(kind)
    for sql in ("DROP TABLE IF EXISTS oc_levels", f"CREATE TABLE oc_levels (person Int32, since {kind}, level Int32) ENGINE = MergeTree ORDER BY since",
                "INSERT INTO oc_levels VALUES (1, '2026-03-01 08:00:00', 1), (1, '2026-03-30 23:30:00', 2), (1, '2026-03-31 00:30:00', 3)",
                "DROP TABLE IF EXISTS oc_days", f"CREATE TABLE oc_days (person Int32, day {day}, n Int32) ENGINE = MergeTree ORDER BY day",
                "INSERT INTO oc_days VALUES (1, '2026-03-30', 10), (1, '2026-03-31', 100), (1, '2026-04-01', 1000)"):
        run(sql)
    raw = model()
    raw["facts"] |= {"levels": {"table": "oc_levels", "from": "since", "until_next": "person", "entity": "person"}, "sales": {"table": "oc_days", "date": "day", "entity": "person"}}
    raw["dimensions"]["level_then"] = {"fact": "levels", "expr": "level"}
    raw["measures"]["sold"] = {"fact": "sales", "agg": "sum", "expr": "n"}
    assert ask(Engine(build(raw), dialect="clickhouse"), {"measures": ["sold"], "by": ["level_then"]}) == [(1, 10), (2, 100), (3, 1000)]
