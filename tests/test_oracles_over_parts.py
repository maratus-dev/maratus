"""Test oracles over parts (Rigger and Su 2020, ternary logic partitioning), on requests and partitions Hypothesis draws.

A request is asked on the whole and on the two parts of a partition of its rows (a dimension's values `in` a list and
`not` in it: `not` keeps the rows without a value too), and the answers are compared with what the maths of the
measure says, with no reference answer:

- a formula over additive measures (aov, arpu, paid_share) on the whole equals the formula over the summed parts of its
  BASE measures (not the sum of the formula's parts: a ratio is no sum);
- where there is no equality: max(parts) <= count_distinct(whole) <= sum(parts); the median of the whole lies between
  the least and the greatest median of the parts;
- an attribute of the entity splits the entity's distinct count exactly (a customer has one country);
- nesting: D7 <= D30 <= total, last(7, day) <= last(30, day), capped <= total, core <= no_whales <= total, for sums that
  cannot be negative.

They are ordinary Hypothesis tests on the shop on DuckDB; test_oracles_over_parts_catch_bugs plants a wrong engine for
each. `Engine.invariants` (src/maratus/properties.py, checks made from a request) could hold the first
three too: see the report of the change.

    DIFFTEST=quick pytest tests/test_oracles_over_parts.py
"""
from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

PROFILES = {"quick": 15, "full": 60, "nightly": 400}
EXAMPLES = int(os.environ.get("ORACLES_EXAMPLES", PROFILES[os.environ.get("DIFFTEST", "full")]))
HYP = {"max_examples": EXAMPLES, "deadline": None, "suppress_health_check": [HealthCheck.too_slow, HealthCheck.function_scoped_fixture]}

# the values of a dimension a part is made of: a list of them, and the rest (the rows without a value too)
VALUES = {"country": ["DE", "FR", "US"], "acq_channel": ["paid", "organic"], "status": ["completed", "refunded"], "channel": ["paid", "organic"]}
ENTITY_ATTRIBUTES = ("country", "acq_channel")      # one value per customer: it splits the customers
DAYS = ["2026-01-01", "2026-02-15", "2026-03-20", "2026-05-01"]
TOL = 1e-6

Ask = Callable[[dict[str, Any]], dict[tuple, tuple]]


@pytest.fixture()
def ask(engine, con) -> Ask:
    """The rows of a request as {the keys of `by`: the measures' values}."""
    def go(req: dict[str, Any]) -> dict[tuple, tuple]:
        r = engine.run(req, con=con)
        k = len(req.get("by") or [])
        return {tuple(row[:k]): tuple(row[k:]) for row in r.rows}
    return go


@st.composite
def partitions(draw, dims=tuple(VALUES), exclude: str | None = None):
    """(dimension, the values of its first part), and the context both parts and the whole share: `by`, a period, a
    filter on another dimension."""
    dim = draw(st.sampled_from([d for d in dims if d != exclude]))
    vals = draw(st.lists(st.sampled_from(VALUES[dim]), min_size=1, max_size=len(VALUES[dim]) - 1 or 1, unique=True))
    return dim, vals, draw(context(dim))


@st.composite
def context(draw, dim: str, keys=("month", "country", "acq_channel", "status", "channel", "cohort_month")):
    req: dict[str, Any] = {}
    by = [k for k in draw(st.lists(st.sampled_from([k for k in keys if k != dim]), max_size=1, unique=True))]
    if by:
        req["by"] = by
    if draw(st.booleans()):
        a, b = sorted(draw(st.lists(st.sampled_from(DAYS), min_size=2, max_size=2, unique=True)))
        req["period"] = [a, b]
    other = draw(st.sampled_from([None, *[d for d in ENTITY_ATTRIBUTES if d != dim and d not in by]]))
    if other:
        req["filters"] = {other: draw(st.lists(st.sampled_from(VALUES[other]), min_size=1, max_size=1))}
    if draw(st.booleans()):
        req["as_of"] = draw(st.sampled_from(DAYS[2:]))
    return req


def _split(ask: Ask, measures: list[str], dim: str, vals: list[str], ctx: dict[str, Any]) -> tuple[dict, dict, dict]:
    """The rows of `measures` on the whole and on the part `dim in vals` and its rest (`dim not in vals`)."""
    def one(extra: dict[str, Any] | None) -> dict:
        req = {**ctx, "measures": measures}
        if extra is not None:
            req["filters"] = {**ctx.get("filters", {}), dim: extra}
        return ask(req)
    return one(None), one(vals), one({"not": vals})


def _num(v: Any) -> float | None:
    return None if v is None else float(v)


def _add(*xs: float | None) -> float:
    return sum(x or 0.0 for x in xs)      # a sum or count of no rows is empty or 0: one value (properties.py)


def _near(a: float | None, b: float | None) -> bool:
    return abs((a or 0.0) - (b or 0.0)) <= TOL * max(1.0, abs(a or 0.0), abs(b or 0.0))


def _ratio(a: float | None, b: float | None) -> float | None:
    return None if not b else (a or 0.0) / b          # nullif(b, 0)


# -- a formula over additive measures = the formula over the summed parts of its base measures ----------------------------------

# derived measure -> (its base measures, the formula over them as the model writes it, the dimensions whose parts all of
# the bases reach: new_customers has no link to an order's status or channel)
DERIVED = {"aov": (["revenue", "orders"], _ratio, ("country", "status", "channel", "acq_channel")),
           "arpu": (["revenue", "new_customers"], _ratio, ENTITY_ATTRIBUTES),
           "paid_share": (["revenue@paid", "revenue"], _ratio, ("country", "status", "acq_channel", "channel"))}


def tlp_derived(ask: Ask, name: str, dim: str, vals: list[str], ctx: dict[str, Any]) -> list[str]:
    bases, formula, _ = DERIVED[name]
    whole, a, b = _split(ask, [name, *bases], dim, vals, ctx)
    problems = []
    for key, row in whole.items():
        parts = [p.get(key, (None,) * len(row)) for p in (a, b)]
        summed = [_add(*(_num(p[i + 1]) for p in parts)) for i in range(len(bases))]
        want, got = formula(*summed), _num(row[0])
        if want is None or got is None:
            if (want is None) != (got is None) and any(summed):
                problems.append(f"{name} by {key}: the whole {got}, the formula over the summed parts {want}")
        elif not _near(got, want):
            problems.append(f"{name} by {key}: the whole {got}, the formula over the summed parts {want}")
    return problems


@pytest.mark.parametrize("name", sorted(DERIVED))
def test_a_formula_over_additive_measures_equals_the_formula_over_the_summed_parts(ask, name):
    @given(p=partitions(DERIVED[name][2]))
    @settings(**HYP)
    def run(p):
        dim, vals, ctx = p
        assert not tlp_derived(ask, name, dim, vals, ctx)
    run()


# -- bounds where there is no equality ---------------------------------------------------------------------------------------------

def distinct_bounds(ask: Ask, measure: str, dim: str, vals: list[str], ctx: dict[str, Any]) -> list[str]:
    whole, a, b = _split(ask, [measure], dim, vals, ctx)
    problems = []
    for key, row in whole.items():
        w, pa, pb = _num(row[0]) or 0.0, _num(a.get(key, (None,))[0]) or 0.0, _num(b.get(key, (None,))[0]) or 0.0
        if not (max(pa, pb) - TOL <= w <= pa + pb + TOL):
            problems.append(f"{measure} by {key}: parts {pa} and {pb}, the whole {w}")
    return problems


@pytest.mark.parametrize("measure", ["buyers", "campaigns_used", "buyers@D30", "campaigns_used@paid"])
def test_a_distinct_count_lies_between_the_largest_part_and_the_sum_of_the_parts(ask, measure):
    @given(p=partitions())
    @settings(**HYP)
    def run(p):
        dim, vals, ctx = p
        assert not distinct_bounds(ask, measure, dim, vals, ctx)
    run()


def median_bounds(ask: Ask, measure: str, dim: str, vals: list[str], ctx: dict[str, Any]) -> list[str]:
    whole, a, b = _split(ask, [measure], dim, vals, ctx)
    problems = []
    for key, row in whole.items():
        parts = [_num(p[key][0]) for p in (a, b) if key in p and p[key][0] is not None]
        w = _num(row[0])
        if w is not None and parts and not (min(parts) - TOL <= w <= max(parts) + TOL):
            problems.append(f"{measure} by {key}: medians of the parts {parts}, of the whole {w}")
    return problems


# an order's median holds for any partition of the orders; a customer's median (each customer's revenue) only for one of
# the customers: a status splits a customer's own revenue between the parts
MEDIANS = [("median_order", tuple(VALUES)), ("median_customer", ENTITY_ATTRIBUTES)]


@pytest.mark.parametrize(("measure", "dims"), MEDIANS)
def test_the_median_of_the_whole_lies_between_the_medians_of_the_parts(ask, measure, dims):
    @given(p=partitions(dims))
    @settings(**HYP)
    def run(p):
        dim, vals, ctx = p
        assert not median_bounds(ask, measure, dim, vals, ctx)
    run()


# a trim is not here: outliers are ranked in each row, so the parts' trimmed buyers are not the whole's (properties.py)
# -- an attribute of the entity splits count_distinct of the entity exactly --------------------------------------------------------

def entity_split(ask: Ask, measure: str, dim: str, vals: list[str], ctx: dict[str, Any]) -> list[str]:
    whole, a, b = _split(ask, [measure], dim, vals, ctx)
    return [f"{measure} by {key}: parts {a.get(key)} and {b.get(key)}, the whole {row}" for key, row in whole.items()
            if not _near(_num(row[0]), _add(_num(a.get(key, (None,))[0]), _num(b.get(key, (None,))[0])))]


@pytest.mark.parametrize("measure", ["buyers", "buyers@D7", "buyers@paid"])
def test_an_attribute_of_the_customer_splits_the_distinct_buyers_exactly(ask, measure):
    @given(p=partitions(ENTITY_ATTRIBUTES))
    @settings(**HYP)
    def run(p):
        dim, vals, ctx = p
        assert not entity_split(ask, measure, dim, vals, ctx)
    run()


# -- nesting ----------------------------------------------------------------------------------------------------------------------

# (the smaller, the larger, the keys of `by` both are read by), all for sums and counts that cannot be negative
NESTED = [("revenue@D7", "revenue@D30", ("cohort_month",)), ("revenue@D30", "revenue", ("cohort_month",)),
          ("buyers@D7", "buyers@D30", ("cohort_month",)), ("orders@D7", "orders@D30", ("cohort_month",)),
          ("revenue@last(7, day)", "revenue@last(30, day)", ("day",)), ("revenue@last(30, day)", "revenue@to_date(year)", ("day",)),
          ("revenue@capped", "revenue", ("month", "country")), ("orders@orders_capped", "orders", ("month", "country")),
          ("revenue@core", "revenue@no_whales", ("month", "country")), ("revenue@no_whales", "revenue", ("month", "country")),
          ("revenue@core", "revenue@capped", ("month",)), ("buyers@no_whales", "buyers", ("month", "country")),
          ("revenue@no_top1", "revenue", ("month", "country")), ("buyers", "orders", ("month", "country"))]


def nesting(ask: Ask, small: str, big: str, ctx: dict[str, Any]) -> list[str]:
    problems = []
    for key, row in ask({**ctx, "measures": [small, big]}).items():
        s, b = _num(row[0]), _num(row[1])
        if s is not None and s > (b if b is not None else 0.0) + TOL * max(1.0, abs(s)):
            problems.append(f"{small} {s} > {big} {b} by {key}")
    return problems


@st.composite
def nested(draw):
    small, big, keys = draw(st.sampled_from(NESTED))
    ctx: dict[str, Any] = {"by": [draw(st.sampled_from(keys))]}
    if draw(st.booleans()):
        ctx["filters"] = {"acq_channel": draw(st.lists(st.sampled_from(VALUES["acq_channel"]), min_size=1, max_size=1))}
    # not for life windows: a customer who has not lived the longer window by as_of is left out of it only (SEMANTICS section 4),
    # so D7 <= D30 holds for the same customers, not for the counts: found by the first run, buyers@D7 128 > buyers@D30 84
    if draw(st.booleans()) and "day" not in ctx["by"] and "cohort_month" not in ctx["by"]:
        ctx["as_of"] = draw(st.sampled_from(DAYS[1:]))
    return small, big, ctx


def test_a_smaller_context_never_exceeds_a_larger_one(ask):
    @given(n=nested())
    @settings(**HYP)
    def run(n):
        small, big, ctx = n
        assert not nesting(ask, small, big, ctx), (small, big, ctx)
    run()


# -- each oracle can fail: the engine's answer made wrong on purpose ------------------------------------------------------------------

def _wrong(engine, con, change: Callable[[list[tuple[str, ...]], tuple[str, ...], dict], list[tuple]]) -> Ask:
    """An ask whose rows `change(rows, columns, request)` has made wrong."""
    def go(req: dict[str, Any]) -> dict[tuple, tuple]:
        r = engine.run(req, con=con)
        k = len(req.get("by") or [])
        return {tuple(row[:k]): tuple(row[k:]) for row in change(list(r.rows), r.columns, req)}
    return go


def _scaled(column: str, factor: float):
    def change(rows, columns, req):
        i = columns.index(column)
        return [tuple(v * factor if j == i and v is not None else v for j, v in enumerate(r)) for r in rows]
    return change


FIXED = {"by": ["month"]}


def test_the_oracles_catch_a_wrong_answer(engine, con):
    """A formula whose base measure is read a tenth too high in the whole, a distinct count that adds a part twice, a
    median outside its parts, an entity split that loses a customer, a window larger than its bigger one."""
    eng = engine
    # TLP: the whole's aov 10 % too high, so it is not the formula over the summed parts of revenue and orders
    bad = _wrong(eng, con, lambda rows, cols, req: _scaled("aov", 1.1)(rows, cols, req) if "filters" not in req and "aov" in cols else rows)
    assert tlp_derived(bad, "aov", "country", ["DE"], {"by": ["month"]}) or tlp_derived(bad, "aov", "country", ["DE"], {})
    # a distinct count of the whole that is above the sum of its parts
    over = _wrong(eng, con, lambda rows, cols, req: _scaled("buyers", 2.0)(rows, cols, req) if "filters" not in req else rows)
    assert distinct_bounds(over, "buyers", "country", ["DE"], {})
    under = _wrong(eng, con, lambda rows, cols, req: _scaled("buyers", 0.4)(rows, cols, req) if "filters" not in req else rows)
    assert distinct_bounds(under, "buyers", "country", ["DE"], {})
    # a median of the whole above both parts'
    high = _wrong(eng, con, lambda rows, cols, req: _scaled("median_order", 3.0)(rows, cols, req) if "filters" not in req else rows)
    assert median_bounds(high, "median_order", "status", ["refunded"], {})
    # an entity's attribute that does not split: the part's buyers lose a tenth
    lose = _wrong(eng, con, lambda rows, cols, req: _scaled("buyers", 0.9)(rows, cols, req) if "filters" in req else rows)
    assert entity_split(lose, "buyers", "country", ["DE"], {})
    # nesting: the larger measure's sign flipped (a threshold read on the wrong side), and the smaller one made larger
    flip = _wrong(eng, con, lambda rows, cols, req: _scaled("revenue@D30", -1.0)(rows, cols, req) if "revenue@D30" in cols else rows)
    assert nesting(flip, "revenue@D7", "revenue@D30", {"by": ["cohort_month"]})
    grown = _wrong(eng, con, lambda rows, cols, req: _scaled("revenue@capped", 1.5)(rows, cols, req) if "revenue@capped" in cols else rows)
    assert nesting(grown, "revenue@capped", "revenue", {"by": ["month"]})


def test_the_oracles_hold_on_the_answers_as_they_are(ask):
    """The same fixed requests, no change: nothing to report (a guard against an oracle that fires on everything)."""
    assert not tlp_derived(ask, "aov", "country", ["DE"], {"by": ["month"]})
    assert not distinct_bounds(ask, "buyers", "country", ["DE"], {})
    assert not median_bounds(ask, "median_order", "status", ["refunded"], {})
    assert not entity_split(ask, "buyers", "country", ["DE"], {})
    assert not nesting(ask, "revenue@D7", "revenue@D30", {"by": ["cohort_month"]})
