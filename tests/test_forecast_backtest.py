"""Backtests of the forecast methods (docs/design/forecasts.md, "A backtest: which method to trust"): the last h whole
periods held out, the method fitted on the periods before them, its estimates of the h compared with their values.
Against the errors computed by hand in Python."""
from __future__ import annotations

import datetime as dt
import re

import pytest
from test_forecast_simple import DAY0, WALK, close, load

from maratus import QueryError


def answer(engine, backend, formulas: dict[str, str], fitted: int, ahead: int = 0) -> tuple[tuple[str, ...], dict[str, list[list]]]:
    last = DAY0 + dt.timedelta(days=fitted - 1)
    c = engine.compile({"formulas": formulas, "measures": ["value", *formulas], "by": ["day", "kind"], "as_of": str(last),
                        "period": [str(DAY0), str(last + dt.timedelta(days=ahead))]})
    out: dict[str, list[list]] = {}
    for r in backend.query(c.sql):
        out.setdefault(r[1], []).append([r[0], *r[2:]])
    return c.columns, out


def test_the_errors_of_the_periods_held_out(con, backend):
    """naive held out on the last 3 of 12 days: fitted on days 1 to 9 (a gap on the fifth), its estimate 21 for days
    10 to 12, whose values are 20, 24 and 23: MAE 2; MASE 2 over the mean absolute step of days 1 to 9 (16 / 6, the
    steps beside the gap missing); MAPE the mean of 1/20, 3/24, 2/23. The same in every row of the series, also before
    the periods held out; a series with a 0 held out has no MAPE, but an MAE."""
    zero = [*WALK[:10], 0.0, *WALK[11:]]
    engine = load(con, backend, {"a": WALK, "z": zero}, "fbe_")
    cols, got = answer(engine, backend, {"ae": "backtest_mae(value, 3, naive)", "se": "backtest_mase(value, 3, naive)",
                                         "pe": "backtest_mape(value, 3, naive)"}, 12)
    assert cols == ("day", "kind", "value", "ae", "se", "pe")          # no row added, none flagged is_forecast
    assert len(got["a"]) == 12
    for row in got["a"]:
        assert close(row[2], 2.0) and close(row[3], 2.0 / (16 / 6)) and close(row[4], (1 / 20 + 3 / 24 + 2 / 23) / 3)
    for row in got["z"]:
        assert close(row[2], (1 + 21 + 2) / 3) and row[4] is None


def test_holt_with_factors_chosen_on_the_periods_fitted(con, backend):
    """Holt's factors chosen by the grid on the periods before those held out (not on all of them); the forecast beside
    it chooses on all, and only its factors are columns of the measure."""
    engine = load(con, backend, {"a": WALK}, "fbh_")
    cols, got = answer(engine, backend, {"bt": "backtest_mae(value, 4, holt, auto)", "fc": "forecast(value, 2, holt, auto)"}, 12, 2)
    assert cols == ("day", "kind", "value", "bt", "fc", "fc__alpha", "fc__beta", "is_forecast")
    ys = [y for y in WALK[:8] if y is not None]

    def holt(a: float, b: float) -> tuple[float, float, float]:
        level, trend, sse = ys[1], ys[1] - ys[0], 0.0
        for y in ys[2:]:
            sse += (y - level - trend) ** 2
            new = a * y + (1 - a) * (level + trend)
            level, trend = new, b * (new - level) + (1 - b) * trend
        return level, trend, sse
    sets = [(a / 10, b / 10) for a in range(1, 10) for b in range(1, 10)]
    top = max(holt(*f)[2] for f in sets)
    level, trend, _ = holt(*min(sets, key=lambda f: (round(holt(*f)[2] / top, 9), f)))
    held = WALK[8:12]
    mae = sum(abs(y - level - h * trend) for h, y in enumerate(held, 1)) / 4
    assert all(close(row[2], mae) for row in got["a"]) and len(got["a"]) == 14


def test_methods_side_by_side(con, backend):
    """One column per method: drift held out on 3 of the walk beats naive (MASE below)."""
    engine = load(con, backend, {"a": WALK}, "fbs_")
    _, got = answer(engine, backend, {"nv": "backtest_mase(value, 3, naive)", "dr": "backtest_mase(value, 3, drift)"}, 12)
    c = (21 - 10) / 8
    drift = sum(abs(y - 21 - c * h) for h, y in enumerate(WALK[9:12], 1)) / 3
    assert close(got["a"][0][3], drift / (16 / 6)) and got["a"][0][3] < got["a"][0][2]


@pytest.mark.parametrize("request_, message", [
    ({"by": ["day"], "as_of": "2026-02-08"}, "backtest_mae(...) is fitted on the periods of `period`"),
    ({"by": ["day"], "as_of": "2026-02-08", "period": ["2026-01-05", "2026-02-15"], "fill": False}, "backtest_mae(...) reads every period before them"),
    ({"by": ["country"], "as_of": "2026-02-08", "period": ["2026-01-05", "2026-02-15"]}, "goes along a date key of `by`"),
])
def test_refused_without_a_period_fill_or_a_date(engine, request_, message):
    with pytest.raises(QueryError, match=re.escape(message)):
        engine.compile({**request_, "formulas": {"f": "backtest_mase(revenue, 3, naive)"}, "measures": ["f"]})


def test_the_note_says_what_was_held_out(engine):
    c = engine.compile({"formulas": {"f": "backtest_mase(revenue, 3, drift)"}, "measures": ["f"], "by": ["week"],
                        "period": ["2026-01-05", "2026-04-30"], "as_of": "2026-04-10"})
    said = [str(n) for n in c.notes if n.code == "BACKTEST"]
    assert said and "the 3 periods of week from 2026-03-16 to 2026-04-05 held out" in said[0] and "MASE" in said[0], c.notes
