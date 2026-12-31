"""A state read `touching` counts a row once in each group it was in on one of its days. A dimension of a state cuts
the row into parts where its value changes (state_running.split_days_t), and several parts may lie in one group: the
value comes back (high, low, high), a filter takes two values of it, or the group does not read it. So the rows are
numbered before they are cut, and of a row's parts that pass the instance's conditions one is kept per group. Before, every part counted (531 subscriptions for 355), except in a distinct count, a minimum and a maximum, which
count a part once more to the same value."""
from __future__ import annotations

from sqlglot import exp

from .. import sqltree as t
from ..model import ENTITY
from ..resolve import Inst
from .core import _Core
from .moments import _alias, _col

SAME = ("count_distinct", "min", "max")        # aggregates that a row's second part in a group does not change


class _Once(_Core):
    """One part per row and group of a state read on any of its days."""

    def parted(self, i: Inst) -> list[str]:
        """The dimensions of a state the instance's rows are cut by, each row to count once per group; none for another
        reading (the days of the parts add up to the row's) and for an aggregate a second part does not change."""
        if self.on(i) != "touching" or self.m.measures[i.measure].agg in SAME:
            return []
        return sorted({d for d in self.dims(i) if self.m.dimensions[d].state})

    def recounted(self, i: Inst) -> bool:
        """Whether a merge of groups may bring several copies of a row of the instance into one row of the answer: a row met through a bridge once per
        value of a merged key, or cut by the values of a state that is one, or by the entity's stages. Its rows are then told apart, not summed up before."""
        return bool(self.emptied & {*self.bridged_keys(i), *self.parted(i)}) or self.stages_merged(i)

    def stages_merged(self, i: Inst) -> bool:
        """Whether a row of the instance is cut where its entity's stage changes (split_stages_t) and a merge of groups puts the stages together: a membership held in the
        customer's first month and after it is in `new` and in `returning`, and once in the total of the rows shown."""
        return (self.on(i) == "touching" and self.m.measures[i.measure].agg not in SAME and bool(self.stage_days(i))
                and any(self.by[j].name in self.emptied for j in self.stage_keys(i)))

    def copies_by(self, i: Inst, source: str) -> list[str]:
        """The columns of the rows of `source` that are the same in the copies of one row (recounted), and in no other row's."""
        names = self.names[source]
        row = "__rr" if "__rr" in names else "__rid"
        if self.parted(i) or self.stages_merged(i):                       # one part of the row's days per group counts: the merged row is one group
            return [row, "__date"]
        return [c for c in names if c.startswith("__") and c not in ("__entity", "__rid", "__bw")] + ([] if row == "__rr" else [row])

    def part_conds_t(self, i: Inst) -> list[exp.Expr]:
        """The instance's conditions that read a dimension of a state on the rows as they are (not through a bridge)."""
        f, dims = self.fact(i), self.m.dimensions
        return [c for c, ds in self.tail_t(i) if any(dims[d].state for d in ds) and not any(self.m.many(f, dims[d]) for d in ds)]

    def grouped_by(self, i: Inst) -> list[str]:
        """The columns that tell a row's groups apart: the row, the piece of the calendar (a step of an axis), the day its
        stage is read on, and the dimensions of a state it is grouped by."""
        by = {self.by[j].name for j in self.kept(i)} | ({i.per[2]} if i.per and i.per[2] != ENTITY else set())
        if i.trim and (per := self.m.modifiers[i.trim[0]].per):
            by.add(per)
        by |= set(self.rank_per.get(i, ()))
        return ["__rid", "__date", *(["__sd"] if self.stage_days(i) else []), *(f'"__d_{d}"' for d in self.parted(i) if d in by)]

    def parts_key(self, i: Inst) -> tuple[object, ...]:
        """What the rows of a parted instance are its own by: what it is cut by, its conditions on them, its groups."""
        if not self.parted(i):
            return ()
        return ("parts", *self.parted(i), *self.part_conds_t(i), *self.grouped_by(i))

    def row_numbers_t(self, sql: exp.Expr) -> exp.Select:
        """The rows numbered before they are cut."""
        return t.select([t.star("q"), t.alias(t.window(t.func("row_number")), "__rid", quoted=False)], t.subquery(sql, "q"))

    def one_part_t(self, i: Inst, sql: exp.Expr, names: list[str]) -> exp.Select:
        """Of the parts (`sql`, with the columns `names`, the days __a .. __b) that pass the conditions, a row's earliest in
        each group."""
        return self.first_part_t(sql, [*names, "__a", "__b"], self.grouped_by(i), self.part_conds_t(i))

    def first_part_t(self, sql: exp.Expr, names: list[str], by: list[str], conds: list[exp.Expr]) -> exp.Select:
        rn = t.window(t.func("row_number"), partition=[_col(c, "q") for c in by], order=[t.ordered(t.col("__a", "q", quoted=False))])
        ranked = t.select([*(_alias(_col(c, "q"), c) for c in names), t.alias(rn, "__pn", quoted=False)], t.subquery(sql, "q"),
                          where=t.and_(*conds) if conds else None)
        return t.select([_alias(_col(c, "q"), c) for c in names], t.subquery(ranked, "q"),
                        where=t.compare(t.col("__pn", "q", quoted=False), "=", t.lit(1)))
