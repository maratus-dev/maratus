"""Where the bootstrap's interval of a quantile holds the truth: enough entities beyond it (docs/design/noise.md, step 23).

A quantile near the last value found has the fault of a maximum: where the truth lies beyond every value found, no
replicate reaches it. How often that is depends on the number of entities expected beyond the quantile, n min(q, 1 - q), and
hardly on the values: of 100 intervals at 95 % about 27 hold the truth with one entity there, 77 with two, 90 with four or
five, 93 with eight. So a cell where fewer than BEYOND are expected has no interval of the quantile: a median needs 16
entities, a 0.9 quantile 80, a 0.99 quantile 800.

n is the effective number of the entities among the cell's rows (a trim's outliers left out), Kish's (sum m)^2 / sum m^2, m
the rows of an entity, a row without an entity one of its own: the number of entities where each has as many rows as
another, fewer where a few have most of the rows. It is read from the numbers of rows alone, so a draw whose quantile came
out low is not picked for it. A measure that reads such an instance has no value in any replicate of the cell, so both ends
are empty; one computed over the answer's rows (running, previous, a forecast) none in any row unless every row has enough."""
from __future__ import annotations

from collections.abc import Sequence

from sqlglot import exp

from .. import sqltree as t
from ..model.refs import quantile_of
from ..resolve import Inst
from ..sqltree import Piece
from .core import _Core

BEYOND = 8


def needed(q: float) -> float:
    """The effective number of entities a quantile (above 0, below 1) needs for its interval."""
    return round(BEYOND / round(min(q, 1 - q), 9), 6)


def quantile_read(agg: str) -> float | None:
    """The quantile an aggregate reads: 0.5 of a median, None of another aggregate."""
    return 0.5 if agg == "median" else quantile_of(agg)


class _Beyond(_Core):
    """The entities beyond a quantile, counted per cell, and the condition of a replicate's value."""

    def quantile_of_rows(self, i: Inst) -> float | None:
        """The quantile an instance read from its rows (or its entities' values) is, None for another aggregate."""
        return quantile_read(i.per[1] if i.per else str(self.m.measures[i.measure].agg))

    def beyond_t(self, cte: str, rows: str, i: Inst, value: exp.Column) -> exp.CTE:
        """The CTE of the effective number of entities per cell: k<j>, __m (`rows`: a CTE of k<j>, __entity and the `value`)."""
        keys = [t.col(f"k{j}", "r", quoted=False) for j in self.kept(i)]
        entity = t.col("__entity", "r", quoted=False)
        n = t.cast(t.agg("count"), "DOUBLE")
        squared = t.case([(t.is_null(entity), n)], t.times(n.copy(), n.copy()))
        each = t.select([*(t.alias(k, k.name, quoted=False) for k in keys), t.alias(n.copy(), "__n", quoted=False), t.alias(squared, "__n2", quoted=False)],
                        t.table(rows, "r"), where=t.not_(t.is_null(value)), group_by=[*(t.fresh(k) for k in keys), entity.copy()])
        total = t.agg("sum", t.col("__n", "z", quoted=False))
        number = t.div(t.times(total, total.copy()), t.agg("sum", t.col("__n2", "z", quoted=False)))
        group = [t.col(k.name, "z", quoted=False) for k in keys]
        return t.cte(cte, t.select([*(t.alias(k, k.name, quoted=False) for k in group), t.alias(number, "__m", quoted=False)],
                                   t.subquery(each, "z"), group_by=[t.fresh(k) for k in group]))

    def beyond_enough_t(self, cte: str, i: Inst) -> exp.Expr:
        """The condition that a cell has enough of them for the quantile the instance is; a cell without a row has none."""
        q = self.quantile_of_rows(i)
        assert q is not None
        return t.compare(t.func("round", t.func("coalesce", t.col("__m", cte, quoted=False), t.lit(0)), t.lit(6)), ">=", t.lit(needed(q)))

    def enough_t(self, value: exp.Expr, reads: Sequence[tuple[Inst, str, exp.Expr]], final: str, over_rows: bool) -> exp.Expr:
        """A measure's value in a replicate, empty unless every instance of `reads` (its name in `final`, its condition) has
        enough entities beyond it, or no value in the answer; `over_rows`: in every row of the answer, of the same replicate."""
        if not reads:
            return value
        ok = t.and_(*(t.or_(t.is_null(t.col(alias, final)), enough) for _, alias, enough in reads))
        if over_rows:
            each: Piece = t.case([(ok, t.lit(1))], t.lit(0))
            ok = t.compare(t.window(t.agg("min", each), partition=[t.col("n", "x", quoted=False)]), "=", t.lit(1))
        return t.case([(ok, value)], self.d.null_of_t("DOUBLE"))
