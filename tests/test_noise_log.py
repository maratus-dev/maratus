"""The interval on the log scale, `intervals: {scale: log}` (docs/design/noise.md, step 18).

A measure b + W with a lowest value b (0, or -1 for a relative change) has the ends b + W exp(-+ h / W), h the normal
interval's half-width: here computed by hand from each customer's totals (a ratio's as ln N - ln T, its own derivation),
and checked by a simulation of runs of a few customers with skewed amounts, where it holds the truth more often than
the normal interval."""
from __future__ import annotations

import math
import random

import duckdb
import pytest
import yaml
from conftest import shop_engine
from test_noise import COVERAGE_MODEL, _poisson
from test_noise_range import MODEL, Z, _totals, data  # noqa: F401  (a fixture)

from maratus import Engine, QueryError, build

LOG = {"scale": "log"}


def _run(engine, measures, intervals=LOG, **more):
    r = engine.run({"measures": measures, "by": ["month"], "intervals": intervals, "min_group": False, **more})
    return {row[0].month: dict(zip(r.columns[1:], row[1:])) for row in r.rows}, list(r.notes)


def test_a_total_that_cannot_be_negative_is_above_0_by_itself(data):  # noqa: F811
    """January's revenue 101 (1 and 100): 101 exp(-+ 1.96 sqrt(10 001) / 101), not clipped, so no INTERVAL_CLIPPED; raw,
    the same sum that nothing says cannot be negative, keeps its normal interval, and the note says so. aov = revenue
    / orders by hand as ln(revenue) - ln(orders): each customer's s_e / S - n_e / N, squared and summed."""
    got, notes = _run(Engine(build(yaml.safe_load(MODEL)), con=data, check_keys=False), ["revenue", "raw", "aov"], formulas={"aov": "revenue / orders"})
    for month in (1, 2):
        t, row = _totals(month), got[month]
        s, n = sum(a for a, _ in t.values()), sum(k for _, k in t.values())
        h = Z * math.sqrt(sum(a * a for a, _ in t.values()))
        assert [row["revenue__low"], row["revenue__high"]] == pytest.approx([s * math.exp(-h / s), s * math.exp(h / s)])
        assert [row["raw__low"], row["raw__high"]] == pytest.approx([s - h, s + h])
        log_se = Z * math.sqrt(sum((a / s - k / n) ** 2 for a, k in t.values()))
        assert [row["aov__low"], row["aov__high"]] == pytest.approx([s / n * math.exp(-log_se), s / n * math.exp(log_se)])
    assert got[1]["raw__low"] < 0 < got[1]["revenue__low"]
    assert [n.code for n in notes] == ["NOISE"]
    assert ("revenue, aov: on the log scale (above their lowest value by itself, the longer side upwards; in a row of under about 30 entities with a few "
            "large values it is still short of its level: 80 to 92 % of such intervals at 95 % hold the truth); raw: the normal interval, not the log scale's") in notes[0]


def test_a_change_is_taken_on_the_logarithm_of_now_over_then(data):  # noqa: F811
    """revenue@relative_change(-1, month) is now / then - 1: ln(now / then) has each customer's n_e / N - t_e / T, so the
    ends are (N / T) exp(-+ z se) - 1, above -1 by themselves (the normal interval passes it). `@delta` can be negative:
    the normal interval."""
    c, d = "revenue@relative_change(-1, month)", "revenue@delta(-1, month)"
    got, notes = _run(Engine(build(yaml.safe_load(MODEL)), con=data, check_keys=False), [c, d], {"scale": "log", "level": 0.9})
    z = 1.6448536269514722
    now, then = _totals(2), _totals(1)
    n, t = sum(s for s, _ in now.values()), sum(s for s, _ in then.values())
    pulls = [(now.get(e, (0.0, 0))[0], then.get(e, (0.0, 0))[0]) for e in {*now, *then}]
    se = math.sqrt(sum((a / n - b / t) ** 2 for a, b in pulls))
    assert [got[2][f"{c}__low"], got[2][f"{c}__high"]] == pytest.approx([n / t * math.exp(-z * se) - 1, n / t * math.exp(z * se) - 1])
    assert got[2][f"{d}__low"] == pytest.approx(n - t - z * math.sqrt(sum((a - b) ** 2 for a, b in pulls)))
    assert not [x for x in notes if x.code == "INTERVAL_CLIPPED"]


def test_a_row_of_zero_has_its_value_and_a_far_bound_does_not_overflow(data):  # noqa: F811
    """No logarithm of 0: a month without a sum (`amount * 0`) has 0 at both ends. A value next to its bound beside a
    wide interval (the change of 0.001 against 101 from other customers) keeps finite ends."""
    raw = yaml.safe_load(MODEL)
    raw["measures"]["nil"] = {"fact": "orders", "agg": "sum", "expr": "amount * 0", "never_negative": True}
    data.execute("INSERT INTO orders VALUES (2, 0.000001, DATE '2026-03-02'), (3, 1e9, DATE '2026-04-02')")
    got, _ = _run(Engine(build(raw), con=data, check_keys=False), ["nil", "revenue@relative_change(-1, month)"])
    assert len(got) >= 4 and {(r["nil"], r["nil__low"], r["nil__high"]) for r in got.values()} == {(0.0, 0.0, 0.0)}
    for r in list(got.values())[1:4]:       # (a fifth row: the shifted April in May)
        assert -1 <= r["revenue@relative_change(-1, month)__low"] <= r["revenue@relative_change(-1, month)"] <= r["revenue@relative_change(-1, month)__high"] < math.inf


def test_scale_value_is_the_normal_interval():
    engine = shop_engine("duckdb")
    request = {"measures": ["revenue"], "by": ["month"], "as_of": "2026-04-30"}
    assert engine.compile({**request, "intervals": {"scale": "value"}}) == engine.compile({**request, "intervals": True})


def test_where_the_log_scale_is_refused():
    engine = shop_engine("duckdb")
    request = {"measures": ["revenue"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30"}
    with pytest.raises(QueryError, match="intervals.scale: \"value\".*got 'sqrt'"):
        engine.compile({**request, "intervals": {"scale": "sqrt"}})
    with pytest.raises(QueryError, match="`scale` is the delta method's"):
        engine.compile({**request, "intervals": {"scale": "log", "bootstrap": 100}})
    with pytest.raises(QueryError, match="difference: intervals: `scale: log`"):
        engine.compile_difference({**request, "intervals": LOG}, {**request, "period": ["2026-03-01", "2026-03-31"]})
    with pytest.raises(QueryError, match="mix_rate: intervals: `scale: log`"):
        engine.mix_rate({"measures": ["aov"], "period": ["2026-02-01", "2026-02-28"], "as_of": "2026-04-30", "intervals": LOG}, "country")


def test_it_holds_the_truth_of_skewed_totals_more_often_than_the_normal_interval():
    """600 runs of a Poisson(30) number of customers, each a lognormal(0, 1) amount: the expected revenue of a run is
    30 exp(1/2). The normal interval of so few skewed amounts holds it under 95 % of the time and misses nearly always
    from below; on the log scale nearer the level (the wider table: bench/noise_coverage.py)."""
    rng = random.Random(20261222)
    runs = [run for run in range(600) for _ in range(_poisson(rng, 30))]
    con = duckdb.connect()
    con.execute("CREATE TABLE customers AS SELECT unnest(range(1, len($1) + 1)) AS customer_id, unnest($1) AS run, DATE '2026-01-01' AS first_day", [runs])
    con.execute("CREATE TABLE orders AS SELECT unnest(range(1, len($1) + 1)) AS customer_id, unnest($1) AS amount, DATE '2026-01-05' AS day",
                [[rng.lognormvariate(0, 1) for _ in runs]])
    raw = {**COVERAGE_MODEL, "measures": {"revenue": {"fact": "orders", "agg": "sum", "expr": "amount", "never_negative": True}}}
    truth, held = 30 * math.exp(0.5), {}
    for scale in ("value", "log"):
        rows = Engine(build(raw), con=con).run({"measures": ["revenue"], "by": ["run"], "as_of": "2026-01-31", "min_group": False,
                                                "intervals": {"scale": scale}}).rows
        assert len(rows) == 600
        held[scale] = sum(1 for r in rows if r[2] <= truth <= r[3]) / 600
    assert held["log"] > held["value"]
    assert 0.92 <= held["log"] <= 0.98, held
