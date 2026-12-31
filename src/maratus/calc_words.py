"""The calculations over the rows of the answer a formula may hold, read from its tree (docs/design/calculations-over-rows.md):
running(x), first(x), previous(x), next(x), rank(x), payback(x, target), with the keys of `by` they restart on (rank:
rank within; rank(x, all): over every row), previous(x, n) and next(x, n) n rows away, rank(x, ..., all_levels) among the rows of every level,
forecast(x, n, method, ...) with its bounds forecast_low and forecast_high (calcs_forecast_words.py), zscore(x, n) and
anomaly(x, n, k) against the n rows before, with its band expected (calcs_anomaly.py); survival(x, n) and projected(x) along the steps of life
(docs/design/survival.md); shrunk(x, n) a rate pulled towards the rate of the rows beside it (calcs_shrunk.py); streak(c) and current_streak(c)
for how many periods in a row a condition has held (calcs_streak.py)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sqlglot import exp

from .calcs_anomaly import Anomaly, anomaly_of
from .calcs_backtest import Backtest, backtest_of
from .calcs_forecast_words import LEVELS, Forecast, forecast_of
from .errors import BadFormula
from .formula import ALL_LEVELS, ALL_ROWS, REF

Calc = Literal["running", "first", "rank", "payback", "previous", "next", "average", "complete", "forecast", "backtest", "anomaly",
               "survival", "projected", "shrunk", "elapsed", "streak"]                   # a calculation over the rows of the answer
CALC_WORDS = ("running, first, rank, previous, next, payback, average, complete, lived, forecast, backtest_mae (_mase, _mape), zscore, anomaly, expected, "
              "survival, projected, shrunk, elapsed, streak and current_streak")   # as messages list them
ALONG_WORDS = "running, first, previous, next, payback, average, forecast, backtest, zscore, anomaly, expected, survival and streak"   # empty in the totals row (a rank there is 1)
Band = Literal["value", "low", "high"]
MAX_STEPS = 1000                                                       # previous(x, n), next(x, n): n up to this
MAX_TAIL = 100                                                         # projected(x, tail, n): n up to this (ChainLadder extrapolates 100 steps)
TAIL = "tail"


@dataclass(frozen=True, slots=True)
class CalcCall:
    """A calculation over the rows of the answer in a formula: running(x), first(x), previous(x), next(x), rank(x),
    each with keys of `by` after x (rank(x, category): ranked within each category; running(x, category): restarting on
    each), rank(x, all) over every row of the answer, previous(x, n) and next(x, n) n rows away, rank(x, ..., all_levels) among the rows of every level of the
    subtotals at once, payback(x, target), average(x) or average(x, weight) (over the cohorts that have lived x's life
    windows), complete(x) (whether the row's cohorts have all lived them: a flag), survival(x) or survival(x, n) (the
    Kaplan-Meier curve along the steps of life over the cohorts that have lived each step), projected(x) (x, and in the
    cells of the triangle not lived yet the chain-ladder estimate), shrunk(x, n) (the rate x / n pulled towards the rate of
    the rows beside it, beta-binomial empirical Bayes; keys after n: the rows of each of their values, `all`: every row), elapsed(key) or
    elapsed(x, key) (the share of the row's period of that calendar key gone by as_of: evenly by its days, or by x's
    profile a year back; x is then the profile to date and `target` over the whole period, formula._profiles), streak(c) (for how many periods in a row up to this one the
    condition c holds) and current_streak(c) (the same at the last whole period, in every row)."""
    kind: Calc
    x: exp.Expr
    target: exp.Expr | None = None              # payback's target, average's weight, survival's number at the start, shrunk's n
    within: tuple[str, ...] | None = None       # the keys named; None: the default (rank: the date or step it goes along; the others: every other key); (): none, every row (`all` of rank and shrunk)
    steps: int = 1                              # previous, next: how many rows away
    levels: bool = False                        # rank: among the rows of every level of subtotals and totals at once (SQL's rank over a ROLLUP)
    forecast: Forecast | None = None            # forecast(x, n, method, ...), forecast_low, forecast_high (calcs_forecast.py)
    backtest: Backtest | None = None            # backtest_mae(x, h, method, ...), backtest_mase, backtest_mape (calcs_backtest.py)
    anomaly: Anomaly | None = None              # zscore(x, n[, mad]), anomaly(x, n, k[, mad][, above | below]), expected(...) (calcs_anomaly.py)
    band: Band = "value"                        # survival_low, survival_high, projected_low, projected_high: a bound of the confidence band
    level: float = 0.95                         # ... at this level
    current: bool = False                       # current_streak(c): the run that the last whole period ends, in every row of the series
    tail: int = 0                               # projected(x, tail, n): n steps past the largest one found, the factors past the last one fitted


def _band(name: str, x: exp.Expr, args: list[exp.Expr]) -> CalcCall | None:
    """survival(x[, n]), projected(x) and their bounds `<name>_low`, `<name>_high` with an optional level last (0.8, 0.9,
    0.95, 0.99): Greenwood's band of the curve, Mack's of the projection (survival.py)."""
    kind: Calc = "survival" if name.startswith("survival") else "projected"
    band: Band = "low" if name.endswith("_low") else "high" if name.endswith("_high") else "value"
    level, tail = 0.95, 0
    if args and isinstance(args[0], exp.Column) and not args[0].table and args[0].name.lower() == TAIL:
        if kind == "survival":
            raise BadFormula(f"{name}: a tail is projected's (projected(x, {TAIL}, n)), not the curve's")
        if len(args) < 2 or not (tail := _steps(args[1]) or 0) or tail > MAX_TAIL:
            raise BadFormula(f"{name}(x, {TAIL}, n): n the steps of life past the largest one found, a whole number from 1 to {MAX_TAIL}")
        args = args[2:]
    if band != "value" and args and isinstance(args[-1], exp.Literal) and not args[-1].is_string:
        level, args = float(args[-1].this), args[:-1]
        if level not in LEVELS:
            raise BadFormula(f"{name}: the level of the band is one of {', '.join(f'{v:g}' for v in LEVELS)}")
    if len(args) > (1 if kind == "survival" else 0):
        return None
    return CalcCall(kind, x, args[0] if args else None, band=band, level=level, tail=tail)


def _keys(args: list[exp.Expr]) -> tuple[str, ...] | None:
    """The names of keys of `by` in a calculation's arguments, None when one is not a plain name."""
    if not all(isinstance(k, exp.Column) and not k.table and not k.name.startswith(REF) for k in args):
        return None
    return tuple(k.name for k in args)


def _rows_of(call: str, does: str, keys: tuple[str, ...]) -> tuple[str, ...] | None:
    """The keys a rank or a shrunk rate stays within: none of them for `all` (every row of the answer), None when it names none (its own default)."""
    if ALL_ROWS not in keys:
        return keys or None
    if len(keys) > 1:
        raise BadFormula(f"{call}, {', '.join(keys)}): `{ALL_ROWS}` {does} over every row of the answer, a key within each of its values: name one or the other")
    return ()


def _steps(arg: exp.Expr) -> int | None:
    """n of previous(x, n): a whole number from 1."""
    if isinstance(arg, exp.Literal) and not arg.is_string and arg.this.isdigit() and 1 <= int(arg.this) <= MAX_STEPS:
        return int(arg.this)
    return None


def _calc(node: exp.Expr) -> CalcCall | None:
    """The calculation over the rows of the answer a node of a formula is, or None."""
    if isinstance(node, exp.First) and node.this is not None:       # first(x) parsed as SQL's first (a formula's parser reads it as any call)
        rest = node.args.get("expression")
        keys = _keys([rest] if rest is not None else [])
        return None if keys is None else CalcCall("first", node.this, within=keys or None)
    if isinstance(node, exp.Rank) and node.expressions:
        args = node.expressions[1:]
        levels = bool(args) and isinstance(args[-1], exp.Column) and not args[-1].table and args[-1].name == ALL_LEVELS
        keys = _keys(args[:-1] if levels else args)
        return None if keys is None else CalcCall("rank", node.expressions[0], within=_rows_of("rank(x", "ranks", keys), levels=levels)
    if not isinstance(node, exp.Anonymous) or not node.expressions:
        return None
    name, args = node.name.lower(), node.expressions[1:]
    match name:
        case "payback":
            return CalcCall("payback", node.expressions[0], args[0]) if len(args) == 1 else None
        case "average":
            return CalcCall("average", node.expressions[0], args[0] if args else None) if len(args) <= 1 else None
        case "streak" | "current_streak":
            return None if args else CalcCall("streak", node.expressions[0], current=name == "current_streak")
        case "complete":
            return None if args else CalcCall("complete", node.expressions[0])
        case "elapsed":     # elapsed(month); elapsed(x, month) as formula.py reads it: elapsed(x to date, x whole, month)
            key = node.expressions[-1]
            if len(node.expressions) > 3 or not isinstance(key, exp.Column) or key.table:
                return None
            x, whole = (node.expressions[:2] if len(node.expressions) == 3 else (node.expressions[0], None))
            return CalcCall("elapsed", x, whole, within=(key.name,))
        case "forecast" | "forecast_low" | "forecast_high":
            return CalcCall("forecast", node.expressions[0], forecast=forecast_of(name, args))
        case "backtest_mae" | "backtest_mase" | "backtest_mape":
            return CalcCall("backtest", node.expressions[0], backtest=backtest_of(name, args))
        case "zscore" | "anomaly" | "expected" | "expected_low" | "expected_high":
            return CalcCall("anomaly", node.expressions[0], anomaly=anomaly_of(name, args))
        case "survival" | "survival_low" | "survival_high" | "projected" | "projected_low" | "projected_high":
            return _band(name, node.expressions[0], args)
        case "shrunk":
            keys = _keys(args[1:]) if args else None
            return None if keys is None else CalcCall("shrunk", node.expressions[0], args[0], within=_rows_of("shrunk(x, n", "pools", keys))
        case "running" | "first" | "previous" | "next":
            steps = 1
            if name in ("previous", "next") and args and isinstance(args[0], exp.Literal):
                found = _steps(args[0])
                if found is None:
                    return None
                steps, args = found, args[1:]
            keys = _keys(args)
            kind: Calc = "running" if name == "running" else "first" if name == "first" else "previous" if name == "previous" else "next"
            return None if keys is None else CalcCall(kind, node.expressions[0], within=keys or None, steps=steps)
        case _:
            return None
