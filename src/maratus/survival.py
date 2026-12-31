"""Calculations along the steps of life over the cohorts of the answer (docs/design/survival.md), as CTEs over its rows in
the same statement:

- survival(x, n): the Kaplan-Meier curve. At each step the share of x kept from the step before, among the cohorts that
  have lived the step (the others are censored there, not counted as lost), and the curve the product of those shares
  up to the step; n is x before the first step (the cohort size; without it the curve starts at 1 on the first step).
- projected(x): x where the cohort has lived the cell; in a cell it has not (an estimate's row) the chain-ladder of the
  actuaries: x of the cohort's last cell it has lived, times the same shares (the older cohorts' growth from step to
  step) up to the cell.

A share is the sum over the cohorts of x at the step over the sum of x at the step before, the cohorts that have lived
the step and have both values: the Kaplan-Meier product-limit estimator, where the cohorts not old enough for a step are
the censored ones, and the volume-weighted development factor of the chain-ladder. The product (dialect.product_over), each
step counted once (one row of each step: __rep), with the steps whose share is 0, negative or unknown counted apart.

The bands (survival_low, survival_high, projected_low, projected_high; docs/design/survival.md, "Bands"): the curve's
from Greenwood's variance, sum over the steps of 1/kept - 1/at risk, through the log(-log) transform as lifelines and
SciPy take it; the projection's from Mack's (1993) standard error of the chain-ladder, sigma^2 of each step from the
cohorts' shares about the step's, the last one with a single cohort extrapolated as Mack does."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Literal

from sqlglot import exp

from . import sqltree as t
from .builder import _Builder
from .calc_words import Band, CalcCall, _calc
from .calcs_along import cut, finest, series
from .dialect import DuckDB
from .errors import Conflict
from .model import Calendar
from .notes import Note
from .request import ESTIMATE, Query
from .request_keys import Key
from .survival_axis import curve_axis
from .survival_tail import Axes, tail_errors, tail_stages
from .survival_tail import named as _c

Kind = Literal["survival", "projected"]


@dataclass(frozen=True, slots=True)
class Chain:
    """One survival(x, n) or projected(x) of the statement: x and n over the answer's rows, and when a row counts
    (its cohort has lived the cell and x's life windows)."""
    kind: Kind
    n: int
    x: exp.Expr
    start: exp.Expr | None
    known: exp.Expr
    band: Band = "value"
    level: float = 0.95
    tail: int = 0


@dataclass(frozen=True, slots=True)
class Part:
    """A projected(x) call of a measure as SQL over the chains' last CTE, for the total rows (projected_totals.py): its
    value in the row (x where lived, else the estimate), and for a bound of the band its level, sign, the estimate's
    squared error (0 where lived, empty where the band is), the sum over the steps after the cohort's last lived one of
    sigma^2 / (f^2 sum of x before) (Mack's parameter term, which the cohorts of a step share), that last step, and what
    the row's own step adds to the relative squared error of an estimate past it (0 where lived): `process`, sigma^2 /
    (f^2 times the estimate a step before), and `factor`, the step's sigma^2 / (f^2 sum of x before).
    Each piece is a tree (built by Chains.add)."""
    owner: str | None
    band: Band
    level: float
    value: exp.Expr
    mse: exp.Expr | None = None
    shared: exp.Expr | None = None
    lived: exp.Expr | None = None
    process: exp.Expr | None = None
    factor: exp.Expr | None = None


class Chains:
    """The survival and projected calls of a statement (`est`: true in a row of a cell not lived, or None when the
    answer has no such rows), written as CTEs over the answer's rows."""

    def __init__(self, est: exp.Expr | None, d: DuckDB) -> None:
        self.est, self.d = est, d
        self.calls: list[Chain] = []
        self.axes: Axes | None = None
        self.owner: str | None = None        # the measure whose calls are added now
        self.parts: list[Part] = []          # the projected calls, in the order they are added

    def add(self, kind: Kind, axes: Axes, x: exp.Expr, start: exp.Expr | None, known: exp.Expr, band: Band = "value", level: float = 0.95,
            tail: int = 0) -> exp.Expr:
        """The call's value in a row of the answer, over the columns the CTEs add (a bound of its band: `band`, `level`;
        the factors past the last step with one fitted: `tail`, projected's)."""
        self.axes = axes
        c = Chain(kind, len(self.calls), x, start, known, band, level, tail if kind == "projected" else 0)
        self.calls.append(c)
        s = f"__s{c.n}"
        z = NormalDist().inv_cdf(1 - (1 - level) / 2)

        def col(what: str) -> exp.Column:
            return _c(f"{s}{what}")

        est = self.est

        def not_est() -> exp.Expr:
            assert est is not None
            return t.not_(t.paren(est))

        def sign() -> exp.Expr:
            return t.case([(t.compare(t.mod(col("g"), t.lit(2)), "=", t.lit(1)), t.lit(-1.0))], t.lit(1.0))

        def value() -> exp.Expr:
            """xa times the sign of g's parity times l over la: x of the last lived cell grown by the factors."""
            flip = t.case([(t.compare(t.mod(col("g"), t.lit(2)), "<>", t.mod(col("ga"), t.lit(2))), t.lit(-1.0))], t.lit(1.0))
            return t.div(t.times(t.times(col("xa"), flip), t.func("coalesce", col("l"), t.lit(1.0))), t.func("coalesce", col("la"), t.lit(1.0)))

        def estimate() -> exp.Expr:
            return t.case([
                (not_est(), col("x")),
                (t.is_null(col("a")), exp.Null()),
                (t.or_(t.compare(col("xa"), "=", t.lit(0)), t.compare(col("z"), ">", col("za"))), t.lit(0.0)),
                (t.compare(col("m"), ">", col("ma")), exp.Null()),
            ], value())

        expr: exp.Expr
        if kind == "survival" and band == "value":
            expr = t.case([
                (t.compare(col("z"), ">", t.lit(0)), t.lit(0.0)),
                (t.compare(col("m"), ">", t.lit(0)), exp.Null()),
            ], t.times(sign(), t.func("coalesce", col("l"), t.lit(1.0))))
        elif kind == "survival":      # Greenwood's variance through log(-log): S^exp(z sqrt(V) / -ln S), only over shares of at most 1
            coeff = abs(z) if band == "low" else -abs(z)

            def power_arg() -> exp.Expr:
                return t.exp_(t.div(t.times(t.lit(coeff), t.sqrt(col("v"))), t.paren(t.minus(t.lit(0), t.ln(col("l"))))))

            def coalesced() -> exp.Expr:
                return t.func("coalesce", col("l"), t.lit(1.0))
            expr = t.case([
                (t.compare(col("z"), ">", t.lit(0)), t.lit(0.0)),
                (t.or_(t.compare(col("m"), ">", t.lit(0)), t.compare(col("g"), ">", t.lit(0)), t.compare(col("u"), ">", t.lit(0))), exp.Null()),
                (t.or_(t.compare(col("v"), "<=", t.lit(0)), t.compare(coalesced(), ">=", t.lit(1))), coalesced()),
            ], t.power(col("l"), power_arg()))
        else:
            assert self.est is not None
            if band == "value":
                expr = estimate()
                self.parts.append(Part(self.owner, band, level, estimate()))
            else:                     # Mack: the estimate's squared error over the steps after the cohort's last lived one
                def mse() -> exp.Expr:
                    def before() -> exp.Expr:
                        return t.times(t.div(t.func("coalesce", col("la"), t.lit(1.0)), col("xa")),
                                       t.paren(t.minus(col("ca"), t.func("coalesce", col("caa"), t.lit(0)))))
                    return t.times(t.times(t.paren(value()), t.paren(value())),
                                   t.paren(t.plus(before(), t.paren(t.minus(col("cb"), t.func("coalesce", col("cba"), t.lit(0)))))))

                def none() -> exp.Expr:
                    return t.or_(t.is_null(col("a")), t.not_(t.compare(col("xa"), ">", t.lit(0))),
                                 t.compare(col("z"), ">", col("za")), t.compare(col("m"), ">", col("ma")),
                                 t.compare(col("g"), ">", col("ga")), t.compare(col("n2"), ">", col("n2a")))

                def bound() -> exp.Expr:
                    edge = t.times(t.lit(abs(z)), t.sqrt(mse()))
                    return t.minus(value(), edge) if band == "low" else t.plus(value(), edge)
                expr = t.case([(t.or_(not_est(), none()), exp.Null())], bound())
                self.parts.append(Part(self.owner, band, level, estimate(),
                                       t.case([(not_est(), t.lit(0.0)), (none(), exp.Null())], mse()),
                                       t.case([(not_est(), t.lit(0.0))], t.minus(col("cb"), t.func("coalesce", col("cba"), t.lit(0)))), col("a"),
                                       *(t.case([(not_est(), t.lit(0.0)), (none(), exp.Null())], x) for x in self._own_step(s, bool(tail)))))
        return t.paren(expr)

    @staticmethod
    def _own_step(s: str, tail: bool) -> tuple[exp.Expr, exp.Expr]:
        """What the row's step adds to the relative squared error of an estimate: of the process and of the factor (Part)."""
        def f() -> exp.Expr:
            return _c(f"{s}{'e' if tail else 'f'}")
        sigma = t.div(_c(f"{s}{'v2' if tail else 's2'}"), t.func("nullif", t.times(f(), _c(f"{s}l")), t.lit(0)))
        grown = t.div(t.func("coalesce", _c(f"{s}la"), t.lit(1.0)), t.func("nullif", _c(f"{s}xa"), t.lit(0)))
        of_factor = _c(f"{s}d2") if tail else t.div(_c(f"{s}s2"), t.func("nullif", t.times(t.times(f(), f()), _c(f"{s}sp")), t.lit(0)))
        return t.times(grown, sigma), of_factor

    def ctes_t(self, source: str, prefix: str = "sv") -> tuple[list[exp.CTE], str]:
        """The CTEs over `source` (the answer's rows) that compute every call, and the name of the last one (`prefix`: of
        their names; the bootstrap's own chain over the replicates' rows has another)."""
        a = self.axes
        assert a is not None and self.calls

        def by_cohort(fn: exp.Expr) -> exp.Window:
            return t.framed(fn, a.cols(a.cohort), [t.ordered(_c(a.step))], (1, "PRECEDING", 1, "PRECEDING"))

        def by_step(fn: exp.Expr) -> exp.Window:
            return t.window(fn, partition=a.cols(a.step))

        def whole(fn: exp.Expr) -> exp.Window:
            return t.window(fn, partition=a.cols(a.cohort))

        def upto(fn: exp.Expr) -> exp.Window:
            return t.framed(fn, a.cols(), [t.ordered(_c(a.step))], t.RUNNING, "RANGE")

        def rep1() -> exp.Expr:
            return t.compare(_c("__rep"), "=", t.lit(1))

        def back(what: str, k: int) -> exp.Expr:
            """v of the step k before, at a row of each step (__rep 1)."""
            return t.framed(t.agg("max", _c(what)), a.cols("__rep"), [t.ordered(_c(a.step))], (k, "PRECEDING", k, "PRECEDING"))

        steps: list[list[exp.Expr]] = [[], [t.alias(t.window(t.func("row_number"), partition=a.cols(a.step), order=[t.ordered(_c(a.cohort))]), "__rep", quoted=False)],
                                       *([] for _ in range(12))]

        def alias(x: exp.Expr, name: str) -> exp.Alias:
            return t.alias(x, name, quoted=False)

        for c in self.calls:
            s = f"__s{c.n}"

            def sc(what: str, s: str = s) -> exp.Column:
                return _c(f"{s}{what}")

            steps[0].append(alias(t.cast(t.paren(c.x), "DOUBLE"), f"{s}x"))
            if c.start:
                steps[0].append(alias(t.cast(t.paren(c.start), "DOUBLE"), f"{s}n"))

            def pair() -> exp.Expr:
                return t.and_(t.compare(sc("k"), "=", t.lit(1)), t.not_(t.is_null(sc("p"))))

            # x the step before (the row before along the cohort's steps); before the first step, n (x itself without n:
            # the curve starts at 1; a projection has no share into the first step)
            first = (sc("n") if c.start else sc("x")) if c.kind == "survival" else exp.Null()
            steps[1].append(alias(t.case([(t.and_(t.paren(c.known), t.not_(t.is_null(sc("x")))), t.lit(1))], t.lit(0)), f"{s}k"))
            steps[1].append(alias(t.case([(t.compare(by_cohort(t.agg("count")), "=", t.lit(0)), first)],
                                          by_cohort(t.agg("max", sc("x")))), f"{s}p"))

            def share(what: str) -> exp.Expr:
                return t.agg("sum", t.case([(pair(), sc(what))]))

            steps[2].append(alias(t.div(by_step(share("x")), t.func("nullif", by_step(share("p")), t.lit(0))), f"{s}f"))
            if c.kind == "projected":         # the last step of the cohort's cells it has lived, with a value to grow from
                steps[2].append(alias(whole(t.agg("max", t.case([(t.compare(sc("k"), "=", t.lit(1)), _c(a.step))]))), f"{s}a"))
            fname = "f"
            if c.tail:                        # the factors past the last step with one: the tail's (tail_stages)
                for n, cols in enumerate(tail_stages(s, a)):
                    steps[3 + n] += cols
                fname = "e"

            def f(fname: str = fname) -> exp.Column:
                return sc(fname)
            weighted = t.case([(t.and_(rep1(), t.compare(f(), "<>", t.lit(0))), t.func("abs", f()))])
            steps[7].append(alias(self.d.product_over_t(weighted, upto), f"{s}l"))
            conds: list[tuple[str, Callable[[], exp.Expr]]] = [
                ("z", lambda: t.compare(f(), "=", t.lit(0))), ("g", lambda: t.compare(f(), "<", t.lit(0))), ("m", lambda: t.is_null(f()))]
            for what, cond in conds:
                steps[7].append(alias(upto(t.agg("sum", t.case([(t.and_(rep1(), cond()), t.lit(1))], t.lit(0)))), f"{s}{what}"))
            if c.kind == "projected":         # ... and the products up to it
                for v in ("x", "l", "z", "g", "m"):
                    steps[8].append(alias(whole(t.agg("max", t.case([(t.compare(_c(a.step), "=", sc("a")), sc(v))]))), f"{s}{v}a"))
            if c.band == "value":
                continue
            if c.kind == "survival":          # Greenwood: 1/kept - 1/at risk of each step added up, and the shares above 1 counted
                w = t.minus(t.div(t.lit(1.0), t.func("nullif", by_step(share("x")), t.lit(0))),
                            t.div(t.lit(1.0), t.func("nullif", by_step(share("p")), t.lit(0))))
                steps[2].append(alias(w, f"{s}w"))
                steps[7].append(alias(upto(t.agg("sum", t.case([(rep1(), sc("w"))]))), f"{s}v"))
                steps[7].append(alias(upto(t.agg("sum", t.case([(t.and_(rep1(), t.compare(f(), ">", t.lit(1))), t.lit(1))], t.lit(0)))), f"{s}u"))
                continue
            # Mack: sigma^2 of a step, the cohorts' shares about the step's weighted by x the step before, over the pairs
            # less one (a step of one pair: Mack's min(s1^2 / s2, s1, s2) of the two steps before), every x before above 0
            steps[2].append(alias(by_step(t.agg("sum", t.case([(pair(), sc("p"))]))), f"{s}sp"))

            def pairs() -> exp.Expr:
                return by_step(t.agg("count", t.case([(pair(), t.lit(1))])))

            def residual() -> exp.Expr:
                def one() -> exp.Expr:
                    return t.paren(t.minus(sc("x"), t.times(sc("f"), sc("p"))))
                return t.div(t.times(one(), one()), t.func("nullif", sc("p"), t.lit(0)))

            def zero_variance() -> exp.Expr:
                return by_step(t.agg("sum", t.case([(t.and_(pair(), t.not_(t.compare(sc("p"), ">", t.lit(0)))), t.lit(1))], t.lit(0))))

            q = t.case([(t.and_(t.compare(zero_variance(), "=", t.lit(0)), t.compare(pairs(), ">", t.lit(1))),
                         t.div(by_step(t.agg("sum", t.case([(pair(), residual())]))), t.func("nullif", t.minus(pairs(), t.lit(1)), t.lit(0))))])
            steps[7] += [alias(q, f"{s}q"), alias(pairs(), f"{s}np")]

            def s1(s: str = s) -> exp.Expr:
                return back(f"{s}q", 1)

            def s2(s: str = s) -> exp.Expr:
                return back(f"{s}q", 2)
            inner = t.case([(t.compare(s2(), ">", t.lit(0)), t.func("least", t.div(t.times(s1(), s1()), s2()), s1(), s2()))],
                           t.func("least", s1(), s2()))
            steps[8].append(alias(t.case([
                (t.compare(sc("np"), ">", t.lit(1)), sc("q")),
                (t.and_(t.compare(sc("np"), "=", t.lit(1)), t.is_null(sc("q")), t.not_(t.is_null(s1())), t.not_(t.is_null(s2()))), inner),
            ]), f"{s}s2"))
            # the sums over the steps up to each of sigma^2 / (f l) and sigma^2 / (f^2 sum of x before), and the steps without sigma
            sigma = "s2"
            if c.tail:                        # each step's sigma^2 and its factor's squared relative error, past the last factor too
                for n, cols in enumerate(tail_errors(s, a)):
                    steps[9 + n] += cols
                sigma = "v2"
            of_factor = sc("d2") if c.tail else t.div(sc("s2"), t.func("nullif", t.times(t.times(sc("f"), sc("f")), sc("sp")), t.lit(0)))
            steps[12] += [alias(upto(t.agg("sum", t.case([(rep1(), t.div(sc(sigma), t.func("nullif", t.times(f(), sc("l")), t.lit(0))))]))), f"{s}ca"),
                          alias(upto(t.agg("sum", t.case([(rep1(), of_factor)]))), f"{s}cb"),
                          alias(upto(t.agg("sum", t.case([(t.and_(rep1(), t.not_(t.is_null(f())), t.is_null(sc(sigma))), t.lit(1))], t.lit(0)))), f"{s}n2")]
            for v in ("ca", "cb", "n2"):
                steps[13].append(alias(whole(t.agg("max", t.case([(t.compare(_c(a.step), "=", sc("a")), sc(v))]))), f"{s}{v}a"))
        out: list[exp.CTE] = []
        last = source
        for n, exprs in enumerate(cs for cs in steps if cs):
            name = f"{prefix}{n}"
            out.append(t.cte(name, t.select([t.star(), *exprs], t.table(last))))
            last = name
        return out, last


def chain_axes(keys: Sequence[str], by: Sequence[Key], cal: Calendar) -> Axes | None:
    """The axes of a chain in an answer with these key columns and kinds of keys: its finest step of life (`steps_cut` refuses two that cut each
    other), else its key of a second time axis (survival_axis.py), and its finest cohort key (the first of several that cut each other), the longer
    periods the two tell left out; None without either."""
    step = next((at for kind in ("life", "axis") for at in finest(by, [j for j, key in enumerate(by) if key.kind == kind], cal)), None)
    at = next(iter(finest(by, [j for j, key in enumerate(by) if key.kind == "cohort"], cal)), None)
    if step is None or at is None:
        return None
    return Axes(keys[step], keys[at], tuple(keys[j] for j in series(by, at, cal) if j in series(by, step, cal)))


def steps_cut(by: Sequence[Key], cal: Calendar, word: str) -> str | None:
    """Why a chain has no one step of life to go along: two that cut each other (weeks and months)."""
    steps = [j for j, key in enumerate(by) if key.kind == "life"]
    return cut([by[j] for j in steps] + [key for key in by if key.kind == "cohort"], cal, word) if steps else None


def refused_inside(c: CalcCall) -> None:
    """x of survival and projected may hold running, first, previous, next and the like (a cumulative LTV), not another
    survival or projected (a curve of a curve), nor payback (its own step before)."""
    for node in c.x.walk():
        if (inner := _calc(node)) is not None and inner.kind in ("survival", "projected", "payback"):
            raise Conflict(f"{c.kind}(x): x may not hold {inner.kind}(...): {c.kind} goes along the steps of x's values, which "
                           f"{inner.kind} computes along the rows itself")


def projects(e: exp.Expr) -> bool:
    """Whether a measure's expression holds projected(...): the answer has rows for the cells not lived."""
    return any((c := _calc(n)) is not None and c.kind == "projected" for n in e.walk())


def projection(b: _Builder, q: Query, exprs: list[exp.Expr], merge: bool, whole: str = "") -> bool:
    """Whether the answer has rows for the cells of the triangle its cohorts have not lived (a measure holds projected(x)),
    with the note that says so; refused where those rows cannot be told from the others or are not built. A statement of
    total rows (`whole`) has none: projected(x) there is the sum of the breakdown's cells (projected_totals.py). The
    steps of a tail (projected(x, tail, n)) go to the builder's spine (`tail_steps`), and so does the key of an axis the
    curves of the statement go along, survival's too (`curve_axis`)."""
    b.curve_axis = curve_axis(b, q, exprs, merge)
    if whole or not any(projects(e) for e in exprs):
        return False
    words = "projected(...) adds rows for the cells of the triangle the cohorts have not lived"
    axes = chain_axes([f"k{j}" for j in range(len(b.by))], b.by, b.m.calendar)
    if axes is None:
        raise Conflict(f"{words}: `by` needs a step of life (life_month) or a key of an axis, and a cohort key (cohort_month)")
    if why := steps_cut(b.by, b.m.calendar, "projected"):
        raise Conflict(why)
    if merge:
        raise Conflict(f"{words}; merging groups into one row is not built with them: ask without {b.merger}")
    if not q.fill:
        raise Conflict(f'{words}, as `fill` adds the lived cells without rows: leave out "fill": false')
    tails = sorted({c.tail for e in exprs for n in e.walk() if (c := _calc(n)) is not None and c.kind == "projected" and c.tail})
    if len(tails) > 1:
        raise Conflict(f"projected(x, tail, n): one number of steps past the largest one found per request, not {' and '.join(map(str, tails))}")
    step = b.by[int(axes.step[1:])]
    if tails and step.kind == "life" and isinstance(b.m.steps[step.name], tuple):
        raise Conflict(f"projected(x, tail, n): {step.name} is a step of life of brackets of days, which has no steps past its last bracket: "
                       f"a tail goes along numbered steps (life_week, life_month)")
    b.tail_steps = tails[0] if tails else 0
    more = (f"; {b.tail_steps} steps past the largest one found are rows {ESTIMATE} too, and past the last step with a factor of its own "
            f"(the largest step a cohort has lived) projected(x, tail, n) multiplies by the tail's factors: a straight line of ln(f - 1) over "
            f"the step, fitted to the steps whose factor is above 1 (Mack's, ChainLadder's tail = TRUE): 1 when the last two factors multiply "
            f"to at most 1.0001, empty with fewer than two factors above 1 or when the 100 factors after them multiply to more than 2; "
            f"projected_low(x, tail, n) and projected_high read their errors there off straight lines of ln(sigma) and of ln(the factor's "
            f"standard error) over the step in the same way") if tails else ""
    if q.totals or q.subtotals or q.sets:
        more += ("; in a total or subtotal row projected(x) is the sum of the cells under it (lived values and estimates; empty when an "
                 f"estimate under it is empty), {ESTIMATE} when one of them is, its band Mack's error of a total, the cells of a cohort at several "
                 f"steps and the cohorts of a step counted together where they share an error")
    b.notes.append(Note("PROJECTED", f"rows {ESTIMATE} are the cells of the triangle the cohorts have not lived by as_of ({b.as_of}), up to the "
                        f"largest step of life found: there projected(x) is an estimate, x of the cohort's last cell lived times the older "
                        f"cohorts' growth from step to step (the chain-ladder), and every other measure and calculation is empty{more}"))
    return True


def blank_estimates(e: exp.Expr, est: exp.Expr, cols: set[str]) -> exp.Expr:
    """A measure's expression with each value of an instance (a column of `cols`) empty in a row of a cell not lived
    (`est`): only projected(x) estimates it, from the cells lived."""
    def blank(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and not node.table and node.name in cols:
            return exp.Paren(this=t.case([(t.not_(t.paren(est.copy())), node.copy())]))
        return node
    return e.transform(blank)
