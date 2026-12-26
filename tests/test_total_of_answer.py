"""`@total(d)`: the total over the d of this answer. The request's filters cut it, one on d too, and the note SHARE_OF_FILTERED says that a share
of it is then of the filtered values; `@ignore(d)` asks for the share of all."""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest

from maratus import Engine, build

MODEL: dict[str, Any] = {
    "name": "stand", "tables": {},
    "facts": {"sales": {"table": "sales", "date": "day"}},
    "dimensions": {"category": {"table": "sales", "expr": "category"}, "city": {"table": "sales", "expr": "city"}},
    "modifiers": {"oslo": {"filters": {"city": ["Oslo"]}}},
    "measures": {"revenue": {"fact": "sales", "agg": "sum", "expr": "amount"}, "part": {"expr": "revenue / nullif(revenue@total(category), 0)"},
                 "part_of_all": {"expr": "revenue / nullif(revenue@total(category)@ignore(category), 0)"}},
}
# books 60 (40 Oslo, 20 Rome), games 30 (Rome), toys 10 (Oslo): 100 in all
ROWS = [("books", "Oslo", 40.0), ("books", "Rome", 20.0), ("games", "Rome", 30.0), ("toys", "Oslo", 10.0)]
TWO = {"category": ["books", "games"]}


@pytest.fixture(scope="module")
def stand() -> Engine:
    con = duckdb.connect()
    con.execute("CREATE TABLE sales (category VARCHAR, city VARCHAR, amount DOUBLE, day DATE)")
    con.executemany("INSERT INTO sales VALUES (?, ?, ?, ?)", [(*r, dt.date(2026, 1, 5)) for r in ROWS])
    return Engine(build(MODEL), con=con)


def said(result: Any) -> list[str]:
    return [str(n) for n in result.notes if n.code == "SHARE_OF_FILTERED"]


def test_a_share_under_a_filter_on_its_own_dimension_is_of_what_the_filter_keeps(stand):
    """Under books and games the total is 90: books 60 / 90. Of everything books are 60 / 100, which `@ignore` asks for. The note tells them apart."""
    r = stand.run({"measures": ["part", "part_of_all"], "by": ["category"], "filters": TWO})
    assert [tuple(x) for x in r.rows] == [("books", pytest.approx(60 / 90), pytest.approx(0.6)), ("games", pytest.approx(30 / 90), pytest.approx(0.3))]
    (note,) = said(r)
    assert note.startswith("part: ") and "category" in note and "revenue@total(category)@ignore(category)" in note


def test_the_share_of_the_one_category_kept_is_1_and_said(stand):
    """The trap: a share of 100 % because nothing else is left. The dimension need not be in `by`, and the filter may stand under `or` or `and`."""
    for ask in ({"filters": {"category": ["books"]}}, {"filters": {"and": [{"category": ["books"]}]}}, {"filters": {"or": [{"category": ["books"]}, {"city": ["Bern"]}]}}):
        r = stand.run({"measures": ["part"], **ask})
        assert [tuple(x) for x in r.rows] == [(1.0,)] and len(said(r)) == 1, ask


@pytest.mark.parametrize("ask", [
    {"measures": ["part"], "by": ["category"]},                                                    # no filter
    {"measures": ["part"], "by": ["category"], "filters": {"city": ["Rome"]}},                     # on another dimension: books' share of Rome
    {"measures": ["share"], "formulas": {"share": "revenue / nullif(revenue@total, 0)"}, "by": ["city"], "filters": TWO},    # a total over the cities
    {"measures": ["revenue", "revenue@total(category)"], "by": ["category"], "filters": TWO},      # no share
    {"measures": ["mix"], "formulas": {"mix": "revenue@total(category) / nullif(revenue@total(category)@total(city), 0)"}, "by": ["category", "city"], "filters": TWO},
])
def test_no_note_where_the_total_is_over_another_dimension(stand, ask):
    assert said(stand.run(ask)) == []


def test_a_bare_total_is_over_the_dimensions_of_the_breakdown(stand):
    r = stand.run({"measures": ["share"], "formulas": {"share": "revenue / nullif(revenue@total, 0)"}, "by": ["category"], "filters": TWO, "totals": True})
    assert [tuple(x)[1] for x in r.rows] == [pytest.approx(2 / 3), pytest.approx(1 / 3), 1.0] and len(said(r)) == 1
