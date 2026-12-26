"""Episodes: sessions of a fact of intervals (`sessions: {stay: 0 days}` on a fact with `from`), and when a group of its rows ends (`agg: end`).
Counted by hand from the nine rows below; the plausible wrong answer beside each number differs."""
from __future__ import annotations

import copy
import datetime as dt
from typing import Any

import duckdb
import pytest
from reference import Evaluator, with_roles

from maratus import Engine, ModelError, build
from maratus.derived import standing
from maratus.dialect import DuckDB


def M(day: int) -> dt.date:
    return dt.date(2026, 5, day)


# Patient a: 1-10 May, an examination inside it on 3-5 May, moved to a ward on the day the first row ends (10-12 May), back a day later (13-14 May),
# since 20 May and not left, with an examination inside that too. Patient b: 2-3 May, inside a's stay; a row without a start. A row of nobody.
# The rows are stored out of order.
STAYS = """CREATE TABLE stays AS SELECT * FROM (VALUES
    (3, 'a', DATE '2026-05-10', DATE '2026-05-12', 'ward',   10),
    (1, 'a', DATE '2026-05-01', DATE '2026-05-10', 'urgent', 100),
    (2, 'a', DATE '2026-05-03', DATE '2026-05-05', 'x-ray',  5),
    (6, 'a', DATE '2026-05-25', DATE '2026-05-26', 'x-ray',  5),
    (4, 'a', DATE '2026-05-13', DATE '2026-05-14', 'ward',   10),
    (5, 'a', DATE '2026-05-20', NULL,              'ward',   40),
    (7, 'b', DATE '2026-05-02', DATE '2026-05-03', 'urgent', 100),
    (8, 'b', NULL,              DATE '2026-05-30', 'ward',   1),
    (9, NULL, DATE '2026-05-01', DATE '2026-05-02', 'ward',  1)) t(id, who, came, gone, place, cost)"""
RAW: dict[str, Any] = {
    "tables": {"episodes": {"groups": {"of": "stays", "per": "stay", "order": ["came", "id"], "columns": {
        "patient": {"agg": "min", "expr": "who"}, "started": {"agg": "min", "expr": "came"}, "ended": {"agg": "end"}, "parts": {"agg": "count"},
        "first_place": {"agg": "first", "expr": "place"}, "last_place": {"agg": "last", "expr": "place"}, "cost": {"agg": "sum"}}}}},
    "facts": {"stays": {"table": "stays", "from": "came", "to": "gone", "sessions": {"stay": {"pause": "0 days", "per": "who"}}, "joins": {"episodes": "stay"}},
              "episodes": {"table": "episodes", "date": "started", "dates": {"discharges": "ended"}},
              "in_house": {"table": "episodes", "from": "started", "to": "ended"}},
    "dimensions": {"stay": {"table": "stays"}, "place": {"table": "stays"}, "first_place": {"table": "episodes"}, "last_place": {"table": "episodes"}},
    "measures": {"episodes": {"fact": "episodes", "agg": "count"}, "closed": {"fact": "episodes", "agg": "count", "where": "ended IS NOT NULL"},
                 "discharges": {"fact": "episodes", "agg": "count", "date": "discharges"},
                 "days": {"fact": "episodes", "agg": "avg", "expr": "date_diff('day', started, ended)"}, "cost": {"fact": "episodes", "agg": "sum", "expr": "cost"},
                 "beds": {"fact": "in_house", "agg": "count"}, "bed_days": {"fact": "stays", "agg": "count_distinct", "expr": "stay", "read": "each_day"},
                 "seen": {"fact": "stays", "agg": "count_distinct", "expr": "stay", "read": "touching"}},
}
DIALECTS = ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql"]


@pytest.fixture(scope="module")
def con():
    con = duckdb.connect()
    con.execute(STAYS)
    return con


def with_stay(fact: dict[str, Any] | None = None, **spec: Any) -> dict[str, Any]:
    raw = copy.deepcopy(RAW)
    raw["facts"]["stays"]["sessions"]["stay"] |= spec
    raw["facts"]["stays"] |= fact or {}
    return raw


def read(raw: dict[str, Any], con: Any, columns: str, table: str = "stays", as_of: dt.date | None = None) -> list[tuple]:
    from dataclasses import replace
    model = replace(build(raw), read_to=as_of)
    return con.execute(DuckDB().finish(f"SELECT {columns} FROM {standing(model, table, None, DuckDB())} AS x ORDER BY 1, 2")).fetchall()


def keys(raw: dict[str, Any], con: Any) -> dict[int, str | None]:
    return dict(read(raw, con, "x.id, x.stay"))


def test_the_episodes_counted_by_hand(con):
    """The ward of 10 May starts where the urgent stay ends: one episode of rows 1 to 3 (by the end of the row before, the examination's 5 May, it is
    another: five episodes of a and b for four). 13 May is a day after 12 May: another, unless the pause is a day. The stay of 20 May is open: the
    examination of 25 May is in it. b's stay lies inside a's and is b's own."""
    want = {1: "a#1", 2: "a#1", 3: "a#1", 4: "a#2", 5: "a#3", 6: "a#3", 7: "b#1", 8: None, 9: None}
    assert keys(with_stay(), con) == want
    assert keys(with_stay(pause="1 day"), con) == {**want, 4: "a#1", 5: "a#2", 6: "a#2"}
    assert keys(with_stay(pause="23 hours"), con) == want
    assert set(keys(with_stay(pause="6 days"), con).values()) == {"a#1", "b#1", None}
    assert keys(with_stay({"open": "2026-05-10"}), con)[4] == "a#1"        # a marker day: the first row never ended, all that follow are in it


def test_the_last_day_a_row_holds_touches_the_day_after(con):
    """The same numbers as the last day held: 12 and 13 May touch, 14 and 20 May do not; as `to`, 12 and 13 May are a day apart."""
    raw = copy.deepcopy(RAW)
    raw["facts"]["stays"]["last_day"] = raw["facts"]["stays"].pop("to")
    raw["facts"]["in_house"]["last_day"] = raw["facts"]["in_house"].pop("to")
    assert keys(raw, con) == {1: "a#1", 2: "a#1", 3: "a#1", 4: "a#1", 5: "a#2", 6: "a#2", 7: "b#1", 8: None, 9: None}
    assert read(raw, con, "x.stay, x.started, x.ended", "episodes") == [("a#1", M(1), M(14)), ("a#2", M(20), None), ("b#1", M(2), M(3))]
    # on its last day a stay is not over: on 14 May a#1 is still there, on 15 May not; b left on 4 May, the day after its last
    for as_of, closed, beds in (("2026-05-14", 1, 1), ("2026-05-15", 2, 0)):
        assert ask(raw, con, as_of, "closed", "beds") == [(closed, beds)]


def ask(raw: dict[str, Any], con: Any, as_of: str, *measures: str, **more: Any) -> list[tuple]:
    """The engine's rows, which the reference gives too."""
    model, q = build(raw), {"measures": list(measures), "as_of": as_of, **more}
    got = [tuple(r) for r in Engine(model, con=con).run(q).rows]
    want = Evaluator(with_roles(model), con).answer(q)
    assert [r[:len(w)] for r, w in zip(got, want, strict=True)] == want, q
    return got


def test_what_an_episode_has(con):
    """a#1 is 11 days long, from the urgent ward to the ward, and cost 115; the three that are over last 11, 1 and 1 days on average 13/3 (the rows of
    `stays`, one by one, 9, 2, 2, 1, 1 and 1). a#3 has no end: the greatest end of its rows, 26 May, is that of the examination inside it."""
    assert read(RAW, con, "x.stay, x.started, x.ended, x.first_place, x.last_place, x.cost, x.parts", "episodes") == [
        ("a#1", M(1), M(12), "urgent", "ward", 115.0, 3), ("a#2", M(13), M(14), "ward", "ward", 10.0, 1),
        ("a#3", M(20), None, "ward", "x-ray", 45.0, 2), ("b#1", M(2), M(3), "urgent", "urgent", 100.0, 1)]
    assert ask(RAW, con, "2026-05-31", "episodes", "closed", "discharges", "days", period=["2026-05-01", "2026-05-31"]) == [(4, 3, 3, pytest.approx(13 / 3))]
    assert ask(RAW, con, "2026-05-31", "episodes", "cost", by=["first_place"]) == [("urgent", 2, 215), ("ward", 2, 55)]


def test_a_past_day_does_not_know_a_later_end_or_row(con):
    """As of 4 May a's stay has two rows, neither with an end that is known: 10 May, as the table holds it now, would close it. As of 11 May the first row is over and
    the ward's is not; as of 12 May the stay is. The key of a row is the same on every day, and what comes later joins nothing that was apart."""
    ends = {day: dict(read(RAW, con, "x.stay, x.ended", "episodes", as_of=M(day))) for day in (4, 11, 12, 13, 31)}
    assert ends == {4: {"a#1": None, "b#1": M(3)}, 11: {"a#1": None, "b#1": M(3)}, 12: {"a#1": M(12), "b#1": M(3)},
                    13: {"a#1": M(12), "a#2": None, "b#1": M(3)}, 31: {"a#1": M(12), "a#2": M(14), "a#3": None, "b#1": M(3)}}
    assert [ask(RAW, con, f"2026-05-{d:02}", "episodes", "closed", "beds") for d in (4, 11, 12, 13, 19, 31)] == [
        [(2, 1, 1)], [(2, 1, 1)], [(2, 2, 0)], [(3, 2, 1)], [(3, 3, 0)], [(4, 3, 1)]]
    marked = with_stay({"watermark": "min(DATE '2026-05-11')"})          # the log ends on 11 May: on the 31st nothing later is known either
    assert ask(marked, con, "2026-05-31", "episodes", "closed") == [(2, 1)]


def test_where_the_rows_of_episodes_end_is_said(con):
    """The latest stay starts on 25 May: the episodes in force after it are counted, those that begin or end there may not be loaded."""
    def said(measure: str) -> str:
        got = Engine(build(RAW), con=con).run({"measures": [measure], "period": ["2026-05-01", "2026-05-31"], "as_of": "2026-05-31"})
        return next(str(n) for n in got.notes if n.code == "DATA_ENDS")
    assert "the latest row of stays starts on 2026-05-25" in said("beds") and "counts the rows that still hold" in said("beds")
    assert "none that starts after 2026-05-25 is loaded" in said("episodes") and "still hold" not in said("episodes")


def test_a_period_cuts_no_episode(con):
    """11 to 20 May holds a day of the ward's row, whose episode began on 1 May in urgent care: two episodes of urgent care and ward are touched
    there, not three that begin there; by day each is counted once however many rows of it hold."""
    span = {"period": ["2026-05-11", "2026-05-20"]}
    assert ask(RAW, con, "2026-05-31", "seen", by=["first_place"], **span) == [("urgent", 1), ("ward", 2)]
    assert ask(RAW, con, "2026-05-31", "seen", by=["stay"], **span) == [("a#1", 1), ("a#2", 1), ("a#3", 1)]
    assert ask(RAW, con, "2026-05-31", "bed_days", period=["2026-05-03", "2026-05-04"]) == [(2,)]         # row 1 and the examination inside it: a day each, not two
    assert ask(RAW, con, "2026-05-31", "episodes", "beds", by=["week"], filters={"last_place": ["ward"]}) == [(dt.date(2026, 4, 27), 1, 1), (M(4), 0, 1), (M(11), 1, 0)]


def test_only_the_rows_that_make_episodes(con):
    """Without the examinations and the urgent ward: a's rows 3, 4 and 5 are three episodes, not one more for what lies between. A row left out is in
    none, though it holds at the same time."""
    raw = with_stay(where="place = 'ward'")
    assert keys(raw, con) == {1: None, 2: None, 3: "a#1", 4: "a#2", 5: "a#3", 6: None, 7: None, 8: None, 9: None}
    assert ask(raw, con, "2026-05-31", "episodes", "closed", "cost") == [(3, 2, 60)]
    hits = {"facts": {"stays": {"table": "stays", "date": "came", "sessions": {"stay": {"pause": "5 days", "per": "who", "where": "place <> 'x-ray'"}}}},
            "measures": {"n": {"fact": "stays", "agg": "count_distinct", "expr": "stay"}}}
    assert keys(hits, con) == {1: "a#1", 2: None, 3: "a#2", 4: "a#2", 5: "a#3", 6: None, 7: "b#1", 8: None, 9: None}        # of rows at a moment too
    assert ask(hits, con, "2026-05-31", "n") == [(4,)]


def test_the_time_between_instants_is_the_time_that_passed():
    """In Berlin the clocks go back on 25 October at 03:00: an outage until 02:50 (00:50 UTC) and one from 02:20 (01:20 UTC) are half an hour apart, on the
    wall they overlap; in March 01:50 and 03:10 are 20 minutes. Of rows that start together and of one that ends before it starts nothing is lost."""
    con = duckdb.connect()
    con.execute("""CREATE TABLE stays AS SELECT * FROM (VALUES
        (1, 'm', TIMESTAMPTZ '2026-10-25 00:10:00+00', TIMESTAMPTZ '2026-10-25 00:50:00+00'), (2, 'm', TIMESTAMPTZ '2026-10-25 01:20:00+00', TIMESTAMPTZ '2026-10-25 01:30:00+00'),
        (3, 'm', TIMESTAMPTZ '2026-03-29 00:10:00+00', TIMESTAMPTZ '2026-03-29 00:50:00+00'), (4, 'm', TIMESTAMPTZ '2026-03-29 01:10:00+00', TIMESTAMPTZ '2026-03-29 01:30:00+00'),
        (5, 'm', TIMESTAMPTZ '2026-06-01 10:00:00+00', TIMESTAMPTZ '2026-06-01 09:00:00+00'), (6, 'm', TIMESTAMPTZ '2026-06-01 10:00:00+00', NULL),
        (7, 'm', TIMESTAMPTZ '2026-06-01 10:25:00+00', TIMESTAMPTZ '2026-06-01 10:26:00+00')) t(id, who, came, gone)""")
    raw = with_stay(pause="25 minutes")
    raw |= {"timezone": "Europe/Berlin"}
    raw["tables"]["stays"] = {"zoned": ["came", "gone"]}
    raw["tables"]["episodes"]["groups"] |= {"order": ["came", "id"], "columns": {"started": {"agg": "min", "expr": "came"}, "ended": {"agg": "end"}}}
    raw["dimensions"] = {"stay": {"table": "stays"}}
    raw["measures"] = {k: raw["measures"][k] for k in ("episodes", "closed", "beds")}
    assert keys(raw, con) == {3: "m#1", 4: "m#1", 5: "m#2", 6: "m#2", 7: "m#2", 1: "m#2", 2: "m#2"}      # nothing ends the outage of 1 June
    con.execute("DELETE FROM stays WHERE id = 6")
    assert keys(raw, con) == {3: "m#1", 4: "m#1", 5: "m#2", 7: "m#2", 1: "m#3", 2: "m#4"}
    for q in ({"by": ["month"]}, {"timezone": "UTC"}):
        ask(raw, con, "2026-12-31", "episodes", "closed", "beds", **q)


REQUESTS: list[dict[str, Any]] = [
    {"measures": ["episodes", "closed", "discharges", "beds", "bed_days", "seen"], "by": ["week"], "totals": True},
    {"measures": ["seen", "cost", "days"], "by": ["first_place"], "period": ["2026-05-03", "2026-05-13"]},
    {"measures": ["bed_days", "seen"], "by": ["last_place", "place"]},
    {"measures": ["beds", "discharges"], "by": ["day"], "period": ["2026-05-09", "2026-05-15"], "fill": True},
]


@pytest.mark.parametrize("change", [{}, {"pause": "1 day"}, {"where": "place <> 'x-ray'", "pause": "3 days"}])
def test_the_reference_agrees(con, change):
    """The reference puts the rows together one by one."""
    for q in REQUESTS:
        for as_of in ("2026-05-04", "2026-05-11", "2026-05-14", "2026-05-31"):
            ask(with_stay(**change), con, as_of, *q["measures"], **{k: v for k, v in q.items() if k != "measures"})


def test_drawn_intervals():
    """Two hundred sets of rows drawn small, so that they touch, lie inside one another and are open: the engine's episodes against a count of days. With
    dates and a pause of whole days a day is covered when a row holds on it or ended at most that long ago: the runs of covered days are the episodes."""
    import random
    draw, con = random.Random(6), duckdb.connect()
    for _ in range(200):
        rows = [(i, draw.choice("ab"), a, a + draw.choice([0, 1, 1, 2, 5]) if draw.random() < 0.9 else None) for i in range(draw.randint(1, 7)) for a in [draw.randint(1, 20)]]
        pause = draw.choice([0, 0, 1, 3])
        con.execute("CREATE OR REPLACE TABLE stays AS SELECT i AS id, who, DATE '2026-05-01' + a AS came, DATE '2026-05-01' + b AS gone, 'x' AS place, 1 AS cost FROM (VALUES "
                    + ", ".join(f"({i}, '{w}', {a}, {'NULL' if b is None else b})" for i, w, a, b in rows) + ") t(i, who, a, b)")
        want = {}
        for who in "ab":
            mine = [(i, a, 99 if b is None else b) for i, w, a, b in rows if w == who]
            inside = {h for _, a, b in mine for h in range(2 * a, 2 * (b + pause) + 1)}          # half days: from the start to the end and the pause after it
            starts = sorted(h for h in inside if h - 1 not in inside)
            want |= {i: f"{who}#{sum(s <= 2 * a for s in starts)}" for i, a, _ in mine}
        assert keys(with_stay(pause=f"{pause} days"), con) == want, (rows, pause)


def test_a_map_an_export_and_a_check(con):
    """On a table with other names the same answer; exported and read back too; nothing for `check` to say."""
    from maratus.extend import apply_map
    from maratus.osi import from_osi, to_osi
    con.execute("CREATE OR REPLACE TABLE beds AS SELECT * RENAME (who AS person, place AS ward, came AS in_on, gone AS out_on) FROM stays")
    raw, q = with_stay(where="place <> 'x-ray'"), {"measures": ["episodes", "closed", "beds"], "by": ["first_place"], "as_of": "2026-05-31"}
    want = Engine(build(raw), con=con).run(q).rows
    assert [tuple(r) for r in want] == [("urgent", 2, 2, 0), ("ward", 2, 1, 1)]
    mapped, _ = apply_map(copy.deepcopy(raw), {"stays": "beds", "stays.who": "person", "stays.place": "ward", "stays.came": "in_on", "stays.gone": "out_on"})
    assert Engine(build(mapped), con=con).run(q).rows == want
    assert Engine(build(from_osi(to_osi(copy.deepcopy(raw)).document).model), con=con).run(q).rows == want
    assert Engine(build(raw), con=con).check().problems == ()


def test_compiles_for_every_database():
    raw = with_stay({"watermark": True}, where="place <> 'x-ray'")
    raw["tables"]["episodes"]["groups"]["columns"]["ward_left"] = {"agg": "end", "where": "place = 'ward'"}
    raw["dimensions"]["ward_left"] = {"table": "episodes", "type": "date"}
    q = {"measures": ["episodes", "closed", "beds", "days"], "by": ["month", "last_place", "ward_left"], "as_of": "2026-05-31"}
    for dialect in DIALECTS:
        assert "UNBOUNDED PRECEDING" in Engine(build(raw), dialect=dialect).compile(q).sql.upper(), dialect


@pytest.mark.parametrize("fact, columns, says", [
    ({"to": None, "until_next": "who"}, {}, "nothing parts them"),
    ({"latest_end": "came + 30"}, {}, "least"),
    ({"sessions": {"stay": {"pause": "1 day", "per": "who", "cut": "day"}}}, {}, "is in one session"),
    ({"sessions": {"stay": "soon"}}, {}, "0 days: rows that overlap or touch"),
    ({"sessions": {"stay": {"pause": "1 day", "per": "who", "where": "{place} = 'ward'"}}}, {}, "reads {place}"),
    ({"sessions": {"stay": {"pause": "1 day", "per": "who", "where": "stay IS NULL"}}}, {}, "the engine makes"),
    ({}, {"ended": {"agg": "max", "expr": "gone"}}, "agg: end is when all"),
    ({}, {"ended": {"agg": "last", "expr": "gone"}}, "one row lies inside another"),
    ({}, {"ended": {"agg": "end", "expr": "gone"}}, "takes no expr"),
    ({"to": None}, {}, "no end of their own"),
])
def test_refused_when_the_model_is_loaded(fact, columns, says):
    raw = with_stay(fact)
    raw["facts"]["stays"] = {k: v for k, v in raw["facts"]["stays"].items() if v is not None}
    raw["tables"]["episodes"]["groups"]["columns"] |= columns
    with pytest.raises(ModelError, match=says):
        build(raw)


def test_a_moment_has_no_pause_of_nothing():
    raw = {"facts": {"stays": {"table": "stays", "date": "came", "sessions": {"stay": {"pause": "0 days", "per": "who"}}}}, "measures": {"n": {"fact": "stays", "agg": "count"}}}
    with pytest.raises(ModelError, match="a pause of 0 is for the rows of a fact of intervals"):
        build(raw)
