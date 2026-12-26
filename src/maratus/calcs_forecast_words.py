"""The words of a forecast in a formula: forecast(x, n, method, ...), forecast_low and forecast_high read into a Forecast
(its horizon, its method, its numbers, the level of its interval), with what a method needs and what it is in words
(docs/design/forecasts.md). calcs_forecast.py writes its SQL."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, assert_never

from sqlglot import exp

from .calcs_simple import described
from .calcs_smooth import factor_names
from .errors import BadFormula

Method = Literal["moving", "smooth", "holt", "winters", "winters_mul", "linear", "naive", "drift", "snaive", "linear_season", "log_linear",
                 "theta", "croston", "croston_sba", "damped", "auto"]
Side = Literal["value", "low", "high"]
METHODS: tuple[Method, ...] = ("moving", "smooth", "holt", "winters", "winters_mul", "linear", "naive", "drift", "snaive", "linear_season",
                               "log_linear", "theta", "croston", "croston_sba", "damped", "auto")
SMOOTHING = "smoothing"                  # forecast(x, n, auto, smoothing): the smoothing methods run in the race too, their factors chosen
SEASON = "season"                        # forecast(x, n, winters, ..., season, auto): the season's length found in the data (calcs_season.py)
BEST = "auto"                            # forecast(x, n, holt, auto): the factors chosen by the errors of a grid; forecast(x, n, auto): the method (calcs_auto.py)
WANT: dict[Method, int] = {"moving": 1, "smooth": 1, "holt": 2, "winters": 3, "winters_mul": 3, "linear": 0, "naive": 0, "drift": 0, "snaive": 0,
                           "linear_season": 0, "log_linear": 0, "theta": 1, "croston": 1, "croston_sba": 1, "damped": 3, "auto": 0}   # the numbers of each method
SEASONAL: tuple[Method, ...] = ("winters", "winters_mul", "snaive", "linear_season")     # the methods with a season from the grain
CHOSEN: tuple[Method, ...] = ("smooth", "holt", "winters", "winters_mul", "theta", "damped", "croston", "croston_sba")     # the methods whose factors `auto` chooses
NO_BOUNDS: dict[Method, str] = {         # the methods without a prediction interval, and why
    "moving": "a moving average (it is no model of the errors)",
    "croston": "Croston's method (no model of intermittent values has it as its forecast: Shenstone and Hyndman, 2005; statsforecast gives none)",
    "croston_sba": "Croston's method (no model of intermittent values has it as its forecast: Shenstone and Hyndman, 2005; statsforecast gives none)"}
WORDS = ("forecast", "forecast_low", "forecast_high")
LEVELS = (0.8, 0.9, 0.95, 0.99)          # of a prediction interval: Tableau's 90, 95 (its default) and 99, and 80
MAX_AHEAD = 1000                         # n of forecast(x, n): up to this many periods
MAX_WINDOW = 1000                        # k of forecast(x, n, moving, k)


@dataclass(frozen=True, slots=True)
class Forecast:
    """forecast(x, n, method, ...) in a formula: x carried `ahead` periods forward. moving: the average of the last k
    values (params (k,)); smooth: simple exponential smoothing (alpha,); holt: Holt's linear trend (alpha, beta);
    winters, winters_mul: Holt-Winters' additive and multiplicative seasonal methods (alpha, beta, gamma); linear: the
    least-squares line through the periods. `chosen`: the factors chosen by the errors of a grid (`auto`), params empty.
    `side`: the value, or a bound of the prediction interval at `level`; `wide`: auto's race with the smoothing methods; `found`: the season's
    length found in the data of each series, not taken from the grain of the date."""
    side: Side
    ahead: int
    method: Method
    params: tuple[float, ...] = ()
    level: float = 0.95
    chosen: bool = False
    wide: bool = False
    found: bool = False

    @property
    def factors(self) -> tuple[str, ...]:
        """The names of the factors `auto` chooses, in the order of the columns that show them."""
        if self.method in ("croston", "croston_sba"):          # one for the values, one for the periods between them
            return ("alpha", "beta")
        return factor_names(self.method)[:WANT[self.method]]

    @property
    def runs(self) -> bool:
        """Whether the smoothing runs over the rows of its series (calcs_smooth.py) rather than being a closed form: the
        seasons, factors chosen by their errors, the interval of smoothing (from the one-step errors)."""
        return self.method in ("winters", "winters_mul") or self.chosen or (self.side != "value" and self.method in ("smooth", "holt", "theta", "damped"))

    def describe(self) -> str:
        factors = ("factors chosen by the grid (below)" if self.chosen else
                   ", ".join(f"{n} {v:g}" for n, v in zip(factor_names(self.method), self.params)))
        bound = f", its {self.level:.0%} prediction interval" if self.side != "value" else ""
        match self.method:
            case "moving":
                return f"the average of the last {int(self.params[0])} values"
            case "smooth":
                return (f"simple exponential smoothing ({factors}), the first value as the first level"
                        + (bound + " (Hyndman's closed form from the mean squared one-step error)" if bound else ""))
            case "holt":
                return (f"Holt's linear trend ({factors}), the first two values as the first level and trend"
                        + (bound + " (Hyndman's closed form from the mean squared one-step error)" if bound else ""))
            case "winters" | "winters_mul":
                kind = "additive" if self.method == "winters" else "multiplicative"
                return (f"Holt-Winters' {kind} seasonal method ({factors}), the first state from the first two seasons (Makridakis, "
                        f"Wheelwright and Hyndman: the mean of the first season as the level, its mean change to the second over the "
                        f"season's length as the trend, each value of the first season {'minus' if kind == 'additive' else 'over'} "
                        f"that level as its season)" + (bound + (" (Hyndman's closed form from the mean squared one-step error)" if self.method == "winters" else
                                                         " (the variance of ETS(M,A,M) from the mean squared relative one-step error, empty where a "
                                                         "one-step forecast is not above 0)") if bound else ""))
            case "linear":
                return "the least-squares line through the periods" + (
                    f", its {self.level:.0%} prediction interval (Student's t)" if self.side != "value" else "")
            case "naive" | "drift" | "snaive" | "linear_season" | "log_linear" | "theta" | "croston" | "croston_sba" | "damped":
                return described(self.method, factors, bound, self.chosen)
            case "auto":
                return ("the method chosen for each series by its error on the periods held out (calcs_auto.py)"
                        + (bound + " (that of the method chosen)" if bound else ""))
            case _:
                assert_never(self.method)


def forecast_of(name: str, args: list[exp.Expr]) -> Forecast:
    """The forecast of forecast(x, n, method, ...) (forecast_low, forecast_high) from its arguments after x; BadFormula
    when they are not a horizon, a method and its numbers."""
    side: Side = "low" if name == "forecast_low" else "high" if name == "forecast_high" else "value"
    usage = (f"{name}(x, n, method, ...): n the periods ahead (1 to {MAX_AHEAD}), method one of {', '.join(METHODS)}: "
             f"{name}(x, n, moving, k), {name}(x, n, smooth, alpha), {name}(x, n, holt, alpha, beta), {name}(x, n, winters, alpha, beta, "
             f"gamma), {name}(x, n, winters_mul, alpha, beta, gamma), {name}(x, n, linear), {name}(x, n, naive), drift, snaive, linear_season, "
             f"log_linear (no numbers), {name}(x, n, theta, alpha), {name}(x, n, croston, alpha), croston_sba, {name}(x, n, damped, alpha, beta, "
             f"phi); the word {BEST} in place of the factors chooses them ({name}(x, n, holt, {BEST})), in place of the method chooses it for each "
             f"series ({name}(x, n, {BEST}); {name}(x, n, {BEST}, {SMOOTHING}) with smooth, holt, damped and winters among them); the words {SEASON}, {BEST} after the factors of a method with a season ({', '.join(SEASONAL)}) "
             f"find its length in the data ({name}(x, n, snaive, {SEASON}, {BEST}))"
             + (f", with an optional level of the interval after them ({', '.join(f'{v:g}' for v in LEVELS)})" if side != "value" else ""))
    if len(args) < 2 or (ahead := _whole(args[0], MAX_AHEAD)) is None:
        raise BadFormula(usage)
    m, rest = args[1], args[2:]
    method = next((x for x in METHODS if isinstance(m, exp.Column) and not m.table and m.name.lower() == x), None)
    at = next((i for i, a in enumerate(rest) if _word(a) == SEASON), None)
    found = at is not None
    if at is not None:
        if len(rest) <= at + 1 or _word(rest[at + 1]) != BEST:
            raise BadFormula(f"{name}(x, n, ..., {SEASON}, {BEST}): {SEASON} is followed by {BEST}, its length found in the data; without the words it is "
                             f"the grain's (7 days, 52 weeks, 12 months, 4 quarters)")
        if method is not None and method not in SEASONAL:
            raise BadFormula(f"{name}(x, n, {method}, {SEASON}, {BEST}): the methods with a season are {', '.join(SEASONAL)}")
        rest = [*rest[:at], *rest[at + 2:]]
    chosen = bool(rest) and isinstance(rest[0], exp.Column) and not rest[0].table and rest[0].name.lower() == BEST
    wide = method == "auto" and bool(rest) and isinstance(rest[0], exp.Column) and not rest[0].table and rest[0].name.lower() == SMOOTHING
    numbers = [_number(a) for a in rest[int(chosen or wide):]]
    if method is None or any(v is None for v in numbers):
        raise BadFormula(usage)
    if chosen and method == "auto":
        raise BadFormula(f"{name}(x, n, {BEST}): {BEST} in place of the method chooses it among methods without factors, there are none to choose; "
                         f"{name}(x, n, {BEST}, {SMOOTHING}) runs the smoothing methods in the race too, their factors chosen")
    if chosen and method not in CHOSEN:
        raise BadFormula(f"{name}(x, n, {method}, {BEST}): {BEST} chooses smoothing factors; {method} has none to choose")
    vals = tuple(v for v in numbers if v is not None)
    want = 0 if chosen else WANT[method]
    level = 0.95
    if side != "value":
        if method in NO_BOUNDS:
            raise BadFormula(f"{name}(x, n, {method}, ...): no prediction interval for {NO_BOUNDS[method]}: {name}(x, n, linear), naive, drift, "
                             f"snaive, linear_season, log_linear, smooth, holt, damped, theta, winters or winters_mul")
        if len(vals) == want + 1:
            level, vals = vals[-1], vals[:-1]
            if level not in LEVELS:
                raise BadFormula(f"{name}: the level of the interval is one of {', '.join(f'{v:g}' for v in LEVELS)}")
    if len(vals) != want:
        raise BadFormula(usage)
    match method:
        case "moving":
            if not (vals[0].is_integer() and 1 <= vals[0] <= MAX_WINDOW):
                raise BadFormula(f"{name}(x, n, moving, k): k, the values averaged, is a whole number from 1 to {MAX_WINDOW}")
        case "smooth" | "holt" | "winters" | "winters_mul" | "theta" | "croston" | "croston_sba":
            if not all(0 < v < 1 for v in vals):
                raise BadFormula(f"{name}(x, n, {method}, ...): a smoothing factor is a number between 0 and 1, both excluded")
        case "damped":
            if not all(0 < v < 1 for v in vals):
                raise BadFormula(f"{name}(x, n, damped, alpha, beta, phi): each a number between 0 and 1, both excluded (phi 1 is holt; "
                                 f"Hyndman takes phi from 0.8 to 0.98)")
        case "linear" | "naive" | "drift" | "snaive" | "linear_season" | "log_linear" | "auto":
            pass
        case _:
            assert_never(method)
    return Forecast(side, ahead, method, vals, level, chosen, wide, found)


def _word(arg: exp.Expr) -> str | None:
    return arg.name.lower() if isinstance(arg, exp.Column) and not arg.table else None


def _whole(arg: exp.Expr, most: int) -> int | None:
    if isinstance(arg, exp.Literal) and not arg.is_string and arg.this.isdigit() and 1 <= int(arg.this) <= most:
        return int(arg.this)
    return None


def _number(arg: exp.Expr) -> float | None:
    if isinstance(arg, exp.Literal) and not arg.is_string:
        try:
            return float(arg.this)
        except ValueError:
            return None
    return None
