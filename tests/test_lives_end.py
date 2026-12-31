"""DATA_ENDS for days of life (lives_end.py): cohorts shown as whole by as_of whose last days are not loaded, counted by hand."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest

from maratus import Engine
from maratus.model import build

# Three players; the last row of anything is of 20 January. By 28 February each has lived 7 days; the data holds the 7 days of the first two only
# (the last cohort day it holds whole: 20 January less 6 days, the 14th). Of the third it holds one day.
PLAYERS = "(1, DATE '2026-01-01'), (2, DATE '2026-01-05'), (3, DATE '2026-01-20')"
PAID = "(1, DATE '2026-01-02', 10.0), (2, DATE '2026-01-06', 20.0), (3, DATE '2026-01-20', 1.0)"
MODEL: dict[str, Any] = {
    "entity": {"table": "players", "key": "player", "anchor": "began"},
    "facts": {"players": {"table": "players", "date": "began", "entity": "player"}, "pays": {"table": "pays", "date": "day", "entity": "player"}},
    "measures": {"new_players": {"fact": "players", "agg": "count"}, "paid": {"fact": "pays", "agg": "sum", "expr": "amount"}, "arpu": {"expr": "paid / new_players"}}}


def engine(**pays: Any) -> Engine:
    con = duckdb.connect()
    con.execute(f"CREATE TABLE players AS SELECT * FROM (VALUES {PLAYERS}) t(player, began)")
    con.execute(f"CREATE TABLE pays AS SELECT * FROM (VALUES {PAID}) t(player, day, amount)")
    return Engine(build({**MODEL, "facts": {**MODEL["facts"], "pays": {**MODEL["facts"]["pays"], **pays}}}), con=con, profile_seconds=60)


def asked(e: Engine, **request: Any) -> tuple[list[Any], list[str]]:
    r = e.run({"measures": ["arpu@D7"], **request})
    return [x[-1] for x in r.rows], [str(n) for n in r.notes if n.code == "DATA_ENDS"]


def test_a_cohort_the_data_does_not_hold_whole_is_named():
    values, (note,) = asked(engine(), by=["cohort_day"], as_of="2026-02-28")
    assert values == [10.0, 20.0, 1.0]
    assert note.startswith("paid@D7: not final for the cohorts after 2026-01-14: the data of pays ends on 2026-01-20 ") and "before as_of (2026-02-28)" in note


@pytest.mark.parametrize(("request_", "values"), [
    ({"as_of": "data", "by": ["cohort_day"]}, [10.0, 20.0]),                            # the cure the note names
    ({"as_of": "2026-02-28", "cohort": ["2026-01-01", "2026-01-14"]}, [15.0]),          # cohorts old enough by the data too
    ({"as_of": "2026-02-28", "measures": ["new_players@D7"]}, [3]),                     # how many lived 7 days is known without a payment
    ({"as_of": "2026-02-28", "measures": ["paid@D1"], "cohort": ["2026-01-20", "2026-01-20"]}, [1.0])])     # the first day alone: loaded
def test_nothing_is_said_where_the_data_holds_every_day_asked_for(request_: dict[str, Any], values: list[Any]):
    assert asked(engine(), **request_) == (values, [])


def test_players_loaded_after_the_last_payment_have_no_first_day_either():
    e = engine()
    e.con.execute("INSERT INTO players VALUES (4, DATE '2026-02-10')")
    values, (note,) = asked(Engine(e.model, con=e.con, profile_seconds=60), measures=["paid@D1"], cohort=["2026-02-01", "2026-02-28"], as_of="2026-02-28")
    assert not values[0] and "not final for the cohorts after 2026-01-20: " in note


def test_a_watermark_leaves_nothing_to_say():
    values, notes = asked(engine(watermark=True), by=["cohort_day"], as_of="2026-02-28")
    assert (values, notes) == ([10.0, 20.0, None], [])


def test_steps_of_life_past_the_data_are_told_of_once():
    values, notes = asked(engine(), measures=["paid"], by=["life_week"], cohort=["2026-01-01", "2026-01-20"], as_of="2026-02-28")
    assert values == [31.0] and [n.split(":")[0] for n in notes] == ["paid by life_week"] and "0 or not final in the steps of a cohort that reach past 2026-01-20: " in notes[0]


def test_a_period_past_the_data_and_a_life_window_give_one_note_a_fact():
    _, notes = asked(engine(), by=["month"], period=["2026-01-01", "2026-02-28"], as_of="2026-02-28")
    assert sorted(n.split(":")[0] for n in notes) == ["paid@D7", "players"]             # pays: not a second time for the end of the period
    _, notes = asked(engine(), measures=["arpu@D7", "paid"], by=["month"], period=["2026-01-01", "2026-02-28"], as_of="2026-02-28")
    assert sorted(n.split(":")[0] for n in notes) == ["paid@D7", "pays", "players"]     # paid alone is counted by its own days


def test_a_cohort_shifted_back_is_old_enough_by_its_own_days():
    _, notes = asked(engine(), measures=["paid@D7@shift(-1, month)"], cohort=["2026-02-01", "2026-02-14"], as_of="2026-02-28")
    assert notes == []                                    # reads the cohorts of 1 to 14 January


def test_a_row_of_cohorts_nobody_is_in_is_not_told_to_be_partly_lived():
    """As of 11 January a week of life is over for whoever came by the 5th: a part of the week of 5 January, whose row has player 2. As of 25 February the week
    partly old enough is that of 16 February, in which nobody came."""
    def partly(as_of: str, **more: Any) -> list[str]:
        return [str(n) for n in engine().run({"measures": ["paid@D7"], "by": ["cohort_week"], "as_of": as_of, **more}).notes if n.code == "PARTLY_LIVED"]
    (said,) = partly("2026-01-11")
    assert "in the row 2026-01-05 of cohort_week" in said
    assert partly("2026-02-25") == []
    assert len(partly("2026-02-25", totals=True)) == 1          # a total row counts cohorts whose rows may not be shown
