"""A plan known before its days (`ahead: true`) under the calculations along the rows: as_of ends the sales, `period` ends the plan (SEMANTICS sections 2 and 5).

As of 28 February 2026, by month from November 2025:

    month      Nov  Dec  Jan  Feb | Mar  Apr  May  Jun
    planned     10   20   30   40 |  50   60   70   80      each on the first day of its month
    sales       60   70   80   90 |   -    -    -    -      10 March 999: after as_of, no day of it is known

The forecast of the plan stood at 40 from March in the reference and had no row at all in the engine: no month after June was added for it."""
from __future__ import annotations

import datetime as dt

import duckdb
import pytest
from reference import Evaluator
from reference.data import Data

from maratus import Engine, build
from maratus.dialect import DIALECTS

DATA = """
CREATE TABLE plan AS SELECT CAST(DATE '2025-11-01' + to_months(CAST(i AS INTEGER)) AS DATE) AS day, 10 * (i + 1) AS amount FROM range(8) t(i);
CREATE TABLE sales AS SELECT * FROM (VALUES (DATE '2025-11-10', 60), (DATE '2025-12-10', 70), (DATE '2026-01-10', 80), (DATE '2026-02-10', 90), (DATE '2026-03-10', 999)) v(day, amount)"""
MODEL = {"facts": {"sales": {"table": "sales", "date": "day"}, "plan": {"table": "plan", "date": "day", "ahead": True}},
         "measures": {"sales": {"fact": "sales", "agg": "sum", "expr": "amount"}, "planned": {"fact": "plan", "agg": "sum", "expr": "amount"},
                      "behind": {"expr": "planned - sales"}, "miss": {"agg": "avg", "of": "behind", "per": "month"}}}
JUNE, APRIL = ["2025-11-01", "2026-06-30"], ["2025-11-01", "2026-04-15"]


@pytest.fixture(scope="module")
def answer():
    con = duckdb.connect()
    con.execute(DATA)
    m = build(MODEL)
    engine, data = Engine(m, con=con), Data(m, con)

    def answer(formula: str, period=JUNE, by=("month",), measures=()):
        req = {"measures": [*measures, "f"], "formulas": {"f": formula}, "by": list(by), "as_of": "2026-02-28", **({"period": period} if period else {})}
        got = [tuple(r) for r in engine.run(req).rows]
        assert got == [tuple(r) for r in Evaluator(m, con, data).answer(req)], req
        return got
    yield answer
    con.close()


def test_a_plan_is_forecast_from_its_own_end(answer):
    """The plan's months to June are its values; July and August are the estimates. A period cut inside April: April is a part, so the forecast starts there."""
    got = answer("forecast(planned, 2, naive)")
    assert [r[1:] for r in got] == [(v, False) for v in (10, 20, 30, 40, 50, 60, 70, 80)] + [(80, True)] * 2 and got[-1][0] == dt.date(2026, 8, 1)
    assert [r[1:] for r in answer("forecast(planned, 2, naive)", APRIL)] == [(v, False) for v in (10, 20, 30, 40, 50)] + [(50, True)] * 2
    assert [r[2:] for r in answer("forecast(planned, 1, naive)", by=("year", "month_of_year"))][-2:] == [(80, False), (80, True)]
    assert [r[1:] for r in answer("forecast(planned, 2, auto)")][-3:] == [(80, "drift", False), (90, "drift", True), (100, "drift", True)]
    assert [r[1:] for r in answer("forecast(planned, 1, snaive)", ["2025-05-01", "2026-06-30"])][-1] == (0, True), "14 months of the plan, 10 before as_of; July 2025 has none"


def test_what_is_read_beside_sales_is_forecast_from_as_of(answer):
    """planned - sales is known to February: -50 in each month, and so is the average miss of a nested measure."""
    for f in ("behind", "miss"):
        assert [r[1:] for r in answer(f"forecast({f}, 2, naive)")] == [(-50, False)] * 4 + [(-50, True)] * 2 + [(None, False)] * 2
    both = answer("forecast(planned, 1, naive) - forecast(sales, 1, naive)")
    assert [r[1:] for r in both] == [(-50, False)] * 4 + [(-40, True)] + [(None, False)] * 3 + [(None, True)], "March 50 - 90; July of the plan alone"


def test_the_rows_added_past_period_hold_no_plan(answer):
    """The rows a forecast adds are no days counted: the plan is empty there (0 said that nothing is planned in May), one that ignores `period` has its own 70."""
    got = answer("forecast(sales, 3, naive)", APRIL, measures=("planned", "planned@ignore(period)"))
    assert [r[1:3] for r in got] == [(10, 10), (20, 20), (30, 30), (40, 40), (50, 50), (60, 60), (None, 70)]


def test_scores_and_runs_of_a_plan_go_to_the_end_of_period(answer):
    """15 before 30, 65 before 80: every month of the plan is over 20 from January on; without `period` to its last row; read beside the sales to February."""
    assert [r[1] for r in answer("expected(planned, 2)")] == [None, None, 15, 25, 35, 45, 55, 65] == [r[1] for r in answer("expected(planned, 2)", None)]
    assert [r[1] for r in answer("streak(planned > 20)")] == [0, 0, 1, 2, 3, 4, 5, 6] and [r[1] for r in answer("current_streak(planned > 20)")] == [6] * 8
    assert [r[1] for r in answer("current_streak(planned > 20 and sales > 0)")] == [2] * 8
    assert [r[1] for r in answer("expected(planned@shift(1, month), 2)", APRIL)] == [None, None, 25, 35, 45, None], "April shows May; it is a part of a month of `period`"


def test_every_database_compiles_it():
    for name in DIALECTS:
        Engine(build(MODEL), dialect=name).sql({"measures": ["planned", "f"], "formulas": {"f": "forecast(planned, 2, linear)"}, "by": ["month"], "as_of": "2026-02-28", "period": JUNE})
