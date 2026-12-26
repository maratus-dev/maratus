"""Calculations over the rows of an answer (running, rank, streak, zscore, shrunk, payback, previous...) against the reference, in every request: the main strategy
(test_differential.py) draws one in a tenth of its answers, never by `year`, and rarely along two keys of the calendar. Here `by` holds two of them in half of the
requests, a calculation is drawn by its kind, so that a rare one comes as often as `running`, its measures carry windows, shifts, trims and lives, and `having`, `sort`,
`limit`, totals and subtotals stand beside it."""
from __future__ import annotations

import datetime as dt

from hypothesis import event
from hypothesis import strategies as st
from test_differential import (  # noqa: F401  (fixtures used by the tests below)
    DAYS,
    FILTERS,
    START,
    case,
    compare,
    condition,
    data,
    dirty,
    dirty_backend,
    payback_condition,
    sharded,
    span,
)

COUNTS = ["orders", "new_customers", "buyers", "sold_n", "carts", "events_n", "refunds"]          # counts: a tie of two floats is told by their last bits, a tie of counts is one
# by kind, so that a rare one comes as often as a filter; each leaves a count a count (the difference of two is one too)
CONTEXT = {"filter": FILTERS, "life": ["D7", "D30", "life(1, 3)", "DAY2+"], "window": ["last(7, day)", "last(1, month)"], "to date": ["to_date(month)", "to_date(year)", "to_date"],
           "shift": ["shift(-1, month)", "shift(-1, year)", "shift(1, week)"], "parallel": ["parallel(-1, month)", "parallel(-1, week)"], "total": ["total", "total(country)", "total(month)"],
           "by": ["by(country)", "by(month)"], "ignore": ["ignore(country)", "ignore(period)"], "trim": ["no_whales", "no_top50", "no_frequent"], "cut": ["before(2026-03-15)", "after(2026-01-20)"],
           "anchor": ["anchor(signup)"], "each": ["each(sold_n)@life(-7, 6)"], "delta": ["delta(-1, month)", "delta(-1, week)"]}
# a kind -> its shapes; {k} a key of `by`, {a} and {b} counts
SHAPES = {
    "running": ["running({a})", "running({a}, {k})", "running({a}) / nullif(running({b}), 0)"],
    "first": ["{a} - first({a})", "first({a}, {k})"],
    "previous": ["{a} - previous({a})", "previous({a}, 2)", "previous({a}, {k})", "previous({a}, 12)"],
    "next": ["next({a})", "next({a}, 2, {k})"],
    "rank": ["rank({a})", "rank(-{a}, {k})", "rank({a}, all)", "rank({a}, {k}, all_levels)", "rank(-{a}, all_levels)"],
    "payback": ["payback({a}, {b})", "payback({a}, 20)"],
    "average": ["average({a})", "average({a}@D7, {b}@D7)", "{a}@D7 - average({a}@D7, new_customers@D7)"],
    "complete": ["complete({a}@D30)", "lived({a}@D7, new_customers)"],
    "streak": ["streak({a} > {b})", "streak({a} >= previous({a}))", "streak({a} >= 2) - streak({a} < 2)"],
    "current_streak": ["current_streak({a} >= {b})", "current_streak({a} > 1)"],
    "zscore": ["zscore({a}, 3)", "zscore({a}, 4, mad)"],
    "anomaly": ["anomaly({a}, 3, 1.7)", "anomaly({a}, 4, 1.5, above)", "anomaly({a}, 3, 1.2, mad, below)"],
    "expected": ["expected({a}, 3)", "expected_high({a}, 3, 1.2) - {a}", "expected_low({a}, 4, 2, mad)"],
    "shrunk": ["shrunk(orders@refunded, orders)", "shrunk(orders@refunded, orders, {k})", "shrunk(orders@refunded, orders) - shrunk(orders@paid, orders)"],
    "survival": ["survival({a})", "survival_high({a}, new_customers, 0.9)", "projected({a})", "projected_low({a}, 0.8)"],
    "forecast": ["forecast({a}, 2, linear)", "forecast_high({a}, 2, smooth, 0.4)", "forecast({a}, 2, snaive)"],
    "backtest": ["backtest_mae({a}, 2, naive)", "backtest_mase({a}, 2, drift)"],
}
FLAGS = ("complete", "anomaly")                 # true or false: `having` asks for one of the two
# two keys of the calendar: one tells the other, two parts of one date tell a period together, two cut each other, a cohort beside a date
PAIRS = [["year", "month"], ["month", "year"], ["year", "quarter"], ["year", "week"], ["quarter", "month"], ["month", "week"], ["month", "day"], ["year", "day"], ["fiscal_year", "month"],
         ["fiscal_quarter", "year"], ["retail_quarter", "retail_month"], ["retail_month", "week"], ["year", "month_of_year"], ["month", "day_of_month"], ["week", "day_of_week"], ["month", "day_of_week"],
         ["cohort_month", "month"], ["cohort_month", "year"], ["cohort_week", "cohort_month"], ["cohort_month", "life_week"], ["cohort_month", "life_month"], ["year", "life_week"], ["month", "account_week"]]
ALONE = ["year", "month", "week", "quarter", "day", "fiscal_quarter", "retail_month", "cohort_month", "cohort_week", "life_week", "life_month", "account_week"]
CATEGORIES = ["country", "channel", "acq_channel", "status", "category", "plan_then", "loyal_band", "orders_d7"]


@st.composite
def operands(draw) -> str:
    """A count, three times in four in a context of its own."""
    kinds = draw(st.lists(st.sampled_from(sorted(CONTEXT)), min_size=1, max_size=2, unique=True)) if draw(st.integers(0, 3)) else []
    return "@".join([draw(st.sampled_from(COUNTS)), *(draw(st.sampled_from(CONTEXT[k])) for k in kinds)])


def _keys(draw, kind: str) -> list[str]:
    if kind == "survival":                      # along a step of life over the cohorts of a key
        by = [draw(st.sampled_from(["cohort_month", "cohort_week"])), draw(st.sampled_from(["life_week", "life_month"]))]
    elif kind in ("forecast", "backtest"):      # along a date
        by = [draw(st.sampled_from(["month", "week", "fiscal_quarter", "cohort_month"]))]
    elif kind in ("rank", "shrunk") and draw(st.booleans()):
        by = []
    else:
        by = list(draw(st.sampled_from(PAIRS))) if draw(st.booleans()) else [draw(st.sampled_from(ALONE))]
    more = draw(st.lists(st.sampled_from(CATEGORIES), min_size=0 if by else 1, max_size=1 if len(by) == 2 else 2, unique=True))
    return draw(st.permutations([*by, *more])) if draw(st.booleans()) else [*by, *more]


@st.composite
def calculated(draw):
    kind = draw(st.sampled_from(sorted(SHAPES)))
    by = _keys(draw, kind)
    shape = draw(st.sampled_from(SHAPES[kind]))
    a, b = draw(operands()), draw(operands())
    within = [d for d in by if d in CATEGORIES] or by       # mostly a key the calculation does not go along, which is refused
    req = {"measures": ["f1"], "by": by, "as_of": str(START + dt.timedelta(days=draw(st.integers(25, DAYS)))),
           "formulas": {"f1": shape.format(a=a, b=b, k=draw(st.sampled_from(within)))}}
    if draw(st.booleans()):
        req["measures"] = draw(st.permutations(["f1", a]))
    if draw(st.integers(0, 3)) == 0:
        req["measures"] = [draw(st.sampled_from([f"f1@{m}" for m in FILTERS])), *(m for m in req["measures"] if m != "f1")]
    f1 = next(m for m in req["measures"] if m.startswith("f1"))
    if kind in ("forecast", "backtest") or draw(st.integers(0, 2)):        # those two are fitted on it
        req["period"] = span(draw)
    if draw(st.integers(0, 5)) == 0:
        req["cohort"] = span(draw)
    if draw(st.integers(0, 3)) == 0:
        d = draw(st.sampled_from(["country", "acq_channel", "year", "month_of_year"]))
        req["filters"] = {d: {"country": ["DE", "FR", "US"], "acq_channel": ["paid"], "year": ["2026"], "month_of_year": [1, 2, 3, 4]}[d]}
    if draw(st.integers(0, 2)) == 0:
        req["fill"] = False
    if draw(st.integers(0, 2)) == 0:
        req["totals"] = draw(st.sampled_from([True, True, "shown"]))
    if len(by) > 1 and draw(st.integers(0, 3)) == 0:
        req["subtotals"] = draw(st.sampled_from([True, by[:1], "cube", [by[1:]]]))
    if draw(st.integers(0, 2)) == 0:
        m = draw(st.sampled_from(req["measures"]))
        req["having"] = {m: draw(st.sampled_from([True, False, {"empty": True}])) if m == f1 and kind in FLAGS and "lived" not in shape
                         else payback_condition(draw) if m == f1 and kind == "payback" else condition(draw, zero=False)}
    if draw(st.integers(0, 2)) == 0:
        req["sort"] = [[draw(st.sampled_from([*req["measures"], *by])), draw(st.sampled_from(["asc", "desc"]))]]
    if draw(st.integers(0, 2)) == 0:
        req["limit"] = draw(st.integers(1, 7))
    event(f"calculation: {kind}")
    return req


# a backtest and a forecast of a measure with a minus in its modifier: the reference did not see that the formula held one, and answered what is refused
@case({"measures": ["f1"], "by": ["month"], "as_of": "2026-01-27", "formulas": {"f1": "backtest_mase(carts@before(2026-03-15)@D7, 2, drift)"}, "period": "last day", "fill": False})
@case({"measures": ["f1", "orders@shift(-1, month)"], "by": ["week"], "as_of": "2026-04-12", "period": ["2026-02-02", "2026-04-12"], "formulas": {"f1": "forecast(orders@shift(-1, month), 2, linear)"}})
# a number for the target of a payback: not written in the reference
@case({"measures": ["sold_n", "f1"], "by": ["quarter", "category"], "as_of": "2026-05-10", "formulas": {"f1": "payback(carts, 20)"}, "totals": True, "sort": [["category", "desc"]]})
# a score of exactly 1.5 beside the threshold 1.5: the engine's window of doubles gave 1.5000000000000004 (168 after 167, 167, 167, 168)
@case({"measures": ["f1", "carts@each(sold_n)@life(-7, 6)@to_date(year)"], "by": ["country", "day", "category"], "as_of": "2026-05-04",
       "formulas": {"f1": "anomaly(carts@each(sold_n)@life(-7, 6)@to_date(year), 4, 1.5, above)"}, "filters": {"month_of_year": [1, 2, 3, 4]}, "totals": True, "subtotals": [["day", "category"]]})
@sharded(calculated)
def test_calculations_agree_with_reference(dirty, dirty_backend, data, req):  # noqa: F811
    event(compare(dirty, dirty_backend, data, req))
