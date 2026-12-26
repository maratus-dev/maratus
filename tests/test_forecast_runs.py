"""Smoothing that runs over the rows of its series (docs/design/forecasts.md, "Seasons, factors chosen, intervals"):
Holt-Winters' seasons, the factors chosen by the errors of a grid, the prediction intervals of smoothing. Each against
the recursion written by hand in DuckDB (a list holds the seasons: the engine keeps one column each), the intervals
also by how often they hold the value on series simulated from their models."""
from __future__ import annotations

import datetime as dt
import random

import pytest
import yaml
from conftest import MODEL

from maratus import Engine, QueryError, build

W = "CAST(date_trunc('week', {}) AS DATE)"
Z90, Z95, Z80 = 1.6448536269514722, 1.959963984540054, 1.2815515655446004     # the normal quantiles of 90 %, 95 % and 80 % intervals (tables)

# Holt-Winters by hand: the first state from the first two weeks (Makridakis, Wheelwright and Hyndman: the mean of the
# first week the level, the mean change of a day to the next week over 7 the trend, each day of the first week less or
# over that level its season), then Hyndman and Athanasopoulos' component form day by day from the 8th, the seasons a
# list whose first item is the season of 7 days before; e, n: the squared one-step errors added up, their number.
WINTERS = """WITH RECURSIVE
    s AS (SELECT CAST(range AS DATE) d, CAST((SELECT sum(amount) FROM orders o WHERE o.order_date = CAST(range AS DATE)) AS DOUBLE) v
          FROM range(DATE '2026-01-05', DATE '2026-02-26', INTERVAL 1 DAY)),
    h AS (SELECT v, row_number() OVER (ORDER BY d) t FROM s WHERE d <= DATE '2026-02-15'),
    i AS (SELECT avg(v) FILTER (WHERE t <= 7) l, (sum(v) FILTER (WHERE t BETWEEN 8 AND 14) - sum(v) FILTER (WHERE t <= 7)) / 49 b,
                 list(v ORDER BY t) FILTER (WHERE t <= 7) fs FROM h),
    ad(t, l, b, s, e, n) AS (
        SELECT 7, l, b, list_transform(fs, lambda x: x - l), CAST(0 AS DOUBLE), 0 FROM i
        UNION ALL SELECT h.t, 0.3 * (h.v - ad.s[1]) + 0.7 * (ad.l + ad.b), 0.1 * (0.3 * (h.v - ad.s[1]) + 0.7 * (ad.l + ad.b) - ad.l) + 0.9 * ad.b,
                         list_append(ad.s[2:], 0.2 * (h.v - ad.l - ad.b) + 0.8 * ad.s[1]), ad.e + (h.v - ad.l - ad.b - ad.s[1]) ^ 2, ad.n + 1
        FROM ad JOIN h ON h.t = ad.t + 1),
    mu(t, l, b, s) AS (
        SELECT 7, l, b, list_transform(fs, lambda x: x / l) FROM i
        UNION ALL SELECT h.t, 0.3 * h.v / mu.s[1] + 0.7 * (mu.l + mu.b), 0.1 * (0.3 * h.v / mu.s[1] + 0.7 * (mu.l + mu.b) - mu.l) + 0.9 * mu.b,
                         list_append(mu.s[2:], 0.2 * h.v / (mu.l + mu.b) + 0.8 * mu.s[1])
        FROM mu JOIN h ON h.t = mu.t + 1),
    fa AS (SELECT * FROM ad WHERE t = 42), fm AS (SELECT * FROM mu WHERE t = 42),
    a AS (SELECT s.*, datediff('day', DATE '2026-02-15', s.d) k FROM s)
SELECT a.d, a.v, CASE WHEN k <= 0 THEN a.v ELSE fa.l + k * fa.b + fa.s[(k - 1) % 7 + 1] END,
       CASE WHEN k <= 0 THEN a.v ELSE (fm.l + k * fm.b) * fm.s[(k - 1) % 7 + 1] END,
       CASE WHEN k > 0 THEN fa.l + k * fa.b + fa.s[(k - 1) % 7 + 1]
            + {z} * sqrt(fa.e / fa.n * (1 + (k - 1) * (0.09 + 0.3 * 0.03 * k + 0.03 * 0.03 * k * (2 * k - 1) / 6)
                                        + 0.2 * floor((k - 1) / 7) * (0.6 + 0.2 + 0.03 * 7 * (floor((k - 1) / 7) + 1)))) END,
       k > 0
FROM a, fa, fm ORDER BY 1"""


def test_holt_winters_additive_and_multiplicative_over_the_days_of_a_week(check):
    """A season of 7 days: fitted on the six weeks from 5 January to as_of (15 February), carried 10 days forward (the
    seasons of the second week ahead are those of the first), against the recursion run day by day; the upper bound
    of the additive one at 90 %: Hyndman's closed form, its beta the trend's factor times alpha (0.03), its seasons'
    term from the 8th day ahead on."""
    check({"formulas": {"ad": "forecast(revenue, 10, winters, 0.3, 0.1, 0.2)", "mu": "forecast(revenue, 10, winters_mul, 0.3, 0.1, 0.2)",
                        "hi": "forecast_high(revenue, 10, winters, 0.3, 0.1, 0.2, 0.9)"},
           "measures": ["revenue", "ad", "mu", "hi"], "by": ["day"], "period": ["2026-01-05", "2026-02-25"], "as_of": "2026-02-15"},
          WINTERS.format(z=Z90), notes=4)


# Simple smoothing and Holt's trend by hand, each channel's weeks from 5 January to the last whole one as of 10 April
# (30 March); e, n: the squared one-step errors added up and their number (from the second week, the third for Holt).
SMOOTHING = """WITH RECURSIVE
    r AS (SELECT {W} w, k.channel c, CAST(sum(o.amount) AS DOUBLE) v FROM orders o LEFT JOIN campaigns k USING (campaign_id)
          WHERE o.order_date BETWEEN DATE '2026-01-05' AND DATE '2026-04-30' GROUP BY 1, 2),
    s AS (SELECT CAST(range AS DATE) w, k.c, coalesce(r.v, 0) v FROM range(DATE '2026-01-05', DATE '2026-04-28', INTERVAL 7 DAY)
          CROSS JOIN (SELECT DISTINCT c FROM r) k LEFT JOIN r ON r.w = CAST(range AS DATE) AND r.c = k.c),
    h AS (SELECT c, v, row_number() OVER (PARTITION BY c ORDER BY w) t, count(*) OVER (PARTITION BY c) n FROM s WHERE w < DATE '2026-04-06'),
    g AS (SELECT a / 10 a, b / 10 b FROM range(1, 10) x(a), range(1, 10) y(b)),
    ses(c, t, l, e, n) AS (SELECT c, 1, v, CAST(0 AS DOUBLE), 0 FROM h WHERE t = 1
                           UNION ALL SELECT h.c, h.t, 0.4 * h.v + 0.6 * ses.l, ses.e + (h.v - ses.l) ^ 2, ses.n + 1
                           FROM ses JOIN h ON h.c = ses.c AND h.t = ses.t + 1),
    holt(c, a, b, t, l, tr, e) AS (
        SELECT h2.c, g.a, g.b, 2, h2.v, h2.v - h1.v, CAST(0 AS DOUBLE) FROM h h1 JOIN h h2 ON h1.c = h2.c AND h1.t = 1 AND h2.t = 2 CROSS JOIN g
        UNION ALL SELECT h.c, holt.a, holt.b, h.t, holt.a * h.v + (1 - holt.a) * (holt.l + holt.tr),
                         holt.b * (holt.a * h.v + (1 - holt.a) * (holt.l + holt.tr) - holt.l) + (1 - holt.b) * holt.tr, holt.e + (h.v - holt.l - holt.tr) ^ 2
        FROM holt JOIN h ON h.c = holt.c AND h.t = holt.t + 1),
    last AS (SELECT holt.*, h.n, max(e) OVER (PARTITION BY holt.c) mx FROM holt JOIN h ON h.c = holt.c AND h.t = h.n WHERE holt.t = h.n),
    pick AS (SELECT * FROM last QUALIFY row_number() OVER (PARTITION BY c ORDER BY round(e / mx, 9), a, b) = 1),
    given AS (SELECT * FROM last WHERE a = 0.5 AND b = 0.3),
    f AS (SELECT h.c, ses.l sl, ses.e / ses.n sv FROM h JOIN ses ON ses.c = h.c AND ses.t = h.n WHERE h.t = h.n),
    a AS (SELECT s.*, datediff('week', DATE '2026-03-30', s.w) k FROM s)
SELECT a.w, a.c, CASE WHEN a.w <= DATE '2026-04-10' THEN a.v END, CASE WHEN k > 0 AND k <= 3 THEN sl - {z95} * sqrt(sv * (1 + 0.16 * (k - 1))) END,
       CASE WHEN k > 0 AND k <= 3 THEN given.l + k * given.tr + {z80} * sqrt(given.e / (given.n - 2)
                                         * (1 + (k - 1) * (0.25 + 0.5 * 0.15 * k + 0.15 * 0.15 * k * (2 * k - 1) / 6))) END,
       CASE WHEN k <= 0 THEN a.v WHEN k <= 3 THEN pick.l + k * pick.tr END, pick.a, pick.b, k > 0 AND k <= 3
FROM a JOIN f ON f.c = a.c JOIN pick ON pick.c = a.c JOIN given ON given.c = a.c ORDER BY 1, 2"""


def test_factors_chosen_by_the_grid_and_the_intervals_of_smoothing(check):
    """Holt's factors chosen for each channel among 0.1 to 0.9 by the smallest sum of the squared one-step errors (ties
    to the smaller alpha, then beta), in the columns ht__alpha and ht__beta of every row of the series; the lower 95 %
    bound of simple smoothing and the upper 80 % bound of Holt's, each from the mean of its squared one-step errors."""
    check({"formulas": {"lo": "forecast_low(revenue, 3, smooth, 0.4)", "up": "forecast_high(revenue, 3, holt, 0.5, 0.3, 0.8)",
                        "ht": "forecast(revenue, 3, holt, auto)"},
           "measures": ["revenue", "lo", "up", "ht"], "by": ["week", "channel"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"},
          SMOOTHING.format(W=W.format("o.order_date"), z95=Z95, z80=Z80), notes=4)


def test_the_factors_chosen_are_said_in_a_note(con):
    """FORECAST_FACTORS, written from the answer's rows: the factors chosen for each series, the forecast's note says
    how they are chosen; a measure whose factors are given has no such columns."""
    engine = Engine.from_file(MODEL, con=con)
    got = engine.run({"formulas": {"ht": "forecast(revenue, 3, holt, auto)", "sm": "forecast(revenue, 3, smooth, 0.4)"},
                      "measures": ["ht", "sm"], "by": ["week", "channel"], "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})
    assert got.columns == ("week", "channel", "ht", "sm", "ht__alpha", "ht__beta", "is_forecast")
    chosen = {(r[1], r[4], r[5]) for r in got.rows}
    assert len(chosen) == 2 and all(0.1 <= a <= 0.9 and 0.1 <= b <= 0.9 for _, a, b in chosen)
    note = [n for n in got.notes if n.code == "FORECAST_FACTORS"]
    assert note == [f"ht: the factors chosen: {'; '.join(f'alpha {a:g}, beta {b:g} for channel {c}' for c, a, b in sorted(chosen))}"], got.notes
    assert any("chosen for each series among 0.1, 0.2, ..., 0.9" in n for n in got.notes if n.code == "FORECAST")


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
  value: {fact: points, agg: sum, expr: y}
"""
FIT, AHEAD = 140, 12                      # days fitted, days forecast
DAY0 = dt.date(2026, 1, 1)


def simulated(rnd: random.Random, kind: str) -> list[float]:
    """A series drawn from the model behind each method (Hyndman's innovations form, sigma 4): ANN for smooth (alpha
    0.3), AAN for holt (alpha 0.4, beta 0.3 of Holt: 0.12 of the innovations form), AAA for winters (and gamma 0.2,
    seasons of 7 days)."""
    a, b, g = {"smooth": (0.3, 0.0, 0.0), "holt": (0.4, 0.12, 0.0), "winters": (0.4, 0.12, 0.2)}[kind]
    level, trend = 100.0, (0.5 if kind != "smooth" else 0.0)
    seasons = [10 * ((i % 7) - 3) if kind == "winters" else 0.0 for i in range(7)]
    out = []
    for t in range(FIT + AHEAD):
        e = rnd.gauss(0, 4)
        out.append(level + trend + seasons[t % 7] + e)
        level, trend = level + trend + a * e, trend + b * e
        seasons[t % 7] += g * e
    return out


@pytest.mark.parametrize("formula", ["smooth, 0.3", "holt, 0.4, 0.3", "winters, 0.4, 0.3, 0.2"])
def test_the_intervals_hold_the_value_as_often_as_they_say(con, backend, formula):
    """On 300 series drawn from the model of the method, with its factors, the 95 % interval of each of the 12 days
    ahead holds the value drawn about 95 times in 100 (the binomial noise of 3 600 draws is under 0.4 %; they are
    correlated within a series, and sigma is estimated: 93.5 % to 97.5 %; sigma holds the errors of the first periods
    too, where the first state is a formula's and not the model's, which widens the band a little: 96.9 % for the
    seasons, whose first state is read from the values of one season)."""
    kind = formula.split(",")[0]
    rnd = random.Random(20261215)
    values = {sid: simulated(rnd, kind) for sid in range(300)}
    con.execute("CREATE OR REPLACE TABLE fs_series (sid INTEGER, kind VARCHAR, born DATE)")
    con.execute(f"INSERT INTO fs_series VALUES {', '.join(f'({s}, {chr(39)}s{s}{chr(39)}, DATE {chr(39)}{DAY0}{chr(39)})' for s in values)}")
    con.execute("CREATE OR REPLACE TABLE fs_points (sid INTEGER, d DATE, y DOUBLE)")
    con.executemany("INSERT INTO fs_points VALUES (?, ?, ?)", [(s, DAY0 + dt.timedelta(days=t), v) for s, ys in values.items() for t, v in enumerate(ys)])
    tables = backend.load(["series", "points"], prefix="fs_") or {"series": "fs_series", "points": "fs_points"}
    engine = Engine(build(yaml.safe_load(SIM)), tables, dialect=backend.name)
    last = DAY0 + dt.timedelta(days=FIT - 1)
    c = engine.compile({"formulas": {"lo": f"forecast_low(value, {AHEAD}, {formula})", "hi": f"forecast_high(value, {AHEAD}, {formula})"},
                        "measures": ["lo", "hi"], "by": ["day", "kind"], "as_of": str(last),
                        "period": [str(DAY0), str(last + dt.timedelta(days=AHEAD))]})
    rows = [r for r in backend.query(c.sql) if r[-1]]
    assert len(rows) == 300 * AHEAD
    held = sum(lo <= values[int(k[1:])][(d - DAY0).days] <= hi for d, k, lo, hi, _ in rows)
    assert 0.935 <= held / len(rows) <= 0.975, held / len(rows)


@pytest.mark.parametrize("formula, message", [
    ("forecast(revenue, 3, moving, auto)", "auto chooses smoothing factors; moving has none"),
    ("forecast(revenue, 3, linear, auto)", "auto chooses smoothing factors; linear has none"),
    ("forecast_low(revenue, 3, moving, 3)", "no prediction interval for a moving average"),
    ("forecast(revenue, 3, winters, 0.3, 0.1)", "winters, alpha, beta, gamma"),
    ("forecast(revenue, 3, holt, auto, 0.9)", "holt, alpha, beta"),
    ("forecast(revenue, 3, holt, auto) + forecast(revenue, 2, smooth, auto)", "two forecasts whose factors are chosen"),
])
def test_runs_refused_with_what_to_do(engine, formula, message):
    """`auto` without factors to choose, intervals
    without a closed form, factors missing, a level after `auto` in a value (a level is a bound's), two sets of factors
    chosen in one measure (their columns would have one name)."""
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": formula}, "measures": ["f"], "by": ["day"], "period": ["2026-01-05", "2026-02-15"], "as_of": "2026-02-08"})


@pytest.mark.parametrize("by, period, as_of, message", [
    ("year", ["2020-01-01", "2026-12-31"], "2026-06-01", "has no season inside it"),
    ("day", ["2026-01-05", "2026-01-20"], "2026-01-16", "a season of 7 periods of day is fitted on two seasons of whole periods at least"),
    ("month", ["2026-01-01", "2026-12-31"], "2026-05-01", "a season of 12 periods of month"),
])
def test_a_season_needs_a_grain_inside_a_year_and_two_of_them_fitted(engine, by, period, as_of, message):
    """Seasons of a year have none inside them; days before as_of fewer than two weeks, or months fewer than two years,
    cannot fit the first state."""
    with pytest.raises(QueryError, match=message):
        engine.compile({"formulas": {"f": "forecast(revenue, 1, winters, 0.3, 0.1, 0.2)"}, "measures": ["f"], "by": [by], "period": period, "as_of": as_of})
