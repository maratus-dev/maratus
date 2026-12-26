"""forecast(x, n, auto): the method chosen for each series by its error on the periods held out (docs/design/forecasts.md,
"The method chosen for each series"). The candidates are the methods without factors to search, the simplest first, and
with forecast(x, n, auto, smoothing) after them simple smoothing, Holt's trend, the damped trend and Holt-Winters' additive
seasons, each with its factors chosen by the grid on the periods it is fitted on (calcs_smooth.py: two runs each);
each is fitted on the whole periods before the last h ones (h: n, at most half of the whole periods), its estimates of
those h compared with their values (the mean absolute error, the order MASE gives within a series), and the one with
the smallest error forecasts the n periods, fitted again on all the whole periods. A candidate whose estimate is empty
in a period held out or forecast leaves the race for that series. All of it in the statement: each candidate's two
forecasts (calcs_forecast.forecast_sql_t) are columns of the step `wb`, their errors windows over them in the step `wc`
(calcs_backtest.Held), the choice a CASE in the row's expression."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t
from .calcs_backtest import Held, back, cut_sql_t
from .calcs_forecast import forecast_sql_t, whole_periods
from .calcs_forecast_words import Forecast, Method
from .calcs_held import Pick
from .calcs_smooth import SEASONS, Run, estimate_sql_t, factors_of
from .dialect import DuckDB
from .errors import Conflict
from .notes import Note
from .sqltree import Piece

if TYPE_CHECKING:
    from .model import Calendar
    from .request import Key

CANDIDATES: tuple[Method, ...] = ("naive", "snaive", "drift", "linear", "log_linear", "linear_season")   # the simplest first: ties go to it
SEARCHED: tuple[Method, ...] = ("smooth", "holt", "damped", "winters")     # with `smoothing`, after them: their factors chosen by the grid
NEEDS: dict[Method, int] = {"snaive": 1, "linear_season": 2, "winters": 2}    # the seasons of whole periods a candidate is fitted on at least


@dataclass(frozen=True, slots=True)
class Race:
    """The candidates of forecast(x, n, auto) on a request: `held` the periods held out, `runs` the candidates that can run
    with their season (m; 0 without one), `out` those that cannot on any series, and why."""
    held: int
    runs: tuple[tuple[Method, int], ...]
    out: tuple[tuple[Method, str], ...]


def race(f: Forecast, key: Key, period: tuple[dt.date, dt.date], first: dt.date, cal: Calendar) -> Race:
    """The race of forecast(x, n, auto) along `key`, the first period forecast `first` at the latest (as_of's): h the
    forecast's own n, at most half of the whole periods of `period` before it (refused with fewer than two), and the
    seasonal candidates that keep enough seasons in the part fitted before the periods held out."""
    whole = whole_periods(key.grain, period, first, cal)
    held = min(f.ahead, whole // 2)
    if held < 1:
        raise Conflict(f"forecast(x, {f.ahead}, auto) chooses the method by its error on the last whole periods before the first one forecast, fitted "
                       f"on those before them: `period` holds {whole} whole period{'s' if whole != 1 else ''} of {key.name} before {first}, two at least: "
                       f"give a longer `period`")
    fitted = whole_periods(key.grain, period, back(first, held, key.grain, cal), cal)
    runs: list[tuple[Method, int]] = []
    out: list[tuple[Method, str]] = []
    for c in (*CANDIDATES, *SEARCHED) if f.wide else CANDIDATES:
        need = NEEDS.get(c, 0)
        m = SEASONS.get(key.grain, 0) if need else 0
        if need and not m:
            out.append((c, f"{key.name} has no season inside it"))
        elif need and fitted < need * m:
            out.append((c, f"its season of {m} periods needs {need * m} whole periods fitted, and {fitted} are before the {held} held out"))
        else:
            runs.append((c, m))
    return Race(held, tuple(runs), tuple(out))


def _worst() -> exp.Expr:
    """An error past this many times the series' largest value counts as this (round(...) of a double stays finite)."""
    return t.cast(exp.Literal(this="1e12", is_string=False), "DOUBLE")


def auto_sql_t(f: Forecast, r: Race, key: str, first: Piece, cut: Piece, fit: Piece, v: Piece, partition: Sequence[Piece], pre: list[exp.Expr],
               hidden: list[exp.Expr], backs: Held, smoothing: list[Run], others: tuple[str, ...], d: DuckDB) -> tuple[exp.Expr, exp.Expr | None]:
    """The forecast (or a bound) of the method chosen in a row of the answer, and where it is an estimate, as trees. `cut`:
    the first period held out; the others as forecast_sql_t's. Each candidate's estimates of the periods held out
    (`<p>b<i>`) and of those forecast (`<p>f<i>`, a bound `<p>s<i>`) go to `backs`, its error to `backs.later` (`<p>k<i>`:
    the mean absolute error over the series' largest absolute value before the first period forecast, rounded to 9
    places; empty where the candidate leaves the race), the SQL of the method chosen (and of its factors, with the smoothing
    methods in the race) to `backs.picks`. A candidate whose factors are chosen adds its two runs to `smoothing` (`others`:
    the columns of the other keys)."""
    p = f"__au{len(backs.picks)}"
    ran: list[Run | None] = []
    a, y = f"{p}a", f"{p}y"

    def col(name: str) -> exp.Column:
        return t.col(name, quoted=False)

    def key_col() -> exp.Column:
        return t.col(key, quoted=False)

    def before() -> exp.Expr:
        return t.and_(t.compare(key_col(), "<", t.fresh(first)), t.paren(t.fresh(fit)))

    def held() -> exp.Expr:
        return t.and_(t.compare(key_col(), ">=", t.fresh(cut)), t.compare(key_col(), "<", t.fresh(first)), t.paren(t.fresh(fit)))

    pre.append(t.alias(t.cast(t.case([(held(), t.fresh(v))]), "DOUBLE"), a, quoted=False))    # the values held out
    pre.append(t.alias(t.cast(t.case([(before(), t.fresh(v))]), "DOUBLE"), y, quoted=False))    # every value before the forecast

    def over(fn: Piece) -> exp.Window:
        return t.window(fn, partition)

    def scale() -> exp.Expr:
        return t.func("coalesce", t.func("nullif", over(t.agg("max", t.func("abs", col(y)))), t.lit(0)), t.lit(1))

    zone: exp.Expr | None = None
    for i, (c, m) in enumerate(r.runs):
        grid, n = c in SEARCHED, len(smoothing)
        sql, held_zone = forecast_sql_t(Forecast("value", r.held, c, chosen=grid), key, cut, fit, v, partition, pre, hidden, smoothing, others, m)
        smoothing[n:] = [replace(x, held=True) for x in smoothing[n:]]
        backs.append(t.alias(t.case([(held_zone, sql)]), f"{p}b{i}", quoted=False))
        sql, at = forecast_sql_t(Forecast("value", f.ahead, c, chosen=grid), key, first, fit, v, partition, pre, hidden, smoothing, others, m)
        ran.append(smoothing[-1] if grid else None)
        backs.append(t.alias(sql, f"{p}f{i}", quoted=False))
        if f.side != "value" and (run := ran[-1]) is not None:        # the bound from the run the value is read from
            backs.append(t.alias(t.case([(t.fresh(at), estimate_sql_t(run, run.step, f.side, f.level))]), f"{p}s{i}", quoted=False))
        elif f.side != "value":
            sql, _ = forecast_sql_t(Forecast(f.side, f.ahead, c, (), f.level), key, first, fit, v, partition, pre, hidden, season=m)
            backs.append(t.alias(sql, f"{p}s{i}", quoted=False))
        zone = zone if zone is not None else at
    for i in range(len(r.runs)):
        assert zone is not None
        b, e = f"{p}b{i}", f"{p}f{i}"

        def valid(z: exp.Expr = zone, b: str = b, e: str = e) -> exp.Expr:
            present = t.compare(over(t.agg("count", col(a))), ">", t.lit(0))
            lacking = t.agg("count", t.case([(t.and_(t.not_(t.is_null(col(a))), t.is_null(col(b))), t.lit(1))]))
            ahead_missing = t.agg("count", t.case([(t.and_(t.fresh(z), t.is_null(col(e))), t.lit(1))]))
            return t.and_(present, t.compare(over(lacking), "=", t.lit(0)), t.compare(over(ahead_missing), "=", t.lit(0)))

        def mae(b: str = b) -> exp.Expr:
            return over(t.agg("avg", t.func("abs", t.minus(col(a), col(b)))))

        error = t.case([(valid(), t.case([(t.compare(mae(), "<", t.times(_worst(), scale())),
                                             t.func("round", t.div(mae(), scale()), t.lit(9)))], _worst()))])
        backs.later.append(t.alias(error, f"{p}k{i}", quoted=False))
    assert zone is not None
    backs.picks.append(Pick("method", _pick([t.lit(c) for c, _ in r.runs], p)))
    if f.wide:                   # the factors of the method chosen, empty where it has none (the damped trend's third is phi)
        def factor(j: int, damped: bool) -> exp.Expr:
            return _pick([d.null_of_t("DOUBLE") if run is None or j >= factors_of(run.method) or (j == 2 and damped != (run.method == "damped"))
                          else col(run.factor(j)) for run in ran], p)

        backs.picks += [Pick("alpha", factor(0, False)), Pick("beta", factor(1, False)), Pick("gamma", factor(2, False)), Pick("phi", factor(2, True))]
    if f.side == "value":        # x itself before the periods forecast (every candidate's column has it there)
        return t.case([(zone, _pick([col(f"{p}f{i}") for i in range(len(r.runs))], p))], col(f"{p}f0")), t.fresh(zone)
    return _pick([col(f"{p}s{i}") for i in range(len(r.runs))], p), t.fresh(zone)


def _pick(values: Sequence[exp.Expr], p: str) -> exp.Expr:
    """The value of the candidate with the smallest error (`<p>k<i>`), ties to the earlier one; empty where none runs."""
    k = [f"{p}k{i}" for i in range(len(values))]

    def at(name: str) -> exp.Column:
        return t.col(name, quoted=False)

    def wins(i: int) -> exp.Expr:
        return t.and_(t.not_(t.is_null(at(k[i]))),
                      *(t.paren(t.or_(t.is_null(at(k[j])), t.compare(at(k[i]), "<" if j < i else "<=", at(k[j])))) for j in range(len(k)) if j != i))

    return t.case([(wins(i), t.fresh(v)) for i, v in enumerate(values)])


def auto_call_t(f: Forecast, key: Key, along: str, first: Piece, day: dt.date | None, fit: Piece, v: Piece, partition: Sequence[Piece],
                pre: list[exp.Expr], hidden: list[exp.Expr], backs: Held, period: tuple[dt.date, dt.date], bound: dt.date, cal: Calendar,
                d: DuckDB, runs: list[Run], others: tuple[str, ...]) -> tuple[exp.Expr, exp.Expr | None, Note]:
    """forecast(x, n, auto) in a row of the answer along `along` (the column of `key`): its
    SQL, where it is an estimate, and its note. `first`: the first period forecast as SQL, `day` as a date when the
    request's dates decide it; `bound` as_of's first period forecast, at the latest."""
    r = race(f, key, period, bound, cal)
    cut, cut_day = cut_sql_t(first, day, r.held, key, cal, d)
    sql, zone = auto_sql_t(f, r, along, first, cut, fit, v, partition, pre, hidden, backs, runs, others, d)
    return sql, zone, auto_note(f, r, key, cut_day, day)


def auto_note(f: Forecast, r: Race, key: Key, cut: dt.date | None, first: dt.date | None) -> Note:
    """What forecast(x, n, auto) did: the candidates, the periods held out, the error, the ties, those left out and why."""
    what = {"value": "forecast", "low": "forecast_low", "high": "forecast_high"}[f.side]
    h = f"{r.held} period{'s' if r.held > 1 else ''}"
    where = (f"{key.name} from {first} on" if first is not None else
             f"{key.name} from the one that holds the day after the last day counted (the end of `period`, as_of, or the last day of the data, the earliest)")
    held = (f"the {h} from {cut} to {first - dt.timedelta(days=1)}" if cut is not None and first is not None else f"the last {h} before them")
    left = "".join(f"; {c} left out: {why}" for c, why in r.out)
    grids = (f"; the factors of {', '.join(c for c, _ in r.runs if c in SEARCHED)} chosen among 0.1, 0.2, ..., 0.9 (phi among 0.8, 0.85, 0.9, 0.95, "
             f"0.98) by the smallest sum of the squared one-step errors over the periods each is fitted on, those of the method chosen in the "
             f"columns <measure>__alpha, __beta, __gamma, __phi (empty where it has none)") if f.wide else ""
    return Note("FORECAST", f"{what}(..., {f.ahead}, auto{', smoothing' if f.wide else ''}): estimates in the rows flagged is_forecast, {f.ahead} period{'s' if f.ahead > 1 else ''} of "
                f"{where}, by the method chosen for each series among {', '.join(c for c, _ in r.runs)}{left}: each fitted on the whole periods of "
                f"`period` before {held}, held out, and the one with the smallest mean absolute error on them (the order MASE gives: one scale per "
                f"series; compared as a share of the series' largest value to 9 places, ties to the one named first) fitted again on every whole "
                f"period before the forecast" + (", its interval" if f.side != "value" else "") + "; a method whose estimate is empty in a period held "
                "out or forecast (too few values, an empty period of the last season, a value at or below 0 for log_linear) leaves the race for that "
                "series, and a series where none runs, or with no value held out, has no estimate; the method chosen is in the column "
                "<measure>__method of the measures that show it" + grids + ("; before the periods forecast the value itself" if f.side == "value" else ""))
