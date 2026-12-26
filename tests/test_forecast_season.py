"""A season found in the data (docs/design/forecasts.md, "A season found"): forecast(x, n, M, ..., season, auto) for the
methods with a season. The length against a search by hand (numpy's least squares of every length, McQuarrie's corrected
Schwarz criterion), the forecasts against the recursions and regressions run by hand with that length; what it finds on
series drawn with a season, without one and on a walk."""
from __future__ import annotations

import datetime as dt
import math
import random
import re

import numpy as np
import pytest
from scipy import stats
from test_forecast_simple import DAY0, close, load, run

from maratus import QueryError


def lengths(ys: list[float | None], most: int) -> dict[int, float]:
    """The criterion of every length: n ln(SSE / spread around the mean) + n k ln n / (n - k - 2), SSE of the least squares
    of a slope and a level for each place in the season, k = m + 1 its parameters."""
    at = [(x, y) for x, y in enumerate(ys) if y is not None]
    n, out = len(at), {}
    x, y = np.array([p for p, _ in at], float), np.array([v for _, v in at], float)
    spread = ((y - y.mean()) ** 2).sum()
    for m in range(1, most + 1):
        if m > 1 and (3 * m > at[-1][0] - at[0][0] + 1 or len({int(p) % m for p in x}) < m) or n - m - 3 <= 0:
            continue
        design = np.column_stack([x - x.mean(), *((x % m == p).astype(float) for p in range(m))])
        rest = y - design @ np.linalg.lstsq(design, y, rcond=None)[0]
        out[m] = n * math.log(max(round(float(rest @ rest) / spread, 9), 1e-9)) + n * (m + 1) * math.log(n) / (n - m - 3)
    return out


def length(ys: list[float | None], most: int | None = None) -> int:
    found = lengths(ys, most or len(ys) // 3)
    return min(found, key=lambda m: (round(found[m], 9), m))


def test_ten_points_by_hand(con, backend):
    """1, 5, 9 three times and 1 again: the season is 3 (its fit leaves nothing: 10 ln 1e-9 + 10 * 4 ln 10 / 4 = -184.2; the
    line leaves all but 0.4 %, 2 leaves more than half), so 5, 9, 1 come next. A line of ten points has none: 11, 12, 13."""
    wave = [1.0, 5.0, 9.0] * 3 + [1.0]
    line = [float(i) for i in range(1, 11)]
    engine = load(con, backend, {"wave": wave, "line": line, "flat": [0.1 + 0.2] * 10}, "fsh_")
    got = run(engine, backend, {"s": "forecast(value, 4, snaive, season, auto)", "r": "forecast(value, 4, linear_season, season, auto)",
                                "w": "forecast(value, 4, winters, 0.5, 0.5, 0.5, season, auto)"}, 10, 4)
    assert length(wave) == 3 and close(lengths(wave, 3)[3], 10 * math.log(1e-9) + 10 * 4 * math.log(10) / 4)
    assert [close(r[2], v) and close(r[3], v) and close(r[4], v) for r, v in zip(got["wave"][10:], (5, 9, 1, 5))] == [True] * 4
    assert {tuple(r[5:8]) for r in got["wave"]} == {(3, 3, 3)} and {tuple(r[5:8]) for r in got["line"] + got["flat"]} == {(None,) * 3}
    # no season: the last value, the line, Holt's trend
    assert [close(r[2], 10) and close(r[3], v) and close(r[4], v) for r, v in zip(got["line"][10:], (11, 12, 13, 14))] == [True] * 4
    assert all(close(x, 0.3) for r in got["flat"][10:] for x in r[2:5])


def holt_winters(ys: list[float], m: int, a: float, b: float, g: float, n: int, mul: bool = False) -> tuple[list[float], float, int]:
    """The additive (multiplicative) seasons run by hand from the first two seasons; the estimates, the squared one-step
    errors added up and their number. m = 1: Holt's trend from the first two values."""
    if m == 1:
        level, trend, season, rest = ys[1], ys[1] - ys[0], [1.0 if mul else 0.0], ys[2:]
        g = 0.0
    else:
        level = sum(ys[:m]) / m
        trend, season, rest = (sum(ys[m:2 * m]) - sum(ys[:m])) / m ** 2, [y / level if mul else y - level for y in ys[:m]], ys[m:]
    sse = 0.0
    for y in rest:
        s, ahead = season[0], level + trend
        sse += (y - (ahead * s if mul else ahead + s)) ** 2
        new = a * (y / s if mul else y - s) + (1 - a) * ahead
        trend, level = b * (new - level) + (1 - b) * trend, new
        season = [*season[1:], g * (y / ahead if mul else y - ahead) + (1 - g) * s]
    out = [(level + h * trend) * season[(h - 1) % m] if mul else level + h * trend + season[(h - 1) % m] for h in range(1, n + 1)]
    return out, sse, len(rest)


def drawn(m: int, days: int, seed: int, noise: float = 1.0, trend: float = 0.3) -> list[float]:
    """days values: 100, a trend, a season of m drawn once, noise."""
    rnd = random.Random(seed)
    season = [rnd.uniform(-6, 6) for _ in range(m)]
    return [round(100 + trend * i + (season[i % m] if m > 1 else 0) + rnd.gauss(0, noise), 4) for i in range(days)]


# by day the grain's season is 7: none of these has it, except `week`
SERIES = {"five": drawn(5, 47, 1), "nine": drawn(9, 47, 2), "week": drawn(7, 47, 3), "none": drawn(1, 47, 4), "late": [None] * 11 + drawn(4, 36, 5)}


def test_the_length_is_the_criterions_and_the_forecasts_are_those_of_it(con, backend):
    """Five series beside each other, each with its own length (5, 9, 7, none, 4 in one that starts 11 days later): the
    regression, the seasonal naive value and Holt-Winters', with their bounds, each by hand with the length found."""
    engine = load(con, backend, SERIES, "fsl_")
    n = 12
    got = run(engine, backend, {
        "s": f"forecast(value, {n}, snaive, season, auto)", "sl": f"forecast_low(value, {n}, snaive, season, auto, 0.9)",
        "r": f"forecast(value, {n}, linear_season, season, auto)", "rh": f"forecast_high(value, {n}, linear_season, season, auto)",
        "w": f"forecast(value, {n}, winters, 0.3, 0.1, 0.2, season, auto)", "wh": f"forecast_high(value, {n}, winters, 0.3, 0.1, 0.2, season, auto)",
        "x": f"forecast(value, {n}, winters_mul, 0.3, 0.1, 0.2, season, auto)"}, 47, n)
    for kind, ys in SERIES.items():
        m = length(ys, 47 // 3)
        assert m == {"five": 5, "nine": 9, "week": 7, "none": 1, "late": 4}[kind]
        there = [y for y in ys if y is not None]
        at = np.array([i for i, y in enumerate(ys) if y is not None], float)
        y = np.array(there)
        design = np.column_stack([at, *((at % m == p).astype(float) for p in range(m))])
        fit = np.linalg.lstsq(design, y, rcond=None)[0]
        rest = y - design @ fit
        df = len(there) - m - 1
        season_steps = [b - a for a, b in zip(there, there[m:])]
        ahead, sse, count = holt_winters(there, m, 0.3, 0.1, 0.2, n)
        by_product, _, _ = holt_winters(there, m, 0.3, 0.1, 0.2, n, mul=True)
        for h, row in enumerate(got[kind][47:], 1):
            x = 46 + h
            new = np.array([x, *(float(x % m == p) for p in range(m))])
            half = stats.t.ppf(0.975, df) * math.sqrt(rest @ rest / df * (1 + new @ np.linalg.inv(design.T @ design) @ new))
            k = (h - 1) // m
            variance = 1 + (h - 1) * (0.09 + 0.3 * 0.03 * h + 0.03 ** 2 * h * (2 * h - 1) / 6) + (0.2 * k * (0.6 + 0.2 + 0.03 * m * (k + 1)) if m > 1 else 0)
            want = [there[-m:][(h - 1) % m],
                    there[-m:][(h - 1) % m] - stats.norm.ppf(0.95) * math.sqrt(sum(d * d for d in season_steps) / len(season_steps) * (k + 1)),
                    new @ fit, new @ fit + half, ahead[h - 1], ahead[h - 1] + stats.norm.ppf(0.975) * math.sqrt(sse / count * variance), by_product[h - 1]]
            assert all(close(g, w) for g, w in zip(row[2:9], want)), (kind, h, row, want)
        assert all(set(r[9:16]) == {m if m > 1 else None} for r in got[kind])


def test_factors_and_the_length_together_and_in_a_backtest(con, backend):
    """winters, auto, season, auto: the length first, then the grid with it (no gamma without a season); a backtest finds the
    length again on the periods it is fitted on: a season that shows only in the periods held out is not seen."""
    late_wave = [round(50 + random.Random(i).gauss(0, 1), 3) for i in range(24)] + [50.0, 90.0, 50.0, 90.0, 50.0, 90.0]
    series = {"wave": drawn(4, 30, 7), "none": drawn(1, 30, 8), "late": late_wave}
    engine = load(con, backend, series, "fsa_")
    got = run(engine, backend, {"w": "forecast(value, 2, winters, auto, season, auto)", "e": "backtest_mae(value, 6, snaive, season, auto)"}, 30, 2)
    for kind, ys in series.items():
        m = length(ys)
        best = None
        for a in range(1, 10):
            for b in range(1, 10):
                for g in range(1, 10 - a + 1):
                    ahead, sse, _ = holt_winters(ys, m, a / 10, b / 10, g / 10, 2)
                    if best is None or sse < best[0] * (1 - 1e-9):
                        best = (sse, ahead, (a / 10, b / 10, g / 10 if m > 1 else None))
        assert best is not None
        rows = got[kind]
        assert all(close(r[2], w) for r, w in zip(rows[30:], best[1])), (kind, rows[30:], best)
        assert all([x if x is None else round(x, 9) for x in r[4:7]] == list(best[2]) and r[7] == (m if m > 1 else None) for r in rows), (kind, rows[0], best, m)
        before = ys[:24]
        k = length(before)
        assert all(close(r[3], sum(abs(y - before[-k:][h % k]) for h, y in enumerate(ys[24:])) / 6) for r in rows)
    assert length(series["wave"]) == 4 and length(series["none"]) == 1 and length(late_wave[:24]) == 1


def test_what_it_finds():
    """The criterion by hand on 200 series each of 60 values: a season of 6 found as 6 in 94 of 100 (drawn at
    random, some are nearly one of 3 or 2; never 12), a season found in noise around a trend and in a random walk in at most
    10 of 100."""
    rnd = random.Random(22)
    seasons = [length(drawn(6, 60, 1000 + i, noise=1.5)) for i in range(200)]
    noise = [length([rnd.gauss(0, 1) + 0.05 * t for t in range(60)]) for _ in range(200)]
    walks = []
    for _ in range(200):
        x, ys = 0.0, []
        for _ in range(60):
            x += rnd.gauss(0, 1)
            ys.append(x)
        walks.append(length(ys))
    assert seasons.count(6) >= 185 and 12 not in seasons
    assert noise.count(1) >= 180 and walks.count(1) >= 180, (noise.count(1), walks.count(1))


def test_by_month_the_length_is_the_datas_not_twelve(con, backend):
    """26 months of 10, 20, 40, 15 over and over: the grain says 12 (its value of a year before), the data say 4; along a
    year, whose grain has no season, 6 years are needed."""
    months = [dt.date(2026 + i // 12, i % 12 + 1, 1) for i in range(26)]
    days: list[float | None] = [None] * ((months[-1] - DAY0).days + 28)
    for i, d in enumerate(months):
        days[(d - DAY0).days] = [10.0, 20.0, 40.0, 15.0][i % 4]
    engine = load(con, backend, {"m": days}, "fsm_")
    asked = {"formulas": {"f": "forecast(total, 3, snaive, season, auto)", "g": "forecast(total, 3, winters_mul, 0.5, 0.1, 0.1, season, auto)"},
             "measures": ["f", "g"], "by": ["month"], "period": ["2026-01-01", "2028-02-29"], "as_of": "2028-02-29"}
    c = engine.compile(asked)
    rows = backend.query(c.sql)
    assert [close(r[1], v) and close(r[2], v) for r, v in zip(rows[-3:], (40, 15, 10))] == [True] * 3 and {r[3:5] for r in rows} == {(4, 4)}
    with pytest.raises(QueryError, match="6 whole periods at least are fitted, and `period` holds 2"):
        engine.compile({**asked, "by": ["year"]})


@pytest.mark.parametrize("formula, message", [
    ("forecast(revenue, 3, holt, 0.5, 0.2, season, auto)", "the methods with a season are winters, winters_mul, snaive, linear_season"),
    ("forecast(revenue, 3, auto, season, auto)", "the methods with a season are winters, winters_mul, snaive, linear_season"),
    ("forecast(revenue, 3, snaive, season)", "season is followed by auto, its length found in the data"),
    ("forecast(revenue, 3, snaive, season, 4)", "season is followed by auto, its length found in the data"),
    ("backtest_mae(revenue, 8, snaive, season, auto)", "6 whole periods at least are fitted, and `period` holds 5"),
    ("forecast(revenue, 3, snaive, season, auto) - forecast(revenue, 3, winters, 0.1, 0.1, 0.1, season, auto)", "two forecasts whose factors are chosen"),
])
def test_refused(engine, formula, message):
    with pytest.raises(QueryError, match=re.escape(message)):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["week"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})
