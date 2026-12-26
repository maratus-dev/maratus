"""The prediction interval of the multiplicative seasons (docs/design/forecasts.md, "Intervals of the multiplicative seasons"):
forecast_low and forecast_high of winters_mul, the variance of ETS(M,A,M). Against the propagation of every second
moment of the state (tests/reference/forecast_math.py: ets_mam, Hyndman's class 3), the published recursion for the first season ahead,
paths drawn from the model, and how often the interval holds the value on series drawn from it."""
from __future__ import annotations

import datetime as dt
import math
import random

import numpy as np
import pytest
from reference import ets_mam
from scipy import stats
from test_forecast_season import holt_winters, length
from test_forecast_simple import DAY0, close, load, run

from maratus.dialect import DuckDB

A, B, G = 0.3, 0.2, 0.4                      # alpha, beta, gamma of the formulas; the innovations form's trend factor is A * B


def last_state(ys: list[float], m: int, a: float = A, b: float = B, g: float = G) -> tuple[float, float, list[float], float]:
    """The level, trend and seasons (oldest first) after the last value, and the mean squared relative one-step error."""
    if m == 1:
        level, trend, season, rest, g = ys[1], ys[1] - ys[0], [1.0], ys[2:], 0.0
    else:
        level = sum(ys[:m]) / m
        trend, season, rest = (sum(ys[m:2 * m]) - sum(ys[:m])) / m ** 2, [y / level for y in ys[:m]], ys[m:]
    q = 0.0
    for y in rest:
        s, ahead = season[0], level + trend
        q += (y / (ahead * s) - 1) ** 2
        new = a * y / s + (1 - a) * ahead
        trend, level = b * (new - level) + (1 - b) * trend, new
        season = [*season[1:], g * y / ahead + (1 - g) * s]
    return level, trend, season, q / len(rest)


def published(level: float, trend: float, season: list[float], q: float, h: int) -> float:
    """The variance h <= m periods ahead as Hyndman, Koehler, Ord and Snyder give it for ETS(M,A,N), times the season squared:
    theta_1 = mu_1^2, theta_h = mu_h^2 + q * sum c_j^2 theta_(h-j), c_j = alpha + beta j; (1 + q) theta_h - mu_h^2."""
    mu = [level + j * trend for j in range(1, h + 1)]
    theta: list[float] = []
    for i in range(h):
        theta.append(mu[i] ** 2 + q * sum((A + A * B * j) ** 2 * theta[i - j] for j in range(1, i + 1)))
    return ((1 + q) * theta[-1] - mu[-1] ** 2) * season[h - 1] ** 2


def drawn(m: int, days: int, seed: int, sd: float = 0.05) -> list[float]:
    """days values of ETS(M,A,M): 100, a trend of 0.5, seasons between 0.6 and 1.4, relative errors of `sd`."""
    rnd = random.Random(seed)
    level, trend, season, out = 100.0, 0.5, [1 + 0.4 * math.sin(2 * math.pi * i / m) for i in range(m)] if m > 1 else [1.0], []
    for _ in range(days):
        e, s = rnd.gauss(0, sd), season[0]
        out.append((level + trend) * s * (1 + e))
        level, trend = (level + trend) * (1 + A * e), trend + A * B * (level + trend) * e
        season = [*season[1:], s * (1 + (G if m > 1 else 0) * e)]
    return out


def test_ten_points_by_hand(con, backend):
    """10, 20, 30 going up by a tenth, ten days: the season found is 3; level 26.8, trend 0.46 or so; the first three days
    ahead by the published recursion, the later ones by every moment of the state; the factors given."""
    ys = [10.0, 20.0, 31.0, 11.0, 23.0, 32.0, 12.0, 24.0, 37.0, 13.5]
    engine = load(con, backend, {"d": ys}, "fmt_")
    got = run(engine, backend, {"f": f"forecast(value, 7, winters_mul, {A}, {B}, {G}, season, auto)",
                                "lo": f"forecast_low(value, 7, winters_mul, {A}, {B}, {G}, season, auto, 0.9)",
                                "hi": f"forecast_high(value, 7, winters_mul, {A}, {B}, {G}, season, auto, 0.9)"}, 10, 7)["d"]
    assert length(ys) == 3 == got[0][5]
    level, trend, season, q = last_state(ys, 3)
    ahead, _, _ = holt_winters(ys, 3, A, B, G, 7, mul=True)
    exact = ets_mam(level, trend, season, A, A * B, G, q, 7)
    z = stats.norm.ppf(0.95)
    for h, row in enumerate(got[10:], 1):
        half = z * math.sqrt(exact[h - 1])
        assert close(row[2], ahead[h - 1]) and close(row[3], ahead[h - 1] - half) and close(row[4], ahead[h - 1] + half), (h, row, half)
        if h <= 3:
            assert close(exact[h - 1], published(level, trend, season, q, h))
    assert all(r[3] is None and r[4] is None for r in got[:10])


@pytest.mark.parametrize("folds", [False, True])
def test_the_bounds_of_a_week_and_of_no_season(con, backend, monkeypatch, folds):
    """The season of the grain (7 days) over 17 days ahead, a series with a length of 5 found and one with none (Holt's trend with
    relative errors), side by side; as a recursion and as the fold ClickHouse and Trino run."""
    if folds and backend.name != "duckdb":
        pytest.skip("the other databases have one form each")
    if folds:
        monkeypatch.setattr(DuckDB, "folds", True)
    series = {"week": drawn(7, 45, 3), "five": drawn(5, 45, 4), "none": drawn(1, 45, 6)}
    engine = load(con, backend, series, "fmw_")
    got = run(engine, backend, {"g": f"forecast_high(value, 17, winters_mul, {A}, {B}, {G})", "f": f"forecast_high(value, 17, winters_mul, {A}, {B}, {G}, season, auto, 0.8)"}, 45, 17)
    for kind, ys in series.items():
        m = length(ys)
        assert m == {"week": 7, "five": 5, "none": 1}[kind]
        for col, season_, z in ((2, 7, stats.norm.ppf(0.975)), (3, m, stats.norm.ppf(0.9))):
            level, trend, season, q = last_state(ys, season_)
            ahead, _, _ = holt_winters(ys, season_, A, B, G, 17, mul=True)
            exact = ets_mam(level, trend, season, A, A * B, G if season_ > 1 else 0.0, q, 17)
            assert all(close(r[col], v + z * math.sqrt(w)) for r, v, w in zip(got[kind][45:], ahead, exact)), (kind, col)


def test_the_moments_are_those_of_paths_drawn_from_the_model():
    """200 000 paths of three seasons ahead with large errors (20 %): the standard deviation of each day within 1.5 %; Hyndman's
    approximation past the first season, (1 + gamma^2 q)^k, is up to a tenth short of them."""
    level, trend, season, q, h = 100.0, 1.0, [0.8, 1.3, 1.0, 0.7, 1.2], 0.04, 15
    rng = np.random.default_rng(22)
    lv, tr, seasons, out = np.full(200_000, level), np.full(200_000, trend), [np.full(200_000, s) for s in season], []
    for _ in range(h):
        e, s = rng.normal(0, math.sqrt(q), 200_000), seasons.pop(0)
        out.append(((lv + tr) * s * (1 + e)).std())
        seasons.append(s * (1 + G * e))
        lv, tr = (lv + tr) * (1 + A * e), tr + A * B * (lv + tr) * e
    exact = [math.sqrt(v) for v in ets_mam(level, trend, season, A, A * B, G, q, h)]
    assert all(d == pytest.approx(x, rel=0.015) for d, x in zip(out, exact)), list(zip(out, exact))


def test_the_interval_holds_the_value_as_often_as_it_says(con, backend):
    """300 series drawn from the model with its factors (the one that falls to 0 left out: a relative error has no meaning
    there), 140 days fitted: the 95 % interval of each of 12 days ahead holds the value about 95 times in 100 (93 to 97.5:
    the first state is a formula's, sigma is estimated)."""
    values = {f"s{i}": ys for i in range(300) if min(ys := drawn(7, 152, 500 + i, sd=0.01)) > 10}
    engine = load(con, backend, {k: ys[:140] for k, ys in values.items()}, "fmc_")
    got = run(engine, backend, {"lo": f"forecast_low(value, 12, winters_mul, {A}, {B}, {G})", "hi": f"forecast_high(value, 12, winters_mul, {A}, {B}, {G})"}, 140, 12)
    held = [r[2] <= values[k][(r[0] - DAY0).days] <= r[3] for k, rows in got.items() for r in rows[140:]]
    assert len(held) == 12 * len(values) > 3500 and 0.93 <= sum(held) / len(held) <= 0.975, sum(held) / len(held)


def test_no_bound_where_a_relative_error_has_no_meaning(con, backend):
    """A series that falls through 0 by its trend: a one-step forecast at or below 0 leaves the estimate, not its interval."""
    ys = [float(100 - 7 * i) for i in range(14)] + [1.0] * 7
    engine = load(con, backend, {"d": ys}, "fmn_")
    assert any(level + trend <= 0 for level, trend, *_ in (last_state(ys[:n], 7) for n in range(14, 21)))
    got = run(engine, backend, {"f": f"forecast(value, 2, winters_mul, {A}, {B}, {G})", "hi": f"forecast_high(value, 2, winters_mul, {A}, {B}, {G})"}, 21, 2)["d"]
    assert all(r[2] is not None and r[3] is None for r in got[21:]) and got[21][0] == DAY0 + dt.timedelta(days=21)
