"""The replicate weights of a sample design in one statement (`survey` of a fact, `intervals` in a request; docs/design/survey-weights.md).

A weighted sum is a sum whose `expr` reads the design's weight. Its part's rows are summed a second time per keys (and per `samples`), once
with the full weight and once with each replicate weight in its place, a column each; the columns are then turned into rows, one per replicate,
that hold the change of the sum. A measure is its formula over the sums so changed (bootstrap.py's _replicate_t, conditions read the row's own
values), and its variance the design's scale times the sum of the squared distances from its value (statement_survey.py)."""
from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from sqlglot import exp

from .. import sqltree as t
from ..formula import fill
from ..model import Model
from ..model.facts import Survey
from ..model.survey import survey_of
from ..request import Query
from ..resolve import Inst
from ..sqltree import Piece
from .sql import count_to_t

if TYPE_CHECKING:
    from ..statement_types import Scan
    from . import _Builder

COMPLETE = "__all"          # 1 where every row of the cell with a value has every replicate weight


def replicated_by(model: Model, i: Inst) -> Survey | None:
    """The design whose replicate weights say the noise of an instance: that of its base measure's weight."""
    return survey if (survey := survey_of(model, i.measure)) is not None and survey.replicates else None


def survey_columns(model: Model, q: Query, i: Inst) -> tuple[str, ...]:
    """The columns of the fact the replicates of an instance read, in a request with `intervals`."""
    if q.intervals is None or q.influence or (d := replicated_by(model, i)) is None:
        return ()
    return (*d.replicates, *([d.waves] if d.waves else []))


def why_unreplicated(b: _Builder, i: Inst) -> str | None:
    """Why the replicates of a weighted instance are not read (None: they are)."""
    x = b.m.measures[i.measure]
    if x.agg != "sum":
        return (f"{i.measure} is an average of the weighted values, which is no weighted average: that is sum(weight * value) / sum(weight), "
                "a formula of two sums")
    if b.fraction is not None:
        return "a sample of the respondents (`sample`) has replicate weights of its own: ask without it"
    for there, what in ((i.per, "a nested measure"), (i.trim, "a trim or a cap"), (i.window, "a window over dates"), (i.anchor, "a measure of another anchor")):
        if there:
            return f"{what} of a weighted sum: not computed again with each replicate weight (not built)"
    return None


def weight_totals(b: _Builder, p: str, s: Scan, members: list[Inst], insts: dict[Inst, str]) -> list[exp.CTE]:
    """The CTEs of a part's weighted sums per keys: `p_w<alias>`, the sum by the full weight (`__w0`) and by each replicate
    (`__w1`, `__w2`, ...; names of the engine's own: ClickHouse reads an alias before a column of that name)."""
    out: list[exp.CTE] = []
    if s.per is not None or s.trim is not None or s.funnel is not None:
        return out
    keys = [f"k{j}" for j, _ in s.keys]
    for i in members:
        if i.raw or i.square or (d := replicated_by(b.m, i)) is None or why_unreplicated(b, i) is not None:
            continue
        rows: list[Piece] = [*(t.alias(e, f"k{j}", quoted=False) for j, e in s.keys), *([t.alias(t.column(d.waves), "__s", quoted=False)] if d.waves else []),
                             *(t.alias(_weighed_t(b, i, d.weight, c), f"__w{n}", quoted=False) for n, c in enumerate((d.weight, *d.replicates)))]
        read = t.subquery(t.select(rows, s.source, where=t.and_(*s.conds) if s.conds else None), "r")
        kept = [*keys, *(["__s"] if d.waves else [])]
        every = [f"__w{n}" for n in range(len(d.replicates) + 1)]
        whole = t.compare(t.agg("count", _c("__w0", "r")), "=", t.agg("count", _together_t([_c(c, "r") for c in every])))
        cols: list[Piece] = [*(t.alias(_c(k, "r"), k, quoted=False) for k in kept), *(t.alias(t.cast(t.agg("sum", _c(c, "r")), "DOUBLE"), c, quoted=False) for c in every),
                             t.alias(t.case([(whole, t.lit(1))], t.lit(0)), COMPLETE, quoted=False)]
        name = f"{p}_w{insts[i]}"
        out.append(t.cte(name, t.select(cols, read, group_by=[_c(k, "r") for k in kept])))
        b.weighed[i] = name
    return out


def _weighed_t(b: _Builder, i: Inst, weight: str, by: str) -> exp.Expr:
    """The instance's value on a row with the column `by` in place of the weight, as a DOUBLE (a sum of integers times integers may pass them)."""
    def renamed(node: exp.Expr) -> exp.Expr:
        if isinstance(node, exp.Column) and node.name.lower() == weight.lower():
            return exp.column(by, quoted=node.this.quoted)
        return node
    text = fill(str(b.m.measures[i.measure].expr), lambda d: f'"__d_{d}"')
    value: exp.Expr = t.paren(exp.maybe_parse(text, dialect="duckdb").transform(renamed))
    if b.allocation(i) == "weighted":          # through a weighted bridge: the row's share of it
        value = t.times(value, t.column("__bw"))
    return t.cast(value, "DOUBLE")


def _together_t(xs: Sequence[exp.Expr]) -> exp.Expr:
    """The sum of the columns, empty where one of them is; halved again and again, so that 500 of them are no chain 500 deep."""
    if len(xs) == 1:
        return xs[0]
    half = len(xs) // 2
    return t.paren(t.plus(_together_t(xs[:half]), _together_t(xs[half:])))


def changes_t(b: _Builder, name: str, keys: Sequence[str], d: Survey, totals: str, numbers: str, samples: str) -> exp.CTE:
    """The CTE of a weighted sum's change per keys and replicate (`__r`, numbered over all the samples): the replicate's sum less the full one's,
    empty where a row lacks a replicate weight."""
    picked = t.case_of(_c("__n", "x"), [(t.lit(n), t.minus(_c(f"__w{n + 1}", "w"), _c("__w0", "w"))) for n in range(len(d.replicates))])
    change = t.case([(t.compare(_c(COMPLETE, "w"), "=", t.lit(1)), picked)])
    cols: list[Piece] = [*(t.alias(_c(k, "w"), k, quoted=False) for k in keys), t.alias(_c("n", "x"), "__r", quoted=False), t.alias(change, "t", quoted=False)]
    joins = [t.join(t.table(samples, "s"), b.d.same_t(_c("__s", "w"), _c("__s", "s")), "INNER"),
             t.join(t.table(numbers, "x"), t.compare(_c("__i", "x"), "=", _c("__i", "s")), "INNER")] if d.waves else [t.join(t.table(numbers, "x"), how="CROSS")]
    return t.cte(name, t.select(cols, t.table(totals, "w"), joins=joins))


def changed_t(own: exp.Expr, change: str) -> exp.Expr:
    """A weighted sum by a replicate weight: its value `own` and the replicate's change of it, none in a cell where the replicate's sample has no row."""
    moved = t.case([(t.is_null(_c("__r", change)), t.lit(0))], _c("t", change))
    return t.paren(t.plus(t.cast(own, "DOUBLE"), moved))


def numbers_t(d: Survey, totals: Sequence[str], numbers: str, samples: str) -> list[exp.CTE]:
    """The CTE of the replicates' numbers (`__n` of a sample, `n` over all of them); with `samples`, before it, that of the samples found in
    the totals, each numbered (`__i`)."""
    size = len(d.replicates)
    run = t.subquery(count_to_t(len(str(size - 1))), "c")
    few = t.compare(_c("n", "c"), "<", t.lit(size))
    if not d.waves:
        return [t.cte(numbers, t.select([t.alias(_c("n", "c"), "n", quoted=False), t.alias(_c("n", "c"), "__n", quoted=False)], run, where=few))]
    stacked = t.union_all([t.select([t.alias(_c("__s", "w"), "__s", quoted=False)], t.table(c, "w")) for c in totals])
    each = t.select([t.alias(_c("__s", "u"), "__s", quoted=False)], t.subquery(stacked, "u"), group_by=[_c("__s", "u")])
    order = t.window(t.func("row_number"), order=[t.ordered(_c("__s", "g"))])
    found = t.select([t.alias(_c("__s", "g"), "__s", quoted=False), t.alias(t.minus(order, t.lit(1)), "__i", quoted=False)], t.subquery(each, "g"))
    over = t.plus(t.times(_c("__i", "s"), t.lit(size)), _c("n", "c"))
    return [t.cte(samples, found), t.cte(numbers, t.select([t.alias(over, "n", quoted=False), t.alias(_c("n", "c"), "__n", quoted=False), t.alias(_c("__i", "s"), "__i", quoted=False)],
                                                           run, where=few, joins=[t.join(t.table(samples, "s"), how="CROSS")]))]


def _c(name: str, table: str) -> exp.Column:
    return t.col(name, table, quoted=False)
