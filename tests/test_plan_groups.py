"""Nested measures over a fact dated ahead (`ahead: true`, a plan; SEMANTICS section 2): the average miss of a plan per account (a city's
forecasts of its cash, 23 Dec 2026). The groups of a plan are there after as_of, what was paid is not.

As of 15 March; each month's plan and what was paid, by account:

    month       a: plan paid miss    b: plan paid miss    average miss    average plan
    January        10   13    3         20   20    0          1.5             15
    February       12    8    4         30   36    6          5               21
    March          14    9    5          -    -    -          5               14      (100 more paid on the 25th, not known yet)
    April          16    -    -         40    -    -          -               28
    May             -    -    -          -    -    -          -                -
"""
from __future__ import annotations

import datetime as dt
import random
from types import SimpleNamespace
from typing import Any

import duckdb
import pytest
from drawn_parts import EXAMPLES, run_part
from hypothesis import event
from hypothesis import strategies as st
from reference import Data, Evaluator, with_roles
from test_differential import compare

from maratus import Engine, build
from maratus.compiler import Conflict
from maratus.dialect import DIALECTS

DATA = """
CREATE TABLE accounts AS SELECT * FROM (VALUES ('a', 'north'), ('b', 'south')) t(account, region);
CREATE TABLE plan AS SELECT * FROM (VALUES (DATE '2026-01-01', 'a', 10), (DATE '2026-01-01', 'b', 20), (DATE '2026-02-01', 'a', 12), (DATE '2026-02-01', 'b', 30),
    (DATE '2026-03-01', 'a', 14), (DATE '2026-04-01', 'a', 16), (DATE '2026-04-01', 'b', 40)) t(month, account, amount);
CREATE TABLE paid AS SELECT * FROM (VALUES (DATE '2026-01-10', 'a', 13), (DATE '2026-01-11', 'b', 20), (DATE '2026-02-10', 'a', 8), (DATE '2026-02-20', 'b', 36),
    (DATE '2026-03-05', 'a', 9), (DATE '2026-03-25', 'a', 100)) t(day, account, amount);
CREATE TABLE forecast AS SELECT month, account, DATE '2025-12-01' AS published, amount + 5 AS amount FROM plan UNION ALL SELECT month, account, DATE '2025-12-20', amount FROM plan"""
MODEL: dict[str, Any] = {
    "tables": {"accounts": {"key": "account"}},
    "facts": {"plan": {"table": "plan", "date": "month", "ahead": True, "joins": {"accounts": "account"}}, "paid": {"table": "paid", "date": "day", "joins": {"accounts": "account"}},
              "forecast": {"table": "forecast", "date": "month", "ahead": True, "joins": {"accounts": "account"}, "versions": {"version": "published", "per": ["month", "account"]}}},
    "dimensions": {"account": {"table": "accounts"}, "region": {"table": "accounts"}, "published": {"table": "forecast"}},
    "measures": {"plan": {"fact": "plan", "agg": "sum", "expr": "amount"}, "plans": {"fact": "plan", "agg": "count"}, "paid": {"fact": "paid", "agg": "sum", "expr": "amount"},
                 "forecast": {"fact": "forecast", "agg": "sum", "expr": "amount"}, "miss": {"expr": "abs(plan - paid)"}, "plan_x": {"expr": "plan + 0"},
                 "forecast_miss": {"expr": "abs(forecast - paid)"}, "changed": {"expr": "forecast - forecast@version(first)"}, "or_plan": {"expr": "coalesce(paid, plan)"},
                 "avg_miss": {"agg": "avg", "of": "miss", "per": "account"}, "sum_miss": {"agg": "sum", "of": "miss", "per": "account"},
                 "avg_plan": {"agg": "avg", "of": "plan_x", "per": "account"}, "sum_plan": {"agg": "sum", "of": "plan_x", "per": "account"}, "n_plan": {"agg": "count", "of": "plan_x", "per": "account"},
                 "month_plan": {"agg": "avg", "of": "plan", "per": "month"}, "month_miss": {"agg": "max", "of": "miss", "per": ["month", "account"]},
                 "avg_forecast_miss": {"agg": "avg", "of": "forecast_miss", "per": ["month", "account"]}, "avg_changed": {"agg": "avg", "of": "changed", "per": ["month", "account"]},
                 "best_guess": {"agg": "median", "of": "or_plan", "per": ["month", "account"]}, "worst_region": {"agg": "max", "of": "avg_miss", "per": "region"}},
    "modifiers": {"north": {"filters": {"region": ["north"]}}, "large": {"where": "amount >= 15 AND {account} <> 'x'"}},
}
AS_OF, MONTHS = "2026-03-15", {"period": ["2026-01-01", "2026-05-31"]}


@pytest.fixture(scope="module")
def plans() -> duckdb.DuckDBPyConnection:
    c = duckdb.connect()
    c.execute(DATA)
    return c


def _ask(c: Any, *measures: str, **q: Any) -> list[tuple[Any, ...]]:
    m, q = with_roles(build(MODEL)), {"measures": list(measures), "by": [], "as_of": AS_OF, **q}
    rows = [tuple(r) for r in Engine(m, con=c).run(q).rows]
    want = [tuple(pytest.approx(v) if isinstance(v, float) else v for v in r) for r in Evaluator(m, c, Data(m, c)).answer(q)]
    assert rows == want, (rows, want)
    return rows


def test_what_was_paid_in_all_regions_is_not_known_after_as_of_either(plans):
    """13 + 20, 8 + 36 and 9 were paid; April has its plan only, and what will be paid is not 0: until 26 Dec 2026 it was, for a measure read by fewer keys than the answer."""
    for ref in ("paid@total(region)", "paid@by(month)"):
        assert [(r[0].month, *r[1:]) for r in _ask(plans, "plan", ref, by=["month", "region"])] == [
            (1, "north", 10, 33), (1, "south", 20, 33), (2, "north", 12, 44), (2, "south", 30, 44), (3, "north", 14, 9), (4, "north", 16, None), (4, "south", 40, None)]


def test_the_average_miss_of_a_plan(plans):
    rows = _ask(plans, "avg_miss", "avg_plan", "sum_plan", "n_plan", "plan", by=["month"], **MONTHS)
    assert [r[1:] for r in rows] == [(1.5, 15, 30, 2, 30), (5, 21, 42, 2, 42), (5, 14, 14, 1, 14), (None, 28, 56, 2, 56), (None, None, 0, 0, 0)]
    # over the whole period, per account 52 against 30 and 90 against 56; per month of the plan (30 + 42 + 14 + 56) / 4
    assert _ask(plans, "avg_miss", "month_plan", "month_miss", **MONTHS) == [(28, 35.5, 6)]
    assert _ask(plans, "avg_miss", by=["region"], totals=True, **MONTHS) == [("north", 22, False), ("south", 34, False), (None, 28, True)]
    assert _ask(plans, "worst_region", **MONTHS) == [(34,)]


def test_alone_it_makes_the_rows_of_the_months_ahead(plans):
    assert _ask(plans, "avg_plan", by=["month"]) == [(dt.date(2026, m, 1), v) for m, v in ((1, 15), (2, 21), (3, 14), (4, 28))]
    assert _ask(plans, "avg_plan", "avg_miss", "paid", period=["2026-04-01", "2026-05-31"]) == [(28, None, None)]
    assert _ask(plans, "best_guess", period=["2026-03-01", "2026-04-30"]) == [(16,)]          # 9 paid; 16 and 40 planned


def test_the_miss_of_a_forecast_with_versions(plans):
    """The last forecast of each month and account: missed by 3, 0, 4, 6 and 5; each changed by -5 since the first."""
    assert _ask(plans, "avg_forecast_miss", "avg_changed", "avg_forecast_miss@version(first)", **MONTHS) == [(3.6, -5, pytest.approx((2 + 5 + 9 + 1 + 10) / 5))]


@pytest.mark.parametrize("measure, q, why", [("sum_miss", MONTHS, "no group has a value, and a sum of them would say 0; end `period` by 2026-03-15"), ("sum_miss", {}, "would say 0"),
                                             ("sum_miss@ignore(period)", {"period": ["2026-01-01", "2026-02-28"]}, "would say 0"),
                                             ("avg_plan@last(2, month)", MONTHS, "a window over dates under it: not built")])
def test_what_would_say_nothing_was_missed_is_refused(plans, measure, q, why):
    with pytest.raises(Conflict, match=why):
        Engine(build(MODEL), con=plans).run({"measures": [measure], "by": ["month"], "as_of": AS_OF, **q})


def test_a_sum_of_misses_up_to_as_of(plans):
    assert [v for _, v in _ask(plans, "sum_miss", by=["month"], period=["2026-01-01", "2026-03-15"])] == [3, 10, 5]


def test_it_compiles_on_every_database():
    for name in DIALECTS:
        assert Engine(build(MODEL), dialect=name).compile({"measures": ["avg_miss", "sum_plan", "avg_forecast_miss"], "by": ["month", "region"], "as_of": AS_OF, **MONTHS}).sql


# --- drawn requests against the reference evaluator, on more accounts, plans missing and written twice, payments in months without one

@st.composite
def plan_requests(draw) -> dict[str, Any]:
    names = [n for n in MODEL["measures"] if n not in ("sum_miss",)] + ["sum_miss", "avg_miss", "avg_plan", "sum_plan", "avg_forecast_miss"]
    mods = ["", "", "", "@north", "@large", "@ignore(period)", "@total(region)", "@total(month)", "@shift(-1, month)", "@after(2026-03-10)", "@before(2026-04-15)"]
    req: dict[str, Any] = {"measures": list(dict.fromkeys(draw(st.sampled_from(names)) + draw(st.sampled_from(mods)) for _ in range(draw(st.integers(1, 3))))),
                           "by": draw(st.lists(st.sampled_from(["month", "quarter", "week", "account", "region", "month"]), max_size=2, unique=True)),
                           "as_of": draw(st.sampled_from([AS_OF, "2026-01-31", "2026-04-30"]))}
    if (period := draw(st.sampled_from([None, ["2026-01-01", "2026-05-31"], ["2026-04-01", "2026-05-31"], ["2026-01-10", "2026-03-15"], ["2026-01-01", "2026-01-31"]]))) is not None:
        req["period"] = period
    if draw(st.integers(0, 3)) == 0:
        req["filters"] = {"region": draw(st.sampled_from([["south"], {"not": ["south"]}]))}
    if req["by"] and draw(st.integers(0, 2)) == 0:
        req["totals"] = True
    if draw(st.integers(0, 4)) == 0:
        req["fill"] = False
    return req


@pytest.fixture(scope="module")
def drawn():
    c, r = duckdb.connect(), random.Random(10)
    c.execute(DATA)
    c.execute("INSERT INTO accounts VALUES ('c', 'south'), ('d', NULL)")
    for account in ("c", "d", "x", None):                    # x is no account of the table
        for m in r.sample(range(1, 7), 4):
            c.execute("INSERT INTO plan VALUES (?, ?, ?)", [dt.date(2026, m, 1), account, r.randrange(5, 60)])
            for published in r.sample([dt.date(2025, 12, 1), dt.date(2026, 2, 10), dt.date(2026, 4, 2), None], 2):
                c.execute("INSERT INTO forecast VALUES (?, ?, ?, ?)", [dt.date(2026, m, 1), account, published, r.choice([None, 7, 20, 33])])
        for _ in range(6):
            c.execute("INSERT INTO paid VALUES (?, ?, ?)", [dt.date(2026, r.randrange(1, 6), r.randrange(1, 28)), account, r.choice([None, 4, 15, 28])])
    m = with_roles(build(MODEL))
    return c, (SimpleNamespace(name="duckdb", query=lambda sql: c.execute(sql).fetchall()), {}), Data(m, c), (m, m)


@pytest.mark.parametrize("shard", range(3))
def test_plans_agree_with_the_reference(drawn, shard):
    def run(drawn, req):
        c, on, data, models = drawn
        event(compare(c, on, data, req, models))
    cases = [{"measures": ["avg_miss", "sum_plan", "paid"], "by": ["month"], "as_of": AS_OF, "totals": True, **MONTHS},
             {"measures": ["avg_plan@shift(-1, month)", "avg_miss"], "by": ["month", "region"], "as_of": AS_OF, **MONTHS},
             {"measures": ["avg_plan", "month_miss@ignore(period)"], "by": [], "as_of": "2026-01-31", "period": ["2026-01-01", "2026-01-31"]},     # not the plan of a month nothing is known to be paid in
             {"measures": ["n_plan@north", "sum_miss"], "by": ["account"], "as_of": AS_OF, "period": ["2026-01-10", "2026-03-15"]}]
    run_part(run, "test_plans_agree_with_the_reference", plan_requests(), cases, EXAMPLES, shard, 3, drawn)
