"""Which side of a threshold each word leaves: ten players who won 1, 2, ... 10 credits, 55 together, so that a side turned round gives another number.
The 0.8 quantile of 1 ... 10 lies at place 0.8 x 9 = 7.2 from 0: 8.2."""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest

from maratus import Engine, build

BANK = {
    "tables": {"players": {"key": "id"}}, "entity": {"table": "players", "key": "id", "anchor": "born"},
    "facts": {"wins": {"table": "wins", "date": "day", "entity": "id"}},
    "measures": {"credits": {"fact": "wins", "agg": "sum", "expr": "credits"}, "players": {"fact": "wins", "agg": "count_distinct", "expr": "id"}},
}


def won(request: dict[str, Any], modifiers: dict[str, Any] | None = None) -> tuple[Any, ...]:
    con = duckdb.connect()
    con.execute("CREATE TABLE players AS SELECT p AS id, DATE '2026-01-01' AS born FROM range(1, 11) AS r(p)")
    con.execute("CREATE TABLE wins AS SELECT p AS id, DATE '2026-01-05' AS day, p::DOUBLE AS credits FROM range(1, 11) AS r(p)")
    return Engine(build({**BANK, "modifiers": modifiers or {}}), con=con).run({"as_of": dt.date(2026, 1, 31), **request}).rows[0]


@pytest.mark.parametrize("trim, credits, players", [
    ({"drop_above": 0.8}, 36, 8),            # 9 and 10 are above 8.2: 1 + ... + 8
    ({"drop_below": 0.8}, 19, 2),            # 1 ... 8 are below it: 9 + 10, the top fifth
    ({"drop_above": 0.8, "drop_below": 0.2}, 33, 6),       # the 0.2 quantile is 2.8: 3 + ... + 8
    ({"drop_largest": 3}, 28, 7),            # 8, 9 and 10 go
])
def test_a_trim_leaves_out_the_side_it_names(trim, credits, players):
    assert won({"measures": ["credits@cut", "players@cut"]}, {"cut": {"trim": {"measure": "credits", **trim}}}) == (credits, players)


def test_a_cap_brings_down_what_is_above_its_quantile():
    """9 and 10 count as 8.2 each: 36 + 16.4, and nobody is left out."""
    assert won({"measures": ["credits@cut", "players@cut"]}, {"cut": {"cap": {"measure": "credits", "quantile": 0.8}}}) == (pytest.approx(52.4), 10)


@pytest.mark.parametrize("whole, credits", [({"above_quantile": 0.8}, 19), ({"above_value": 8}, 19), ({"above_value": 3}, 49)])
def test_a_sample_keeps_whole_the_entities_above(whole, credits):
    """A sample of one entity in a billion takes none of the ten, so the answer is the sum of those kept whole: 9 + 10, or 4 + ... + 10. The other
    side would give 36, 28 or 3."""
    assert won({"measures": ["credits"], "sample": {"fraction": 1e-9, "whole": {"measure": "credits", **whole}}})[0] == credits
