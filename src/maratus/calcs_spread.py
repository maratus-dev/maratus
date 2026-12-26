"""The variance of the multiplicative seasons' forecasts (docs/design/forecasts.md, "Intervals of the multiplicative
seasons"): the state space model behind Holt-Winters' multiplicative method with relative errors, ETS(M,A,M) (Hyndman,
Koehler, Ord and Snyder), y = (level + trend) * season * (1 + e). The error's variance q is the mean squared relative one-step
error; the variance h periods ahead has no closed form in h beyond the first season, but its moments follow a recursion of
five numbers, run here from the last state of the smoothing: a step per period ahead, for each place in the season.

With X = level + trend and T = trend after some of the periods ahead, both times what the season of the target's place has
gained since the last state: A = E[X^2], B = E[X T], C = E[T^2], U = E[X], Z = E[T]. A period multiplies X by 1 + c e and
adds T, c = alpha + b; it adds b e X to T, b = alpha * beta; the season of its own place gains 1 + gamma e (the periods of
the target's place in seasons before it: `tilted`). The value h ahead is the target's season times X (1 + e), so its variance
is that season squared times (1 + q) A - U^2."""
from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from sqlglot import exp

from . import sqltree as t
from .sqltree import Piece

if TYPE_CHECKING:
    from .calcs_smooth import Run
    from .dialect import DuckDB

STATE = ("aa", "bb", "cc", "uu", "zz")       # A, B, C, U, Z
Number = Callable[[], exp.Expr]


def _col(name: str, table: str | None = None) -> exp.Column:
    return t.col(name, table, quoted=False)


def _as(x: Piece, name: str) -> exp.Alias:
    return t.alias(x, name, quoted=False)


def _product(*xs: exp.Expr) -> exp.Expr:
    out = xs[0]
    for x in xs[1:]:
        out = t.times(out, x)
    return out


def _next(s: Callable[[int], exp.Expr], tilted: Number, q: Number, alpha: Number, beta: Number, gamma: Number) -> list[exp.Expr]:
    """The five moments a period later. E[e] = E[e^3] = 0, E[e^2] = q, E[e^4] = 3 q^2 (normal errors): the season's gain
    squared, (1 + gamma e)^2, weighs 1, e and e^2 by w0, w1 and w2."""
    def moment(i: int) -> Number:
        return lambda: s(i)

    a, b, c, u, z = moment(0), moment(1), moment(2), moment(3), moment(4)

    def g() -> exp.Expr:         # gamma where the season of the target's place moves, else 0
        return t.case([(tilted(), gamma())], t.lit(0))

    def drift() -> exp.Expr:
        return t.paren(t.times(alpha(), beta()))

    def pull() -> exp.Expr:
        return t.paren(t.plus(alpha(), t.times(alpha(), beta())))

    def w0() -> exp.Expr:
        return t.paren(t.plus(t.lit(1), _product(g(), g(), q())))

    def w1() -> exp.Expr:
        return t.paren(_product(t.lit(2), g(), q()))

    def w2() -> exp.Expr:
        return t.paren(t.plus(q(), _product(t.lit(3), g(), g(), q(), q())))

    def total(*xs: exp.Expr) -> exp.Expr:
        out = xs[0]
        for x in xs[1:]:
            out = t.plus(out, x)
        return out

    return [
        total(t.times(w0(), t.paren(total(a(), t.times(t.lit(2), b()), c()))), _product(t.lit(2), w1(), pull(), t.paren(t.plus(a(), b()))),
              _product(w2(), pull(), pull(), a())),
        total(t.times(w0(), t.paren(t.plus(b(), c()))),
              t.times(w1(), t.paren(t.plus(t.times(drift(), t.paren(t.plus(a(), b()))), t.times(pull(), b())))), _product(w2(), pull(), drift(), a())),
        total(t.times(w0(), c()), _product(t.lit(2), w1(), drift(), b()), _product(w2(), drift(), drift(), a())),
        total(u(), z(), _product(g(), q(), pull(), u())),
        total(z(), _product(g(), q(), drift(), u())),
    ]


def spread_ctes_t(r: Run, last: str, d: DuckDB) -> tuple[list[exp.CTE], str]:
    """The CTEs that give the variance of the forecasts of a run of winters_mul (`last`: the CTE of its last states), over
    the square of the season of each one's place, for h = 1 .. r.ahead, and the name of the last: the other keys, `h`, `v`
    (empty where a one-step forecast was not above 0: a relative error of it has no meaning)."""
    p = f"fc{r.n}"
    keys = list(r.others)

    def numbers(n: int, name: str, table: str) -> exp.Subquery:
        return t.subquery(t.union_all([t.select([_as(t.lit(i), name)]) for i in range(1, n + 1)]), table)

    def x() -> exp.Expr:
        return t.paren(t.plus(_col("c0"), _col("c1")))

    def length() -> exp.Expr:
        return _col("m") if r.found is not None else t.lit(r.season)

    def phase(h: Piece) -> exp.Expr:
        return t.mod(t.paren(t.minus(h, t.lit(1))), length())

    q = t.div(_col(f"c{r.relative}"), t.func("nullif", _col(f"c{r.size - 1}"), t.lit(0)))
    first = [_product(x(), x()), t.times(x(), _col("c1")), t.times(_col("c1"), _col("c1")), x(), _col("c1")]
    lengths = [_col("m")] if r.found is not None else []
    gamma = _col("g") if r.found is None else t.case([(t.compare(_col("m"), "=", t.lit(1)), t.cast(t.lit(0), "DOUBLE"))], _col("g"))     # no season found: none moves
    # one row for each place in the season a period forecast can have
    start = t.cte(f"{p}a", t.select(
        [*(_col(k) for k in keys), _col("p"), *lengths, _as(q, "q"), _col("a"), _col("b"), _as(gamma, "g"), *(_as(v, s) for v, s in zip(first, STATE))],
        t.table(last), joins=[t.join(numbers(min(r.season, r.ahead), "p", "pp"), how="CROSS")]))

    def variance(s: Callable[[int], exp.Expr]) -> exp.Expr:
        spread = t.minus(_product(t.paren(t.plus(t.lit(1), _col("q"))), s(0)), t.times(s(3), s(3)))
        # never below 0 (the last bits of a series without errors); not greatest(), which reads an empty value as the 0 on DuckDB and PostgreSQL
        return t.case([(t.compare(spread, ">", t.lit(0)), t.fresh(spread)), (t.compare(t.fresh(spread), "<=", t.lit(0)), t.lit(0.0))])

    if d.folds:       # each period ahead folds the ones before it
        steps = _next(lambda i: d.item_t(_col("__st"), i), lambda: t.compare(t.mod(t.paren(t.minus(_col("__y"), t.lit(1))), length()), "=", t.minus(_col("p"), t.lit(1))),
                      lambda: _col("q"), lambda: _col("a"), lambda: _col("b"), lambda: _col("g"))
        taken = [t.case([(t.compare(_col("__y"), "<", _col("h")), v)], d.item_t(_col("__st"), i)) for i, v in enumerate(steps)]
        every = t.subquery(t.select([_as(d.array_of_t(_col("i"), _col("i"), 0), "hs")], numbers(r.ahead, "i", "ii")), "hh")
        folded = d.fold_t(_col("hs"), [_col(s) for s in STATE], "__st", "__y", taken)
        inner = t.select([*(_col(k) for k in keys), _col("h"), _col("q"), _as(folded, "st")], t.table(f"{p}a"),
                         joins=[t.join(numbers(r.ahead, "h", "nn"), how="CROSS"), t.join(every, how="CROSS")],
                         where=t.compare(phase(_col("h")), "=", t.minus(_col("p"), t.lit(1))))
        done = t.select([*(_col(k) for k in keys), _col("h"), _as(variance(lambda i: d.item_t(_col("st"), i)), "v")], t.subquery(inner, "q"))
        return [start, t.cte(f"{p}v", done)], f"{p}v"
    carried = [*keys, "p", *(["m"] if r.found is not None else []), "q", "a", "b", "g"]
    steps = _next(lambda i: _col(STATE[i]), lambda: t.compare(phase(_col("h")), "=", t.minus(_col("p"), t.lit(1))),
                  lambda: _col("q"), lambda: _col("a"), lambda: _col("b"), lambda: _col("g"))
    opening = t.select([*(_col(c) for c in carried), _as(t.cast(t.lit(1), "INTEGER"), "h"), *(_as(t.cast(_col(s), "DOUBLE"), s) for s in STATE)], t.table(f"{p}a"))
    further = t.select([*(_col(c) for c in carried), t.cast(t.plus(_col("h"), t.lit(1)), "INTEGER"), *(t.cast(v, "DOUBLE") for v in steps)],
                       t.table(f"{p}h"), where=t.compare(_col("h"), "<", t.lit(r.ahead)))
    run = t.named_cte(f"{p}h", [*carried, "h", *STATE], t.union_all([opening, further]))
    done = t.select([*(_col(k) for k in keys), _col("h"), _as(variance(lambda i: _col(STATE[i])), "v")], t.table(f"{p}h"),
                    where=t.compare(phase(_col("h")), "=", t.minus(_col("p"), t.lit(1))))
    return [start, run, t.cte(f"{p}v", done)], f"{p}v"
