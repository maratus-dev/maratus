"""Numbers that are right and are easily read for something else: the notes of docs/design/warnings.md. Each on a few rows counted by
hand, with the case beside it where the note would be noise."""
from __future__ import annotations

import datetime as dt
import math
import random
from fractions import Fraction
from typing import Any

import duckdb
import pytest

from maratus import Engine, build

D = dt.date
AS_OF = "2026-01-31"


def answered(model: dict[str, Any], tables: dict[str, tuple[str, list[tuple[Any, ...]]]], request: dict[str, Any]):
    con = duckdb.connect()
    for name, (columns, rows) in tables.items():
        con.execute(f"CREATE TABLE {name} ({columns})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    return Engine(build(model), con=con).run({"as_of": AS_OF, **request})


def said(result: Any, code: str) -> list[str]:
    return [str(n) for n in result.notes if n.code == code]


# --- a share or a rate above 1

REWARDS = {
    "name": "rewards", "tables": {},
    "facts": {"unlocks": {"table": "unlocks", "date": "day"}, "claims": {"table": "claims", "date": "day"}, "money": {"table": "money", "date": "day"}},
    "dimensions": {"reward": {"facts": {"unlocks": "reward", "claims": "reward"}}, "shop": {"table": "money", "expr": "shop"}},
    "modifiers": {"north": {"filters": {"shop": ["north"]}}},
    "measures": {"unlocked": {"fact": "unlocks", "agg": "count"}, "claimed": {"fact": "claims", "agg": "count"},
                 "profit": {"fact": "money", "agg": "sum", "expr": "amount"},
                 "claim_rate": {"expr": "claimed / nullif(unlocked, 0)"}, "claims_per_unlock": {"expr": "claimed / nullif(unlocked, 0)", "description": "claim rate per unlock"},
                 "claim_growth_rate": {"expr": "claimed / nullif(claimed@shift(-1, month), 0)"}, "north_part": {"expr": "profit@share(north)"}},
}
# reward a: 4 unlocks, 3 claims; b: 2 unlocks, 3 claims (one of them twice)
TABLES = {"unlocks": ("reward VARCHAR, day DATE", [("a", D(2026, 1, 5))] * 4 + [("b", D(2026, 1, 5))] * 2),
          "claims": ("reward VARCHAR, day DATE", [("a", D(2026, 1, 6))] * 3 + [("b", D(2026, 1, 6))] * 3 + [("a", D(2025, 12, 6))]),
          "money": ("shop VARCHAR, amount DOUBLE, day DATE", [("north", 10.0, D(2026, 1, 5)), ("south", -4.0, D(2026, 1, 5))])}
JANUARY = {"period": ["2026-01-01", AS_OF]}


def test_a_rate_of_counts_above_1_is_said_with_its_rows():
    """a: 3 / 4, b: 3 / 2, all 6 / 6 = 1: one row of three passes 1. A reader takes 1.5 for a share of the unlocked."""
    r = answered(REWARDS, TABLES, {"measures": ["claim_rate", "claims_per_unlock"], "by": ["reward"], "totals": True, **JANUARY})
    assert [x[1] for x in r.rows] == [0.75, 1.5, 1.0]
    notes = said(r, "SHARE_ABOVE_ONE")
    assert len(notes) == 1 and notes[0].startswith("claim_rate: above 1 in 1 of 3 rows (up to 1.5)")        # not claims_per_unlock, the same numbers


def test_no_note_where_no_row_passes_1_nor_of_a_growth():
    """Reward a alone is 0.75; claims grew from 1 to 6, a rate of growth and no share."""
    r = answered(REWARDS, TABLES, {"measures": ["claim_rate"], "filters": {"reward": ["a"]}, **JANUARY})
    assert r.rows == ((0.75,),) and said(r, "SHARE_ABOVE_ONE") == []
    assert said(answered(REWARDS, TABLES, {"measures": ["claim_growth_rate"], **JANUARY}), "SHARE_ABOVE_ONE") == []


def test_a_share_above_1_because_the_rest_is_negative():
    """10 of 10 - 4 = 6 is 167 %, asked by the modifier or through a measure of the model."""
    for name in ("profit@share(north)", "north_part"):
        r = answered(REWARDS, TABLES, {"measures": [name], **JANUARY})
        assert abs(r.rows[0][0] - 10 / 6) < 1e-12 and said(r, "SHARE_ABOVE_ONE")[0].startswith(f"{name}: above 1 in 1 of 1 row (up to 1.667)")


def test_the_columnar_answers_say_it_too():
    con = duckdb.connect()
    for name, (columns, rows) in TABLES.items():
        con.execute(f"CREATE TABLE {name} ({columns})")
        con.executemany(f"INSERT INTO {name} VALUES ({', '.join('?' * len(rows[0]))})", rows)
    data = Engine(build(REWARDS), con=con).df({"measures": ["claim_rate"], "by": ["reward"], "as_of": AS_OF, **JANUARY})
    assert "SHARE_ABOVE_ONE" in [n["code"] for n in data.attrs["maratus"]["notes"]]


# --- the rows of a distinct count beside its total, and distinct counts added up

PLAYS = {
    "name": "game", "tables": {"players": {"key": "id"}}, "entity": {"table": "players", "key": "id", "anchor": "born"},
    "facts": {"plays": {"table": "plays", "date": "day", "entity": "id"}},
    "dimensions": {"country": {"table": "players", "expr": "country"}, "game": {"table": "plays", "expr": "game"}},
    "measures": {"players": {"fact": "plays", "agg": "count_distinct", "expr": "id"}, "plays": {"fact": "plays", "agg": "count"},
                 "player_days": {"agg": "sum", "of": "players", "per": "day"}, "player_games": {"agg": "sum", "of": "players", "per": "game"},
                 "player_countries": {"agg": "sum", "of": "players", "per": "country"}, "usual_day": {"agg": "avg", "of": "players", "per": "day"}},
}
# 5 Jan: players 1, 2 (1 twice); 6 Jan: 1, 3; 7 Jan: 1. Three players, five player-days; games chess {1, 2}, go {1, 3}: four
PLAYED = {"players": ("id BIGINT, born DATE, country VARCHAR", [(1, D(2026, 1, 1), "DE"), (2, D(2026, 1, 1), "DE"), (3, D(2026, 1, 1), "FR")]),
          "plays": ("id BIGINT, day DATE, game VARCHAR", [(1, D(2026, 1, 5), "chess"), (1, D(2026, 1, 5), "chess"), (2, D(2026, 1, 5), "chess"),
                                                          (1, D(2026, 1, 6), "go"), (3, D(2026, 1, 6), "go"), (1, D(2026, 1, 7), "go")])}


def test_the_rows_of_a_distinct_count_add_up_to_more_than_its_total():
    """By day 2 + 2 + 1 = 5 for 3 players; the plays, a count of rows, add up and have no note."""
    r = answered(PLAYS, PLAYED, {"measures": ["players", "plays"], "by": ["day"], "totals": True})
    assert [x[1:3] for x in r.rows] == [(2, 3), (2, 2), (1, 1), (3, 6)]
    assert len(notes := said(r, "ROWS_ABOVE_TOTAL")) == 1 and notes[0].startswith("players: the rows shown add up to 5 and the total is 3:")


def test_rows_that_add_up_have_no_such_note():
    """One country each: 2 + 1 = 3. The first row alone (limit) is 2 of 3: nothing to say. Subtotal rows are not added to the rows they cover."""
    for more in ({"by": ["country"]}, {"by": ["day"], "limit": 1}, {"by": ["country", "game"], "subtotals": True, "filters": {"game": ["chess"]}}):
        r = answered(PLAYS, PLAYED, {"measures": ["players"], "totals": True, **more})
        assert r.rows[-1][-1] is True and said(r, "ROWS_ABOVE_TOTAL") == [], more


def test_a_sum_of_distinct_counts_is_said_beside_the_distinct_count():
    """5 player-days and 4 player-games for 3 players. One country each: 3 for 3, no note; the average day is no sum."""
    r = answered(PLAYS, PLAYED, {"measures": ["player_days", "player_games", "player_countries", "usual_day", "players"]})
    assert r.rows == ((5, 4, 3, 5 / 3, 3),)
    notes = said(r, "DISTINCT_SUMMED")
    assert sorted(n.split(", where ")[0] for n in notes) == ["player_days: 5", "player_games: 4"]
    assert all("where players itself counts 3:" in n for n in notes)


def test_a_sum_of_distinct_counts_by_a_key():
    """By game: chess 2 player-days of 2 players, go 3 of 2: 5 and 4 in the rows, not 5 and 3. By day each row is one group of `per: day`; a filter
    on one day leaves nobody met twice; the request's own `limit` cuts neither number."""
    r = answered(PLAYS, PLAYED, {"measures": ["player_days"], "by": ["game"], "limit": 1})
    assert r.rows == (("chess", 2),) and "5 in the rows of the breakdown together, where players itself counts 4:" in said(r, "DISTINCT_SUMMED")[0]
    for more in ({"by": ["day"]}, {"period": ["2026-01-05", "2026-01-05"]}):
        assert said(answered(PLAYS, PLAYED, {"measures": ["player_days"], **more}), "DISTINCT_SUMMED") == [], more


def test_a_measure_defined_in_the_request_and_filtered_has_the_note():
    """The filter of the reference cuts both sides: go alone, 3 player-days of 2 players."""
    model = {**PLAYS, "modifiers": {"go": {"filters": {"game": ["go"]}}}}
    r = answered(model, PLAYED, {"define": {"daily": {"agg": "sum", "of": "players", "per": "day"}}, "measures": ["daily@go"]})
    assert r.rows == ((3,),) and "daily: 3, where players itself counts 2:" in said(r, "DISTINCT_SUMMED")[0]


# --- the statement `run` sends, on every database

DIALECTS = ("duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "oracle", "mssql")
COUNTING = ("duckdb", "postgres", "pg_duckdb", "oracle")           # a CTE read twice is computed once there


def test_the_counts_compile_on_every_database():
    """The answer's own statement never counts them; the statement `run` sends does where a CTE read twice is computed once."""
    for dialect in DIALECTS:
        c = Engine(build(PLAYS), dialect=dialect).compile({"measures": ["player_days"], "by": ["game"], "as_of": AS_OF})
        assert "__probe" not in c.sql
        assert (c.probe is not None and "__probe_w0a" in c.probe.sql) == (dialect in COUNTING), dialect
        c = Engine(build(BANK), dialect=dialect).compile({"measures": ["credits@no_top_fifth", "credits@no_first"], "by": ["room"], "as_of": AS_OF})
        assert "__probe" not in c.sql and (c.probe is not None and "__probe_w1d" in c.probe.sql) == (dialect in COUNTING), dialect
        c = Engine(build(BANK), dialect=dialect).compile({"measures": ["credits"], "by": ["room"], "sort": ["credits", "desc"], "limit": 2, "as_of": AS_OF})
        assert "__probe" not in c.sql and c.probe is not None and "1002" in c.probe.sql and "1002" not in c.sql, dialect          # of the answer's own rows: on every database


# --- a share multiplied, in the totals row

STAFF = {"name": "staff", "tables": {}, "facts": {"staff": {"table": "staff", "date": "day"}}, "dimensions": {"grade": {"table": "staff", "expr": "grade"}},
         "measures": {"heads": {"fact": "staff", "agg": "count"}, "paid": {"fact": "staff", "agg": "avg", "expr": "pay"}}}
# last month 1 of grade a at 100 and 3 of b at 200 (175 on average); now 3 of a at 110 and 1 of b at 240 (142.5)
PAID = {"staff": ("grade VARCHAR, day DATE, pay DOUBLE", [("a", D(2025, 12, 5), 100.0)] + [("b", D(2025, 12, 5), 200.0)] * 3
                  + [("a", D(2026, 1, 5), 110.0)] * 3 + [("b", D(2026, 1, 5), 240.0)])}
RATE = "heads / heads@total(grade) * (paid - paid@shift(-1, month))"
MIX = "(heads / heads@total(grade) - heads@shift(-1, month) / heads@total(grade)@shift(-1, month)) * paid@shift(-1, month)"


def test_a_share_multiplied_has_another_total_than_its_rows():
    """Rate: 3/4 of 10 and 1/4 of 40, 17.5; mix: (3/4 - 1/4) of 100 and (1/4 - 3/4) of 200, -50; together the fall of 32.5. In the totals row every share is 1: -32.5 and 0."""
    r = answered(STAFF, PAID, {"measures": ["rate", "mix"], "formulas": {"rate": RATE, "mix": MIX}, "by": ["grade"], "totals": True, **JANUARY})
    assert [tuple(x[1:3]) for x in r.rows] == [(7.5, 50.0), (10.0, -100.0), (-32.5, 0.0)]
    rate, mix = said(r, "SHARE_IN_TOTAL")
    assert "rate: the rows shown add up to 17.5 and the totals row has -32.5" in rate and "the share of grade is 1" in rate and "add up to -50 and the totals row has 0" in mix


def test_a_share_whose_rows_add_up_is_not_said():
    """A share, a share in percent, a product without one; without total rows, and where `limit` leaves rows out."""
    formulas = {"part": "heads / heads@total(grade)", "in_100": "100 * heads / heads@total(grade)", "bill": "heads * paid", "rate": RATE}
    ask = {"formulas": formulas, "by": ["grade"], **JANUARY}
    assert said(answered(STAFF, PAID, {"measures": ["part", "in_100", "bill"], "totals": True, **ask}), "SHARE_IN_TOTAL") == []
    assert said(answered(STAFF, PAID, {"measures": ["rate"], **ask}), "SHARE_IN_TOTAL") == []
    assert said(answered(STAFF, PAID, {"measures": ["rate"], "totals": True, "sort": ["rate", "desc"], "limit": 1, **ask}), "SHARE_IN_TOTAL") == []


# --- the empty values an average skips

PARCELS = {
    "name": "parcels", "tables": {}, "facts": {"parcels": {"table": "parcels", "date": "sent", "not_null": ["weight"]}},
    "dimensions": {"city": {"table": "parcels", "expr": "city"}},
    "measures": {"wait": {"fact": "parcels", "agg": "avg", "expr": "hours"}, "usual_wait": {"fact": "parcels", "agg": "median", "expr": "hours"},
                 "long_wait": {"fact": "parcels", "agg": "quantile(0.9)", "expr": "hours"}, "arrived_wait": {"fact": "parcels", "agg": "avg", "expr": "hours", "where": "hours IS NOT NULL"},
                 "rome_wait": {"fact": "parcels", "agg": "avg", "expr": "CASE WHEN city = 'Rome' THEN hours END"}, "weight": {"fact": "parcels", "agg": "avg", "expr": "weight"},
                 "hours": {"fact": "parcels", "agg": "sum", "expr": "hours"}},
}
# seven parcels arrived after 1 to 7 hours, three in Rome are still on the way: the average wait is 28 / 7 = 4, not 28 / 10
SENT = {"parcels": ("city VARCHAR, sent DATE, hours DOUBLE, weight DOUBLE",
                    [("Oslo" if h < 5 else "Rome", D(2026, 1, 5), float(h), 1.0) for h in range(1, 8)] + [("Rome", D(2026, 1, 6), None, 1.0)] * 3)}


def test_an_average_says_how_many_rows_had_no_value():
    r = answered(PARCELS, SENT, {"measures": ["wait", "usual_wait", "long_wait", "arrived_wait", "rome_wait", "weight", "hours"]})
    assert r.rows[0][:2] == (4.0, 4.0) and r.rows[0][3:] == (4.0, 6.0, 1.0, 28.0)
    notes = said(r, "EMPTY_SKIPPED")
    assert [n.split(":")[0] for n in notes] == ["wait", "usual_wait", "long_wait"]        # not one with `where`, a CASE that is a condition, a column never empty, a sum
    assert all("3 of the 10 rows of parcels it reads (30 %) have no value" in n and "over the 7 that have one" in n for n in notes)


COVERED = {"parcels": (SENT["parcels"][0], [(city, D(2026, 1, 5), h + 1.0 if h < known else None, 1.0)
                                            for city, n, known in (("Bari", 40, 38), ("Oslo", 10, 9), ("Pisa", 3, 0), ("Rome", 10, 2)) for h in range(n)])}
LEAST = "the least covered group is city Rome: 2 of its 10 rows (20 %) have a value; of the 3 groups with a value 1 has one in less than half of its rows"


@pytest.mark.parametrize("more", [{}, {"totals": True}, {"totals": True, "measures": ["wait", "wait@shift(-1, month)"], **JANUARY}, {"totals": True, "having": {"wait": {"gt": 1}}},
                                  {"totals": True, "sort": ["wait", "desc"], "limit": 2}])
def test_the_group_an_average_covers_least_is_named(more):
    """14 of 63 parcels have no hours yet, 22 % of all, and Rome's average is over 2 of its 10: a reader compares it with Bari's, over 38 of 40. Pisa, with none,
    has an empty value and is seen. The total rows count nothing twice: 63 rows, not 126. (Federal pay, 23 Dec 2026: a department at 22 %, no word.)"""
    r = answered(PARCELS, COVERED, {"measures": ["wait"], "by": ["city"], **more})
    assert {x[0]: x[1] for x in r.rows if x[0]}.get("Rome", 1.5) == 1.5
    assert more.get("totals") is None or r.rows[-1][1] == pytest.approx((38 * 39 / 2 + 9 * 10 / 2 + 3) / 49)
    (note,) = said(r, "EMPTY_SKIPPED")
    assert "14 of the 63 rows of parcels it reads (22 %)" in note and note.endswith(LEAST)


def test_no_group_is_named_where_none_is_worse_than_the_whole():
    """Half of the rows of each city have a value: the share of all rows says it. By city and day with subtotals the group is a city's day."""
    even = {"parcels": (SENT["parcels"][0], [(c, D(2026, 1, 5), h, 1.0) for c in ("Oslo", "Rome") for h in (1.0, None)])}
    (note,) = said(answered(PARCELS, even, {"measures": ["wait"], "by": ["city"], "totals": True}), "EMPTY_SKIPPED")
    assert "2 of the 4 rows" in note and "least covered" not in note
    (note,) = said(answered(PARCELS, COVERED, {"measures": ["wait"], "by": ["city", "day"], "totals": True, "subtotals": True}), "EMPTY_SKIPPED")
    assert "14 of the 63 rows" in note and "the least covered group is city Rome, day 2026-01-05: 2 of its 10 rows" in note


def test_a_count_follows_the_rows_it_is_of_when_the_statement_writes_them_once():
    """The breakdown's `wait@total(day)` and the subtotal's are the same rows per city, written once under another name: the count read the old one, and the request
    failed in the database (found by a drawn request, 23 Dec 2026)."""
    r = answered(PARCELS, COVERED, {"measures": ["wait@total(day)"], "by": ["city", "day"], "totals": True, "subtotals": ["city"]})
    assert {x[0]: x[2] for x in r.rows if x[0]} == {"Bari": 19.5, "Oslo": 5.0, "Pisa": None, "Rome": 1.5}
    note = said(r, "EMPTY_SKIPPED")[0]
    assert "wait@total(day): 14 of the 63 rows of parcels it reads (22 %)" in note and "the least covered group is city Rome: 2 of its 10 rows" in note


def test_the_rows_are_those_the_measure_reads_and_a_few_are_not_said():
    """In Rome 3 of 6, in Oslo none of 4; by city the two together. 2 empty values of 41 (4.9 %) are not said, 3 of 42 are."""
    by = answered(PARCELS, SENT, {"measures": ["wait"], "by": ["city"]})
    assert by.rows == (("Oslo", 2.5), ("Rome", 6.0)) and "3 of the 10 rows" in said(by, "EMPTY_SKIPPED")[0]
    assert "3 of the 6 rows" in said(answered(PARCELS, SENT, {"measures": ["wait"], "filters": {"city": ["Rome"]}}), "EMPTY_SKIPPED")[0]
    assert said(answered(PARCELS, SENT, {"measures": ["wait"], "filters": {"city": ["Oslo"]}}), "EMPTY_SKIPPED") == []
    for empty in (2, 3):
        rows = [("Oslo", D(2026, 1, 5), 1.0, 1.0)] * 39 + [("Oslo", D(2026, 1, 5), None, 1.0)] * empty
        r = answered(PARCELS, {"parcels": (SENT["parcels"][0], rows)}, {"measures": ["wait"]})
        assert len(said(r, "EMPTY_SKIPPED")) == (empty == 3)


# --- ties at the cut of a trim and of `limit`

BANK = {
    "name": "bank", "tables": {"players": {"key": "id"}}, "entity": {"table": "players", "key": "id", "anchor": "born"},
    "facts": {"wins": {"table": "wins", "date": "day", "entity": "id"}},
    "dimensions": {"room": {"table": "wins", "expr": "room"}, "hand": {"table": "wins", "expr": "hand"}},
    "measures": {"credits": {"fact": "wins", "agg": "sum", "expr": "credits"}, "players": {"fact": "wins", "agg": "count_distinct", "expr": "id"}},
    "modifiers": {"no_top_fifth": {"trim": {"measure": "credits", "drop_above": 0.8}}, "top_fifth": {"trim": {"measure": "credits", "drop_below": 0.8}}, "no_first": {"trim": {"measure": "credits", "drop_largest": 1}},
                  "capped": {"cap": {"measure": "credits", "quantile": 0.8}}, "no_best_hand": {"trim": {"measure": "credits", "drop_largest": 1, "per": "hand"}}},
}


def bank(scores: list[int], room: str = "a", first: int = 1) -> list[tuple[Any, ...]]:
    return [(p, D(2026, 1, 5), room, f"h{p % 4}", float(s)) for p, s in enumerate(scores, first)]


def held(rows: list[tuple[Any, ...]], request: dict[str, Any]):
    return answered(BANK, {"players": ("id BIGINT, born DATE", [(p, D(2026, 1, 1)) for p in sorted({r[0] for r in rows})]),
                           "wins": ("id BIGINT, day DATE, room VARCHAR, hand VARCHAR, credits DOUBLE", rows)}, request)


def test_a_quantile_keeps_every_entity_tied_at_its_threshold():
    """Ten players, 1 to 7 and three of 9: the top fifth is two of them, and the threshold is 9, so nobody is above it: ten players for eight. The other
    way round, `drop_below` keeps the top fifth: three players for two."""
    rows = bank([1, 2, 3, 4, 5, 6, 7, 9, 9, 9])
    r = held(rows, {"measures": ["players@no_top_fifth", "players@top_fifth"]})
    assert r.rows == ((10, 3),)
    notes = said(r, "TIED_AT_CUT")
    assert len(notes) == 2 and all("3 players have the same credits as others at its cut: " in n for n in notes)
    assert "all kept, 2 more than drop_above: 0.8 keeps" in notes[0] and "all kept, 1 more than drop_below: 0.8 keeps" in notes[1]


def test_a_tie_beside_the_cut_is_not_said():
    """Two of 8 below the threshold of 8.2 and two of 9 above it: each pair is on one side. All different, nothing to say; a cap brings equal scores to one value."""
    for scores in ([1, 2, 3, 4, 5, 6, 8, 8, 9, 9], list(range(1, 11))):
        r = held(bank(scores), {"measures": ["players@no_top_fifth", "players@top_fifth"]})
        assert r.rows == ((8, 2),) and said(r, "TIED_AT_CUT") == [], scores
    assert said(held(bank([1, 2, 3, 4, 5, 6, 7, 9, 9, 9]), {"measures": ["credits@capped"]}), "TIED_AT_CUT") == []


def test_top_n_takes_one_of_equal_entities_by_its_key():
    """Room a: two players of 9, one is left out by its key; room b: one of 9, one of 5. Together three of 9."""
    rows = bank([9, 9, 1]) + bank([9, 5], "b", 4)
    r = held(rows, {"measures": ["credits@no_first"], "by": ["room"]})
    assert r.rows == (("a", 10.0), ("b", 5.0))
    assert said(r, "TIED_AT_CUT") == [("no_first: 2 players have the same credits as others at its cut in 1 of the 2 groups it ranks in: 1 of them left out and 1 kept, "
                                     "by the order of their keys, not by credits")]
    assert "3 players have the same credits as others at its cut: 1 of them left out and 2 kept" in said(held(rows, {"measures": ["credits@no_first"]}), "TIED_AT_CUT")[0]


def test_the_units_of_a_trim_per_a_dimension():
    """Hands h1 (players 1, 5) and h2: 4 + 3 and 7, h3: 2: equal at the top, though no two players are."""
    r = held(bank([4, 7, 2, 0, 3]), {"measures": ["credits@no_best_hand"]})
    assert r.rows == ((9.0,),) and said(r, "TIED_AT_CUT")[0].startswith("no_best_hand: 2 values of hand have the same credits")


def rooms(*credits: int) -> list[tuple[Any, ...]]:
    return [row for k, c in enumerate(credits) for row in bank([c], f"r{k:04}", k + 1)]


def test_a_limit_between_equal_rows_says_which_were_left():
    """Rooms of 5, 3, 3, 3, 1. The first two are r0 and r1, and r2, r3 have as much as r1: three equal rows, one shown."""
    r = held(rooms(5, 3, 3, 3, 1), {"measures": ["credits"], "by": ["room"], "sort": ["credits", "desc"], "limit": 2})
    assert r.rows == (("r0000", 5.0), ("r0001", 3.0)) and r.columns == ("room", "credits")
    assert said(r, "TIED_AT_CUT") == ["limit: 3 rows are equal in credits where the first 2 end: 1 of them shown and 2 not, by the order of room, not by credits"]
    asc = held(rooms(5, 3, 3, 3, 1), {"measures": ["credits"], "by": ["room"], "sort": ["credits", "asc"], "limit": 3})
    assert "3 rows are equal in credits where the first 3 end: 2 of them shown and 1 not" in said(asc, "TIED_AT_CUT")[0]


def test_a_limit_that_cuts_no_tie_says_nothing():
    """After the 5, after all the 3s, past the last row; `having` leaves one of the 3s; the keys sorted by too leave no two rows equal; no `sort` by a measure."""
    asked = {"measures": ["credits"], "by": ["room"], "sort": ["credits", "desc"]}
    for more in ({"limit": 1}, {"limit": 4}, {"limit": 5}, {"limit": 50}, {"limit": 2, "having": {"credits": {"gt": 3}}},
                 {"limit": 2, "sort": [["credits", "desc"], ["room", "desc"]]}, {"limit": 2, "sort": ["room", "asc"]}, {"limit": 2, "filters": {"room": ["r0000", "r0001"]}}):
        r = held(rooms(5, 3, 3, 3, 1), {**asked, **more})
        assert len(r.rows) == min(more["limit"], 1 if "having" in more else 2 if "filters" in more else 5) and said(r, "TIED_AT_CUT") == [], more


def test_rows_without_a_value_are_not_equal():
    """One room of 5 and three whose only win has no credits: they come last, in the order of their names, and none is as good as another."""
    rows = rooms(5, 1, 1, 1)
    empty = [rows[0], *((*x[:4], None) for x in rows[1:])]
    r = held(empty, {"measures": ["credits"], "by": ["room"], "sort": ["credits", "desc"], "limit": 2})
    assert r.rows == (("r0000", 5.0), ("r0001", None)) and said(r, "TIED_AT_CUT") == []


def test_a_tie_longer_than_the_rows_looked_at():
    r = held(rooms(9, *[1] * 1500), {"measures": ["credits"], "by": ["room"], "sort": ["credits", "desc"], "limit": 2})
    assert len(r.rows) == 2 and "at least 1,001 rows are equal in credits" in said(r, "TIED_AT_CUT")[0]


def test_ties_against_a_count_by_hand():
    """Drawn scores of few values, for quantiles whose product with n - 1 floats miss (0.07 * 100): the units a sort puts beyond the cut, less those left out."""
    rng = random.Random(7)
    seen = set()
    for q in (0.07, 0.5, 0.8, 0.99):
        model = {**BANK, "modifiers": {"up": {"trim": {"measure": "credits", "drop_above": q}}, "down": {"trim": {"measure": "credits", "drop_below": q}}}}
        for n in (1, 2, 5, 11, 101):
            for few in (2, 40):
                scores = sorted(rng.randrange(few) for _ in range(n))
                at = Fraction(str(q)) * (n - 1)
                low, high = scores[math.floor(at)], scores[math.ceil(at)]
                line = low + (at - math.floor(at)) * (high - low)
                kept_up = sum(s <= line for s in scores) - (math.floor(at) + 1)
                kept_down = sum(s >= line for s in scores) - (n - math.ceil(at))
                rows = [(p, D(2026, 1, 5), "a", "h", float(s)) for p, s in enumerate(scores)]
                tables = {"players": ("id BIGINT, born DATE", [(p, D(2026, 1, 1)) for p in range(n)]), "wins": ("id BIGINT, day DATE, room VARCHAR, hand VARCHAR, credits DOUBLE", rows)}
                notes = said(answered(model, tables, {"measures": ["players@up", "players@down"]}), "TIED_AT_CUT")
                got = {x.split(":")[0]: int(x.split("all kept, ")[1].split(" more")[0]) for x in notes}
                assert got == {k: v for k, v in (("up", kept_up), ("down", kept_down)) if v}, (q, n, scores)
                seen |= set(got)
    assert seen == {"up", "down"}


GAME = {"players": "SELECT * FROM (VALUES (1, DATE '2026-01-01'), (2, DATE '2026-01-01'), (3, DATE '2026-01-02')) t(player, began)",
        "logins": "SELECT * FROM (VALUES (1, DATE '2026-01-01'), (1, DATE '2026-01-03'), (2, DATE '2026-01-01'), (2, DATE '2026-01-09'), (3, DATE '2026-01-02')) t(player, day)"}


def test_a_retention_that_counts_the_start_says_so():
    """Three players, each with a login on the first day; one came back within a week. `active@D7 / began` is 3 of 3 whatever they did later; without the first day it is 1 of 3."""
    con = duckdb.connect()
    for name, sql in GAME.items():
        con.execute(f"CREATE TABLE {name} AS {sql}")
    raw = {"entity": {"table": "players", "key": "player", "anchor": "began"},
           "facts": {"players": {"table": "players", "date": "began", "entity": "player"}, "logins": {"table": "logins", "date": "day", "entity": "player"}},
           "measures": {"new_players": {"fact": "players", "agg": "count"}, "active": {"fact": "logins", "agg": "count_distinct", "expr": "player"}, "logins": {"fact": "logins", "agg": "count"},
                        "back": {"expr": "active@D7 / nullif(new_players, 0)"}, "really_back": {"expr": "active@life(1, 6) / nullif(new_players, 0)"}, "each": {"expr": "logins@D1 / new_players"},
                        "retention": {"expr": "active / nullif(new_players, 0)"}, "early": {"expr": "active@D3 / active@D7"}}}
    engine = Engine(build(raw), con=con)

    def asked(measure: str, **more: Any) -> tuple[list[Any], list[str]]:
        r = engine.run({"measures": [measure], "as_of": "2026-01-31", **more})
        return [x[-1] for x in r.rows], [str(n) for n in r.notes if n.code == "START_COUNTED"]
    for more, rows in (({}, [1.0]), ({"by": ["cohort_day"]}, [1.0, 1.0])):
        values, (note,) = asked("back", **more)
        assert values == rows and note.startswith("back: 1 in ") and note.endswith("leave that day out, active@life(1, 6)")
    assert asked("really_back") == ([1 / 3], []) and asked("each") == ([1.0], [])
    values, (note,) = asked("retention@D7")          # the window on both sides, as a modifier puts it
    assert values == [1.0] and note.startswith("retention@D7: 1 in the row") and note.endswith("leave that day out, active@life(1, 6)")
    assert asked("retention@life(1, 6)") == ([1 / 3], [])
    assert asked("early")[1] == []                   # a measure over itself: nobody came later
