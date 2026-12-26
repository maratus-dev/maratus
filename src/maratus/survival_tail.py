"""The tail of a projection (docs/design/survival.md, "The tail factor" and "The band of the tail"): the factors past the last
step with one of its own, and for the bounds the sigma and the standard error of each, as CTEs of a chain over the answer's
rows (survival.py)."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from sqlglot import exp

from . import sqltree as t
from .calc_words import MAX_TAIL


def named(name: str, table: str | None = None) -> exp.Column:
    """A column of the engine's own names (unquoted): k0, __rep, s.x."""
    return t.col(name, table, quoted=False)


@dataclass(frozen=True, slots=True)
class Axes:
    """The columns a chain goes over: the step of life it goes along, the cohort key it pools the cohorts of, the other keys
    of `by` (each value its own curve)."""
    step: str
    cohort: str
    others: tuple[str, ...]

    def cols(self, *keys: str) -> list[exp.Expr]:
        """The columns of a PARTITION BY: the keys given, then the other keys of `by`."""
        return [named(k) for k in (*keys, *self.others)]


def tail_stages(s: str, a: Axes) -> list[list[exp.Alias]]:
    """The columns of four CTEs that give a projection's factor past the last step with one of its own (`{s}e`: the
    step's own factor up to there), as Mack's and ChainLadder's tail = TRUE fit it (docs/design/survival.md, "The tail
    factor"): a straight line of ln(f - 1) over the step, least squares over the steps whose factor is above 1, read at
    the steps after the last of them. 1 past the last step when the factors of its last two steps multiply to at most
    1.0001 (ChainLadder's: development has ended); empty with fewer than two factors above 1, or when the 100 factors
    after the last step above 1 multiply to more than 2 (ChainLadder resets such a tail to 1)."""
    def sc(what: str) -> exp.Column:
        return named(f"{s}{what}")

    def curve(fn: exp.Expr) -> exp.Window:
        return t.window(fn, partition=a.cols())

    def as_col(x: exp.Expr, name: str) -> exp.Alias:
        return t.alias(x, name, quoted=False)

    def rep1() -> exp.Expr:
        return t.compare(named("__rep"), "=", t.lit(1))

    def up() -> exp.Expr:
        """A point of the line: a factor above 1 (round: not by the last bit of a sum)."""
        return t.and_(rep1(), t.compare(t.func("round", sc("f"), t.lit(12)), ">", t.lit(1)))

    def when_up(then: Callable[[], exp.Expr]) -> exp.Expr:
        return t.case([(up(), then())])

    sums = [as_col(curve(t.agg("max", t.case([(t.and_(rep1(), t.not_(t.is_null(sc("f")))), named(a.step))]))), f"{s}tl"),
            as_col(curve(t.agg("max", when_up(lambda: named(a.step)))), f"{s}tm"),
            as_col(curve(t.agg("count", when_up(lambda: t.lit(1)))), f"{s}tn"),
            as_col(curve(t.agg("sum", when_up(lambda: t.times(t.lit(1.0), named(a.step))))), f"{s}tt"),
            as_col(curve(t.agg("sum", when_up(lambda: t.times(t.times(t.lit(1.0), named(a.step)), named(a.step))))), f"{s}t2"),
            as_col(curve(t.agg("sum", when_up(lambda: t.ln(t.minus(sc("f"), t.lit(1)))))), f"{s}ty"),
            as_col(curve(t.agg("sum", when_up(lambda: t.times(named(a.step), t.ln(t.minus(sc("f"), t.lit(1))))))), f"{s}tx")]

    def slope() -> exp.Expr:
        top = t.minus(t.times(sc("tn"), sc("tx")), t.times(sc("tt"), sc("ty")))
        bottom = t.minus(t.times(sc("tn"), sc("t2")), t.times(sc("tt"), sc("tt")))
        return t.div(t.paren(top), t.func("nullif", bottom, t.lit(0)))

    line = [as_col(slope(), f"{s}tb"),
            as_col(t.div(t.paren(t.minus(sc("ty"), t.times(slope(), sc("tt")))), t.func("nullif", sc("tn"), t.lit(0))), f"{s}ta"),
            as_col(curve(t.agg("max", t.case([(t.and_(rep1(), t.compare(named(a.step), "=", sc("tl"))), sc("f"))]))), f"{s}t1"),
            as_col(curve(t.agg("max", t.case([(t.and_(rep1(), t.compare(named(a.step), "=", t.minus(sc("tl"), t.lit(1)))), sc("f"))]))), f"{s}t0")]

    # ChainLadder's tail factor: the product of the line's factors at the 100 steps after the last one above 1, as the
    # sum of their logarithms; written only when every exponent is at most 0 (else a factor is above 2 already)
    def top() -> exp.Expr:
        edge = t.case([(t.compare(sc("tb"), ">", t.lit(0)), t.lit(MAX_TAIL))], t.lit(1))
        return t.plus(sc("ta"), t.times(sc("tb"), t.paren(t.plus(sc("tm"), edge))))

    def exponent(k: int) -> exp.Expr:
        """ta + tb * (tm + k): the line at the k-th step after the last one above 1."""
        return t.plus(sc("ta"), t.times(sc("tb"), t.paren(t.plus(sc("tm"), t.lit(k)))))

    def terms() -> exp.Expr:
        # exp only above -700: PostgreSQL raises an underflow below about -745, where 1 + exp(...) is 1 in a double anyway
        def term(k: int) -> exp.Expr:
            return t.case([(t.compare(exponent(k), ">", t.lit(-700)), t.ln(t.plus(t.lit(1), t.exp_(exponent(k)))))], t.lit(0.0))
        out = term(1)
        for k in range(2, MAX_TAIL + 1):
            out = t.plus(out, term(k))
        return out

    def at() -> exp.Expr:
        """The line at the row's step, counted from the last step above 1."""
        return t.plus(sc("ta"), t.times(sc("tb"), t.paren(t.minus(t.plus(sc("tm"), named(a.step)), sc("tl")))))

    def fitted_ft() -> exp.Expr:
        return t.case([(t.and_(t.compare(sc("tn"), ">=", t.lit(2)), t.compare(at(), "<=", t.lit(0))),
                        t.plus(t.lit(1), t.case([(t.compare(at(), ">", t.lit(-700)), t.exp_(at()))], t.lit(0.0))))])

    fitted = [as_col(t.case([(t.and_(t.compare(sc("tn"), ">=", t.lit(2)), t.compare(top(), "<=", t.lit(0))), terms())]), f"{s}tc"),
              as_col(fitted_ft(), f"{s}ft")]
    factor = as_col(t.case([
        (t.or_(t.is_null(sc("tl")), t.compare(named(a.step), "<=", sc("tl"))), sc("f")),
        (ended(s), t.lit(1.0)),
        (t.compare(t.func("round", sc("tc"), t.lit(9)), "<=", t.lit(0.693147181)), sc("ft")),
    ]), f"{s}e")
    return [sums, line, fitted, [factor]]


def tail_errors(s: str, a: Axes) -> list[list[exp.Alias]]:
    """The columns of three CTEs that give every step its share of the error (docs/design/survival.md, "The band of the
    tail"): `{s}v2` its sigma^2 and `{s}d2` the squared relative error of its factor, sigma^2 / (f^2 sum of x before). Up
    to the last step with a factor they are the step's own (`{s}s2`, Mack's); past it as Mack's paper of 1999 and ChainLadder
    extrapolate them: a straight line over the step of ln(sigma) and one of ln(the factor's standard error), least squares over
    the steps with a sigma above 0, read at the tail's step where its factor is read. None where the tail's factor is 1 by
    ChainLadder's rule (development has ended), empty with fewer than two such steps."""
    def sc(what: str) -> exp.Column:
        return named(f"{s}{what}")

    def curve(fn: exp.Expr) -> exp.Window:
        return t.window(fn, partition=a.cols())

    def as_col(x: exp.Expr, name: str) -> exp.Alias:
        return t.alias(x, f"{s}{name}", quoted=False)

    def relative() -> exp.Expr:          # the squared relative error of the step's factor
        return t.div(sc("s2"), t.func("nullif", t.times(t.times(sc("f"), sc("f")), sc("sp")), t.lit(0)))

    def point() -> exp.Expr:             # rounded: a sigma of the last bits of a sum is none
        return t.and_(t.compare(named("__rep"), "=", t.lit(1)), t.compare(t.func("round", t.sqrt(t.func("greatest", relative(), t.lit(0))), t.lit(12)), ">", t.lit(0)))

    def total(x: Callable[[], exp.Expr]) -> exp.Window:
        return curve(t.agg("sum", t.case([(point(), t.times(t.lit(1.0), x()))])))

    def step() -> exp.Expr:
        return named(a.step)

    def log_sigma() -> exp.Expr:
        return t.div(t.ln(sc("s2")), t.lit(2))

    def log_error() -> exp.Expr:
        return t.div(t.ln(t.div(sc("s2"), sc("sp"))), t.lit(2))

    sums = [as_col(curve(t.agg("count", t.case([(point(), t.lit(1))]))), "vn"),
            as_col(total(step), "vt"), as_col(total(lambda: t.times(step(), step())), "vu"),
            as_col(total(log_sigma), "vy"), as_col(total(lambda: t.times(step(), log_sigma())), "vx"),
            as_col(total(log_error), "wy"), as_col(total(lambda: t.times(step(), log_error())), "wx")]

    def slope(y: str, x: str) -> exp.Expr:
        top = t.minus(t.times(sc("vn"), sc(x)), t.times(sc("vt"), sc(y)))
        return t.div(t.paren(top), t.func("nullif", t.minus(t.times(sc("vn"), sc("vu")), t.times(sc("vt"), sc("vt"))), t.lit(0)))

    def at(y: str, x: str) -> exp.Expr:
        """The line of y at the row's step, counted from the last step whose factor is above 1, as the factor's line."""
        place = t.paren(t.minus(t.plus(sc("tm"), step()), sc("tl")))
        return t.plus(t.div(t.paren(t.minus(sc(y), t.times(slope(y, x), sc("vt")))), t.func("nullif", sc("vn"), t.lit(0))), t.times(slope(y, x), place))

    line = [as_col(at("vy", "vx"), "vl"), as_col(at("wy", "wx"), "wl")]

    def squared(line: str) -> exp.Expr:      # e^(2 line): 0 below what a double holds, none above
        doubled = t.times(t.lit(2), sc(line))
        return t.case([(t.compare(doubled, "<", t.lit(-700)), t.lit(0.0)), (t.compare(t.fresh(doubled), "<=", t.lit(700)), t.exp_(t.fresh(doubled)))])

    def past(own: exp.Expr, line: str, over: exp.Expr | None = None) -> exp.Expr:
        fitted = squared(line) if over is None else t.div(t.paren(squared(line)), t.func("nullif", over, t.lit(0)))
        return t.case([(t.or_(t.is_null(sc("tl")), t.compare(step(), "<=", sc("tl"))), own), (ended(s), t.lit(0.0)),
                       (t.compare(sc("vn"), ">=", t.lit(2)), fitted)])

    return [sums, line, [as_col(past(sc("s2"), "vl"), "v2"), as_col(past(relative(), "wl", t.times(sc("e"), sc("e"))), "d2")]]


def ended(s: str) -> exp.Expr:
    """Whether development has ended before the tail: the factors of the last two steps multiply to at most 1.0001."""
    return t.compare(t.func("round", t.times(named(f"{s}t0"), named(f"{s}t1")), t.lit(9)), "<=", t.lit(1.0001))
