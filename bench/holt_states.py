"""Holt and Holt-Winters initial states: heuristic against least-squares, a measurement
("Holt and Holt-Winters with estimated initial states (Hyndman et al. 2008), not the first two values").

Independent of the engine: the recursions, the least-squares fits and the interval variances are written here from
Hyndman, Koehler, Ord and Snyder (2008) and run on series drawn from the models. For series of 8, 12, 24 and 60 points
it compares the heuristic first state of the engine with least-squares initial states (the one-step errors affine in
the initial state, solved with a normal equation), by coverage and mean width of the 80 % and 95 % prediction intervals
and by mean absolute error. The interval variance is Hyndman's closed form and the quantile is the normal quantile, as
the engine's smoothing intervals; sigma^2 is the sum of the squared residuals over their number less the free initial
states (less the smoothing factors too with --factors-estimated).

    .venv/bin/python bench/holt_states.py [--series 400] [--ahead 12] [--seed 20261222] [--factors-estimated]
"""
from __future__ import annotations

import argparse
import math
import random
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

Z80 = 1.2815515655446004
Z95 = 1.959963984540054
LENGTHS = (8, 12, 24, 60)
SEASON = 7
NOISE = 4.0


@dataclass(frozen=True, slots=True)
class Spec:
    """The model a series is drawn from (innovations form): alpha, beta (alpha times Holt's beta, 0 without a trend),
    phi (1 for Holt), gamma (0 without a season), m (0 without a season), sigma, the initial level and trend, the
    seasonal pattern (summing to 0)."""
    name: str
    alpha: float
    beta: float
    phi: float
    gamma: float
    m: int
    sigma: float = NOISE
    level: float = 100.0
    trend: float = 0.5
    season: tuple[float, ...] = ()


SPECS = (
    Spec("smooth", 0.3, 0.0, 1.0, 0.0, 0, trend=0.0),
    Spec("holt", 0.4, 0.12, 1.0, 0.0, 0),
    Spec("damped", 0.4, 0.12, 0.9, 0.0, 0),
    Spec("winters", 0.4, 0.12, 1.0, 0.2, SEASON, season=(10.0, 6.0, 2.0, -2.0, -6.0, -10.0, 0.0)),
)
FACTORS = {"smooth": 1, "holt": 2, "damped": 2, "winters": 3}


def simulate(rnd: random.Random, spec: Spec, n: int) -> list[float]:
    """A series from the innovations form: y_t = forecast from the states before it plus e_t; the states update with e_t."""
    level, trend = spec.level, spec.trend
    seasons = list(spec.season) + [0.0] * (spec.m - len(spec.season))
    out: list[float] = []
    for _ in range(n):
        e = rnd.gauss(0.0, spec.sigma)
        base = level + spec.phi * trend
        out.append(base + (seasons[0] if spec.m else 0.0) + e)
        level = base + spec.alpha * e
        trend = spec.phi * trend + spec.beta * e
        if spec.m:
            seasons = seasons[1:] + [seasons[0] + spec.gamma * e]
    return out


def variance(spec: Spec, h: int) -> float:
    """The variance of the h-step error over sigma^2: Hyndman's closed forms (smooth, Holt, damped, additive seasons)."""
    a, b, g, m, phi = spec.alpha, spec.beta, spec.gamma, spec.m, spec.phi

    def trend_term() -> float:
        return a * a + a * b * h + b * b * h * (2 * h - 1) / 6

    if spec.name == "smooth":
        return 1.0 + a * a * (h - 1)
    if spec.name == "holt":
        return 1.0 + (h - 1) * trend_term()
    if spec.name == "damped":
        return 1.0 + sum((a + b * sum(phi ** i for i in range(1, j + 1))) ** 2 for j in range(1, h))
    if spec.name == "winters":
        k = (h - 1) // m
        return 1.0 + (h - 1) * trend_term() + g * k * (2 * a + g + b * m * (k + 1))
    raise ValueError(spec.name)


def phi_sum(phi: float, h: int) -> float:
    return sum(phi ** j for j in range(1, h + 1))


def forecast_value(spec: Spec, state: tuple[float, float, list[float]], h: int) -> float:
    """The h-th period forecast from the last state (level, trend, seasons oldest first)."""
    level, trend, seasons = state
    if spec.name == "smooth":
        return level
    if spec.name == "holt":
        return level + h * trend
    if spec.name == "damped":
        return level + phi_sum(spec.phi, h) * trend
    if spec.name == "winters":
        return level + h * trend + seasons[(h - 1) % spec.m]
    raise ValueError(spec.name)


def _run(spec: Spec, y: list[float], level: float, trend: float, seasons: list[float]) -> tuple[list[float], list[float], tuple[float, float, list[float]]]:
    """Run the recursion over y from an initial state: one-step forecasts, errors and the last state."""
    s = list(seasons)
    forecasts: list[float] = []
    errors: list[float] = []
    for value in y:
        if spec.name == "smooth":
            f = level
        elif spec.name == "holt":
            f = level + trend
        elif spec.name == "damped":
            f = level + spec.phi * trend
        elif spec.name == "winters":
            f = level + trend + s[0]
        else:
            raise ValueError(spec.name)
        e = value - f
        forecasts.append(f)
        errors.append(e)
        if spec.name == "smooth":
            level = level + spec.alpha * e
        elif spec.name in ("holt", "damped"):
            level = f + spec.alpha * e
            trend = spec.phi * trend + spec.beta * e
        else:
            level = level + trend + spec.alpha * e
            trend = trend + spec.beta * e
            s = s[1:] + [s[0] + spec.gamma * e]
    return forecasts, errors, (level, trend, s)


def heuristic(spec: Spec, y: list[float]) -> tuple[tuple[float, float, list[float]], float, int]:
    """The engine's current simple initialisation, the last state, the squared one-step errors and their number."""
    t = len(y)
    if spec.name == "smooth":
        level = y[0]
        sse = 0.0
        count = 0
        for j in range(1, t):
            e = y[j] - level
            sse += e * e
            count += 1
            level = level + spec.alpha * e
        return (level, 0.0, []), sse, count
    if spec.name in ("holt", "damped"):
        level, trend = y[1], y[1] - y[0]
        sse = 0.0
        count = 0
        for j in range(2, t):
            f = level + spec.phi * trend
            e = y[j] - f
            sse += e * e
            count += 1
            level = f + spec.alpha * e
            trend = spec.phi * trend + spec.beta * e
        return (level, trend, []), sse, count
    if spec.name == "winters":
        m = spec.m
        if t < 2 * m:
            raise ValueError("fewer than two seasons")
        level = sum(y[:m]) / m
        trend = (sum(y[m:2 * m]) - sum(y[:m])) / (m * m)
        seasons = [y[j] - level for j in range(m)]
        sse = 0.0
        count = 0
        for j in range(m, t):
            f = level + trend + seasons[0]
            e = y[j] - f
            sse += e * e
            count += 1
            level = level + trend + spec.alpha * e
            trend = trend + spec.beta * e
            seasons = seasons[1:] + [seasons[0] + spec.gamma * e]
        return (level, trend, seasons), sse, count
    raise ValueError(spec.name)


def estimated(spec: Spec, y: list[float], factors_estimated: bool) -> tuple[tuple[float, float, list[float]], float, int]:
    """Least-squares initial states for the factors given: the last state, the squared residuals and their degrees of
    freedom. The state at time 0 is the level, the trend and m seasonal slots summing to 0 (m - 1 free)."""
    t = len(y)
    m = spec.m
    size = 1 + (1 if spec.name != "smooth" else 0) + (m - 1 if spec.name == "winters" else 0)
    basis_states: list[tuple[float, float, list[float]]] = [(1.0, 0.0, [0.0] * m)]
    if spec.name != "smooth":
        basis_states.append((0.0, 1.0, [0.0] * m))
    if spec.name == "winters":
        for j in range(m - 1):
            slots = [0.0] * m
            slots[j] = 1.0
            slots[m - 1] = -1.0
            basis_states.append((0.0, 0.0, slots))
    f0, _, _ = _run(spec, y, 0.0, 0.0, [0.0] * m)
    b = np.array([y[j] - f0[j] for j in range(t)], dtype=float)
    columns: list[NDArray[np.float64]] = []
    for level, trend, slots in basis_states:
        forecasts, _, _ = _run(spec, [0.0] * t, level, trend, slots)
        columns.append(np.array(forecasts, dtype=float))
    design = np.column_stack(columns)
    coef, *_ = np.linalg.lstsq(design, b, rcond=None)
    x0 = float(coef[0])
    x1 = float(coef[1]) if spec.name != "smooth" else 0.0
    slots = [0.0] * m
    if spec.name == "winters":
        for j in range(m - 1):
            value = float(coef[2 + j])
            slots[j] += value
            slots[m - 1] -= value
    _, errors, state = _run(spec, y, x0, x1, slots)
    sse = sum(e * e for e in errors)
    k = FACTORS[spec.name] if factors_estimated else 0
    return state, sse, t - size - k


def run(n_series: int, ahead: int, seed: int, factors_estimated: bool) -> dict[tuple[str, int, str], dict[str, float]]:
    rnd = random.Random(seed)
    results: dict[tuple[str, int, str], dict[str, float]] = {}
    for spec in SPECS:
        for length in LENGTHS:
            for mode in ("now", "estimated"):
                results[(spec.name, length, mode)] = {"n": 0.0, "c80": 0.0, "c95": 0.0, "w80": 0.0, "w95": 0.0, "mae": 0.0}
            for _ in range(n_series):
                series = simulate(rnd, spec, length + ahead)
                train, future = series[:length], series[length:]
                for mode in ("now", "estimated"):
                    if mode == "now":
                        if spec.name == "winters" and length < 2 * spec.m:
                            continue
                        state, sse, df = heuristic(spec, train)
                    else:
                        if spec.name == "winters" and length <= spec.m + 1:
                            continue
                        state, sse, df = estimated(spec, train, factors_estimated)
                        if df <= 0:
                            continue
                    stats = results[(spec.name, length, mode)]
                    stats["n"] += 1
                    sigma2 = sse / df if df > 0 else 0.0
                    for h in range(1, ahead + 1):
                        value = forecast_value(spec, state, h)
                        actual = future[h - 1]
                        stats["mae"] += abs(value - actual)
                        sd = math.sqrt(sigma2 * variance(spec, h))
                        lo80, hi80 = value - Z80 * sd, value + Z80 * sd
                        lo95, hi95 = value - Z95 * sd, value + Z95 * sd
                        stats["w80"] += hi80 - lo80
                        stats["w95"] += hi95 - lo95
                        stats["c80"] += float(lo80 <= actual <= hi80)
                        stats["c95"] += float(lo95 <= actual <= hi95)
    for stats in results.values():
        n = stats["n"]
        if n:
            total = n * ahead
            for key in ("c80", "c95", "w80", "w95", "mae"):
                stats[key] /= total
    return results


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--series", type=int, default=400)
    ap.add_argument("--ahead", type=int, default=12)
    ap.add_argument("--seed", type=int, default=20261222)
    ap.add_argument("--factors-estimated", action="store_true")
    args = ap.parse_args()
    res = run(args.series, args.ahead, args.seed, args.factors_estimated)
    print(f"series per cell: {args.series}; ahead: {args.ahead}; factors estimated: {args.factors_estimated}")
    print("| method | T | initial states | n | cover80 | cover95 | width80 | width95 | MAE |")
    print("|---|---|---|---|---|---|---|---|---|")
    for spec in SPECS:
        for length in LENGTHS:
            for mode in ("now", "estimated"):
                s = res[(spec.name, length, mode)]
                if not s["n"]:
                    print(f"| {spec.name} | {length} | {mode} | 0 | | | | | |")
                else:
                    print(f"| {spec.name} | {length} | {mode} | {int(s['n'])} | {s['c80'] * 100:.1f}% | {s['c95'] * 100:.1f}% | "
                          f"{s['w80']:.1f} | {s['w95']:.1f} | {s['mae']:.2f} |")


if __name__ == "__main__":
    main()
