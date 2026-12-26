"""Hand cases, then drawn requests, for the second reference evaluator (tests/reference_cells/).

The hand cases run on a small shop of their own: every number in an expectation is counted on the raw rows.
The drawn cases use the strategies and pools of test_differential.py on the dirty shop, comparing the engine,
the first reference (tests/reference/) and this second one.
"""
from __future__ import annotations

import datetime as dt
import os
from typing import Any

import duckdb
import pytest
import reference_cells
from conftest import DATA
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from maratus import Engine, ModelError, QueryError, build

D = dt.date
HAND_MODEL: dict[str, Any] = {
    "name": "cells",
    "tables": {
        "customers": {"key": "customer_id"},
        "campaigns": {"key": "campaign_id"},
        "products": {"key": "product_id"},
    },
    "entity": {
        "table": "customers", "key": "customer_id", "anchor": "first_order",
        "anchors": {"first_order": "first_order_date", "signup": "signup_date"},
    },
    "facts": {
        "orders": {"table": "orders", "date": "order_date", "entity": "customer_id",
                   "joins": {"campaigns": "campaign_id", "products": "product_id"}},
        "spend": {"table": "ad_spend", "date": "day", "joins": {"campaigns": "campaign_id"}},
    },
    "dimensions": {
        "country": {"table": "customers", "expr": "country"},
        "channel": {"table": "campaigns", "expr": "channel"},
        "status": {"table": "orders", "expr": "status"},
        "product": {"table": "products", "expr": "name"},
        "amount": {"table": "orders", "expr": "amount"},
    },
    "measures": {
        "revenue": {"fact": "orders", "agg": "sum", "expr": "amount"},
        "orders": {"fact": "orders", "agg": "count"},
        "buyers": {"fact": "orders", "agg": "count_distinct", "expr": "customer_id"},
        "average_order": {"fact": "orders", "agg": "avg", "expr": "amount"},
        "max_order": {"fact": "orders", "agg": "max", "expr": "amount"},
        "min_order": {"fact": "orders", "agg": "min", "expr": "amount"},
        "median_order": {"fact": "orders", "agg": "median", "expr": "amount"},
        "std_order": {"fact": "orders", "agg": "stddev", "expr": "amount"},
        "aov": {"expr": "revenue / nullif(orders, 0)"},
        "spend": {"fact": "spend", "agg": "sum", "expr": "cost"},
        "guarded_avg": {"fact": "orders", "agg": "avg", "expr": "amount", "guard": "orders >= 3"},
        "avg_customer": {"agg": "avg", "of": "revenue", "per": "entity"},
    },
    "modifiers": {
        "paid": {"filters": {"channel": "paid"}},
        "completed": {"where": "{status} <> 'refunded'"},
        "no_top": {"trim": {"measure": "revenue", "drop_largest": 1}},
    },
}

HAND_DATA = """
CREATE TABLE customers(customer_id INTEGER, first_order_date DATE, signup_date DATE, country VARCHAR);
INSERT INTO customers VALUES (1, DATE '2026-01-05', DATE '2026-01-01', 'DE'),
                             (2, DATE '2026-01-10', DATE '2026-01-08', 'FR'),
                             (3, DATE '2026-01-20', DATE '2026-01-20', NULL),
                             (4, DATE '2026-02-05', DATE '2026-02-01', 'DE');
CREATE TABLE campaigns(campaign_id INTEGER, channel VARCHAR);
INSERT INTO campaigns VALUES (1, 'paid'), (2, 'organic');
CREATE TABLE products(product_id INTEGER, name VARCHAR);
INSERT INTO products VALUES (1, 'Lamp'), (2, 'Kite');
CREATE TABLE orders(order_id INTEGER, customer_id INTEGER, campaign_id INTEGER, order_date DATE, amount DOUBLE,
                    status VARCHAR, product_id INTEGER);
INSERT INTO orders VALUES
  (1, 1, 1, DATE '2026-01-05', 100.0, 'completed', 1),
  (2, 1, 2, DATE '2026-01-07', 50.0, 'completed', 1),
  (3, 2, 1, DATE '2026-01-10', 200.0, 'refunded', 2),
  (4, 2, 2, DATE '2026-01-25', 80.0, 'completed', 2),
  (5, 3, 1, DATE '2026-01-20', NULL, 'completed', 1),
  (6, 4, 2, DATE '2026-02-05', 40.0, 'completed', 2),
  (7, 4, 1, DATE '2026-02-06', 60.0, 'completed', 2),
  (8, 999, 1, DATE '2026-02-10', 25.0, 'completed', 1),
  (9, 1, 1, DATE '2026-01-08', 70.0, 'completed', 1),
  (10, 2, 2, DATE '2026-03-01', 90.0, 'completed', 1),
  (11, 3, 1, DATE '2026-02-20', 110.0, 'completed', 2);
CREATE TABLE ad_spend(campaign_id INTEGER, day DATE, cost DOUBLE);
INSERT INTO ad_spend VALUES (1, DATE '2026-01-10', 10.0), (1, DATE '2026-02-10', 20.0),
                            (1, DATE '2026-03-10', 40.0), (1, DATE '2026-04-10', 80.0);
"""

CLAMP_DATA = """
CREATE TABLE customers(customer_id INTEGER, first_order_date DATE, signup_date DATE, country VARCHAR);
INSERT INTO customers VALUES (1, DATE '2026-01-31', DATE '2026-01-31', 'DE');
CREATE TABLE campaigns(campaign_id INTEGER, channel VARCHAR);
INSERT INTO campaigns VALUES (1, 'paid');
CREATE TABLE products(product_id INTEGER, name VARCHAR);
INSERT INTO products VALUES (1, 'Lamp');
CREATE TABLE orders(order_id INTEGER, customer_id INTEGER, campaign_id INTEGER, order_date DATE, amount DOUBLE,
                    status VARCHAR, product_id INTEGER);
INSERT INTO orders VALUES (1, 1, 1, DATE '2026-01-31', 10.0, 'completed', 1);
CREATE TABLE ad_spend(campaign_id INTEGER, day DATE, cost DOUBLE);
"""


def same_value(a: Any, b: Any) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == pytest.approx(b, rel=1e-9, abs=1e-9)
    return a == b


def same_rows(got: Any, want: Any) -> bool:
    got, want = [tuple(r) for r in got], [tuple(r) for r in want]
    return len(got) == len(want) and all(len(g) == len(w) and all(same_value(x, y) for x, y in zip(g, w)) for g, w in zip(got, want))


class Hand:
    def __init__(self, sql: str):
        self.model = build(HAND_MODEL)
        self.con = duckdb.connect()
        self.con.execute(sql)
        self.engine = Engine(self.model)
        self.evaluator = reference_cells.Evaluator(self.model, self.con)

    def new(self, req: dict[str, Any]) -> list[tuple[Any, ...]]:
        return self.evaluator.answer(req)

    def engine_rows(self, req: dict[str, Any]) -> list[tuple[Any, ...]]:
        return [tuple(r) for r in self.engine.run(req, self.con).rows]


@pytest.fixture(scope="module")
def hand() -> Hand:
    return Hand(HAND_DATA)


@pytest.fixture(scope="module")
def clamp() -> Hand:
    return Hand(CLAMP_DATA)


def check(hand: Hand, req: dict[str, Any], want: list[tuple[Any, ...]], engine: bool = True) -> None:
    got = hand.new(req)
    assert same_rows(got, want), f"second reference: {got}, hand answer: {want}"
    if engine:
        again = hand.engine_rows(req)
        assert same_rows(again, want), f"engine: {again}, hand answer: {want}"


# ---------------------------------------------------------------- hand cases

def test_sums_counts_distinct_counts_averages_and_empty_values(hand: Hand) -> None:
    q = {"measures": ["revenue", "orders", "buyers", "average_order", "max_order", "min_order", "median_order"],
         "as_of": "2026-02-15"}
    check(hand, q, [(625.0, 9, 5, 78.125, 200.0, 25.0, 65.0)])
    # by country: the customer 999 (absent from customers) and customer 3 (no country) are both in the empty group
    q = {"measures": ["revenue", "orders"], "by": ["country"], "as_of": "2026-02-15"}
    check(hand, q, [("DE", 320.0, 5), ("FR", 280.0, 2), (None, 25.0, 2)])
    # a sum over rows whose expr is all empty is empty; a count of those rows is 1
    q = {"measures": ["revenue", "orders", "buyers", "average_order"], "as_of": "2026-02-15", "filters": {"amount": {"empty": True}}}
    check(hand, q, [(None, 1, 1, None)])
    # `not` keeps the rows without a value (customer 3 and the unknown customer 999)
    q = {"measures": ["revenue", "orders", "buyers", "average_order"], "as_of": "2026-02-15", "filters": {"country": {"not": ["DE"]}}}
    check(hand, q, [(305.0, 4, 3, 305.0 / 3)])


def test_formulas_guards_shares_and_comparisons(hand: Hand) -> None:
    q = {"measures": ["revenue", "orders", "f1"], "by": ["month"], "as_of": "2026-02-15",
         "period": ["2026-01-01", "2026-03-31"], "formulas": {"f1": "revenue / nullif(orders, 0)"}}
    check(hand, q, [(D(2026, 1, 1), 500.0, 6, 500.0 / 6), (D(2026, 2, 1), 125.0, 3, 125.0 / 3),
                    (D(2026, 3, 1), None, None, None)])
    q = {"measures": ["guarded_avg", "average_order"], "by": ["month"], "as_of": "2026-02-15",
         "period": ["2026-01-01", "2026-03-31"]}
    check(hand, q, [(D(2026, 1, 1), 100.0, 100.0), (D(2026, 2, 1), 125.0 / 3, 125.0 / 3), (D(2026, 3, 1), None, None)])
    q = {"measures": ["guarded_avg", "average_order"], "as_of": "2026-02-15", "filters": {"country": ["FR"]}}
    check(hand, q, [(None, 140.0)])                         # two orders: the guard orders >= 3 is false
    # share: paid revenue / all revenue, 455 / 625
    q = {"measures": ["revenue", "revenue@share(paid)"], "as_of": "2026-02-15"}
    check(hand, q, [(625.0, 0.728)])
    # the shift moves January into February, and as_of cuts their moved days after 15 February:
    # 20 and 25 January become 20 and 25 February, after as_of, so only 100 + 50 + 70 + 200 = 420 is in February
    q = {"measures": ["revenue", "revenue@delta(-1, month)", "revenue@relative_change(-1, month)"],
         "by": ["month"], "as_of": "2026-02-15"}
    check(hand, q, [(D(2026, 1, 1), 500.0, 500.0, None), (D(2026, 2, 1), 125.0, -295.0, -295.0 / 420.0)])


def test_filters_or_and_modifiers(hand: Hand) -> None:
    q = {"measures": ["revenue", "orders", "buyers"], "as_of": "2026-02-15",
         "filters": {"or": [{"country": "DE"}, {"status": "refunded"}]}}
    check(hand, q, [(520.0, 6, 3)])
    q = {"measures": ["revenue@completed", "orders@paid", "revenue@share(paid)"], "as_of": "2026-02-15"}
    check(hand, q, [(425.0, 6, 0.728)])
    # @ignore lifts the request's filter; the row keys come from the same instance without @ignore
    q = {"measures": ["revenue@ignore(country)", "orders"], "by": ["country"], "as_of": "2026-02-15",
         "filters": {"country": ["DE"]}}
    check(hand, q, [("DE", 320.0, 5)])
    q = {"measures": ["revenue@ignore(country)", "orders"], "by": ["month"], "as_of": "2026-02-15",
         "filters": {"country": ["DE"]}}
    check(hand, q, [(D(2026, 1, 1), 500.0, 3), (D(2026, 2, 1), 125.0, 2)])
    # @total(country) drops the key: the same total in every row of the underlying measure
    q = {"measures": ["revenue@total(country)"], "by": ["country"], "as_of": "2026-02-15"}
    check(hand, q, [("DE", 625.0), ("FR", 625.0), (None, 625.0)])


def test_life_windows_cohorts_and_request_anchor(hand: Hand) -> None:
    q = {"measures": ["buyers@D7", "revenue@D7"], "by": ["cohort_month"], "as_of": "2026-02-15"}
    check(hand, q, [(D(2026, 1, 1), 3, 420.0), (D(2026, 2, 1), 1, 100.0)])
    # the sign-up anchor: customer 1's order of 8 January is day 8 of life and is left out
    q = {"measures": ["buyers@D7", "revenue@D7"], "by": ["cohort_month"], "as_of": "2026-02-15", "anchor": "signup"}
    check(hand, q, [(D(2026, 1, 1), 3, 350.0), (D(2026, 2, 1), 1, 100.0)])
    q = {"measures": ["revenue"], "by": ["month"], "as_of": "2026-02-15", "cohort": ["2026-01-01", "2026-01-31"]}
    check(hand, q, [(D(2026, 1, 1), 500.0)])


def test_as_of_fill_and_future_rows(hand: Hand) -> None:
    q = {"measures": ["orders"], "by": ["month"], "as_of": "2026-02-15", "period": ["2026-01-01", "2026-03-31"]}
    check(hand, q, [(D(2026, 1, 1), 6), (D(2026, 2, 1), 3), (D(2026, 3, 1), None)])
    q = {**q, "fill": False}
    check(hand, q, [(D(2026, 1, 1), 6), (D(2026, 2, 1), 3)])
    q = {"measures": ["orders"], "by": ["month"], "as_of": "2026-02-15", "period": ["2026-03-01", "2026-03-31"]}
    check(hand, q, [(D(2026, 3, 1), None)])
    q = {**q, "fill": False}
    check(hand, q, [])


def test_shift_month_end_clamps_the_day(clamp: Hand) -> None:
    q = {"measures": ["revenue@shift(-1, month)"], "by": ["day"], "as_of": "2026-02-28",
         "period": ["2026-02-01", "2026-02-28"], "fill": False}
    check(clamp, q, [(D(2026, 2, 28), 10.0)])
    q = {**q, "by": ["month"]}
    check(clamp, q, [(D(2026, 2, 1), 10.0)])


def test_shifted_event_cohort_is_the_rows_own_unshifted_date(hand: Hand) -> None:
    """The cohort of a fact without an entity is its row's own date, not a date the shift moves."""
    q = {"measures": ["spend@shift(-1, month)"], "by": ["month"], "as_of": "2026-04-20",
         "cohort": ["2026-01-01", "2026-02-28"]}
    # hand SQL: the January and February rows are in the cohort (original dates); shifted one month forward
    # they are on 10 February (10) and 10 March (20); April's row moves to May, after as_of.
    want = [(D(2026, 2, 1), 10.0), (D(2026, 3, 1), 20.0)]
    assert same_rows(hand.new(q), want)


def test_engine_agrees_on_the_shifted_event_cohort(hand: Hand) -> None:
    q = {"measures": ["spend@shift(-1, month)"], "by": ["month"], "as_of": "2026-04-20",
         "cohort": ["2026-01-01", "2026-02-28"]}
    assert same_rows(hand.engine_rows(q), [(D(2026, 2, 1), 10.0), (D(2026, 3, 1), 20.0)])


def test_not_covered_names_the_feature(hand: Hand) -> None:
    cases = [
        ({"measures": ["revenue"], "as_of": "2026-02-15", "totals": True}, "totals"),
        ({"measures": ["revenue@no_top"], "as_of": "2026-02-15"}, "trim"),
        ({"measures": ["avg_customer"], "as_of": "2026-02-15"}, "nested"),
        ({"measures": ["revenue@last(7, day)"], "as_of": "2026-02-15"}, "window"),
        ({"measures": ["revenue"], "as_of": "2026-02-15", "timezone": "Asia/Kolkata"}, "timezone"),
        ({"measures": ["revenue@anchor(signup)"], "as_of": "2026-02-15"}, "anchor"),
    ]
    for req, word in cases:
        with pytest.raises(reference_cells.NotCovered) as raised:
            hand.new(req)
        assert word in str(raised.value).lower(), (req, str(raised.value))


# ---------------------------------------------------------------- drawn requests

def _drawn():
    import test_differential as td

    measures = [
        "revenue", "orders", "buyers", "tips", "new_customers", "signed_up", "spend", "avg_order", "max_order",
        "min_spend", "p25_spend", "spend_spread", "refunds", "refunded_amount", "campaigns_used", "p90_order",
        "median_order", "order_spread", "big_orders", "events_n", "viewers", "carts", "price_tags", "checkouts",
        "checkout_value", "aov", "arpu", "cac", "roas", "retention", "conversion", "tip_share", "spread",
        "paid_share", "arppu", "mixed", "week2", "guarded_arpu",
    ]
    mods = ["paid", "acq_paid", "de", "eu", "completed", "refunded", "big", "outside_de", "eur"]
    lives = ["D1", "D3", "D7", "D30", "D14", "DAY0", "DAY1", "DAY6", "life(1, 3)", "life(7, 13)",
             "life(0, 2)", "life(4, 4)", "DAY2+", "DAY29+", "DAY0+"]
    shifts = ["shift(-1, month)", "shift(1, week)", "shift(-2, day)", "shift(-1, quarter)", "shift(-1, fiscal_quarter)",
              "shift(1, retail_week)"]
    scopes = ["total", "total(country)", "total(month)", "total(channel, cohort_month)", "total(acq_channel)", "ignore(country)",
              "ignore(channel)", "by(country)", "by(month, channel)", "by(cohort_month, acq_channel)", "ignore(period)",
              "ignore(period, country)"]
    cuts = ["before(2026-02-15)", "after(2026-03-01)"]
    by = ["month", "week", "quarter", "day", "cohort_month", "cohort_week", "country", "channel", "acq_channel",
          "status", "currency", "acq_up", "agency", "acq_agency", "acq_campaigns__channel", "acq_agencies__agency",
          "fiscal_quarter", "fiscal_year", "amount"]
    values = {"channel": ["paid", "organic"], "acq_channel": ["paid", "organic"], "country": ["DE", "FR", "US", "XX", "de"],
              "status": ["completed", "refunded"], "amount": [40.0, 80.0, 120.0], "currency": ["EUR", "GBP", "USD"],
              "agency": ["Northwind", "Bluefin"], "acq_agency": ["Northwind", "Idle"]}

    @st.composite
    def refs(draw: st.DrawFn) -> str:
        name = draw(st.sampled_from(measures))
        # a shift on spend, read through the formulas cac/roas/cac..., together with cohort is the engine bug
        # documented above; the drawn strategy leaves that pair to the hand case
        mod: list[str] = []
        if draw(st.integers(0, 5)) == 0:
            mod += draw(st.lists(st.sampled_from(mods), max_size=2, unique=True))
        if draw(st.integers(0, 3)) == 0:
            mod.append(draw(st.sampled_from(lives)))
        if draw(st.integers(0, 4)) == 0:
            mod.append(draw(st.sampled_from(shifts)))
        if draw(st.integers(0, 4)) == 0:
            mod.append(draw(st.sampled_from(scopes)))
        if draw(st.integers(0, 9)) == 0:
            mod.append(draw(st.sampled_from(cuts)))
        if mod and draw(st.integers(0, 5)) == 0:
            mod[-1] = f"share({mod[-1]})"
        elif mod and mod[-1].startswith("shift") and draw(st.integers(0, 3)) == 0:
            mod[-1] = mod[-1].replace("shift", draw(st.sampled_from(["delta", "relative_change"])))
        elif draw(st.integers(0, 7)) == 0:             # the part of the row in the total over a dimension
            mod.append(f"share({draw(st.sampled_from(['country', 'month', 'channel']))})")
        return "@".join([name, *mod])

    @st.composite
    def conditions(draw: st.DrawFn, depth: int = 0) -> dict[str, Any]:
        if depth < 2 and draw(st.integers(0, 2)):
            join = draw(st.sampled_from(["or", "or", "and"]))
            return {join: [draw(conditions(depth + 1)) for _ in range(draw(st.integers(1, 3)))]}
        dims = draw(st.lists(st.sampled_from(sorted(values)), min_size=1, max_size=2, unique=True))
        return {d: td.allowed(draw, d) for d in dims}

    @st.composite
    def requests(draw: st.DrawFn) -> dict[str, Any]:
        req: dict[str, Any] = {"measures": draw(st.lists(refs(), min_size=1, max_size=3, unique=True)),
                               "by": draw(st.lists(st.sampled_from(by), max_size=2, unique=True)),
                               "as_of": str(td.START + dt.timedelta(days=draw(st.integers(10, td.DAYS))))}
        if draw(st.integers(0, 3)) == 0:
            req["period"] = td.span(draw)
        shifted = any("shift(" in m for m in req["measures"])
        if not shifted and draw(st.integers(0, 3)) == 0:
            req["cohort"] = td.span(draw)
        if draw(st.integers(0, 3)) == 0:
            req["anchor"] = draw(st.sampled_from(["signup", "first_order"]))
        if draw(st.integers(0, 3)) == 0:
            dims = draw(st.lists(st.sampled_from(sorted(values)), min_size=1, max_size=2, unique=True))
            req["filters"] = {d: td.allowed(draw, d) for d in dims}
        if draw(st.integers(0, 4)) == 0:
            c = draw(conditions())
            req["filters"] = {**req.get("filters", {}), **(c if set(c) <= {"or", "and"} else {"and": [c]})}
        if req["by"] and draw(st.integers(0, 4)) == 0:
            req["fill"] = False
        if draw(st.integers(0, 5)) == 0:
            req["guards"] = False
        if draw(st.integers(0, 3)) == 0:
            a, b = draw(refs()), draw(refs())
            shape = draw(st.sampled_from([
                "{a} / nullif({b}, 0)", "{a} - {b}", "coalesce({a}, 0) + 2.5", "greatest({a}, {b})",
                "CASE WHEN round({a}, 9) > round({b}, 9) THEN 1 ELSE 0 END", "round({a} / 9.7, 5)",
                "round({a}, 9) > round({b}, 9)", "round({a}, 9) BETWEEN 20.5 AND round({b}, 9)",
            ]))
            req["formulas"] = {"f1": shape.format(a=a, b=b)}
            req["measures"].append(draw(st.sampled_from(["f1", *(f"f1@{m}" for m in mods)])))
            req["measures"] = list(dict.fromkeys(req["measures"]))
        return req

    return requests()


EXAMPLES = int(os.environ.get("REFCELLS_EXAMPLES", "30"))


@pytest.fixture(scope="module")
def drawn_data():
    import test_differential as td
    from reference import Data as OldData
    con = duckdb.connect()
    con.execute(DATA)
    con.execute(td.DIRT)
    model_new, model_old = td.REF_MODEL, td.REF_MODEL
    new_eval = reference_cells.Evaluator(model_new, con, reference_cells.Data(model_new, con))
    old_data = OldData(model_old, con)
    engine = Engine(td.DIFF_MODEL)
    return con, engine, new_eval, model_old, old_data


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@example(req={"measures": ["aov", "f1"], "by": ["fiscal_quarter", "quarter"], "as_of": "2026-04-28", "fill": False,      # false AND empty: false
              "formulas": {"f1": "round(retention, 9) BETWEEN 20.5 AND round(week2@before(2026-02-15), 9)"}})
@example(req={"measures": ["guarded_arpu"], "by": ["amount"], "as_of": "2026-04-22", "cohort": ["2026-03-01", "2026-03-07"],
              "guards": False})      # guards off: the measures inside a guard make no rows
# a life window shifted forward reads the rows' own dates (SEMANTICS section 4); this evaluator read the moved ones until 22 Dec 2026
@example(req={"measures": ["spend_spread@DAY6@share(shift(1, retail_week))"], "by": [], "as_of": "2026-03-15",
              "filters": {"agency": {"starts_with": "Bluefin"}}})
@example(req={"measures": ["arpu@D7@shift(1, month)", "revenue@DAY2+@shift(1, week)"], "by": ["cohort_month", "month"], "as_of": "2026-03-20"})
@given(req=_drawn())
def test_drawn_requests_engine_old_and_new_agree(drawn_data, req: dict[str, Any]) -> None:
    from reference import Evaluator as OldEvaluator
    from reference import Refused
    con, engine, new_eval, model_old, old_data = drawn_data
    try:
        new = new_eval.answer(req)
    except reference_cells.NotCovered as raised:
        message = str(raised).lower()
        # the retail calendar of test_differential.span's relative periods is not covered by this evaluator
        if "retail" in message:
            return
        try:
            engine.compile(req)
        except (QueryError, ModelError):
            return
        raise AssertionError(f"NotCovered for a request the engine accepts: {raised}: {req}") from raised
    try:
        old = OldEvaluator(model_old, con, old_data).answer(req)
    except Refused:              # a request with no meaning (`between` open on both sides): the second checks no requests, the engine does
        with pytest.raises((QueryError, ModelError)):
            engine.compile(req)
        return
    assert same_rows(new, old), f"engine/old/new differ:\nrequest: {req}\nold: {old}\nnew: {new}"
    try:
        got = [tuple(r) for r in engine.run(req, con).rows]
    except (QueryError, ModelError) as raised:
        raise AssertionError(f"the engine refuses, both references answer: {raised}: {req}") from raised
    assert same_rows(got, old), f"engine differs from both references:\nrequest: {req}\nengine: {got}\nold: {old}\nnew: {new}"


DIFF_EXAMPLES = int(os.environ.get("REFCELLS_DIFF_EXAMPLES", "80"))


def _td_requests():
    import test_differential as td
    return td.requests()


@settings(max_examples=DIFF_EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(req=_td_requests())
def test_the_requests_strategy_of_test_differential_compares_when_covered(drawn_data, req: dict[str, Any]) -> None:
    """The unconstrained differential strategy too: uncovered requests raise NotCovered and are left out here."""
    from reference import Evaluator as OldEvaluator
    from reference import Refused
    con, engine, new_eval, model_old, old_data = drawn_data
    try:
        new = new_eval.answer(req)
    except reference_cells.NotCovered:
        return
    try:
        old = OldEvaluator(model_old, con, old_data).answer(req)
    except Refused:
        return
    assert same_rows(new, old), f"engine/old/new differ:\nrequest: {req}\nold: {old}\nnew: {new}"
    try:
        got = [tuple(r) for r in engine.run(req, con).rows]
    except (QueryError, ModelError) as raised:
        if "only equal units" in str(raised):
            return
        raise
    assert same_rows(got, old), f"engine differs from both references:\nrequest: {req}\nengine: {got}\nold: {old}\nnew: {new}"
