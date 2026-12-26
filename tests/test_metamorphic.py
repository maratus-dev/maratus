"""Properties every answer keeps, checked without a reference, on requests the differential test's generator draws,
on every database (src/maratus/properties.py; SQLancer's way, Rigger and Su 2020: the engine against itself).

Each drawn request (with a filter, a period, a sort and a limit, totals added now and then, so that every property has
something to check) is asked as it is and as the requests made from it: without `by`, with a filter's negation and its
empty values, with a filter that keeps every row, with `period` cut in two, without `limit`, each measure alone. Which property holds for which measure is
decided in properties.py and said there (no trims, windows, distinct counts or quantiles where rows are added up).

    DIFFTEST=quick pytest tests/test_metamorphic.py      # 10 requests a test while iterating; 50 in the full profile
    METAMORPHIC_EXAMPLES=500 pytest tests/test_metamorphic.py
    DIFFTEST=nightly pytest -n auto -m "not database"   # 667 requests a test, shrinking on DuckDB
"""
from __future__ import annotations

import datetime as dt
import os
import warnings
from functools import partial

import pytest
from backends import TooManyStages
from drawn_parts import parts, run_part
from hypothesis import event
from hypothesis import strategies as st
from test_differential import (  # noqa: F401 — fixtures
    BRIDGED,
    DAYS,
    DIFF_MODEL,
    FILTERS,
    NESTED_WINDOWS,
    START,
    VALUES,
    allowed,
    dirty,
    dirty_backend,
    requests,
    span,
)

from maratus import Engine, ModelError, QueryError
from maratus.invariants import invariants
from maratus.request import parse, values_only

PROFILES = {"quick": 10, "full": 50, "nightly": 667}       # each request is asked some 10 to 30 times: fewer than the differential test's
EXAMPLES = int(os.environ.get("METAMORPHIC_EXAMPLES", PROFILES[os.environ.get("DIFFTEST", "full")]))


@st.composite
def metamorphic_requests(draw):
    """A request of the differential test, with what the properties read added when it has none."""
    req = draw(requests())
    if draw(st.integers(0, 3)) == 0:         # a measure that adds up, by a calendar key: a month is its days (coarse = fine)
        req["measures"] = list(dict.fromkeys([*req["measures"], draw(plain_measures())]))
        if not any(k in CALENDAR or k.removeprefix("cohort_") in CALENDAR for k in req["by"]):
            req["by"] = [draw(st.sampled_from([*CALENDAR, "cohort_month", "cohort_week"])), *req["by"][:1]]
    if "formulas" not in req and draw(st.integers(0, 3)) == 0:      # a measure shifted by the unit of the calendar key of `by` (shift = the period before)
        unit = draw(st.sampled_from(["month", "week", "quarter", "day", "fiscal_quarter", "retail_week", "year"]))
        req["by"] = [unit, *(d for d in req["by"][:1] if d in VALUES and d not in BRIDGED)]
        n = draw(st.sampled_from([-1, -1, -2, 1]))
        req["measures"] = list(dict.fromkeys([*req["measures"], f"{draw(plain_measures())}@shift({n}, {unit})"]))
        req.pop("cohort", None)
        req["as_of"] = str(START + dt.timedelta(days=draw(st.integers(45, DAYS))))      # whole periods before it, to compare
        if draw(st.booleans()):
            a, b = sorted(draw(st.lists(st.integers(0, DAYS), min_size=2, max_size=2)))
            req["period"] = [str(START + dt.timedelta(days=a)), str(START + dt.timedelta(days=b + 40))]
    if "formulas" not in req and draw(st.integers(0, 4)) == 0:      # a nested measure over a window, its period lifted (@ignore(period) = no period)
        req["measures"] = list(dict.fromkeys([*req["measures"], f"{draw(st.sampled_from(NESTED_WINDOWS))}@ignore(period)"]))
        req.setdefault("period", span(draw))
        event("@ignore(period) on a nested measure over a window")
    if not req.get("filters") and draw(st.booleans()):
        d = draw(st.sampled_from(sorted(VALUES)))
        req["filters"] = {d: allowed(draw, d)}
    if "period" not in req and draw(st.booleans()):
        req["period"] = span(draw)
    if req["by"] and draw(st.integers(0, 2)) == 0:
        col = draw(st.sampled_from([*req["by"], *req["measures"]]))
        req["sort"] = draw(st.sampled_from([col, [col, "asc"], [col, "desc"]]))
        req["limit"] = draw(st.integers(1, 6))
    if req["by"] and draw(st.booleans()):
        req["totals"] = True
    return req


CALENDAR = ["month", "week", "quarter", "year", "fiscal_quarter", "retail_week", "retail_month"]
ADDING = ["revenue", "orders", "tips", "refunds", "new_customers", "signed_up", "spend", "carts", "subscription_days", "earned",
          "new_subscriptions", "ended_subscriptions", "ticket_days", "tickets_opened", "max_order", "min_spend", "events_n", "tz_events"]


@st.composite
def plain_measures(draw):
    """A sum, a count, a minimum or a maximum with no modifier or a filter: one whose values over parts give the whole's."""
    return draw(st.sampled_from(ADDING)) + "".join(f"@{m}" for m in draw(st.lists(st.sampled_from(FILTERS), max_size=1)))


# requests found failing once (each is checked by every shard's run on the shard it falls to)
CASES: list[dict] = [
    # `totals: shown` counts the rows `limit` kept: another total than that of the request without it, by its meaning
    {"measures": ["revenue", "buyers"], "by": ["country"], "as_of": "2026-04-20", "totals": "shown", "sort": "revenue", "limit": 2},
    # ... and with `having`: orders have no link to visit_steps, so they are empty in the total of the rows shown; without `having` it is the totals row, 0
    {"measures": ["orders", "new_customers"], "by": ["quarter", "visit_steps"], "as_of": "2026-05-18", "period": "last 7 days",
     "cohort": ["2026-01-02", "2026-01-25"], "totals": "shown", "having": {"subscription_days": {"between": [0.5, 20.5]}}},
    # subscribers without an order in the window are groups with a period as without (they were 0 with one, 22 Dec 2026)
    {"measures": ["idle_subscribers@ignore(period)", "recent_part_each@ignore(period)"], "by": ["month"], "as_of": "2026-04-20",
     "period": ["2026-02-10", "2026-04-15"]},
    # a comparison under a trim reads one threshold over both sides (TRIM_POOLED), its two columns each their own
    {"measures": ["min_trimmed@vip@to_date(retail_month)@total(acq_campaigns__channel)"], "by": ["month", "account_week"], "as_of": "2026-04-01"},
    # earned by a dimension from a measure next to a median: Oracle crossed the 100 000 numbers of __n with every row of
    # the state before the cut on the day (48 s; dialect_oracle_plans._days_lateral)
    {"measures": ["earned", "median_customer@D7@before(2026-02-15)@acq_paid"], "by": ["period_orders"], "as_of": "2026-05-01",
     "period": ["2026-01-17", "2026-04-07"], "sort": "median_customer@D7@before(2026-02-15)@acq_paid", "limit": 6},
    # a measure counted by the event's date has no link to a stage key (NO_LINK): no rows by it, its value only in the totals
    {"measures": ["revenue_by_day"], "by": ["stage_month"], "as_of": "2026-01-11", "cohort": "last 7 days", "anchor": "signup",
     "filters": {"acq_agencies__agency": ["Northwind"]}, "totals": True, "fill": False, "guards": False},
    # a count after as_of without rows was 0 next to a measure with rows there, empty alone (in a row `fill` added)
    {"measures": ["any_buy.bought", "any_buy.carted", "aov@paid@paid@share(paid)"], "by": ["acq_up", "month"], "as_of": "2026-01-11",
     "period": ["2026-01-01", "2026-02-01"], "cohort": "last 7 days", "anchor": "signup", "totals": True, "subtotals": True},
    # `having` on next(): the rows ticket_midnights makes change the next row, so a measure alone kept other rows
    {"measures": ["spent_on_orders@capped", "ticket_midnights", "f1@vip"], "by": ["month", "paid_orders_d7"], "as_of": "2026-05-20", "fill": False,
     "formulas": {"f1": "next(new_customers@not_vip)"}, "having": {"f1@vip": {"empty": False}}, "sort": "month", "limit": 1},
    # @total(category) with no category in the request makes rows (the engine's rule), so the windowed measure's own rows
    # are not the answer's when it is asked with it
    {"measures": ["buyers@aov_band@by(month, channel)@DAY2+", "spent_each@anchor(signup)@orders_capped@last(2, retail_week)", "median_order@total(category)@D30"],
     "by": ["orders_not_vip", "fiscal_year", "acq_up"], "as_of": "2026-01-11", "having": {"any_buy.bought": {"between": [0.2505, 0.2505]}}, "subtotals": True,
     "sort": "orders_not_vip", "limit": 1},
    # alone, @total(lifecycle_week) makes no rows, so its rows are those without it: refused by lifecycle_week (a note)
    {"measures": ["subscription_age@anchor(signup)@total(lifecycle_week)@no_top50", "spent_each@total(acq_campaigns__channel)@completed@ignore(channel, amount)"],
     "by": ["retail_month", "lifecycle_week"], "as_of": "2026-04-25", "filters": {"and": [{"tier_then": {"in": ["entry"]}, "aov_each": {"between": [300, 300]}}]}, "fill": False},
    # a forecast extended `period` for every measure, so campaigns_used counted March after the 21st next to it, not alone
    {"measures": ["big_orders@before(2026-02-15)@share(days_capped)", "campaigns_used@share(after(2026-03-01))", "f1@toys"], "by": ["fiscal_quarter", "spent_bins"],
     "as_of": "2026-02-16", "cohort": "last 7 days", "anchor": "signup", "totals": True, "period": ["2026-01-01", "2026-03-21"],
     "formulas": {"f1": "forecast(orders@aov_band, 3, moving, 2)"}, "having": {"big_orders@before(2026-02-15)@share(days_capped)": {"not": [0]}},
     "sort": "big_orders@before(2026-02-15)@share(days_capped)", "limit": 1},
    # a rank among the rows of every level was ranked after `limit` had cut the rows (and `sort` by it read the value it
    # ranks by): the rows of the request with a limit were not the first ones of the request without it
    {"measures": ["orders", "f1"], "by": ["country", "month"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(orders, country, all_levels)"},
     "sort": ["month", "desc"], "limit": 5},
    {"measures": ["orders", "f1"], "by": ["country"], "as_of": "2026-04-01", "totals": True, "formulas": {"f1": "rank(-orders, all_levels)"},
     "sort": ["f1", "asc"], "limit": 2},
    # a state read on days with `cohort`: the days of a piece before the anchor counted when the piece ended after it, so
    # the days by day (4) did not add up to the totals row (17), nor the halves of the period to the whole
    {"measures": ["ticket_days", "subscription_days", "earned"], "by": ["day"], "as_of": "2026-05-01", "cohort": ["2026-04-01", "2026-04-07"],
     "period": ["2026-03-25", "2026-04-03"], "totals": True},
    {"measures": ["ticket_days", "subscription_days"], "by": ["week", "cohort_month"], "as_of": "2026-05-01", "period": ["2026-02-25", "2026-04-03"],
     "totals": True, "subtotals": True},
    # `limit` under total rows: DuckDB copied a CTE read twice into its readers under the LIMIT, and pg_duckdb could not
    # copy its scan of a PostgreSQL table ("pgduckdb_postgres_scan does not exist"; dialect_postgres._limit_outside)
    {"measures": ["arppu@last(1, fiscal_quarter)", "f1@median_low"], "by": ["month", "spent_bins"], "as_of": "2026-01-21", "period": ["2026-03-21", "2026-04-15"],
     "formulas": {"f1": "forecast(buyers@not_vip, 3, moving, 2)"}, "filters": {"wallet_then": {"in": ["high"]}}, "sort": ["arppu@last(1, fiscal_quarter)", "asc"],
     "limit": 5, "totals": True},
    # a filter that keeps every row, on a dimension the measure does not reach: empty under any filter on it (NO_LINK),
    # not a difference
    {"measures": ["daily_revenue@total@shift(1, retail_year)@D30"], "by": ["cohort_month"], "as_of": "2026-03-10", "filters": {"price_then": [10, 41.5]},
     "totals": True},
    # "a share added = the part over the whole" asked for the share of a flag (f1 compares): the database failed on a boolean
    # divided by a boolean; refused now, with the reason (the property says "not checked, refused")
    {"measures": ["cohort_best_week@by(cohort_month, acq_channel)@share(category)", "f1@gift_or_paid"], "by": [], "as_of": "2026-01-26",
     "period": ["2026-03-02", "2026-03-08"], "filters": {"spent_bins": [100.0005]},
     "formulas": {"f1": "round(any_buy.bought, 9) > round(orders_each@aov_band@repeat_d7@share(b2b_or_low), 9)"}},
]


def test_a_count_after_as_of_without_rows_is_empty_whatever_else_is_asked(check):
    """Found by "alone = together" (8 Dec 2026): after as_of a count with no rows was empty in a row `fill` added and 0 in
    a row another measure's rows made (orders, dated after as_of, were counted then), so new_customers on 7 May depended
    on whether orders were asked. Nothing is known there yet: empty in both, 0 up to as_of. Since 16 Dec 2026 no row
    after as_of is read (the hand-written query reads the tables as they stood on as_of, conftest.known): every measure
    is empty in the days `fill` adds after it."""
    query = {"measures": ["orders", "new_customers", "tips"], "by": ["day"], "period": ["2026-05-05", "2026-05-12"], "as_of": "2026-05-06"}
    check(query, """
        WITH days AS (SELECT CAST(d AS DATE) AS day FROM range(DATE '2026-05-05', DATE '2026-05-13', INTERVAL 1 DAY) t(d)),
             o AS (SELECT order_date AS day, count(*) AS n, sum(tip) AS tips, count(*) > 0 AS has FROM orders GROUP BY 1),
             c AS (SELECT first_order_date AS day, count(*) AS n FROM customers GROUP BY 1)
        SELECT days.day,
               CASE WHEN o.has IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(o.n, 0) END,
               CASE WHEN c.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(c.n, 0) END,
               CASE WHEN o.has IS NULL AND days.day > DATE '2026-05-06' THEN NULL WHEN o.has IS NULL THEN 0 ELSE o.tips END
        FROM days LEFT JOIN o USING (day) LEFT JOIN c USING (day) ORDER BY 1""", notes=1)


def test_a_count_after_as_of_without_rows_is_empty_without_a_period_too(check):
    """The decision of 11 Dec 2026, one rule with or without `period` (DAX: BLANK): without one, a day after
    as_of that orders made showed 0 new customers and 0 refunded orders (empty with a `period` reaching past as_of).
    Empty now; up to as_of a count without rows stays 0. Since 16 Dec 2026 no row after as_of is read, so without
    `period` the answer has no day after it at all (the hand-written query reads the tables as they stood on as_of)."""
    hand = """
        WITH o AS (SELECT order_date AS day, count(*) AS n, sum(tip) AS tips FROM orders GROUP BY 1),
             r AS (SELECT order_date AS day, count(*) AS n FROM orders WHERE status = 'refunded' GROUP BY 1),
             c AS (SELECT first_order_date AS day, count(*) AS n FROM customers WHERE first_order_date IS NOT NULL GROUP BY 1),
             days AS (SELECT day FROM o UNION SELECT day FROM c)
        SELECT days.day,
               CASE WHEN o.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(o.n, 0) END,
               CASE WHEN c.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(c.n, 0) END,
               CASE WHEN o.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL WHEN o.n IS NULL THEN 0 ELSE o.tips END,
               CASE WHEN r.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(r.n, 0) END
        FROM days LEFT JOIN o USING (day) LEFT JOIN c USING (day) LEFT JOIN r USING (day) ORDER BY 1"""
    check({"measures": ["orders", "new_customers", "tips", "orders@refunded"], "by": ["day"], "as_of": "2026-05-06"}, hand)
    check({"measures": ["orders", "new_customers", "tips", "orders@refunded"], "by": ["day"], "as_of": "2026-05-06", "fill": False}, hand)


def test_a_value_of_ignore_period_after_as_of_without_rows_is_empty_whatever_else_is_asked(check):
    """The same for a measure that only gives values to the rows (@ignore(period), by every key of the answer): refunded
    orders on 8 and 9 May (after as_of, orders but no refunds) were 0 next to orders and empty alone (rows `fill` added).
    Found by the differential test once the reference said so (8 Dec 2026). Since 16 Dec 2026 no order after as_of is
    read: both are empty in the days after it."""
    query = {"measures": ["orders@ignore(period)@refunded", "orders"], "by": ["day"], "period": ["2026-05-05", "2026-05-12"], "as_of": "2026-05-06"}
    check(query, """
        WITH days AS (SELECT CAST(d AS DATE) AS day FROM range(DATE '2026-05-05', DATE '2026-05-13', INTERVAL 1 DAY) t(d)),
             o AS (SELECT order_date AS day, count(*) AS n FROM orders GROUP BY 1),
             r AS (SELECT order_date AS day, count(*) AS n FROM orders WHERE status = 'refunded' GROUP BY 1)
        SELECT days.day,
               CASE WHEN r.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(r.n, 0) END,
               CASE WHEN o.n IS NULL AND days.day > DATE '2026-05-06' THEN NULL ELSE coalesce(o.n, 0) END
        FROM days LEFT JOIN o USING (day) LEFT JOIN r USING (day) ORDER BY 1""", notes=1)


def holds(loaded, req: dict) -> None:
    """The properties of the request hold on the database of `loaded` (the dirty_backend fixture)."""
    b, tables = loaded
    engine = Engine(DIFF_MODEL, tables=tables, dialect=b.name)
    try:
        engine.compile(req)
    except (QueryError, ModelError):
        return                          # refused: nothing to compare (the differential test checks the refusal)
    report = invariants(DIFF_MODEL, lambda q: engine.compile(values_only(parse(DIFF_MODEL, q))), partial(_rows, b), engine.dialect.finish, req)
    refused = [o for o in report.outcomes if o.problems and all(STAGES in p for p in o.problems)]
    if refused:                         # Trino's limit of 150 stages (its server's setting), said in the warnings of the run
        assert b.name == "trino", f"\n{req}\n{report}"
        warnings.warn(f"trino refused {len(refused)} of {len(report.outcomes)} properties of {req}: too many stages", stacklevel=1)
    assert all(o.ok for o in report.outcomes if o not in refused), f"\n{req}\n{report}"


STAGES = "QUERY_HAS_TOO_MANY_STAGES"


def _rows(b, sql: str) -> list[tuple]:
    """The rows of a statement; Trino's refusal for its number of stages named so in the problem it makes."""
    try:
        return b.query(sql)
    except TooManyStages as e:
        raise TooManyStages(f"{STAGES}: {e}") from e


@pytest.mark.parametrize("shard", range(parts(EXAMPLES, len(CASES))))
def test_every_answer_keeps_its_properties(dirty_backend, shard):  # noqa: F811 — the fixture imported above
    def run(loaded, req):
        holds(loaded, req)
    run_part(run, "test_every_answer_keeps_its_properties", metamorphic_requests(), CASES, EXAMPLES, shard, parts(EXAMPLES, len(CASES)), dirty_backend)
