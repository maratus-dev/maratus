"""The points of a chart (`chart`) against the reference evaluator, which keeps them by the rule of SEMANTICS section 5 over its own
answer. The measures are counts: the smallest of two sums that differ in their last bit only would be another row in each."""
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
    data,
    dirty,
    dirty_backend,
    means,
    sharded,
)

COUNTS = ["orders", "buyers", "events_n", "tz_events", "carts", "viewers", "new_customers"]
MOVES = ["shift(-1, day)", "shift(1, day)", "shift(-1, week)"]
OVER = ["running({a})", "{a} - previous({a})", "rank({a})", "orders > carts", "{a} / nullif(viewers, 0)", "previous({a}, 2)"]


@st.composite
def chart_requests(draw) -> dict:
    """Counts along a key of a date or of the clock, as lines of other keys, on a plot narrow enough to leave rows out."""
    key = draw(st.sampled_from(["day", "day", "hour", "hour", "minute", "week"]))
    measures = []
    for _ in range(draw(st.integers(1, 3))):
        ref = draw(st.sampled_from(COUNTS))
        m = draw(st.sampled_from([None, *FILTERS, *MOVES]))
        measures.append(f"{ref}@{m}" if m and means(f"{ref}@{m}") else ref)
    first = draw(st.integers(0, DAYS - 20))
    days = draw(st.integers(1, 1)) if key == "minute" else draw(st.integers(2, 6)) if key == "hour" else draw(st.integers(20, DAYS))
    req = {"measures": list(dict.fromkeys(measures)), "by": [key], "as_of": str(START + dt.timedelta(days=DAYS)),
           "period": [str(START + dt.timedelta(days=first)), str(START + dt.timedelta(days=min(first + days, DAYS)))],
           "chart": {"width": draw(st.integers(1, 9 if key in ("day", "week") else 25))}}
    if draw(st.booleans()) and key != "minute":
        others = draw(st.lists(st.sampled_from(["country", "acq_channel", "status"]), min_size=1, max_size=2, unique=True))
        req["by"] = draw(st.permutations([key, *others]))
        if draw(st.integers(0, 2)) == 0:
            req["subtotals"] = draw(st.sampled_from([True, req["by"][:1]]))
    if draw(st.integers(0, 2)) == 0:
        req["fill"] = False
    if draw(st.integers(0, 3)) == 0:
        req.pop("period")
        req["fill"] = False
    if draw(st.integers(0, 2)) == 0:
        req["totals"] = True
    if draw(st.integers(0, 2)) == 0:
        req["formulas"] = {"f1": draw(st.sampled_from(OVER)).format(a=draw(st.sampled_from(COUNTS)))}
        req["measures"].append("f1")
    if draw(st.integers(0, 3)) == 0:
        req["having"] = {req["measures"][0]: draw(st.sampled_from([{"gt": 0.5}, {"lt": 2.5}, {"empty": False}]))}
    if draw(st.integers(0, 3)) == 0:
        req["sort"] = [draw(st.sampled_from([*req["measures"], *req["by"]])), draw(st.sampled_from(["asc", "desc"]))]
    if draw(st.integers(0, 15)) == 0:            # refused, by both
        req |= draw(st.sampled_from([{"limit": 5}, {"by": ["country"], "sort": None, "subtotals": False}, {"by": ["day", "month"], "sort": None, "subtotals": False}]))
        req = {k: v for k, v in req.items() if v is not None}
    return req


@case({"measures": ["orders", "carts"], "by": ["day"], "period": ["2026-01-01", "2026-04-10"], "as_of": "2026-05-01", "chart": {"width": 7}, "totals": True})
@case({"measures": ["tz_events", "events_n@shift(-1, day)"], "by": ["hour", "country"], "period": ["2026-03-07", "2026-03-10"], "as_of": "2026-05-01", "chart": {"width": 5},
       "subtotals": ["hour"], "fill": False})
@case({"measures": ["f1"], "by": ["day"], "period": ["2026-01-01", "2026-04-30"], "as_of": "2026-04-20", "chart": {"width": 6}, "formulas": {"f1": "orders > carts"}})
@case({"measures": ["orders"], "by": ["day", "country"], "as_of": "2026-05-01", "chart": {"width": 4}, "fill": False, "sort": ["orders", "desc"]})
@sharded(chart_requests)
def test_points_against_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    event(f"{next((k for k in req['by'] if k in ('day', 'hour', 'minute', 'week')), 'none')}: {compare(dirty, dirty_backend, data, req)}")
