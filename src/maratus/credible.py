"""The credible interval of shrunk(x, n) (`intervals`; docs/design/noise.md, steps 9, 14 and 22): the posterior of each row's
rate, the prior's own error in it, and the formulas around it that carry it.

Given rho (calcs_shrunk.py has the model) the rate's posterior is Beta(x_g + a, n_g - x_g + b), a = m (1 - rho) / rho and
b = (1 - m) (1 - rho) / rho, with the pooled rate's error to first order; its mean and variance are averaged over the
posterior of rho (_moments) and matched by a Beta of the same mean and variance, whose quantiles at the level's two tails
come from the distribution function integrated on a grid (SQL has no Beta quantile function). The grid is in the logit
y = ln(p / (1 - p)), where the density p^A (1 - p)^B is log-concave with its mode at y0 = ln(A / B) and a spread near
s = sqrt(1 / A + 1 / B); GRID points y = y0 + s sinh(t), t even from -asinh(L / s) to asinh(H / s), L = max(10 s, 28 / A)
and H = max(10 s, 28 / B) (the tails beyond hold less than e^-28 of the mass): fine near the mode, far into the long tail
of a small A or B. The trapezoid rule's cumulative sums, normalised, and the quantile interpolated linearly in y between
the two points around it; the error, against SciPy's beta.ppf, is in noise.md.

A formula of one shrunk and numbers carries the interval through (Through); a sum or a difference of two has one from the
two rates' own (Pair). Everything here is written as trees (sqltree.py)."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from fractions import Fraction

from sqlglot import exp

from . import sqltree as t
from .builder.sql import count_to_t
from .calcs_shrunk import Shrunk, _Prior, _prior
from .dialect import DuckDB
from .sqltree import Piece

GRID = 1000         # points of a row's posterior on the grid of its credible interval
RHOS = 60           # points of the posterior of rho


def _p(y: Piece) -> exp.Expr:
    """The rate of a logit, without an overflow or an underflow (PostgreSQL errors on both)."""
    return t.paren(t.case([
        (t.compare(t.fresh(y), ">", t.lit(700)), t.lit(1)),
        (t.compare(t.fresh(y), "<", t.lit(-700)), t.lit(0)),
        (t.compare(t.fresh(y), ">=", t.lit(0)), t.div(t.lit(1), t.paren(t.plus(t.lit(1), t.exp_(t.neg(t.paren(t.fresh(y)))))))),
    ], t.div(t.exp_(t.fresh(y)), t.paren(t.plus(t.lit(1), t.exp_(t.fresh(y)))))))


def _softplus(z: Callable[[], exp.Expr]) -> exp.Expr:
    """ln(1 + e^z) as a tree, without an overflow or an underflow (beyond 700 the logarithm's term is below 1e-304: 0);
    `z` builds the tree the text's `{z}` reads."""
    return t.paren(t.plus(
        t.case([(t.compare(z(), ">", t.lit(0)), z())], t.lit(0)),
        t.case([(t.compare(t.func("abs", z()), ">", t.lit(700)), t.lit(0))], t.func("ln", t.plus(t.lit(1), t.exp_(t.neg(t.func("abs", z()))))))))


def _asinh_quotient(num: Callable[[], exp.Expr], den: Callable[[], exp.Expr]) -> exp.Expr:
    """ln(z + sqrt(z * z + 1)) with z the text `num / den`, so that z * z reads ((num / den) * num) / den."""
    def z() -> exp.Expr:
        return t.div(num(), den())

    def zz() -> exp.Expr:
        return t.div(t.times(z(), num()), den())

    return t.func("ln", t.plus(z(), t.func("sqrt", t.plus(zz(), t.lit(1)))))


def _moments(n: str, s: Shrunk, pr: _Prior, final: str, keys: Sequence[str]) -> list[exp.CTE]:
    """The CTE `<n>r`: per fitted row, the shrunk rate __p, the mean __mu and the variance __v of its rate's posterior, the prior's own error in
    them: averaged over the posterior of rho, on RHOS points (noise.md, step 22)."""
    def c(name: str, table: str = "a") -> exp.Column:
        return t.col(name, table, quoted=False)

    def as_(x: Piece, name: str) -> exp.Alias:
        return t.alias(x, name, quoted=False)

    def big(what: str) -> exp.Column:
        return t.col(f"__sh{s.k}{what}", quoted=False)

    def one_less(x: exp.Expr) -> exp.Expr:
        return t.paren(t.minus(t.lit(1), x))

    def step(source: exp.Expr, carry: Sequence[str], *new: tuple[exp.Expr, str], joins: Sequence[exp.Join] = (), where: Piece | None = None) -> exp.Select:
        return t.select([*(as_(c(k), k) for k in [*keys, *carry]), *(as_(x, name) for x, name in new)], t.subquery(source, "a"), joins=joins, where=where)

    def spread() -> exp.Expr:                     # T = S / (m (1 - m)): G - 1 and more where the rates differ beyond their binomial noise
        left = t.paren(t.minus(big("s"), t.div(t.times(big("x"), big("x")), big("n"))))
        flat = t.compare(t.times(pr.m(), one_less(pr.m())), "<=", t.lit(0))
        return t.case([(flat, t.lit(0.0)), (t.compare(left, "<=", t.lit(0)), t.lit(0.0))], t.div(t.fresh(left), t.paren(t.times(pr.m(), one_less(pr.m())))))
    groups = t.cast(big("g"), "DOUBLE")
    n0 = t.div(t.paren(t.minus(big("n"), t.div(big("q"), big("n")))), t.paren(t.minus(t.fresh(groups), t.lit(1))))
    sums = t.select([*(as_(t.col(k, final, quoted=False), k) for k in keys), as_(pr.xv(), "__x"), as_(pr.nv(), "__n"), as_(pr.m(), "__m"), as_(s.value, "__p"), as_(big("n"), "__nn"),
                     as_(big("q"), "__q"), as_(t.minus(groups, t.lit(2)), "__g2"), as_(n0, "__n0"), as_(spread(), "__t"),
                     as_(t.case([(t.compare(big("g"), ">=", t.lit(3)), t.minus(t.fresh(groups), t.lit(2)))], t.lit(0.5)), "__nu")], t.table(final), where=pr.fitted())
    kept = ["__p", "__x", "__n", "__m", "__nn", "__q", "__g2", "__n0", "__t"]
    ratio = t.div(c("__t"), c("__nu"))            # c at the mode of the posterior of ln c
    mode = t.case([(t.compare(ratio, "<=", t.lit(1)), t.lit(0.0)), (t.compare(t.fresh(ratio), ">=", c("__n0")), t.ln(c("__n0")))], t.ln(t.fresh(ratio)))
    at = step(sums, [*kept, "__nu"], (mode, "__u0"), (t.times(t.lit(8), t.sqrt(t.div(t.lit(2), c("__nu")))), "__far"), (t.ln(c("__n0")), "__top"))
    below, above = t.minus(c("__u0"), c("__far")), t.plus(t.plus(c("__u0"), c("__far")), t.div(t.lit(40), c("__nu")))
    ends = step(at, [*kept, "__u0"], (t.case([(t.compare(below, ">", t.lit(0)), t.fresh(below))], t.lit(0.0)), "__from"),
                (t.case([(t.compare(above, "<", c("__top")), t.fresh(above))], c("__top")), "__to"))
    part = t.div(t.paren(t.plus(t.cast(c("n", "i"), "DOUBLE"), t.lit(0.5))), t.lit(float(RHOS)))
    points = step(ends, [*kept, "__u0"], (t.plus(c("__from"), t.times(t.paren(t.minus(c("__to"), c("__from"))), part)), "__u"),
                  joins=[t.join(t.subquery(count_to_t(len(str(RHOS - 1))), "i"), how="CROSS")], where=t.compare(c("n", "i"), "<", t.lit(RHOS)))

    def log_density(u: str) -> exp.Expr:
        return t.paren(t.minus(t.times(t.div(t.neg(c("__g2")), t.lit(2.0)), c(u)), t.times(t.div(c("__t"), t.lit(2.0)), t.exp_(t.neg(c(u))))))
    relative = t.paren(t.minus(log_density("__u"), log_density("__u0")))
    weighed = step(points, kept, (t.div(t.paren(t.minus(t.exp_(c("__u")), t.lit(1))), t.paren(t.minus(c("__n0"), t.lit(1)))), "__rho"),
                   (t.case([(t.compare(relative, "<", t.lit(-700)), t.lit(0.0))], t.exp_(t.fresh(relative))), "__w"))
    given = step(weighed, [*kept, "__rho", "__w"], (t.minus(t.plus(t.times(c("__rho"), c("__n")), t.lit(1)), c("__rho")), "__d"))
    pooled = t.div(t.paren(t.plus(t.times(c("__rho"), c("__x")), t.times(one_less(c("__rho")), c("__m")))), c("__d"))
    flat = t.compare(t.times(c("__m"), one_less(c("__m"))), "<=", t.lit(0))      # no success in any group (or nothing else): Jeffreys' Beta(X + 1/2, N - X + 1/2)
    jeffreys = t.div(t.paren(t.plus(t.times(c("__m"), c("__nn")), t.lit(0.5))), t.paren(t.plus(c("__nn"), t.lit(1))))
    means = step(given, [*kept, "__rho", "__w", "__d"], (t.case([(flat, jeffreys)], pooled), "__mu"))
    drawn = t.div(t.times(t.times(c("__mu"), one_less(c("__mu"))), c("__rho")), t.paren(t.plus(t.times(c("__rho"), c("__n")), t.lit(1))))
    pull = t.paren(t.div(one_less(c("__rho")), c("__d")))
    of_m = t.div(t.times(t.times(c("__m"), one_less(c("__m"))), t.paren(t.plus(t.times(c("__nn"), one_less(c("__rho"))), t.times(c("__rho"), c("__q"))))),
                 t.paren(t.times(c("__nn"), c("__nn"))))
    of_none = t.div(t.times(c("__mu"), one_less(c("__mu"))), t.paren(t.plus(c("__nn"), t.lit(2))))
    spreads = step(means, ["__p", "__mu", "__w"], (t.case([(t.fresh(flat), of_none)], t.plus(drawn, t.times(t.times(pull, t.fresh(pull)), of_m))), "__v"))

    def total(x: exp.Expr) -> exp.Expr:
        return t.div(t.agg("sum", t.times(c("__w"), x)), t.agg("sum", c("__w")))
    square = t.times(total(c("__mu")), total(c("__mu")))
    return [t.cte(f"{n}r", t.select([*(as_(c(k), k) for k in keys), as_(t.agg("max", c("__p")), "__p"), as_(total(c("__mu")), "__mu"),
                                     as_(t.minus(total(t.paren(t.plus(c("__v"), t.times(c("__mu"), c("__mu"))))), square), "__v")],
                                    t.subquery(spreads, "a"), group_by=[c(k) for k in keys]))]


def credible_t(s: Shrunk, final: str, keys: Sequence[str], level: float, d: DuckDB, name: str) -> tuple[list[exp.CTE], exp.Join, Ends]:
    """(The CTEs, the join to the answer's rows, the columns joined) of the credible interval of a shrunk(x, n) at `level`,
    over the rows of `final` with the keys `keys`; `name` the CTEs' prefix. The interval is the Beta of the posterior's mean and of its variance with the prior's own error (_moments),
    its quantiles from the grid; a point where that variance is 0, all of [0, 1] where no Beta has it (a variance of
    mu (1 - mu) or more)."""
    n = name
    pr = _prior(s.k, s.x, s.n)

    def r(c: str) -> exp.Column:
        return t.col(c, "r", quoted=False)

    def g(c: str) -> exp.Column:
        return t.col(c, "g", quoted=False)

    def p(c: str) -> exp.Column:
        return t.col(c, "p", quoted=False)

    def q(c: str) -> exp.Column:
        return t.col(c, f"{n}q", quoted=False)

    def whole() -> exp.Expr:
        return t.minus(t.div(t.times(r("__mu"), t.paren(t.minus(t.lit(1), r("__mu")))), t.func("nullif", r("__v"), t.lit(0))), t.lit(1))

    def way() -> exp.Expr:
        return t.case([
            (t.or_(t.compare(r("__v"), "<=", t.lit(0)), t.compare(t.times(r("__mu"), t.paren(t.minus(t.lit(1), r("__mu")))), "<=", t.lit(0))), t.lit(1)),
            (t.compare(whole(), "<=", t.lit(0)), t.lit(2)),
        ], t.lit(0))

    def shape() -> exp.CTE:
        """__w: 0 the grid of Beta(mu t, (1 - mu) t), t = mu (1 - mu) / V - 1; 1 a point; 2 all of [0, 1]."""
        def conditional(expr: Callable[[], exp.Expr]) -> exp.Expr:
            return t.case([(t.compare(way(), "=", t.lit(0)), expr())])

        cols = [*(t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in keys),
                t.alias(way(), "__w", quoted=False),
                t.alias(r("__p"), "__p", quoted=False),
                t.alias(conditional(lambda: t.times(r("__mu"), t.paren(whole()))), "__a", quoted=False),
                t.alias(conditional(lambda: t.times(t.paren(t.minus(t.lit(1), r("__mu"))), t.paren(whole()))), "__b", quoted=False)]
        return t.cte(f"{n}u", t.select(cols, t.table(f"{n}r", "r")))

    def spread() -> exp.Expr:
        return t.func("sqrt", t.plus(t.div(t.lit(1), r("__a")), t.div(t.lit(1), r("__b"))))

    def edge(c: str) -> exp.Expr:
        """L = max(10 s, 28 / A), H = max(10 s, 28 / B) written as a CASE: (CASE WHEN 10 * s > 28 / r.__c THEN 10 * s ELSE 28 / r.__c END)."""
        def wide() -> exp.Expr:
            return t.times(t.lit(10), spread())

        def near() -> exp.Expr:
            return t.div(t.lit(28), r(f"__{c}"))

        return t.paren(t.case([(t.compare(wide(), ">", near()), wide())], near()))

    def first() -> exp.CTE:
        cols = [*(t.alias(t.col(k, "r", quoted=False), k, quoted=False) for k in keys),
                t.alias(t.col("__w", "r", quoted=False), "__w", quoted=False),
                t.alias(t.col("__p", "r", quoted=False), "__p", quoted=False),
                t.alias(t.col("__a", "r", quoted=False), "__a", quoted=False),
                t.alias(t.col("__b", "r", quoted=False), "__b", quoted=False),
                t.alias(t.func("ln", t.div(r("__a"), r("__b"))), "__y0", quoted=False),
                t.alias(spread(), "__s", quoted=False),
                t.alias(_asinh_quotient(lambda: edge("a"), spread), "__tl", quoted=False),
                t.alias(_asinh_quotient(lambda: edge("b"), spread), "__th", quoted=False)]
        return t.cte(f"{n}t", t.select(cols, t.table(f"{n}u", "r")))

    def y_ratio() -> exp.Expr:
        scaled = t.div(t.times(t.paren(t.plus(g("__tl"), g("__th"))), t.cast(t.col("n", "x", quoted=False), "DOUBLE")), t.lit(GRID - 1))
        return t.paren(t.plus(t.neg(g("__tl")), scaled))

    def y() -> exp.Expr:
        waves = t.paren(t.minus(t.exp_(y_ratio()), t.exp_(t.neg(y_ratio()))))
        return t.paren(t.plus(g("__y0"), t.div(t.times(g("__s"), waves), t.lit(2))))

    def ld(v: Callable[[], exp.Expr], z: Callable[[], exp.Expr]) -> exp.Expr:
        """(-g.__a * softplus(z) - g.__b * softplus(v)): `z` reads the text -({v}) as a tree (negated v in parentheses)."""
        return t.paren(t.minus(t.times(t.neg(g("__a")), _softplus(z)), t.times(g("__b"), _softplus(v))))

    def diff() -> exp.Expr:
        return t.paren(t.minus(ld(y, lambda: t.neg(t.paren(y()))), ld(lambda: g("__y0"), lambda: t.neg(t.paren(g("__y0"))))))

    def dens() -> exp.Expr:
        weight = t.case([(t.compare(diff(), "<", t.lit(-700)), t.lit(0))], t.exp_(diff()))
        waves = t.paren(t.plus(t.exp_(y_ratio()), t.exp_(t.neg(y_ratio()))))
        return t.paren(t.div(t.times(weight, waves), t.lit(2)))

    def grid() -> exp.CTE:
        cols = [*(t.alias(t.col(k, "g", quoted=False), k, quoted=False) for k in keys),
                t.alias(t.col("__w", "g", quoted=False), "__w", quoted=False),
                t.alias(t.col("__p", "g", quoted=False), "__p", quoted=False),
                t.alias(t.col("n", "x", quoted=False), "__i", quoted=False),
                t.alias(y(), "__y", quoted=False),
                t.alias(dens(), "__d", quoted=False)]
        source = t.subquery(count_to_t(len(str(GRID - 1))), "x")
        where = t.and_(t.compare(t.col("n", "x", quoted=False), "<", t.lit(GRID)),
                       t.paren(t.or_(t.compare(g("__w"), "=", t.lit(0)), t.compare(t.col("n", "x", quoted=False), "=", t.lit(0)))))
        return t.cte(f"{n}g", t.select(cols, t.table(f"{n}t", "g"), joins=[t.join(source, how="CROSS")], where=where))

    def cum() -> exp.CTE:
        part = [t.col(k, "g", quoted=False) for k in keys]
        order = [t.ordered(g("__i"))]

        def running() -> exp.Window:
            return t.framed(t.agg("sum", g("__d")), part, order, ("UNBOUNDED", "PRECEDING", None, None))

        cols = [*(t.alias(t.col(k, "g", quoted=False), k, quoted=False) for k in keys),
                t.alias(t.col("__w", "g", quoted=False), "__w", quoted=False),
                t.alias(t.col("__p", "g", quoted=False), "__p", quoted=False),
                t.alias(t.col("__i", "g", quoted=False), "__i", quoted=False),
                t.alias(t.col("__y", "g", quoted=False), "__y", quoted=False),
                t.alias(t.div(t.paren(t.minus(running(), t.div(g("__d"), t.lit(2)))), t.window(t.agg("sum", g("__d")), part)), "__c", quoted=False)]
        return t.cte(f"{n}c", t.select(cols, t.table(f"{n}g", "g")))

    def pair() -> exp.CTE:
        part = [t.col(k, "c", quoted=False) for k in keys]
        order = [t.ordered(t.col("__i", "c", quoted=False))]

        def lag(c: str) -> exp.Window:
            return t.window(t.func("lag", t.col(c, "c", quoted=False)), part, order)

        cols = [*(t.alias(t.col(k, "c", quoted=False), k, quoted=False) for k in keys),
                t.alias(t.col("__w", "c", quoted=False), "__w", quoted=False),
                t.alias(t.col("__p", "c", quoted=False), "__p", quoted=False),
                t.alias(t.col("__y", "c", quoted=False), "__y", quoted=False),
                t.alias(t.col("__c", "c", quoted=False), "__c", quoted=False),
                t.alias(lag("__y"), "__yp", quoted=False),
                t.alias(lag("__c"), "__cp", quoted=False),
                t.alias(t.col("__i", "c", quoted=False), "__i", quoted=False)]
        return t.cte(f"{n}p", t.select(cols, t.table(f"{n}c", "c")))

    def at(q_: float) -> exp.Expr:
        """The first point where the cumulative crosses the quantile q_, interpolated in y (the first point has no point
        before it: ClickHouse's lag gives the type's default there, not NULL)."""
        def condition() -> exp.Expr:
            return t.and_(t.compare(p("__i"), ">", t.lit(0)), t.compare(p("__cp"), "<", t.lit(q_)), t.compare(p("__c"), ">=", t.lit(q_)))

        def interpolated() -> exp.Expr:
            weight = t.paren(t.minus(t.lit(q_), p("__cp")))
            rise = t.paren(t.minus(p("__y"), p("__yp")))
            run = t.paren(t.minus(p("__c"), p("__cp")))
            return t.plus(p("__yp"), t.div(t.times(weight, rise), run))

        return t.agg("max", t.case([(condition(), interpolated())]))

    tail = round((1 - level) / 2, 12)

    def quant() -> exp.CTE:
        """The rate __p and its ends __lo, __hi per row: each the quantile's rate, or the shown rate where that is beyond it (the
        rate itself at a point, where the variance is 0; [0, 1] where no Beta has it)."""
        def z(c: str) -> exp.Column:
            return t.col(c, "z", quoted=False)
        points = t.select([*(t.alias(p(k), f"s{k}", quoted=False) for k in keys),
                           t.alias(t.agg("max", p("__w")), "__w", quoted=False),
                           t.alias(t.agg("max", p("__p")), "__p", quoted=False),
                           t.alias(at(tail), "__yl", quoted=False),
                           t.alias(at(round(1 - tail, 12)), "__yh", quoted=False)], t.table(f"{n}p", "p"), group_by=[p(k) for k in keys])
        bounds = t.select([*(t.alias(z(f"s{k}"), f"s{k}", quoted=False) for k in keys), t.alias(z("__p"), "__p", quoted=False), *(
            t.alias(t.case([(t.compare(z("__w"), "=", t.lit(1)), z("__p")), (t.compare(z("__w"), "=", t.lit(2)), t.lit(whole))], _p(z(y_))), name_, quoted=False)
            for y_, name_, whole in (("__yl", "__lo", 0), ("__yh", "__hi", 1)))], t.subquery(points, "z"))
        beyond = [(t.compare(z("__lo"), ">", z("__p")), "__lo"), (t.compare(z("__hi"), "<", z("__p")), "__hi")]
        return t.cte(f"{n}q", t.select([*(t.alias(z(f"s{k}"), f"s{k}", quoted=False) for k in keys), t.alias(z("__p"), "__p", quoted=False),
                                        *(t.alias(t.case([(out, z("__p"))], z(c)), c, quoted=False) for out, c in beyond)], t.subquery(bounds, "z")))

    def joined() -> exp.Join:
        if not keys:
            return t.join(t.table(f"{n}q"), how="CROSS")
        return t.join(t.table(f"{n}q"), t.and_(*(d.same_t(t.col(k, final, quoted=False), q(f"s{k}")) for k in keys)), "LEFT")

    ctes = [*_moments(n, s, pr, final, keys), shape(), first(), grid(), cum(), pair(), quant()]
    return ctes, joined(), Ends(q("__p"), q("__lo"), q("__hi"), pr.fitted())


@dataclass(frozen=True, slots=True)
class Ends:
    """The columns of a shrunk rate and of its credible interval, joined to the answer's rows, and whether a row has them
    (`fitted`: elsewhere they are empty, or 0 where the database's outer join gives a type's default, as ClickHouse's)."""
    rate: exp.Expr
    low: exp.Expr
    high: exp.Expr
    fitted: exp.Expr

    def bounds(self) -> tuple[exp.Expr, exp.Expr]:
        """The low and the high end, empty where there is none."""
        return t.case([(self.fitted.copy(), self.low.copy())]), t.case([(self.fitted.copy(), self.high.copy())])


AT = "__shrunk_at"  # the column that stands for the shrunk rate in a formula around it

MIXED = ("shrunk(x, n) beside a measure, a product or a ratio of two of them, or a function: its credible interval, a posterior's, is carried "
         "only through arithmetic with numbers and a sum or a difference of two")


@dataclass(frozen=True, slots=True)
class Through:
    """A formula that holds one shrunk(x, n) among numbers and arithmetic (+, -, *, /): monotone in the rate, so its
    credible interval's ends are the formula at the rate's ends (rising or falling), where no denominator that holds the
    rate is 0 between them (`poles`). The formula itself is `form` with the rate as the column AT."""
    s: Shrunk
    form: exp.Expr
    rising: bool
    poles: tuple[exp.Expr, ...]

    def ends_t(self, low: Piece, high: Piece) -> tuple[exp.Expr, exp.Expr]:
        """(the low, the high) of the formula from the rate's, as trees (`low`, `high`: the trees over the answer's rows,
        or their text)."""
        if isinstance(self.form.unnest(), exp.Column):
            return t.piece(low), t.piece(high)

        def at(e: exp.Expr, v: Piece) -> exp.Expr:
            put = t.paren(t.fresh(v))
            out: exp.Expr = e.copy().transform(lambda node: put.copy() if isinstance(node, exp.Column) and node.name == AT else node, copy=False)
            return out

        a, b = at(self.form, low), at(self.form, high)
        lo, hi = (a, b) if self.rising else (b, a)
        if not self.poles:
            return lo, hi

        def ok() -> exp.Expr:
            return t.and_(*(t.compare(t.times(t.paren(at(pole, low)), t.paren(at(pole, high))), ">", t.lit(0)) for pole in self.poles))

        return t.case([(ok(), lo)]), t.case([(ok(), hi)])


@dataclass(frozen=True, slots=True)
class Pair:
    """A sum or a difference of two shrunk(x, n), each times a number (`a`, `b`), numbers beside them: its interval from
    the two rates' own (noise.md, step 22)."""
    first: Shrunk
    second: Shrunk
    a: Fraction
    b: Fraction

    @property
    def same_trials(self) -> bool:
        """Whether the two rates are of the same n, so of the same trials."""
        return self.first.n == self.second.n

    def ends_t(self, value: Piece, first: Ends, second: Ends) -> tuple[exp.Expr, exp.Expr]:
        """(the low, the high) of the formula `value` (empty where a rate is) from the ends of the two rates."""
        def away(by: Fraction, of: Ends, up: bool) -> exp.Expr:
            """How far the rate's end that moves the formula up (down) moves it."""
            high = up == (by > 0)
            left, right = (of.high, of.rate) if high else (of.rate, of.low)
            return t.paren(t.times(t.lit(float(abs(by))), t.paren(t.minus(t.fresh(left), t.fresh(right)))))

        def least_likely() -> exp.Expr:
            """The furthest from 0 the correlation of two outcomes of one trial can be, on the side that widens the interval
            (Frechet's bounds of P(both)): for a difference sqrt(min(o1 o2, 1 / (o1 o2))), o = p / (1 - p), for a sum the same of o1 / o2."""
            p, r = t.fresh(first.rate), t.fresh(second.rate)
            if self.a * self.b > 0:
                r = t.paren(t.minus(t.lit(1), r))
            both, neither = t.times(p, r), t.times(t.paren(t.minus(t.lit(1), p.copy())), t.paren(t.minus(t.lit(1), r.copy())))
            less = t.case([(t.compare(both, "<", neither), t.div(t.fresh(both), t.fresh(t.paren(neither)))),
                           (t.compare(t.fresh(both), ">", t.lit(0)), t.div(t.fresh(neither), t.fresh(t.paren(both))))], t.lit(1.0))
            return t.func("sqrt", less)

        def end(up: bool) -> exp.Expr:
            x, y = away(self.a, first, up), away(self.b, second, up)
            total: exp.Expr = t.plus(t.times(x, t.fresh(x)), t.times(y, t.fresh(y)))
            if self.same_trials:
                total = t.plus(total, t.times(t.times(t.times(t.lit(2), least_likely()), t.fresh(x)), t.fresh(y)))
            half = t.func("sqrt", total)
            return t.plus(t.paren(t.fresh(value)), half) if up else t.minus(t.paren(t.fresh(value)), half)
        return end(False), end(True)


def _linear(e: exp.Expr) -> dict[str, Fraction] | None:
    """The numbers the rates (AT and a digit) are multiplied by in a sum of them and of numbers; None for anything else."""
    if isinstance(e, exp.Column) and e.name.startswith(AT):
        return {e.name: Fraction(1)}
    if _number(e) is not None:
        return {}
    match e:
        case exp.Paren():
            return _linear(e.this)
        case exp.Neg():
            of = _linear(e.this)
            return None if of is None else {k: -v for k, v in of.items()}
        case exp.Add() | exp.Sub():
            a, b = _linear(e.this), _linear(e.expression)
            if a is None or b is None:
                return None
            sign = 1 if isinstance(e, exp.Add) else -1
            return {k: a.get(k, Fraction(0)) + sign * b.get(k, Fraction(0)) for k in [*a, *(k for k in b if k not in a)]}
        case exp.Mul() | exp.Div():
            by, of = _number(e.expression), _linear(e.this)
            if isinstance(e, exp.Mul) and by is None:
                by, of = _number(e.this), _linear(e.expression)
            if by is None or of is None or (isinstance(e, exp.Div) and by == 0):
                return None
            return {k: v * by if isinstance(e, exp.Mul) else v / by for k, v in of.items()}
        case _:
            return None


def _number(e: exp.Expr) -> Fraction | None:
    """The value of a subtree of numbers and arithmetic; None for anything else (or a division by 0)."""
    match e:
        case exp.Paren():
            return _number(e.this)
        case exp.Literal() if not e.is_string:
            return Fraction(e.this)
        case exp.Neg():
            v = _number(e.this)
            return None if v is None else -v
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div():
            a, b = _number(e.this), _number(e.expression)
            if a is None or b is None or (isinstance(e, exp.Div) and b == 0):
                return None
            return a + b if isinstance(e, exp.Add) else a - b if isinstance(e, exp.Sub) else a * b if isinstance(e, exp.Mul) else a / b
        case _:
            return None


def _holds(e: exp.Expr) -> bool:
    return any(isinstance(n, exp.Column) and n.name == AT for n in e.walk())


def _sign(e: exp.Expr, poles: list[exp.Expr]) -> int | None:
    """+1 where `e` rises with the rate, -1 where it falls, None where it is not a monotone arithmetic of it with numbers;
    the denominators that hold it go to `poles`."""
    if isinstance(e, exp.Column) and e.name == AT:
        return 1
    match e:
        case exp.Paren():
            return _sign(e.this, poles)
        case exp.Neg():
            s = _sign(e.this, poles)
            return None if s is None else -s
        case exp.Add() | exp.Sub() | exp.Mul() | exp.Div():
            left = _holds(e.this)
            inner, other = (e.this, e.expression) if left else (e.expression, e.this)
            s, c = _sign(inner, poles), _number(other)
            if s is None or c is None:
                return None
            if isinstance(e, exp.Add):
                return s
            if isinstance(e, exp.Sub):
                return s if left else -s
            if c == 0:
                return None              # a product of 0, a 0 over the rate: the rate makes no difference
            sign = 1 if c > 0 else -1
            if isinstance(e, exp.Div) and not left:
                poles.append(inner)
                return -sign * s         # c / g(rate): falls where c g rises
            return sign * s
        case exp.Nullif() if _number(e.expression) == 0:
            return _sign(e.this, poles)      # a divisor made safe (formula.safe): the rate's own sign, empty at 0
        case _:
            return None


def inside(e: exp.Expr, shrunks: list[Shrunk]) -> Through | Pair | str | None:
    """How a formula holds a shrunk(x, n) of `shrunks`: None when it holds none, the Through or the Pair when its
    interval maps, else the reason why not (MIXED)."""
    form = e.copy()
    found: list[tuple[Shrunk, exp.Expr]] = []

    def visit(n: exp.Expr) -> None:
        if not isinstance(n, exp.Paren):
            hit = next((s for s in shrunks if n == s.value.unnest()), None)
            if hit is not None:
                found.append((hit, n))
                return
        for c in n.iter_expressions():
            visit(c)
    visit(form)
    if not found:
        return None
    if len(found) == 2 and found[0][1] is not form:
        for k, (_, node) in enumerate(found):
            node.replace(exp.column(f"{AT}{k}"))
        by = _linear(form) or {}
        a, b = by.get(f"{AT}0"), by.get(f"{AT}1")
        return MIXED if not a or not b else Pair(found[0][0], found[1][0], a, b)
    if len(found) > 1:
        return MIXED
    s, node = found[0]
    if node is form:
        form = exp.column(AT)
    else:
        node.replace(exp.column(AT))
    poles: list[exp.Expr] = []
    sign = _sign(form, poles)
    return MIXED if sign is None else Through(s, form, sign > 0, tuple(poles))
