"""Where the windows of a measure that makes rows of the answer end (SEMANTICS section 5, docs/design/window-rows.md): the periods of the
calendar keys of `by` that the days of `period` are in, or without `period` those from the measure's first row on. A window over dates is read for
each of them, and where it holds rows the key is a row of the answer. No other part is read for them: these parts are written before the rows are known."""
from __future__ import annotations

import datetime as dt
from collections.abc import Iterator

from sqlglot import exp

from .. import sqltree as t
from ..dates import _periods
from ..model import FIXED, PART_OF, PERIOD, Fact, each_of
from ..resolve import Inst, Resolver
from .core import _Core
from .parts import part_sql_t
from .samples import _bases
from .sql import count_to_t, spine_days_t, spine_together_t

DIGITS = 5                      # 100 000 days, 273 years: the days counted back from the last one a window can end on


class _WindowEnds(_Core):
    """The calendar keys the windows of a measure that makes rows end on."""

    def ends_t(self, i: Inst, cal: list[int], parts: bool = False) -> exp.Expr:
        """A query of the periods of the calendar keys at `cal` in the columns k{j}: the combinations a day makes, of the days of `period`, else
        of those from the first row of the instance up to the last day a row of the answer reads. `parts`: with the parts of a date in `by`
        (month and day_of_month), so that no row stands for a 30th of February."""
        d, span, cap = self.d, self.span(i), self.cap_day(i)
        if span and not parts:
            grains = [(j, self.by[j].grain) for j in cal]
            return spine_days_t(d, cal[0], _periods(grains[0][1], span, self.m.calendar)) if len(cal) == 1 else spine_together_t(d, grains, span, self.m.calendar)
        n = t.col("n", "x", quoted=False)
        joins: list[exp.Join] = []
        if span:
            days = (cap - span[0]).days
            digits, first, upto = len(str(max(days, 0))), d.date_t(span[0]), t.lit(days)
        else:
            digits, first = DIGITS, t.col("lo", "b", quoted=False)
            upto = d.days_t(d.date_t(cap), first.copy())
            joins = [t.join(t.subquery(self.first_end_t(i, cap), "b"), how="CROSS")]

        def day() -> exp.Expr:
            return t.cast(t.plus(first.copy(), n.copy()), "DATE")
        keys = [t.alias(d.trunc_t(self.by[j].grain, day()), f"k{j}", quoted=False) for j in cal]
        if parts:
            keys += [t.alias(part_sql_t(d, PART_OF[self.by[j].name], day()), f"k{j}", quoted=False) for j in self.day_parts(i)]
        return t.select(keys, t.subquery(d.numbers_t(digits) or count_to_t(digits), "x"), joins=joins, where=t.compare(n, "<=", upto), distinct=True)

    def day_parts(self, i: Inst) -> list[int]:
        """The positions of the parts of a date a day has one value of (not the hour)."""
        return [j for j in self.part_keys(i) if self.by[j].name != "hour_of_day"]

    def possible_t(self, i: Inst, part: str, ends: str) -> exp.Select | None:
        """The keys of a windowed part (the CTE `part`) that are rows of the answer, with its count of rows; None: all of them. Not one no day has: the
        rows of a window carry the parts of their own days, and by month and day_of_month the 30 January in the window of February is no row. Not one
        outside `period` (`ends`: the CTE of the periods the windows end in): a measure of a nested one's formula that lifts it has groups there too.
        A row without a date has no window, but a measure of the formula without one may have a group there: a row, as that measure makes it."""
        cal, parts = self.calendar(i), self.day_parts(i)
        span = self.span(i)
        lifted = span is not None and any(PERIOD in j.ignore for j in self._under(i))
        made: list[exp.Expr] = [t.alias(t.col(k, "p", quoted=False), k, quoted=False) for k in [*(f"k{j}" for j in range(len(self.by))), "__h"]]
        if lifted and span is not None and span[0] > self.cap_day(i):      # `period` starts after as_of: no window ends in it, so no row, whoever has groups
            return t.select(made, t.table(part, "p"), where=t.compare(t.lit(1), "=", t.lit(0)))
        if not cal or not (parts or lifted):
            return None
        keys = [*cal, *parts]
        rows = self.ends_t(i, cal, parts=True) if parts else t.select([t.col(f"k{j}", quoted=False) for j in cal], t.table(ends))
        if span is None and self.nest(i):
            none = [t.alias(t.cast(t.lit(None), "INTEGER" if j in parts else "DATE"), f"k{j}", quoted=False) for j in keys]
            rows = t.union_all([rows, t.select(none)])
        on = [self.d.same_t(t.col(f"k{j}", "w", quoted=False), t.col(f"k{j}", "p", quoted=False), keyed=False) for j in keys]
        return t.select(made, t.table(part, "p"), joins=[t.join(t.subquery(rows, "w"), t.and_(*on), "INNER")])

    # ---- without `period`: from the first day a window can hold a row

    def first_end_t(self, i: Inst, cap: dt.date) -> exp.Select:
        """A query of `lo`: a day on or before the first one whose window can hold a row of the instance, not before the days counted (DIGITS)."""
        d = self.d
        earliest = d.date_t(dt.date.fromordinal(max(cap.toordinal() - 10 ** DIGITS + 1, 1)))
        firsts = self._firsts(i)
        rows = firsts[0] if len(firsts) == 1 else t.select([t.alias(t.func("min", t.col("lo", "f", quoted=False)), "lo", quoted=False)],
                                                          t.subquery(t.union_all(firsts), "f"))
        first: exp.Expr = t.col("lo", "m", quoted=False)
        for s in dict.fromkeys(x.shift for x in self._under(i) if x.shift):      # a shift forward moves its rows back; by months, the 31st meets the 30th
            if self.nest(i) or s.unit not in FIXED:
                first = d.shift_t(d.shift_t(first, -s.n, s.unit), -1, "month") if s.n > 0 else d.shift_t(first, -1, "month")
        return t.select([t.alias(t.func("greatest", first, earliest), "lo", quoted=False)], t.subquery(rows, "m"))

    def _firsts(self, i: Inst) -> list[exp.Expr]:
        """Queries of `lo`, the first day of the instance's rows: of its fact's table where that dates them; of the rows as the window reads them
        (cohort days, a state's, a rollup's, moved by days); of one counted by an inner statement, the first day of the facts under it and of the anchors."""
        d = self.d

        def first(f: Fact) -> exp.Expr:
            return t.select([t.alias(t.func("min", d.as_date_t(f.start(f.table))), "lo", quoted=False)], self.rel_t(f.table, f.table))
        if not self.nest(i):
            if not (i.life or i.shift or i in self.rolled or self.state(i)):
                return [first(self.fact(i))]
            read = self.window_frame(i)[3]
            return [t.select([t.alias(t.func("min", t.col("__t", "r", quoted=False)), "lo", quoted=False)], self.window_rows(i, [], [], [], "", read))]
        under = list(self._under(i))
        events = [x for j in under if (name := each_of(j.anchor or "")) for x in _bases(self.m, name)]
        facts = dict.fromkeys(f.name for f in [*self.facts_of(i), *(self.m.facts[str(x.fact)] for x in events)] if f.date)
        out = [first(self.m.facts[f]) for f in facts]
        ent = self.m.entity
        if ent is not None and any(j.life for j in under):
            out += [t.select([t.alias(t.func("min", d.as_date_t(t.piece(f"{ent.table}.{c}"))), "lo", quoted=False)], self.rel_t(ent.table, ent.table))
                    for c in dict.fromkeys([ent.anchor, *ent.anchors.values()]) if c]
        return out

    def _under(self, i: Inst) -> Iterator[Inst]:
        """The instance and those its formula is counted from, inside nested measures too."""
        yield i
        if self.m.measures[i.measure].nested and i.per is not None and i.per[0] == i.measure:
            _, r = Resolver(self.m, self.q.guards, self.q.period).inner(i)
            for j in r.insts:
                yield from self._under(j)

