"""A quantile of each replicate of the bootstrap from one sort of the rows (docs/design/noise.md, step 30).

A replicate's quantile reads the rows in the order of their values, each as many times as its unit is drawn. The order is the same in
every replicate, only the weights differ, so the rows of a cell are sorted once and cut into about sqrt(n) blocks of as many rows each. The weights of a
block are added up per replicate (a hash aggregation, no sort), the running sums over the blocks say which block holds the place looked for, and only
the rows of that block (or two: a place between two values may lie at a block's end) get a running sum of their own. A sort per
replicate read R n rows in order; this reads them in any order and sorts about 3 R sqrt(n). The outliers ranked again in each replicate
(reranked.py) keep that sort: which rows a trim leaves is another in each."""
from __future__ import annotations

from collections.abc import Callable

from sqlglot import exp

from .. import sqltree as t
from ..sqltree import Piece
from .poisson import interpolated_t, places_t, weight_t


def _c(n: str, table: str | None = None) -> exp.Column:
    return t.col(n, table, quoted=False)


def _as(x: Piece, n: str) -> exp.Alias:
    return t.alias(x, n, quoted=False)


def numbered_t(keys: list[str], hashed: exp.Expr) -> exp.Select:
    """The rows of a cell (keys, v, the hash of their unit __a, __b) numbered by their value (`__n`) and the block of each (`__k`). Rows of one
    value are told apart by their unit: read twice, they are numbered alike, but those of one unit, which are drawn alike."""
    def part() -> list[Piece]:
        return [_c(k, "o") for k in keys]
    number = t.window(t.func("row_number"), partition=part(), order=[t.ordered(_c(c, "o")) for c in ("v", "__a", "__b")])
    size = t.func("ceil", t.sqrt(t.cast(_c("__c", "n"), "DOUBLE")))
    block = t.cast(t.func("floor", t.div(t.cast(t.paren(t.minus(_c("__n", "n"), t.lit(1))), "DOUBLE"), size)), "BIGINT")
    columns = [*keys, "v", "__a", "__b"]
    rows = t.select([*(_as(_c(c, "o"), c) for c in columns), _as(number, "__n"), _as(t.window(t.agg("count"), partition=part()), "__c")], t.subquery(hashed, "o"))
    return t.select([*(_as(_c(c, "n"), c) for c in [*columns, "__n"]), _as(block, "__k")], t.subquery(rows, "n"))


def sums_t(keys: list[str], rows: str, replicates: exp.Join) -> exp.Select:
    """Per keys, replicate (`replicates`: the join of their numbers, `x`) and block of the numbered `rows`: its weight, w."""
    weight = weight_t("h", t.plus(_c("n", "x"), t.lit(1)))
    return t.select([*(_as(_c(k, "h"), k) for k in keys), _as(_c("n", "x"), "__r"), _as(_c("__k", "h"), "__k"), _as(t.agg("sum", weight), "w")],
                    t.table(rows, "h"), joins=[replicates], group_by=[*(_c(k, "h") for k in keys), _c("n", "x"), _c("__k", "h")])


def picked_t(q: float, keys: list[str], sums: str) -> exp.Select:
    """The blocks where a replicate's quantile q lies: the weight before each (`__before`), and the two places it is between (`lo`, `hi`, `hq`)."""
    group = [*keys, "__r"]

    def part() -> list[Piece]:
        return [_c(k, "z") for k in group]
    running = t.window(t.agg("sum", _c("w", "z")), partition=part(), order=[t.ordered(_c("__k", "z"))], frame="running")
    total = t.window(t.agg("sum", _c("w", "z")), partition=part())
    blocks = t.select([*(_as(_c(c, "z"), c) for c in [*group, "__k", "w"]), _as(running, "c"), _as(t.times(t.lit(q), t.paren(t.minus(total, t.lit(1)))), "hq"),
                       _as(t.fresh(total), "tw")], t.table(sums, "z"))
    low, high = places_t("y")
    placed = t.select([*(_as(_c(c, "y"), c) for c in [*group, "__k", "w", "c", "hq"]), _as(low, "lo"), _as(high, "hi")], t.subquery(blocks, "y"))
    return t.select([*(_as(_c(c, "p"), c) for c in [*group, "__k", "hq", "lo", "hi"]), _as(t.minus(_c("c", "p"), _c("w", "p")), "__before")], t.subquery(placed, "p"),
                    where=t.or_(_holds("p", "lo"), _holds("p", "hi")))


def _holds(table: str, place: str) -> exp.Expr:
    """Whether the copies of a row (of a block), up to its running weight c, take the place (counted from 0)."""
    return t.and_(t.compare(_c("w", table), ">", t.lit(0)), t.compare(t.minus(_c("c", table), _c("w", table)), "<=", _c(place, table)), t.compare(_c(place, table), "<", _c("c", table)))


def found_t(keys: list[str], rows: str, picked: str, same: Callable[[str, str], exp.Expr | None]) -> exp.Select:
    """Per keys and replicate the quantile, `t`, as `quantile_cont`: linear between the values at its two places, found among the rows of the `picked` blocks.
    `same`: the condition that two relations have the same keys (None without keys)."""
    group = [*keys, "__r"]
    block = t.compare(_c("__k", "p"), "=", _c("__k", "h"))
    on = block if (alike := same("p", "h")) is None else t.and_(alike, block)
    drawn = t.select([*(_as(_c(c, "p"), c) for c in [*group, "__k", "hq", "lo", "hi", "__before"]), _as(_c("__n", "h"), "__n"), _as(t.cast(_c("v", "h"), "DOUBLE"), "d"),
                      _as(weight_t("h", t.plus(_c("__r", "p"), t.lit(1))), "w")], t.table(picked, "p"), joins=[t.join(t.table(rows, "h"), on, "INNER")])
    running = t.window(t.agg("sum", _c("w", "g")), partition=[_c(c, "g") for c in [*group, "__k"]], order=[t.ordered(_c("__n", "g"))], frame="running")
    counted = t.select([*(_as(_c(c, "g"), c) for c in [*group, "hq", "lo", "hi", "d", "w"]), _as(t.plus(_c("__before", "g"), running), "c")], t.subquery(drawn, "g"))

    def at(place: str) -> exp.Expr:
        return t.agg("max", t.case([(_holds("y", place), _c("d", "y"))]))
    value = interpolated_t(at("lo"), at("hi"), t.agg("max", t.minus(_c("hq", "y"), _c("lo", "y"))))
    return t.select([*(_as(_c(k, "y"), k) for k in group), _as(value, "t")], t.subquery(counted, "y"), group_by=[_c(k, "y") for k in group])
