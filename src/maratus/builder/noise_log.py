"""The log-scale interval (`intervals: {scale: log}`; docs/design/noise.md, step 18).

A measure with a lowest value b (0 for a measure that cannot be negative, -1 for `@relative_change` of one: noise_range.py) is
b + W with W above 0. The delta method on ln W has the standard error of W over W, whatever the formula (of a ratio
N / T, that of ln N - ln T; of `@relative_change`, that of ln(now / then)), so its interval on that scale, exp of its ends, is

    b + W exp(-+ h / W),    h = z sqrt(V), the normal interval's half-width.

Above b by itself, so never clipped, and with the longer side upwards, as the distribution of a total of skewed
values has. A row where W is not above 0 (no rows: a total of 0) has its value at both ends."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..sqltree import Piece

MOST = 300        # the exponent kept below: e^300, a bound without an overflow (a half-width of 300 times the value says nothing anyway)


def log_ends_t(est: Piece, half: Piece, bound: float) -> tuple[exp.Expr, exp.Expr]:
    """(the low, the high) of the interval on the log scale of a measure `est` that cannot fall below `bound`, `half` the
    half-width of its normal interval."""
    def value() -> exp.Expr:
        return t.cast(t.paren(t.fresh(est)), "DOUBLE")

    def above() -> exp.Expr:
        return value() if bound == 0 else t.paren(t.minus(value(), t.lit(bound)))

    def far() -> exp.Expr:
        ratio = t.div(t.paren(t.fresh(half)), above())
        return t.case([(t.compare(ratio, ">", t.lit(MOST)), t.lit(float(MOST)))], t.fresh(ratio))

    def end(power: exp.Expr) -> exp.Expr:
        moved = t.times(above(), t.exp_(power))
        return t.case([(t.compare(above(), ">", t.lit(0)), moved if bound == 0 else t.plus(moved, t.lit(bound)))], value())

    return end(t.neg(t.paren(far()))), end(far())
