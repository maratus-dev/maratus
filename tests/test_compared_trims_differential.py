"""Trims and caps in a comparison (`revenue@no_whales@delta(-1, month)`) against the reference evaluator: a threshold by a
quantile is read over the scores of both sides, `drop_largest` and a trim per a dimension keep each side's own (SEMANTICS section
6; checked by hand in test_trim_pooled.py). The requests of test_differential.py hold such a reference in one of a dozen
or so, most of them refused for something else, so they have a strategy of their own (22 Dec 2026: the reference did not
know the rule, and no run had said so)."""
from __future__ import annotations

from hypothesis import strategies as st
from test_differential import (
    ANCHORS,
    CUTS,
    DRAWN,
    FILTERS,
    LIVES,
    NAMED_SHIFTS,
    SCOPES,
    TRIMS,
    WINDOWS,
    case,
    compare,
    data,
    dirty,
    dirty_backend,
    means,
    requests,
    sharded,
    sort_kept,
)

__all__ = ["data", "dirty", "dirty_backend"]        # fixtures

SHIFTED = [*NAMED_SHIFTS, "(1, month)", "(-1, year)", "(-2, week)", "(1, quarter)", "(-1, retail_week)"]
MEASURED = ["revenue", "orders", "revenue", "orders", "days_out", "refund_amount", "aov", "median_aov", "mrr"]


@st.composite
def compared_references(draw):
    """A measure under a trim or a cap (its own `measure` often: a cap changes no other) compared with itself shifted."""
    name = draw(st.sampled_from([*(m for m in MEASURED if m in DRAWN), draw(st.sampled_from(DRAWN))]))
    kind, args = draw(st.sampled_from(["delta", "relative_change"])), draw(st.sampled_from(SHIFTED))
    mods = [draw(st.sampled_from(TRIMS)), *draw(st.lists(st.sampled_from(FILTERS + WINDOWS + LIVES + SCOPES + CUTS + ANCHORS), max_size=1))]
    mods = draw(st.permutations(mods))
    if draw(st.booleans()):
        mods = [*mods, f"shift{args}", kind]
    else:
        mods.insert(draw(st.integers(0, len(mods))), f"{kind}{args}")
    ref = "@".join([name, *mods])
    return ref if means(ref) else f"{name}@{next(m for m in mods if m in TRIMS)}@shift{args}@{kind}"


@st.composite
def compared_requests(draw):
    req = draw(requests())
    refs = draw(st.lists(compared_references(), min_size=1, max_size=2))
    beside = [refs[0].split("@")[0] + "@" + next(m for m in refs[0].split("@") if m in TRIMS)] if draw(st.integers(0, 3)) == 0 else []   # keeps its own threshold
    kept = [m for m in req["measures"][:1] if draw(st.integers(0, 3)) == 0]
    used = str(req.get("having")) + str(req.get("sort"))
    req["measures"] = list(dict.fromkeys([*refs, *beside, *kept, *(["f1"] if "f1" in used and "f1" in req["measures"] else [])]))
    return sort_kept(req)


@case({"measures": ["big_orders@delta(-1, fiscal_quarter)@no_whales"], "by": ["spender", "late"], "as_of": "2026-04-25", "period": ["2026-02-16", "2026-04-25"],
       "totals": True})
@case({"measures": ["mrr_per_sub@relative_change(1, week)@no_whales"], "by": ["first_plan"], "as_of": "2026-06-13", "period": ["2026-02-04", "2026-05-29"],
       "cohort": ["2026-01-21", "2026-03-29"], "fill": False})
@sharded(compared_requests)
def test_trims_in_a_comparison_agree_with_reference(dirty, dirty_backend, data, req):
    compare(dirty, dirty_backend, data, req)
