"""The cells of the cohort triangle a projection fills (docs/design/survival.md): which cells of the answer a cohort has
lived by as_of, and which are estimates."""
from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence

from sqlglot import exp

from .. import sqltree as t
from ..dates import MAX_SPINE
from ..model import Fact
from ..sqltree import Piece
from .core import _Core


class _Projections(_Core):
    """The cells of the triangle: lived by as_of, or beyond what a cohort has lived (an estimate's row)."""
    curve_axis: int | None = None       # the key of an axis that survival and projected go along, as a step of life (survival_axis.py)

    def cell_lived_t(self, cols: Sequence[Piece], first: bool = False, facts: Iterable[Fact | None | tuple[Fact, ...]] = (), latest: bool = False,
                     cohorts: Sequence[int] | None = None) -> list[exp.Expr]:
        """SQL over a row's keys (`cols`, one per key of `by`): its whole cohort has lived its step of life by as_of (the
        last day of its cohort period, of `period` and `cohort`, plus the step's last day of life, is not after
        as_of); with `first`, the first step (the cohort has a cell to grow from). By the last day of data of `facts` where
        that comes before as_of: of each of them, or with `latest` of one of them. `cohorts`: the calendar keys read from
        the cohort date (for one instance: a plain calendar key of a life window or of the anchor fact too); the cohort
        keys when not given. Empty without a step of life."""
        d, q = self.d, self.q
        steps = [j for j, k in enumerate(self.by) if k.kind == "life" or j == self.curve_axis]
        if not steps:
            return []
        facts = list(facts)
        known = self.known_among_t(facts, latest)
        last = self.known_among_t(facts, latest, min([s[1] for s in (q.period, q.cohort) if s] + [self.as_of]))
        for j, k in enumerate(self.by):
            if k.kind == "cohort" if cohorts is None else j in cohorts:
                last = t.func("least", d.period_last_t(t.fresh(cols[j]), k.grain), t.fresh(last))

        def days() -> exp.Expr:
            return d.days_t(t.fresh(known), t.fresh(last))

        if self.curve_axis is not None:
            return self.axis_lived_t(self.curve_axis, cols, first, days)
        return [self.step_lived_t(j, self.first_step_t(j) if first else t.fresh(cols[j]), known, last) for j in steps]

    def axis_lived_t(self, j: int, cols: Sequence[Piece], first: bool, days: Callable[[], exp.Expr]) -> list[exp.Expr]:
        """cell_lived along a key of an axis that counts from the anchor: step k of an entity is the days n k .. n k + n - 1
        after its anchor day, or the hour k after the moment of its anchor, which is before the midnight that ends the
        day (an hour less in a model with instants: a change of the clocks may take one)."""
        k = t.lit(0) if first else t.fresh(cols[j])
        unit = self.m.axes[self.by[j].name][1]
        if unit == "hour":
            return [t.compare(t.plus(k, t.lit(2 if self.m.zoned or self.m.row_zones else 1)), "<=", t.times(t.lit(24), t.paren(days())))]
        n = 7 if unit == "week" else 1
        return [t.compare(t.plus(t.times(t.lit(n), t.paren(k)), t.lit(n - 1)), "<=", days())]

    def axis_steps_t(self, j: int, g: str) -> exp.Expr:
        """SELECT of the steps of the axis at j a curve needs a row of: every one from the smallest found in a cohort (0, or an
        hour before the moment on the anchor's day) to the largest, a tail's past it; whole days of hours at once, so
        that MAX_SPINE days are filled, as many as of a step of life."""
        k = f"k{j}"
        size = 24 if self.m.axes[self.by[j].name][1] == "hour" else 1

        def key() -> exp.Column:
            return t.col(k, quoted=False)

        def low() -> exp.Expr:
            return t.func("least", t.agg("min", key()), t.lit(0))
        width = t.plus(t.minus(t.agg("max", key()), low()), t.lit(1 + self.tail_steps))
        blocks = t.scalar(t.select([width if size == 1 else t.cast(t.func("floor", t.div(t.cast(width, "DOUBLE"), t.lit(size))), "INTEGER")], t.table(g)))
        upto = t.func("least", t.func("coalesce", blocks, t.lit(0)), t.lit(MAX_SPINE if size == 1 else MAX_SPINE - 1))
        found = t.subquery(t.select([t.alias(low(), "__lo", quoted=False), t.alias(t.agg("max", key()), "__hi", quoted=False)], t.table(g)), "b")
        n: exp.Expr = t.col("n", "s", quoted=False)
        joins = [t.join(t.subquery(self.d.sequence_t(upto if size == 1 else t.plus(upto, t.lit(1))), "s"), how="CROSS")]
        if size > 1:
            n = t.plus(t.times(t.lit(size), t.paren(t.minus(n, t.lit(1)))), t.col("n", "h", quoted=False))
            joins.append(t.join(t.subquery(self.d.sequence_t(t.lit(size)), "h"), how="CROSS"))
        step = t.minus(t.plus(t.col("__lo", "b", quoted=False), n), t.lit(1))
        return t.select([t.alias(t.cast(step, "INTEGER"), k, quoted=False)], found, joins=joins,
                        where=t.compare(t.fresh(step), "<=", t.plus(t.col("__hi", "b", quoted=False), t.lit(self.tail_steps))))

    def first_step_t(self, j: int) -> exp.Expr:
        spec = self.m.steps[self.by[j].name]
        return t.lit(spec[0][0] if isinstance(spec, tuple) else 0)

    def estimate_row_t(self, rel: str = "", facts: Iterable[Fact | None | tuple[Fact, ...]] = ()) -> exp.Expr:
        """SQL over the keys of an answer row (k<j>, of the relation `t` when given): true where its cohort has not lived its
        step of life by as_of (by the last day of data of one of `facts`, when before), a cell only a projection has a
        value for."""
        cols = [t.col(f"k{j}", rel or None, quoted=False) for j in range(len(self.by))]
        return t.not_(t.paren(t.and_(*self.cell_lived_t(cols, facts=facts))))
