"""The method chosen for each series (docs/design/forecasts.md, "The method chosen for each series"): forecast(x, n,
auto) holds out the last h whole periods (n, at most half of them), fits each candidate (naive, snaive, drift, linear,
log_linear, linear_season) on the periods before, and forecasts with the one whose mean absolute error on them is the
smallest, fitted again on all. Against the race run by hand in Python (numpy's least squares, SciPy's t), on series made
so that each candidate wins once; ties, a candidate that cannot run, the interval of the one chosen."""
from __future__ import annotations

import datetime as dt
import math
import re

import numpy as np
import pytest
import yaml
from scipy import stats
from test_forecast_simple import DAY0, SIM, close, load, run

from maratus import Engine, QueryError, build

ORDER = ("naive", "snaive", "drift", "linear", "log_linear", "linear_season")
M = 7          # a day's season: the days of a week


def by_hand(method: str, fitted: list[float | None], h: int) -> float | None:
    """The estimate h periods after the last period fitted (fitted: every period in order, None where empty), as the
    textbook states it (fpp3 5.2, 7.4, 7.7)."""
    pts = [(t, y) for t, y in enumerate(fitted, 1) if y is not None]
    T = len(fitted)
    match method:
        case "naive":
            return pts[-1][1] if pts else None
        case "snaive":
            return fitted[T - M + (h - 1) % M] if T >= M else None
        case "drift":
            if len(pts) < 2:
                return None
            (t1, y1), (tl, yl) = pts[0], pts[-1]
            return yl + (yl - y1) / (tl - t1) * (T + h - tl)
        case "linear" | "log_linear":
            if len(pts) < 2 or (method == "log_linear" and any(y <= 0 for _, y in pts)):
                return None
            ys = [math.log(y) if method == "log_linear" else y for _, y in pts]
            slope, level = np.polyfit([t for t, _ in pts], ys, 1)
            line = level + slope * (T + h)
            return math.exp(line) if method == "log_linear" else line
        case "linear_season":       # one slope, a level for each day of the week (seasonal dummy variables)
            rows = [[t, *(1.0 if (t - 1) % M == p else 0.0 for p in range(M))] for t, _ in pts]
            beta = np.linalg.lstsq(np.array(rows), np.array([y for _, y in pts]), rcond=None)[0]
            x0 = T + h
            return float(beta[0] * x0 + beta[1 + (x0 - 1) % M])
    raise AssertionError(method)


def race(ys: list[float | None], n: int, held: int, out: tuple[str, ...] = ()) -> tuple[str | None, list[float | None]]:
    """The method chosen and its n estimates, by hand: each candidate fitted on all but the last `held` values, its
    estimates of those against them (mean absolute error over the largest absolute value, 9 places), the first of the
    smallest; one whose estimate is empty in a value held out or in a period forecast leaves."""
    part, kept = ys[:-held], [(h, y) for h, y in enumerate(ys[-held:], 1) if y is not None]
    scale = max(abs(y) for y in ys if y is not None) or 1.0
    scores = []
    for k, method in enumerate(ORDER):
        if method in out:
            continue
        back = [by_hand(method, part, h) for h, _ in kept]
        ahead = [by_hand(method, ys, h) for h in range(1, n + 1)]
        if not kept or any(e is None for e in back) or any(e is None for e in ahead):
            continue
        scores.append((round(sum(abs(y - e) for (_, y), e in zip(kept, back)) / len(kept) / scale, 9), k))
    if not scores:
        return None, [None] * n
    won = ORDER[min(scores)[1]]
    return won, [by_hand(won, ys, h) for h in range(1, n + 1)]


T = 24                                     # days fitted: 3 held out, 21 before them (three weeks: every candidate runs)
LINE = [2.0 * t for t in range(1, T + 1)]
WEEK = [3.0, 9.0, 4.0, 4.0, 5.0, 12.0, 2.0]
SERIES: dict[str, list[float | None]] = {
    # level at the end: the last value is right, every other candidate misses
    "naive": [20.0, 26.0, 21.0, 30.0, 24.0, 33.0, 28.0, 39.0, 31.0, 44.0, 38.0, 47.0, 41.0, 52.0, 46.0, 55.0, 49.0, 53.0, 51.0, 50.0, 50.0,
              50.0, 50.0, 50.0],
    # the last week again, earlier weeks at other levels (no line through them)
    "snaive": [w + lift for lift in (0.0, 10.0, 3.0) for w in WEEK] + [WEEK[0] + 3.0, WEEK[1] + 3.0, WEEK[2] + 3.0],
    # a line whose first and last values are on it, the middle noisy: the line through those two is right, least squares is not
    "drift": [v + (0.0 if t in (0, 20) or t > 20 else (3.0 if t % 3 == 0 else -1.0)) for t, v in enumerate(LINE)],
    # a line plus noise its least squares cannot see (a second difference: sum 0, sum t times it 0), the first value off it
    "linear": [v + {0: 4.0, 1: -8.0, 2: 4.0, 9: -3.0, 10: 6.0, 11: -3.0}.get(t, 0.0) for t, v in enumerate(LINE)],
    # a constant rate of growth
    "log_linear": [10.0 * 1.1 ** t for t in range(1, T + 1)],
    # a slope plus the days of the week
    "linear_season": [0.5 * t + WEEK[(t - 1) % M] for t in range(1, T + 1)],
}


def test_each_candidate_wins_on_its_series(con, backend):
    """Each series is made for one candidate, whose error on the 3 days held out is 0 (to 9 places) and the others'
    not; its forecast of the 3 days after, fitted on all 24, and its name in the column `fc__method`."""
    engine = load(con, backend, SERIES, "fau_")
    got = run(engine, backend, {"fc": "forecast(value, 3, auto)"}, T, 3)
    for kind, ys in SERIES.items():
        won, ahead = race(ys, 3, 3)
        assert won == kind, (kind, won)
        rows = got[kind]
        assert [r[3] for r in rows] == [kind] * (T + 3)                       # on every row of the series
        assert all(close(r[2], y) for r, y in zip(rows[:T], ys)) and [r[4] for r in rows] == [False] * T + [True] * 3
        assert all(close(r[2], e) for r, e in zip(rows[T:], ahead)), (kind, rows[T:], ahead)


def test_a_tie_goes_to_the_simpler(con, backend):
    """A flat series: every candidate's error is 0 (to 9 places: the lines' last bits are not), naive is named first."""
    engine = load(con, backend, {"flat": [7.0] * T}, "fat_")
    rows = run(engine, backend, {"fc": "forecast(value, 2, auto)"}, T, 2)["flat"]
    assert {r[3] for r in rows} == {"naive"} and all(close(r[2], 7.0) for r in rows)


def test_a_candidate_that_cannot_run_on_a_series_leaves_it(con, backend):
    """The days of the week with one empty day in the last week fitted: the seasonal naive estimate of its day is empty,
    so it leaves the race (it would win, as the line with seasons ties it) and the line with seasons, which skips the gap,
    wins; a value at 0 leaves the line of the logarithm out of a growth that is otherwise its own."""
    weekly: list[float | None] = [WEEK[(t - 1) % M] for t in range(1, T + 1)]
    weekly[T - 5] = None
    growth: list[float | None] = [10.0 * 1.1 ** t for t in range(1, T + 1)]
    growth[3] = 0.0
    engine = load(con, backend, {"weekly": weekly, "growth": growth}, "fal_")
    got = run(engine, backend, {"fc": "forecast(value, 3, auto)"}, T, 3)
    for kind, ys in (("weekly", weekly), ("growth", growth)):
        won, ahead = race(ys, 3, 3)
        rows = got[kind]
        assert won not in ("snaive", "log_linear") and {r[3] for r in rows} == {won}, (kind, won, rows[0])
        assert all(close(r[2], e) for r, e in zip(rows[T:], ahead)), (kind, rows[T:], ahead)
    assert got["weekly"][0][3] == "linear_season" and got["growth"][0][3] == "drift"
    assert [by_hand("snaive", weekly[:-3], h) for h in (1, 2, 3)] == weekly[-3:] and by_hand("snaive", weekly, 3) is None   # it ties, named first


def test_periods_held_out_at_most_half_and_seasons_left_out(con, backend):
    """n of 12 over 15 days: 7 held out (half of 15), 8 before them: the line with seasons needs 14 and leaves every
    series (the note says why), the seasonal naive method keeps its one week."""
    engine = load(con, backend, {"linear": SERIES["linear"][:15]}, "fah_")
    last = DAY0 + dt.timedelta(days=14)
    c = engine.compile({"formulas": {"fc": "forecast(value, 12, auto)"}, "measures": ["fc"], "by": ["day", "kind"], "as_of": str(last),
                        "period": [str(DAY0), str(last)]})
    note = next(str(n) for n in c.notes if n.code == "FORECAST" and "auto" in n)
    assert "the 7 periods from 2026-01-09 to 2026-01-15, held out" in note, note
    assert "among naive, snaive, drift, linear, log_linear; linear_season left out: its season of 7 periods needs 14 whole periods fitted, and 8" in note
    rows = [r for r in backend.query(c.sql)]
    won, ahead = race(SERIES["linear"][:15], 12, 7, out=("linear_season",))
    assert {r[3] for r in rows} == {won} and all(close(r[2], e) for r, e in zip(rows[15:], ahead)), (won, rows[15:], ahead)


def test_the_interval_is_that_of_the_method_chosen(con, backend):
    """forecast_high(x, n, auto, 0.9) on the series of the line: the line's interval of a new value, Student's t with
    n - 2 degrees of freedom, s from the residuals of the 24 days; the method column names the line."""
    ys = SERIES["linear"]
    engine = load(con, backend, {"linear": ys}, "fai_")
    rows = run(engine, backend, {"hi": "forecast_high(value, 2, auto, 0.9)"}, T, 2)["linear"]
    t = np.arange(1, T + 1, dtype=float)
    slope, level = np.polyfit(t, ys, 1)
    s = math.sqrt(sum((y - level - slope * x) ** 2 for x, y in zip(t, ys)) / (T - 2))
    sxx = sum((x - t.mean()) ** 2 for x in t)
    for h, r in enumerate(rows[T:], 1):
        x0 = T + h
        want = level + slope * x0 + stats.t.ppf(0.95, T - 2) * s * math.sqrt(1 + 1 / T + (x0 - t.mean()) ** 2 / sxx)
        assert close(r[2], want) and r[3] == "linear", (r, want)
    assert all(r[2] is None for r in rows[:T])


def test_the_method_is_said_in_a_note_and_empty_in_the_totals_row(con, backend):
    engine = load(con, backend, {"naive": SERIES["naive"], "log_linear": SERIES["log_linear"]}, "fan_")
    last = DAY0 + dt.timedelta(days=T - 1)
    q = {"formulas": {"fc": "forecast(value, 2, auto)"}, "measures": ["fc"], "by": ["day", "kind"], "as_of": str(last),
         "period": [str(DAY0), str(last)], "totals": True}
    c = engine.compile(q)
    assert c.columns == ("day", "kind", "fc", "fc__method", "is_forecast", "is_total")
    rows = backend.query(c.sql)
    total = [r for r in rows if r[-1]]
    assert len(total) == 1 and total[0][3] is None and {r[3] for r in rows if not r[-1] and r[1] == "naive"} == {"naive"}
    got = Engine(build(yaml.safe_load(SIM)), {"series": "fan_series", "points": "fan_points"}).run(q, con=con)    # the notes of the answer: DuckDB's tables
    assert [str(n) for n in got.notes if n.code == "FORECAST_METHOD"] == ["fc: the method chosen: log_linear for kind log_linear; naive for kind naive"]


@pytest.mark.parametrize("formula, message", [
    ("forecast(revenue, 3, auto, auto)", "auto in place of the method chooses it among methods without factors"),
    ("backtest_mase(revenue, 3, auto)", "chooses the method by a backtest already"),
    ("forecast(revenue, 3, auto) + forecast_low(revenue, 3, auto)", "two forecasts whose factors are chosen (auto), or whose method or season is, in one measure"),
])
def test_refused(engine, formula, message):
    with pytest.raises(QueryError, match=re.escape(message)):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["week"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})


def test_refused_with_fewer_than_two_whole_periods(engine):
    with pytest.raises(QueryError, match=re.escape("two at least: give a longer `period`")):
        engine.compile({"formulas": {"f": "forecast(revenue, 3, auto)"}, "measures": ["f"], "by": ["month"], "period": ["2026-03-01", "2026-04-30"],
                        "as_of": "2026-04-10"})
