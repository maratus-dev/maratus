"""Differences against the reference evaluator on random pairs of requests (the fixtures and strategies of
test_differential.py): a start request, and an end request one to three differences away (the measure, its life
window, a filter modifier, a filter of the request, `period`, `as_of`). Every step is the reference's answer to the
request written out here; the parts are Shapley's, computed here by going through every order of the differences."""
from __future__ import annotations

import datetime as dt
import itertools

import pytest
from backends import TooManyStages
from hypothesis import reject
from hypothesis import strategies as st
from reference import Refused
from test_differential import (  # noqa: F401  (dirty, dirty_backend and data are fixtures of the tests below)
    DAYS,
    DIFF_MODEL,
    DRAWN,
    FILTERS,
    LIVES,
    REF_MODEL,
    START,
    TRIMS,
    VALUES,
    Evaluator,
    allowed,
    data,
    dirty,
    dirty_backend,
    sharded,
)

from maratus import QueryError
from maratus.difference import compile_difference, difference_rows

KINDS = ("measure", "life", "modifier", "filter", "period", "as_of")     # the order the engine lists such differences in
BY = [[], ["month"], ["country"], ["cohort_month"], ["acq_channel"]]


def _date(draw) -> str:
    return str(START + dt.timedelta(days=draw(st.integers(10, DAYS))))


def _span(draw) -> list[str]:
    a, b = sorted(draw(st.lists(st.integers(0, DAYS), min_size=2, max_size=2)))
    return [str(START + dt.timedelta(days=a)), str(START + dt.timedelta(days=b))]


@st.composite
def differences(draw):
    """{"start", "end", "steps"}: the steps are the 2^k requests, step `on` with the differences of its bits."""
    name = draw(st.sampled_from(DRAWN))
    mods = draw(st.lists(st.sampled_from(FILTERS + LIVES + TRIMS), max_size=2, unique=True))
    start = {"measures": [], "by": draw(st.sampled_from(BY)), "as_of": _date(draw), "min_group": False}
    if draw(st.booleans()):
        start["period"] = _span(draw)
    kinds = sorted(draw(st.lists(st.sampled_from(KINDS), min_size=1, max_size=3, unique=True)), key=KINDS.index)
    changes = []                     # (kind, what the end has)
    for kind in kinds:
        match kind:
            case "measure":
                changes.append((kind, draw(st.sampled_from([m for m in DRAWN if m != name]))))
            case "life":
                old = [m for m in mods if m in LIVES]
                changes.append((kind, (old[0] if old else None, draw(st.sampled_from([x for x in LIVES if x not in old])))))
            case "modifier":
                changes.append((kind, draw(st.sampled_from([x for x in FILTERS if x not in mods]))))
            case "filter":
                d = draw(st.sampled_from(sorted(VALUES)))
                changes.append((kind, (d, allowed(draw, d))))
            case "period":
                span = _span(draw)
                others = ([str(START), span[1]], [span[0], "2026-05-31"], [span[0], "2026-05-30"])
                changes.append((kind, next(x for x in (span, *others) if x != start.get("period"))))
            case "as_of":
                day = _date(draw)
                changes.append((kind, day if day != start["as_of"] else str(dt.date.fromisoformat(day) - dt.timedelta(days=5))))

    def step(on: int) -> dict:
        body, n, ms = dict(start), name, list(mods)
        for j, (kind, value) in enumerate(changes):
            if not on >> j & 1:
                continue
            match kind:
                case "measure":
                    n = value
                case "life":
                    ms = [m for m in ms if m != value[0]] + [value[1]]
                case "modifier":
                    ms = [*ms, value]
                case "filter":
                    body["filters"] = {value[0]: value[1]}
                case "period" | "as_of":
                    body[kind] = value
        return {**body, "measures": ["@".join([n, *ms])]}
    steps = [step(on) for on in range(1 << len(changes))]
    return {"start": steps[0], "end": steps[-1], "steps": steps}


def by_orders(values: list[float], k: int) -> list[float]:
    """Shapley's definition: each difference's change when it is switched on, averaged over every order of the k."""
    parts = [0.0] * k
    orders = list(itertools.permutations(range(k)))
    for order in orders:
        on = 0
        for i in order:
            parts[i] += (values[on | 1 << i] - values[on]) / len(orders)
            on |= 1 << i
    return parts


@sharded(differences)
def test_differences_agree_with_reference(dirty, dirty_backend, data, req):  # noqa: F811  (the fixtures imported above)
    k = len(req["steps"]).bit_length() - 1
    try:
        answers = [Evaluator(REF_MODEL, dirty, data).answer(s) for s in req["steps"]]
    except Refused:
        reject()
    b, tables = dirty_backend
    try:
        difference = compile_difference(DIFF_MODEL, req["start"], req["end"], tables, b.name)
    except QueryError as e:
        if "is a count and" in str(e):      # two quantities, refused by the difference itself
            reject()
        raise
    assert not [n for n in difference.notes if n.code == "DIFFERENCE_JOINED"], "every step is answered by the reference, so by the engine"
    assert len(difference.differences) == k, [d.label for d in difference.differences]
    try:
        got = b.query(difference.sql)
    except TooManyStages:
        reject()
    _, rows, _ = difference_rows(difference, got)
    width = len(req["start"]["by"])
    steps = [{tuple(r[:width]): r[width] for r in a} for a in answers]
    shown: dict[tuple, list] = {}
    for r in rows:
        shown.setdefault(tuple(r[:width]), []).append(r[width + 2])
    common = set.intersection(*(set(s) for s in steps))
    assert common <= set(shown)
    for key in common:
        values = [s[key] for s in steps]
        if any(v is None for v in values):
            assert shown[key][1:-1] == [None] * k, (key, values, shown[key])
            continue
        values = [float(v) for v in values]
        want = [values[0], *by_orders(values, k), values[-1]]
        assert shown[key] == pytest.approx(want, rel=1e-6, abs=1e-6), (key, values)
