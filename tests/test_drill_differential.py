"""Drawn requests for the rows behind a cell: over measures, modifiers, keys, total rows and a period past as_of, the
measure's aggregate over the rows equals the cell (SEMANTICS section 12).

    DIFFTEST=quick pytest tests/test_drill_differential.py    # 40 requests while iterating
"""
from __future__ import annotations

import datetime as dt
import os
import statistics

import duckdb
import pytest
from conftest import DATA, MODEL
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from test_differential import DIRT

from maratus import Engine, QueryError, load

PROFILES = {"quick": 40, "full": 150, "nightly": 1000}
EXAMPLES = int(os.environ.get("DIFFTEST_EXAMPLES", PROFILES[os.environ.get("DIFFTEST", "full")]))

STATES = ["subscribers_at_start", "subscribed", "avg_subscriptions", "subscription_days", "earned", "subscription_age", "open_tickets", "ticket_days", "open_tickets_before", "tickets_opened", "tickets_closed", "new_subscriptions", "ended_subscriptions", "mrr", "balance", "priced_products", "avg_price", "price_starts", "price_cuts"]
FACTS = ["revenue", "orders", "checkouts", "checkout_value", "tips", "refunds", "refunded_amount", "new_customers", "signed_up", "spend", "carts", "mrr", "subscription_days", "earned", "open_tickets", "ticket_days", "open_tickets_before", "tickets_opened", "tickets_closed", "balance", "avg_subscriptions", "priced_products", "price_starts", "cart_value", "buyers", "campaigns_used", "subscribers", "subscribers_at_start", "subscribed"]
FUNNELS = ["purchase.viewed", "purchase.bought", "checkout.bought", "session_purchase.bought", "product_purchase.bought", "new_checkout.bought", "free_shipping.bought"]
NESTED = ["campaigns_per_customer", "median_customer", "weakest_country", "median_aov", "avg_aov", "daily_revenue", "country_day_revenue"]
OTHER = ["median_order", "avg_price", "subscription_age", "order_spread"]
MODS = ["", "", "@paid", "@de", "@shift(-1, month)", "@last(7, day)", "@last(2, month)", "@to_date(month)", "@D30", "@D30",
        "@no_whales", "@capped", "@total(country)", "@ignore(country)", "@completed"]
KEYS = ["country", "acq_channel", "acq_agency", "channel", "agency", "segment", "status", "plan", "category", "product_name", "plan_then", "currency", "customer_aov", "lifecycle_month", "cohort_month", "week", "month", "quarter", "day", "life_week"]
# the rows of a nested measure per the entity are grouped by the entity before the outer aggregate
GROUPED = {"campaigns_per_customer": "dist", "median_customer": "sum"}


@pytest.fixture(scope="module")
def engines():
    model = load(MODEL)
    out = []
    for dirty in (False, True):
        con = duckdb.connect()
        con.execute(DATA)
        if dirty:
            con.execute(DIRT)
        out.append(Engine(model, con=con))
    return out


@st.composite
def drill_requests(draw):
    """A request with one measure (a state half the time), a modifier, keys, sometimes totals, and a period that may
    start after as_of; the engine is the clean or the dirty one."""
    base = draw(st.sampled_from(STATES if draw(st.booleans()) else [*FACTS, *FUNNELS, *NESTED, *OTHER]))
    mod = draw(st.sampled_from(MODS))
    by = draw(st.lists(st.sampled_from(KEYS), max_size=draw(st.integers(0, 2)), unique=True))
    as_of = dt.date(2026, 1, 1) + dt.timedelta(days=draw(st.integers(20, 150)))
    req: dict = {"measures": [f"{base}{mod}"], "by": by, "as_of": as_of.isoformat()}
    if draw(st.booleans()):
        first = dt.date(2026, 1, 1) + dt.timedelta(days=draw(st.integers(-5, 100)))
        req["period"] = [first.isoformat(), (first + dt.timedelta(days=draw(st.integers(0, 90)))).isoformat()]
    if draw(st.integers(0, 2)) == 0:
        dim = draw(st.sampled_from(["country", "acq_channel", "channel", "status"]))
        req["filters"] = {dim: {"country": ["DE", "FR"], "status": ["completed"]}.get(dim, ["paid"])}
    if by and draw(st.integers(0, 4)) == 0:
        req["totals"] = True
    return req, draw(st.booleans())


def _agg(kind: str, values: list):
    kept = [float(v) if not isinstance(v, (str, dt.date, type(None))) else v for v in values]
    if kind == "dist":
        return len({v for v in kept if v is not None})
    kept = [v for v in kept if v is not None]
    if kind == "sum":
        return sum(kept) if kept else None
    if not kept:
        return None
    if kind == "sd":
        return statistics.stdev(kept) if len(kept) > 1 else None
    return {"avg": lambda x: sum(x) / len(x), "median": statistics.median, "min": min}[kind](kept)


def _kind(model, base: str) -> str:
    """The aggregate that turns the rows into the cell; of a nested measure the outer one (`GROUPED` has the inner)."""
    if base in NESTED:
        return {"median_customer": "median", "weakest_country": "min", "median_aov": "median", "avg_aov": "avg",
                "daily_revenue": "avg", "country_day_revenue": "avg", "campaigns_per_customer": "avg"}[base]
    if base in FUNNELS:
        return "sum"
    x = model.measures[base]
    if x.nested:
        return {"median": "median", "avg": "avg", "min": "min", "sum": "sum", "max": "min"}.get(str(x.agg), str(x.agg))
    if x.agg == "count_distinct":
        return "dist"
    if x.agg == "avg":
        return "avg"
    if x.agg == "median":
        return "median"
    if x.agg == "stddev":
        return "sd"
    if x.agg == "min":
        return "min"
    return "sum"


def _near(got, want) -> bool:
    if got is None or want is None:
        return (got or 0) == (want or 0)
    return abs(float(got) - float(want)) <= 1e-6 * max(1.0, abs(float(want)))


@settings(max_examples=EXAMPLES, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(case=drill_requests())
def test_the_rows_behind_a_cell_add_up_to_it(engines, case):
    """A drawn request's cell: the measure's aggregate over the rows behind it (`engine.rows`) is the cell's value. A
    refusal of a shape not built yet is checked by name; a fact with no link to a dimension is refused with that reason
    when the cell is empty; a plain case is never refused."""
    req, dirty = case
    engine = engines[dirty]
    try:
        result = engine.run(req)
    except QueryError:
        return                      # the request itself is refused, as the answer says
    if not result.rows:
        return                      # an empty answer has no cell
    name = req["measures"][0]
    base = name.split("@")[0]
    model = engine.model
    kind = _kind(model, base)
    rows = result.dicts()
    for row in [rows[0], *([rows[1]] if len(rows) > 1 else []), *([rows[-1]] if len(rows) > 1 else [])]:
        want = row.get(name)
        try:
            behind = engine.rows(req, row, limit=10_000)
        except QueryError as e:
            said = str(e)
            if "has no rows behind the cell" in said:
                assert want in (None, 0), f"cell {row}: refused as empty, but the cell is {want}: {said}"
                continue
            assert any(s in said for s in ("is a window over dates of a state", "is a nested measure with a window over dates")), \
                f"a plain case refused: {said}\nrequest {req}\ncell {row}"
            continue
        if len(behind.rows) >= 10_000:
            continue
        values = [r[-1] for r in behind.rows]
        if base in GROUPED:
            groups: dict = {}
            for r in behind.rows:
                groups.setdefault(r[0], []).append(r[-1])
            got = _agg(kind, [_agg(GROUPED[base], v) for v in groups.values()])
        elif base == "weakest_country":
            continue                # a nested measure per a dimension of its own: its rows are not one group per country
        else:
            got = _agg(kind, values)
        assert _near(got, want), f"cell {row}: the rows behind it give {got} ({len(values)} rows), the cell is {want}\n{req}\n{behind.sql}"
