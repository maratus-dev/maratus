"""A unit's Poisson(1) weights in the replicates of the bootstrap (bootstrap.py), from the md5 of its key: whole
numbers only, the same on every database; and the aggregates of values each repeated as often as its weight says."""
from __future__ import annotations

import math

from sqlglot import exp

from .. import sqltree as t
from ..model.refs import quantile_of
from ..sqltree import Piece

P = 2 ** 31 - 1           # the prime the weights' uniform numbers are taken modulo
THRESHOLDS = tuple(math.floor(P * sum(math.exp(-1) / math.factorial(i) for i in range(k + 1))) for k in range(10))   # Poisson(1)'s distribution function, times P
HEX = "0123456789abcdef"
ROWED = ("median", "stddev")     # aggregates read from the rows, each repeated by its unit's weight (and quantiles); no extreme (noise_kinds.EXTREMES)


def _number_t(hex_digits: Piece) -> exp.Expr:
    """SQL: the whole number that 8 lower-case hex digits (an SQL text) stand for, as a BIGINT, digit by digit (no
    database's own conversion: they differ)."""
    terms: list[exp.Expr] = []
    for k in range(8):
        digit = t.func("substr", t.fresh(hex_digits), t.lit(k + 1), t.lit(1))
        pos = t.minus(t.func("strpos", t.lit(HEX), digit), t.lit(1))
        terms.append(t.times(t.cast(t.lit(16 ** (7 - k)), "BIGINT"), t.paren(pos)))
    out = terms[0]
    for term in terms[1:]:
        out = t.plus(out, term)
    return out


def unit_hash_t(h: Piece) -> tuple[exp.Expr, exp.Expr]:
    """(a, b): the two numbers below P that the md5 of a unit's key gives (`h`, a column holding it: one md5 per unit,
    read by the 16 digits), from its first and its next 8 hex digits."""
    def one(start: int) -> exp.Expr:
        digits = t.func("substr", t.fresh(h), t.lit(start), t.lit(8))
        return t.paren(t.mod(t.paren(_number_t(digits)), t.lit(P)))
    return one(1), one(9)


def weight_t(unit: str, r: Piece) -> exp.Expr:
    """SQL: a unit's Poisson(1) weight in replicate r, from its columns __a and __b (`unit` is the alias of their row): the
    first threshold above u gives it (most units stop at the first or second WHEN)."""
    def u() -> exp.Expr:
        inner = t.plus(t.col("__a", unit, quoted=False), t.times(t.paren(t.fresh(r)), t.col("__b", unit, quoted=False)))
        return t.paren(t.mod(t.paren(inner), t.lit(P)))
    when_then = [(t.compare(u(), "<", t.lit(th)), t.lit(k)) for k, th in enumerate(THRESHOLDS)]
    return t.paren(t.case(when_then, t.lit(len(THRESHOLDS))))


def _c(n: str, table: str | None = None) -> exp.Column:
    return t.col(n, table, quoted=False)


def _as(x: Piece, n: str) -> exp.Alias:
    return t.alias(x, n, quoted=False)


def places_t(table: str) -> tuple[exp.Expr, exp.Expr]:
    """The two places (counted from 0) a quantile at `hq` lies between among `tw` values: the whole number below it, and the next, if there is one."""
    def low() -> exp.Expr:
        return t.func("floor", _c("hq", table))
    last = t.minus(_c("tw", table), t.lit(1))
    return low(), t.case([(t.compare(t.plus(low(), t.lit(1)), ">", last), t.fresh(last))], t.plus(low(), t.lit(1)))


def interpolated_t(low: exp.Expr, high: exp.Expr, part: exp.Expr) -> exp.Expr:
    """The value `part` of the way from the one at the low place to the one at the high place."""
    return t.plus(low, t.times(part, t.paren(t.minus(high, t.fresh(low)))))


def weighted_quantile_t(q: float, keys: list[str], from_: exp.Expr, value: str, weight: str) -> exp.Select:
    """The quantile (as `quantile_cont`: linear between the two values around q (n - 1)) per keys of the values of a relation
    `z`, each repeated `weight` times: keys, t."""
    def part() -> list[Piece]:
        return [_c(k, "z") for k in keys]

    def total() -> exp.Expr:
        return t.window(t.agg("sum", _c(weight, "z")), partition=part())
    cols: list[Piece] = [*(_as(_c(k, "z"), k) for k in keys), _as(_c(weight, "z"), "w"), _as(t.cast(_c(value, "z"), "DOUBLE"), "d"),
                         _as(t.window(t.agg("sum", _c(weight, "z")), partition=part(), order=[t.ordered(_c(value, "z"))], frame="running"), "c"),
                         _as(t.times(t.lit(q), t.paren(t.minus(total(), t.lit(1)))), "hq"), _as(total(), "tw")]

    low, high = places_t("y")

    def at(pos: exp.Expr) -> exp.Expr:
        cond = t.and_(t.compare(_c("w", "y"), ">", t.lit(0)), t.compare(t.minus(_c("c", "y"), _c("w", "y")), "<=", t.fresh(pos)), t.compare(t.fresh(pos), "<", _c("c", "y")))
        return t.agg("max", t.case([(cond, _c("d", "y"))]))
    value_t = interpolated_t(at(low), at(high), t.agg("max", t.minus(_c("hq", "y"), t.fresh(low))))
    return t.select([*(_as(_c(k, "y"), k) for k in keys), _as(value_t, "t")], t.subquery(t.select(cols, from_), "y"), group_by=[_c(k, "y") for k in keys])


def weighted_agg_t(agg: str, keys: list[str], from_: exp.Expr) -> exp.Select:
    """An aggregate per keys of the values v of a relation `z`, each repeated w times: keys, t. `units`: a distinct count of
    values each of one entity, as many times as the entity is drawn."""
    def w() -> exp.Expr:
        return _c("w", "z")

    def v() -> exp.Expr:
        return t.cast(_c("v", "z"), "DOUBLE")

    def total(x: exp.Expr) -> exp.Expr:
        return t.agg("sum", x)

    group: list[Piece] = [_c(k, "z") for k in keys]
    if (q := 0.5 if agg == "median" else quantile_of(agg)) is not None:
        return weighted_quantile_t(q, keys, from_, "v", "w")
    if agg == "units":
        each = t.select([*(_as(_c(k, "z"), k) for k in keys), _as(t.agg("max", w()), "w")], from_, group_by=[*group, _c("__a", "z"), _c("__b", "z"), _c("v", "z")])
        return t.select([*(_as(_c(k, "u"), k) for k in keys), _as(t.agg("sum", _c("w", "u")), "t")], t.subquery(each, "u"), group_by=[_c(k, "u") for k in keys])
    match agg:
        case "sum":
            value: exp.Expr = total(t.times(w(), v()))
        case "count":
            value = total(w())
        case "avg":
            value = t.div(total(t.times(w(), v())), t.func("nullif", total(w()), t.lit(0)))
        case _:            # stddev: the frequency-weighted sample standard deviation, empty below two rows
            squares = t.paren(t.minus(total(t.times(t.times(w(), v()), v())), t.div(t.times(total(t.times(w(), v())), total(t.times(w(), v()))), total(w()))))
            value = t.case([(t.compare(total(w()), ">", t.lit(1)), t.sqrt(t.func("abs", t.div(squares, t.paren(t.minus(total(w()), t.lit(1)))))))])
    return t.select([*(_as(_c(k, "z"), k) for k in keys), _as(value, "t")], from_, group_by=group)
