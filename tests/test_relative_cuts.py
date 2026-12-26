"""`before()` and `after()` take a relative period too, in the words of `period`: the date is its first day, counted back from
`as_of`. Counted by hand first, as of Tuesday 10 March 2026.

| day    | 31 Jan | 1 Feb | 28 Feb | 1 Mar | 3 Mar | 4 Mar | 10 Mar |
|--------|--------|-------|--------|-------|-------|-------|--------|
| amount |      1 |     2 |      4 |     8 |    16 |    32 |     64 |

before(this month) is January and February: 7. after(this month): 120. after(last 1 month) starts on the first day of the last
complete month, 1 February, and goes on to the latest row: 126 (from its end it would be 124). before(last month): 1.
after(last 7 days) is 4 to 10 March: 96; before it: 31. after(this week) starts on Monday 9 March: 64. Counted from today
instead of as_of every "after" is empty."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest
from reference import Data, Evaluator, with_roles

from maratus import Engine, ModelError, QueryError, build
from maratus.dialect import DIALECTS

ROWS = """
CREATE TABLE orders AS SELECT * FROM (VALUES (DATE '2026-01-31', 1), (DATE '2026-02-01', 2), (DATE '2026-02-28', 4), (DATE '2026-03-01', 8),
    (DATE '2026-03-03', 16), (DATE '2026-03-04', 32), (DATE '2026-03-10', 64)) t(day, amount);
"""
RAW: dict[str, Any] = {
    "name": "shop",
    "facts": {"orders": {"table": "orders", "date": "day"}},
    "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
                 "earlier": {"expr": "revenue@before(this month)"}},
}
CUTS = {"before(this month)": 7, "after(this month)": 120, "after(last 1 month)": 126, "before(last month)": 1,
        "after(last 7 days)": 96, "before(last 7 days)": 31, "after(this week)": 64}
ASKED: dict[str, Any] = {"measures": [f"revenue@{c}" for c in CUTS], "as_of": "2026-03-10"}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute(ROWS)
    yield c
    c.close()


def _engine(con: Any) -> Engine:
    return Engine(build(RAW), con=con, check_keys=False)


def test_a_relative_period_stands_for_its_first_day(con):
    assert _engine(con).run(ASKED).rows == (tuple(CUTS.values()),)


def test_the_reference_counts_the_same(con):
    ref = with_roles(build(RAW))
    assert Evaluator(ref, con, Data(ref, con)).answer(ASKED) == [tuple(CUTS.values())]


def test_in_a_model_s_formula_a_request_s_formula_and_beside_another_cut(con):
    got = _engine(con).run({"measures": ["earlier", "f"], "formulas": {"f": "revenue@after(last 7 days)@before(2026-03-10) + 0"}, "as_of": "2026-03-10"})
    assert got.rows == ((7, 32),)
    assert _engine(con).run({"measures": ["revenue@after(last 2 months)@before(this month)"], "as_of": "2026-03-10"}).rows == ((7,),)


def test_as_of_data_counts_from_the_data(con):
    """The latest row is of 10 March: that is the day, whatever today is."""
    assert _engine(con).run({"measures": ["revenue@after(last 7 days)"], "as_of": "data"}).rows == ((96,),)


@pytest.mark.parametrize("cut, said", [
    ("after(this day)", "not a period"),
    ("before(3 days ago)", "expected a date"),
    ("after(as_of)", "expected a date"),
    ("before(last fiscal quarter)", "fiscal"),
    ("after(this month)@before(last month)", "keep no day"),
])
def test_refused(con, cut, said):
    with pytest.raises(QueryError, match=said):
        _engine(con).run({"measures": [f"revenue@{cut}"], "as_of": "2026-03-10"})


def test_a_model_is_refused_when_it_is_read():
    with pytest.raises(ModelError, match="expected a date"):
        build({**RAW, "measures": {**RAW["measures"], "bad": {"expr": "revenue@after(last tuesday)"}}})


def test_every_dialect_compiles_it():
    for name in DIALECTS:
        sql = Engine(build(RAW), dialect=name).compile(ASKED).sql
        assert "2026-02-01" in sql and "2026-03-09" in sql, (name, sql)
