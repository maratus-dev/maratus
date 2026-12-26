"""The further properties of one request (src/maratus/properties_more.py): coarse = fine, a shift = the
period before, a share = part over whole, having = the rows that hold, NoREC. Each holds on the shop, each catches an
engine made wrong on purpose (its compile changes the requests it is asked), and each leaves out, by its rule, the
requests it does not hold for."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from conftest import MODEL

from maratus import Engine
from maratus.builder.moments import _Moments
from maratus.invariants import invariants
from maratus.reconcile import Reconciliation

REQUEST: dict[str, Any] = {
    "measures": ["revenue", "orders", "new_customers@paid", "orders@shift(-1, month)", "revenue@share(paid)", "aov"],
    "by": ["month", "country"], "period": ["2026-01-10", "2026-05-31"], "as_of": "2026-06-30",
    "filters": {"channel": ["paid", "organic"], "or": [{"country": ["DE"]}, {"status": {"not": ["refunded"]}}]},
    "having": {"orders": {"gt": 2}}, "totals": True}
NAMES = {"month = sum of its days", "shift(-1, month) = the period before", "share = part over whole",
         "having = the rows that hold", "NoREC on channel", "NoREC on or, and"}


def _ask(con, request: dict[str, Any], only: str | list[str], change=None) -> Reconciliation:
    """The properties of the request on the shop; `change(q)` changes each request the engine is asked first (a measure
    it renames keeps its column's name: the engine answers another measure under the name asked)."""
    engine = Engine.from_file(MODEL, con=con)

    def compile_(q: dict[str, Any]):
        wrong = dict(q)
        if change:
            change(wrong)
        c = engine.compile(wrong)
        names = dict(zip(wrong["measures"], q["measures"]))
        return replace(c, columns=tuple(names.get(x, x) for x in c.columns))
    return invariants(engine.model, compile_, engine._rows, engine.dialect.finish, request, only)


def _problems(report: Reconciliation, name: str) -> tuple[str, ...]:
    return next(o.problems for o in report.outcomes if o.name == name)


def test_the_further_properties_hold_on_the_shop(con):
    report = _ask(con, REQUEST, sorted(NAMES))
    assert report.ok and {o.name for o in report.outcomes} == NAMES, str(report)
    assert all(o.rows > 0 for o in report.outcomes), str(report)


def test_a_cohort_month_is_the_sum_of_its_cohort_days(con):
    report = _ask(con, {"measures": ["orders", "revenue@D7", "signed_up"], "by": ["cohort_month", "channel"], "as_of": "2026-06-30"}, "sum of its")
    assert report.ok and [o.name for o in report.outcomes] == ["cohort_month = sum of its cohort_days"], str(report)


def test_a_day_left_out_of_the_days_is_caught(con):
    def cut(q):
        if "day" in q["by"]:
            q["period"] = ["2026-01-11", "2026-05-31"]
    problems = _problems(_ask(con, REQUEST, "sum of its", cut), "month = sum of its days")
    assert problems and all(p.split(": row ")[1].startswith("(2026-01-01, ") for p in problems), problems


def test_a_shift_by_the_wrong_number_of_months_is_caught(con):
    def two(q):
        q["measures"] = [m.replace("shift(-1, month)", "shift(-2, month)") for m in q["measures"]]
    problems = _problems(_ask(con, REQUEST, "shift(", two), "shift(-1, month) = the period before")
    assert problems and all(p.startswith("orders@shift(-1, month): row (2026-0") for p in problems), problems


def test_a_share_over_the_wrong_whole_is_caught(con):
    def whole(q):
        q["measures"] = [m.replace("revenue@share(paid)", "revenue@paid@share(de)") for m in q["measures"]]
    problems = _problems(_ask(con, REQUEST, "share = ", whole), "share = part over whole")
    assert problems and all(p.startswith("revenue@share(paid): row (") for p in problems), problems


def test_having_left_unapplied_is_caught(con):
    def drop(q):
        q.pop("having", None)
    problems = _problems(_ask(con, REQUEST, "having = ", drop), "having = the rows that hold")
    assert problems and all(p.endswith("do not pass") for p in problems), problems


def test_a_filter_read_on_another_dimension_is_caught(con):
    """The engine's WHERE on the channel that brought the customer, the flag counted on the order's channel."""
    def other(q):
        if "channel" in (q.get("filters") or {}):
            q["filters"] = {"acq_channel": q["filters"]["channel"]}
    problems = _problems(_ask(con, {**REQUEST, "filters": {"channel": ["paid"]}}, "NoREC on channel", other), "NoREC on channel")
    assert problems and all("the rows that pass give" in p for p in problems), problems


def test_an_or_read_without_one_of_its_parts_is_caught(con):
    def lose(q):
        if "or" in q.get("filters", {}):
            q["filters"] = {**{d: x for d, x in q["filters"].items() if d != "or"}, "and": [{"country": ["DE"]}]}
    problems = _problems(_ask(con, REQUEST, "NoREC on or, and", lose), "NoREC on or, and")
    assert problems, problems


def test_each_property_leaves_out_what_its_rule_says(con):
    names = lambda req, only: {o.name for o in _ask(con, req, only).outcomes}
    # a step of life: its cells are shown once lived, by cohort day sooner than by cohort month
    assert not names({"measures": ["orders"], "by": ["cohort_month", "life_week"], "as_of": "2026-06-30"}, "sum of its")
    # a state read on one day is no sum of its days
    assert not names({"measures": ["mrr"], "by": ["month"], "as_of": "2026-06-30"}, "sum of its")
    # `cohort` reads the moved anchors of a shifted measure; another calendar key reads the moved dates
    shifted = {"measures": ["orders@shift(-1, month)", "orders"], "by": ["month"], "as_of": "2026-06-30"}
    assert names(shifted, "shift(") == {"shift(-1, month) = the period before"}
    assert not names({**shifted, "cohort": ["2026-01-01", "2026-03-31"]}, "shift(")
    assert not names({**shifted, "by": ["month", "cohort_month"]}, "shift(")
    assert not names({**shifted, "by": ["week"]}, "shift(")
    # a text compared by order is each database's collation; through a bridge a row is under several values
    assert not names({"measures": ["orders"], "by": ["month"], "filters": {"country": {"gt": "DE"}}, "as_of": "2026-06-30"}, "NoREC")
    assert not names({"measures": ["purchase.viewed"], "by": ["month"], "filters": {"category": ["toys"]}, "as_of": "2026-06-30"}, "NoREC")
    # a rank over every level keeps or drops total rows too
    ranked = {"measures": ["orders", "f1"], "by": ["country"], "totals": True, "formulas": {"f1": "rank(orders, all_levels)"},
              "having": {"f1": {"lt": 3}}, "as_of": "2026-06-30"}
    assert not names(ranked, "having")


def test_a_state_read_on_days_by_a_stage_adds_up_over_its_days(con, monkeypatch):
    """Each day under its own stage (16 Dec 2026): the days by day add up to the month, the halves of `period` to the
    whole, the stages to the totals. Labelled by the last day of each piece, as before, they do not."""
    req = {"measures": ["ticket_days", "subscription_days", "earned"], "by": ["month", "stage_week"], "period": ["2026-01-10", "2026-04-20"],
           "as_of": "2026-06-30", "totals": True}
    only = ["sum of its", "groups", "halves"]
    report = _ask(con, req, only)
    assert report.ok and {o.name for o in report.outcomes} == {"month = sum of its days", "groups = totals", "period = its halves"}, str(report)
    monkeypatch.setattr(_Moments, "stage_days", lambda self, i: ())
    assert {o.name for o in _ask(con, req, only).outcomes if not o.ok} == {"month = sum of its days", "period = its halves"}
