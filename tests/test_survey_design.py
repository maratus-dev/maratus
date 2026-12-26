"""A sample design (`survey` of a fact, SEMANTICS section 12): the intervals of weighted sums, shares and ratios from the replicate weights a survey
publishes. The first tests are counted by hand on six rows; the drawn one against the same sums made in Python from the text."""
from __future__ import annotations

import copy
import math
import random
from typing import Any

import duckdb
import pytest

from maratus import Engine, ModelError, build, compile_query
from maratus.errors import Conflict

Z90 = 1.6448536269514722
# Two waves, a respondent a row: who is hungry, the weight, four replicate weights. In each replicate a region's weights add up to the known
# total (N 40, S 60, wave 2 100), as calibrated ones do.
#   hungry in wave 1: 10 + 20 = 30; by the replicates 40, 28, 30, 22: distances 10, -2, 0, -8, their squares 168
#   Fay's method with factor 0.5 multiplies by 1 / (4 * 0.25) = 1: the standard error is sqrt(168) = 12.96
#   wrong and plausible: each row an independent draw, sqrt(10^2 + 20^2) = 22.36; brr without the factor, sqrt(42) = 6.48;
#   and the total, 100 in every replicate, has no error at all, where independent rows give sqrt(3000) = 54.77
#   by region: N 14, 12, 6, 8 about 10: 40; S 26, 16, 24, 14 about 20: 104
#   hungry in wave 2: 20; 26, 18, 22, 14: 80. The share fell from 0.30 to 0.20: the waves are samples drawn apart, so the variance is
#   0.0168 + 0.0080 = 0.0248; replicate r of one wave against replicate r of the other gives 0.0024
ROWS = """(1, 1, 'N', 'yes', 10, 14, 12, 6, 8), (2, 1, 'N', 'no', 30, 26, 28, 34, 32), (3, 1, 'S', 'yes', 20, 26, 16, 24, 14),
          (4, 1, 'S', 'no', 40, 34, 44, 36, 46), (5, 2, 'N', 'yes', 20, 26, 18, 22, 14), (6, 2, 'N', 'no', 80, 74, 82, 78, 86)"""
DESIGN: dict[str, Any] = {"weight": "w", "replicates": "w1..w4", "method": "fay", "factor": 0.5, "waves": "wave"}
HAND: dict[str, Any] = {
    "name": "survey", "tables": {"answers": {"key": "id"}},
    "facts": {"answers": {"table": "answers", "survey": DESIGN}},
    "dimensions": {"wave": {"table": "answers", "expr": "wave"}, "region": {"table": "answers", "expr": "region"}, "hungry": {"table": "answers", "expr": "hungry"}},
    "measures": {"adults": {"fact": "answers", "agg": "sum", "expr": "w"}, "respondents": {"fact": "answers", "agg": "count"},
                 "hungry_adults": {"fact": "answers", "agg": "sum", "expr": "w", "where": "hungry = 'yes'"},
                 "hungry_share": {"expr": "hungry_adults / adults"}, "mean_weight": {"fact": "answers", "agg": "avg", "expr": "w"},
                 "guarded": {"expr": "hungry_adults / adults", "guard": "respondents >= 2"}},
    "modifiers": {"one": {"filters": {"wave": [1]}}, "two": {"filters": {"wave": [2]}}},
}
FIRST = {"filters": {"wave": [1]}, "intervals": 0.9}


def survey(rows: str = ROWS, **design: Any) -> Engine:
    raw = copy.deepcopy(HAND)
    raw["facts"]["answers"]["survey"] = {k: v for k, v in {**DESIGN, **design}.items() if v is not None}
    con = duckdb.connect()
    con.execute(f"CREATE TABLE answers AS SELECT * FROM (VALUES {rows}) t(id, wave, region, hungry, w, w1, w2, w3, w4)")
    return Engine(build(raw), con=con)


def errors(engine: Engine, query: dict[str, Any]) -> dict[tuple[Any, ...], dict[str, float | None]]:
    """Per row of the answer, each measure's standard error: from the value to the high end over the normal quantile (the low end as far below, or at 0)."""
    got = engine.run({"as_of": "2026-12-22", **query})
    out: dict[tuple[Any, ...], dict[str, float | None]] = {}
    for row in got.rows:
        r = dict(zip(got.columns, row, strict=True))
        keys = tuple(r[k] for k in query.get("by", ())) + ((r["is_total"],) if query.get("totals") else ())
        for m in query["measures"]:
            low, high = r[f"{m}__low"], r[f"{m}__high"]
            if low is not None:
                assert low == pytest.approx(2 * r[m] - high) or low == 0 > 2 * r[m] - high
            out.setdefault(keys, {})[m] = None if low is None else (high - r[m]) / Z90
    return out


def codes(engine: Engine, query: dict[str, Any]) -> dict[str, str]:
    return {n.code: str(n) for n in engine.run({"as_of": "2026-12-22", **query}).notes}


def test_the_hand_example():
    got = errors(survey(), {"measures": ["hungry_adults", "hungry_share", "adults", "guarded"], **FIRST})[()]
    assert got == {"hungry_adults": pytest.approx(math.sqrt(168)), "hungry_share": pytest.approx(math.sqrt(0.0168)), "adults": pytest.approx(0, abs=1e-9),
                   "guarded": pytest.approx(math.sqrt(0.0168))}


def test_a_row_per_region_and_the_total():
    got = errors(survey(), {"measures": ["hungry_adults"], "by": ["region"], "totals": True, **FIRST})
    assert {k: v["hungry_adults"] for k, v in got.items()} == {("N", False): pytest.approx(math.sqrt(40)), ("S", False): pytest.approx(math.sqrt(104)),
                                                               (None, True): pytest.approx(math.sqrt(168))}
    # the share of a region among the hungry: 1/3; 14/40, 12/28, 6/30, 8/22
    share = errors(survey(), {"measures": ["p"], "formulas": {"p": "hungry_adults / hungry_adults@total"}, "by": ["region"], **FIRST})
    assert share["N",]["p"] == pytest.approx(math.sqrt(sum((x - 1 / 3) ** 2 for x in (14 / 40, 12 / 28, 6 / 30, 8 / 22))))


def test_two_waves_are_two_samples():
    fell = {"measures": ["d"], "formulas": {"d": "hungry_share@one - hungry_share@two"}, "intervals": 0.9}
    assert errors(survey(), fell)[()]["d"] == pytest.approx(math.sqrt(0.0168 + 0.0080))
    assert errors(survey(waves=None), fell)[()]["d"] == pytest.approx(math.sqrt(0.0024))         # one sample asked twice: its replicates go together


@pytest.mark.parametrize(("method", "scale"), [("brr", 1 / 4), ("jk1", 3 / 4), ("jk2", 1.0)])
def test_the_methods(method, scale):
    got = errors(survey(method=method, factor=None), {"measures": ["hungry_adults"], **FIRST})
    assert got[()]["hungry_adults"] == pytest.approx(math.sqrt(168 * scale))


def test_what_has_no_interval_says_why():
    engine = survey()
    query = {"measures": ["respondents", "mean_weight", "mixed", "adults"], "formulas": {"mixed": "adults / respondents"}, **FIRST}
    assert {m: x is None for m, x in errors(engine, query)[()].items()} == {"respondents": True, "mean_weight": True, "mixed": True, "adults": False}
    said = codes(engine, query)
    assert "no weighted average" in said["NOISE"] and "respondents" in said["NOISE"]
    assert "replicate weights w1 to w4 in place of w" in said["SURVEY_INTERVALS"]


def with_entity(**design: Any) -> Engine:
    """The same rows with the respondents as the entity, so that each could be taken for an independent draw."""
    raw = copy.deepcopy(HAND)
    raw["entity"] = {"table": "answers", "key": "id", "anchor": "day"}
    raw["facts"]["answers"] |= {"entity": "id", "date": "day", "survey": design or DESIGN}
    raw["measures"] |= {"by_region": {"agg": "avg", "of": "hungry_adults", "per": "region"}, "by_person": {"agg": "avg", "of": "hungry_adults", "per": "entity"},
                        "median_person": {"agg": "median", "of": "hungry_adults", "per": "entity"}, "share_of_region": {"agg": "sum", "of": "hungry_share", "per": "region"}}
    raw["modifiers"]["most"] = {"trim": {"measure": "adults", "drop_above": 0.8}}
    con = duckdb.connect()
    con.execute(f"CREATE TABLE answers AS SELECT *, DATE '2026-01-01' + id AS day FROM (VALUES {ROWS}) t(id, wave, region, hungry, w, w1, w2, w3, w4)")
    return Engine(build(raw), con=con)


@pytest.mark.parametrize("intervals", [0.9, {"level": 0.9, "bootstrap": 50}])
def test_never_the_respondents_in_place_of_the_design(intervals):
    """By the delta method and by the bootstrap: the design's margin, or none; an unweighted count keeps the respondents'."""
    names = ["hungry_adults", "respondents", "by_region", "by_person", "median_person", "share_of_region", "hungry_adults@most", "hungry_adults@last(30, day)"]
    got = errors_of(with_entity(), names, intervals)
    assert got["hungry_adults"] == pytest.approx(math.sqrt(168))
    assert {m for m, x in got.items() if x is None} == {*names} - {"hungry_adults", "respondents"}


def errors_of(engine: Engine, names: list[str], intervals: Any) -> dict[str, float | None]:
    answer = engine.run({"measures": names, "filters": {"wave": [1]}, "period": ["2026-01-01", "2026-01-31"], "as_of": "2026-01-31", "intervals": intervals})
    r = dict(zip(answer.columns, answer.rows[0], strict=True))
    return {m: None if r[f"{m}__high"] is None else (r[f"{m}__high"] - r[m]) / Z90 for m in names}


def test_a_row_without_a_replicate_weight_has_no_margin():
    got = errors(survey(ROWS.replace("26, 16, 24, 14)", "26, 16, NULL, 14)")), {"measures": ["hungry_adults"], "by": ["region"], **FIRST})
    assert got == {("N",): {"hungry_adults": pytest.approx(math.sqrt(40))}, ("S",): {"hungry_adults": None}}


def test_weights_without_replicates_are_said():
    engine = with_entity(weight="w")
    assert errors_of(engine, ["hungry_adults"], 0.9)["hungry_adults"] == pytest.approx(math.sqrt(500))        # each row a draw of its own
    said = codes(engine, {"measures": ["hungry_adults", "respondents"], **FIRST})
    assert said["SURVEY_NO_REPLICATES"].startswith("hungry_adults: weighted by w") and "SURVEY_INTERVALS" not in said
    assert "Survey weights" in engine.describe()


def test_the_seven_dialects_compile():
    model = build(copy.deepcopy(HAND))
    for dialect in ("duckdb", "postgres", "pg_duckdb", "clickhouse", "mssql", "trino", "oracle"):
        sql = compile_query(model, {"measures": ["hungry_share"], "by": ["region"], "totals": True, "as_of": "2026-12-22", **FIRST}, dialect=dialect).sql
        assert "w4" in sql, dialect


@pytest.mark.parametrize("seed", range(6))
def test_drawn_surveys(seed):
    """Drawn weights, regions without a hungry respondent, one or two waves in the answer, a design with and without `waves`."""
    rng = random.Random(seed)
    rows = []
    for n in range(rng.randint(8, 40)):
        w = rng.randint(1, 90)
        rows.append((n, rng.randint(1, 3), rng.choice("NSE"), rng.choice(["yes", "no", "no"]), w, *(rng.randint(0, 2 * w) for _ in range(4))))
    apart = seed % 2 == 0
    engine = survey(", ".join(map(str, rows)), waves="wave" if apart else None)
    got = errors(engine, {"measures": ["hungry_adults", "hungry_share"], "by": ["region"], "intervals": 0.9})
    for region in {r[2] for r in rows}:
        mine = [r for r in rows if r[2] == region]

        def values(drawn: int | None, wave: int | None, mine: list[tuple[Any, ...]] = mine) -> tuple[float, float]:
            by = [(r[3] == "yes", r[5 + drawn] if drawn is not None and wave in (None, r[1]) else r[4]) for r in mine]
            hungry, every = sum(w for yes, w in by if yes), sum(w for _, w in by)
            return hungry, hungry / every if every else math.nan
        full = values(None, None)
        draws = [values(r, wave) for r in range(4) for wave in (sorted({r[1] for r in rows}) if apart else [None])]
        if not any(r[3] == "yes" for r in mine):      # nobody hungry: the sum of no rows
            continue
        want = [math.sqrt(sum((x[k] - full[k]) ** 2 for x in draws)) for k in range(2)]
        assert [got[region,]["hungry_adults"], got[region,]["hungry_share"]] == [pytest.approx(want[0]), None if math.isnan(want[1]) else pytest.approx(want[1])], region


@pytest.mark.parametrize(("change", "said"), [
    ({"method": None}, "`method` says how"), ({"factor": None}, "`factor` is Fay's"), ({"factor": 1}, "from 0 to below 1"), ({"replicates": None}, "there are none"),
    ({"replicates": "w1..v4"}, "numbered run"), ({"replicates": ["w", "w1"]}, "is the full weight"), ({"method": "jk1"}, "`factor` is Fay's")])
def test_a_design_is_checked(change, said):
    with pytest.raises(ModelError, match=said):
        survey(**change)


def test_two_weights_do_not_multiply():
    raw = copy.deepcopy(HAND)
    raw["facts"]["answers"]["survey"] = [DESIGN, {"weight": "w4"}]
    raw["measures"]["both"] = {"fact": "answers", "agg": "sum", "expr": "w * w4"}
    with pytest.raises(ModelError, match="two weights"):
        build(raw)
    del raw["measures"]["both"], raw["facts"]["answers"]["survey"]
    with pytest.raises(Conflict, match="no entity"):
        compile_query(build(raw), {"measures": ["adults"], "intervals": True})
