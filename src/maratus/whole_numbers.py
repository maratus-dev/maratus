"""Numbers to a decimal place, one rule for a measure's `round` and for `round`, `floor`, `ceil` and `trunc` written in a formula
(docs/design/rounding.md): a value that lies a last digit of a double off a half, or off a whole number, is read as that half or number.

The databases round a DOUBLE differently: 1.005 to two places is 1.0 on DuckDB (1.005 * 100 is 100.49999999999999), 1.01 on
PostgreSQL through NUMERIC; and a sum added in another order lies on either side of the half. So the half is looked for in the
value times 10^n rounded to 6 more places, which both write as 100.5; the whole number that comes out is divided by 10^n, the
double nearest to the decimal wherever it is computed. floor(0.29 * 100) is 28 on every database, 28.999999999999996 by its digits, and 29 to
6 places."""
from __future__ import annotations

from sqlglot import exp

from . import sqltree as t
from .walks import rewritten

FURTHER = 6                       # places past those asked for in which a half or a whole number is told (dialect_trees.STEADY_PLACES)
NEAR = "0.0000005"                # so a whole number is met by a value this far from it: half of the last of those places
WHOLE = 2 ** 52                   # from here on a DOUBLE holds whole numbers alone
MOST = 15                         # places of round(x, n) and trunc(x, n), either side of the point: the digits a DOUBLE keeps
ROUNDED = "rounded"               # in the meta of a formula's `round` as written here: its places (round_of)
TO_WHOLE = (exp.Round, exp.Floor, exp.Ceil, exp.Trunc)


def _scaled(v: exp.Expr, n: int) -> exp.Expr:
    """v as a double, times 10^n; below 0 divided by a whole power, for 0.001 is no double."""
    double = t.cast(v, "DOUBLE")
    if n == 0:
        return double
    return t.times(double, t.lit(10 ** n)) if n >= 0 else t.div(double, t.lit(10 ** -n))


def _back(whole: exp.Expr, n: int) -> exp.Expr:
    """The whole number over 10^n; + 0 makes the -0.0 of a small negative value 0."""
    given = t.paren(t.plus(whole, t.lit(0)))
    if n == 0:
        return given
    return t.paren(t.div(given, t.lit(10 ** n)) if n >= 0 else t.times(given, t.lit(10 ** -n)))


def rounded_t(v: exp.Expr, n: int) -> exp.Expr:
    """v rounded to n places, a half away from zero (the module's docstring). A value whose places past n a double does not hold (from 2^52 / 10^n on, 45 trillion with two
    places) stays as it is: times 10^(n + 6) it would come back a digit off, 141000000000000 as 140999999999999.97."""
    near = _back(t.func("round", t.func("round", _scaled(v, n), t.lit(FURTHER))), n)
    if n < 0:
        return near
    return t.case([(t.compare(t.func("abs", t.cast(t.fresh(v), "DOUBLE")), "<", t.lit(WHOLE // 10 ** n)), near)], t.cast(t.fresh(v), "DOUBLE"))


def round_of(e: exp.Expr) -> tuple[exp.Expr, int] | None:
    """(what is rounded, the places) of a formula's `round` as to_whole wrote it; None of another expression."""
    if (n := e.meta.get(ROUNDED)) is None:
        return None
    while not isinstance(e, exp.Cast):       # the first cast on the way in is _scaled's, or that of the value left as it is
        e = e.args["default"] if isinstance(e, exp.Case) else e.this
    return e.this, int(n)


def _down(v: exp.Expr) -> exp.Expr:
    # not floor(round(v, 6)): from about 10^12 on, a double times 10^6 and back may be the one below it, and a whole number would lose 1
    return t.func("floor", t.plus(v, exp.Literal.number(NEAR)))


def _towards_zero(v: exp.Expr, n: int) -> exp.Expr:
    return _back(t.times(t.func("sign", _scaled(v, n)), _down(t.func("abs", _scaled(v.copy(), n)))), n)


def places_written(node: exp.Expr) -> int | None:
    """n of round(x, n) and trunc(x, n), 0 when not written; None when it is no whole number from -15 to 15 written as such."""
    n, sign = node.args.get("decimals"), 1
    if n is None:
        return 0
    n = n.unnest()
    if isinstance(n, exp.Neg):
        n, sign = n.this.unnest(), -1
    if not isinstance(n, exp.Literal) or n.is_string or not n.name.isdigit() or int(n.name) > MOST:
        return None
    return sign * int(n.name)


def to_whole(node: exp.Expr) -> exp.Expr:
    """round, floor, ceil or trunc of a formula by the rule above; the walk does not go inside what it puts in place, so what is inside goes first."""
    if not isinstance(node, TO_WHOLE) or (n := places_written(node)) is None:
        return node
    v = rewritten(node.this.copy(), to_whole, *TO_WHOLE)
    match node:
        case exp.Round():
            out = rounded_t(v, n)
            out.meta[ROUNDED] = n
            return out
        case exp.Trunc():
            return _towards_zero(v, n)
        case exp.Floor():
            return _down(_scaled(v, 0))
        case _:
            return _back(t.func("ceil", t.minus(_scaled(v, 0), exp.Literal.number(NEAR))), 0)
