"""A fact on the entity's table is the size of the cohorts only when it is dated by the anchor's own column. Counted by hand: customer 1 signed on 5 January and
bought in the first week, customer 3 signed on 3 February and bought in the third; customer 2 has no sign-up, an import on 10 January. By weeks of life the
cohorts are 2 in every week, 1/2, 0 and 1/2 of them bought. Dated by SQL over the sign-up the two are in the first week alone: 2, 0, 0."""
from __future__ import annotations

from typing import Any

import duckdb
import pytest

from maratus import Engine, build
from maratus.dialect import DIALECTS

SPAN = {"period": ["2026-01-01", "2026-02-28"], "as_of": "2026-04-30"}


def _raw(date: str) -> dict[str, Any]:
    return {"entity": {"table": "customers", "key": "id", "anchor": "signed"},
            "facts": {"orders": {"table": "orders", "date": "day", "entity": "id"}, "new": {"table": "customers", "date": date, "entity": "id"}},
            "measures": {"buyers": {"fact": "orders", "agg": "count_distinct", "expr": "id"}, "new_customers": {"fact": "new", "agg": "count"},
                         "rate": {"expr": "buyers / nullif(new_customers, 0)"}}}


@pytest.fixture(scope="module")
def con():
    c = duckdb.connect()
    c.execute("""CREATE TABLE customers AS SELECT * FROM (VALUES (1, DATE '2026-01-05', NULL), (2, NULL, DATE '2026-01-10'), (3, DATE '2026-02-03', NULL)) t(id, signed, imported);
        CREATE TABLE orders AS SELECT * FROM (VALUES (1, DATE '2026-01-06'), (2, DATE '2026-01-12'), (3, DATE '2026-02-20')) t(id, day)""")
    yield c
    c.close()


def _run(con: Any, date: str, **asked: Any) -> tuple[tuple[Any, ...], list[str]]:
    r = Engine(build(_raw(date)), con=con).run({"measures": ["new_customers", "rate"], **SPAN, **asked})
    return tuple(r.rows), [str(n) for n in r.notes if n.code == "NOT_COHORT_SIZE"]


def test_by_steps_of_life_the_answer_says_that_it_is_no_size(con):
    assert _run(con, "signed", by=["life_week"]) == (((0, 2, 0.5), (1, 2, 0.0), (2, 2, 0.5)), [])
    for date in ("coalesce(signed, imported)", "CAST(signed AS DATE)"):
        rows, (said,) = _run(con, date, by=["life_week"])
        assert rows == ((0, 2, 0.5), (1, 0, None), (2, 0, None)), date
        assert said.startswith("new_customers: new is dated by SQL over signed") and "date: signed" in said
    rows, said = _run(con, "CAST(signed AS DATE)", measures=["new_customers@life(7, 13)"])
    assert rows == ((0,),) and len(said) == 1


def test_where_no_step_is_read_there_is_nothing_to_say(con):
    assert _run(con, "CAST(signed AS DATE)", measures=["new_customers@D7"], by=["cohort_month"])[1] == []
    assert _run(con, "CAST(signed AS DATE)", by=["month"])[1] == []
    assert _run(con, "imported", by=["life_week"])[1] == [], "a day of its own, not the anchor: its step of life is what is asked"


def test_every_database_says_it():
    for dialect in DIALECTS:
        c = Engine(build(_raw("coalesce(signed, imported)")), dialect=dialect).compile({"measures": ["rate"], "by": ["life_week"], **SPAN})
        assert "NOT_COHORT_SIZE" in {n.code for n in c.notes}, dialect
