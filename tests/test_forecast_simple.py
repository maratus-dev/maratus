"""The forecast methods that are closed forms over a series (docs/design/forecasts.md, "Cheap forecasts"): naive,
drift and seasonal naive with Hyndman's intervals (table 5.2), the line with seasons and the line of the logarithm,
the theta method, Croston's method, the damped trend. Each against the method computed by hand in Python as the
textbook states it, on series made for it (with a gap, a part of a period, a value at 0); the intervals also by how
often they hold the value on series drawn from the model behind each."""
from __future__ import annotations

import datetime as dt
import itertools
import math
import random
from statistics import NormalDist

import numpy as np
import pytest
import sqlglot
import yaml
from scipy import stats
from sqlglot import exp

from maratus import Engine, QueryError, build

SIM = """
name: sim
tables:
  series: {key: sid}
entity: {table: series, key: sid, anchor: born}
facts:
  points: {table: points, date: d, entity: sid}
dimensions:
  kind: {table: series}
measures:
  value: {fact: points, agg: avg, expr: y}
  total: {fact: points, agg: sum, expr: y}
"""
DAY0 = dt.date(2026, 1, 1)


def load(con, backend, series: dict[str, list[float | None]], prefix: str) -> Engine:
    """Each series a value of `kind`, one point a day from 1 January (None: no point that day, so `value`, an average, is
    empty there and `total` 0)."""
    con.execute(f"CREATE OR REPLACE TABLE {prefix}series (sid INTEGER, kind VARCHAR, born DATE)")
    con.executemany(f"INSERT INTO {prefix}series VALUES (?, ?, ?)", [(i, k, DAY0) for i, k in enumerate(series)])
    con.execute(f"CREATE OR REPLACE TABLE {prefix}points (sid INTEGER, d DATE, y DOUBLE)")
    con.executemany(f"INSERT INTO {prefix}points VALUES (?, ?, ?)",
                    [(i, DAY0 + dt.timedelta(days=t), v) for i, ys in enumerate(series.values()) for t, v in enumerate(ys) if v is not None])
    tables = backend.load(["series", "points"], prefix=prefix) or {"series": f"{prefix}series", "points": f"{prefix}points"}
    return Engine(build(yaml.safe_load(SIM)), tables, dialect=backend.name)


def run(engine: Engine, backend, formulas: dict[str, str], fitted: int, ahead: int, measure: str = "value") -> dict[str, list[list]]:
    """The answer by day and kind, fitted on `fitted` days (as_of the last), `ahead` days after: kind -> rows (day,
    measure, the formulas...)."""
    last = DAY0 + dt.timedelta(days=fitted - 1)
    c = engine.compile({"formulas": formulas, "measures": [measure, *formulas], "by": ["day", "kind"], "as_of": str(last),
                        "period": [str(DAY0), str(last + dt.timedelta(days=ahead))]})
    out: dict[str, list[list]] = {}
    for r in backend.query(c.sql):
        out.setdefault(r[1], []).append([r[0], *r[2:]])
    return out


Z95, Z90 = NormalDist().inv_cdf(0.975), NormalDist().inv_cdf(0.95)


def close(a: float | None, b: float | None) -> bool:
    return (a is None and b is None) or (a is not None and b is not None and a == pytest.approx(b, rel=1e-9, abs=1e-9))


# --- part 1: naive, drift, seasonal naive (Hyndman and Athanasopoulos, 3rd ed., 5.2 and table 5.2)

WALK = [10.0, 12.0, 11.0, 15.0, None, 14.0, 18.0, 17.0, 21.0, 20.0, 24.0, 23.0]     # a gap on the fifth day


def test_naive_and_drift_with_their_intervals(con, backend):
    """naive: the last value, sigma^2 the mean squared step between neighbouring days (the steps beside the gap are the
    missing residuals: 9 of 11); drift: the last value plus the average step from the first value to it, sigma^2 the
    squared steps less that average over their number less one, the variance sigma^2 h (1 + h / (T - 1)); h the days from
    the last value; the 90 % bound with the normal quantile."""
    engine = load(con, backend, {"a": WALK}, "fsn_")
    got = run(engine, backend, {"nv": "forecast(value, 3, naive)", "nh": "forecast_high(value, 3, naive, 0.9)",
                                "dr": "forecast(value, 3, drift)", "dl": "forecast_low(value, 3, drift)"}, 12, 3)["a"]
    steps = [b - a for a, b in itertools.pairwise(WALK) if a is not None and b is not None]
    assert len(steps) == 9
    s2 = sum(d * d for d in steps) / 9
    c = (23 - 10) / 11
    s2d = sum((d - c) ** 2 for d in steps) / 8
    for h, row in enumerate(got[12:], 1):
        assert close(row[2], 23.0) and close(row[3], 23 + Z90 * math.sqrt(s2 * h))
        assert close(row[4], 23 + c * h) and close(row[5], 23 + c * h - Z95 * math.sqrt(s2d * h * (1 + h / 11)))
    assert [r[2] for r in got[:12]] == WALK         # before the first period forecast, the value itself


SEASONAL = [5.0, 9.0, 3.0, 4.0, 8.0, 2.0, 1.0] * 3 + [6.0, 10.0, 4.0, None, 9.0, 3.0, 2.0]      # weeks, the last with a gap


def test_seasonal_naive_takes_the_same_day_of_the_last_week(con, backend):
    """A season of 7 days: each day ahead the value of the same day of the week fitted last (9 days: the eighth and
    ninth days are the first and second of that week again); the day of the gap has no value to carry, its estimate
    is empty; sigma^2 the mean squared difference from a week before (Hyndman's table 5.2: sigma sqrt(k + 1), k the
    whole weeks ahead)."""
    engine = load(con, backend, {"s": SEASONAL}, "fss_")
    got = run(engine, backend, {"sn": "forecast(value, 9, snaive)", "sh": "forecast_high(value, 9, snaive)"}, 28, 9)["s"]
    diffs = [b - a for a, b in zip(SEASONAL, SEASONAL[7:]) if a is not None and b is not None]
    s2 = sum(d * d for d in diffs) / len(diffs)
    for h, row in enumerate(got[28:], 1):
        source = SEASONAL[21 + (h - 1) % 7]
        assert close(row[2], source), (h, row)
        assert close(row[3], None if source is None else source + Z95 * math.sqrt(s2 * ((h - 1) // 7 + 1)))


# --- part 2: the line with seasons, the line of the logarithm

def test_line_with_seasons_is_the_regression_on_the_place_and_the_days_of_the_week(con, backend):
    """Least squares of y on the place and a dummy for each day of the week (numpy's lstsq of that design), the
    interval of a new value with Student's t (scipy) and the design's leverage; two weeks and three days fitted, so the
    places in the season are not balanced (a line fitted first and the mean residuals added would differ)."""
    rnd = random.Random(7)
    ys = [3 + 0.5 * t + [4, -2, 0, 1, 6, -5, -4][t % 7] + rnd.gauss(0, 1) for t in range(17)]
    engine = load(con, backend, {"l": ys}, "fsl_")
    got = run(engine, backend, {"ls": "forecast(value, 5, linear_season)", "lo": "forecast_low(value, 5, linear_season, 0.8)"}, 17, 5)["l"]
    def design(x: int) -> list[float]:
        return [float(x)] + [1.0 if (x - 1) % 7 == j else 0.0 for j in range(7)]
    X = np.array([design(x) for x in range(1, 18)])
    beta, *_ = np.linalg.lstsq(X, np.array(ys), rcond=None)
    resid = np.array(ys) - X @ beta
    df = 17 - 8
    s = math.sqrt(float(resid @ resid) / df)
    inv = np.linalg.inv(X.T @ X)
    for h, row in enumerate(got[17:], 1):
        u = np.array(design(17 + h))
        value = float(u @ beta)
        assert close(row[2], value)
        assert close(row[3], value - stats.t.ppf(0.9, df) * s * math.sqrt(1 + float(u @ inv @ u)))


@pytest.mark.parametrize("dialect", ["duckdb", "postgres", "pg_duckdb", "clickhouse", "trino", "mssql", "oracle"])
def test_the_place_in_the_season_is_of_a_whole_number(engine, dialect):
    """PostgreSQL and SQL Server refuse the remainder of a float: the row's number is divided as it is, before it is a DOUBLE."""
    c = Engine(engine.model, dialect=dialect).compile({"measures": ["f"], "formulas": {"f": "forecast(revenue, 5, linear_season)"}, "by": ["day"],
                                                       "period": ["2026-02-01", "2026-03-25"], "as_of": "2026-03-20"})
    places = [m for m in sqlglot.parse_one(c.sql, read={"pg_duckdb": "postgres", "mssql": "tsql"}.get(dialect, dialect)).find_all(exp.Mod) if m.find(exp.RowNumber)]
    assert places and not any(m.find(exp.Cast) for m in places)


def test_line_of_the_logarithm_grows_at_a_constant_rate(con, backend):
    """exp of the least-squares line of ln y at the place (the median of a constant rate of growth), its interval the
    line's of ln y through exp; a series with a value at or below 0 has no estimate (no logarithm)."""
    rnd = random.Random(11)
    ys = [100 * 1.05 ** t * math.exp(rnd.gauss(0, 0.05)) for t in range(20)]
    engine = load(con, backend, {"g": ys, "z": [*ys[:10], 0.0, *ys[11:]]}, "fsg_")
    got = run(engine, backend, {"lg": "forecast(value, 4, log_linear)", "hi": "forecast_high(value, 4, log_linear)"}, 20, 4)
    fit = stats.linregress(range(1, 21), [math.log(y) for y in ys])
    resid = [math.log(y) - fit.intercept - fit.slope * x for x, y in zip(range(1, 21), ys)]
    s = math.sqrt(sum(r * r for r in resid) / 18)
    sxx = sum((x - 10.5) ** 2 for x in range(1, 21))
    for h, row in enumerate(got["g"][20:], 1):
        line = fit.intercept + fit.slope * (20 + h)
        assert close(row[2], math.exp(line))
        assert close(row[3], math.exp(line + stats.t.ppf(0.975, 18) * s * math.sqrt(1 + 1 / 20 + (20 + h - 10.5) ** 2 / sxx)))
    assert all(r[2] is None and r[3] is None for r in got["z"][20:])


# --- part 3: theta

def test_theta_is_simple_smoothing_plus_half_the_slope(con, backend):
    """The theta method (Hyndman and Billah 2003, R's thetaf): simple smoothing with alpha 0.3 (the first value as the
    first level; the gap skipped), plus b / 2 (h - 1 + (1 - (1 - alpha)^n) / alpha), b the slope of the least-squares line
    through the values at their places, n the values; its interval that of simple smoothing around it; with `auto`
    alpha is the grid's smallest sum of squared one-step errors of simple smoothing."""
    engine = load(con, backend, {"a": WALK}, "fst_")
    got = run(engine, backend, {"th": "forecast(value, 3, theta, 0.3)", "tl": "forecast_low(value, 3, theta, 0.3)",
                                "ta": "forecast(value, 3, theta, auto)"}, 12, 3)["a"]
    pts = [(x, y) for x, y in enumerate(WALK, 1) if y is not None]

    def ses(a: float) -> tuple[float, float]:
        level, sse = pts[0][1], 0.0
        for _, y in pts[1:]:
            sse += (y - level) ** 2
            level = a * y + (1 - a) * level
        return level, sse
    fit = stats.linregress([x for x, _ in pts], [y for _, y in pts])
    n = len(pts)
    best = min((a / 10 for a in range(1, 10)), key=lambda a: (round(ses(a)[1] / max(ses(b / 10)[1] for b in range(1, 10)), 9), a))
    for h, row in enumerate(got[12:], 1):
        def theta(a: float, h: int = h) -> float:
            return ses(a)[0] + fit.slope / 2 * (h - 1 + (1 - (1 - a) ** n) / a)
        assert close(row[2], theta(0.3))
        assert close(row[3], theta(0.3) - Z95 * math.sqrt(ses(0.3)[1] / (n - 1) * (1 + 0.09 * (h - 1))))
        assert close(row[4], theta(best))
    assert got[0][5] == best                           # the factor chosen, ta__alpha


# --- part 4: Croston

def test_croston_smooths_the_sizes_and_the_gaps_apart(con, backend):
    """Croston (1972) as statsforecast's CrostonClassic: simple smoothing (alpha 0.1, the first as the first level) of
    the values other than 0 and of the periods between them (the first: its place), their ratio carried flat; with
    Syntetos and Boylan's correction, times 1 - alpha / 2. Over a sum (`total`): a day without a point is 0."""
    demand = [0.0, 0.0, 3.0, 0.0, 0.0, 0.0, 5.0, 0.0, 2.0, 0.0, 0.0, 0.0, 0.0, 4.0, 0.0]
    engine = load(con, backend, {"c": [v if v else None for v in demand]}, "fsc_")
    got = run(engine, backend, {"cr": "forecast(total, 3, croston, 0.1)", "sb": "forecast(total, 3, croston_sba, 0.2)"}, 15, 3, measure="total")["c"]

    def croston(a: float) -> float:
        at = [(i, v) for i, v in enumerate(demand, 1) if v]
        size, gap = at[0][1], at[0][0]
        for (p0, _), (p1, v) in itertools.pairwise(at):
            size, gap = a * v + (1 - a) * size, a * (p1 - p0) + (1 - a) * gap
        return size / gap
    assert [r[1] for r in got[:15]] == demand
    for row in got[15:]:
        assert close(row[2], croston(0.1)) and close(row[3], croston(0.2) * 0.9)


# --- part 5: the damped trend

def test_damped_trend_closed_form_and_run_and_interval(con, backend):
    """Holt's damped trend (Gardner and McKenzie; Hyndman's ETS(A,Ad,N)), the first two values as the first level and
    trend: with its factors given, the closed form of the weights (value), the same run over the rows (the middle of its
    interval), the interval from Hyndman's sum 1 + sum over j < h of (alpha + alpha beta (phi + ... + phi^j))^2; with
    `auto`, the grid of alpha and beta and phi among 0.8, 0.85, 0.9, 0.95, 0.98."""
    engine = load(con, backend, {"a": WALK}, "fsd_")
    got = run(engine, backend, {"dv": "forecast(value, 4, damped, 0.5, 0.3, 0.9)", "dl": "forecast_low(value, 4, damped, 0.5, 0.3, 0.9)",
                                "dh": "forecast_high(value, 4, damped, 0.5, 0.3, 0.9)", "da": "forecast(value, 4, damped, auto)"}, 12, 4)["a"]
    ys = [y for y in WALK if y is not None]

    def damped(a: float, b: float, phi: float) -> tuple[float, float, float, int]:
        level, trend, sse = ys[1], ys[1] - ys[0], 0.0
        for y in ys[2:]:
            sse += (y - level - phi * trend) ** 2
            new = a * y + (1 - a) * (level + phi * trend)
            level, trend = new, b * (new - level) + (1 - b) * phi * trend
        return level, trend, sse, len(ys) - 2
    sets = [(a / 10, b / 10, phi) for a in range(1, 10) for b in range(1, 10) for phi in (0.8, 0.85, 0.9, 0.95, 0.98)]
    top = max(damped(*f)[2] for f in sets)
    chosen = min(sets, key=lambda f: (round(damped(*f)[2] / top, 9), f))
    level, trend, sse, count = damped(0.5, 0.3, 0.9)
    for h, row in enumerate(got[12:], 1):
        value = level + sum(0.9 ** i for i in range(1, h + 1)) * trend
        v = 1 + sum((0.5 + 0.15 * sum(0.9 ** i for i in range(1, j + 1))) ** 2 for j in range(1, h))
        assert close(row[2], value) and close(row[3], value - Z95 * math.sqrt(sse / count * v)) and close((row[3] + row[4]) / 2, value)
        cl, ct, *_ = damped(*chosen)
        assert close(row[5], cl + sum(chosen[2] ** i for i in range(1, h + 1)) * ct)
    assert tuple(got[0][6:9]) == chosen                # da__alpha, da__beta, da__phi


# --- the intervals hold the value as often as they say

FIT, AHEAD = 140, 12


def drawn(rnd: random.Random, kind: str) -> list[float]:
    """A series from the model behind each method: a random walk (naive), with a drift (drift), a seasonal random walk
    (snaive, 7 days), a line with weekly levels and independent noise (linear_season), its exponential (log_linear),
    simple smoothing (theta: its interval is simple smoothing's, around an estimate that adds half the line's slope), ETS(A,Ad,N) (damped: alpha 0.4, beta 0.3 of
    Holt's, phi 0.9)."""
    out: list[float] = []
    match kind:
        case "naive" | "drift":
            y = 50.0
            for _ in range(FIT + AHEAD):
                y += (0.7 if kind == "drift" else 0.0) + rnd.gauss(0, 2)
                out.append(y)
        case "snaive":
            last = [10.0 * ((i % 7) - 3) for i in range(7)]
            for t in range(FIT + AHEAD):
                last[t % 7] += rnd.gauss(0, 2)
                out.append(last[t % 7])
        case "linear_season" | "log_linear":
            for t in range(FIT + AHEAD):
                e = 2 + 0.01 * t + [0.3, -0.2, 0.0, 0.1, 0.4, -0.3, -0.3][t % 7] * (kind == "linear_season") + rnd.gauss(0, 0.1)
                out.append(e if kind == "linear_season" else math.exp(e))
        case "theta":
            level = 100.0
            for _ in range(FIT + AHEAD):
                e = rnd.gauss(0, 3)
                out.append(level + e)
                level += 0.3 * e
        case "damped":
            level, trend = 100.0, 1.0
            for _ in range(FIT + AHEAD):
                e = rnd.gauss(0, 3)
                out.append(level + 0.9 * trend + e)
                level, trend = level + 0.9 * trend + 0.4 * e, 0.9 * trend + 0.12 * e
    return out


@pytest.mark.parametrize("formula", ["naive", "drift", "snaive", "linear_season", "log_linear", "theta, 0.3", "damped, 0.4, 0.3, 0.9"])
def test_the_intervals_hold_the_value_as_often_as_they_say(con, backend, formula):
    """300 series drawn from each method's model, 140 days fitted, 12 forecast: the 95 % interval holds the value drawn
    93.5 % to 97.5 % of the time (the binomial noise of 3 600 draws is under 0.4 %; they are correlated within a series)."""
    kind = formula.split(",")[0]
    rnd = random.Random(20261216)
    values = {f"s{i}": drawn(rnd, kind) for i in range(300)}
    engine = load(con, backend, values, "fsi_")
    got = run(engine, backend, {"lo": f"forecast_low(value, {AHEAD}, {formula})", "hi": f"forecast_high(value, {AHEAD}, {formula})"}, FIT, AHEAD)
    held = n = 0
    for k, rows in got.items():
        for t, row in enumerate(rows[FIT:], FIT):
            n += 1
            held += row[2] <= values[k][t] <= row[3]
    assert n == 300 * AHEAD
    assert 0.935 <= held / n <= 0.975, held / n


# --- refusals

@pytest.mark.parametrize("formula, message", [
    ("forecast(revenue, 3, naive, auto)", "auto chooses smoothing factors; naive has none to choose"),
    ("forecast_low(revenue, 3, croston, 0.1)", "no prediction interval for Croston's method"),
    ("forecast_high(revenue, 3, croston_sba, 0.1, 0.9)", "no prediction interval for Croston's method"),
    ("forecast(revenue, 3, damped, 0.5, 0.3, 1)", "phi 1 is holt"),
    ("forecast(revenue, 3, damped, 0.5, 0.3)", "damped, alpha, beta, phi"),
    ("forecast(revenue, 3, theta)", "theta, alpha"),
    ("forecast(revenue, 3, drift, 0.5)", "drift"),
])
def test_refused_with_what_to_do(engine, formula, message):
    """`auto` where there are no factors (or Croston's, whose grid is not built), intervals of Croston's method, a
    damping factor of 1 (that is holt), numbers missing or too many."""
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["day"], "period": ["2026-01-05", "2026-02-15"], "as_of": "2026-02-08"})


@pytest.mark.parametrize("method, by, period, message", [
    ("snaive", "year", ["2020-01-01", "2026-12-31"], "has no season inside it"),
    ("linear_season", "year", ["2020-01-01", "2026-12-31"], "has no season inside it"),
    ("snaive", "day", ["2026-01-05", "2026-01-10"], "fitted on one season of whole periods at least"),
    ("linear_season", "day", ["2026-01-05", "2026-01-15"], "fitted on two seasons of whole periods at least"),
])
def test_a_season_from_the_grain_as_holt_winters(engine, method, by, period, message):
    """The seasonal methods take their season from the grain as winters does: none in a year; the seasonal naive
    method needs one season fitted, the line with seasons two."""
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": f"forecast(revenue, 1, {method})"}, "measures": ["f"], "by": [by], "period": period, "as_of": period[1]})


def test_the_notes_say_the_method(engine):
    """FORECAST says each method and how its interval is made."""
    c = engine.compile({"formulas": {"a": "forecast_high(revenue, 2, drift)", "b": "forecast(orders, 2, croston_sba, 0.1)",
                                     "c": "forecast(revenue, 2, damped, auto)"},
                        "measures": ["a", "b", "c"], "by": ["week"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})
    said = " ".join(str(n) for n in c.notes if n.code == "FORECAST")
    assert "the drift method" in said and "sqrt" not in said and "square root of h (1 + h / (T - 1))" in said
    assert "times 1 - alpha / 2: Syntetos and Boylan's correction" in said
    assert "phi among 0.8, 0.85, 0.9, 0.95, 0.98" in said and "<measure>__phi" in said
    assert c.columns == ("week", "a", "b", "c", "c__alpha", "c__beta", "c__phi", "is_forecast")
