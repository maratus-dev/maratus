"""A day of life is the number of days since the anchor day (SEMANTICS sections 4 and 5): the anchor day is day 0, the day before it day -1. Counted
by hand on one person who joined on Monday 2 March 2026 at 10:00. Each purchase is a power of two, so a day too many or too few in any window, step
or bracket gives another sum."""
from __future__ import annotations

import duckdb
import pytest
from reference import Data, Evaluator

from maratus import Engine, build
from maratus.dialect import DIALECTS

BOUGHT = [(1, "2026-03-01 12:00"),        # day -1, 22 hours before the hour of joining
          (2, "2026-03-02 10:30"),        # day 0, half an hour after it
          (4, "2026-03-03 09:00"),        # day 1, 23 hours after it: in hour 23, the last of the first 24
          (8, "2026-03-08 12:00"),        # day 6, the last of the first 7
          (16, "2026-03-09 12:00"),       # day 7: Amplitude's Day 7
          (32, "2026-03-15 12:00"),       # day 13, the last of week 1 (Mixpanel's: days 7 to 13)
          (64, "2026-03-31 12:00"),       # day 29, the last of month 0
          (128, "2026-04-01 12:00")]      # day 30
COHORT = {"cohort": ["2026-03-02", "2026-03-02"]}       # the day of joining: without it the youngest cohort a step waits for is as_of itself
MODEL = build({"tables": {"people": {"key": "who"}},
               "entity": {"table": "people", "key": "who", "anchor": "joined", "steps": {"life_ten": 10, "life_bracket": [0, "1-6", "7-29", "30+"]}},
               "facts": {"people": {"table": "people", "date": "joined", "entity": "who"}, "sales": {"table": "sales", "date": "bought_at", "entity": "who"}},
               "measures": {"spent": {"fact": "sales", "agg": "sum", "expr": "amount"}, "came": {"fact": "people", "agg": "count"},
                            "buyers": {"fact": "sales", "agg": "count_distinct", "expr": "who"}, "retention": {"expr": "buyers / came"}}})


@pytest.fixture
def ask():
    con = duckdb.connect()
    con.execute("CREATE TABLE people AS SELECT 1 AS who, TIMESTAMP '2026-03-02 10:00' AS joined")
    con.execute("CREATE TABLE sales AS SELECT * FROM (VALUES " + ", ".join(f"(1, {n}, TIMESTAMP '{at}')" for n, at in BOUGHT) + ") s(who, amount, bought_at)")

    def rows(measure: str, by: list[str] | None = None, as_of: str = "2026-06-30", **more) -> list[tuple]:
        q = {"measures": [measure], "by": by or [], "as_of": as_of, "fill": False, **more}
        got = [tuple(r) for r in con.execute(Engine(MODEL).sql(q)).fetchall()]
        assert "formulas" in more or got == [tuple(r) for r in Evaluator(MODEL, con, Data(MODEL, con)).answer(q)], q
        return got
    return rows


WINDOWS = {
    ("DAY0", 2), ("DAY1", 4), ("DAY6", 8), ("DAY7", 16), ("DAY7+", 16 + 32 + 64 + 128), ("DAY0+", 254),
    ("D1", 2), ("D7", 2 + 4 + 8), ("D8", 2 + 4 + 8 + 16), ("D30", 126), ("D31", 254),                      # a length: the first n days, 0 to n - 1
    ("life(0, 6)", 14), ("life(1, 7)", 4 + 8 + 16), ("life(7, 13)", 16 + 32), ("life(-1, -1)", 1), ("life(-1, 0)", 1 + 2), ("life(-3, 1)", 1 + 2 + 4),
    ("life(0, 0, hour)", 2), ("life(0, 22, hour)", 2), ("life(0, 23, hour)", 2 + 4), ("life(-22, -1, hour)", 1), ("life(-21, -1, hour)", 0)}


def test_a_window(ask):
    """A position in `DAY<n>` and `life(a, b)`, a length in `D<n>`; hours alike."""
    for window, want in WINDOWS:
        assert (ask(f"spent@{window}")[0][0] or 0) == want, window


def test_the_keys_of_life(ask):
    """The first step is 0, and step k of n days is the days n k to n k + n - 1: week 1 is days 7 to 13. A purchase before the anchor day is in no step."""
    assert ask("spent", ["life_day"], **COHORT) == [(0, 2), (1, 4), (6, 8), (7, 16), (13, 32), (29, 64), (30, 128)]
    assert ask("spent", ["life_week"], **COHORT) == [(0, 14), (1, 48), (4, 192)]
    assert ask("spent", ["life_month"], **COHORT) == [(0, 126), (1, 128)] == ask("spent", ["life_calendar_month"], **COHORT)
    assert ask("spent", ["life_ten"], **COHORT) == [(0, 30), (1, 32), (2, 64), (3, 128)]
    assert ask("spent", ["life_bracket"], **COHORT) == [(0, 2), (1, 12), (7, 112), (30, 128)]


def test_at_the_edge_of_as_of(ask):
    """A window or a step counts once its last day has passed: D7 (days 0 to 6) and week 0 on Sunday the 8th, DAY7 a day later. Day n is the anchor plus n."""
    assert ask("spent@D7", as_of="2026-03-08") == [(14,)] and ask("spent@D7", ["cohort_day"], as_of="2026-03-07") == []
    assert ask("spent@DAY7", as_of="2026-03-09") == [(16,)] and ask("spent@DAY7", ["cohort_day"], as_of="2026-03-08") == []
    day = ["cohort_day", "life_week"]
    assert [r[1:] for r in ask("spent", day, as_of="2026-03-08")] == [(0, 14)] and ask("spent", day, as_of="2026-03-07") == []
    assert [r[1] for r in ask("spent", ["cohort_day", "life_day"], as_of="2026-03-08")] == [0, 1, 6]
    assert [r[1:] for r in ask("spent", ["cohort_day", "life_bracket"], as_of="2026-03-08")] == [(0, 2), (1, 12)]


def test_a_step_as_a_value(ask):
    """A payback on the day of joining is day 0; within the first two weeks of life is a week number of at most 1. The steps `fill` adds start at 0."""
    assert {r[1] for r in ask("p", ["life_day"], formulas={"p": "payback(spent, 2)"}, **COHORT)} == {0}
    assert {r[1] for r in ask("p", ["life_day"], formulas={"p": "payback(spent, 10)"}, **COHORT)} == {6}
    assert {r[1] for r in ask("p", ["life_week"], formulas={"p": "payback(spent, 60)"}, having={"p": {"between": [None, 1]}}, **COHORT)} == {1}
    assert ask("spent", ["life_week"], fill=True, **COHORT)[:3] == [(0, 14), (1, 48), (2, 0)]
    assert ask("retention@DAY7") == [(1.0,)] and ask("retention@DAY8") == [(0.0,)]


def test_every_database_counts_the_days_as_they_are():
    """The days between two dates, with nothing added: no `+ 1` in the condition of a window nor in the key of a step."""
    for dialect in DIALECTS:
        sql = Engine(MODEL, dialect=dialect).sql({"measures": ["spent@DAY7", "spent"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30"})
        assert "+ 1) = 7" not in sql and "= 7" in sql, dialect
