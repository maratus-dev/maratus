"""The forecast methods that are closed forms over the rows of a series (docs/design/forecasts.md, "Cheap forecasts"):
the benchmarks of Hyndman and Athanasopoulos ("Forecasting: Principles and Practice", 3rd ed., section 5.2: naive,
drift, seasonal naive), the lines with seasons and of the logarithm (section 7.4 and 7.7: a trend with seasonal dummy
variables, a log-linear trend), the theta method (Hyndman and Billah 2003), Croston's method for intermittent values
(with the Syntetos-Boylan correction) and the damped trend's closed form (Gardner and McKenzie; Hyndman's ETS(A,Ad,N)).
Each is window functions over three steps of the rows (calcs_forecast.py's `pre`, `hidden` and the row's own
expression), no recursion; their intervals are Hyndman's closed forms (table 5.2 for the benchmarks, the regression's
for the lines). The theta method and the damped trend with factors chosen, or with an interval, read the last state of
a smoothing run (calcs_smooth.py) instead of the closed form of its weights. Every piece is a tree (sqltree.py)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING, Literal, assert_never

from sqlglot import exp

from . import sqltree as t
from .calcs_lines import Over, line_t, num, p_t, t_sql_t
from .calcs_season import Found
from .calcs_smooth import Run
from .sqltree import Piece, Span

if TYPE_CHECKING:
    from .calcs_forecast_words import Forecast, Method

Simple = Literal["naive", "drift", "snaive", "linear_season", "log_linear", "theta", "croston", "croston_sba", "damped"]
SIMPLE: tuple[Simple, ...] = ("naive", "drift", "snaive", "linear_season", "log_linear", "theta", "croston", "croston_sba", "damped")
MAX_LOG = 700           # exp of more than this overflows a double (709.78): the estimate of a line of the logarithm is empty there


def described(method: Method, factors: str, bound: str, chosen: bool = False) -> str:
    """What the method of a forecast is, for its note (`bound`: the words of its interval, empty for a value; `chosen`: its
    factors chosen by a grid)."""
    match method:
        case "naive":
            return "the naive method (the last value)" + (bound + ", sigma from the steps from one value to the next (Hyndman's table 5.2: sigma times the square root of h)" if bound else "")
        case "drift":
            return ("the drift method (the last value plus the average step from the first value to it, times the periods ahead)"
                    + (bound + ", sigma from the steps less their average (Hyndman's table 5.2: sigma times the square root of h (1 + h / (T - 1)))" if bound else ""))
        case "snaive":
            return ("the seasonal naive method (the value of the same period of the last season fitted)"
                    + (bound + ", sigma from the differences of one season (Hyndman's table 5.2: sigma times the square root of k + 1, k the whole seasons ahead)" if bound else ""))
        case "linear_season":
            return ("the least-squares line with a level for each period of the season (a trend and seasonal dummy variables, Hyndman's section 7.4)"
                    + (bound + " (Student's t with n - m - 1 degrees of freedom, the regression's interval of a new value)" if bound else ""))
        case "log_linear":
            return ("the least-squares line of the logarithm of the values, taken back through exp (a constant rate of growth; the median, not the mean)"
                    + (bound + " (the line's interval of the logarithm, Student's t, its bounds through exp)" if bound else ""))
        case "theta":
            return (f"the theta method ({factors}: simple exponential smoothing plus half the slope of the least-squares line, Hyndman and Billah 2003)"
                    + (bound + " (that of simple smoothing around it, as R's thetaf: Hyndman's closed form from the mean squared one-step error)" if bound else ""))
        case "croston" | "croston_sba":
            return (f"Croston's method ({factors}: the values above 0 and the periods between them smoothed apart, their ratio carried flat"
                    + (f", times 1 - {'beta' if chosen else 'alpha'} / 2: Syntetos and Boylan's correction" if method == "croston_sba" else "") + ")")
        case "damped":
            return (f"Holt's damped trend ({factors}: the level plus phi + phi^2 + ... + phi^h times the trend), the first two values as the first "
                    f"level and trend" + (bound + " (Hyndman's closed form of ETS(A,Ad,N) from the mean squared one-step error)" if bound else ""))
        case "moving" | "smooth" | "holt" | "winters" | "winters_mul" | "linear" | "auto":
            raise AssertionError(method)
        case _:
            assert_never(method)


@dataclass(frozen=True, slots=True)
class Names:
    """The columns of one forecast over the rows: `p` their prefix (`__fc<n>`), y the value fitted, z 0 before the first
    period forecast and 1 from it on, s the period's step among those forecast; `key` the column the window goes along,
    `partition` the columns of its PARTITION BY (may be empty)."""
    p: str
    y: str
    z: str
    s: str
    key: str
    partition: tuple[Piece, ...] = ()

    def order(self) -> list[exp.Ordered]:
        """ORDER BY the series' key (as the window goes along it)."""
        return [t.ordered(t.col(self.key, quoted=False))]

    def numbered(self) -> exp.Window:
        """row_number() OVER (PARTITION BY ... ORDER BY key): each row's place in its series."""
        return t.window(t.func("row_number"), [t.fresh(p) for p in self.partition], self.order())

    def over(self, fn: Piece, *more: Piece) -> exp.Window:
        """fn OVER the whole series, or the rows of the series with the same values of `more` (a period of the season)."""
        return t.window(fn, [*(t.fresh(p) for p in self.partition), *(t.fresh(m) for m in more)])

    def rows(self, fn: Piece, frame: Span) -> exp.Window:
        """fn OVER (... ORDER BY key ROWS BETWEEN frame)."""
        return t.framed(fn, [t.fresh(p) for p in self.partition], self.order(), frame)


def simple_sql_t(f: Forecast, c: Names, pre: list[exp.Expr], hidden: list[exp.Expr], season: int, found: Found | None = None) -> exp.Expr:
    """The estimate (or a bound) of a forecast of a closed-form method at a row of the periods forecast, as a tree over
    the columns it adds to `pre` (computed before the windows) and `hidden` (windows over them); empty where the series
    has too few values. `season`: m, the periods of a season; `found`: its length and
    each row's place in it, where they are found in the data (calcs_season.py)."""
    p, y = c.p, c.y
    x = f"{p}x"
    match f.method:
        case "naive" | "drift":
            return _walk(f, c, hidden)
        case "snaive":
            return _snaive(f, c, hidden, season, found)
        case "linear_season":
            return _seasons(f, c, pre, hidden, season, found)
        case "log_linear":
            g = f"{p}ly"
            hidden.append(t.alias(t.cast(c.numbered(), "DOUBLE"), x, quoted=False))
            hidden.append(t.alias(t.case([(t.compare(col(y), ">", t.lit(0)), t.func("ln", col(y)))]), g, quoted=False))   # no logarithm of a value at or below 0 (refused below)
            line = _line(f.side, g, x, lambda fn: c.over(fn), f.level)
            need = 2 if f.side == "value" else 3
            return t.case([(t.and_(t.compare(c.over(t.agg("count", t.case([(t.compare(col(y), "<=", t.lit(0)), t.lit(1))]))), "=", t.lit(0)),
                                    t.compare(c.over(t.agg("count", col(g))), ">=", t.lit(need)),
                                    t.compare(line, "<=", t.lit(MAX_LOG))),
                            t.exp_(line))])
        case "theta":
            k, s = f"{p}k", f"{p}t"
            a = f.params[0]
            hidden.append(t.alias(c.rows(t.agg("count", col(y)), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING")), k, quoted=False))
            hidden.append(t.alias(c.rows(t.agg("count", col(y)), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)), s, quoted=False))
            hidden.append(t.alias(t.cast(c.numbered(), "DOUBLE"), x, quoted=False))

            def weights() -> exp.Expr:
                return t.case([(t.compare(col(s), "=", t.lit(1)), t.func("power", num(1 - a), col(k)))],
                              t.times(num(a), t.func("power", num(1 - a), col(k))))

            level = c.over(t.agg("sum", t.times(col(y), weights())))
            return t.case([(t.compare(c.over(t.agg("count", col(y))), ">=", t.lit(2)), t.plus(level, theta_drift(c, num(a))))])
        case "croston" | "croston_sba":
            return _croston(f, c, hidden)
        case "damped":
            return _damped(f, c, hidden)
        case _:
            raise AssertionError(f"{f.method} is not a closed form here")


def theta_drift(c: Names, alpha: Piece) -> exp.Expr:
    """Half the slope b of the least-squares line through the values at their places, times h - 1 + (1 - (1 - alpha)^n) /
    alpha (Hyndman and Billah 2003, R's thetaf): what the theta method adds to simple smoothing h periods ahead."""

    def n() -> exp.Expr:
        return c.over(t.agg("count", col(c.y)))

    def power() -> exp.Expr:
        return t.func("power", t.minus(t.lit(1), t.fresh(alpha)), n())

    inner = t.paren(t.plus(t.minus(col(c.s), t.lit(1)),
                           t.div(t.paren(t.minus(t.lit(1), power())), t.fresh(alpha))))
    return t.times(t.div(_slope(c.y, f"{c.p}x", lambda fn: c.over(fn)), t.lit(2)), inner)


def theta_hidden(c: Names, hidden: list[exp.Expr]) -> None:
    """The column the theta method's line reads when its smoothing runs over the series: each row's place."""
    hidden.append(t.alias(t.cast(c.numbered(), "DOUBLE"), f"{c.p}x", quoted=False))


def col(name: str) -> exp.Column:
    """A column of the rows by its engine name (unquoted)."""
    return t.col(name, quoted=False)


def _walk(f: Forecast, c: Names, hidden: list[exp.Expr]) -> exp.Expr:
    """naive: the last value; drift: plus the average step from the first value to it (the line through the two), h
    periods on from the last value. Their sigma from the steps between the values of neighbouring periods: Hyndman's
    sum of squared residuals over T - K - M (no parameter for naive, the average step for drift; a step whose period
    before has no value is one of the M missing)."""
    p = c.p
    y, x, k, s, q = c.y, f"{p}x", f"{p}k", f"{p}t", f"{p}yp"
    hidden.append(t.alias(t.cast(c.numbered(), "DOUBLE"), x, quoted=False))
    hidden.append(t.alias(c.rows(t.agg("count", col(y)), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING")), k, quoted=False))
    hidden.append(t.alias(c.rows(t.agg("max", col(y)), (1, "PRECEDING", 1, "PRECEDING")), q, quoted=False))

    def last() -> exp.Expr:
        return c.over(t.agg("max", t.case([(t.compare(col(k), "=", t.lit(0)), col(y))])))

    def at() -> exp.Expr:
        return c.over(t.agg("max", t.case([(t.not_(t.is_null(col(y))), col(x))])))

    def h() -> exp.Expr:
        return t.paren(t.minus(col(x), at()))

    def d() -> exp.Expr:
        return t.paren(t.minus(col(y), col(q)))

    def steps() -> exp.Expr:
        return c.over(t.agg("count", d()))

    def squares() -> exp.Expr:
        return c.over(t.agg("sum", t.times(d(), d())))

    if f.method == "naive":
        def value() -> exp.Expr:
            return last()

        def variance() -> exp.Expr:
            return t.times(t.div(squares(), t.func("nullif", steps(), t.lit(0))), h())

        need = 1
    else:
        hidden.append(t.alias(c.rows(t.agg("count", col(y)), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)), s, quoted=False))

        def span() -> exp.Expr:
            return t.paren(t.minus(at(), c.over(t.agg("min", t.case([(t.not_(t.is_null(col(y))), col(x))])))))

        def drift() -> exp.Expr:
            early = c.over(t.agg("max", t.case([(t.compare(col(s), "=", t.lit(1)), col(y))])))
            return t.paren(t.div(t.paren(t.minus(last(), early)), t.func("nullif", span(), t.lit(0))))

        def value() -> exp.Expr:
            return t.plus(last(), t.times(drift(), h()))

        def corrected() -> exp.Expr:
            return t.func("greatest", t.plus(t.minus(squares(), t.times(t.times(t.lit(2), drift()), c.over(t.agg("sum", d())))),
                                             t.times(t.times(steps(), drift()), drift())), t.lit(0))

        def variance() -> exp.Expr:
            return t.times(t.times(t.div(corrected(), t.func("nullif", t.minus(steps(), t.lit(1)), t.lit(0))), h()),
                           t.paren(t.plus(t.lit(1), t.div(h(), t.func("nullif", span(), t.lit(0))))))

        need = 2
    return t.case([(t.compare(c.over(t.agg("count", col(y))), ">=", t.lit(need)), _bound(f, value, variance))])


def _snaive(f: Forecast, c: Names, hidden: list[exp.Expr], season: int, found: Found | None) -> exp.Expr:
    """The value of the period of the last season fitted in the same place of the season as this one: each row's place
    in the season counted back from the last period fitted (m - 1 for it, m - 2 for the one before, none before the last
    season; the periods forecast from 0 on, modulo m), the value of the rows of the same place. sigma from the differences
    of one season."""
    p = c.p
    y, z, ph, lag = c.y, c.z, f"{p}ph", f"{p}ym"

    def m() -> exp.Expr:
        return t.lit(season) if found is None else col(found.length)

    def back() -> exp.Expr:
        return c.rows(t.agg("count", t.case([(t.compare(col(z), "=", t.lit(0)), t.lit(1))])), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING"))

    def ahead() -> exp.Expr:
        return c.rows(t.agg("count", t.case([(t.compare(col(z), "=", t.lit(1)), t.lit(1))])), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None))

    # never below 0
    hidden.append(t.alias(t.case([(t.and_(t.compare(col(z), "=", t.lit(0)), t.compare(back(), "<", m())), t.minus(t.lit(season - 1) if found is None else t.minus(m(), t.lit(1)), back())),
                                   (t.compare(col(z), "=", t.lit(1)), t.mod(t.paren(t.minus(ahead(), t.lit(1))), m()))]), ph, quoted=False))
    # the value of a season before: m rows back, or the row before among those of the same place (no frame counts a column's rows)
    before = (c.rows(t.agg("max", col(y)), (season, "PRECEDING", season, "PRECEDING")) if found is None else
              t.framed(t.agg("max", col(y)), [*(t.fresh(q) for q in c.partition), col(found.place)], c.order(), (1, "PRECEDING", 1, "PRECEDING")))
    hidden.append(t.alias(before, lag, quoted=False))

    def d() -> exp.Expr:
        return t.paren(t.minus(col(y), col(lag)))

    def value() -> exp.Expr:
        return c.over(t.agg("max", col(y)), col(ph))

    def variance() -> exp.Expr:
        tail = t.paren(t.plus(t.func("floor", t.div(t.paren(t.minus(col(c.s), t.lit(1))), m())), t.lit(1)))
        return t.times(t.div(c.over(t.agg("sum", t.times(d(), d()))), t.func("nullif", c.over(t.agg("count", d())), t.lit(0))), tail)

    return _bound(f, value, variance)


def _seasons(f: Forecast, c: Names, pre: list[exp.Expr], hidden: list[exp.Expr], m: int, found: Found | None) -> exp.Expr:
    """The least-squares fit of a line with a level for each place in the season (seasonal dummy variables: one slope,
    m intercepts): the slope from the deviations of each value from the means of its place in the season, the estimate
    the mean of its place plus the slope times the distance from their mean place. The interval of a new value of the
    regression: t(n - p - 1) s sqrt(1 + 1/n_i + (x - mean x_i)^2 / Sxx), p the places with values. Without a season found
    every row has the place 0: the line alone, and its interval."""
    p = c.p
    y, x, ph, n_i, mx, my = c.y, f"{p}xs", f"{p}ph", f"{p}np", f"{p}mx", f"{p}my"

    if found is None:              # no subquery in a window here: the places first
        pre.append(t.alias(t.cast(c.numbered(), "DOUBLE"), x, quoted=False))
        # of the whole number: PostgreSQL and SQL Server have no % of a DOUBLE
        pre.append(t.alias(t.mod(t.paren(t.minus(c.numbered(), t.lit(1))), t.lit(m)), ph, quoted=False))
    else:
        x, ph = found.x, found.place

    def place(fn: Piece) -> exp.Window:
        return c.over(fn, col(ph))

    hidden.append(t.alias(place(t.agg("count", col(y))), n_i, quoted=False))
    hidden.append(t.alias(place(t.agg("avg", t.case([(t.not_(t.is_null(col(y))), col(x))]))), mx, quoted=False))
    hidden.append(t.alias(place(t.agg("avg", col(y))), my, quoted=False))

    def dx() -> exp.Expr:
        return t.paren(t.minus(col(x), col(mx)))

    def dy() -> exp.Expr:
        return t.paren(t.minus(col(y), col(my)))

    def sxx() -> exp.Expr:
        return c.over(t.agg("sum", t.case([(t.not_(t.is_null(col(y))), t.times(dx(), dx()))])))

    def sxy() -> exp.Expr:
        return c.over(t.agg("sum", t.times(dx(), dy())))

    def slope() -> exp.Expr:
        return t.paren(t.div(sxy(), t.func("nullif", sxx(), t.lit(0))))

    def value() -> exp.Expr:
        return t.plus(col(my), t.times(slope(), dx()))

    if f.side == "value":
        return t.case([(t.compare(c.over(t.agg("count", col(y))), ">=", t.lit(2)), value())])

    def df() -> exp.Expr:
        reciprocals = c.over(t.agg("sum", t.case([(t.not_(t.is_null(col(y))), t.div(t.cast(t.lit(1), "DOUBLE"), col(n_i)))])))
        return t.paren(t.minus(t.minus(c.over(t.agg("count", col(y))), t.func("floor", t.plus(reciprocals, t.lit(0.5)))), t.lit(1)))

    def half() -> exp.Expr:
        sse = t.func("greatest", t.minus(c.over(t.agg("sum", t.times(dy(), dy()))), t.times(slope(), sxy())), t.lit(0))
        spread = t.func("sqrt", t.plus(t.plus(t.lit(1), t.div(t.cast(t.lit(1), "DOUBLE"), col(n_i))),
                                        t.div(t.times(dx(), dx()), t.func("nullif", sxx(), t.lit(0)))))
        return t.times(t.times(t_sql_t(f.level, df), t.func("sqrt", t.div(sse, df()))), spread)

    edge = t.minus(value(), half()) if f.side == "low" else t.plus(value(), half())
    return t.case([(t.compare(df(), ">=", t.lit(1)), edge)])


def _croston(f: Forecast, c: Names, hidden: list[exp.Expr]) -> exp.Expr:
    """Croston's method: simple smoothing (alpha, the first value as the first level) of the values other than 0 and,
    apart, of the periods from each to the next (the first: its place), the ratio of the two; times 1 - alpha / 2 with
    Syntetos and Boylan's correction. The smoothing of the gaps is that of the places: the weight of a gap g_j = p_j -
    p_(j-1) moved to the places, w_j - w_(j+1). Places count the values (a period whose value is empty is skipped, as in
    smoothing); a value counts as 0 to 9 places (a sum of floats is not exactly 0)."""
    p = c.p
    y, t_, u, v = c.y, f"{p}t", f"{p}nu", f"{p}nv"
    on = t.compare(t.func("round", col(y), t.lit(9)), "<>", t.lit(0))
    hidden.append(t.alias(c.rows(t.agg("count", col(y)), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)), t_, quoted=False))
    hidden.append(t.alias(c.rows(t.agg("count", t.case([(on, t.lit(1))])), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)), u, quoted=False))
    hidden.append(t.alias(c.rows(t.agg("count", t.case([(on, t.lit(1))])), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING")), v, quoted=False))
    a = f.params[0]

    def w() -> exp.Expr:
        return t.case([(t.compare(col(u), "=", t.lit(1)), t.func("power", num(1 - a), col(v)))],
                      t.times(num(a), t.func("power", num(1 - a), col(v))))

    def later() -> exp.Expr:
        decayed = t.times(num(a), t.func("power", num(1 - a), t.minus(col(v), t.lit(1))))
        return t.case([(t.compare(col(v), ">", t.lit(0)), decayed)], t.lit(0))

    sizes = c.over(t.agg("sum", t.case([(on, t.times(col(y), t.paren(w())))])))
    gaps = c.over(t.agg("sum", t.case([(on, t.times(col(t_), t.paren(t.minus(w(), later()))))])))
    ratio = t.div(sizes, t.func("nullif", gaps, t.lit(0)))
    return t.times(ratio, num(1 - a / 2)) if f.method == "croston_sba" else ratio


def croston_chosen_t(f: Forecast, c: Names, hidden: list[exp.Expr], runs: list[Run], others: tuple[str, ...]) -> exp.Expr:
    """Croston's method with the factor of each of its two smoothings chosen apart, as statsforecast's CrostonOptimized
    does: the values other than 0 smoothed with the alpha of the smallest sum of their squared one-step errors, the
    periods from each to the next with a beta of their own (0.1 to 0.3: CROSTON_GRID; statsforecast searches the same range
    by golden section). Two runs of simple smoothing (calcs_smooth.py) over the step of the windows, `w`: a value's
    place among the values is a window. Syntetos and Boylan's correction is of the smoothing of the periods: 1 - beta / 2."""
    p, y = c.p, c.y

    def on() -> exp.Expr:
        return t.compare(t.func("round", col(y), t.lit(9)), "<>", t.lit(0))

    size, place = f"{p}sz", f"{p}pl"
    hidden.append(t.alias(t.case([(on(), col(y))]), size, quoted=False))
    hidden.append(t.alias(t.case([(on(), c.rows(t.agg("count", col(y)), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)))]), place, quoted=False))
    gaps = Run(len(runs), "smooth", 0, None, others, c.key, place, c.z, source="w", series="gaps", grid="croston")
    sizes = Run(len(runs) + 1, "smooth", 0, None, others, c.key, size, c.z, source="w", grid="croston", second=gaps.factor(0))
    runs += [gaps, sizes]
    ratio = t.div(col(sizes.column(0)), t.func("nullif", col(gaps.column(0)), t.lit(0)))
    if f.method == "croston":
        return ratio
    return t.times(ratio, t.paren(t.minus(t.lit(1), t.div(col(gaps.factor(0)), t.lit(2)))))


def _damped(f: Forecast, c: Names, hidden: list[exp.Expr]) -> exp.Expr:
    """Holt's damped trend with its factors given, as the weights of the values in the last level and trend (the closed
    form of calcs_lines.holt_t with A = [[1 - a, (1 - a) phi], [-ab, phi (1 - ab)]]), h periods ahead the level plus
    phi (1 - phi^h) / (1 - phi) times the trend."""
    p = c.p
    y, k, s = c.y, f"{p}k", f"{p}t"
    hidden.append(t.alias(c.rows(t.agg("count", col(y)), (1, "FOLLOWING", "UNBOUNDED", "FOLLOWING")), k, quoted=False))
    hidden.append(t.alias(c.rows(t.agg("count", col(y)), ("UNBOUNDED", "PRECEDING", "CURRENT ROW", None)), s, quoted=False))
    a, b, phi = f.params
    det = phi * (1 - a)
    power = p_t(1 - a + phi * (1 - a * b), det)

    def weight(m: Piece, u: tuple[float, float], i: int) -> exp.Expr:
        au = ((1 - a) * (u[0] + phi * u[1]), -a * b * u[0] + phi * (1 - a * b) * u[1])
        early = power(t.minus(t.paren(t.fresh(m)), t.lit(1)))
        if u[i]:
            return t.paren(t.minus(t.times(num(au[i]), power(t.fresh(m))), t.times(num(det * u[i]), early)))
        return t.paren(t.times(num(au[i]), power(t.fresh(m))))

    def of(i: int) -> exp.Expr:
        return t.case([(t.compare(col(s), "=", t.lit(1)), weight(t.minus(col(k), t.lit(1)), (0.0, -1.0), i)),
                       (t.compare(col(s), "=", t.lit(2)), weight(col(k), (1.0, 1.0), i))],
                      weight(col(k), (a, a * b), i))

    def sum_phi() -> exp.Expr:
        return t.div(t.times(num(phi), t.paren(t.minus(t.lit(1), t.func("power", num(phi), col(c.s))))), num(1 - phi))

    ahead = t.plus(c.over(t.agg("sum", t.times(col(y), t.paren(of(0))))), t.times(sum_phi(), c.over(t.agg("sum", t.times(col(y), t.paren(of(1)))))))
    return t.case([(t.compare(c.over(t.agg("count", col(y))), ">=", t.lit(2)), ahead)])


def _bound(f: Forecast, value: Callable[[], exp.Expr], variance: Callable[[], exp.Expr]) -> exp.Expr:
    """The value, or a bound of its interval: plus or minus the normal quantile times the square root of the variance
    (Hyndman: the benchmarks' errors as normal, sigma estimated from many)."""
    if f.side == "value":
        return value()
    z = NormalDist().inv_cdf(1 - (1 - f.level) / 2)
    shift = t.times(t.lit(z), t.func("sqrt", variance()))
    return t.minus(value(), shift) if f.side == "low" else t.plus(value(), shift)


def _slope(y: str, x: str, over: Over) -> exp.Expr:
    """The slope of the least-squares line through the values y at their places x (its sums written out)."""

    def n() -> exp.Expr:
        return over(t.agg("count", col(y)))

    def sx() -> exp.Expr:
        return over(t.agg("sum", t.case([(t.not_(t.is_null(col(y))), col(x))])))

    def sy() -> exp.Expr:
        return over(t.agg("sum", col(y)))

    def sxx() -> exp.Expr:
        return over(t.agg("sum", t.case([(t.not_(t.is_null(col(y))), t.times(col(x), col(x)))])))

    def sxy() -> exp.Expr:
        return over(t.agg("sum", t.times(col(y), col(x))))

    numerator = t.paren(t.minus(sxy(), t.div(t.times(sx(), sy()), n())))
    denominator = t.func("nullif", t.minus(sxx(), t.div(t.times(sx(), sx()), n())), t.lit(0))
    return t.paren(t.div(numerator, denominator))


def _line(side: Literal["value", "low", "high"], y: str, x: str, over: Over, level: float) -> exp.Expr:
    """The least-squares line at this row's place, or a bound of its prediction interval (calcs_lines.line_t), in
    parentheses of its own, as this module wrote it."""
    return t.paren(line_t(side, level, y, x, over))


def skipped_of(method: Method, season: str) -> str:
    """What a forecast's note says of the periods fitted whose value is empty (and of the values a method cannot read);
    `season` in words."""
    match method:
        case "naive" | "drift":
            return " (a period where the value is empty is skipped: the periods ahead count from the last one with a value)"
        case "snaive":
            return f" ({season}; where the period of the last season is empty, so is the estimate)"
        case "linear_season":
            return f" ({season}; each period at its place, an empty value left out)"
        case "log_linear":
            return " (each period at its place, an empty value left out; a value at or below 0 makes the series' estimate empty)"
        case "theta":
            return " (a period where the value is empty is skipped by the smoothing; the line puts each value at its place)"
        case "croston" | "croston_sba":
            return " (a period where the value is empty is skipped; a value is 0 to 9 places)"
        case "damped":
            return " (a period where the value is empty is skipped)"
        case "moving" | "smooth" | "holt" | "winters" | "winters_mul" | "linear" | "auto":
            raise AssertionError(method)
        case _:
            assert_never(method)
