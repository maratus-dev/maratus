"""Backtests of the forecast methods (docs/design/forecasts.md, "A backtest: which method to trust"):
backtest_mae(x, h, method, ...), backtest_mase(...) and backtest_mape(...) hold out the last h whole periods before the
first period a forecast would fill, fit the method on the whole periods before them, forecast the h periods and give the
error of the estimates against their values: on every row of the series, as a calculation over the rows of the answer.
The estimates of the periods held out are the forecast's own SQL (calcs_forecast.forecast_sql_t) with its first period
moved back h periods, computed a step after its windows (the CTE `wb`: `backs`), and the error a window over them."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, assert_never

from sqlglot import exp

from . import sqltree as t
from .calcs_forecast import forecast_sql_t, season, season_words, whole_periods
from .calcs_forecast_words import Forecast, forecast_of
from .calcs_held import Held
from .dates import _start
from .dialect import DuckDB
from .errors import BadFormula, Conflict
from .model import Calendar, Unit
from .notes import Note
from .sqltree import Piece

if TYPE_CHECKING:
    from .calcs_smooth import Run
    from .request import Key

__all__ = ["WORDS", "Backtest", "Held", "back", "backtest_call_t", "backtest_note", "backtest_of", "backtest_sql_t", "cut_sql_t"]

Error = Literal["mae", "mase", "mape"]
WORDS = ("backtest_mae", "backtest_mase", "backtest_mape")
FOLDS = "folds"          # backtest_mae(x, h, method, ..., folds, k): the last k * h periods, held out h at a time
MAX_FOLDS = 20
UNSHIFTED = ("retail_month", "retail_quarter")      # periods of unequal weeks: SQL moves no date by them (dialect.shift)


@dataclass(frozen=True, slots=True)
class Backtest:
    """backtest_<error>(x, h, method, ...): the error of `forecast` (its `ahead` the periods held out) on them; with
    `folds` k, the average of the errors of k such backtests one after another, the last k * h periods."""
    error: Error
    forecast: Forecast
    folds: int = 1

    def describe(self) -> str:
        match self.error:
            case "mae":
                return "the mean absolute error"
            case "mase":
                return ("the mean absolute error over the mean absolute step from one period to the next among the periods fitted "
                        "(MASE, Hyndman and Koehler 2006: below 1 the method beats the naive one-step forecast)")
            case "mape":
                return ("the mean of |error / value|, a fraction (0.12 is 12 %), empty for a series with a value held out at 0 "
                        "(to 9 places: the error over 0 has no value)")
            case _:
                assert_never(self.error)


def backtest_of(name: str, args: list[exp.Expr]) -> Backtest:
    """The backtest of backtest_mae(x, h, method, ...) and its kin from the arguments after x (as forecast's), `folds, k`
    last."""
    folds = 1
    if len(args) > 1 and isinstance(word := args[-2], exp.Column) and not word.table and word.name.lower() == FOLDS:
        k = args[-1]
        if not (isinstance(k, exp.Literal) and not k.is_string and k.this.isdigit() and 2 <= int(k.this) <= MAX_FOLDS):
            raise BadFormula(f"{name}(x, h, method, ..., {FOLDS}, k): k the folds, a whole number from 2 to {MAX_FOLDS} (one fold: leave it out): "
                             f"the last k * h whole periods held out, h at a time")
        folds, args = int(k.this), args[:-2]
    error: Error = "mae" if name == "backtest_mae" else "mase" if name == "backtest_mase" else "mape"
    f = forecast_of(name, args)
    if f.method == "auto":
        raise BadFormula(f"{name}(x, h, auto): forecast(x, n, auto) chooses the method by a backtest already, and a backtest of it would hold out "
                         f"the periods twice: backtest its candidates side by side ({name}(x, h, naive), drift, snaive, linear, log_linear, linear_season)")
    return Backtest(error, f, folds)


def back(day: dt.date, h: int, grain: Unit, cal: Calendar) -> dt.date:
    """The first day of the period h periods of `grain` before the one that starts on `day`."""
    for _ in range(h):
        day = day - dt.timedelta(days=1) if grain == "day" else _start(grain, day - dt.timedelta(days=1), cal)
    return day


def cut_sql_t(first: Piece, day: dt.date | None, h: int, key: Key, cal: Calendar, d: DuckDB) -> tuple[exp.Expr, dt.date | None]:
    """The first period held out, h periods before the first period a forecast would fill
    (`first`, SQL; `day` that date when the request's dates decide it), as SQL tree and as a date when it is one."""
    if day is not None:
        cut = back(day, h, key.grain, cal)
        return d.date_t(cut), cut
    if key.grain in UNSHIFTED:
        raise Conflict(f"backtest(...) by {key.name}: the first period forecast is decided by a fact's last day of data, and SQL moves no "
                       f"date back by {key.grain}s (they are 4 or 5 weeks): backtest by retail_week or a calendar month")
    return d.shift_t(first, -h, key.grain), None


def backtest_sql_t(bt: Backtest, key: str, first: Piece, cut: Piece, fit: Piece, v: Piece, partition: Sequence[Piece], pre: list[exp.Expr],
                   hidden: list[exp.Expr], backs: Held, runs: list[Run], others: tuple[str, ...], season: int) -> exp.Expr:
    """The error of a backtest in a row of the answer (the same on every row of the series), as a tree. The forecast
    fitted on the whole rows before `cut` (its y and z in `pre`, its windows in `hidden`, a run in `runs` marked held:
    its factors are not the measure's columns), its estimate in the periods held out a column of `backs` (computed over
    the rows with those windows); the values held out (whole, before `first`) a column of `pre`, the steps the MASE is
    scaled by a column of `hidden`."""
    def col(name: str) -> exp.Column:
        return t.col(name, quoted=False)

    def key_col() -> exp.Column:
        return t.col(key, quoted=False)

    y = f"__fc{len(pre)}y"
    ran = len(runs)
    sql, zone = forecast_sql_t(bt.forecast, key, cut, fit, v, partition, pre, hidden, runs=runs, others=others, season=season,
                               seasons=backs.seasons)
    runs[ran:] = [replace(r, held=True) for r in runs[ran:]]
    n = len(backs)
    e, a, q = f"__bt{n}e", f"__bt{n}a", f"__bt{n}q"
    backs.append(t.alias(t.case([(zone, sql)]), e, quoted=False))
    held = t.and_(t.compare(key_col(), ">=", t.fresh(cut)), t.compare(key_col(), "<", t.fresh(first)), t.paren(t.fresh(fit)))
    pre.append(t.alias(t.cast(t.case([(held, t.fresh(v))]), "DOUBLE"), a, quoted=False))
    previous = t.framed(t.agg("max", col(y)), partition, [t.ordered(key_col())], (1, "PRECEDING", 1, "PRECEDING"))
    hidden.append(t.alias(previous, q, quoted=False))

    def over(fn: Piece) -> exp.Window:
        return t.window(fn, partition)

    def mae() -> exp.Expr:
        return over(t.agg("avg", t.func("abs", t.minus(col(a), col(e)))))

    match bt.error:
        case "mae":
            return mae()
        case "mase":
            def steps() -> exp.Expr:
                return over(t.agg("avg", t.func("abs", t.minus(col(y), col(q)))))

            return t.div(mae(), t.func("nullif", steps(), t.lit(0)))
        case "mape":
            def zero_count() -> exp.Expr:
                return over(t.agg("count", t.case([(t.compare(t.func("round", col(a), t.lit(9)), "=", t.lit(0)), t.lit(1))])))

            def ratio() -> exp.Expr:
                relative = t.div(t.paren(t.minus(col(a), col(e))), t.func("nullif", col(a), t.lit(0)))
                return over(t.agg("avg", t.func("abs", relative)))

            return t.case([(t.compare(zero_count(), "=", t.lit(0)), ratio())])
        case _:
            assert_never(bt.error)


def backtest_call_t(bt: Backtest, key: Key, along: str, first: Piece, day: dt.date | None, fit: Piece, v: Piece, partition: Sequence[Piece],
                    pre: list[exp.Expr], hidden: list[exp.Expr], backs: Held, runs: list[Run], others: tuple[str, ...],
                    period: tuple[dt.date, dt.date], bound: dt.date, cal: Calendar, d: DuckDB) -> tuple[exp.Expr, Note]:
    """A backtest in a row of the answer along `along` (the column of `key`), and its note. `first`: the first
    period a forecast would fill as SQL, `day` as a date when the request's dates decide it; `bound` as_of's, at the latest.
    Its folds go back from `first`, h periods each: the k-th holds out the h periods before those of the one after it
    and is fitted on every whole period before them, as statsforecast's cross_validation(h, step_size=h, n_windows=k)
    does; the errors of the folds averaged, empty when one has none (fewer folds would read as k)."""
    f = bt.forecast
    held = bt.folds * f.ahead
    if bt.folds > 1 and (whole := whole_periods(key.grain, period, bound, cal)) <= held:
        raise Conflict(f"backtest_{bt.error}(..., {f.ahead}, {f.method}, ..., {FOLDS}, {bt.folds}) holds out {held} whole periods of {key.name} and fits "
                       f"the first fold on those before them: `period` holds {whole} before {bound}: give a longer `period` or fewer folds")
    m = season(f, key, period, back(bound, held, key.grain, cal), cal)
    end, errors, last = first, [], None
    for n in range(1, bt.folds + 1):
        cut, cut_day = cut_sql_t(first, day, n * f.ahead, key, cal, d)
        errors.append(backtest_sql_t(bt, along, end, cut, fit, v, partition, pre, hidden, backs, runs, others, m))
        last, end = cut_day if n == 1 else last, cut
    if bt.folds == 1:
        return errors[0], backtest_note(bt, key, last, day, m)
    total: exp.Expr = t.paren(errors[0])
    for e in errors[1:]:
        total = t.plus(total, t.paren(e))
    return t.div(t.paren(total), t.lit(bt.folds)), backtest_note(bt, key, last, day, m)


def backtest_note(bt: Backtest, key: Key, cut: dt.date | None, first: dt.date | None, season: int) -> Note:
    """What a backtest's values are: which periods were held out, the method fitted on which, the error."""
    f = bt.forecast
    h = f"{f.ahead} period{'s' if f.ahead > 1 else ''}"
    where = (f"the {h} of {key.name} from {cut} to {first - dt.timedelta(days=1)}" if cut is not None and first is not None else
             f"the last {h} of {key.name} before the one that holds the day after the last day counted (the end of `period`, as_of, or the last day "
             f"of the data, the earliest)")
    folds = (f"; the average of {bt.folds} folds: the {bt.folds * f.ahead} periods before the first one a forecast would fill, {f.ahead} at a time, "
             f"each fold's method fitted on every whole period of `period` before it (the periods given here are the last fold's), empty when a "
             f"fold has no error" if bt.folds > 1 else "")
    return Note("BACKTEST", f"backtest_{bt.error}(..., {f.ahead}, {f.method}{f', {FOLDS}, {bt.folds}' if bt.folds > 1 else ''}): {where} held out, {f.describe()} fitted on the whole periods of `period` "
                f"before them{f', {season_words(f, season)}' if season else ''}"
                f"{' (the factors chosen on those periods)' if f.chosen else ''}, the {f.ahead} estimates compared with the values of the periods held out "
                f"that are whole and not empty: {bt.describe()}{folds}; the same on every row of each series")
