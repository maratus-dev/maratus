"""A sample with entities kept whole (`sample: {fraction, whole}`): the measures split in two strata (docs/design/sampling.md, "Whales kept whole").

The large entities (the CTE __whales, sampling.py) are read with every one of them, each weighing 1; the others by the
hash of their key, each weighing one over the fraction. An instance scaled in a plain sample becomes two, the same
rows cut to one stratum each, and the measure is their sum: the Horvitz-Thompson estimator of a stratified design,
whose variance comes from the sampled stratum alone. An average is the ratio of two such sums (the values' and their
number), which a plain sample needs not: there every row weighs alike."""
from __future__ import annotations

from dataclasses import replace

from sqlglot import exp

from .. import sqltree as t
from ..model import Funnel, Measure, Model
from ..resolve import Inst, average_part
from .core import _Core
from .samples import STRATA, WHALES, sample_kind


def with_average_parts(model: Model) -> Model:
    """The model with the parts of every average, its sum and its number of values, as measures of their own: a sample
    whose rows weigh differently reads an average as their ratio."""
    parts: dict[str, Measure] = {}
    for n, x in model.measures.items():
        if x.agg == "avg":
            for agg in ("sum", "count"):
                name = average_part(n, agg)
                parts[name] = replace(x, name=name, agg=agg, guard=None)
    def timed(f: Funnel) -> Funnel:        # a funnel's times to convert are found by their measures' names
        return replace(f, times=(*f.times, *(replace(x, name=average_part(x.name, agg), agg=agg) for x in f.times if x.agg == "avg" for agg in ("sum", "count"))))
    return replace(model, measures={**model.measures, **parts}, funnels={n: timed(f) for n, f in model.funnels.items()})


def across_strata(i: Inst) -> Inst:
    """The same instance of the other stratum."""
    return replace(i, stratum="rest" if i.stratum == "big" else "big")


class _Strata(_Core):
    """The instances of a sample with entities kept whole, split into the strata."""

    def strata(self, exprs: list[tuple[str, exp.Expr]], insts: dict[Inst, str]) -> list[tuple[str, exp.Expr]]:
        """The measures' expressions with each instance of entities replaced by its two strata's sum (`insts`: the
        instances with their columns, the split ones replaced by their strata); as they are without entities kept whole."""
        if self.q.sample is None or self.q.sampling.whole is None:
            return exprs
        names = {a: i for i, a in insts.items()}
        split_into: dict[Inst, str] = {}        # columns of their own names: the resolver's c<n> count its instances

        def alias(i: Inst) -> str:
            return split_into.setdefault(i, f"cs{len(split_into)}")

        def both(i: Inst) -> exp.Expr:
            big, rest = (alias(replace(i, stratum=s)) for s in ("big", "rest"))
            out = t.case([(t.and_(t.is_null(t.col(big)), t.is_null(t.col(rest))), t.lit(None))],
                         t.plus(t.func("coalesce", t.col(big), t.lit(0)), t.func("coalesce", t.col(rest), t.lit(0))))
            out.meta[STRATA] = rest
            return out

        def split(node: exp.Expr) -> exp.Expr:
            if not isinstance(node, exp.Column) or node.table or (i := names.get(node.name)) is None or i.raw or i.stratum:
                return node
            match sample_kind(self.m, i, whole=True):
                case "scaled":
                    return both(i)
                case "estimate" if (parts := self._average(i)) is not None:
                    total, number = (both(p) for p in parts)
                    return t.paren(t.div(t.cast(total, "DOUBLE"), t.func("nullif", number, t.lit(0))))
                case _:         # read whole, a minimum or a maximum of the rows read, or empty (NOT_ESTIMATED)
                    return node
        out = [(n, e.copy().transform(split, copy=False)) for n, e in exprs]
        used = {c.name for _, e in out for c in e.find_all(exp.Column) if not c.table}
        for i in [i for i, a in insts.items() if a not in used and i.stratum is None]:
            del insts[i]
        insts.update(split_into)
        return out

    def _average(self, i: Inst) -> tuple[Inst, Inst] | None:
        """The sum and the number of values of an instance that is an average of rows or of the entities' values."""
        if self.scaled_inside(i) or (i.per[1] if i.per else self.m.measures[i.measure].agg) != "avg":
            return None

        def part(agg: str) -> Inst:
            own = average_part(i.measure, agg) if i.per is None or self.m.measures[i.measure].nested else i.measure
            return replace(i, measure=own, per=(average_part(i.per[0], agg), agg, i.per[2]) if i.per else None)
        return part("sum"), part("count")

    def stratum_t(self, i: Inst) -> list[exp.Expr]:
        """The condition on the rows of a fact (its CTE's __entity) that cuts an instance to its stratum."""
        if i.stratum is None:
            return []
        keys = t.select([t.col("__k", quoted=False)], t.table(WHALES))
        within = t.in_query(t.column("__entity"), keys)
        return [within if i.stratum == "big" else t.not_(within)]
