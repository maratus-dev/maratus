"""What a forecast searches for beyond one method's grid (docs/design/forecasts.md): Croston's two factors chosen
("Croston's factors"), a backtest over several folds ("Folds"), the smoothing methods in the race of forecast(x, n, auto,
smoothing) ("The smoothing methods in the race"). Each against the search run by hand in Python, and against the numbers of
statsforecast 2.1.1 (Nixtla) for the same series, typed in."""
from __future__ import annotations

import datetime as dt
import itertools
import random
import re

import pytest
from test_forecast_auto import ORDER, by_hand
from test_forecast_simple import DAY0, close, load, run

from maratus import QueryError

# --- Croston's factors

HUNDREDTHS = [i / 100 for i in range(10, 31)]


def ses(xs: list[float], a: float) -> tuple[float, float]:
    """Simple smoothing: the last level and the squared one-step errors added up."""
    level, sse = xs[0], 0.0
    for x in xs[1:]:
        sse += (x - level) ** 2
        level = a * x + (1 - a) * level
    return level, sse


def chosen(xs: list[float]) -> float:
    """The factor of 0.10, 0.11, ..., 0.30 with the smallest sum (to 9 places of the largest), ties to the smallest."""
    top = max(ses(xs, a)[1] for a in HUNDREDTHS) or 1.0
    return min(HUNDREDTHS, key=lambda a: (round(ses(xs, a)[1] / top, 9), a))


# series mostly 0, and what statsforecast 2.1.1 forecasts for them: CrostonOptimized().fit(y).predict(1), whose golden
# section takes any factor from 0.1 to 0.3 (0.1160 for the periods of `inner`, 0.12 on the grid)
DEMAND: dict[str, tuple[list[float], float]] = {
    "ten": ([0, 0, 5, 0, 3, 0, 0, 0, 7, 2], 1.6796012815949208),
    "mix": ([0, 3, 0, 0, 4, 2, 0, 0, 0, 6, 5, 0, 9, 0, 8, 0, 0, 7, 12, 0, 0, 0, 0, 10], 3.7386577460058925),
    "inner": ([0, 4, 0, 0, 6, 0, 5, 0, 0, 0, 0, 5.5, 0, 6, 7, 0, 0, 5, 0, 0, 6.5, 0, 0, 6, 0], 2.3865617019895375),
}


@pytest.mark.parametrize("kind", DEMAND)
def test_croston_chooses_a_factor_for_the_values_and_one_for_the_periods(con, backend, kind):
    """The values other than 0 and the periods between them, each smoothed with the factor of its own smallest squared
    errors, in the columns alpha and beta; their ratio carried flat, times 1 - beta / 2 with Syntetos and Boylan's
    correction (of the smoothing of the periods). By hand, and statsforecast's number: to 9 places where its search ends on
    a bound of the range, to half a percent where it ends inside, between two factors of the grid."""
    ys, theirs = DEMAND[kind]
    n = len(ys)
    engine = load(con, backend, {"d": list(ys)}, f"fq{kind[0]}_")
    got = run(engine, backend, {"c": "forecast(total, 2, croston, auto)", "s": "forecast(total, 2, croston_sba, auto)"}, n, 2, "total")["d"]
    places = [t for t, y in enumerate(ys, 1) if y]
    sizes, gaps = [y for y in ys if y], [b - a for a, b in zip([0, *places], places)]
    a, b = chosen(sizes), chosen([float(g) for g in gaps])
    want = ses(sizes, a)[0] / ses([float(g) for g in gaps], b)[0]
    if kind == "ten":           # by hand: levels 5, 4.8, 5.02, 4.718 of the values, 3, 2.9, 3.01, 2.809 of the periods 3, 2, 4, 1
        assert (a, b) == (0.1, 0.1) and close(want, 4.718 / 2.809)
    assert want == pytest.approx(theirs, rel=5e-3 if kind == "inner" else 1e-9)
    assert (kind == "inner") == (b == 0.12) and (kind == "ten") == (a == b)
    for row in got[n:]:
        assert close(row[2], want) and close(row[3], want * (1 - b / 2)), row
    assert all(close(row[2], y) for row, y in zip(got, ys))
    assert all([close(x, w) for x, w in zip(row[4:8], (a, b, a, b))] == [True] * 4 for row in got)      # c__alpha, c__beta, s__alpha, s__beta


def test_a_series_without_a_value_above_0_has_no_estimate(con, backend):
    engine = load(con, backend, {"none": [0.0] * 8, "one": [0.0, 0.0, 6.0, 0.0, 0.0, 0.0, 0.0, 0.0]}, "fqz_")
    got = run(engine, backend, {"c": "forecast(total, 1, croston, auto)"}, 8, 1, "total")
    assert got["none"][8][2] is None and got["none"][8][3] is None           # nothing smoothed, no factor
    assert close(got["one"][8][2], 6 / 3) and close(got["one"][8][3], 0.1)    # one value, one period of 3: ties to the smallest


# --- folds

TREND = [10.0, 12.0, 11.0, 15.0, 14.0, 16.0, 18.0, 17.0, 21.0, 20.0, 24.0, 23.0, 22.0, 27.0, 25.0]
# statsforecast 2.1.1, cross_validation(h=3, step_size=3, n_windows=3) on TREND: the mean over its cutoffs (6, 9, 12) of
# each window's mean absolute error, and of its mean |error / value|
WINDOWS = {"naive": (2.3333333333333335, 0.10484323266221533), "drift": (1.5237373737373738, 0.07073553549392501),
           "smooth, 0.4": (3.826970844728889, 0.1743585004194825), "croston, 0.1": (8.212733828248888, 0.3718005814711703)}


@pytest.mark.parametrize("method", WINDOWS)
def test_folds_are_statsforecast_windows_side_by_side(con, backend, method):
    """backtest_mae(x, 3, M, folds, 3) on 15 days: days 7-9 forecast from days 1-6, 10-12 from 1-9, 13-15 from 1-12; the
    three errors averaged. statsforecast's numbers for the same windows."""
    engine = load(con, backend, {"w": TREND}, "fqw_")
    got = run(engine, backend, {"ae": f"backtest_mae(value, 3, {method}, folds, 3)", "pe": f"backtest_mape(value, 3, {method}, folds, 3)",
                                "one": f"backtest_mape(value, 3, {method})"}, 15, 0)["w"]
    mae, mape = WINDOWS[method]
    assert len(got) == 15 and all(close(r[2], mae) and close(r[3], mape) for r in got), (got[0], mae, mape)
    assert not close(got[0][4], mape)                      # one fold is another number


def test_mase_of_folds_scales_each_fold_by_its_own_part_and_a_grid_is_searched_again(con, backend):
    """MASE of each fold over the mean absolute step of the days it is fitted on; the factor of simple smoothing chosen
    again in each fold; a series that starts later, with nothing to fit in the first fold, has no error (two folds would
    read as three)."""
    late = [None] * 7 + TREND[7:]
    engine = load(con, backend, {"w": TREND, "late": late}, "fqm_")
    got = run(engine, backend, {"se": "backtest_mase(value, 3, naive, folds, 3)", "sm": "backtest_mae(value, 3, smooth, auto, folds, 2)"}, 15, 0)
    folds = [(TREND[:c], TREND[c:c + 3]) for c in (6, 9, 12)]
    mase = [sum(abs(y - f[-1]) for y in held) / 3 / (sum(abs(b - a) for a, b in itertools.pairwise(f)) / (len(f) - 1)) for f, held in folds]
    assert all(close(r[2], sum(mase) / 3) for r in got["w"])
    errors = []
    for f, held in folds[1:]:
        top = max(ses(f, i / 10)[1] for i in range(1, 10))
        level = ses(f, min((i / 10 for i in range(1, 10)), key=lambda a: (round(ses(f, a)[1] / top, 9), a)))[0]
        errors.append(sum(abs(y - level) for y in held) / 3)
    assert all(close(r[3], sum(errors) / 2) for r in got["w"])
    assert all(r[2] is None and r[3] is not None for r in got["late"])


def test_the_note_names_the_folds(engine):
    c = engine.compile({"formulas": {"f": "backtest_mae(revenue, 3, drift, folds, 4)"}, "measures": ["f"], "by": ["week"],
                        "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})
    said = next(str(n) for n in c.notes if n.code == "BACKTEST")
    assert "the 3 periods of week from 2026-03-16 to 2026-04-05 held out" in said and "the average of 4 folds: the 12 periods before" in said, said


# --- the smoothing methods in the race

SMOOTHING = ("smooth", "holt", "damped", "winters")
M = 7


def smoothed(method: str, ys: list[float], n: int) -> tuple[list[float], tuple[float, ...]] | None:
    """The n estimates of a smoothing method with the factors of its grid's smallest squared one-step errors, and those
    factors: the recursion of each (Hyndman and Athanasopoulos' component form) run for every set."""
    tenths = [i / 10 for i in range(1, 10)]
    best = None
    if len(ys) < {"smooth": 1, "winters": 2 * M}.get(method, 2):
        return None
    sets = {"smooth": [(a,) for a in tenths], "holt": [(a, b) for a in tenths for b in tenths],
            "damped": [(a, b, p) for a in tenths for b in tenths for p in (0.8, 0.85, 0.9, 0.95, 0.98)],
            "winters": [(a, b, g) for a in tenths for b in tenths for g in tenths if a + g <= 1 + 1e-12]}[method]
    results = []
    for f in sets:
        a, b, c = (*f, 0.0, 0.0)[:3]
        phi, season = (c if method == "damped" else 1.0), [0.0] * M
        if method == "smooth":
            level, trend, start = ys[0], 0.0, 1
        elif method == "winters":
            level = sum(ys[:M]) / M
            trend, start, season = (sum(ys[M:2 * M]) - sum(ys[:M])) / M ** 2, M, [y - level for y in ys[:M]]
        else:
            level, trend, start = ys[1], ys[1] - ys[0], 2
        sse = 0.0
        for y in ys[start:]:
            s = season[0] if method == "winters" else 0.0
            ahead = level + phi * trend
            sse += (y - ahead - s) ** 2
            new = a * (y - s) + (1 - a) * ahead
            trend = 0.0 if method == "smooth" else b * (new - level) + (1 - b) * phi * trend
            level = new
            season = [*season[1:], c * (y - ahead) + (1 - c) * s]
        weights = [sum(phi ** j for j in range(1, h + 1)) for h in range(1, n + 1)]
        results.append((sse, f, [level + w * trend + (season[(h - 1) % M] if method == "winters" else 0.0) for h, w in enumerate(weights, 1)]))
    top = max(r[0] for r in results) or 1.0
    best = min(results, key=lambda r: (round(r[0] / top, 9), r[1]))
    return best[2], best[1]


def wide_race(ys: list[float], n: int, held: int) -> tuple[str, list[float], tuple[float, ...]]:
    """The method of the ten with the smallest mean absolute error on the last `held` values, ties to the first named;
    its n estimates fitted on all, and its factors."""
    scale, kept, scores = max(map(abs, ys)), ys[-held:], []
    for k, method in enumerate((*ORDER, *SMOOTHING)):
        part = ys[:-held]
        if method in ORDER:
            back = [by_hand(method, part, h) for h in range(1, held + 1)]
            back = None if any(b is None for b in back) else back
        else:
            back = (smoothed(method, part, held) or (None,))[0]
        if back is not None:
            scores.append((round(sum(abs(y - e) for y, e in zip(kept, back)) / held / scale, 9), k, method))
    won = min(scores)[2]
    if won in ORDER:
        return won, [by_hand(won, ys, h) for h in range(1, n + 1)], ()
    return won, *smoothed(won, ys, n)


def drawn(kind: str, seed: int) -> list[float]:
    """28 days drawn from the model behind a smoothing method."""
    rnd = random.Random(seed)
    level, trend, season, out = 100.0, 0.0 if kind == "smooth" else 3.0, [9, -6, 2, 14, -11, 4, -12] if kind == "winters" else [0] * 7, []
    for t in range(28):
        e = rnd.gauss(0, 4)
        out.append(round(level + trend + season[t % 7] + e, 3))
        phi = 0.85 if kind == "damped" else 1.0
        level, trend = level + phi * trend + 0.5 * e, phi * trend + (0.0 if kind == "smooth" else 0.2 * e)
    return out


SEEDS = {"smooth": 8, "holt": 1, "damped": 8, "winters": 0}


def test_each_smoothing_method_wins_on_its_series(con, backend):
    """Four series drawn from the models of the four methods (the seeds taken so that each wins its own by hand): the method,
    its factors and its forecast are those of the race by hand; without the word the same series go to one of the six
    methods without a search."""
    series = {k: drawn(k, seed) for k, seed in SEEDS.items()}
    engine = load(con, backend, {**series, "flat": [5.0] * 28}, "fqr_")
    got = run(engine, backend, {"w": "forecast(value, 3, auto, smoothing)", "p": "forecast(value, 3, auto)"}, 28, 3)
    for kind, ys in series.items():
        won, ahead, factors = wide_race(ys, 3, 3)
        assert won == kind, (kind, won)
        for h, r in enumerate(got[kind][28:]):
            assert r[4] == kind and close(r[2], ahead[h]), (kind, r, ahead)
            a, b, g, phi = r[5:9]
            shown = {"smooth": (a,), "holt": (a, b), "damped": (a, b, phi), "winters": (a, b, g)}[kind]
            assert [close(x, f) for x, f in zip(shown, factors)] == [True] * len(factors), (kind, r, factors)
            assert sum(x is not None for x in (a, b, g, phi)) == len(factors) and r[9] in ORDER
    assert got["flat"][0][4] == "naive" and got["flat"][0][5:9] == [None] * 4               # a tie: the one named first, no factors


def test_the_bound_of_the_race_is_that_of_the_method_chosen(con, backend):
    """forecast_high(x, n, auto, smoothing) on the series Holt's trend wins is forecast_high(x, n, holt, auto) of it."""
    ys = drawn("holt", SEEDS["holt"])
    engine = load(con, backend, {"holt": ys}, "fqb_")
    got = run(engine, backend, {"w": "forecast_high(value, 3, auto, smoothing, 0.9)", "h": "forecast_high(value, 3, holt, auto, 0.9)"}, 28, 3)["holt"]
    assert all(close(r[2], r[3]) and r[2] is not None and r[4] == "holt" for r in got[28:]) and all(r[2] is None for r in got[:28])


@pytest.mark.parametrize("formula, message", [
    ("backtest_mae(revenue, 3, naive, folds, 1)", "k the folds, a whole number from 2 to 20"),
    ("backtest_mae(revenue, 3, naive, folds, 40)", "k the folds, a whole number from 2 to 20"),
    ("backtest_mae(revenue, 3, naive, folds, 5)", "holds out 15 whole periods of week and fits the first fold on those before them: `period` holds 13"),
    ("forecast(revenue, 3, naive, folds, 2)", "n the periods ahead"),
    ("forecast(revenue, 3, holt, smoothing)", "n the periods ahead"),
    ("forecast_low(revenue, 3, croston, auto)", "no prediction interval for Croston's method"),
    ("backtest_mase(revenue, 3, auto, smoothing)", "chooses the method by a backtest already"),
])
def test_refused(engine, formula, message):
    with pytest.raises(QueryError, match=re.escape(message)):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["week"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})


def test_a_fold_moves_back_from_the_last_day_of_data(con, backend):
    """Days held out by a date of the request: the same folds whatever as_of adds after the last whole day."""
    engine = load(con, backend, {"w": TREND}, "fqd_")
    last = DAY0 + dt.timedelta(days=14)
    c = engine.compile({"formulas": {"f": "backtest_mae(value, 3, naive, folds, 3)"}, "measures": ["f"], "by": ["day", "kind"],
                        "period": [str(DAY0), str(last)], "as_of": str(last + dt.timedelta(days=20))})
    assert all(close(r[2], WINDOWS["naive"][0]) for r in backend.query(c.sql))
