"""Forecasts along a date in a formula (docs/design/forecasts.md): forecast(x, n, method, ...) carries x n periods past
the last period complete by as_of, with a moving average, simple or Holt exponential smoothing, or a least-squares line;
forecast_low and forecast_high are the bounds of the line's prediction interval. The rows they fill are flagged
is_forecast, and the rows `fill` adds reach them past `period` (the measures still count `period` only). All of it window functions over the
rows of the answer: smoothing is a weighted sum of the past periods whose weights are closed forms in the number of periods after each (powers of the
factors), so it is one statement on every database, without a recursive CTE (ClickHouse has none that recurses over rows).

The words are read in calcs_forecast_words.py, the closed forms written in calcs_lines.py and calcs_simple.py, the smoothing
that runs over the rows in calcs_smooth.py, the columns of what `auto` chose in calcs_chosen.py."""
from __future__ import annotations

import datetime as dt
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, assert_never

from sqlglot import exp

from . import sqltree as t
from .calcs_along import along, cut, laid_out
from .calcs_chosen import chosen_columns, chosen_sql_t, owned_t
from .calcs_forecast_words import SEASONAL, Forecast, Method
from .calcs_lines import holt_t, line_t, num
from .calcs_season import REPEATS, Found, longest
from .calcs_simple import SIMPLE, Names, croston_chosen_t, simple_sql_t, skipped_of, theta_drift, theta_hidden
from .calcs_smooth import SEASONS, Run, Smoother, estimate_sql_t
from .dates import MAX_SPINE, _after, _periods, _start
from .errors import Conflict, NeedsPeriod
from .model import Calendar, Model, Unit
from .notes import Note
from .request_keys import tells
from .sqltree import Piece

if TYPE_CHECKING:             # request_formulas.py reads formulas through calc_words.py, which reads this module
    from .request import Key, Query

__all__ = ["Forecast", "Horizon", "Method", "backtested", "chosen_columns", "chosen_sql_t", "date_along", "extend", "flag_sql_t",
           "forecast_note", "forecast_sql_t", "forecasts", "horizon", "owned_t", "season", "whole_periods"]

# --- the rows: the periods forecast, the rows fill adds for them, the flag

@dataclass(frozen=True, slots=True)
class Horizon:
    """Where the forecasts of a request go at the latest: along the date key at `key` of `by` (or of the periods its keys tell together: laid_out), from `first` (the first
    period not whole by `last`, the last day counted: as of 20 March by month, March, whose actual value is a part) for
    `starts`, the first days of the periods forecast; `end` is the day after the last."""
    key: int
    first: dt.date
    starts: tuple[dt.date, ...]
    end: dt.date


def date_along(by: Sequence[Key], cal: Calendar, word: str = "forecast") -> int:
    """The position of the date key a forecast (or a backtest: `word`) goes along (the finest one); refused unless the calculations go along a date key of `by`."""
    if fine := [k.name for k in by if k.kind == "clock"]:
        raise Conflict(f"{word}(...) goes along a date key of `by`, days or longer periods: by {', '.join(fine)} it is not built (as_of ends a day, "
                       f"and a season of hours is not known to it)")
    by = laid_out(by, cal)
    j = along(by, cal)
    if j is None or by[j].kind != "date":
        what = "no date" if j is None else f"{by[j].name}, not a date of the rows"
        raise Conflict(f"{word}(...) goes along a date key of `by` (month, week, day); `by` has {what}")
    if why := cut(by, cal, word):
        raise Conflict(why)
    return j


def horizon(by: list[Key], last: dt.date, cal: Calendar, ahead: int) -> Horizon:
    """The periods `ahead` forecasts fill when `last` is the last day counted, refused unless they go along a date key of `by`."""
    j = date_along(by, cal)
    grain: Unit = laid_out(by, cal)[j].grain
    first = last + dt.timedelta(days=1) if grain == "day" else _start(grain, last + dt.timedelta(days=1), cal)
    starts = [first]
    while len(starts) <= ahead:
        starts.append(starts[-1] + dt.timedelta(days=1) if grain == "day" else _after(starts[-1], grain, cal))
    return Horizon(j, first, tuple(starts[:-1]), starts[-1])


def forecasts(model: Model, q: Query) -> list[tuple[Forecast, bool]]:
    """The forecasts the request's measures hold (those `having` reads too), in their formulas and the formulas they read; with each whether
    all it reads is dated ahead (a plan), which as_of does not end."""
    from .builder.samples import _bases
    from .calc_words import _calc
    from .resolve import Resolver
    if not any(x.expr and "forecast" in x.expr.lower() for x in model.measures.values()):     # no formula holds one: nothing to resolve
        return []
    r = Resolver(model, q.guards, q.period)
    out = []
    for name in dict.fromkeys([*q.measures, *(m for m, _ in q.having)]):
        for node in r.ref(name).walk():
            if (c := _calc(node)) is not None and c.forecast is not None:
                alias = {a: i for i, a in r.insts.items()}
                read = [b for x in c.x.find_all(exp.Column) if (i := alias.get(x.name)) is not None for b in _bases(model, i.measure)]
                out.append((c.forecast, bool(read) and all(model.facts[str(b.fact)].ahead for b in read)))
    return out


def backtested(model: Model, q: Query) -> bool:
    """Whether the request's measures (those `having` reads too) hold a backtest (calcs_backtest.py)."""
    from .calc_words import _calc
    from .resolve import Resolver
    if not any(x.expr and "backtest_" in x.expr.lower() for x in model.measures.values()):
        return False
    r = Resolver(model, q.guards, q.period)
    return any((c := _calc(node)) is not None and c.backtest is not None
               for name in dict.fromkeys([*q.measures, *(m for m, _ in q.having)]) for node in r.ref(name).walk())


def extend(model: Model, q: Query) -> tuple[Query, Horizon | None, list[Note]]:
    """The request whose rows `fill` adds reach the end of the periods its forecasts fill at the latest (`fill_to`: the
    periods after the last day counted, the end of `period`, not after as_of but for a plan's; a forecast starts earlier where its
    measure is whole up to an earlier day: a life window, a fact's own last day of data), their horizon, and the note
    that says so; the request as it is without forecasts. Every measure still counts the days of `period` only, and is
    empty in the rows added. Refused where the forecast rows cannot be made: without `period` (the periods fitted),
    without `fill` (the rows of the periods), when the date key has too many periods to fill in."""
    from .request import key_of
    found = forecasts(model, q)
    held = backtested(model, q)
    if not found and not held:
        return q, None, []
    assert q.as_of is not None
    by = [key_of(model, n) for n in q.by]
    what = "forecast" if found else "backtest_mae"     # and its kin: one name in the message
    date_along(by, model.calendar, what)
    if q.period is None:
        raise NeedsPeriod(f"{what}(...) is fitted on the periods of `period` that are whole by as_of: give a `period` "
                          "(\"period\": \"last 12 months\")")
    if not q.fill:
        raise Conflict(f"{what}(...) " + ("adds the rows of the periods it forecasts and " if found else "") +
                       "reads every period before them: not with \"fill\": false")
    if not found:
        return q, None, []
    known = min(q.as_of, q.period[1])
    h = max((horizon(by, q.period[1] if planned else known, model.calendar, f.ahead) for f, planned in found), key=lambda x: x.end)
    key = laid_out(by, model.calendar)[h.key]         # by year and month_of_year the month the two tell
    parts = [k for k in by if k.kind == "part"]
    if part := next((k.name for k in parts if not tells(key, k, model.calendar)), None):
        raise Conflict(f"forecast(...) beside {part} is not built: it goes along {key.name}, and each value of {part} would be a series over a part of its days; "
                       f"leave {part} out of `by`")
    last = h.end - dt.timedelta(days=1)
    if last <= q.period[1]:
        return replace(q, fill_to=q.period[1]) if parts else q, h, []          # the parts of the days after as_of too, as the periods are
    if len(_periods(key.grain, (q.period[0], last), model.calendar)) > MAX_SPINE:
        raise Conflict(f"forecast(...): {key.name} has more than {MAX_SPINE} periods in `period`, too many to fill in: give a shorter `period`")
    return replace(q, fill_to=last), h, [Note("FORECAST", f"rows added past `period` (it ends on {q.period[1]}) for the periods the forecasts fill, up to "
                                                     f"{last} at the latest: every measure counts the days of `period` only, and is empty in them")]


def season(f: Forecast, key: Key, period: tuple[dt.date, dt.date], first: dt.date, cal: Calendar) -> int:
    """The season of a forecast along `key` (m periods; 0 without seasons), refused when its grain has none (a year) or
    `period` holds fewer seasons of whole periods before `first`, the first period forecast, than the method needs (two
    for Holt-Winters and the line with seasons, one for the seasonal naive method). Found in the data: the longest length
    looked for, along any grain."""
    if f.method not in SEASONAL:
        return 0
    if f.found:
        most = longest(whole := whole_periods(key.grain, period, first, cal))
        if most < 2:
            raise Conflict(f"forecast(..., {f.method}, ..., season, auto): a season found in the data repeats {REPEATS} times in it, so {2 * REPEATS} "
                           f"whole periods at least are fitted, and `period` holds {whole} before {first}: give a longer `period`")
        return most
    m = SEASONS.get(key.grain)
    if m is None:
        raise Conflict(f"forecast(..., {f.method}, ...): {key.name} has no season inside it (the seasons are the days of a week, the "
                       f"weeks or months of a year, its quarters): forecast a {key.grain} with holt, drift or linear")
    fitted = whole_periods(key.grain, period, first, cal)
    seasons = 1 if f.method == "snaive" else 2
    if fitted < seasons * m:
        raise Conflict(f"forecast(..., {f.method}, ...): a season of {m} periods of {key.name} is fitted on {'one season' if seasons == 1 else 'two seasons'} "
                       f"of whole periods at least ({seasons * m}), and `period` holds {fitted} before {first}: give a longer `period`")
    return m


def whole_periods(grain: Unit, period: tuple[dt.date, dt.date], first: dt.date, cal: Calendar) -> int:
    """The periods of `grain` that start in `period` and before `first` (the first period forecast): those it can fit."""
    return len([p for p in _periods(grain, (period[0], first - dt.timedelta(days=1)), cal) if p >= period[0] and p < first])




def season_words(f: Forecast, m: int) -> str:
    """The season of a forecast in the words of a note (`m`: its length, or the longest looked for)."""
    if not f.found:
        return f"a season of {m} periods"
    return (f"the season of each series the length from 2 to {m} periods whose fit, a line with a level for each period of the season, has the "
            f"smallest corrected Schwarz criterion, none when the line alone has it (the method is then the one without seasons), nor in fewer than "
            f"{REPEATS} seasons of values: the length is in the column <measure>__season, empty where none was found")


def _smoother(m: Method) -> Smoother:
    """The method of a forecast that runs the smoothing over its series."""
    match m:
        case "smooth" | "holt" | "winters" | "winters_mul" | "damped":
            return m
        case "theta":                  # simple smoothing, its drift added to the estimate
            return "smooth"
        case "moving" | "linear" | "naive" | "drift" | "snaive" | "linear_season" | "log_linear" | "croston" | "croston_sba" | "auto":
            raise AssertionError(f"{m} is a closed form")
        case _:
            assert_never(m)


def flag_sql_t(zones: Sequence[Piece]) -> exp.Expr:
    """Tree of the column is_forecast: true in a row that one of the request's forecasts fills (`zones`: where each
    does); false in the others, and in a total row, where none is computed."""
    seen = dict.fromkeys(zones)
    if not seen:
        return t.lit(False)
    return t.case([(t.or_(*(t.paren(t.fresh(z)) for z in seen)), t.lit(True))], t.lit(False))


# --- the SQL of a forecast over the rows of the answer

def forecast_sql_t(f: Forecast, key: str, first: Piece, fit: Piece, v: Piece, partition: Sequence[Piece], pre: list[exp.Expr],
                   hidden: list[exp.Expr], runs: list[Run] | None = None, others: tuple[str, ...] = (), season: int = 0,
                   seasons: list[Found] | None = None) -> tuple[exp.Expr, exp.Expr]:
    """The forecast in a row of the answer, and where it is an estimate (the rows of its n periods), as trees. `key`: the
    name of the date column it goes along; `first`: the first day of the first period forecast (SQL: a fact's last day of
    data may decide it); `fit`: true in a row whose value is whole, the only ones fitted; `v` the value x, `partition`
    the columns of the other keys (may be empty). x itself in the rows before the first period forecast (`side` value;
    the bounds are empty there), the estimate in the n periods forecast, empty after them. The columns computed before
    the windows go to `pre` (the value fitted, the side of `first` a row is on: a window's argument holds no subquery),
    those a window over windows needs (each row's place among the values before, among the periods forecast) to
    `hidden`, a step after. A forecast that runs the smoothing over its series (`f.runs`) adds its Run to `runs`
    (`others`: the columns of the other keys, `season`: m), and reads the last state the statement joins to the rows
    (calcs_smooth.py); one whose season is found in the data adds what looks for it to `seasons` (calcs_season.py). The zone returned is a tree of its own."""
    n = len(pre)
    y, z, k, tc, x, s = f"__fc{n}y", f"__fc{n}z", f"__fc{n}k", f"__fc{n}t", f"__fc{n}x", f"__fc{n}s"

    def col(name: str) -> exp.Column:
        return t.col(name, quoted=False)

    def key_col() -> exp.Column:
        return t.col(key, quoted=False)

    def order() -> list[exp.Ordered]:
        return [t.ordered(key_col())]

    def parts() -> list[exp.Expr]:
        return [t.fresh(p) for p in partition]

    def fitted() -> exp.Expr:
        return t.and_(t.compare(key_col(), "<", t.fresh(first)), t.paren(t.fresh(fit)))

    def zone() -> exp.Expr:
        return t.and_(t.compare(col(z), "=", t.lit(1)), t.compare(col(s), "<=", t.lit(f.ahead)))

    def estimate(est: exp.Expr) -> exp.Expr:
        if f.side == "value":
            return t.case([(t.compare(col(z), "=", t.lit(0)), t.cast(t.fresh(v), "DOUBLE")), (zone(), est)])
        return t.case([(zone(), est)])

    pre.append(t.alias(t.cast(t.case([(fitted(), t.fresh(v))]), "DOUBLE"), y, quoted=False))       # the series fitted: the whole periods before
    pre.append(t.alias(t.case([(t.compare(key_col(), ">=", t.fresh(first)), t.lit(1)), (t.compare(key_col(), "<", t.fresh(first)), t.lit(0))]),
                       z, quoted=False))                                                           # 1 from the first period forecast on
    hidden.append(t.alias(t.framed(t.agg("count", t.case([(t.compare(col(z), "=", t.lit(1)), t.lit(1))])), parts(), order(),
                                   t.RUNNING), s, quoted=False))   # 1 for the first period forecast
    found = None
    if f.found:
        assert seasons is not None
        found = Found(len(seasons), others, key, y, z, season)
        seasons.append(found)
    if f.runs:
        assert runs is not None
        if f.method in ("croston", "croston_sba"):
            return estimate(croston_chosen_t(f, Names(f"__fc{n}", y, z, s, key, tuple(partition)), hidden, runs, others)), zone()
        method = _smoother(f.method)
        given = (*f.params, *(0.0,) * (3 - len(f.params)))
        r = Run(len(runs), method, season, None if f.chosen else (given[0], given[1], given[2]), others, key, y, z, source="w0" if found is None else "wm",
                found=None if found is None else found.length, step=s,
                ahead=f.ahead if method == "winters_mul" and f.side != "value" else 0)
        runs.append(r)
        est = estimate_sql_t(r, s, f.side, f.level)
        if f.method == "theta":        # simple smoothing run, half the line's slope added (its interval moved with it, as thetaf's)
            names = Names(f"__fc{n}", y, z, s, key, tuple(partition))
            theta_hidden(names, hidden)
            whole = names.over(t.agg("count", col(y)))
            est = t.case([(t.compare(whole, ">=", t.lit(2)), t.plus(est, theta_drift(names, col(r.factor(0)))))])
        return estimate(est), zone()
    if f.method in SIMPLE:
        est = simple_sql_t(f, Names(f"__fc{n}", y, z, s, key, tuple(partition)), pre, hidden, season, found)
        return estimate(est), zone()
    if f.method == "linear":
        hidden.append(t.alias(t.cast(t.window(t.func("row_number"), parts(), order()), "DOUBLE"), x, quoted=False))   # the period's place: every row counts
    else:
        hidden.append(t.alias(t.framed(t.agg("count", col(y)), parts(), order(), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING")), k, quoted=False))
        hidden.append(t.alias(t.framed(t.agg("count", col(y)), parts(), order(), t.RUNNING), tc, quoted=False))

    def over(fn: Piece) -> exp.Window:
        return t.window(fn, parts())

    def values() -> exp.Expr:
        return over(t.agg("count", col(y)))

    match f.method:
        case "moving":
            est_tree: exp.Expr = over(t.agg("avg", t.case([(t.compare(col(k), "<", t.lit(int(f.params[0]))), col(y))])))
            need = 1
        case "smooth":
            a = f.params[0]

            def weights() -> exp.Expr:
                return t.case([(t.compare(col(tc), "=", t.lit(1)), t.func("power", num(1 - a), col(k)))],
                              t.times(num(a), t.func("power", num(1 - a), col(k))))

            est_tree = over(t.agg("sum", t.times(col(y), weights())))
            need = 1
        case "holt":
            level, trend = holt_t(f.params[0], f.params[1], k, tc)
            est_tree = t.plus(over(t.agg("sum", t.times(col(y), t.paren(level)))),
                              t.times(col(s), over(t.agg("sum", t.times(col(y), t.paren(trend))))))
            need = 2
        case "linear":
            est_tree, need = line_t(f.side, f.level, y, x, over), 2 if f.side == "value" else 3
        case "winters" | "winters_mul":
            raise AssertionError("the seasons run over the rows (f.runs)")
        case "naive" | "drift" | "snaive" | "linear_season" | "log_linear" | "theta" | "croston" | "croston_sba" | "damped":
            raise AssertionError("calcs_simple.py writes them (above)")
        case "auto":
            raise AssertionError("calcs_auto.py writes it")
        case _:
            assert_never(f.method)
    return estimate(t.case([(t.compare(values(), ">=", t.lit(need)), est_tree)])), zone()


def forecast_note(f: Forecast, key: Key, first: dt.date | None, cal: Calendar, season: int = 0) -> Note:
    """What a forecast's values are: which rows hold estimates, by what, fitted on which periods. `first`: the first day
    of the first period forecast, None when a fact's last day of data decides it in the statement; `season` the periods
    of a season."""
    what = {"value": "forecast", "low": "forecast_low", "high": "forecast_high"}[f.side]
    rest = "; before them the value itself" if f.side == "value" else "; empty before them"
    skipped = ("" if f.method == "linear" else skipped_of(f.method, season_words(f, season)) if f.method in SIMPLE else
               f" ({season_words(f, season)}; every period from the first with a value, an empty one makes the series' estimate empty"
               + (", and so does a value at or below 0" if f.method == "winters_mul" else "") + ")" if season
               else " (a period where the value is empty is skipped)")
    if f.chosen:
        names, croston = f.factors, f.method in ("croston", "croston_sba")
        grid = ("among 0.1, 0.11, ..., 0.3, alpha of the values above 0 and beta of the periods between them, each" if croston else
                "among 0.1, 0.2, ..., 0.9" + (" (gamma at most 1 - alpha)" if f.method in ("winters", "winters_mul") else "")
                + (", phi among 0.8, 0.85, 0.9, 0.95, 0.98" if f.method == "damped" else ""))
        skipped += (f"; the factors are chosen for each series {grid} by the smallest sum of the squared one-step errors of "
                    f"{'its own simple smoothing' if croston else 'simple smoothing' if f.method == 'theta' else 'the method'} over the periods fitted (compared to 9 places of its share of the largest), "
                    f"ties to the smallest {', then '.join(names) if not croston else 'factor'}"
                    + f"; those chosen are in the columns {', '.join(f'<measure>__{x}' for x in names)} of the measures that "
                    f"show the forecast, and a note says them")
    if first is None:
        where = (f"the {f.ahead} period{'s' if f.ahead > 1 else ''} of {key.name} from the one that holds the day after the last day counted "
                 f"(the end of `period`, as_of, or the last day of the data, the earliest)")
        before = "them"
    else:
        last = first
        for _ in range(f.ahead):
            last = last + dt.timedelta(days=1) if key.grain == "day" else _after(last, key.grain, cal)
        where, before = f"{key.name} from {first} to {last - dt.timedelta(days=1)}", str(first)
    return Note("FORECAST", f"{what}(..., {f.ahead}, {f.method}): estimates in the rows flagged is_forecast, {where}, by {f.describe()}, fitted on "
                f"the whole periods of `period` before {before}{skipped}{rest}")
