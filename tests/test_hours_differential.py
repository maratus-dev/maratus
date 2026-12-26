"""The keys of the clock (`hour`, `minute`) against the reference evaluator: requests of the differential test read by an
hour or a minute. Most of what is drawn there has no meaning by an hour (a life, a window over dates, a forecast) and is
refused, by both; so half of the requests here are made of the measures and modifiers the rule covers (SEMANTICS section
5): rows by the instants of the events in the model's zone and in others, rows of dates on their midnight, shifts, shares,
trims, totals, running values, scores."""
from __future__ import annotations

import copy
import datetime as dt

from hypothesis import event
from hypothesis import strategies as st
from test_differential import (  # noqa: F401  (fixtures used by the tests below)
    DAYS,
    DIFF_MODEL,
    FILTERS,
    MARKED_MODEL,
    MARKED_REF,
    START,
    TRIMS,
    ZONES,
    case,
    compare,
    condition,
    data,
    dirty,
    dirty_backend,
    marked_data,
    means,
    requests,
    sharded,
)

COUNTS = ["events_n", "tz_events", "sold_n", "sold_n", "carts", "viewers", "tz_viewers", "tz_evening", "cart_value"]
FUNNELS = [n for n, m in DIFF_MODEL.measures.items() if m.funnel]
OTHERS = ["orders", "revenue", "buyers", "spend", "aov", "avg_order", "arppu", "tz_pace_each"]
MOVES = ["shift(-1, day)", "shift(1, day)", "shift(-1, week)", "shift(-1, month)", "shift(1, month)", "shift(-1, period)"]
SCOPES = ["total", "total(hour)", "total(country)", "ignore(country)", "ignore(period)", "share(paid)", "share(hour)", "share(country)"]
BESIDE = ["country", "channel", "status", "acq_channel", "category", "orders_d7", "tz_hour", "hour_of_day"]
OVER = ["running({a})", "running({a}, {k})", "{a} - previous({a})", "next({a}, 2)", "{a} / nullif(first({a}), 0)", "rank({a})", "rank(-{a}, {k})",
        "zscore({a}, 3)", "anomaly({a}, 4, 1.7, above)", "expected({a}, 3)", "average({a})", "complete({a})", "{a} / nullif({b}, 0)"]


@st.composite
def plain(draw, key: str) -> dict:
    """A request the rule covers: measures of the events and of dates, with modifiers that keep a meaning by an hour."""
    measures = []
    for _ in range(draw(st.integers(1, 3))):
        ref = draw(st.sampled_from([*COUNTS, *COUNTS, *OTHERS, draw(st.sampled_from(FUNNELS))]))
        for m in draw(st.lists(st.sampled_from([*FILTERS, *TRIMS, *MOVES, *MOVES, *SCOPES]), max_size=2, unique=True)):
            if means(f"{ref}@{m}"):
                ref += f"@{m}"
        measures.append(ref)
    first = draw(st.integers(0, DAYS - 10))
    days = draw(st.integers(0, 3 if key == "minute" else 12))
    if draw(st.integers(0, 2)) == 0:             # around the hour New York skips, the 8th of March
        first = (dt.date(2026, 3, 7) - START).days
    req = {"measures": list(dict.fromkeys(measures)), "by": [key], "as_of": str(START + dt.timedelta(days=first + draw(st.integers(0, 15)))),
           "period": [str(START + dt.timedelta(days=first)), str(START + dt.timedelta(days=first + days))]}
    if draw(st.integers(0, 2)) == 0:
        req["by"] = draw(st.permutations([key, draw(st.sampled_from(BESIDE))]))
    if draw(st.integers(0, 2)) == 0:
        req["timezone"] = draw(st.sampled_from(ZONES))
    if draw(st.integers(0, 5)) == 0:
        req["fill"] = False
    if draw(st.integers(0, 5)) == 0:
        req.pop("period")
    if draw(st.integers(0, 3)) == 0:
        req["totals"] = True
    if draw(st.integers(0, 2)) == 0:
        shape = draw(st.sampled_from(OVER))
        others = [k for k in req["by"] if k != key]
        shape = shape.replace("{k}", draw(st.sampled_from(others))) if others else shape.replace(", {k}", "")
        a, b = draw(st.sampled_from(["events_n", "orders", "tz_events", "carts"])), draw(st.sampled_from(["events_n", "viewers"]))
        req["formulas"] = {"f1": shape.format(a=a, b=b)}
        req["measures"].append("f1")
    if draw(st.integers(0, 4)) == 0:
        req["having"] = {req["measures"][0]: condition(draw)}
    if draw(st.integers(0, 4)) == 0:
        req["sort"] = [draw(st.sampled_from([*req["measures"], *req["by"]])), draw(st.sampled_from(["asc", "desc"]))]
    if draw(st.integers(0, 4)) == 0:
        req["limit"] = draw(st.integers(1, 6))
    return req


@st.composite
def clock_requests(draw):
    key = draw(st.sampled_from(["hour", "hour", "minute"]))
    if draw(st.integers(0, 3)):
        return draw(plain(key))
    req = copy.deepcopy(draw(requests()))        # any request of the differential test, its first key an hour or a minute
    old = req["by"][:1]
    req["by"] = [key, *(k for k in req["by"][1:] if k != key)]
    if req.get("sort") in ([*old, "asc"], [*old, "desc"], *old):
        req.pop("sort")
    if "subtotals" in req and len(req["by"]) < 2:
        req.pop("subtotals")
    return req


@case({"measures": ["tz_events", "orders", "carts"], "by": ["hour"], "period": ["2026-03-07", "2026-03-09"], "as_of": "2026-05-01"})
@case({"measures": ["tz_events", "tz_events@shift(-1, day)"], "by": ["hour"], "period": ["2026-03-08", "2026-03-08"], "as_of": "2026-05-01"})
@case({"measures": ["tz_events", "events_n"], "by": ["hour", "country"], "period": ["2026-03-28", "2026-03-30"], "as_of": "2026-03-29", "timezone": "Europe/Berlin"})
@case({"measures": ["events_n", "events_n@shift(-1, month)", "carts@share(paid)"], "by": ["minute"], "period": ["2026-03-31", "2026-03-31"], "as_of": "2026-05-01"})
@case({"measures": ["events_n", "f1", "f2"], "by": ["country", "hour"], "period": ["2026-02-01", "2026-02-03"], "as_of": "2026-05-01", "totals": True,
       "formulas": {"f1": "running(events_n)", "f2": "zscore(events_n, 6)"}})
# sales whose till wrote no time are at 00:00 of the day of the books, those rung up the next day on theirs (SEMANTICS section 5)
@case({"measures": ["sold_n", "carts"], "by": ["day", "hour"], "period": ["2026-02-01", "2026-02-07"], "as_of": "2026-05-01", "totals": True})
@case({"measures": ["sold_n@paid", "sold_n@shift(-1, day)"], "by": ["minute"], "as_of": "2026-05-01", "fill": False})
@case({"measures": ["sold_n", "events_n"], "by": ["hour_of_day", "country"], "as_of": "2026-05-01"})
# a nested measure of instants that is empty in its inner answer (no way to a currency) leaves 8 March its 24 hours
@case({"measures": ["orders", "tz_pace_each@eur"], "by": ["hour"], "period": ["2026-03-07", "2026-03-09"], "as_of": "2026-05-01"})
@case({"measures": ["orders", "tz_pace_each"], "by": ["hour"], "period": ["2026-03-07", "2026-03-09"], "as_of": "2026-05-01"})
# a ticket already open on the day its customer signs up arrives in the cohort that day (SEMANTICS section 10): the engine
# cut its hour from the time it was opened, months before the day `day` puts it on (a drawn case, 22 Dec 2026)
@case({"measures": ["tickets_opened"], "by": ["hour"], "as_of": "2026-05-30", "period": ["2026-01-20", "2026-04-10"], "cohort": ["2026-03-30", "2026-05-09"],
       "anchor": "signup"})
@sharded(clock_requests)
def test_keys_of_the_clock_against_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    event(f"{'minute' if 'minute' in req['by'] else 'hour'}: {compare(dirty, dirty_backend, data, req)}")


@case({"measures": ["events_n", "orders", "events_n@shift(-1, day)"], "by": ["hour"], "period": ["2026-04-10", "2026-04-12"], "as_of": "2026-05-01"})
# a measure of instants that is empty everywhere (visits_tz has no link to a currency) counts no rows, and the clock of the
# others is turned by nobody: 2 x 1440 minutes. The reference took out the hour New York skips, 2821 rows (a drawn case, 22 Dec 2026)
@case({"measures": ["orders@two_paid@completed", "tz_evening@eur", "avg_order", "f1"], "by": ["minute"], "as_of": "2026-03-21", "period": ["2026-03-07", "2026-03-08"],
       "timezone": "America/New_York", "formulas": {"f1": "next(events_n, 2)"}})
@case({"measures": ["arppu", "carts@spender_big@lapsed", "events_n@days_capped", "f1"], "by": ["acq_channel", "hour"], "as_of": "2026-03-09",
       "period": ["2026-03-07", "2026-03-11"], "timezone": "Pacific/Auckland", "formulas": {"f1": "complete(events_n)"}})
# whole periods of `parallel` by a key of the clock are refused, kept or not: the engine answered for a measure of another anchor (the big run, 23 Dec 2026)
@case({"measures": ["guarded_median", "mrr_de@by(cohort_month, acq_channel)@anchor(signup)@parallel(-1, fiscal_quarter)"], "by": ["minute"], "as_of": "2026-02-02"})
@sharded(clock_requests)
def test_keys_of_the_clock_of_facts_with_a_watermark(dirty, dirty_backend, data, req):  # noqa: F811
    compare(dirty, dirty_backend, marked_data(dirty), req, models=(MARKED_MODEL, MARKED_REF))
