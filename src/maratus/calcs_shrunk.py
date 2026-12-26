"""shrunk(x, n): a rate x / n of a row pulled towards the rate of the rows beside it, by the beta-binomial empirical Bayes
model in closed form (docs/design/noise.md, step 4).

Over the rows of a partition with n > 0 (the groups g; x empty there counts as 0): X = sum x_g, N = sum n_g,
m = X / N, S = sum n_g (x_g / n_g - m)^2 = sum x_g^2 / n_g - X^2 / N, G the number of groups. Under the model each
group's rate p_g is drawn from Beta(a, b) with mean m and intraclass correlation rho = 1 / (a + b + 1), and x_g from
Binomial(n_g, p_g); then E[S] = m (1 - m) ((G - 1) + rho (N - sum n_g^2 / N - (G - 1))), so the method of moments
gives rho = (S / (m (1 - m)) - (G - 1)) / (N - sum n_g^2 / N - (G - 1)), kept within [0, 1]. The posterior mean is
(x_g + a) / (n_g + a + b) = (rho x_g + (1 - rho) m) / (rho n_g + 1 - rho): all of m at rho = 0 (the rates differ no
more than their binomial noise), the raw rate at rho = 1. Empty where it cannot be fitted: fewer than two groups, a
denominator not above 0 (every group of one trial), m outside [0, 1] (x is not a count of the n); where every group
has the same rate m of 0 or 1, the raw rate.

With `intervals`, each row's credible interval: credible.py. Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from sqlglot import exp

from . import sqltree as t
from .sqltree import Piece


@dataclass(frozen=True, slots=True)
class Shrunk:
    """A shrunk(x, n) of a formula: its window sums' number (__sh<k>x ...), x and n over the answer's rows,
    and the expression it became (a measure whose formula is exactly that gets the credible interval)."""
    k: int
    x: exp.Expr
    n: exp.Expr
    value: exp.Expr


@dataclass(frozen=True, slots=True)
class _Prior:
    """The tree builders of a row's fit (each call a new node): x and n as doubles, whether it has one (`fitted`), the
    prior mean m and rho."""
    xv: Callable[[], exp.Expr]
    nv: Callable[[], exp.Expr]
    fitted: Callable[[], exp.Expr]
    m: Callable[[], exp.Expr]
    rho: Callable[[], exp.Expr]


def _prior(k: int, x: Piece, n: Piece) -> _Prior:
    def xv() -> exp.Expr:
        return t.cast(t.func("coalesce", t.fresh(x), t.lit(0)), "DOUBLE")

    def nv() -> exp.Expr:
        return t.cast(t.fresh(n), "DOUBLE")

    def big(c: str) -> exp.Column:
        return t.col(f"__sh{k}{c}", quoted=False)

    def safe_n() -> exp.Expr:
        return t.func("nullif", big("n"), t.lit(0))

    def ok() -> exp.Expr:
        return t.compare(t.paren(t.fresh(n)), ">", t.lit(0))

    def m() -> exp.Expr:
        return t.paren(t.div(big("x"), safe_n()))

    def den() -> exp.Expr:
        return t.paren(t.minus(t.minus(big("n"), t.div(big("q"), safe_n())), t.paren(t.minus(big("g"), t.lit(1)))))

    def fitted() -> exp.Expr:
        return t.and_(ok(), t.compare(big("g"), ">=", t.lit(2)), t.compare(den(), ">", t.lit(0)), t.compare(m(), ">=", t.lit(0)),
                      t.compare(m(), "<=", t.lit(1)))

    def r() -> exp.Expr:
        def ratio() -> exp.Expr:
            s_m = t.paren(t.minus(big("s"), t.div(t.times(big("x"), big("x")), safe_n())))
            spread = t.func("nullif", t.times(m(), t.paren(t.minus(t.lit(1), m()))), t.lit(0))
            return t.paren(t.minus(t.div(s_m, spread), t.paren(t.minus(big("g"), t.lit(1)))))

        return t.paren(t.div(ratio(), t.func("nullif", den(), t.lit(0))))

    def rho() -> exp.Expr:
        return t.paren(t.case([(t.compare(r(), "<", t.lit(0)), t.lit(0)), (t.compare(r(), ">", t.lit(1)), t.lit(1))], r()))

    return _Prior(xv, nv, fitted, m, rho)


def shrunk_sql_t(x: Piece, n: Piece, partition: Sequence[Piece], hidden: list[exp.Expr]) -> exp.Expr:
    """The SQL of shrunk(x, n) over the rows of `partition` (the keys of the OVER clause), as a tree: the window sums go
    into `hidden` (columns of a step before, as payback's), the value reads them."""
    k = len(hidden)
    pr = _prior(k, x, n)

    def ok() -> exp.Expr:
        return t.compare(t.paren(t.fresh(n)), ">", t.lit(0))

    sums: dict[str, Callable[[], exp.Expr]] = {
        "x": pr.xv, "n": pr.nv, "q": lambda: t.times(pr.nv(), pr.nv()), "s": lambda: t.div(t.times(pr.xv(), pr.xv()), pr.nv())}
    hidden += [t.alias(t.window(t.agg("sum", t.case([(ok(), v())])), partition), f"__sh{k}{c}", quoted=False) for c, v in sums.items()]
    hidden.append(t.alias(t.window(t.agg("count", t.case([(ok(), t.lit(1))])), partition), f"__sh{k}g", quoted=False))

    def rho_less() -> exp.Expr:
        return t.paren(t.minus(t.lit(1), pr.rho()))

    def flat() -> exp.Expr:
        return t.compare(t.times(pr.m(), t.paren(t.minus(t.lit(1), pr.m()))), "=", t.lit(0))

    def pooled() -> exp.Expr:
        return t.div(t.paren(t.plus(t.times(pr.rho(), pr.xv()), t.times(rho_less(), pr.m()))),
                     t.paren(t.minus(t.plus(t.times(pr.rho(), pr.nv()), t.lit(1)), pr.rho())))

    return t.case([(pr.fitted(), t.case([(flat(), t.div(pr.xv(), pr.nv()))], pooled()))])


