"""forecast, backtest and anomaly calls over the rows of an answer (SEMANTICS section 5)."""
from __future__ import annotations

import datetime as dt
import itertools
import statistics
from typing import Any

from .calendars import trunc
from .forecast_math import MAD_SCALE, SIMPLE, croston_run, estimate, season_found, simple_estimate, smoothing, theta_run
from .vocabulary import GRAINS, Refused


class Forecasts:
    def forecast(self, side: str, values: list[Any], keys: list[tuple], ahead: int, method: str, params: list[float], x, held: int = 0, fold: int = 0, folds: int = 1) -> list[Any]:
        """forecast(x, n, method, ...): x itself in the rows before the first period that is not whole for x (the one that
        holds the day after the last day every measure of x is counted up to: whole_until), the estimate in the n rows
        from it, for each value of the other keys, fitted on the values before in the rows where x is whole (an empty one
        skipped; the line puts a value at its row's place among all the rows); _low and _high: the bounds of the line's
        prediction interval, empty before. Run as the recursions they are (the engine writes closed forms of their weights).
        `held` periods before the first forecast held out, `fold` times as many after them left out (a backtest's folds)."""
        if not self.by or self.total:
            return [None] * len(keys)
        along = self.along()
        if along is None:
            if self.level:
                return [None] * len(keys)
            raise Refused("forecast without a date in by")
        if self.no_line("forecast") or (self.level and self.names()[along] not in GRAINS):          # a subtotal level that keeps the cohorts, not the rows' date
            return [None] * len(keys)
        keys = self.with_told(keys)
        if method == "auto" and not held:
            return self.auto(side, values, keys, ahead, params, x)
        seek = "season" in params                    # `season, auto`: its length found in each series
        if seek:
            i = params.index("season")
            if method not in ("winters", "winters_mul", "snaive", "linear_season"):
                raise Refused("a season of a method without one")
            params = [*params[:i], *params[i + 2:]]
        auto = bool(params) and params[0] == "auto"
        params = params[1:] if auto else params
        want = 0 if auto else {"moving": 1, "smooth": 1, "holt": 2, "winters": 3, "winters_mul": 3, "linear": 0, "naive": 0, "drift": 0, "snaive": 0,
                               "linear_season": 0, "log_linear": 0, "theta": 1, "croston": 1, "croston_sba": 1, "damped": 3}[method]
        level = params.pop() if side and len(params) == want + 1 else 0.95
        reads = self.reads(x)
        if not held:
            self.zoned = along
        until = min([self.whole_until(r) for r in reads] or [min(self.period[1], self.as_of) if self.period else self.as_of])
        until = self.period[1] if until == dt.date.max else until             # a plan that ignores `period`: the rows go to its end
        first = trunc(self.names()[along], until + dt.timedelta(days=1))
        fit = [all(self.whole(r, k, along) for r in reads) for k in keys]
        if held:                                  # a backtest: the last `held` periods before the first forecast held out
            for _ in range(fold * held):
                first = trunc(self.names()[along], first - dt.timedelta(days=1))
            cut = first
            for _ in range(held):
                cut = trunc(self.names()[along], cut - dt.timedelta(days=1))
            self.held_span, self.held_fit, first = (cut, first), fit, cut
        season = 0
        if method in ("winters", "winters_mul", "snaive", "linear_season"):   # the season of the grain, two of them whole before the first forecast (one: snaive)
            season = {"day": 7, "week": 52, "retail_week": 52, "month": 12, "retail_month": 12, "quarter": 4, "fiscal_quarter": 4,
                      "retail_quarter": 4}.get(self.names()[along], 0)
            if not season and not seek:
                raise Refused("seasons along a year")
            bound = trunc(self.names()[along], self.last_counted(reads) + dt.timedelta(days=1))
            for _ in range(held * max(folds, 1)):
                bound = trunc(self.names()[along], bound - dt.timedelta(days=1))
            whole = self.whole_before(bound, along)
            if seek:
                most = min(60, whole // 3)
                if most < 2:
                    raise Refused("no season to look for")
            elif whole < (1 if method == "snaive" else 2) * season:
                raise Refused("fewer than two seasons")
        groups: dict[tuple, list[int]] = {}
        for j, k in enumerate(keys):
            groups.setdefault(self.of_line(k, along), []).append(j)
        out: list[Any] = [None] * len(keys)
        for rows in groups.values():
            rows = sorted(rows, key=lambda j: (keys[j][along] is None, keys[j][along]))
            past = [(n, float(values[j])) for n, j in enumerate(rows, 1)
                    if keys[j][along] is not None and keys[j][along] < first and fit[j] and values[j] is not None]
            fitted = [float(values[j]) if fit[j] and values[j] is not None else None       # every period before the first forecast, in order
                      for j in rows if keys[j][along] is not None and keys[j][along] < first]
            if seek:
                season = season_found(fitted, most)
                if not held:
                    for j in rows:
                        self.lengths[keys[j][:len(self.by)]] = season if season > 1 else None
            if method in ("croston", "croston_sba") and auto:              # a factor of its own for the values and for the periods between them
                past = [(-3, croston_run(fitted))]
                if not held:
                    for j in rows:
                        self.chosen[keys[j][:len(self.by)]] = past[0][1][1:] if past[0][1] else (None, None)
            elif method in SIMPLE and not (auto or (side and method in ("theta", "damped"))):    # closed forms of their own (simple_estimate)
                past = [(-1, fitted)]
            elif method in ("winters", "winters_mul") or auto or (side and method in ("smooth", "holt", "theta", "damped")):   # the smoothing run
                seq = list(fitted)
                if not season:
                    seq = [v for v in seq if v is not None]
                while seq and seq[0] is None:
                    seq.pop(0)
                past = [(0, smoothing("smooth" if method == "theta" else method, None if auto else params, seq, season))]     # estimate reads the state run
                if method == "theta":                     # and the line's slope over the places
                    past.append((-2, fitted))
                if auto and not held:
                    for j in rows:
                        self.chosen[keys[j][:len(self.by)]] = past[0][1][-1] if past[0][1] is not None else (None, None, None)
            step = 0
            for n, j in enumerate(rows, 1):
                day = keys[j][along]
                if day is not None and day < first:
                    out[j] = None if side or values[j] is None else float(values[j])
                elif day is not None and (step := step + 1) <= ahead:       # the n rows from the first period forecast
                    out[j] = (None if past and past[0] == (-3, None) else past[0][1][0] * (1 - past[0][1][2] / 2 * (method == "croston_sba"))
                              if past and past[0][0] == -3 else simple_estimate(method, params, past[0][1], step, side, level, season) if past and past[0][0] == -1 else
                              theta_run(past, step, side, level) if method == "theta" else estimate(method, params, past, step, n, side, level))
                    if not held:
                        self.zones.add(keys[j][:len(self.by)])
        return out

    def whole_before(self, bound: dt.date, along: int) -> int:
        """The periods of the key of `by` at `along` that start in `period` before `bound`."""
        d, whole = self.period[0], 0
        while d < bound:
            whole += trunc(self.names()[along], d) == d
            d += dt.timedelta(days=1)
        return whole

    def auto(self, side: str, values: list[Any], keys: list[tuple], ahead: int, params: list, x) -> list[Any]:
        """forecast(x, n, auto): for each series the method among naive, snaive, drift, linear, log_linear and
        linear_season (the simplest first) whose estimates of the last h whole periods before the first one forecast (h:
        n, at most half of the whole periods of `period` before as_of's first period forecast), fitted on the periods
        before them, have the smallest mean absolute error against their values (as a share of the series' largest
        absolute value before the forecast, to 9 places, ties to the earlier); a method leaves the race for every series
        when its seasons are refused, for one when its estimate is empty in a period held out that has a value or in a
        period forecast. Its forecast (or bound) on all the periods; none: empty in the periods forecast. auto, smoothing:
        smooth, holt, damped and winters after them, each with the factors of its grid."""
        if params and params[0] == "auto":
            raise Refused("auto with auto")
        wide, params = params[:1] == ["smoothing"], params[params[:1] == ["smoothing"]:]
        level = params[-1] if side and params else 0.95
        if len(params) > (1 if side else 0):
            raise Refused("auto with numbers")
        along, grain = self.along(), self.names()[self.along()]
        bound = trunc(grain, self.last_counted(self.reads(x)) + dt.timedelta(days=1))
        held = min(ahead, self.whole_before(bound, along) // 2)
        if held < 1:
            raise Refused("auto with fewer than two whole periods")
        reads = self.reads(x)
        fit = [all(self.whole(r, k, along) for r in reads) for k in keys]
        races = []
        grids = ("smooth", "holt", "damped", "winters")
        for method in ("naive", "snaive", "drift", "linear", "log_linear", "linear_season", *(grids if wide else ())):
            how = ["auto"] if method in grids else []
            self.chosen = {}
            try:
                back = self.forecast("", values, keys, held, method, [*how], x, held=held)
                cut, first = self.held_span
                ahead_ = self.forecast("", values, keys, ahead, method, [*how], x)
                bounds = self.forecast(side, values, keys, ahead, method, [*how, level], x) if side else ahead_
            except Refused:
                continue
            races.append((method, back, ahead_, bounds, self.chosen))
        self.chosen = {}
        groups: dict[tuple, list[int]] = {}
        for j, k in enumerate(keys):
            groups.setdefault(self.of_line(k, along), []).append(j)
        out: list[Any] = [None] * len(keys)
        for rows in groups.values():
            rows = sorted(rows, key=lambda j: (keys[j][along] is None, keys[j][along]))
            dated = [j for j in rows if keys[j][along] is not None]
            kept = [j for j in dated if cut <= keys[j][along] < first and fit[j] and values[j] is not None]
            before = [abs(float(values[j])) for j in dated if keys[j][along] < first and fit[j] and values[j] is not None]
            scale = max(before, default=0.0) or 1.0
            zone = [j for j in dated if keys[j][along] >= first][:ahead]
            scores = []
            for n, (method, back, est, *_) in enumerate(races):
                if not kept or any(back[j] is None for j in kept) or any(est[j] is None for j in zone):
                    continue
                mae = sum(abs(float(values[j]) - back[j]) for j in kept) / len(kept)
                scores.append((round(mae / scale, 9) if mae < 1e12 * scale else 1e12, n))
            won = min(scores) if scores else None
            for j in rows:
                if won is not None:
                    out[j] = races[won[1]][3][j]
                    self.methods[keys[j][:len(self.by)]] = name = races[won[1]][0]
                    a, b, c = (*(races[won[1]][4].get(keys[j][:len(self.by)]) or ()), None, None, None)[:3]
                    k = {"smooth": 1, "holt": 2, "damped": 3, "winters": 3}.get(name, 0)
                    self.wide[keys[j][:len(self.by)]] = (a if k else None, b if k > 1 else None, c if name == "winters" else None, c if name == "damped" else None)
                elif not side and keys[j][along] is not None and keys[j][along] < first:
                    out[j] = None if values[j] is None else float(values[j])
        return out

    def backtest(self, error: str, values: list[Any], keys: list[tuple], held: int, method: str, params: list, x, fold: int = 0, folds: int = 1) -> list[Any]:
        """backtest_mae(x, h, method, ...), _mase, _mape: the method fitted on the whole periods before the last h whole ones
        before the first period a forecast would fill, its estimates of those h compared with their values (whole, not
        empty): the mean absolute error; over the mean absolute step between neighbouring periods fitted (MASE); the mean
        |error / value| (MAPE), empty for a series with a value held out at 0. The same on every row of a series.
        `fold` of `folds`: that of the h periods `fold` times h earlier."""
        if not self.by or self.total:
            return [None] * len(keys)
        if self.level and (self.along() is None or self.no_line("backtest") or self.names()[self.along()] not in GRAINS):
            return [None] * len(keys)
        if folds > 1 and self.along() is not None:
            bound = trunc(self.names()[self.along()], self.last_counted(self.reads(x)) + dt.timedelta(days=1))
            if self.whole_before(bound, self.along()) <= folds * held:
                raise Refused("fewer whole periods than the folds hold out")
        est = self.forecast("", values, keys, held, method, list(params), x, held, fold, folds)
        if not self.by or self.along() is None:
            return est
        along, (cut, first), fit = self.along(), self.held_span, self.held_fit
        keys = self.with_told(keys)
        groups: dict[tuple, list[int]] = {}
        for j, k in enumerate(keys):
            groups.setdefault(self.of_line(k, along), []).append(j)
        out: list[Any] = [None] * len(keys)
        for rows in groups.values():
            rows = sorted(rows, key=lambda j: (keys[j][along] is None, keys[j][along]))
            train = [float(values[j]) if fit[j] and values[j] is not None else None for j in rows if keys[j][along] is not None and keys[j][along] < cut]
            steps = [abs(b - a) for a, b in itertools.pairwise(train) if a is not None and b is not None]
            kept = [(float(values[j]), est[j]) for j in rows if keys[j][along] is not None and cut <= keys[j][along] < first
                    and fit[j] and values[j] is not None]
            pairs = [(a, e) for a, e in kept if e is not None]
            mae = sum(abs(a - e) for a, e in pairs) / len(pairs) if pairs else None
            match error:
                case "mae":
                    got = mae
                case "mase":
                    scale = sum(steps) / len(steps) if steps else None
                    got = mae / scale if mae is not None and scale else None
                case _:
                    got = (None if not pairs or any(round(a, 9) == 0 for a, _ in kept) else sum(abs((a - e) / a) for a, e in pairs) / len(pairs))
            for j in rows:
                out[j] = got
        return out

    def anomaly(self, values: list[Any], keys: list[tuple], n: int, k: float | None, robust: bool, x, kind: str = "zscore", side: str = "") -> list[Any]:
        """zscore(x, n): x minus the mean of the n rows before it along the key (as running's), for each value of the
        other keys, over their sample standard deviation; with mad, minus their median over 1.4826 times the median of
        the distances from it; empty unless all n rows are there with values, and where they do not vary. anomaly(x, n,
        k): whether that is beyond k either way (above: above k; below: below -k). expected(x, n), expected_low(x, n, k),
        expected_high(x, n, k): the mean (median), minus and plus k deviations, where the score has a value."""
        if not self.by or self.total:
            return [None] * len(keys)
        along = self.along()
        if along is None:
            if self.level:
                return [None] * len(keys)
            raise Refused("zscore without a date in by")
        if self.no_line("zscore"):
            return [None] * len(keys)
        keys = self.with_told(keys)
        reads = self.reads(x)                  # a row where x is not whole is not scored, nor read by a score
        values = [v if all(self.whole(r, key, along) for r in reads) else None for v, key in zip(values, keys)]
        groups: dict[tuple, list[int]] = {}
        for j, key in enumerate(keys):
            groups.setdefault(self.of_line(key, along), []).append(j)
        out: list[Any] = [None] * len(keys)
        for rows in groups.values():
            rows = sorted(rows, key=lambda j: (keys[j][along] is None, keys[j][along]))
            for pos, j in enumerate(rows):
                before = [values[i] for i in rows[max(0, pos - n):pos]]
                if pos < n or values[j] is None or any(v is None for v in before):
                    continue
                xs, v = [float(b) for b in before], float(values[j])
                if robust:
                    mid = statistics.median(xs)
                    dev = statistics.median([abs(b - mid) for b in xs])
                    spread = None if dev == 0 else MAD_SCALE * dev
                else:
                    mid, spread = statistics.fmean(xs), None if max(xs) == min(xs) else statistics.stdev(xs)
                if spread is None:
                    continue
                z = (v - mid) / spread
                match kind:
                    case "zscore":
                        out[j] = z
                    case "anomaly":
                        z = round(z, 9)
                        out[j] = z > k if side == "above" else z < -k if side == "below" else abs(z) > k
                    case "expected":
                        out[j] = mid
                    case "expected_low" | "expected_high":
                        out[j] = mid + (k if kind == "expected_high" else -k) * spread
        return out
