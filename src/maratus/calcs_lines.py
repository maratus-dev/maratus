"""The closed forms a forecast's SQL is made of (docs/design/forecasts.md): the least-squares line through a series and its
prediction interval, the weights of a value in Holt's level and trend, Student's t."""
from __future__ import annotations

import math
from collections.abc import Callable
from functools import cache
from statistics import NormalDist
from typing import Literal

from sqlglot import exp

from . import sqltree as t
from .sqltree import Piece

Over = Callable[[Piece], exp.Window]        # a window over the whole series (the PARTITION BY of the forecast, nothing more)
T_TABLE = 60                             # Student's t quantiles written out up to this many degrees of freedom, a series after


def num(v: float) -> exp.Expr:
    """A float as an SQL literal with every digit (a double)."""
    return t.cast(t.lit(v), "DOUBLE") if "e" in repr(v) else t.lit(v)


def _col(name: str) -> exp.Column:
    """A column of the rows by its engine name (unquoted)."""
    return t.col(name, quoted=False)


def line_t(side: Literal["value", "low", "high"], level: float, y: str, x: str, over: Over) -> exp.Expr:
    """The least-squares line through the values (y) at their places (x), at this row's place, as a tree: the sums SQL's
    regr_slope and regr_intercept are made of (written out: every database has sum, not every one regr_* over a window);
    for a bound, plus or minus t * s * sqrt(1 + 1/n + (x0 - mean x)^2 / Sxx), the prediction interval of a new value."""

    def n() -> exp.Expr:
        return over(t.agg("count", _col(y)))

    def sx() -> exp.Expr:
        return over(t.agg("sum", t.case([(t.not_(t.is_null(_col(y))), _col(x))])))

    def sy() -> exp.Expr:
        return over(t.agg("sum", _col(y)))

    def sxx() -> exp.Expr:
        return over(t.agg("sum", t.case([(t.not_(t.is_null(_col(y))), t.times(_col(x), _col(x)))])))

    def sxy() -> exp.Expr:
        return over(t.agg("sum", t.times(_col(y), _col(x))))

    def cxx() -> exp.Expr:
        return t.paren(t.minus(sxx(), t.div(t.times(sx(), sx()), n())))

    def cxy() -> exp.Expr:
        return t.paren(t.minus(sxy(), t.div(t.times(sx(), sy()), n())))

    def slope() -> exp.Expr:
        return t.paren(t.div(cxy(), t.func("nullif", cxx(), t.lit(0))))

    def centred() -> exp.Expr:
        return t.paren(t.minus(_col(x), t.div(sx(), n())))

    def line() -> exp.Expr:
        return t.paren(t.plus(t.div(sy(), n()), t.times(slope(), centred())))

    if side == "value":
        return line()

    def df() -> exp.Expr:
        return t.minus(n(), t.lit(2))

    def half() -> exp.Expr:
        syy = over(t.agg("sum", t.times(_col(y), _col(y))))
        sse = t.func("greatest", t.minus(t.minus(syy, t.div(t.times(sy(), sy()), n())), t.times(slope(), cxy())), t.lit(0))
        spread = t.func("sqrt", t.plus(t.plus(t.lit(1), t.div(t.lit(1.0), n())),
                                        t.div(t.times(centred(), centred()), t.func("nullif", cxx(), t.lit(0)))))
        return t.times(t.times(t_sql_t(level, df), t.func("sqrt", t.div(sse, t.paren(df())))), spread)

    return t.minus(line(), half()) if side == "low" else t.plus(line(), half())


def holt_t(alpha: float, beta: float, k: str, tc: str) -> tuple[exp.Expr, exp.Expr]:
    """The weights of a value in Holt's level and trend at the last value fitted, as trees over k (the values after it) and
    tc (its place among them, from 1). With l2 = y2, b2 = y2 - y1 (the first two values) and for t > 2
    s_t = A s_(t-1) + c y_t, s = (level, trend), A = [[1 - a, 1 - a], [-ab, 1 - ab]], c = (a, ab): the last state is
    A^(T-2) s2 + sum A^(T-t) c y_t. By Cayley-Hamilton A^m u = p_m A u - det(A) p_(m-1) u, where p_m = (L1^m - L2^m) /
    (L1 - L2) over the eigenvalues of A (r^(m-1) sin(m th) / sin(th) when they are complex, m L^(m-1) when one): a closed
    form in m, which SQL's power and sin compute in each row."""
    a, b = alpha, beta
    tr, det = 2 - a - a * b, 1 - a
    p = p_t(tr, det)

    def weight(m: Piece, u: tuple[float, float], i: int) -> exp.Expr:
        au = ((1 - a) * (u[0] + u[1]), -a * b * u[0] + (1 - a * b) * u[1])
        earlier = t.minus(t.paren(t.fresh(m)), t.lit(1))      # the text ({m}) - 1
        if u[i]:
            return t.paren(t.minus(t.times(num(au[i]), p(t.fresh(m))), t.times(num(det * u[i]), p(earlier))))
        return t.paren(t.times(num(au[i]), p(t.fresh(m))))

    def of(i: int) -> exp.Expr:
        return t.case([(t.compare(_col(tc), "=", t.lit(1)), weight(t.minus(_col(k), t.lit(1)), (0.0, -1.0), i)),
                       (t.compare(_col(tc), "=", t.lit(2)), weight(_col(k), (1.0, 1.0), i))],
                      weight(_col(k), (a, a * b), i))
    return of(0), of(1)


def p_t(tr: float, det: float) -> Callable[[Piece], exp.Expr]:
    """p_m for the eigenvalues of a 2 x 2 matrix with this trace and determinant, as a function of m's tree (or text)."""
    disc = tr * tr - 4 * det
    if disc > 1e-14:
        l1, l2 = (tr + math.sqrt(disc)) / 2, (tr - math.sqrt(disc)) / 2

        def real(m: Piece) -> exp.Expr:
            return t.paren(t.div(t.minus(t.func("power", num(l1), t.fresh(m)), t.func("power", num(l2), t.fresh(m))), num(l1 - l2)))
        return real
    if disc < -1e-14:
        r = math.sqrt(det)
        th = math.acos(tr / (2 * r))

        def complex_(m: Piece) -> exp.Expr:
            raised = t.func("power", num(r), t.minus(t.paren(t.fresh(m)), t.lit(1)))
            wave = t.func("sin", t.times(t.paren(t.fresh(m)), num(th)))
            return t.paren(t.div(t.times(raised, wave), num(math.sin(th))))
        return complex_
    lam = tr / 2

    def single(m: Piece) -> exp.Expr:
        return t.paren(t.times(t.paren(t.fresh(m)), t.func("power", num(lam), t.minus(t.paren(t.fresh(m)), t.lit(1)))))
    return single


# --- Student's t, for the prediction interval

def t_sql_t(level: float, df: Callable[[], exp.Expr]) -> exp.Expr:
    """Tree: the quantile of Student's t with df degrees of freedom (a builder of the expression, a new node each call)
    that leaves (1 - level) / 2 above it: the values written out up to T_TABLE, a Cornish-Fisher series in 1 / df after
    (closer than 1e-10 there)."""
    p = 1 - (1 - level) / 2
    z = NormalDist().inv_cdf(p)
    g = ((z ** 3 + z) / 4, (5 * z ** 5 + 16 * z ** 3 + 3 * z) / 96, (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / 384,
         (79 * z ** 9 + 776 * z ** 7 + 1482 * z ** 5 - 1920 * z ** 3 - 945 * z) / 92160,
         (27 * z ** 11 + 339 * z ** 9 + 930 * z ** 7 - 1782 * z ** 5 - 765 * z ** 3 + 17955 * z) / 368640)

    def series() -> exp.Expr:
        def part(i: int, c: float) -> exp.Expr:
            return t.div(num(c), t.func("power", t.cast(df(), "DOUBLE"), t.lit(i)))

        out: exp.Expr = num(z)
        for i, c in enumerate(g, 1):
            out = t.plus(out, part(i, c))
        return out

    table = [(t.compare(df(), "=", t.lit(n)), num(t_quantile(p, n))) for n in range(1, T_TABLE + 1)]
    return t.paren(t.case(table, series()))


@cache
def t_quantile(p: float, df: int) -> float:
    """The quantile p (> 0.5) of Student's t with df degrees of freedom: its distribution function inverted by bisection."""
    lo, hi = 0.0, 1e4
    for _ in range(200):
        mid = (lo + hi) / 2
        if 1 - 0.5 * _beta_inc(df / 2, 0.5, df / (df + mid * mid)) < p:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


def _beta_inc(a: float, b: float, x: float) -> float:
    """The regularized incomplete beta function I_x(a, b), by its continued fraction (Lentz)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    if x > (a + 1) / (a + b + 2):
        return 1 - _beta_inc(b, a, 1 - x)
    front = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)) / a
    tiny, c, d = 1e-300, 1.0, 1.0 - (a + b) * x / (a + 1)
    d = 1 / (d if abs(d) > tiny else tiny)
    out = d
    for m in range(1, 500):
        for num in (m * (b - m) * x / ((a + 2 * m - 1) * (a + 2 * m)), -(a + m) * (a + b + m) * x / ((a + 2 * m) * (a + 2 * m + 1))):
            d = 1 + num * d
            d = 1 / (d if abs(d) > tiny else tiny)
            c = 1 + num / c
            c = c if abs(c) > tiny else tiny
            out *= d * c
        if abs(d * c - 1) < 1e-16:
            break
    return front * out
