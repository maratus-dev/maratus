"""Drawn requests with a list in `fill` (rows for the declared values of a dimension, SEMANTICS section 5) against the reference evaluator,
and the second one where it covers them: the model of the differential test, eight of its dimensions with `values`, among them one the data
has not (`nowhere`); some values of the data are not declared and keep their rows."""
from __future__ import annotations

import copy

import reference_cells
from hypothesis import event
from hypothesis import strategies as st
from reference import with_roles
from test_differential import (  # noqa: F401  (fixtures used by the tests below)
    RAW,
    VALUES,
    case,
    compare,
    data,
    dirty,
    dirty_backend,
    gap_requests,
    nested_requests,
    order,
    requests,
    same,
    sharded,
    triangle_requests,
    window_requests,
)

from maratus import build

DECLARED = {"country": "nowhere", "channel": "nowhere", "acq_channel": "nowhere", "status": "nowhere", "plan": "nowhere", "category": "nowhere", "plan_then": "nowhere",
            "currency": "nowhere"}
DECLARED_RAW = copy.deepcopy(RAW)
for name, absent in DECLARED.items():
    DECLARED_RAW["dimensions"][name] = {k: v for k, v in DECLARED_RAW["dimensions"][name].items() if k != "examples"} | {"values": [absent, *VALUES[name]]}
DECLARED_MODEL = build(DECLARED_RAW)
DECLARED_REF = with_roles(DECLARED_MODEL)


@st.composite
def declared_requests(draw):
    """A drawn request with a declared dimension in `by` (put last when it has none), one or all of them in `fill`."""
    req = draw(st.sampled_from([requests, requests, window_requests, triangle_requests, nested_requests, gap_requests]).flatmap(lambda s: s()))
    if not any(d in DECLARED for d in req["by"]):
        req = {**req, "by": [*req["by"], draw(st.sampled_from(sorted(DECLARED)))]}
    named = [d for d in req["by"] if d in DECLARED]
    return {**req, "fill": draw(st.sampled_from([named, named[:1], named[-1:]]))}


@case({"measures": ["orders", "aov"], "by": ["country"], "fill": ["country"], "as_of": "2026-03-20", "period": ["2024-01-01", "2024-01-31"]})      # no rows at all
@case({"measures": ["orders"], "by": ["cohort_month", "life_week", "channel"], "fill": ["channel"], "as_of": "2026-03-20", "cohort": ["2026-01-01", "2026-04-30"]})
@case({"measures": ["orders"], "by": ["account_week", "status"], "fill": ["status"], "as_of": "2026-03-20", "filters": {"account_week": {"between": [-3, 4]}}})
@case({"measures": ["orders"], "by": ["account_week", "status"], "fill": ["status"], "as_of": "2026-01-20"})
@case({"measures": ["orders", "revenue@total(category)"], "by": ["category", "status", "month"], "fill": ["category", "status"], "as_of": "2026-02-10",
       "period": ["2026-01-15", "2026-04-15"], "totals": True, "subtotals": True})
@case({"measures": ["orders", "revenue"], "by": ["country", "status"], "fill": ["country", "status"], "as_of": "2026-03-20", "filters": {"status": {"not": ["refunded"]}, "or": [{"country": ["DE", "nowhere"]}, {"country": {"between": ["F", "G"]}, "channel": "paid"}]}})
@case({"measures": ["orders"], "by": ["day_of_week", "plan"], "fill": ["plan"], "as_of": "2026-02-10", "period": ["2026-01-15", "2026-04-15"]})
@sharded(declared_requests)
def test_rows_for_declared_values_agree_with_reference(dirty, dirty_backend, data, req):  # noqa: F811
    event(compare(dirty, dirty_backend, data, req, (DECLARED_MODEL, DECLARED_REF)))
    second(dirty, data, req)


def second(dirty, data, req):  # noqa: F811
    """The two references against each other, where the second covers the request."""
    from reference import Evaluator, Refused
    try:
        cells = reference_cells.Evaluator(DECLARED_REF, dirty, reference_cells.Data(DECLARED_REF, dirty)).answer(req)
        first = Evaluator(DECLARED_REF, dirty, data).answer(req)
    except (reference_cells.NotCovered, Refused):
        event("the second does not cover it")
        return
    event("three agree")
    width = len(req["by"])
    a, b = order(cells, width, 0), order(first, width, 0)
    assert len(a) == len(b) and all(same(x, y) for r, s in zip(a, b) for x, y in zip(r, s, strict=True)), f"the second reference: {a}\nthe first: {b}"
