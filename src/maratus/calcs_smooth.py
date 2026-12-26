"""Smoothing run over the rows of a series (docs/design/forecasts.md, "Seasons, chosen factors, intervals"): what the
closed forms of calcs_forecast.py cannot give. Holt-Winters' seasonal methods (additive and multiplicative) are not
linear in the values, the one-step errors a grid of factors is chosen by and an interval is made of need each period's
own state. So the recursion runs: a recursive CTE, one step per period of the series (DuckDB, PostgreSQL, pg_duckdb,
Oracle, SQL Server), or a fold over the series' values gathered in an array (ClickHouse's arrayFold, Trino's reduce:
Trino unrolls a recursion into its plan and stops at 10 steps, ClickHouse runs a recursive member again over the whole
statement at every step). Either way one statement, and one row per series and set of factors at the end: the last
level, trend and seasons, the sum of the squared one-step errors and their number.

The state is a list of numbers: the level, the trend (holt and winters), the m seasons, oldest first (winters), the
sum of squared errors and their count. The first state is the textbook's (Hyndman and Athanasopoulos for simple
smoothing and Holt's: the first value, the first two; Makridakis, Wheelwright and Hyndman (1998) for the seasons: the
mean of the first season as the level, the mean change from the first season to the second over m as the trend, each
value of the first season minus (over) that level as its season), at the end of the periods it reads; the recursion
runs from the next one.

Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import TYPE_CHECKING, Literal, assert_never

from sqlglot import exp

from . import sqltree as t
from .calcs_spread import spread_ctes_t
from .sqltree import Piece

if TYPE_CHECKING:
    from .dialect import DuckDB

Smoother = Literal["smooth", "holt", "winters", "winters_mul", "damped"]
GRID = tuple(range(1, 10))               # a factor chosen by the grid is one of 0.1, 0.2, ..., 0.9 (tenths)
PHIS = (80, 85, 90, 95, 98)              # the damping factor phi chosen by the grid, in hundredths: Hyndman's range 0.8 to 0.98 (forecast::ets, statsmodels' ETSModel)
CROSTON_GRID = tuple(range(10, 31))      # each factor of Croston's method chosen, in hundredths: the 0.1 to 0.3 statsforecast's CrostonOptimized searches
FACTORS = ("alpha", "beta", "gamma")
RECURSIVE = re.compile(r"fc\d+r")     # the name of a run's recursive CTE
# the season of a date key: the periods of the cycle next above its grain (Tableau's "natural season length"). Weeks:
# 52, the whole number nearest the 52.18 weeks of a year (Hyndman and Athanasopoulos, weekly data); a year of 53 weeks
# moves the season by a week, which gamma follows. Tableau takes 13 for weeks (a quarter); a year is the season that
# holidays and sales repeat. A year has none in it.
SEASONS: dict[str, int] = {"day": 7, "week": 52, "retail_week": 52, "month": 12, "retail_month": 12,
                           "quarter": 4, "fiscal_quarter": 4, "retail_quarter": 4}


def factors_of(method: Smoother) -> int:
    """How many smoothing factors the method has: alpha; alpha, beta; alpha, beta, gamma (phi for the damped trend)."""
    return {"smooth": 1, "holt": 2, "winters": 3, "winters_mul": 3, "damped": 3}[method]


def factor_names(method: str) -> tuple[str, ...]:
    """The names of a forecast method's factors, in their order: (alpha, beta, gamma), the damped trend's third is phi."""
    return ("alpha", "beta", "phi") if method == "damped" else FACTORS


def grid(method: Smoother) -> list[tuple[float, float, float]]:
    """The candidates of the grid, (alpha, beta, gamma) with 0 where the method has no such factor, in the order ties
    are broken by: the smallest alpha, then beta, then gamma (the smoothest). gamma is at most 1 - alpha, the usual
    restriction of Holt-Winters (Hyndman and Athanasopoulos)."""
    k = factors_of(method)
    out = []
    for a in GRID:
        for b in GRID if k > 1 else (0,):
            if method == "damped":
                out += [(a / 10, b / 10, f / 100) for f in PHIS]
                continue
            for g in GRID if k > 2 else (0,):
                if k < 3 or a + g <= 10:
                    out.append((a / 10, b / 10, g / 10))
    return out


@dataclass(frozen=True, slots=True)
class Run:
    """One forecast that runs the smoothing over its series: `n` its number in the statement, `season` m (0 without
    one), `params` the factors given (alpha, beta, gamma; None: chosen by the grid). The series are the rows of `source`
    with the same `others` (columns), in the order of `key`, where `zone` is 0 (before the first period forecast), the
    value `y`. `series` "gaps": `y` the places of the values, the series smoothed the steps from each to the next
    (Croston's); `grid` the candidates of the factors; `second`: the column shown as its second factor (another run's).
    `found`: the column of the season's length found in the data of each series (calcs_season.py; 1: none, the seasons
    stay at 0, or 1, and the method is Holt's), `season` the longest: the state has a slot for each place up to it.
    `ahead`: the periods ahead whose variance winters_mul's bounds need (0: no bound; calcs_spread.py)."""
    n: int
    method: Smoother
    season: int
    params: tuple[float, float, float] | None
    others: tuple[str, ...]
    key: str
    y: str
    zone: str
    held: bool = False           # a backtest's: fitted on the periods before those held out, its factors no measure's columns
    source: str = "w0"           # the CTE whose rows hold y and zone: w where y is a window over the values of w0
    series: Literal["values", "gaps"] = "values"
    grid: Literal["tenths", "croston"] = "tenths"
    second: str | None = None
    found: str | None = None
    ahead: int = 0
    step: str = ""               # the column of each row's place among the periods forecast (1, 2, ...)

    @property
    def size(self) -> int:
        """The numbers of the state: level, trend, seasons, (the sum of squared relative errors,) the sum of squared errors,
        their count."""
        return {"smooth": 1, "holt": 2, "winters": 2 + self.season, "winters_mul": 2 + self.season, "damped": 2}[self.method] + (3 if self.ahead else 2)

    @property
    def relative(self) -> int:
        """The place of the sum of squared relative errors in the state, where a bound needs it."""
        return self.size - 3

    @property
    def spread(self) -> str:
        """The column of the variance of a period forecast over its season squared (calcs_spread.py)."""
        return f"__fc{self.n}v"

    @property
    def columns(self) -> tuple[str, ...]:
        """The columns the run adds to the rows of the answer."""
        own = [f"__fc{self.n}{x[0]}" for j, x in enumerate(FACTORS) if j != 1 or self.second is None]      # another run adds its own
        return (*(self.column(i) for i in range(self.size)), *own, *([self.spread] if self.ahead else []))

    @property
    def first(self) -> int:
        """The place of the first state: after the values it is made of (the first, the second, the first season)."""
        return {"smooth": 1, "holt": 2, "winters": self.season, "winters_mul": self.season, "damped": 2}[self.method]

    @property
    def need(self) -> int:
        """The values a series needs: the first state's (two seasons for the seasons' trend)."""
        return {"smooth": 1, "holt": 2, "winters": 2 * self.season, "winters_mul": 2 * self.season, "damped": 2}[self.method]

    def column(self, i: int) -> str:
        """The column of the i-th number of the last state in the rows of the answer."""
        return f"__fc{self.n}c{i}"

    def factor(self, j: int) -> str:
        """The column of the j-th factor (alpha, beta, gamma) the last state was run with."""
        if j == 1 and self.second is not None:
            return self.second
        return f"__fc{self.n}{FACTORS[j][0]}"


def _col(name: str, table: str | None = None) -> exp.Column:
    """A column of the statement by its engine name (unquoted)."""
    return t.col(name, table, quoted=False)


def _init(r: Run, y: str, s: str) -> list[exp.Expr]:
    """The first state as aggregates over a series' rows (y the value, s its place): NULL where a value it reads is."""
    neutral = t.lit(1 if r.method == "winters_mul" else 0)

    def at(i: int) -> exp.Expr:
        return t.agg("max", t.case([(t.compare(_col(s), "=", t.lit(i)), _col(y))]))

    def m(times: int = 1, whole: bool = False) -> exp.Expr:       # the season's length, a column where it is found (`whole`: over the series)
        if r.found is None:
            return t.lit(times * r.season)
        length = t.agg("max", _col("m")) if whole else _col("m")
        return length if times == 1 else t.times(t.lit(times), length)

    def within(seasons: int) -> exp.Expr:
        return t.case([(t.compare(_col(s), "<=", m(seasons)), _col(y))])

    match r.method:
        case "smooth":
            state = [at(1)]
        case "holt" | "damped":
            state = [at(2), t.minus(at(2), at(1))]
        case "winters" | "winters_mul":
            def full() -> exp.Expr:
                count = t.agg("count", within(2))
                if r.method == "winters_mul":      # Tableau: no multiplicative model over a value at or below 0
                    return t.and_(t.compare(count, "=", m(2, True)), t.compare(t.agg("min", within(2)), ">", t.lit(0)))
                return t.compare(count, "=", m(2, True))

            def first() -> exp.Expr:
                return t.agg("sum", within(1))

            def level() -> exp.Expr:
                return t.div(first(), m(1, True))

            def trend() -> exp.Expr:
                change = t.case([(t.and_(t.compare(_col(s), ">", m()), t.compare(_col(s), "<=", m(2))), _col(y))])
                square = t.lit(r.season ** 2) if r.found is None else t.paren(t.times(m(1, True), m(1, True)))
                return t.div(t.paren(t.minus(t.agg("sum", change), first())), square)

            def season(i: int) -> exp.Expr:
                one = t.minus(at(i), level()) if r.method == "winters" else t.div(at(i), t.func("nullif", level(), t.lit(0)))
                if r.found is None:
                    return one
                return t.case([(t.compare(m(1, True), "=", t.lit(1)), t.fresh(neutral)), (t.compare(m(1, True), ">=", t.lit(i)), one)], t.lit(0))

            def state_value(v: Callable[[], exp.Expr]) -> exp.Expr:
                return t.case([(full(), v())])

            def season_value(i: int) -> Callable[[], exp.Expr]:
                return lambda: season(i)

            state = [state_value(level), state_value(trend), *(state_value(season_value(i)) for i in range(1, r.season + 1))]
        case _:
            assert_never(r.method)
    # without a season the state is Holt's a period early: the first error, of the second value that makes the trend, is none
    count = t.lit(0) if r.found is None else t.case([(t.compare(m(1, True), "=", t.lit(1)), t.lit(-1))], t.lit(0))
    return [*state, *([t.lit(0)] if r.ahead else []), t.lit(0), count]


def _step(r: Run, s: Callable[[int], exp.Expr], y: Callable[[], exp.Expr], a: Callable[[], exp.Expr], b: Callable[[], exp.Expr],
          g: Callable[[], exp.Expr], length: Callable[[], exp.Expr]) -> list[exp.Expr]:
    """The state after the value y from the state s (s(i): its i-th number, from 0), with the factors a, b, g: Hyndman
    and Athanasopoulos' component form, the one-step error y minus the forecast of y added up squared. The damped trend's
    phi is in g; `length`: the season's, where it is found in the data."""
    m = r.season

    def seasons(new: Callable[[], exp.Expr]) -> list[exp.Expr]:
        """The seasons after this period, the oldest first: each moved up, the new one last (at the season's length)."""
        if r.found is None:
            return [*(s(2 + i) for i in range(1, m)), new()]
        neutral = t.lit(1 if r.method == "winters_mul" else 0)
        moved = [s(2 + i) if i < m else t.lit(0) for i in range(1, m + 1)]
        return [t.case([(t.compare(length(), "=", t.lit(i)), neutral if i == 1 else new())], x) for i, x in enumerate(moved, 1)]

    def one(x: Callable[[], exp.Expr]) -> exp.Expr:
        return t.paren(t.minus(t.lit(1), x()))

    def finish(new: list[exp.Expr], ahead: Callable[[], exp.Expr]) -> list[exp.Expr]:
        def miss() -> exp.Expr:
            return t.paren(t.minus(y(), t.paren(ahead())))

        def relative() -> exp.Expr:        # the error over the forecast, the model's (ETS(M,A,M)): none where the forecast is not above 0
            above = t.case([(t.compare(ahead(), ">", t.lit(0)), t.paren(ahead()))])
            return t.paren(t.div(miss(), above))

        extra = [t.plus(s(r.relative), t.times(relative(), relative()))] if r.ahead else []
        return [*new, *extra, t.plus(s(r.size - 2), t.times(miss(), miss())), t.plus(s(r.size - 1), t.lit(1))]

    def carried(level: Callable[[], exp.Expr]) -> exp.Expr:
        return t.plus(t.times(b(), t.paren(t.minus(level(), s(0)))), t.times(one(b), s(1)))

    match r.method:
        case "smooth":
            return finish([t.plus(t.times(a(), y()), t.times(one(a), s(0)))], lambda: s(0))
        case "holt":
            def level() -> exp.Expr:
                return t.plus(t.times(a(), y()), t.times(one(a), t.paren(t.plus(s(0), s(1)))))

            return finish([level(), carried(level)], lambda: t.plus(s(0), s(1)))
        case "damped":
            def level() -> exp.Expr:
                return t.plus(t.times(a(), y()), t.times(one(a), t.paren(t.plus(s(0), t.times(g(), s(1))))))

            return finish([level(), t.plus(t.times(b(), t.paren(t.minus(level(), s(0)))), t.times(t.times(one(b), g()), s(1)))],
                          lambda: t.plus(s(0), t.times(g(), s(1))))
        case "winters":
            def level() -> exp.Expr:
                return t.plus(t.times(a(), t.paren(t.minus(y(), s(2)))), t.times(one(a), t.paren(t.plus(s(0), s(1)))))

            def season() -> exp.Expr:
                return t.plus(t.times(g(), t.paren(t.minus(t.minus(y(), s(0)), s(1)))), t.times(one(g), s(2)))

            return finish([level(), carried(level), *seasons(season)], lambda: t.plus(t.plus(s(0), s(1)), s(2)))
        case "winters_mul":          # empty from a value at or below 0 on, as the first state is
            def level() -> exp.Expr:
                return t.plus(t.div(t.times(a(), y()), t.func("nullif", s(2), t.lit(0))), t.times(one(a), t.paren(t.plus(s(0), s(1)))))

            def season() -> exp.Expr:
                return t.plus(t.div(t.times(g(), y()), t.func("nullif", t.plus(s(0), s(1)), t.lit(0))), t.times(one(g), s(2)))

            new = [level(), carried(level), *seasons(season)]
            return finish([t.case([(t.compare(y(), ">", t.lit(0)), v)]) for v in new],
                          lambda: t.times(t.paren(t.plus(s(0), s(1))), s(2)))
        case _:
            assert_never(r.method)


def _grid_sql(r: Run) -> exp.Select:
    """The factors run with, (a, b, g), as a query: the one row given, or the grid."""
    if r.params is not None:
        return t.select([t.alias(t.cast(t.lit(v), "DOUBLE"), x, quoted=False) for v, x in zip(r.params, "abg")])

    if r.grid == "croston":
        hundredths = t.subquery(t.union_all([t.select([t.alias(t.lit(i), "i", quoted=False)]) for i in CROSTON_GRID]), "aa")
        return t.select([t.alias(t.div(t.cast(_col("i", "aa"), "DOUBLE"), t.lit(100)), "a", quoted=False),
                         *(t.alias(t.cast(t.lit(0), "DOUBLE"), x, quoted=False) for x in "bg")], hundredths)

    def phis() -> exp.Subquery:
        return t.subquery(t.union_all([t.select([t.alias(t.lit(i), "i", quoted=False)]) for i in PHIS]), "gg")

    k = factors_of(r.method)
    picks = [*(t.subquery(t.union_all([t.select([t.alias(t.lit(i), "i", quoted=False)]) for i in GRID]), f"{x}{x}") for x in "abg"[:k])]
    cols = [t.alias(t.div(t.cast(_col("i", f"{x}{x}"), "DOUBLE"), t.lit(10)), x, quoted=False) if j < k
            else t.alias(t.cast(t.lit(0), "DOUBLE"), x, quoted=False) for j, x in enumerate("abg")]
    if r.method == "damped":           # phi from 0.8 to 0.98, in hundredths
        picks[2] = phis()
        cols[2] = t.alias(t.div(t.cast(_col("i", "gg"), "DOUBLE"), t.lit(100)), "g", quoted=False)
        return t.select(cols, picks[0], joins=[t.join(p, how="CROSS") for p in picks[1:]])
    where = t.compare(t.plus(_col("i", "aa"), _col("i", "gg")), "<=", t.lit(10)) if k == 3 else None
    return t.select(cols, picks[0], joins=[t.join(p, how="CROSS") for p in picks[1:]], where=where)


def run_ctes_t(r: Run, source: str, d: DuckDB) -> tuple[list[exp.CTE], str]:
    """The CTEs that run the smoothing over the series of `source` for each set of factors and keep, for each series,
    the last state of the set chosen (the given one, or the grid's with the smallest sum of squared errors), and the
    name of the last one: its columns the other keys, the factors (a, b, g) and the state (c0, c1, ...)."""
    p = f"fc{r.n}"
    o = list(r.others)
    found = ["m"] if r.found is not None else []         # the season's length, carried with the state
    keys = [_col(k) for k in o]

    def part() -> list[exp.Column]:
        return [_col(k) for k in o]

    def alias(name: str, x: Piece) -> exp.Alias:
        return t.alias(x, name, quoted=False)

    def assigned(target: str = "q") -> list[exp.Expr]:
        return [t.alias(_col(k, target), k, quoted=False) for k in o]

    if r.method in ("smooth", "holt", "damped"):      # the values there are, a period without one skipped (as the closed forms)
        y: exp.Expr = _col(r.y)
        if r.series == "gaps":              # the step from the value before to this one; the first: its place
            before = t.framed(t.agg("max", _col(r.y)), part(), [t.ordered(_col(r.key))], (1, "PRECEDING", 1, "PRECEDING"))
            y = t.minus(_col(r.y), t.func("coalesce", before, t.lit(0)))
        series = t.cte(f"{p}s", t.select(
            [*keys, alias("y", y), alias("t", t.window(t.func("row_number"), part(), [t.ordered(_col(r.key))])),
             alias("n", t.window(t.agg("count"), part()))],
            t.table(source), where=t.and_(t.compare(_col(r.zone), "=", t.lit(0)), t.not_(t.is_null(_col(r.y))))))
    else:                                   # every period from the first value: an empty one leaves the season nothing to follow
        def seen() -> exp.Window:
            return t.framed(t.agg("count", _col(r.y)), part(), [t.ordered(_col(r.key))], t.RUNNING)

        lengths = [alias("m", _col(r.found))] if r.found is not None else []
        inner = t.select([*keys, alias("k", _col(r.key)), alias("y", _col(r.y)), alias("seen", seen()), *lengths], t.table(source),
                         where=t.compare(_col(r.zone), "=", t.lit(0)))
        series = t.cte(f"{p}s", t.select(
            [*keys, _col("y"), alias("t", t.window(t.func("row_number"), part(), [t.ordered(_col("k"))])),
             alias("n", t.window(t.agg("count"), part())), *(_col(c) for c in found)],
            t.subquery(inner, "q"), where=t.compare(_col("seen"), ">", t.lit(0))))
    state = [f"c{i}" for i in range(r.size)]
    init = _init(r, "y", "t")
    first_cols = [*keys, t.alias(t.agg("max", _col("n")), "n", quoted=False),
                  *(t.alias(t.cast(v, "DOUBLE"), f"c{i}", quoted=False) for i, v in enumerate(init))]
    first_cols += [t.alias(t.agg("max", _col(c)), c, quoted=False) for c in found]
    if d.folds:          # the values after those of the first state, in order
        first_cols.append(alias("ys", d.array_of_t(_col("y"), t.paren(t.minus(_col("t"), _col("m"))), 0) if found else
                                d.array_of_t(_col("y"), _col("t"), r.first)))
    first = t.cte(f"{p}i", t.select(first_cols, t.table(f"{p}s"), group_by=keys if o else ()))

    def grid_join() -> list[exp.Join]:
        return [t.join(t.subquery(_grid_sql(r), "g"), how="CROSS")]

    def needed() -> exp.Expr:
        return t.compare(_col("n", "i"), ">=", t.times(t.lit(2), _col("m", "i")) if found else t.lit(r.need))

    ik = [_col(k, "i") for k in o]
    grid_cols = [alias("n", _col("n", "i")), alias("a", _col("a", "g")), alias("b", _col("b", "g")), alias("g", _col("g", "g")),
                 *(alias(c, _col(c, "i")) for c in found)]
    if d.folds:
        steps = _step(r, lambda i: d.item_t(_col("__st"), i), lambda: _col("__y"), lambda: _col("a", "g"), lambda: _col("b", "g"),
                      lambda: _col("g", "g"), lambda: _col("m", "i"))
        folded = d.fold_t(_col("ys", "i"), [_col(c, "i") for c in state], "__st", "__y", steps)
        inner = t.select([*ik, *grid_cols, alias("st", folded)], t.table(f"{p}i", "i"), joins=grid_join(), where=needed())
        run = t.cte(f"{p}r", t.select(
            [*keys, alias("t", _col("n")), *[_col(c) for c in ("n", "a", "b", "g", *found)],
             *(t.alias(d.item_t(_col("st"), i), f"c{i}", quoted=False) for i in range(r.size))],
            t.subquery(inner, "q")))
    else:
        steps = _step(r, lambda i: _col(f"c{i}", "r"), lambda: _col("y", "s"), lambda: _col("a", "r"), lambda: _col("b", "r"),
                      lambda: _col("g", "r"), lambda: _col("m", "r"))
        cols = [*o, "t", "n", "a", "b", "g", *found, *state]
        on = t.and_(*(d.same_t(_col(k, "r"), _col(k, "s")) for k in o), t.compare(_col("t", "s"), "=", t.plus(_col("t", "r"), t.lit(1))))
        opening = t.select(
            [*ik, alias("t", t.cast(_col("m", "i") if found else t.lit(r.first), "INTEGER")), *grid_cols, *(t.alias(_col(c, "i"), c, quoted=False) for c in state)],
            t.table(f"{p}i", "i"), joins=grid_join(), where=needed())
        nxt_cols = [*(_col(k, "r") for k in o), t.cast(t.plus(_col("t", "r"), t.lit(1)), "INTEGER"),
                    *(_col(c, "r") for c in ("n", "a", "b", "g", *found)), *(t.cast(v, "DOUBLE") for v in steps)]
        nxt = t.select(nxt_cols, t.table(f"{p}r", "r"), joins=[t.join(t.table(f"{p}s", "s"), on)])
        run = t.named_cte(f"{p}r", cols, t.union_all([opening, nxt]))
    # the state after the last value, t = n. Written t >= n, the same as t stops there: PostgreSQL expects one row of an equality of
    # two columns and reads the whole run again for each row of the answer (300 series of 152 days: over 30 s, 2 s so)
    last = t.select([*keys, *(_col(c) for c in ("a", "b", "g", *found)), *(_col(c) for c in state)], t.table(f"{p}r"),
                    where=t.compare(_col("t"), ">=", _col("n")))
    if r.params is not None:
        return [series, first, run, t.cte(f"{p}f", last)], f"{p}f"
    e = f"c{r.size - 2}"
    # the set of factors with the smallest sum of squared errors, compared to 9 places of its share of the largest (the last
    # bits of a sum differ between databases), ties to the smallest alpha, beta, gamma; an empty sum (a series without
    # its values) last
    spread = t.select([*keys, *(_col(c) for c in ("a", "b", "g", *found, *state)), alias("mx", t.window(t.agg("max", _col(e)), part()))],
                      t.table(f"{p}r"), where=t.compare(_col("t"), ">=", _col("n")))
    ordering = [t.ordered(t.case([(t.is_null(_col(e)), t.lit(1))], t.lit(0))),
                t.ordered(t.func("coalesce", t.func("round", t.div(_col(e), t.func("nullif", _col("mx"), t.lit(0))), t.lit(9)), t.lit(0))),
                *(t.ordered(_col(x)) for x in "abg")]
    ranked = t.select([*keys, *(_col(c) for c in ("a", "b", "g", *found, *state)), alias("k", t.window(t.func("row_number"), part(), ordering))],
                      t.subquery(spread, "q"))
    def ran(x: str) -> exp.Expr:           # no factors chosen where no set ran, no gamma without a season
        there = t.not_(t.is_null(_col(e)))
        return t.and_(there, t.compare(_col("m"), ">", t.lit(1))) if found and x == "g" else there

    shown = [t.alias(t.case([(ran(x), _col(x))]), x, quoted=False) for x in "abg"]
    final = t.select([*keys, *shown, *(_col(c) for c in (*found, *state))], t.subquery(ranked, "q"), where=t.compare(_col("k"), "=", t.lit(1)))
    return [series, first, run, t.cte(f"{p}f", final)], f"{p}f"


def joined_t(runs: Sequence[Run], columns: Sequence[str], source: str, d: DuckDB) -> list[exp.CTE]:
    """The CTEs of every run, then wr: the rows of `source` (its `columns` as the builder names them) with each run's
    last state and factors joined by the other keys of its series (every row of a series the same)."""
    ctes: list[exp.CTE] = []
    added: list[exp.Expr] = []
    joins: list[exp.Join] = []
    for r in runs:
        more, name = run_ctes_t(r, r.source, d)
        ctes += more
        on: exp.Expr = t.and_(*(d.same_t(_col(k, source), _col(k, name)) for k in r.others)) if r.others else t.compare(t.lit(1), "=", t.lit(1))
        joins.append(t.join(t.table(name), on, "LEFT"))
        added += [t.alias(_col(f"c{i}", name), r.column(i), quoted=False) for i in range(r.size)]
        added += [t.alias(_col(x, name), r.factor(j), quoted=False) for j, x in enumerate("abg") if j != 1 or r.second is None]
        if r.ahead:              # the variance of each period ahead, joined by its step
            more, name = spread_ctes_t(r, name, d)
            ctes += more
            joins.append(t.join(t.table(name), t.and_(*(d.same_t(_col(k, source), _col(k, name)) for k in r.others),
                                                      t.compare(_col(r.step, source), "=", _col("h", name))), "LEFT"))
            added.append(t.alias(_col("v", name), r.spread, quoted=False))
    body = t.select([*(t.aliased(t.column(c, source), c) for c in columns), *added], t.table(source), joins=joins)
    return [*ctes, t.cte("wr", body)]


def estimate_sql_t(r: Run, h: str, side: Literal["value", "low", "high"], level: float) -> exp.Expr:
    """The forecast h periods after the last state (h: the name of the row's step column, 1, 2, ...), or a bound of its
    interval: Hyndman and Athanasopoulos' closed forms of the variance of the h-step error, sigma^2 the mean of the
    squared one-step errors (a tree)."""
    m = r.season

    def c(i: int) -> exp.Column:
        return _col(r.column(i))

    def step() -> exp.Column:
        return _col(h)

    def factor(j: int) -> exp.Column:
        return _col(r.factor(j))

    def length() -> exp.Expr:
        return t.lit(m) if r.found is None else _col(r.found)

    def phase() -> exp.Expr:
        return t.case_of(t.mod(t.paren(t.minus(step(), t.lit(1))), length()), [(t.lit(i), c(2 + i)) for i in range(m)])

    def value() -> exp.Expr:
        match r.method:
            case "smooth":
                return c(0)
            case "holt":
                return t.plus(c(0), t.times(step(), c(1)))
            case "damped":                 # the level plus (phi + phi^2 + ... + phi^h) times the trend
                def power() -> exp.Expr:
                    return t.func("power", factor(2), step())

                done = t.div(t.times(factor(2), t.paren(t.minus(t.lit(1), power()))), t.paren(t.minus(t.lit(1), factor(2))))
                return t.plus(c(0), t.times(done, c(1)))
            case "winters" | "winters_mul":
                body = t.plus(c(0), t.times(step(), c(1)))
                return t.plus(body, phase()) if r.method == "winters" else t.times(t.paren(body), phase())
            case _:
                assert_never(r.method)

    if side == "value":
        return value()

    z = NormalDist().inv_cdf(1 - (1 - level) / 2)
    if r.method == "winters_mul":          # around the value: its season times the spread of the level and trend (calcs_spread.py)
        around = t.times(t.times(t.lit(z), t.func("abs", phase())), t.func("sqrt", _col(r.spread)))
        return t.minus(value(), around) if side == "low" else t.plus(value(), around)

    def alpha() -> exp.Expr:
        return factor(0)

    def hh() -> exp.Expr:
        return t.cast(step(), "DOUBLE")

    def trend() -> exp.Expr:
        """({a} * {a} + {a} * {b} * {hh} + {b} * {b} * {hh} * (2 * {hh} - 1) / 6) as the text reads it: {b} stands for
        the text {a} * {b}, so the products join left to right."""
        first = t.times(alpha(), alpha())
        second = t.times(t.times(t.times(alpha(), alpha()), factor(1)), hh())
        third = t.times(t.times(t.times(t.times(t.times(alpha(), factor(1)), alpha()), factor(1)), hh()),
                        t.paren(t.minus(t.times(t.lit(2), hh()), t.lit(1))))
        return t.paren(t.plus(t.plus(first, second), t.div(third, t.lit(6))))

    def variance() -> exp.Expr:
        match r.method:
            case "smooth":
                return t.plus(t.lit(1), t.times(t.times(alpha(), alpha()), t.paren(t.minus(hh(), t.lit(1)))))
            case "holt":
                return t.plus(t.lit(1), t.times(t.paren(t.minus(hh(), t.lit(1))), trend()))
            case "damped":
                return damped_variance_t(alpha, lambda: factor(1), lambda: factor(2), hh)
            case "winters":
                def periods() -> exp.Expr:
                    return t.func("floor", t.div(t.paren(t.minus(hh(), t.lit(1))), length()))

                def wave() -> exp.Expr:
                    seasons = t.times(t.times(t.times(alpha(), factor(1)), length()), t.paren(t.plus(periods(), t.lit(1))))
                    return t.plus(t.plus(t.times(t.lit(2), alpha()), factor(2)), seasons)

                level = t.plus(t.lit(1), t.times(t.paren(t.minus(hh(), t.lit(1))), trend()))
                tilt = t.times(t.times(factor(2), periods()), t.paren(wave()))
                return t.plus(level, tilt if r.found is None else t.case([(t.compare(length(), ">", t.lit(1)), tilt)], t.lit(0)))
            case "winters_mul":
                raise AssertionError("no closed form: calcs_spread.py")
            case _:
                assert_never(r.method)

    sigma2 = t.div(c(r.size - 2), t.func("nullif", c(r.size - 1), t.lit(0)))
    shift = t.times(t.lit(z), t.func("sqrt", t.times(sigma2, t.paren(variance()))))
    return t.minus(value(), shift) if side == "low" else t.plus(value(), shift)


def damped_variance_t(a: Callable[[], exp.Expr], b: Callable[[], exp.Expr], phi: Callable[[], exp.Expr], h: Callable[[], exp.Expr]) -> exp.Expr:
    """SQL: the variance of the damped trend's error h periods ahead over sigma^2 (Hyndman, Koehler, Ord and Snyder 2008,
    table 6.1, ETS(A,Ad,N)): 1 + a^2 (h - 1) + b phi h / (1 - phi)^2 (2a(1 - phi) + b phi) - b phi (1 - phi^h) / ((1 - phi)^2
    (1 - phi^2)) (2a(1 - phi^2) + b phi (1 + 2 phi - phi^h)), b the trend's factor of the innovations form (alpha times
    Holt's beta): the sum 1 + sum over j < h of (a + b (phi + ... + phi^j))^2 in closed form. `a` and `b` build the two
    factors (alpha and Holt's beta); in the products the text writes b as a * b without parentheses, so the products join
    left to right."""

    def one_minus() -> exp.Expr:
        return t.paren(t.minus(t.lit(1), phi()))

    def one_minus_sq() -> exp.Expr:
        return t.paren(t.minus(t.lit(1), t.times(phi(), phi())))

    def power() -> exp.Expr:
        return t.func("power", phi(), h())

    def chain(*xs: Callable[[], exp.Expr]) -> exp.Expr:
        out = xs[0]()
        for x in xs[1:]:
            out = t.times(out, x())
        return out

    head = t.plus(t.lit(1), t.times(t.times(a(), a()), t.paren(t.minus(h(), t.lit(1)))))
    # + a * b * phi * h / ((1 - phi) * (1 - phi)) * (2 * a * (1 - phi) + a * b * phi)
    left = t.div(chain(a, b, phi, h), t.paren(t.times(one_minus(), one_minus())))
    block1 = t.paren(t.plus(t.times(t.times(t.lit(2), a()), one_minus()), chain(a, b, phi)))
    # - a * b * phi * (1 - phi^h) / ((1 - phi) * (1 - phi) * (1 - phi * phi)) * (2 * a * (1 - phi * phi) + a * b * phi * (1 + 2 * phi - phi^h))
    right = t.div(chain(a, b, phi, lambda: t.paren(t.minus(t.lit(1), power()))),
                  t.paren(t.times(t.times(one_minus(), one_minus()), one_minus_sq())))
    tail = t.paren(t.minus(t.plus(t.lit(1), t.times(t.lit(2), phi())), power()))
    block2 = t.paren(t.plus(t.times(t.times(t.lit(2), a()), one_minus_sq()), chain(a, b, phi, lambda: tail)))
    return t.minus(t.plus(head, t.times(left, block1)), t.times(right, block2))


def recursive(ctes: Sequence[exp.CTE]) -> bool:
    """Whether a WITH holds a run's recursive CTE (its name with a list of columns): WITH RECURSIVE then."""
    return any(c.args["alias"].args.get("columns") and RECURSIVE.fullmatch(c.alias) for c in ctes)
