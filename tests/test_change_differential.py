"""Splits into mix and rate against the reference evaluator on random requests (the fixtures and strategies of
test_differential.py): a ratio of the model with a modifier, or a sum against a count (`volume`), by a dimension, over a
month or a span of days and the span before. Each period's groups are the reference's answer to the request written out
here; the parts are Kitagawa's and Das Gupta's formulas over them (test_change.py), not the engine's Shapley sums."""
from __future__ import annotations

import datetime as dt
from fractions import Fraction

import pytest
from backends import TooManyStages
from hypothesis import reject
from hypothesis import strategies as st
from reference import Refused
from test_change import das_gupta, kitagawa
from test_differential import (  # noqa: F401  (dirty, dirty_backend and data are fixtures of the tests below)
    DIFF_MODEL,
    DRAWN,
    FILTERS,
    LIVES,
    REF_MODEL,
    START,
    VALUES,
    Evaluator,
    case,
    data,
    dirty,
    dirty_backend,
    sharded,
)

from maratus import QueryError
from maratus.change import compile_split, split_request, split_rows
from maratus.request import key_of

MARCH = ["2026-03-01", "2026-03-31"]


def _splits(m: str, volume: str | None) -> bool:
    try:
        split_request(DIFF_MODEL, {"measures": [m], "period": MARCH}, volume)
    except QueryError:
        return False
    return True


RATIOS = [m for m in DRAWN if _splits(m, None)]
SUMS = [m for m in DRAWN if m not in RATIOS and _splits(m, "orders")]
VOLUMES = ["orders", "new_customers", "buyers", "signed_up", "events_n"]
DIMENSIONS = ["channel", "acq_channel", "country", "status", "orders_d7", "visit_orders", "plan_then", "currency", "customer_aov",
              "agency", "acq_agency", "category", "segment", "stage_month"]
assert all(key_of(DIFF_MODEL, d).kind in ("dimension", "stage") for d in DIMENSIONS)


@st.composite
def splits(draw):
    """{"request", "dimension", "volume"}."""
    if draw(st.booleans()):
        m, volume = draw(st.sampled_from(RATIOS)), None
    else:
        m, volume = draw(st.sampled_from(SUMS)), draw(st.sampled_from(VOLUMES))
    mods = draw(st.lists(st.sampled_from(FILTERS + LIVES), max_size=1))
    first = START + dt.timedelta(days=draw(st.integers(31, 110)))
    span = draw(st.sampled_from([None, 7, 20]))
    period = (["2026-03-01", "2026-03-31"] if first.month == 3 else ["2026-02-01", "2026-02-28"] if first.month == 2 else ["2026-04-01", "2026-04-30"]) \
        if span is None else [str(first), str(first + dt.timedelta(days=span - 1))]
    request = {"measures": ["@".join([m, *mods])], "period": period, "as_of": str(START + dt.timedelta(days=draw(st.integers(40, 140))))}
    if draw(st.booleans()):
        d = draw(st.sampled_from(["country", "status", "channel"]))
        request["filters"] = {d: draw(st.lists(st.sampled_from(VALUES[d]), min_size=1, max_size=2, unique=True))}
    return {"request": request, "dimension": draw(st.sampled_from(DIMENSIONS)), "volume": volume}


def _groups(evaluator, request: dict, shape, dimension: str, periods) -> tuple[dict, list]:
    """{key: {p: (a, b)}} of the reference's answers over both periods, and the whole's (a, b) in each. The three @case
    requests: a guarded measure, whose guard reads another fact (buyers@acq_paid) with groups of its own; the engine
    showed them as groups of the split, with nothing in a or b (13 Dec 2026)."""
    groups: dict = {}
    whole = []
    for j, p in enumerate(periods):
        common = {k: v for k, v in request.items() if k not in ("measures", "period")}
        body = {**common, "measures": [shape.a, shape.b], "formulas": dict(shape.formulas), "period": [p[0].isoformat(), p[1].isoformat()],
                "min_group": False}
        for key, a, b in evaluator().answer({**body, "by": [dimension]}):
            groups.setdefault(key, {0: (Fraction(0), Fraction(0)), 1: (Fraction(0), Fraction(0))})[j] = (_exact(a), _exact(b))
        rows = evaluator().answer(body)
        whole.append((_exact(rows[0][0]), _exact(rows[0][1])) if rows else (Fraction(0), Fraction(0)))
    # a group with nothing in a or b in either period has nothing to split: not a group of the split (SEMANTICS)
    return {k: g for k, g in groups.items() if any(x for side in g.values() for x in side)}, whole


def _exact(v) -> Fraction:
    if v is not None and float(v) != float(v):
        reject()                    # NaN in the data: no number to split
    return Fraction(float(v)) if v is not None else Fraction(0)


def _adds(groups: dict, whole: list) -> bool:
    for p in (0, 1):
        for i in (0, 1):
            parts = [g[p][i] for g in groups.values()]
            if abs(sum(parts) - whole[p][i]) > Fraction(1, 10 ** 9) * max(abs(whole[p][i]), sum(abs(x) for x in parts)):
                return False
    return all(whole[p][1] for p in (0, 1))


@case({"request": {"measures": ["guarded_arpu"], "period": ["2026-02-01", "2026-02-20"], "as_of": "2026-05-04"}, "dimension": "stage_month", "volume": None})
@case({"request": {"measures": ["guarded_arpu@lapsed"], "period": ["2026-03-13", "2026-03-19"], "as_of": "2026-04-19", "filters": {"status": ["refunded", "completed"]}},
       "dimension": "channel", "volume": None})
@case({"request": {"measures": ["guarded_arpu@low_wallet"], "period": ["2026-03-01", "2026-03-31"], "as_of": "2026-03-24"}, "dimension": "customer_aov", "volume": None})
@sharded(splits)
def test_splits_agree_with_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    b, tables = dirty_backend
    try:
        s = compile_split(DIFF_MODEL, req["request"], req["dimension"], None, req["volume"], tables, b.name)
    except QueryError:
        reject()
    try:
        groups, whole = _groups(lambda: Evaluator(REF_MODEL, dirty, data), req["request"], s.shape, req["dimension"], s.periods)
    except Refused:
        reject()
    try:
        got = b.query(s.sql)
    except TooManyStages:
        reject()
    o = split_rows(s, got)
    rows = {r[0]: r for r in o.rows if not r[-1]}
    assert set(rows) == set(groups), (set(rows), set(groups))
    if any(n.code == "NO_LINK" for n in s.notes) or not _adds(groups, whole):
        assert o.parts is None, [n for n in o.notes]
        return
    assert o.parts is not None, [str(n) for n in o.notes]
    want = (kitagawa if req["volume"] is None else das_gupta)(groups, 0, 1)
    k = 2 if req["volume"] is None else 3
    for key, parts in want.items():
        shown = rows[key][5:5 + k]
        if parts is None:
            assert shown == (None,) * k, (key, shown)
        else:
            assert shown == pytest.approx([float(x) for x in parts], rel=1e-6, abs=1e-6), (key, shown, parts)
    total = o.rows[-1]
    change = whole[1][0] / whole[1][1] - whole[0][0] / whole[0][1] if k == 2 else whole[1][0] - whole[0][0]
    assert total[5 + k] == pytest.approx(float(change), rel=1e-6, abs=1e-6)
    bare = sum(r[5 + k] for r in rows.values() if r[5] is None)
    assert sum(total[5:5 + k]) + bare == pytest.approx(total[5 + k], rel=1e-9, abs=1e-9)
