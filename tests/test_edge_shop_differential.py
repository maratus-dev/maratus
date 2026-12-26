"""The engine against the reference on the edge shop (edge_shop.py): the requests of the differential test over a small shop whose dates, times and amounts lie
on the edges the engine compares with, most of them asked as of those days and with thresholds a sum can equal (docs/design/spoiled-sql.md)."""
from __future__ import annotations

import datetime as dt
from typing import Any

import duckdb
import pytest
from conftest import DATA, Backend
from edge_cases import CASES
from edge_shop import EDGE_DAYS, SHOPS, edge_shop
from hypothesis import assume, event
from hypothesis import strategies as st
from reference import Data, with_roles
from test_differential import (
    DIFF_MODEL,
    GAPS_MODEL,
    GAPS_REF,
    MARKED_MODEL,
    MARKED_REF,
    MIN_GROUP_MODEL,
    MIN_GROUP_REF,
    RAW,
    REF_MODEL,
    ROUNDED,
    compare,
    feature_requests,
    gap_requests,
    held_data,
    marked_requests,
    min_group_requests,
    nested_requests,
    others_requests,
    point_in_time,
    requests,
    sampled_requests,
    sharded,
    shown_requests,
    triangle_requests,
    window_requests,
)
from test_hours_differential import clock_requests

from maratus import build

FEW_MODEL = build({**RAW, "min_group": "buyers >= 5"})            # of 60 customers: 20 in a group would leave nothing but the row is_other
FEW_REF = with_roles(FEW_MODEL)
MODELS = {"plain": (DIFF_MODEL, REF_MODEL), "marked": (MARKED_MODEL, MARKED_REF), "gaps": (GAPS_MODEL, GAPS_REF), "few": (FEW_MODEL, FEW_REF), "min_group": (MIN_GROUP_MODEL, MIN_GROUP_REF)}
KINDS = [(requests, "plain"), (requests, "plain"), (window_requests, "plain"), (triangle_requests, "plain"), (nested_requests, "plain"), (sampled_requests, "plain"),
         (others_requests, "plain"), (shown_requests, "plain"), (clock_requests, "plain"), (min_group_requests, "few"), (marked_requests, "marked"),
         (gap_requests, "gaps"), (feature_requests, "features")]
EXACT = {0.2505: 0.5, 2.5: 2, 20.5: 20, 100.0005: 100, 1000.0005: 1000, 50000.0005: 1500}         # the thresholds of test_differential.LIMITS as values the sums of this shop reach
HELD: dict[tuple[str, str], list[Data]] = {(s, m): [] for s in SHOPS for m in MODELS}       # the reference's rows, of a shop and a model


@pytest.fixture(scope="module")
def dirty():
    """The shops, each on a connection of its own."""
    shops = {}
    for name, (seed, customers) in SHOPS.items():
        shops[name] = duckdb.connect()
        shops[name].execute(DATA)
        shops[name].execute(edge_shop(seed, customers))
    yield shops
    for held in HELD.values():
        held.clear()
    for c in shops.values():
        c.close()


@pytest.fixture(scope="module")
def dirty_backend(dirty):
    return {name: (Backend("duckdb", c), {}) for name, c in dirty.items()}


@pytest.fixture(scope="module")
def data(dirty):
    return Data(REF_MODEL, dirty["edges"])


def exact(x: Any) -> Any:
    """A condition of `having` with thresholds on values the shop has."""
    return {k: exact(v) for k, v in x.items()} if isinstance(x, dict) else [exact(v) for v in x] if isinstance(x, list) else EXACT.get(x, x) if isinstance(x, float) else x


@st.composite
def on_edges(draw: Any) -> tuple[str, str, dict[str, Any]]:
    """(the shop, the model, a drawn request asked on the edges): its as_of and the ends of its dates moved, three times in four, to the nearest edge day."""
    strategy, model = draw(st.sampled_from(KINDS))
    req = draw(strategy())
    assume(not any(name in str(req) for name in ROUNDED))       # whole halves times 1.005 lie on the half of a place: how a float's half is rounded is no matter of meaning

    def moved(day: str) -> str:
        if draw(st.integers(0, 3)) == 0:
            return day
        d = dt.date.fromisoformat(day)
        return str(min(EDGE_DAYS, key=lambda x: (abs((x - d).days), x)))
    req["as_of"] = max(moved(req["as_of"]), "2026-01-20")        # a shop younger than that answers nothing
    for k in ("period", "cohort"):
        if isinstance(req.get(k), list) and "hour" not in req["by"] and "minute" not in req["by"]:
            req[k] = sorted(moved(x) for x in req[k])
    if "having" in req and not any("payback" in f for f in req.get("formulas", {}).values()):
        req["having"] = {n: exact(c) for n, c in req["having"].items()}
    return draw(st.sampled_from([*SHOPS])), model, req


def test_the_edge_shops_agree_with_reference(dirty, dirty_backend, data, req):
    shop, model, asked = req
    event(f"{shop}, {model}")
    plain = "plain" if model == "features" else model
    held = held_data(HELD[shop, plain], MODELS[plain][1], dirty[shop])
    held.bound()
    if model == "features":
        point_in_time(dirty[shop], dirty_backend[shop], held, asked, DIFF_MODEL)
    else:
        compare(dirty[shop], dirty_backend[shop], held, asked, MODELS[model])


test_the_edge_shops_agree_with_reference.cases = CASES        # type: ignore[attr-defined]
test_the_edge_shops_agree_with_reference = sharded(on_edges)(test_the_edge_shops_agree_with_reference)
